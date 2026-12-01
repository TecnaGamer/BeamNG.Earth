//! The snow pack builder (W5 J2b, tq 176; docs/HOSTING.md "Snow pack", design ~/bnge-tests/w5/design.md section 2).
//! Offline, no network code: J2a's adapters (snowpack_inputs.rs) fetch and quantize GFS, IMS and GIBS; an assembly
//! step writes one BSNI input per 4 x 4 degree shard; this binary steps the kernel and writes the shard (BSNP,
//! snowpack.rs), the private carry for the next build (BSNC) and the shard's stats; `finish` validates the whole build
//! (fail closed) and writes manifest.json only when it is good, validation.json always.
//!
//! Interface with J2a (REPORT-j2a.md): a forcing record is J2a's `Forcing.fields` ([i32; NF], snow.rs order and
//! kernel units, MISSING = i32::MIN), `Forcing.z_cell` is the cell's z_cell (constant per cell: the assembler refuses
//! a cell whose orography changes). The BSNI file carries them as i16 (i16::MIN = MISSING, snowpack.rs's wire rule).
//! J2a already quantized; `quantize_record` is the one float step for any other source (and the tests): NaN is refused
//! in REQUIRED (T2M, PRECIP, HOUR, MONTH), where a kernel default would make up weather.
//!
//! Hourly settling: the kernel is evaluated EVERY hour, snowfield::fuse_table with prev = the previous hour's bin
//! states, from per-row runs stepped incrementally: step_band (3 Ground), snowpack::step_roads (10 roads, lookahead 6),
//! BandRun { depth, age = min(pole, equator), fresh = the snow of the last FRESH_H records, this one included }. That
//! is snowfield::run_band exactly, so the rows equal a cell_table chain over the same records (j2b_ tests).
//!
//! Carry (private, one per shard, `carry/<x>/<y>.bsc`, magic BSNC, zstd): the state at carry hour H0 + 6 (after the
//! window's records 0..5): every input cell (absent ones too), RowState per row (S's layout), and a sparse history of
//! (age 1..=35, record) for the records with PRECIP > 0 (snow is 0 when p is 0 or MISSING, so `fresh` is exact). A
//! published shard can't continue a build (no history, bins after hour 5), hence the private carry.
//!
//! Input (BSNI, zstd): h0, hours (36), start hour; cells sorted (cj, ci), each: z_cell, zmin, zmax, regime, clear
//! layer, the IMS today / day before and the clear day (day YYYYMMDD, k0, counts [u32; 4] per row from k0), then the
//! forcing records from `start` to H0 + hours + 6; then halo seed points (ci, cj, z_cell, depth mm) outside the shard.
//! catch = H0 - start. Warm: catch 0..=168 (a gap of up to 7 days, caught up from archived f000-f005 records) and the
//! carry's hour == start. Cold (no carry): catch == 240, each row seeded Ground::seed(seed_at(profile, z), 0), bins
//! NONE, clean roads; the profile is snowfield::seed_profile of (z_cell, first record F_DEPTH) of the cells within
//! Chebyshev ring 3 (longitude wraps). During catch-up the evaluations use this build's observations. A carry cell
//! whose rows differ is matched by row k (new rows start with no snow); such cells and missing ones are counted and
//! fail the shard when over 1 % of its cells.
//!
//! Shard: S = the state entering hour 0, T = the rows of evaluations catch .. catch + hours, F = the records
//! catch .. catch + hours + 6. A cell is present when T has cover, S has snow (ground swe, bin > 0, road
//! loose / edge / packed / ice / frost / banks), any record catch .. catch + hours + 6 snows at a row's site, or IMS
//! today has snow pixels; an absent cell reads as no snow.
//!
//! Determinism: integers only after the quantization, every loop in index order, no hash maps, no wall clock, no
//! threads, no directory listing (finish walks the grid in index order).
//!
//! CLI:
//!   shard --input X.bsi [--carry PREV.bsc] --out DIR    -> DIR/<x>/<y>.bsp (if any cell is present),
//!                                                          DIR/carry/<x>/<y>.bsc, DIR/stats/<x>/<y>.json
//!   finish --out DIR --h0 YYYYMMDDHH --code-ref REF --sources FILE --inputs-dir D [--carry-dir D]
//!                                                       -> DIR/validation.json always, DIR/manifest.json when good
//!   selftest | metadata
#[allow(dead_code)]
#[path = "../dm.rs"]
mod dm;
#[allow(dead_code)]
#[path = "../par.rs"]
mod par;
#[allow(dead_code)]
#[path = "../snow.rs"]
mod snow;
#[allow(dead_code)]
#[path = "../snowfield.rs"]
mod snowfield;
#[allow(dead_code)]
#[path = "../snowobs.rs"]
mod snowobs;
#[allow(dead_code)]
#[path = "../snowpack.rs"]
mod snowpack;

use snow::{Ground, Road, F_DEPTH, F_HOUR, F_MONTH, F_PRECIP, F_T2M, MISSING, NF, SNOW_LOOKAHEAD};
use snowfield::{band_rows, band_site, step_band, BandRun, BinState, Fusion, SeedProfile, FRESH_H, MAX_ROWS,
               };
use snowobs::BAND_M;
use snowpack::{RowState, CELLS_X, CELLS_Y, F_MISSING_OK, F_RANGE, ROADS, ROW_VALS, SHARDS_X, SHARDS_Y,
               SHARD_CELLS, SHARD_MAX, WINDOW_HOURS, Z_MAX, Z_MIN};
use std::path::{Path, PathBuf};

const IN_MAGIC: [u8; 4] = *b"BSNI";
const CARRY_MAGIC: [u8; 4] = *b"BSNC";
const VERSION: u16 = 1;
/// The longest warm catch-up (7 days of archived f000-f005 records).
const CATCH_MAX: u32 = 168;
/// A cold start's catch-up (the S-3 seed 240 h before H0).
const COLD_CATCH: u32 = 240;
/// Hours after H0 at which the carry is taken (the next cycle's H0).
const CARRY_AFTER: u32 = 6;
/// History the carry keeps for `fresh` (FRESH_H records, the current one not stored).
const HIST: usize = FRESH_H - 1;
/// Fields a forcing record must have (no kernel default may stand in for them).
const REQUIRED: [usize; 4] = [F_T2M, F_PRECIP, F_HOUR, F_MONTH];
/// The seed ring (Chebyshev, cells).
const SEED_RING: i32 = 3;
/// Inflated caps (input, carry) and the build's total shard bytes.
const INPUT_MAX: usize = 64 << 20;
const CARRY_MAX: usize = 64 << 20;
const BUILD_MAX: u64 = 150 << 20;
const OBS_ROWS_MAX: usize = 128;
const OBS_COUNT_MAX: u32 = 1 << 20;
/// IMS agreement: at least this permille over at least AGREE_MIN_ROWS rows.
const AGREE_PERMILLE: u64 = 700;
const AGREE_MIN_ROWS: u64 = 100;
/// Mismatched carry cells allowed (permille of the shard's cells) in a warm build.
const MISMATCH_PERMILLE: usize = 10;
const REBUILD_CELLS: usize = 50;
const ZSTD_LEVEL: i32 = 6;

const GOLD_SNOW: u64 = 0xA84B_F5DB_ABA3_307A;
const GOLD_SNOWFIELD: u64 = 16_759_692_160_481_620_274;
const GOLD_SNOWPACK: u64 = 5_819_819_621_169_965_330;

type Rec = [i32; NF];

fn err<T>(m: impl Into<String>) -> Result<T, String> {
    Err(format!("snowpack_build: {}", m.into()))
}

/// One record from physical units (snowpack::F_SCALE's): snowpack::quantize per field, NaN refused in REQUIRED.
pub fn quantize_record(v: &[f64; NF]) -> Result<Rec, String> {
    let mut out = [0i32; NF];
    for f in 0..NF {
        if v[f].is_nan() && REQUIRED.contains(&f) {
            return err(format!("required field {f} is NaN"));
        }
        out[f] = snowpack::quantize(f, v[f])?;
    }
    Ok(out)
}

// ---------------------------------------------------------------------------------------------------------------------
// Little-endian codec

#[derive(Default)]
struct Wr(Vec<u8>);

impl Wr {
    fn u8(&mut self, v: u8) {
        self.0.push(v);
    }
    fn u16(&mut self, v: u16) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn i16(&mut self, v: i16) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn u32(&mut self, v: u32) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn i32(&mut self, v: i32) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn f(&mut self, v: i32) -> Result<(), String> {
        if v != MISSING && !(i16::MIN as i32 + 1..=i16::MAX as i32).contains(&v) {
            return err("forcing value does not fit i16");
        }
        self.i16(if v == MISSING { i16::MIN } else { v as i16 });
        Ok(())
    }
}

struct Rd<'a> {
    b: &'a [u8],
    p: usize,
}

impl<'a> Rd<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], String> {
        if self.b.len() - self.p < n {
            return err("truncated");
        }
        self.p += n;
        Ok(&self.b[self.p - n..self.p])
    }
    fn u8(&mut self) -> Result<u8, String> {
        Ok(self.take(1)?[0])
    }
    fn u16(&mut self) -> Result<u16, String> {
        Ok(u16::from_le_bytes(self.take(2)?.try_into().unwrap()))
    }
    fn i16(&mut self) -> Result<i16, String> {
        Ok(i16::from_le_bytes(self.take(2)?.try_into().unwrap()))
    }
    fn u32(&mut self) -> Result<u32, String> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn i32(&mut self) -> Result<i32, String> {
        Ok(i32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn f(&mut self) -> Result<i32, String> {
        let v = self.i16()?;
        Ok(if v == i16::MIN { MISSING } else { v as i32 })
    }
    fn end(&self) -> Result<(), String> {
        if self.p != self.b.len() {
            return err("trailing bytes");
        }
        Ok(())
    }
}

fn inflate(data: &[u8], cap: usize) -> Result<Vec<u8>, String> {
    let n = zstd::zstd_safe::find_frame_compressed_size(data).map_err(|_| "snowpack_build: not a zstd frame")?;
    if n != data.len() {
        return err("bytes after the zstd frame");
    }
    match zstd::zstd_safe::get_frame_content_size(data) {
        Ok(Some(s)) if s as usize <= cap => {}
        _ => return err("zstd frame size undeclared or over the cap"),
    }
    zstd::bulk::decompress(data, cap).map_err(|e| format!("snowpack_build: zstd: {e}"))
}

fn deflate(raw: &[u8]) -> Result<Vec<u8>, String> {
    let mut c = zstd::bulk::Compressor::new(ZSTD_LEVEL).map_err(|e| format!("snowpack_build: zstd: {e}"))?;
    c.include_contentsize(true).map_err(|e| format!("snowpack_build: zstd: {e}"))?;
    c.compress(raw).map_err(|e| format!("snowpack_build: zstd: {e}"))
}

fn put_state(w: &mut Wr, s: &RowState) {
    for g in &s.ground {
        for v in [g.swe, g.rho, g.liquid, g.albedo, g.age, g.cold] {
            w.i32(v);
        }
        w.u8(g.crust as u8);
    }
    for b in &s.bins {
        w.u8(b.bin as i8 as u8);
        w.u8(b.cand as i8 as u8);
        w.u8(b.runs as u8);
    }
    for r in &s.roads {
        for v in snowpack::road_ints(r) {
            w.i32(v);
        }
    }
}

fn get_state(rd: &mut Rd) -> Result<RowState, String> {
    let mut s = RowState::default();
    for g in s.ground.iter_mut() {
        let v: Vec<i32> = (0..6).map(|_| rd.i32()).collect::<Result<_, _>>()?;
        let crust = rd.u8()?;
        if crust > 1 {
            return err("bad crust");
        }
        *g = Ground { swe: v[0], rho: v[1], liquid: v[2], albedo: v[3], age: v[4], cold: v[5], crust: crust == 1 };
    }
    for b in s.bins.iter_mut() {
        *b = BinState { bin: rd.u8()? as i8 as i64, cand: rd.u8()? as i8 as i64, runs: rd.u8()? as i64 };
    }
    for r in s.roads.iter_mut() {
        let mut v = [0i32; 12];
        for x in v.iter_mut() {
            *x = rd.i32()?;
        }
        *r = snowpack::road_of(v);
    }
    snowpack::check_state(&s)?;
    Ok(s)
}

// ---------------------------------------------------------------------------------------------------------------------
// Input (BSNI)

/// One satellite day's band counts: rows k0.. of snowobs::band_counts ([bare, snow] facing the pole, the equator).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Obs {
    pub day: u32,
    pub k0: i32,
    pub counts: Vec<[u32; 4]>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct InCell {
    pub ci: u16,
    pub cj: u16,
    pub z_cell: i16,
    pub zmin: i16,
    pub zmax: i16,
    pub regime: u8,
    pub clear_layer: u8,
    pub today: Obs,
    pub before: Obs,
    pub clear: Obs,
    /// Records from `start` to H0 + hours + SNOW_LOOKAHEAD - 1.
    pub forcing: Vec<Rec>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Input {
    pub x: u16,
    pub y: u16,
    pub h0: u32,
    pub hours: u16,
    pub start: u32,
    pub cells: Vec<InCell>,
    /// Halo seed points outside the shard: (ci, cj, z_cell m, the first record's depth mm or MISSING).
    pub seeds: Vec<(u16, u16, i16, i32)>,
}

impl Input {
    fn catch(&self) -> u32 {
        self.h0.wrapping_sub(self.start)
    }
}

fn put_obs(w: &mut Wr, o: &Obs) {
    w.u32(o.day);
    w.i32(o.k0);
    w.u16(o.counts.len() as u16);
    for c in &o.counts {
        for v in c {
            w.u32(*v);
        }
    }
}

fn get_obs(rd: &mut Rd) -> Result<Obs, String> {
    let (day, k0, n) = (rd.u32()?, rd.i32()?, rd.u16()? as usize);
    if n > OBS_ROWS_MAX {
        return err("too many observation rows");
    }
    let mut counts = Vec::with_capacity(n);
    for _ in 0..n {
        counts.push([rd.u32()?, rd.u32()?, rd.u32()?, rd.u32()?]);
    }
    Ok(Obs { day, k0, counts })
}

/// The BSNI file (zstd frame) of an input; refuses what decode_input would refuse.
pub fn encode_input(inp: &Input) -> Result<Vec<u8>, String> {
    if inp.cells.len() > (SHARD_CELLS as usize).pow(2) || inp.seeds.len() > u16::MAX as usize {
        return err("too many cells");
    }
    let mut w = Wr::default();
    w.0.extend_from_slice(&IN_MAGIC);
    w.u16(VERSION);
    w.u16(inp.x);
    w.u16(inp.y);
    w.u32(inp.h0);
    w.u16(inp.hours);
    w.u32(inp.start);
    w.u16(inp.cells.len() as u16);
    w.u16(inp.seeds.len() as u16);
    for c in &inp.cells {
        for v in [c.ci, c.cj] {
            w.u16(v);
        }
        for v in [c.z_cell, c.zmin, c.zmax] {
            w.i16(v);
        }
        w.u8(c.regime);
        w.u8(c.clear_layer);
        for o in [&c.today, &c.before, &c.clear] {
            put_obs(&mut w, o);
        }
        if c.forcing.len() != inp.catch() as usize + inp.hours as usize + SNOW_LOOKAHEAD {
            return err("forcing length not the input's window");
        }
        for r in &c.forcing {
            for &v in r {
                w.f(v)?;
            }
        }
    }
    for &(ci, cj, z, d) in &inp.seeds {
        w.u16(ci);
        w.u16(cj);
        w.i16(z);
        w.f(d)?;
    }
    let out = deflate(&w.0)?;
    decode_input(&out)?;
    Ok(out)
}

pub fn decode_input(data: &[u8]) -> Result<Input, String> {
    let raw = inflate(data, INPUT_MAX)?;
    let mut rd = Rd { b: &raw, p: 0 };
    if rd.take(4)? != IN_MAGIC || rd.u16()? != VERSION {
        return err("not a BSNI v1 input");
    }
    let mut inp = Input { x: rd.u16()?, y: rd.u16()?, h0: rd.u32()?, hours: rd.u16()?, start: rd.u32()?,
                          ..Default::default() };
    let (n, ns) = (rd.u16()? as usize, rd.u16()? as usize);
    check_window(&inp, n)?;
    let nrec = inp.catch() as usize + inp.hours as usize + SNOW_LOOKAHEAD;
    for _ in 0..n {
        let mut c = InCell { ci: rd.u16()?, cj: rd.u16()?, z_cell: rd.i16()?, zmin: rd.i16()?, zmax: rd.i16()?,
                             regime: rd.u8()?, clear_layer: rd.u8()?, ..Default::default() };
        c.today = get_obs(&mut rd)?;
        c.before = get_obs(&mut rd)?;
        c.clear = get_obs(&mut rd)?;
        c.forcing = Vec::with_capacity(nrec);
        for _ in 0..nrec {
            let mut r = [0i32; NF];
            for v in r.iter_mut() {
                *v = rd.f()?;
            }
            c.forcing.push(r);
        }
        inp.cells.push(c);
    }
    for _ in 0..ns {
        inp.seeds.push((rd.u16()?, rd.u16()?, rd.i16()?, rd.f()?));
    }
    rd.end()?;
    check_input(&inp)?;
    Ok(inp)
}

fn check_window(inp: &Input, n: usize) -> Result<(), String> {
    if inp.x >= SHARDS_X || inp.y >= SHARDS_Y {
        return err("shard outside the grid");
    }
    if inp.hours != WINDOW_HOURS {
        return err("hours is not the pack's window");
    }
    if inp.h0 % 6 != 0 || snowpack::h0_parse(&snowpack::h0_text(inp.h0)) != Some(inp.h0) {
        return err("H0 is not a GFS cycle");
    }
    if inp.start > inp.h0 || inp.catch() > COLD_CATCH {
        return err("start outside H0 - 240 .. H0");
    }
    if n > (SHARD_CELLS as usize).pow(2) {
        return err("too many cells");
    }
    Ok(())
}

fn day_of(h: u32) -> i64 {
    // hours since 1970 -> days since 1970 (UTC)
    (h / 24) as i64
}

fn check_obs(o: &Obs, h0: u32, what: &str) -> Result<(), String> {
    if o.day == 0 {
        if !o.counts.is_empty() || o.k0 != 0 {
            return err(format!("{what}: counts without a day"));
        }
        return Ok(());
    }
    let d = snowpack::ymd_day(o.day).ok_or_else(|| format!("snowpack_build: {what}: bad day"))?;
    if d > day_of(h0) || d < day_of(h0) - 3 {
        return err(format!("{what}: day not within 3 days before H0"));
    }
    if o.counts.is_empty() || o.counts.len() > OBS_ROWS_MAX || !(-200..=200).contains(&o.k0)
        || o.counts.iter().any(|c| c.iter().any(|&v| v > OBS_COUNT_MAX)) {
        return err(format!("{what}: counts out of range"));
    }
    Ok(())
}

/// Everything an input must satisfy (fail closed: nothing is clamped or defaulted).
pub fn check_input(inp: &Input) -> Result<(), String> {
    check_window(inp, inp.cells.len())?;
    let nrec = inp.catch() as usize + inp.hours as usize + SNOW_LOOKAHEAD;
    let mut last: Option<(u16, u16)> = None;
    for c in &inp.cells {
        let at = format!("cell ({},{})", c.ci, c.cj);
        if c.ci >= CELLS_X || c.cj >= CELLS_Y || snowpack::shard_of(c.ci, c.cj) != (inp.x, inp.y) {
            return err(format!("{at} outside the shard"));
        }
        if last >= Some((c.cj, c.ci)) {
            return err(format!("{at} unsorted or repeated"));
        }
        last = Some((c.cj, c.ci));
        if [c.z_cell, c.zmin, c.zmax].iter().any(|z| !(Z_MIN..=Z_MAX).contains(z)) || c.zmin > c.zmax {
            return err(format!("{at} heights out of range"));
        }
        if c.regime > 4 || c.clear_layer as usize > snowpack::CLEAR_LAYERS.len()
            || (c.clear_layer == 0) != (c.clear.day == 0) {
            return err(format!("{at} regime or clear layer out of range"));
        }
        check_obs(&c.today, inp.h0, &at)?;
        check_obs(&c.before, inp.h0, &at)?;
        check_obs(&c.clear, inp.h0, &at)?;
        if c.before.day != 0 && (c.today.day == 0
            || snowpack::ymd_day(c.before.day).map(|d| d + 1) != snowpack::ymd_day(c.today.day)) {
            return err(format!("{at} IMS days not consecutive"));
        }
        if c.forcing.len() != nrec {
            return err(format!("{at} forcing length"));
        }
        for (i, r) in c.forcing.iter().enumerate() {
            for f in 0..NF {
                let v = r[f];
                let ok = if v == MISSING { F_MISSING_OK[f] && !REQUIRED.contains(&f) }
                         else { v >= F_RANGE[f].0 && v <= F_RANGE[f].1 };
                if !ok {
                    return err(format!("{at} record {i} field {f} out of range or missing"));
                }
            }
            if i > 0 {
                let p = &c.forcing[i - 1];
                // local hour: +1, or 0 / +2 at a daylight-saving change; month: the same or the next
                let dh = (r[F_HOUR] - p[F_HOUR]).rem_euclid(24);
                let dm = (r[F_MONTH] - p[F_MONTH]).rem_euclid(12);
                if dh > 2 || dm > 1 || (dm == 1 && r[F_HOUR] >= p[F_HOUR]) {
                    return err(format!("{at} record {i} hour or month jumps"));
                }
            }
        }
    }
    let mut last: Option<(u16, u16)> = None;
    for &(ci, cj, z, d) in &inp.seeds {
        let inside = ci < CELLS_X && cj < CELLS_Y && snowpack::shard_of(ci, cj) == (inp.x, inp.y);
        if ci >= CELLS_X || cj >= CELLS_Y || inside || last >= Some((cj, ci)) || !(Z_MIN..=Z_MAX).contains(&z)
            || (d != MISSING && !(F_RANGE[F_DEPTH].0..=F_RANGE[F_DEPTH].1).contains(&d))
            || ring_dist_to_shard(ci, cj, inp.x, inp.y) > SEED_RING {
            return err(format!("seed point ({ci},{cj}) out of range, unsorted or inside the shard"));
        }
        last = Some((cj, ci));
    }
    Ok(())
}

fn di_wrap(a: u16, b: u16) -> i32 {
    let d = (a as i32 - b as i32).abs();
    d.min(CELLS_X as i32 - d)
}

fn ring_dist(a: (u16, u16), b: (u16, u16)) -> i32 {
    di_wrap(a.0, b.0).max((a.1 as i32 - b.1 as i32).abs())
}

fn ring_dist_to_shard(ci: u16, cj: u16, x: u16, y: u16) -> i32 {
    let (lo_i, lo_j) = (x * SHARD_CELLS, y * SHARD_CELLS);
    let mut best = i32::MAX;
    for k in 0..SHARD_CELLS {
        best = best.min(di_wrap(ci, lo_i + k));
    }
    let j = cj as i32;
    let dj = if j < lo_j as i32 { lo_j as i32 - j } else { (j - (lo_j + SHARD_CELLS - 1) as i32).max(0) };
    best.max(dj)
}

/// A cold start's seed profile for a cell: (z_cell, the first record's depth) of every input cell and halo point
/// within the ring.
fn cold_profile(inp: &Input, c: &InCell) -> SeedProfile {
    let mut pts: Vec<(i32, i32)> = Vec::new();
    for o in &inp.cells {
        if ring_dist((c.ci, c.cj), (o.ci, o.cj)) <= SEED_RING {
            pts.push((o.z_cell as i32, o.forcing[0][F_DEPTH]));
        }
    }
    for &(ci, cj, z, d) in &inp.seeds {
        if ring_dist((c.ci, c.cj), (ci, cj)) <= SEED_RING {
            pts.push((z as i32, d));
        }
    }
    snowfield::seed_profile(&pts)
}

// ---------------------------------------------------------------------------------------------------------------------
// Carry (BSNC, private)

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CarryCell {
    pub ci: u16,
    pub cj: u16,
    pub k_lo: i16,
    /// Rows k_lo.. at the carry hour (ground and roads after the record before it, bins after its evaluation).
    pub rows: Vec<RowState>,
    /// (age 1..=HIST ascending, record) of the records before the carry hour with PRECIP > 0.
    pub hist: Vec<(u8, Rec)>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Carry {
    pub x: u16,
    pub y: u16,
    /// The hour the state enters (H0 + CARRY_AFTER of the build that wrote it).
    pub hour: u32,
    pub cells: Vec<CarryCell>,
}

fn rec_ok(r: &Rec) -> bool {
    (0..NF).all(|f| if r[f] == MISSING { F_MISSING_OK[f] && !REQUIRED.contains(&f) }
                    else { r[f] >= F_RANGE[f].0 && r[f] <= F_RANGE[f].1 })
}

fn check_carry(c: &Carry) -> Result<(), String> {
    if c.x >= SHARDS_X || c.y >= SHARDS_Y || c.cells.len() > (SHARD_CELLS as usize).pow(2) {
        return err("carry outside the grid");
    }
    let mut last: Option<(u16, u16)> = None;
    for cc in &c.cells {
        if cc.ci >= CELLS_X || cc.cj >= CELLS_Y || snowpack::shard_of(cc.ci, cc.cj) != (c.x, c.y)
            || last >= Some((cc.cj, cc.ci)) {
            return err("carry cell outside its shard or unsorted");
        }
        last = Some((cc.cj, cc.ci));
        if cc.rows.is_empty() || cc.rows.len() > MAX_ROWS || !(-200..=200).contains(&cc.k_lo) {
            return err("carry rows out of range");
        }
        for s in &cc.rows {
            snowpack::check_state(s)?;
        }
        let mut age = 0u8;
        for (a, r) in &cc.hist {
            if *a <= age || *a as usize > HIST || !rec_ok(r) || r[F_PRECIP] <= 0 {
                return err("carry history out of range");
            }
            age = *a;
        }
    }
    Ok(())
}

pub fn encode_carry(c: &Carry) -> Result<Vec<u8>, String> {
    check_carry(c)?;
    let mut w = Wr::default();
    w.0.extend_from_slice(&CARRY_MAGIC);
    w.u16(VERSION);
    w.u16(c.x);
    w.u16(c.y);
    w.u32(c.hour);
    w.u16(c.cells.len() as u16);
    for cc in &c.cells {
        w.u16(cc.ci);
        w.u16(cc.cj);
        w.i16(cc.k_lo);
        w.u8(cc.rows.len() as u8);
        for s in &cc.rows {
            put_state(&mut w, s);
        }
        w.u8(cc.hist.len() as u8);
        for (a, r) in &cc.hist {
            w.u8(*a);
            for &v in r {
                w.f(v)?;
            }
        }
    }
    deflate(&w.0)
}

pub fn decode_carry(data: &[u8]) -> Result<Carry, String> {
    let raw = inflate(data, CARRY_MAX)?;
    let mut rd = Rd { b: &raw, p: 0 };
    if rd.take(4)? != CARRY_MAGIC || rd.u16()? != VERSION {
        return err("not a BSNC v1 carry");
    }
    let mut c = Carry { x: rd.u16()?, y: rd.u16()?, hour: rd.u32()?, cells: Vec::new() };
    let n = rd.u16()? as usize;
    if n > (SHARD_CELLS as usize).pow(2) {
        return err("too many carry cells");
    }
    for _ in 0..n {
        let mut cc = CarryCell { ci: rd.u16()?, cj: rd.u16()?, k_lo: rd.i16()?, ..Default::default() };
        let nr = rd.u8()? as usize;
        if nr == 0 || nr > MAX_ROWS {
            return err("carry rows out of range");
        }
        for _ in 0..nr {
            cc.rows.push(get_state(&mut rd)?);
        }
        let nh = rd.u8()? as usize;
        if nh > HIST {
            return err("carry history too long");
        }
        for _ in 0..nh {
            let a = rd.u8()?;
            let mut r = [0i32; NF];
            for v in r.iter_mut() {
                *v = rd.f()?;
            }
            cc.hist.push((a, r));
        }
        c.cells.push(cc);
    }
    rd.end()?;
    check_carry(&c)?;
    Ok(c)
}

// ---------------------------------------------------------------------------------------------------------------------
// The kernel, hour by hour

struct RowRun {
    k: i32,
    site: snow::Site,
    g: [Ground; 3],
    roads: [Road; ROADS],
    /// h.snow of the last HIST records; the oldest at index r % HIST while record r is stepped.
    ring: [i64; HIST],
    ring_sum: i64,
}

fn bins_of(prev: &[(i32, [BinState; 3])], k: i32) -> [BinState; 3] {
    prev.iter().find(|p| p.0 == k).map(|p| p.1).unwrap_or([BinState::NONE; 3])
}

/// The rows of a cell at its first record: cold (the ring's seed), from the carry (matched by row k; history from
/// the carry's records), or new (no snow). Returns the rows, the bin states and whether the carry did not fit.
fn init_rows(inp: &Input, c: &InCell, init: Option<&CarryCell>, cold: bool)
             -> (Vec<RowRun>, Vec<(i32, [BinState; 3])>, bool) {
    let lat_e2 = snowpack::lat_e2_of(c.cj);
    let (k_lo, n) = band_rows(c.zmin as i32, c.zmax as i32);
    let profile = if cold { Some(cold_profile(inp, c)) } else { None };
    let mismatch = !cold && init.map_or(true, |cc| cc.k_lo as i32 != k_lo || cc.rows.len() != n);
    let mut prev = Vec::new();
    let rows = (0..n).map(|i| {
        let k = k_lo + i as i32;
        let z = k * BAND_M;
        let site = band_site(z, c.z_cell as i32, lat_e2);
        let seed = profile.as_ref().map_or(0, |p| snowfield::seed_at(p, z as i64));
        let mut rr = RowRun { k, site, g: [Ground::seed(seed, 0); 3], roads: [Road::default(); ROADS],
                              ring: [0; HIST], ring_sum: 0 };
        if let (Some(cc), false) = (init, cold) {
            let j = k - cc.k_lo as i32;
            if j >= 0 && (j as usize) < cc.rows.len() {
                let s = &cc.rows[j as usize];
                rr.g = s.ground;
                rr.roads = s.roads;
                prev.push((k, s.bins));
            }
            for (a, r) in &cc.hist {
                let s = snow::downscale(r, &site).snow;
                rr.ring[HIST - *a as usize] = s;
                rr.ring_sum += s;
            }
        }
        rr
    }).collect();
    (rows, prev, mismatch)
}

fn row_state(rr: &RowRun, prev: &[(i32, [BinState; 3])]) -> RowState {
    RowState { ground: rr.g, bins: bins_of(prev, rr.k), roads: rr.roads }
}

fn t_row(row: &[i64; snowfield::ROW_COLS]) -> [u8; ROW_VALS] {
    [row[1], row[2], row[3], row[4], row[5], row[6]].map(|v| v as u8)
}

fn fuse(c: &InCell, k_lo: i32, runs: &[BandRun], prev: &[(i32, [BinState; 3])])
        -> (Vec<[i64; snowfield::ROW_COLS]>, Vec<(i32, [BinState; 3])>) {
    snowfield::fuse_table(k_lo, runs, &c.today.counts, c.today.k0, &c.before.counts, c.before.k0, &c.clear.counts,
                          c.clear.k0, prev, &Fusion::DEFAULT)
}

/// The carry's history at record r of the input: records r - 1 .. r - HIST with snow possible (from the input, or
/// before it from the incoming carry's history).
fn hist_at(c: &InCell, init: Option<&CarryCell>, r: usize) -> Vec<(u8, Rec)> {
    let mut out = Vec::new();
    for age in 1..=HIST {
        let rec = if age <= r { Some(c.forcing[r - age]) } else {
            init.and_then(|cc| cc.hist.iter().find(|h| h.0 as usize == age - r).map(|h| h.1))
        };
        if let Some(rec) = rec {
            if rec[F_PRECIP] != MISSING && rec[F_PRECIP] > 0 {
                out.push((age as u8, rec));
            }
        }
    }
    out
}

fn is_present(cell: &snowpack::Cell, c: &InCell, snowing: bool) -> bool {
    snowing || cell.rows.iter().any(|h| h.iter().any(|v| v[0] > 0 || v[2] > 0))
        || cell.state.iter().any(|s| s.ground.iter().any(|g| g.swe > 0) || s.bins.iter().any(|b| b.bin > 0)
            || s.roads.iter().any(|r| r.loose > 0 || r.edge > 0 || r.packed > 0 || r.ice > 0 || r.frost > 0
                                      || r.banks > 0))
        || c.today.counts.iter().any(|v| v[1] > 0 || v[3] > 0)
}

/// IMS today against the model at hour 0: (agreeing, compared) over the rows and columns IMS resolves.
fn agreement(cell: &snowpack::Cell, c: &InCell) -> (u64, u64) {
    let (mut agree, mut n) = (0, 0);
    if let Some(h0) = cell.rows.first() {
        for (i, v) in h0.iter().enumerate() {
            let k = cell.k_lo as i32 + i as i32;
            for col in 0..2 {
                let k0 = c.today.k0 + Fusion::DEFAULT.shift_rows;
                if let Some(share) = snowfield::obs_share(&c.today.counts, k0, k, col, None) {
                    n += 1;
                    agree += ((share >= 500) == (v[2 * col] >= 4)) as u64;
                }
            }
        }
    }
    (agree, n)
}

pub struct CellRun {
    pub cell: snowpack::Cell,
    pub carry: CarryCell,
    pub present: bool,
    pub mismatch: bool,
    /// Evaluations where a bin was pending (settling exercised).
    pub settling: u64,
}

/// One cell of a build: every hour from the input's first record, the shard's parts and the carry.
fn run_cell(inp: &Input, c: &InCell, init: Option<&CarryCell>, cold: bool) -> CellRun {
    let (catch, hours) = (inp.catch() as usize, inp.hours as usize);
    let (k_lo, n) = band_rows(c.zmin as i32, c.zmax as i32);
    let recs: Vec<&[i32]> = c.forcing.iter().map(|r| &r[..]).collect();
    let (mut rows, mut prev, mismatch) = init_rows(inp, c, init, cold);
    let (mut s_state, mut carry_rows, mut carry_hist) = (Vec::new(), Vec::new(), Vec::new());
    let mut t_rows = Vec::with_capacity(hours);
    let (mut snowing, mut settling) = (false, 0);
    let mut runs = Vec::with_capacity(n);
    for r in 0..catch + hours {
        if r == catch {
            s_state = rows.iter().map(|rr| row_state(rr, &prev)).collect();
        }
        if r == catch + CARRY_AFTER as usize {
            carry_rows = rows.iter().map(|rr| row_state(rr, &prev)).collect();
            carry_hist = hist_at(c, init, r);
        }
        runs.clear();
        for rr in rows.iter_mut() {
            let h = step_band(&mut rr.g, recs[r], &rr.site);
            snowpack::step_roads(&mut rr.roads, &recs, r, &rr.site, c.regime as i64);
            let fresh = rr.ring_sum + h.snow;
            rr.ring_sum += h.snow - rr.ring[r % HIST];
            rr.ring[r % HIST] = h.snow;
            runs.push(BandRun { depth: [rr.g[0].depth(), rr.g[1].depth(), rr.g[2].depth()],
                                age: rr.g[0].age.min(rr.g[1].age) as i64, fresh });
            snowing |= r >= catch && h.snow > 0;
        }
        let (t, st) = fuse(c, k_lo, &runs, &prev);
        settling += st.iter().any(|s| s.1.iter().any(|b| b.cand >= 0)) as u64;
        prev = st;
        if r >= catch {
            t_rows.push(t.iter().map(t_row).collect::<Vec<_>>());
        }
    }
    for rec in &recs[catch + hours..] {
        snowing |= rows.iter().any(|rr| snow::downscale(rec, &rr.site).snow > 0);
    }
    let cell = out_cell(inp, c, k_lo, t_rows, s_state);
    let present = is_present(&cell, c, snowing);
    let carry = CarryCell { ci: c.ci, cj: c.cj, k_lo: k_lo as i16, rows: carry_rows, hist: carry_hist };
    CellRun { cell, carry, present, mismatch, settling }
}

fn out_cell(inp: &Input, c: &InCell, k_lo: i32, rows: Vec<Vec<[u8; ROW_VALS]>>, state: Vec<RowState>)
            -> snowpack::Cell {
    let catch = inp.catch() as usize;
    snowpack::Cell { ci: c.ci, cj: c.cj, z_cell: c.z_cell, zmin: c.zmin, zmax: c.zmax, k_lo: k_lo as i16,
                     regime: c.regime, ims_day: c.today.day, ims_before: c.before.day, clear_day: c.clear.day,
                     clear_layer: c.clear_layer, rows, state,
                     forcing: c.forcing[catch..catch + inp.hours as usize + SNOW_LOOKAHEAD].to_vec() }
}

/// finish's independent re-step of one cell, row-major (each row through every record, then the evaluations), with
/// `fresh` summed directly over a list of every record's snow (no ring). Returns the cell and its present flag.
fn rebuild_cell(inp: &Input, c: &InCell, init: Option<&CarryCell>, cold: bool) -> (snowpack::Cell, bool) {
    let (catch, hours) = (inp.catch() as usize, inp.hours as usize);
    let (k_lo, n) = band_rows(c.zmin as i32, c.zmax as i32);
    let recs: Vec<&[i32]> = c.forcing.iter().map(|r| &r[..]).collect();
    let (rows0, prev0, _) = init_rows(inp, c, init, cold);
    let nev = catch + hours;
    let mut runs = vec![vec![BandRun::default(); n]; nev];
    let mut s_partial = Vec::with_capacity(n);
    let mut snowing = false;
    for (i, rr) in rows0.iter().enumerate() {
        let (mut g, mut roads) = (rr.g, rr.roads);
        // snows[j] is record j - HIST's snow (the first HIST from the carry's history)
        let mut snows = vec![0i64; HIST + recs.len()];
        if let (Some(cc), false) = (init, cold) {
            for (a, rec) in &cc.hist {
                snows[HIST - *a as usize] = snow::downscale(rec, &rr.site).snow;
            }
        }
        for (r, rec) in recs.iter().enumerate() {
            snows[HIST + r] = snow::downscale(rec, &rr.site).snow;
            snowing |= r >= catch && snows[HIST + r] > 0;
        }
        for r in 0..nev {
            if r == catch {
                s_partial.push((g, roads));
            }
            step_band(&mut g, recs[r], &rr.site);
            snowpack::step_roads(&mut roads, &recs, r, &rr.site, c.regime as i64);
            let fresh: i64 = snows[r..=r + HIST].iter().sum();
            runs[r][i] = BandRun { depth: [g[0].depth(), g[1].depth(), g[2].depth()],
                                   age: g[0].age.min(g[1].age) as i64, fresh };
        }
    }
    let mut prev = prev0;
    let mut s_bins = Vec::new();
    let mut t_rows = Vec::with_capacity(hours);
    for (r, run) in runs.iter().enumerate() {
        if r == catch {
            s_bins = prev.clone();
        }
        let (t, st) = fuse(c, k_lo, run, &prev);
        prev = st;
        if r >= catch {
            t_rows.push(t.iter().map(t_row).collect::<Vec<_>>());
        }
    }
    let state = rows0.iter().zip(s_partial).map(|(rr, (g, roads))| {
        RowState { ground: g, bins: bins_of(&s_bins, rr.k), roads }
    }).collect();
    let cell = out_cell(inp, c, k_lo, t_rows, state);
    let present = is_present(&cell, c, snowing);
    (cell, present)
}

// ---------------------------------------------------------------------------------------------------------------------
// One shard

#[derive(Debug)]
pub struct Built {
    pub x: u16,
    pub y: u16,
    /// The BSNP file, or None when no cell is present.
    pub shard: Option<Vec<u8>>,
    pub carry: Vec<u8>,
    pub stats: String,
    pub settling: u64,
}

fn find_carry(c: &Carry, ci: u16, cj: u16) -> Option<&CarryCell> {
    c.cells.binary_search_by_key(&(cj, ci), |cc| (cc.cj, cc.ci)).ok().map(|i| &c.cells[i])
}

fn opt_hex(v: Option<[u8; 32]>) -> String {
    v.map_or("null".into(), |s| format!("\"{}\"", snowpack::hex(&s)))
}

/// A shard from its input and the previous build's carry (None: a cold start). Fails closed: an error writes nothing.
pub fn build_shard(input: &[u8], carry: Option<&[u8]>) -> Result<Built, String> {
    let inp = decode_input(input)?;
    let prev = carry.map(decode_carry).transpose()?;
    let catch = inp.catch();
    let cold = prev.is_none();
    if let Some(p) = &prev {
        if catch > CATCH_MAX {
            return err(format!("catch-up of {catch} h over {CATCH_MAX}"));
        }
        if (p.x, p.y) != (inp.x, inp.y) || p.hour != inp.start {
            return err("carry is not this shard's at the input's start");
        }
    } else if catch != COLD_CATCH {
        return err(format!("a cold start needs {COLD_CATCH} h of records, has {catch}"));
    }
    let (mut cells, mut carry_cells) = (Vec::new(), Vec::with_capacity(inp.cells.len()));
    let (mut mismatch, mut agree, mut agree_rows, mut settling) = (0usize, 0u64, 0u64, 0u64);
    for c in &inp.cells {
        let init = prev.as_ref().and_then(|p| find_carry(p, c.ci, c.cj));
        let run = run_cell(&inp, c, init, cold);
        mismatch += run.mismatch as usize;
        settling += run.settling;
        let (a, n) = agreement(&run.cell, c);
        agree += a;
        agree_rows += n;
        if run.present {
            cells.push(run.cell);
        }
        carry_cells.push(run.carry);
    }
    if let Some(p) = &prev {
        mismatch += p.cells.iter().filter(|cc| {
            inp.cells.binary_search_by_key(&(cc.cj, cc.ci), |c| (c.cj, c.ci)).is_err()
        }).count();
        if mismatch * 1000 > inp.cells.len().max(1) * MISMATCH_PERMILLE {
            return err(format!("{mismatch} carry cells do not match the input's"));
        }
    }
    let present = cells.len();
    let shard = if cells.is_empty() { None } else {
        let s = snowpack::Shard { x: inp.x, y: inp.y, h0: inp.h0, hours: inp.hours, cells };
        let file = snowpack::encode_shard(&s, snowpack::ZSTD_LEVEL)?;
        if file.len() > SHARD_MAX {
            return err("shard over its size cap");
        }
        Some(file)
    };
    let carry_out = encode_carry(&Carry { x: inp.x, y: inp.y, hour: inp.h0 + CARRY_AFTER, cells: carry_cells })?;
    let sha = |b: &[u8]| snowpack::sha256(b);
    let stats = format!(
        "{{\"x\":{},\"y\":{},\"h0\":\"{}\",\"start\":{},\"catch\":{catch},\"cold\":{cold},\"cells\":{},\
         \"present\":{present},\"mismatch\":{mismatch},\"agree\":{agree},\"agree_rows\":{agree_rows},\
         \"settling\":{settling},\"input_sha256\":\"{}\",\"carry_in_sha256\":{},\"carry_sha256\":\"{}\",\
         \"shard_size\":{},\"shard_sha256\":{}}}\n",
        inp.x, inp.y, snowpack::h0_text(inp.h0), inp.start, inp.cells.len(), snowpack::hex(&sha(input)),
        opt_hex(carry.map(sha)), snowpack::hex(&sha(&carry_out)), shard.as_ref().map_or(0, |s| s.len()),
        opt_hex(shard.as_deref().map(sha)));
    Ok(Built { x: inp.x, y: inp.y, shard, carry: carry_out, stats, settling })
}

fn xy_path(dir: &Path, x: u16, y: u16, ext: &str) -> PathBuf {
    dir.join(x.to_string()).join(format!("{y}.{ext}"))
}

fn write_file(p: &Path, b: &[u8]) -> Result<(), String> {
    if let Some(d) = p.parent() {
        std::fs::create_dir_all(d).map_err(|e| format!("snowpack_build: {}: {e}", d.display()))?;
    }
    std::fs::write(p, b).map_err(|e| format!("snowpack_build: {}: {e}", p.display()))
}

fn read_file(p: &Path, cap: usize) -> Result<Vec<u8>, String> {
    let len = std::fs::metadata(p).map_err(|e| format!("snowpack_build: {}: {e}", p.display()))?.len();
    if len > cap as u64 {
        return err(format!("{} over its size cap", p.display()));
    }
    std::fs::read(p).map_err(|e| format!("snowpack_build: {}: {e}", p.display()))
}

fn remove(p: &Path) {
    let _ = std::fs::remove_file(p);
}

/// `shard`: the outputs of one input under `out`. The stats file goes last; a failure leaves none of the three.
pub fn shard_cmd(input: &Path, carry: Option<&Path>, out: &Path) -> Result<Built, String> {
    let ib = read_file(input, INPUT_MAX)?;
    let cb = carry.map(|p| read_file(p, CARRY_MAX)).transpose()?;
    // (x, y) from the header before anything is checked, to clear stale outputs
    let built = match build_shard(&ib, cb.as_deref()) {
        Ok(b) => b,
        Err(e) => {
            if let Ok(inp) = inflate(&ib, INPUT_MAX) {
                if inp.len() >= 10 {
                    let (x, y) = (u16::from_le_bytes([inp[6], inp[7]]), u16::from_le_bytes([inp[8], inp[9]]));
                    for (d, ext) in [(out.to_path_buf(), "bsp"), (out.join("carry"), "bsc"), (out.join("stats"), "json")] {
                        remove(&xy_path(&d, x, y, ext));
                    }
                }
            }
            return Err(e);
        }
    };
    let (x, y) = (built.x, built.y);
    remove(&xy_path(&out.join("stats"), x, y, "json"));
    match &built.shard {
        Some(s) => write_file(&xy_path(out, x, y, "bsp"), s)?,
        None => remove(&xy_path(out, x, y, "bsp")),
    }
    write_file(&xy_path(&out.join("carry"), x, y, "bsc"), &built.carry)?;
    write_file(&xy_path(&out.join("stats"), x, y, "json"), built.stats.as_bytes())?;
    Ok(built)
}

// ---------------------------------------------------------------------------------------------------------------------
// The whole build

/// The three kernel goldens (snow, snowfield, snowpack selftests), as server/tests check them.
pub fn goldens() -> Result<(), String> {
    let got = [snow::selftest(1, 10000), snowfield::selftest(1, 24), snowpack::selftest(1, 6)];
    if got != [GOLD_SNOW, GOLD_SNOWFIELD, GOLD_SNOWPACK] {
        return err(format!("kernel goldens differ: {got:?}"));
    }
    Ok(())
}

#[derive(Default)]
pub struct Report {
    pub good: bool,
    pub build: Option<String>,
    pub error: Option<String>,
    pub shards_in: u64,
    pub shards_out: u64,
    pub cells: u64,
    pub present: u64,
    pub bytes: u64,
    pub agree: u64,
    pub agree_rows: u64,
    pub rebuilt: u64,
    pub cold_start: bool,
    pub goldens: bool,
}

impl Report {
    fn json(&self, h0: u32) -> String {
        let s = |v: &Option<String>| v.as_ref().map_or("null".into(), |t| serde_json::Value::from(t.as_str()).to_string());
        format!("{{\"good\":{},\"build\":{},\"h0\":\"{}\",\"error\":{},\"shards_in\":{},\"shards_out\":{},\
                 \"cells\":{},\"present\":{},\"bytes\":{},\"agree\":{},\"agree_rows\":{},\"rebuilt\":{},\
                 \"cold_start\":{},\"goldens\":{}}}\n",
                self.good, s(&self.build), snowpack::h0_text(h0), s(&self.error), self.shards_in, self.shards_out,
                self.cells, self.present, self.bytes, self.agree, self.agree_rows, self.rebuilt, self.cold_start,
                self.goldens)
    }
}

fn stat_u64(v: &serde_json::Value, k: &str) -> Result<u64, String> {
    v.get(k).and_then(|x| x.as_u64()).ok_or_else(|| format!("snowpack_build: stats without {k}"))
}

fn stat_sha(v: &serde_json::Value, k: &str) -> Result<Option<[u8; 32]>, String> {
    match v.get(k) {
        Some(serde_json::Value::Null) => Ok(None),
        Some(serde_json::Value::String(s)) => snowpack::unhex32(s).map(Some).ok_or_else(|| format!("snowpack_build: bad {k}")),
        _ => err(format!("stats without {k}")),
    }
}

pub struct FinishArgs<'a> {
    pub out: &'a Path,
    pub h0: u32,
    pub code_ref: &'a str,
    pub sources: Vec<(String, [u8; 32])>,
    pub inputs_dir: &'a Path,
    pub carry_dir: Option<&'a Path>,
    pub goldens: bool,
}

/// `finish`: validates every shard of the build (fail closed) and writes manifest.json when good; validation.json
/// is written either way (J4 counts the good ones before the cdn.json key).
pub fn finish(a: &FinishArgs) -> Report {
    remove(&a.out.join("manifest.json"));
    remove(&a.out.join("validation.json"));
    let mut rep = Report::default();
    if let Err(e) = finish_checks(a, &mut rep) {
        rep.good = false;
        rep.build = None;
        rep.error = Some(e);
    }
    let _ = write_file(&a.out.join("validation.json"), rep.json(a.h0).as_bytes());
    rep
}

fn finish_checks(a: &FinishArgs, rep: &mut Report) -> Result<(), String> {
    use sha2::{Digest, Sha256};
    if a.goldens {
        goldens()?;
        rep.goldens = true;
    }
    let (mut bsni, mut bsnc) = (Sha256::new(), Sha256::new());
    let mut refs = Vec::new();
    let mut picks: Vec<([u8; 8], u16, u16, u16, u16)> = Vec::new();
    for y in 0..SHARDS_Y {
        for x in 0..SHARDS_X {
            let ip = xy_path(a.inputs_dir, x, y, "bsi");
            if !ip.exists() {
                continue;
            }
            rep.shards_in += 1;
            let ib = read_file(&ip, INPUT_MAX)?;
            let inp = decode_input(&ib)?;
            if inp.h0 != a.h0 || (inp.x, inp.y) != (x, y) {
                return err(format!("input {x}/{y} is not this build's"));
            }
            let sp = xy_path(&a.out.join("stats"), x, y, "json");
            let st: serde_json::Value = serde_json::from_slice(&read_file(&sp, 1 << 16)?)
                .map_err(|e| format!("snowpack_build: stats {x}/{y}: {e}"))?;
            if stat_sha(&st, "input_sha256")? != Some(snowpack::sha256(&ib))
                || st.get("h0").and_then(|v| v.as_str()) != Some(snowpack::h0_text(a.h0).as_str()) {
                return err(format!("stats {x}/{y} are not this input's"));
            }
            let cold = st.get("cold").and_then(|v| v.as_bool()).ok_or("snowpack_build: stats without cold")?;
            rep.cold_start |= cold;
            let carry_in = stat_sha(&st, "carry_in_sha256")?;
            bsni.update(format!("{x} {y} {}\n", snowpack::hex(&snowpack::sha256(&ib))));
            bsnc.update(format!("{x} {y} {}\n", carry_in.map_or("none".into(), |s| snowpack::hex(&s))));
            if cold != carry_in.is_none() {
                return err(format!("stats {x}/{y}: cold start and carry disagree"));
            }
            let cb = match carry_in {
                None => None,
                Some(want) => {
                    let d = a.carry_dir.ok_or("snowpack_build: a warm build needs --carry-dir")?;
                    let b = read_file(&xy_path(d, x, y, "bsc"), CARRY_MAX)?;
                    if snowpack::sha256(&b) != want {
                        return err(format!("carry {x}/{y} is not the one the shard used"));
                    }
                    Some(b)
                }
            };
            let co = read_file(&xy_path(&a.out.join("carry"), x, y, "bsc"), CARRY_MAX)?;
            if stat_sha(&st, "carry_sha256")? != Some(snowpack::sha256(&co)) {
                return err(format!("carry out {x}/{y} differs from its stats"));
            }
            let cout = decode_carry(&co)?;
            if cout.hour != a.h0 + CARRY_AFTER || cout.cells.len() != inp.cells.len() {
                return err(format!("carry out {x}/{y} not the build's"));
            }
            let pp = xy_path(a.out, x, y, "bsp");
            let shard = match stat_sha(&st, "shard_sha256")? {
                None => {
                    if pp.exists() {
                        return err(format!("shard {x}/{y} present without stats"));
                    }
                    None
                }
                Some(want) => {
                    let b = read_file(&pp, SHARD_MAX)?;
                    if snowpack::sha256(&b) != want || b.len() as u64 != stat_u64(&st, "shard_size")? {
                        return err(format!("shard {x}/{y} differs from its stats"));
                    }
                    let s = snowpack::decode_shard_unhashed(&b, x, y, a.h0, WINDOW_HOURS)?;
                    rep.present += s.cells.len() as u64;
                    rep.bytes += b.len() as u64;
                    refs.push(snowpack::ShardRef { x, y, size: b.len() as u32, sha256: want });
                    Some(s)
                }
            };
            if stat_u64(&st, "present")? != shard.as_ref().map_or(0, |s| s.cells.len() as u64) {
                return err(format!("stats {x}/{y}: present count differs from the shard"));
            }
            rep.cells += inp.cells.len() as u64;
            rep.agree += stat_u64(&st, "agree")?;
            rep.agree_rows += stat_u64(&st, "agree_rows")?;
            for c in &inp.cells {
                let key = snowpack::sha256(format!("{}:{}:{}", a.h0, c.ci, c.cj).as_bytes());
                picks.push((key[..8].try_into().unwrap(), x, y, c.ci, c.cj));
            }
            let _ = cb;
        }
    }
    if rep.shards_in == 0 {
        return err("no inputs");
    }
    if rep.bytes > BUILD_MAX {
        return err("build over its size cap");
    }
    if rep.agree_rows >= AGREE_MIN_ROWS && rep.agree * 1000 < AGREE_PERMILLE * rep.agree_rows {
        return err(format!("IMS agreement {} of {} under {AGREE_PERMILLE} permille", rep.agree, rep.agree_rows));
    }
    picks.sort();
    picks.truncate(REBUILD_CELLS);
    picks.sort_by_key(|p| (p.2, p.1, p.4, p.3));
    for &(_, x, y, ci, cj) in &picks {
        let inp = decode_input(&read_file(&xy_path(a.inputs_dir, x, y, "bsi"), INPUT_MAX)?)?;
        let carry = match a.carry_dir {
            Some(d) if xy_path(d, x, y, "bsc").exists() && inp.catch() != COLD_CATCH => {
                Some(decode_carry(&read_file(&xy_path(d, x, y, "bsc"), CARRY_MAX)?)?)
            }
            _ => None,
        };
        let c = inp.cells.iter().find(|c| (c.ci, c.cj) == (ci, cj)).ok_or("snowpack_build: rebuild cell")?;
        let init = carry.as_ref().and_then(|p| find_carry(p, ci, cj));
        let (cell, present) = rebuild_cell(&inp, c, init, carry.is_none());
        let pp = xy_path(a.out, x, y, "bsp");
        let got = if pp.exists() {
            let s = snowpack::decode_shard_unhashed(&read_file(&pp, SHARD_MAX)?, x, y, a.h0, WINDOW_HOURS)?;
            s.cell(ci, cj).cloned()
        } else {
            None
        };
        if got != if present { Some(cell) } else { None } {
            return err(format!("cell ({ci},{cj}) rebuilt differently"));
        }
        rep.rebuilt += 1;
    }
    refs.sort_by_key(|r| (r.x, r.y));
    rep.shards_out = refs.len() as u64;
    let build = snowpack::id_for_inventory(a.h0, &refs);
    let mut inputs = a.sources.clone();
    if inputs.iter().any(|s| s.0 == "bsni" || s.0 == "bsnc") {
        return err("sources may not name bsni or bsnc");
    }
    inputs.push(("bsni".into(), bsni.finalize().into()));
    inputs.push(("bsnc".into(), bsnc.finalize().into()));
    inputs.sort();
    let m = snowpack::Manifest { build: build.clone(), h0: a.h0, hours: WINDOW_HOURS, cold_start: rep.cold_start,
                                 code_ref: a.code_ref.into(), inputs, shards: refs };
    let mb = snowpack::encode_manifest(&m)?;
    rep.good = true;
    rep.build = Some(build);
    write_file(&a.out.join("manifest.json"), &mb)?;
    Ok(())
}

/// --sources: one "name sha256hex" per line (the GFS, IMS and GIBS inputs J2a logged).
fn parse_sources(text: &str) -> Result<Vec<(String, [u8; 32])>, String> {
    let mut out = Vec::new();
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        let mut it = line.split_whitespace();
        match (it.next(), it.next().and_then(snowpack::unhex32), it.next()) {
            (Some(n), Some(s), None) => out.push((n.to_string(), s)),
            _ => return err(format!("bad sources line {line:?}")),
        }
    }
    Ok(out)
}

fn metadata() -> String {
    use sha2::{Digest, Sha256};
    let mut code = Sha256::new();
    for source in [include_str!("../snow.rs"), include_str!("../snowfield.rs"), include_str!("../snowobs.rs"),
                   include_str!("../snowpack.rs"), include_str!("snowpack_build.rs")] {
        code.update(source.replace("\r\n", "\n").as_bytes());
        code.update([0]);
    }
    format!("{{\"format\":\"BSNP-v{}\",\"carry\":\"BSNC-v{VERSION}\",\"input\":\"BSNI-v{VERSION}\",\
             \"kernel_sha256\":\"{:x}\",\"zstd\":\"{}\"}}", snowpack::FORMAT, code.finalize(),
            zstd::zstd_safe::version_string())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let opt = |k: &str| args.iter().position(|a| a == k).and_then(|i| args.get(i + 1)).map(|s| s.as_str());
    let res: Result<(), String> = match args.first().map(|s| s.as_str()) {
        Some("metadata") => {
            println!("{}", metadata());
            Ok(())
        }
        Some("selftest") => goldens().map(|_| println!("goldens ok")),
        Some("shard") => match (opt("--input"), opt("--out")) {
            (Some(i), Some(o)) => shard_cmd(Path::new(i), opt("--carry").map(Path::new), Path::new(o)).map(|_| ()),
            _ => err("shard --input X.bsi [--carry PREV.bsc] --out DIR"),
        },
        Some("finish") => (|| {
            let (out, h0, code_ref, sources, inputs) = match (opt("--out"), opt("--h0"), opt("--code-ref"),
                                                               opt("--sources"), opt("--inputs-dir")) {
                (Some(a), Some(b), Some(c), Some(d), Some(e)) => (a, b, c, d, e),
                _ => return err("finish --out DIR --h0 YYYYMMDDHH --code-ref REF --sources FILE --inputs-dir D \
                                 [--carry-dir D]"),
            };
            let h0 = snowpack::h0_parse(h0).ok_or("snowpack_build: bad --h0")?;
            let text = String::from_utf8(read_file(Path::new(sources), 1 << 20)?).map_err(|_| "snowpack_build: sources")?;
            let rep = finish(&FinishArgs { out: Path::new(out), h0, code_ref, sources: parse_sources(&text)?,
                                           inputs_dir: Path::new(inputs), carry_dir: opt("--carry-dir").map(Path::new),
                                           goldens: true });
            println!("{}", rep.json(h0).trim_end());
            if rep.good { Ok(()) } else { err(rep.error.unwrap_or_default()) }
        })(),
        _ => err("usage: snowpack_build shard|finish|selftest|metadata"),
    };
    if let Err(e) = res {
        eprintln!("{e}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod j2b_tests {
    use super::*;
    use crate::snow::{F_TD, F_TW, F_SNOWWE, F_WIND, F_SW, F_TSURF, F_ZFREEZE, F_RH, F_CLOUD};

    const H0: u32 = snowpack::SAMPLE_H0;
    const BASE: u32 = H0 - COLD_CATCH;
    const SX: u16 = 10;
    const SY: u16 = 8;
    /// (ci, cj, z_cell, zmin, zmax, regime), sorted by (cj, ci)
    const CELLS: [(u16, u16, i16, i16, i16, u8); 3] =
        [(161, 130, 800, 500, 1300, 2), (165, 130, 300, 100, 600, 0), (162, 133, 1800, 1400, 2400, 4)];
    const HALO: (u16, u16, i16, i32) = (159, 130, 600, 250);
    /// The chain: (H0, start) per build; the last after a 12 h gap.
    const CHAIN: [(u32, u32); 4] = [(H0, BASE), (H0 + 6, H0 + 6), (H0 + 12, H0 + 12), (H0 + 30, H0 + 18)];
    const LEN: usize = (H0 + 30 + 36 + 6 - BASE) as usize;

    fn ymd(h: u32) -> u32 {
        snowpack::h0_text(h)[..8].parse().unwrap()
    }

    /// A cell's records from BASE (snowpack::sample_records with a continuous local clock in January).
    fn series(k: usize) -> Vec<Rec> {
        let f = snowpack::sample_records(snowpack::sample_seed(77, k), LEN);
        f.chunks_exact(NF).enumerate().map(|(i, r)| {
            let mut rec: Rec = r.try_into().unwrap();
            rec[F_HOUR] = (i % 24) as i32;
            rec[F_MONTH] = 1;
            rec
        }).collect()
    }

    fn mixer(x: &mut u64, m: u64) -> u64 {
        *x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = *x;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        (z ^ (z >> 31)) % m
    }

    fn obs(x: &mut u64, day: u32, k0: i32, n: usize, snow: u64) -> Obs {
        Obs { day, k0, counts: (0..n).map(|_| [mixer(x, 6) as u32, mixer(x, snow) as u32, mixer(x, 6) as u32,
                                                mixer(x, snow) as u32]).collect() }
    }

    /// Build b's observations of cell k: today, the day before, the clear day (and its layer).
    fn cell_obs(b: usize, k: usize) -> (Obs, Obs, Obs, u8) {
        let (h0, _) = CHAIN[b];
        let mut x = (b * 31 + k) as u64;
        let (k_lo, n) = band_rows(CELLS[k].3 as i32, CELLS[k].4 as i32);
        let today = obs(&mut x, ymd(h0), k_lo - 2, n + 4, 8);
        let before = obs(&mut x, ymd(h0 - 24), k_lo - 2, n + 4, 5);
        let (clear, layer) = if b % 2 == 1 { (obs(&mut x, ymd(h0 - 48), k_lo - 1, n + 2, 9), 1) }
                             else { (Obs::default(), 0) };
        (today, before, clear, layer)
    }

    fn input(b: usize, all: &[Vec<Rec>]) -> Input {
        let (h0, start) = CHAIN[b];
        let cells = CELLS.iter().enumerate().map(|(k, &(ci, cj, z_cell, zmin, zmax, regime))| {
            let (today, before, clear, clear_layer) = cell_obs(b, k);
            let forcing = all[k][(start - BASE) as usize..(h0 + 42 - BASE) as usize].to_vec();
            InCell { ci, cj, z_cell, zmin, zmax, regime, clear_layer, today, before, clear, forcing }
        }).collect();
        Input { x: SX, y: SY, h0, hours: WINDOW_HOURS, start, cells, seeds: vec![HALO] }
    }

    fn flat(recs: &[Rec]) -> Vec<i32> {
        recs.iter().flat_map(|r| r.iter().copied()).collect()
    }

    /// The test's own seed profile of cell k (the ring, no wrap needed here).
    fn profile(k: usize, all: &[Vec<Rec>]) -> SeedProfile {
        let (ci, cj) = (CELLS[k].0 as i32, CELLS[k].1 as i32);
        let mut pts = Vec::new();
        for (o, c) in CELLS.iter().enumerate() {
            if (c.0 as i32 - ci).abs() <= 3 && (c.1 as i32 - cj).abs() <= 3 {
                pts.push((c.2 as i32, all[o][0][F_DEPTH]));
            }
        }
        if (HALO.0 as i32 - ci).abs() <= 3 && (HALO.1 as i32 - cj).abs() <= 3 {
            pts.push((HALO.2 as i32, HALO.3));
        }
        snowfield::seed_profile(&pts)
    }

    fn build_all() -> (Vec<Vec<Rec>>, Vec<Built>) {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let mut out: Vec<Built> = Vec::new();
        for b in 0..CHAIN.len() {
            let ib = encode_input(&input(b, &all)).unwrap();
            // the last build starts at the previous one's carry hour, 12 h before its H0 (two cycles missed)
            let carry = if b == 0 { None } else { Some(out[b - 1].carry.clone()) };
            let built = build_shard(&ib, carry.as_deref()).unwrap();
            out.push(built);
        }
        (all, out)
    }

    #[test]
    fn j2b_chain_equals_long_run() {
        let (all, builds) = build_all();
        // the chain's carry hours: build 1's H0 + 6 is build 2's start, ..., build 3's carry (H0 + 18) build 4's start
        assert_eq!(decode_carry(&builds[2].carry).unwrap().hour, CHAIN[3].1);
        assert!(builds.iter().map(|b| b.settling).sum::<u64>() > 0, "settling never had a pending bin");
        for (b, built) in builds.iter().enumerate() {
            let (h0, _) = CHAIN[b];
            let shard = snowpack::decode_shard_unhashed(built.shard.as_ref().unwrap(), SX, SY, h0, WINDOW_HOURS).unwrap();
            assert!(built.stats.contains("\"mismatch\":0"), "{}", built.stats);
            // who evaluated global hour t last before build b took over: the builds whose start is at or before t
            let owner = |t: usize| (0..b).rev().find(|&o| (CHAIN[o].1 - BASE) as usize <= t
                                                       && t < (CHAIN[o + 1].1 - BASE) as usize).unwrap_or(b);
            for (k, &(ci, cj, z_cell, zmin, zmax, regime)) in CELLS.iter().enumerate() {
                let cell = shard.cell(ci, cj).expect("snowy cell present");
                let f = flat(&all[k]);
                let recs = snow::rows(&f);
                let lat_e2 = snowpack::lat_e2_of(cj);
                let prof = profile(k, &all);
                let obs: Vec<_> = (0..=b).map(|o| cell_obs(o, k)).collect();
                let h0g = (h0 - BASE) as usize;
                let mut prev: Vec<(i32, [BinState; 3])> = Vec::new();
                for t in 0..h0g + WINDOW_HOURS as usize {
                    if t == h0g {
                        for (i, s) in cell.state.iter().enumerate() {
                            let kk = cell.k_lo as i32 + i as i32;
                            assert_eq!(s.bins, bins_of(&prev, kk), "build {b} cell {k} S bins row {i}");
                        }
                    }
                    let (today, before, clear, _) = &obs[if t < (CHAIN[b].1 - BASE) as usize { owner(t) } else { b }];
                    let (k_lo, rows, st, _) = snowfield::cell_table_with(
                        &f, t, z_cell as i32, lat_e2, zmin as i32, zmax as i32, &prof, &today.counts, today.k0,
                        &before.counts, before.k0, &clear.counts, clear.k0, &prev, &Fusion::DEFAULT);
                    prev = st;
                    if t >= h0g {
                        assert_eq!(k_lo, cell.k_lo as i32);
                        let want: Vec<[u8; ROW_VALS]> = rows.iter().map(t_row).collect();
                        assert_eq!(cell.rows[t - h0g], want, "build {b} cell {k} hour {}", t - h0g);
                    }
                }
                for (i, s) in cell.state.iter().enumerate() {
                    let z = (cell.k_lo as i32 + i as i32) * BAND_M;
                    let (g, _) = snowfield::run_band_state(&recs, h0g - 1, z, z_cell as i32, lat_e2,
                                                           snowfield::seed_at(&prof, z as i64));
                    assert_eq!(s.ground, g, "build {b} cell {k} S ground row {i}");
                    let site = band_site(z, z_cell as i32, lat_e2);
                    let mut roads = [Road::default(); ROADS];
                    for r in 0..h0g {
                        snowpack::step_roads(&mut roads, &recs, r, &site, regime as i64);
                    }
                    assert_eq!(s.roads, roads, "build {b} cell {k} S roads row {i}");
                }
                assert_eq!(cell.forcing, all[k][h0g..h0g + 42].to_vec());
            }
        }
    }

    #[test]
    fn j2b_deterministic_repeat() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let (i1, i2) = (encode_input(&input(0, &all)).unwrap(), encode_input(&input(0, &all)).unwrap());
        assert_eq!(i1, i2);
        let (a, b) = (build_shard(&i1, None).unwrap(), build_shard(&i2, None).unwrap());
        assert_eq!((a.shard.as_ref(), &a.carry, &a.stats), (b.shard.as_ref(), &b.carry, &b.stats));
        let i3 = encode_input(&input(1, &all)).unwrap();
        let (c, d) = (build_shard(&i3, Some(&a.carry)).unwrap(), build_shard(&i3, Some(&b.carry)).unwrap());
        assert_eq!((c.shard, c.carry, c.stats), (d.shard, d.carry, d.stats));
    }

    #[test]
    fn j2b_rebuild_path_agrees() {
        let (all, builds) = build_all();
        for b in [0, 3] {
            let inp = input(b, &all);
            let carry = if b == 0 { None } else { Some(decode_carry(&builds[2].carry).unwrap()) };
            let shard = snowpack::decode_shard_unhashed(builds[b].shard.as_ref().unwrap(), SX, SY, inp.h0,
                                                        WINDOW_HOURS).unwrap();
            for c in &inp.cells {
                let init = carry.as_ref().and_then(|p| find_carry(p, c.ci, c.cj));
                let (cell, present) = rebuild_cell(&inp, c, init, carry.is_none());
                assert!(present);
                assert_eq!(shard.cell(c.ci, c.cj), Some(&cell));
            }
        }
    }

    #[test]
    fn j2b_carry_round_trip() {
        let (_, builds) = build_all();
        let carry = decode_carry(&builds[1].carry).unwrap();
        assert_eq!(carry.cells.len(), CELLS.len());
        assert!(carry.cells.iter().any(|c| !c.hist.is_empty()));
        assert_eq!(encode_carry(&carry).unwrap(), builds[1].carry);
        let raw = inflate(&builds[1].carry, CARRY_MAX).unwrap();
        let bad = |f: &dyn Fn(&mut Vec<u8>)| {
            let mut r = raw.clone();
            f(&mut r);
            decode_carry(&deflate(&r).unwrap()).is_err()
        };
        assert!(!bad(&|_| {}));
        assert!(bad(&|r| r[0] = b'X'));
        assert!(bad(&|r| r.truncate(r.len() - 1)));
        assert!(bad(&|r| r.push(0)));
        assert!(bad(&|r| r[16 + 7 + 24] = 2)); // the first ground's crust
        assert!(bad(&|r| r[16 + 7 + 3] = 0x80)); // a negative swe
        let mut c2 = carry.clone();
        let cell = c2.cells.iter_mut().find(|c| c.hist.len() >= 2).unwrap();
        cell.hist.swap(0, 1);
        assert!(encode_carry(&c2).is_err());
        let mut c3 = carry.clone();
        c3.cells.iter_mut().find(|c| !c.hist.is_empty()).unwrap().hist[0].1[F_PRECIP] = 0;
        assert!(encode_carry(&c3).is_err());
        let mut c4 = carry.clone();
        c4.cells.swap(0, 1);
        assert!(encode_carry(&c4).is_err());
        let mut tail = builds[1].carry.clone();
        tail.push(0);
        assert!(decode_carry(&tail).is_err());
    }

    #[test]
    fn j2b_validation_rejects() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let base = input(0, &all);
        assert!(check_input(&base).is_ok());
        let bad = |f: &dyn Fn(&mut Input)| {
            let mut i = base.clone();
            f(&mut i);
            check_input(&i).is_err() && encode_input(&i).is_err()
        };
        // NaN: refused in the required fields, MISSING where the kernel has a default
        let mut phys = [0.0f64; NF];
        phys[F_HOUR] = 3.0;
        phys[F_MONTH] = 1.0;
        assert!(quantize_record(&phys).is_ok());
        for f in REQUIRED {
            let mut p = phys;
            p[f] = f64::NAN;
            assert!(quantize_record(&p).is_err(), "NaN field {f}");
        }
        let mut p = phys;
        p[F_TW] = f64::NAN;
        assert_eq!(quantize_record(&p).unwrap()[F_TW], MISSING);
        p[F_T2M] = 70.0;
        assert!(quantize_record(&p).is_err());
        p[F_T2M] = f64::INFINITY;
        assert!(quantize_record(&p).is_err());
        // ranges, MISSING, the clock
        assert!(bad(&|i| i.cells[0].forcing[5][F_T2M] = 7000));
        assert!(bad(&|i| i.cells[1].forcing[9][F_WIND] = -1));
        assert!(bad(&|i| i.cells[1].forcing[9][F_PRECIP] = MISSING));
        assert!(bad(&|i| i.cells[1].forcing[9][F_T2M] = MISSING));
        assert!(!bad(&|i| i.cells[1].forcing[9][F_TSURF] = MISSING));
        assert!(bad(&|i| i.cells[2].forcing[40][F_HOUR] = (i.cells[2].forcing[40][F_HOUR] + 5) % 24));
        assert!(bad(&|i| i.cells[2].forcing[40][F_MONTH] = 3));
        assert!(bad(&|i| { i.cells[0].forcing.pop(); }));
        // satellite days
        assert!(bad(&|i| i.cells[0].before.day = ymd(H0 - 72)));
        assert!(bad(&|i| { i.cells[0].today.day = ymd(H0 - 120); i.cells[0].before.day = ymd(H0 - 144); }));
        assert!(bad(&|i| i.cells[0].today.day = ymd(H0 + 24)));
        assert!(bad(&|i| i.cells[0].today.day = 20261131));
        assert!(bad(&|i| i.cells[0].clear_layer = 1));
        assert!(bad(&|i| { i.cells[0].today = Obs { day: 0, k0: 0, counts: vec![[1, 1, 1, 1]] }; }));
        assert!(bad(&|i| i.cells[0].today.counts[0][1] = OBS_COUNT_MAX + 1));
        // cells and seeds
        assert!(bad(&|i| i.cells.swap(0, 1)));
        assert!(bad(&|i| { let c = i.cells[0].clone(); i.cells.insert(0, c); }));
        assert!(bad(&|i| { i.cells[0].zmin = 1400; i.cells[0].zmax = 1300; }));
        assert!(bad(&|i| i.cells[0].z_cell = 9500));
        assert!(bad(&|i| i.cells[0].regime = 5));
        assert!(bad(&|i| i.cells[0].ci = 140));
        assert!(bad(&|i| i.seeds[0] = (161, 131, 500, 0)));
        assert!(bad(&|i| i.seeds[0] = (150, 130, 500, 0)));
        assert!(bad(&|i| i.seeds[0].3 = 40000));
        assert!(bad(&|i| i.h0 += 1));
        assert!(bad(&|i| i.hours = 24));
        // catch-up limits and the carry's hour
        let warm_long = { let mut i = input(1, &all); i.start = i.h0 - 174;
                          for c in i.cells.iter_mut() { c.forcing = all[0][..216].to_vec(); } i };
        let cold = build_shard(&encode_input(&base).unwrap(), None).unwrap();
        assert!(build_shard(&encode_input(&warm_long).unwrap(), Some(&cold.carry)).is_err());
        let b2 = encode_input(&input(2, &all)).unwrap();
        assert!(build_shard(&b2, Some(&cold.carry)).unwrap_err().contains("carry is not this shard's"));
        assert!(build_shard(&b2, None).unwrap_err().contains("cold start"));
        let other = Carry { x: SX + 1, ..decode_carry(&cold.carry).unwrap() };
        let mut moved = other.clone();
        for c in moved.cells.iter_mut() {
            c.ci += 16;
        }
        assert!(build_shard(&encode_input(&input(1, &all)).unwrap(), Some(&encode_carry(&moved).unwrap())).is_err());
        // a carry whose cells do not fit (over 1 %) fails a warm build
        let mut shifted = decode_carry(&cold.carry).unwrap();
        shifted.cells[0].k_lo += 1;
        assert!(build_shard(&encode_input(&input(1, &all)).unwrap(), Some(&encode_carry(&shifted).unwrap()))
            .unwrap_err().contains("do not match"));
        // the input file itself: trailing bytes, another magic
        let mut raw = inflate(&encode_input(&base).unwrap(), INPUT_MAX).unwrap();
        raw.push(0);
        assert!(decode_input(&deflate(&raw).unwrap()).is_err());
        raw.pop();
        raw[0] = b'Q';
        assert!(decode_input(&deflate(&raw).unwrap()).is_err());
    }

    fn dry(i: usize) -> Rec {
        let mut r = [0i32; NF];
        for (f, v) in [(F_T2M, 2000), (F_TD, 500), (F_TW, MISSING), (F_PRECIP, 0), (F_SNOWWE, 0), (F_WIND, 30),
                       (F_SW, 200), (F_TSURF, 2000), (F_ZFREEZE, 3000), (F_DEPTH, 0), (F_RH, 50),
                       (F_HOUR, (i % 24) as i32), (F_MONTH, 7), (F_CLOUD, 20)] {
            r[f] = v;
        }
        r
    }

    #[test]
    fn j2b_present_rule() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(|_| (0..LEN).map(dry).collect()).collect();
        let mut inp = input(0, &all);
        inp.seeds[0].3 = 0;
        for c in inp.cells.iter_mut() {
            for o in [&mut c.today, &mut c.before, &mut c.clear] {
                for v in o.counts.iter_mut() {
                    *v = [v[0], 0, v[2], 0];
                }
            }
        }
        let built = build_shard(&encode_input(&inp).unwrap(), None).unwrap();
        assert!(built.shard.is_none(), "{}", built.stats);
        assert_eq!(decode_carry(&built.carry).unwrap().cells.len(), CELLS.len());
        inp.cells[1].today.counts[0][3] = 4; // IMS sees snow pixels
        let built = build_shard(&encode_input(&inp).unwrap(), None).unwrap();
        let s = snowpack::decode_shard_unhashed(&built.shard.unwrap(), SX, SY, H0, WINDOW_HOURS).unwrap();
        assert_eq!(s.cells.iter().map(|c| (c.ci, c.cj)).collect::<Vec<_>>(), vec![(CELLS[1].0, CELLS[1].1)]);
        // snow in a lookahead record only
        inp.cells[1].today.counts[0][3] = 0;
        let last = inp.cells[2].forcing.len() - 2;
        let r = &mut inp.cells[2].forcing[last];
        r[F_T2M] = -800;
        r[F_TD] = -900;
        r[F_TSURF] = -800;
        r[F_ZFREEZE] = 0;
        r[F_PRECIP] = 300;
        r[F_SNOWWE] = 300;
        let built = build_shard(&encode_input(&inp).unwrap(), None).unwrap();
        let s = snowpack::decode_shard_unhashed(&built.shard.unwrap(), SX, SY, H0, WINDOW_HOURS).unwrap();
        assert_eq!(s.cells.iter().map(|c| (c.ci, c.cj)).collect::<Vec<_>>(), vec![(CELLS[2].0, CELLS[2].1)]);
    }

    fn tmp(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("j2b-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn j2b_finish_fails_closed() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("finish");
        let (ins1, out1, ins2, out2) = (d.join("in1"), d.join("out1"), d.join("in2"), d.join("out2"));
        write_file(&xy_path(&ins1, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        write_file(&xy_path(&ins2, SX, SY, "bsi"), &encode_input(&input(1, &all)).unwrap()).unwrap();
        let sources = vec![("gfs.2026112900.f000".to_string(), snowpack::sha256(b"x"))];
        let args = |out: &'static str, ins: &PathBuf, h0: u32, carry: Option<PathBuf>| (d.join(out), ins.clone(), h0, carry);
        let run = |(out, ins, h0, carry): (PathBuf, PathBuf, u32, Option<PathBuf>)| {
            finish(&FinishArgs { out: &out, h0, code_ref: "v0.0.0-test", sources: sources.clone(), inputs_dir: &ins,
                                 carry_dir: carry.as_deref(), goldens: false })
        };
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        let rep = run(args("out1", &ins1, H0, None));
        assert!(rep.good, "{:?}", rep.error);
        assert_eq!((rep.rebuilt, rep.present, rep.cold_start), (3, 3, true));
        let m = snowpack::parse_manifest_unhashed(&std::fs::read(out1.join("manifest.json")).unwrap()).unwrap();
        assert_eq!(Some(m.build.clone()), rep.build);
        assert!(m.inputs.iter().any(|i| i.0 == "bsni") && m.inputs.iter().any(|i| i.0 == "bsnc"));
        assert!(std::fs::read_to_string(out1.join("validation.json")).unwrap().starts_with("{\"good\":true"));
        // warm, from the cold build's carry
        shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), Some(&xy_path(&out1.join("carry"), SX, SY, "bsc")), &out2).unwrap();
        let rep = run(args("out2", &ins2, H0 + 6, Some(out1.join("carry"))));
        assert!(rep.good && !rep.cold_start, "{:?}", rep.error);
        // without the carry it used, it fails
        assert!(!run(args("out2", &ins2, H0 + 6, None)).good);
        assert!(!out2.join("manifest.json").exists());
        // a tampered shard: no manifest, validation.json says why
        let sp = xy_path(&out1, SX, SY, "bsp");
        let mut b = std::fs::read(&sp).unwrap();
        let n = b.len();
        b[n - 3] ^= 1;
        std::fs::write(&sp, &b).unwrap();
        let rep = run(args("out1", &ins1, H0, None));
        assert!(!rep.good);
        assert!(!out1.join("manifest.json").exists());
        let v: serde_json::Value = serde_json::from_slice(&std::fs::read(out1.join("validation.json")).unwrap()).unwrap();
        assert_eq!(v["good"], serde_json::Value::Bool(false));
        assert!(v["error"].as_str().unwrap().contains("differs"));
        // a missing stats file (a shard that failed) fails the build
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        assert!(run(args("out1", &ins1, H0, None)).good);
        std::fs::remove_file(xy_path(&out1.join("stats"), SX, SY, "json")).unwrap();
        assert!(!run(args("out1", &ins1, H0, None)).good);
        // a failing shard leaves no outputs
        assert!(shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), None, &out1).is_err());
        for p in [xy_path(&out1, SX, SY, "bsp"), xy_path(&out1.join("carry"), SX, SY, "bsc"),
                  xy_path(&out1.join("stats"), SX, SY, "json")] {
            assert!(!p.exists(), "{}", p.display());
        }
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_goldens() {
        goldens().unwrap();
        assert!(metadata().contains("kernel_sha256"));
    }
}
