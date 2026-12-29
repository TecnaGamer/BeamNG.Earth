//! The snow pack builder (W5 J2b, tq 176; docs/HOSTING.md "Snow pack", design ~/bnge-tests/w5/design.md section 2).
//! Offline, no network code: J2a's adapters (snowpack_inputs.rs) fetch and quantize GFS, IMS and GIBS; an assembly
//! step writes one BSNI input per 4 x 4 degree shard; this binary steps the kernel and writes the shard (BSNP,
//! snowpack.rs), the private carry for the next build (BSNC) and the shard's stats; `finish` validates the whole build
//! (fail closed) and writes manifest.json only when it is good, validation.json always.
//!
//! Interface with J2a (REPORT-j2a.md, fix round 1): a forcing record is J2a's `Forcing.fields` ([i32; NF], snow.rs
//! order and kernel units, MISSING = i32::MIN), `Forcing.z_cell` is the cell's z_cell (constant per cell: the
//! assembler refuses a cell whose orography changes). The record at valid hour V is GFS's instant fields at V plus the
//! PRATE / DSWRF mean over (V - 1, V]: V = H0 comes from cycle H0 - 6's f006, V = H0 + 1 .. H0 + 41 from cycle H0's
//! f001 - f041, and every catch-up hour from an archived cycle's f001 - f006 (f000 has no PRATE / DSWRF and is never
//! used). F_HOUR and F_MONTH are the cell's LOCAL hour and LOCAL month (J2a's `local_month`, from the local date of
//! pinned tzdata), so sea cells and cells far from UTC carry their own clock. The BSNI file carries the fields as i16
//! (i16::MIN = MISSING, snowpack.rs's wire rule). J2a already quantized; `quantize_record` is the one float step for
//! any other source (and the tests): NaN is refused in REQUIRED (T2M, PRECIP, HOUR, MONTH), where a kernel default
//! would make up weather. The clock rule (check_input): the local hour steps +1, at most CLOCK_ODD_MAX (2) steps per
//! cell and input may be 0 or +2 (a daylight-saving change; a third means a stuck or jumping clock), and the local
//! month may change only on a step that crosses local midnight, to the next month.
//!
//! Adapter key: BSNI's `adapter` is J2a's adapter version (the assembler writes snowpack_inputs::ADAPTER_VERSION;
//! TODO(J2a): that constant does not exist yet at w5j2a 9b620b135, so until it lands the assembler writes
//! ADAPTER_VERSION_TODO = 0 from this file). The builder does not pin a value: the input's adapter is recorded in the
//! carry header and keys it like the ground pack (another adapter: cold start), and every input of a build must name
//! the same one (validation.json "adapter").
//!
//! Gaps (the ASSEMBLER's contract, J2c; `fill_gaps` is the reference and the tests pin it): J2a's GfsGrid::cell
//! returns None for a rejected cell-hour. The assembler never drops a ground-pack cell for a forcing gap (a dropped
//! cell loses its snowpack for good and counts as a carry mismatch, MISMATCH_PERMILLE, failing the shard); it FILLS
//! the cell-hour, in this order: (1) the same cell's last valid (unfilled) record at V - 1 .. V - FILL_HOLD_H (6 h),
//! looking back before the input's start when needed; (2) otherwise the rounded mean, field by field over the
//! ring-1 neighbours (8 grid points, any shard, land or sea, longitude wrapping) that have a valid record at V
//! (their own gaps are skipped, never filled first; a MISSING field is left out of its mean; mean =
//! floor((2 * sum + n) / (2 * n)) in i64); (3) otherwise the shard fails (a regional outage, not one bad point). A
//! filled record keeps the cell's own z_cell, F_HOUR and F_MONTH (its local clock at V). The input cell's `filled`
//! is the number of its records (start .. H0 + hours + 6) that were filled. Each shard's stats report `filled`,
//! `filled_cells` and `cell_records`; finish reports the totals and every shard with a fill ("filled_by_shard") in
//! validation.json and FAILS the build when filled * 1000 > FILL_PERMILLE (10) * cell_records.
//!
//! Sea forcing: a ground-pack land cell whose GFS point is sea (GfsCell.is_sea, e.g. a small island) keeps that sea
//! forcing (the assembler refuses a cell whose is_sea changes between hours); the input cell's `sea` flag says so and
//! stats / validation.json count them (`sea_forcing`).
//!
//! Hourly settling: the kernel is evaluated EVERY hour, snowfield::fuse_table with prev = the previous hour's bin
//! states, from per-row runs stepped incrementally: step_band (3 Ground), snowpack::step_roads (10 roads, lookahead 6),
//! BandRun { depth, age = min(pole, equator), fresh = the snow of the last FRESH_H records, this one included }. That
//! is snowfield::run_band exactly, so the rows equal a cell_table chain over the same records (j2b_ tests).
//!
//! Carry (private, one per shard, magic BSNC v2, zstd): a header (pack format u16, kernel_sha256 = `metadata()`'s,
//! the input's adapter u32, the ground pack id of the input) and the state at carry hour H0 + 6 (after the window's
//! records 0..5): every input cell (absent ones too), RowState per row (S's layout), and a sparse history of (age
//! 1..=35, record) for the records with PRECIP > 0 (snow is 0 when p is 0 or MISSING, so `fresh` is exact). A
//! published shard can't continue a build (no history, bins after hour 5), hence the private carry. A carry whose
//! format, kernel, adapter or ground pack differs from this binary's and this input's is never continued: `shard`
//! refuses it with COLD_REQUIRED (exit 3) and the assembler takes a cold start (a 240 h input, no --carry);
//! `carry-check` answers the same question before the input is assembled.
//!
//! Chain of custody: `shard` writes the carry to DIR/staging/carry/<x>/<y>.bsc only; `finish` promotes it to
//! DIR/carry/<x>/<y>.bsc after the whole build validated, and lists every carry_out digest in validation.json (the
//! list's SHA-256 is the manifest's `carry_out` input). An uploader takes DIR/carry ONLY when DIR/manifest.json is
//! present, and exactly the files of validation.json's carry_out list. A warm finish needs the last good build's
//! manifest.json and validation.json: each warm shard's carry_in must be that build's listed carry_out for the
//! shard, and the shard must start at that build's H0 + 6. A COLD shard is refused when that build listed a carry_out
//! for it and its validation's kernel_sha256, ground and adapter equal this build's (a lost carry would leave a
//! 4-degree seam), unless this H0 is past that carry's reach (H0 > prev H0 + 6 + CATCH_MAX). A deliberate full cold
//! restart passes no --prev-manifest / --prev-validation.
//!
//! Writes: every file is written to <name>.tmp, fsynced, renamed over <name>, then the directory fsynced, so a crash
//! leaves the old file or the new one. `finish` writes the promoted carries, then validation.json, then manifest.json
//! LAST; it removes manifest.json FIRST (and `shard` removes the H0's manifest.json and validation.json before it
//! touches anything: a shard rerun invalidates a finished build). Because `shard` and `finish` delete promoted
//! carries in --out, both refuse an --out that holds another H0's manifest.json (or one that does not parse) and
//! then write nothing (not even validation.json): the last good build's directory must never be the next --out.
//!
//! Input (BSNI v2, zstd): h0, hours (36), start hour, adapter (u32), the ground pack id; cells sorted (cj, ci), each:
//! z_cell, zmin, zmax, regime, clear layer, flags (u8: bit 0 = sea forcing, the other bits 0), filled (u16, <= the
//! cell's record count), the IMS today / day before and the clear day (day YYYYMMDD, k0, counts [u32; 4] per row from
//! k0), then the forcing records from `start` to H0 + hours + 6; then halo seed points (ci, cj, z_cell, depth mm)
//! outside the shard. catch = H0 - start. Warm: catch 0..=168 (a gap of up to 7 days, caught up from archived
//! cycles' f001 - f006 records) and the carry's hour == start. Cold (no carry): catch == 240, each row seeded
//! Ground::seed(seed_at(profile, z), 0), its roads snowpack::cold_roads of the same profile (the live replays'
//! rule, snow::start_roads, the depth at the height it stands at: snowfield::seed_source), bins NONE; the profile is
//! snowfield::seed_profile of (z_cell, first record F_DEPTH) of the cells within Chebyshev ring 3 (longitude wraps).
//! During catch-up the evaluations use this build's observations. A carry cell whose rows differ is matched by row k (new
//! rows start with no snow); such cells and missing ones are counted and fail the shard when over 1 % of its cells.
//!
//! Shard: S = the state entering hour 0, T = the rows of evaluations catch .. catch + hours, F = the records
//! catch .. catch + hours + 6. A cell is present when T has cover, S has snow (ground swe, bin > 0, road
//! loose / edge / packed / ice / frost / banks), any record catch .. catch + hours + 6 snows at a row's site, a road of
//! a row has black ice after an hour of the window (freezing rain, a wet road's freeze), or IMS today has snow pixels;
//! an absent cell reads as no snow and dry roads.
//!
//! Determinism: integers only after the quantization, every loop in index order, no hash maps, no wall clock, no
//! threads, no directory listing (finish walks the grid in index order).
//!
//! CLI:
//!   shard --input X.bsi [--carry PREV.bsc] --out DIR    -> DIR/<x>/<y>.bsp (if any cell is present),
//!                                                          DIR/staging/carry/<x>/<y>.bsc, DIR/stats/<x>/<y>.json;
//!                                                          exit 3 when the carry must not be continued (cold start);
//!                                                          refuses an --out holding another H0's manifest.json
//!   carry-check --carry PREV.bsc --ground ID --adapter N -> "warm <start hour>" or "cold <reason>"
//!   finish --out DIR --h0 YYYYMMDDHH --code-ref REF --sources FILE --inputs-dir D --expect FILE
//!          [--carry-dir D --prev-manifest FILE --prev-validation FILE]
//!                                                       -> DIR/validation.json always (unless --out is refused);
//!                                                          when good DIR/carry/... and
//!                                                          DIR/manifest.json (last). --expect: the land shards, one
//!                                                          "x y" per line; a gap or an extra input fails the build.
//!          Exit 1 on any failure (validation.json "error" says why).
//!   selftest | metadata
//!   assemble CONFIG.json OUTPUT_DIR | bake-regime INPUT.png OUTPUT.u8  (with snowpack-assemble)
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
// snowpack.rs's reader calls (py, J5) step the road state through these two
#[allow(dead_code)]
#[path = "../roadstate.rs"]
mod roadstate;
#[allow(dead_code)]
#[path = "../snowroad.rs"]
mod snowroad;

#[cfg(feature = "snowpack-assemble")]
#[allow(dead_code, unused_imports)]
#[path = "../snowpack_inputs.rs"]
mod snowpack_inputs;
#[cfg(feature = "snowpack-assemble")]
#[path = "snowpack_assemble/mod.rs"]
mod assemble;

use snow::{Ground, Road, F_DEPTH, F_HOUR, F_MONTH, F_PRECIP, F_T2M, MISSING, NF, SNOW_LOOKAHEAD};
use snowfield::{band_rows, band_site, step_band, BandRun, BinState, Fusion, SeedProfile, FRESH_H, MAX_ROWS,
               };
use snowobs::BAND_M;
use snowpack::{RowState, CELLS_X, CELLS_Y, F_MISSING_OK, F_RANGE, ROADS, ROW_VALS, SHARDS_X, SHARDS_Y,
               SHARD_CELLS, SHARD_MAX, WINDOW_HOURS, Z_MAX, Z_MIN};
use std::path::{Path, PathBuf};

const IN_MAGIC: [u8; 4] = *b"BSNI";
const CARRY_MAGIC: [u8; 4] = *b"BSNC";
/// BSNI and BSNC version (2: the ground pack id in both, the carry's format and kernel header).
const VERSION: u16 = 2;
/// The prefix of a refusal that means "take a cold start" (`shard` exits 3 with it).
pub const COLD_REQUIRED: &str = "cold start required";
/// The longest warm catch-up (7 days of archived cycles' f001-f006 records).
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
/// The assembler's gap rule (header "Gaps"): a rejected cell-hour holds the cell's last valid record at most this long.
pub const FILL_HOLD_H: usize = 6;
/// Filled cell-records a build may have (permille of all its cell-records); finish fails above it.
const FILL_PERMILLE: u64 = 10;
/// Local-hour steps other than +1 (0 or +2: daylight-saving changes) allowed per cell and input.
const CLOCK_ODD_MAX: usize = 2;
/// TODO(J2a): the adapter version the assembler writes into BSNI until J2a defines snowpack_inputs::ADAPTER_VERSION
/// (absent at w5j2a 9b620b135). The builder never compares against it: the input's value keys the carry.
#[allow(dead_code)]
pub const ADAPTER_VERSION_TODO: u32 = 0;
const ZSTD_LEVEL: i32 = 6;

const GOLD_SNOW: u64 = 0x1F9C_42F7_FFEC_3B32;
const GOLD_SNOWFIELD: u64 = 16_759_692_160_481_620_274;
// (moved in tq712: the sample's roads start by the live replays' rule, snowpack::cold_roads)
// (GOLD_SNOW and this one moved in tq719: no dose for a film that traffic clears, snow::look_ahead)
const GOLD_SNOWPACK: u64 = 123_051_874_231_218_456;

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

/// The assembler's gap rule (header "Gaps"), the one definition J2c follows (or calls): one cell's records and the
/// number filled. `own[i]` is the cell's record at hour i (None: J2a rejected the cell-hour), `nb` the ring-1
/// neighbours' series over the same hours (their None hours are skipped, never filled first), `clock[i]` the cell's
/// (local hour, local month) at hour i. The first `lead` hours are look-back only: a hold may reach into them, they
/// are neither returned nor counted. Err: a cell-hour with no valid record within FILL_HOLD_H hours and no valid
/// neighbour (the assembler fails the shard). Integers only; the neighbours' order does not matter.
#[allow(dead_code)]
pub fn fill_gaps(own: &[Option<Rec>], nb: &[Vec<Option<Rec>>], clock: &[(i32, i32)], lead: usize)
                 -> Result<(Vec<Rec>, u16), String> {
    if clock.len() != own.len() || nb.iter().any(|n| n.len() != own.len()) || lead > own.len()
        || own.len() - lead > u16::MAX as usize {
        return err("fill: series lengths differ");
    }
    let mut out = Vec::with_capacity(own.len() - lead);
    let mut filled = 0u16;
    for i in lead..own.len() {
        if let Some(r) = own[i] {
            out.push(r);
            continue;
        }
        filled += 1;
        let held = (1..=FILL_HOLD_H.min(i)).find_map(|k| own[i - k]);
        let mut r = match held {
            Some(r) => r,
            None => {
                let src: Vec<&Rec> = nb.iter().filter_map(|n| n[i].as_ref()).collect();
                if src.is_empty() {
                    return err(format!("fill: hour {i} has no valid record within {FILL_HOLD_H} h and no valid \
                                        ring-1 neighbour"));
                }
                let mut m = [MISSING; NF];
                for (f, v) in m.iter_mut().enumerate() {
                    let (sum, n) = src.iter().filter(|r| r[f] != MISSING)
                        .fold((0i64, 0i64), |(s, n), r| (s + r[f] as i64, n + 1));
                    if n > 0 {
                        *v = (2 * sum + n).div_euclid(2 * n) as i32;
                    }
                }
                m
            }
        };
        r[F_HOUR] = clock[i].0;
        r[F_MONTH] = clock[i].1;
        out.push(r);
    }
    Ok((out, filled))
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
    /// The forcing is a GFS sea point's (a land cell such as a small island; header "Sea forcing").
    pub sea: bool,
    /// Records the assembler filled (header "Gaps"), at most the cell's record count.
    pub filled: u16,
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
    /// J2a's adapter version (header "Adapter key").
    pub adapter: u32,
    /// The ground pack (J3 snowground) the cells' heights, regimes and observation rows come from.
    pub ground: String,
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
    w.u32(inp.adapter);
    if !ground_ok(&inp.ground) {
        return err("bad ground pack id");
    }
    w.u8(inp.ground.len() as u8);
    w.0.extend_from_slice(inp.ground.as_bytes());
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
        w.u8(c.sea as u8);
        w.u16(c.filled);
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
        return err("not a BSNI v2 input");
    }
    let mut inp = Input { x: rd.u16()?, y: rd.u16()?, h0: rd.u32()?, hours: rd.u16()?, start: rd.u32()?,
                          adapter: rd.u32()?, ..Default::default() };
    inp.ground = get_name(&mut rd)?;
    let (n, ns) = (rd.u16()? as usize, rd.u16()? as usize);
    check_window(&inp, n)?;
    let nrec = inp.catch() as usize + inp.hours as usize + SNOW_LOOKAHEAD;
    for _ in 0..n {
        let mut c = InCell { ci: rd.u16()?, cj: rd.u16()?, z_cell: rd.i16()?, zmin: rd.i16()?, zmax: rd.i16()?,
                             regime: rd.u8()?, clear_layer: rd.u8()?, ..Default::default() };
        let flags = rd.u8()?;
        if flags > 1 {
            return err("unknown cell flags");
        }
        c.sea = flags == 1;
        c.filled = rd.u16()?;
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

/// A ground pack id: 1..=64 bytes, ASCII letters, digits, '_', '.', '-', starting with a letter or digit.
fn ground_ok(s: &str) -> bool {
    let b = s.as_bytes();
    !b.is_empty() && b.len() <= 64 && b[0].is_ascii_alphanumeric()
        && b.iter().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b'-'))
}

fn get_name(rd: &mut Rd) -> Result<String, String> {
    let n = rd.u8()? as usize;
    let s = String::from_utf8(rd.take(n)?.to_vec()).map_err(|_| "snowpack_build: ground pack id not UTF-8")?;
    if !ground_ok(&s) {
        return err("bad ground pack id");
    }
    Ok(s)
}

fn check_window(inp: &Input, n: usize) -> Result<(), String> {
    if !ground_ok(&inp.ground) {
        return err("bad ground pack id");
    }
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
        if c.filled as usize > nrec {
            return err(format!("{at} filled count over its records"));
        }
        let mut odd = 0usize;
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
                // Local hour: +1, or 0 / +2 at a daylight-saving change. Local month: the same, or the next one on a
                // step that crosses local midnight (the hour wraps; with dh 1..=2 that is r < p). A month that turns
                // at another local hour is a UTC (or wrong-zone) month: at UTC-5 it would turn at 19:00 local.
                let dh = (r[F_HOUR] - p[F_HOUR]).rem_euclid(24);
                let dm = (r[F_MONTH] - p[F_MONTH]).rem_euclid(12);
                let midnight = r[F_HOUR] < p[F_HOUR];
                if dh > 2 || dm > 1 || (dm == 1 && !midnight) {
                    return err(format!("{at} record {i} hour or month jumps"));
                }
                // 0 or +2 is a daylight-saving change: at most CLOCK_ODD_MAX per input, or the hour is stuck
                odd += (dh != 1) as usize;
                if odd > CLOCK_ODD_MAX {
                    return err(format!("{at} record {i}: over {CLOCK_ODD_MAX} local-hour steps other than +1 \
                                        (a stuck or jumping clock)"));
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
    /// The pack format (snowpack::FORMAT) whose RowState layout the rows follow.
    pub format: u16,
    /// kernel_sha256() of the binary that wrote it (the kernel sources and this file).
    pub kernel: [u8; 32],
    /// The adapter version of the input it was built from (header "Adapter key").
    pub adapter: u32,
    /// The ground pack id of the input it was built from.
    pub ground: String,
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
    if !ground_ok(&c.ground) {
        return err("carry ground pack id");
    }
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
    w.u16(c.format);
    w.0.extend_from_slice(&c.kernel);
    w.u32(c.adapter);
    w.u8(c.ground.len() as u8);
    w.0.extend_from_slice(c.ground.as_bytes());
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

/// The carry's header: (format, kernel, adapter, ground), from the inflated bytes.
fn carry_head(rd: &mut Rd) -> Result<(u16, [u8; 32], u32, String), String> {
    if rd.take(4)? != CARRY_MAGIC || rd.u16()? != VERSION {
        return err(format!("{COLD_REQUIRED}: not a BSNC v{VERSION} carry"));
    }
    let format = rd.u16()?;
    let kernel: [u8; 32] = rd.take(32)?.try_into().unwrap();
    let adapter = rd.u32()?;
    Ok((format, kernel, adapter, get_name(rd)?))
}

pub fn decode_carry(data: &[u8]) -> Result<Carry, String> {
    let raw = inflate(data, CARRY_MAX)?;
    let mut rd = Rd { b: &raw, p: 0 };
    let (format, kernel, adapter, ground) = carry_head(&mut rd)?;
    let mut c = Carry { format, kernel, adapter, ground, x: rd.u16()?, y: rd.u16()?, hour: rd.u32()?, cells: Vec::new() };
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

/// Whether a carry may be continued by this binary on an input of ground pack `ground` and adapter `adapter`: Ok(the
/// hour the next input must start at), or Err(COLD_REQUIRED: why). Only the header decides: a carry this binary would
/// not have written (another pack format, another kernel_sha256, another adapter, another ground pack, another carry
/// version) is never continued, so a kernel, adapter or ground change can't mix old state into a new world. A body that fails to decode stays a hard error in
/// `shard` (a damaged private file is a fault to look at, not a reason to drop the state silently).
pub fn carry_check(data: &[u8], ground: &str, adapter: u32) -> Result<u32, String> {
    let raw = inflate(data, CARRY_MAX).map_err(|e| format!("{COLD_REQUIRED}: carry unreadable: {e}"))?;
    let mut rd = Rd { b: &raw, p: 0 };
    let (format, kernel, ad, g) = carry_head(&mut rd).map_err(|e| if e.contains(COLD_REQUIRED) { e }
                                                              else { format!("{COLD_REQUIRED}: carry header: {e}") })?;
    if format != snowpack::FORMAT {
        return err(format!("{COLD_REQUIRED}: carry is pack format {format}, this binary writes {}", snowpack::FORMAT));
    }
    if kernel != kernel_sha256() {
        return err(format!("{COLD_REQUIRED}: carry kernel_sha256 {} is not this binary's {}", snowpack::hex(&kernel),
                           snowpack::hex(&kernel_sha256())));
    }
    if ad != adapter {
        return err(format!("{COLD_REQUIRED}: carry adapter {ad} is not the input's {adapter}"));
    }
    if g != ground {
        return err(format!("{COLD_REQUIRED}: carry ground pack {g} is not the input's {ground}"));
    }
    let (_x, _y, hour) = (rd.u16()?, rd.u16()?, rd.u32()?);
    Ok(hour)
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
        let roads = profile.as_ref().map_or([Road::default(); ROADS], |p| {
            snowpack::cold_roads(p, &c.forcing[0], &site, c.regime as i64)
        });
        let mut rr = RowRun { k, site, g: [Ground::seed(seed, 0); 3], roads, ring: [0; HIST], ring_sum: 0 };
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

/// Whether a road reads as black ice or more (Road::out, but for the snow over it). Not frost: every clear night's.
fn iced(roads: &[Road; ROADS]) -> bool {
    roads.iter().any(|r| r.ice as i64 >= snow::BLACK_ICE_MIN)
}

/// wintry: it snows in the window or its lookahead, or roads ice in the window (iced).
fn is_present(cell: &snowpack::Cell, c: &InCell, wintry: bool) -> bool {
    wintry || cell.rows.iter().any(|h| h.iter().any(|v| v[0] > 0 || v[2] > 0))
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
    let (mut wintry, mut settling) = (false, 0);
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
            wintry |= r >= catch && (h.snow > 0 || iced(&rr.roads));
        }
        let (t, st) = fuse(c, k_lo, &runs, &prev);
        settling += st.iter().any(|s| s.1.iter().any(|b| b.cand >= 0)) as u64;
        prev = st;
        if r >= catch {
            t_rows.push(t.iter().map(t_row).collect::<Vec<_>>());
        }
    }
    for rec in &recs[catch + hours..] {
        wintry |= rows.iter().any(|rr| snow::downscale(rec, &rr.site).snow > 0);
    }
    let cell = out_cell(inp, c, k_lo, t_rows, s_state);
    let present = is_present(&cell, c, wintry);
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

/// finish's re-step of one cell, row-major (each row through every record, then the evaluations), with `fresh`
/// summed directly over a list of every record's snow (no ring). Returns the cell, its present flag and its carry.
///
/// This is a CONSISTENCY check, not an independent one: it shares the step functions with run_cell (init_rows,
/// step_band, snowpack::step_roads, snowfield::fuse_table, hist_at, out_cell), so a bug inside those is reproduced
/// here and passes. What it catches is the build's own plumbing: loop order (hour-major vs row-major), the `fresh`
/// ring, the S / carry snapshot hours, the shard and carry encode / decode round trip and files that changed after
/// `shard` wrote them. The kernel itself is checked by the goldens and the j2b_ chain test (snowfield::cell_table).
fn rebuild_cell(inp: &Input, c: &InCell, init: Option<&CarryCell>, cold: bool) -> (snowpack::Cell, bool, CarryCell) {
    let (catch, hours) = (inp.catch() as usize, inp.hours as usize);
    let (k_lo, n) = band_rows(c.zmin as i32, c.zmax as i32);
    let recs: Vec<&[i32]> = c.forcing.iter().map(|r| &r[..]).collect();
    let (rows0, prev0, _) = init_rows(inp, c, init, cold);
    let nev = catch + hours;
    let mut runs = vec![vec![BandRun::default(); n]; nev];
    let (mut s_partial, mut c_partial) = (Vec::with_capacity(n), Vec::with_capacity(n));
    let mut wintry = false;
    let carry_at = catch + CARRY_AFTER as usize;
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
            wintry |= r >= catch && snows[HIST + r] > 0;
        }
        for r in 0..nev {
            if r == catch {
                s_partial.push((g, roads));
            }
            if r == carry_at {
                c_partial.push((g, roads));
            }
            step_band(&mut g, recs[r], &rr.site);
            snowpack::step_roads(&mut roads, &recs, r, &rr.site, c.regime as i64);
            wintry |= r >= catch && iced(&roads);
            let fresh: i64 = snows[r..=r + HIST].iter().sum();
            runs[r][i] = BandRun { depth: [g[0].depth(), g[1].depth(), g[2].depth()],
                                   age: g[0].age.min(g[1].age) as i64, fresh };
        }
    }
    let mut prev = prev0;
    let (mut s_bins, mut c_bins) = (Vec::new(), Vec::new());
    let mut t_rows = Vec::with_capacity(hours);
    for (r, run) in runs.iter().enumerate() {
        if r == catch {
            s_bins = prev.clone();
        }
        if r == carry_at {
            c_bins = prev.clone();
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
    let carry_rows = rows0.iter().zip(c_partial).map(|(rr, (g, roads))| {
        RowState { ground: g, bins: bins_of(&c_bins, rr.k), roads }
    }).collect();
    let carry = CarryCell { ci: c.ci, cj: c.cj, k_lo: k_lo as i16, rows: carry_rows, hist: hist_at(c, init, carry_at) };
    let cell = out_cell(inp, c, k_lo, t_rows, state);
    let present = is_present(&cell, c, wintry);
    (cell, present, carry)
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
    if let Some(cb) = carry {
        carry_check(cb, &inp.ground, inp.adapter)?;
    }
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
    let carry_out = encode_carry(&Carry { format: snowpack::FORMAT, kernel: kernel_sha256(), adapter: inp.adapter,
                                          ground: inp.ground.clone(), x: inp.x, y: inp.y, hour: inp.h0 + CARRY_AFTER,
                                          cells: carry_cells })?;
    let filled: u64 = inp.cells.iter().map(|c| c.filled as u64).sum();
    let filled_cells = inp.cells.iter().filter(|c| c.filled > 0).count();
    let sea = inp.cells.iter().filter(|c| c.sea).count();
    let records = inp.cells.len() as u64 * (catch as u64 + inp.hours as u64 + SNOW_LOOKAHEAD as u64);
    let sha = |b: &[u8]| snowpack::sha256(b);
    let stats = format!(
        "{{\"x\":{},\"y\":{},\"h0\":\"{}\",\"start\":{},\"catch\":{catch},\"cold\":{cold},\"cells\":{},\
         \"present\":{present},\"mismatch\":{mismatch},\"agree\":{agree},\"agree_rows\":{agree_rows},\
         \"filled\":{filled},\"filled_cells\":{filled_cells},\"cell_records\":{records},\"sea_forcing\":{sea},\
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

/// An atomic write (header "Writes"): <name>.tmp, fsync, rename over <name>, fsync the directory.
fn write_file(p: &Path, b: &[u8]) -> Result<(), String> {
    use std::io::Write;
    let d = p.parent().filter(|d| !d.as_os_str().is_empty()).unwrap_or(Path::new("."));
    std::fs::create_dir_all(d).map_err(|e| format!("snowpack_build: {}: {e}", d.display()))?;
    let mut name = p.file_name().ok_or("snowpack_build: a path without a file name")?.to_os_string();
    name.push(".tmp");
    let tmp = d.join(name);
    let res = (|| -> std::io::Result<()> {
        let mut f = std::fs::File::create(&tmp)?;
        f.write_all(b)?;
        f.sync_all()?;
        drop(f);
        std::fs::rename(&tmp, p)?;
        // the rename itself is durable once the directory is synced (not possible on every OS: best effort)
        if let Ok(dir) = std::fs::File::open(d) {
            let _ = dir.sync_all();
        }
        Ok(())
    })();
    res.map_err(|e| {
        let _ = std::fs::remove_file(&tmp);
        format!("snowpack_build: {}: {e}", p.display())
    })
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

/// Where `shard` leaves a carry: staged, not for upload until `finish` promotes it.
fn staged_carry(out: &Path, x: u16, y: u16) -> PathBuf {
    xy_path(&out.join("staging").join("carry"), x, y, "bsc")
}

/// Where a good `finish` puts a carry: the only carry path an uploader may take.
fn promoted_carry(out: &Path, x: u16, y: u16) -> PathBuf {
    xy_path(&out.join("carry"), x, y, "bsc")
}

/// Refuses an --out that holds another H0's manifest.json, or one that does not parse (header "Writes"): `shard`
/// and `finish` delete promoted carries there, and they may be the carries the next build needs.
fn check_out(out: &Path, h0: u32) -> Result<(), String> {
    let p = out.join("manifest.json");
    if !p.exists() {
        return Ok(());
    }
    match read_file(&p, VALIDATION_MAX).and_then(|b| snowpack::parse_manifest_unhashed(&b)) {
        Ok(m) if m.h0 == h0 => Ok(()),
        Ok(m) => err(format!("--out {} holds the manifest.json of H0 {}, not {}: refusing to touch its carries",
                             out.display(), snowpack::h0_text(m.h0), snowpack::h0_text(h0))),
        Err(e) => err(format!("--out {} holds a manifest.json that does not parse ({e}): refusing to touch it",
                              out.display())),
    }
}

/// `shard`: the outputs of one input under `out`. The stats file goes last; a failure leaves none of the three. The
/// carry is staged (DIR/staging/carry); the H0's manifest.json and validation.json and any promoted carry of the
/// shard from an earlier `finish` are removed first (after the --out check).
pub fn shard_cmd(input: &Path, carry: Option<&Path>, out: &Path) -> Result<Built, String> {
    let ib = read_file(input, INPUT_MAX)?;
    let cb = carry.map(|p| read_file(p, CARRY_MAX)).transpose()?;
    // (x, y, H0) from the header before anything else is checked: the --out check, then the stale outputs
    let raw = inflate(&ib, INPUT_MAX)?;
    if raw.len() < 14 || raw[..4] != IN_MAGIC {
        return err("not a BSNI input");
    }
    let (x, y) = (u16::from_le_bytes([raw[6], raw[7]]), u16::from_le_bytes([raw[8], raw[9]]));
    let h0 = u32::from_le_bytes([raw[10], raw[11], raw[12], raw[13]]);
    drop(raw);
    check_out(out, h0)?;
    remove(&out.join("manifest.json"));
    remove(&out.join("validation.json"));
    let built = match build_shard(&ib, cb.as_deref()) {
        Ok(b) => b,
        Err(e) => {
            if x < SHARDS_X && y < SHARDS_Y {
                for p in [xy_path(out, x, y, "bsp"), staged_carry(out, x, y), promoted_carry(out, x, y),
                          xy_path(&out.join("stats"), x, y, "json")] {
                    remove(&p);
                }
            }
            return Err(e);
        }
    };
    remove(&xy_path(&out.join("stats"), x, y, "json"));
    remove(&promoted_carry(out, x, y));
    match &built.shard {
        Some(s) => write_file(&xy_path(out, x, y, "bsp"), s)?,
        None => remove(&xy_path(out, x, y, "bsp")),
    }
    write_file(&staged_carry(out, x, y), &built.carry)?;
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

/// The cap for a previous build's manifest.json and validation.json.
const VALIDATION_MAX: usize = 4 << 20;

#[derive(Default)]
pub struct Report {
    pub good: bool,
    pub build: Option<String>,
    pub error: Option<String>,
    pub code_ref: String,
    /// kernel_sha256() of this binary (J4 counts consecutive good warm builds with the same one).
    pub kernel: String,
    pub ground: Option<String>,
    /// The inputs' adapter version (header "Adapter key").
    pub adapter: Option<u32>,
    /// The last good build this one continues (None: a cold build, or no warm shard).
    pub prev_build: Option<String>,
    /// The SHA-256 of the carry_in list (the manifest's `bsnc` input).
    pub carry_in: Option<[u8; 32]>,
    /// (x, y, SHA-256) of every carry this build wrote, in finish's walk order; empty unless good.
    pub carry_out: Vec<(u16, u16, [u8; 32])>,
    pub shards_in: u64,
    pub shards_out: u64,
    pub cells: u64,
    pub present: u64,
    pub bytes: u64,
    pub agree: u64,
    pub agree_rows: u64,
    pub rebuilt: u64,
    /// Filled cell-records (header "Gaps"), the cells with any, all cell-records, and (x, y, filled) of every shard
    /// with a fill in walk order.
    pub filled: u64,
    pub filled_cells: u64,
    pub cell_records: u64,
    pub filled_by_shard: Vec<(u16, u16, u64)>,
    /// Land cells on sea forcing (header "Sea forcing").
    pub sea_forcing: u64,
    pub cold_start: bool,
    pub goldens: bool,
}

/// The canonical text of a carry list ("x y sha256hex\n" per shard, in the given order) and its SHA-256.
fn carry_list_sha(list: &[(u16, u16, [u8; 32])]) -> [u8; 32] {
    let text: String = list.iter().map(|(x, y, h)| format!("{x} {y} {}\n", snowpack::hex(h))).collect();
    snowpack::sha256(text.as_bytes())
}

impl Report {
    fn json(&self, h0: u32) -> String {
        let s = |v: Option<&str>| v.map_or("null".into(), |t| serde_json::Value::from(t).to_string());
        let list: Vec<String> = self.carry_out.iter()
            .map(|(x, y, h)| format!("[{x},{y},\"{}\"]", snowpack::hex(h))).collect();
        let out_sha = if self.carry_out.is_empty() { None } else { Some(carry_list_sha(&self.carry_out)) };
        let fills: Vec<String> = self.filled_by_shard.iter().map(|(x, y, n)| format!("[{x},{y},{n}]")).collect();
        format!("{{\"good\":{},\"build\":{},\"h0\":\"{}\",\"error\":{},\"code_ref\":{},\"kernel_sha256\":\"{}\",\
                 \"ground\":{},\"adapter\":{},\"filled\":{},\"filled_cells\":{},\"cell_records\":{},\
                 \"filled_by_shard\":[{}],\"sea_forcing\":{},\"prev_build\":{},\"carry_in_sha256\":{},\"carry_out_sha256\":{},\"carry_out\":[{}],\
                 \"shards_in\":{},\"shards_out\":{},\"cells\":{},\"present\":{},\"bytes\":{},\"agree\":{},\
                 \"agree_rows\":{},\"rebuilt\":{},\"cold_start\":{},\"goldens\":{}}}\n",
                self.good, s(self.build.as_deref()), snowpack::h0_text(h0), s(self.error.as_deref()),
                s(Some(self.code_ref.as_str())), self.kernel, s(self.ground.as_deref()),
                self.adapter.map_or("null".into(), |a| a.to_string()), self.filled, self.filled_cells,
                self.cell_records, fills.join(","), self.sea_forcing, s(self.prev_build.as_deref()),
                opt_hex(self.carry_in), opt_hex(out_sha), list.join(","), self.shards_in, self.shards_out,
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
    /// The last good build's promoted carries (DIR/carry of that build).
    pub carry_dir: Option<&'a Path>,
    /// The land shards: each must have an input, and no other shard may.
    pub expect: &'a [(u16, u16)],
    /// The last good build's manifest.json and validation.json (needed when any shard is warm).
    pub prev: Option<(&'a Path, &'a Path)>,
    pub goldens: bool,
}

/// `finish`: validates every shard of the build (fail closed). When good: promotes the staged carries to DIR/carry,
/// writes validation.json, then manifest.json last. When not: no manifest, no promoted carry (the staged ones stay
/// for a look), validation.json says why (J4 counts the good ones before the cdn.json key).
pub fn finish(a: &FinishArgs) -> Report {
    let mut rep = Report { code_ref: a.code_ref.into(), kernel: snowpack::hex(&kernel_sha256()), ..Default::default() };
    // another H0's directory: write nothing at all (its validation.json and carries stay as they are)
    if let Err(e) = check_out(a.out, a.h0) {
        rep.error = Some(e);
        return rep;
    }
    remove(&a.out.join("manifest.json"));
    remove(&a.out.join("validation.json"));
    // a promoted carry is only ever this finish's (shard_cmd removes its shard's too)
    for y in 0..SHARDS_Y {
        for x in 0..SHARDS_X {
            remove(&promoted_carry(a.out, x, y));
        }
    }
    let res = finish_checks(a, &mut rep).and_then(|mb| {
        write_file(&a.out.join("validation.json"), rep.json(a.h0).as_bytes())?;
        write_file(&a.out.join("manifest.json"), &mb)
    });
    if let Err(e) = res {
        remove(&a.out.join("manifest.json"));
        for &(x, y, _) in &rep.carry_out {
            remove(&promoted_carry(a.out, x, y));
        }
        rep.good = false;
        rep.build = None;
        rep.carry_out.clear();
        rep.error = Some(e);
        let _ = write_file(&a.out.join("validation.json"), rep.json(a.h0).as_bytes());
    }
    rep
}

/// The last good build: its id, H0 and carry_out list, checked against its manifest's `carry_out` input.
struct Prev {
    build: String,
    h0: u32,
    carry: Vec<(u16, u16, [u8; 32])>,
    /// Its validation's kernel_sha256, ground and adapter (a cold shard is a lost carry when all three are this
    /// build's).
    kernel: Option<String>,
    ground: Option<String>,
    adapter: Option<u64>,
}

fn load_prev(manifest: &Path, validation: &Path) -> Result<Prev, String> {
    let m = snowpack::parse_manifest_unhashed(&read_file(manifest, VALIDATION_MAX)?)?;
    let v: serde_json::Value = serde_json::from_slice(&read_file(validation, VALIDATION_MAX)?)
        .map_err(|e| format!("snowpack_build: previous validation: {e}"))?;
    if v.get("good") != Some(&serde_json::Value::Bool(true))
        || v.get("build").and_then(|b| b.as_str()) != Some(m.build.as_str())
        || v.get("h0").and_then(|b| b.as_str()) != Some(snowpack::h0_text(m.h0).as_str()) {
        return err("the previous validation.json is not the good validation of the previous manifest");
    }
    let arr = v.get("carry_out").and_then(|a| a.as_array()).ok_or("snowpack_build: previous validation without carry_out")?;
    let mut carry = Vec::with_capacity(arr.len());
    for e in arr {
        let got = e.as_array().filter(|t| t.len() == 3)
            .and_then(|t| Some((t[0].as_u64()?, t[1].as_u64()?, snowpack::unhex32(t[2].as_str()?)?)));
        match got {
            Some((x, y, h)) if x < SHARDS_X as u64 && y < SHARDS_Y as u64 => carry.push((x as u16, y as u16, h)),
            _ => return err("previous carry_out entry out of range"),
        }
    }
    if carry.windows(2).any(|w| (w[0].1, w[0].0) >= (w[1].1, w[1].0)) {
        return err("previous carry_out list unsorted or repeated");
    }
    let digest = carry_list_sha(&carry);
    if v.get("carry_out_sha256").and_then(|s| s.as_str()).and_then(snowpack::unhex32) != Some(digest)
        || m.inputs.iter().find(|i| i.0 == "carry_out").map(|i| i.1) != Some(digest) {
        return err("the previous carry_out list is not the one its manifest names");
    }
    let text = |k: &str| v.get(k).and_then(|s| s.as_str()).map(String::from);
    Ok(Prev { build: m.build, h0: m.h0, carry, kernel: text("kernel_sha256"), ground: text("ground"),
              adapter: v.get("adapter").and_then(|a| a.as_u64()) })
}

fn finish_checks(a: &FinishArgs, rep: &mut Report) -> Result<Vec<u8>, String> {
    use sha2::{Digest, Sha256};
    if a.goldens {
        goldens()?;
        rep.goldens = true;
    }
    let mut expect = vec![false; SHARDS_X as usize * SHARDS_Y as usize];
    for &(x, y) in a.expect {
        if x >= SHARDS_X || y >= SHARDS_Y
            || std::mem::replace(&mut expect[y as usize * SHARDS_X as usize + x as usize], true) {
            return err(format!("expected shard {x} {y} outside the grid or repeated"));
        }
    }
    let prev = a.prev.map(|(m, v)| load_prev(m, v)).transpose()?;
    if prev.as_ref().is_some_and(|p| p.h0 >= a.h0) {
        return err("the previous build is not older than this one");
    }
    rep.prev_build = prev.as_ref().map(|p| p.build.clone());
    let kernel = kernel_sha256();
    let (mut bsni, mut bsnc) = (Sha256::new(), Sha256::new());
    let mut refs = Vec::new();
    let mut picks: Vec<([u8; 8], u16, u16, u16, u16)> = Vec::new();
    // (x, y, carry_in) of every shard with an input, in walk order
    let mut walked: Vec<(u16, u16, Option<[u8; 32]>)> = Vec::new();
    let mut any_warm = false;
    for y in 0..SHARDS_Y {
        for x in 0..SHARDS_X {
            let ip = xy_path(a.inputs_dir, x, y, "bsi");
            let land = expect[y as usize * SHARDS_X as usize + x as usize];
            if !ip.exists() {
                if land {
                    return err(format!("land shard {x}/{y} has no input"));
                }
                // the build's output holds exactly the files of its inputs (the manifest lists what is uploaded)
                for p in [xy_path(a.out, x, y, "bsp"), staged_carry(a.out, x, y), xy_path(&a.out.join("stats"), x, y, "json")] {
                    if p.exists() {
                        return err(format!("{} has no input in this build", p.display()));
                    }
                }
                continue;
            }
            if !land {
                return err(format!("input {x}/{y} is not an expected land shard"));
            }
            rep.shards_in += 1;
            let ib = read_file(&ip, INPUT_MAX)?;
            let inp = decode_input(&ib)?;
            if inp.h0 != a.h0 || (inp.x, inp.y) != (x, y) {
                return err(format!("input {x}/{y} is not this build's"));
            }
            if *rep.ground.get_or_insert_with(|| inp.ground.clone()) != inp.ground {
                return err(format!("input {x}/{y} names another ground pack"));
            }
            if *rep.adapter.get_or_insert(inp.adapter) != inp.adapter {
                return err(format!("input {x}/{y} names another adapter"));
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
            if cold != carry_in.is_none() || stat_u64(&st, "start")? != inp.start as u64 {
                return err(format!("stats {x}/{y}: cold start, carry and start disagree"));
            }
            // gaps and sea forcing: from the input itself, the stats must agree
            let nrec = inp.catch() as u64 + inp.hours as u64 + SNOW_LOOKAHEAD as u64;
            let filled: u64 = inp.cells.iter().map(|c| c.filled as u64).sum();
            let sea = inp.cells.iter().filter(|c| c.sea).count() as u64;
            if stat_u64(&st, "filled")? != filled || stat_u64(&st, "sea_forcing")? != sea {
                return err(format!("stats {x}/{y}: filled or sea_forcing differ from the input"));
            }
            rep.filled += filled;
            rep.filled_cells += inp.cells.iter().filter(|c| c.filled > 0).count() as u64;
            rep.cell_records += inp.cells.len() as u64 * nrec;
            rep.sea_forcing += sea;
            if filled > 0 {
                rep.filled_by_shard.push((x, y, filled));
            }
            if let (true, Some(p)) = (cold, prev.as_ref()) {
                // a lost carry: the last good build listed one for this shard and nothing that keys it changed
                let listed = p.carry.binary_search_by_key(&(y, x), |c| (c.1, c.0)).is_ok();
                let same = p.kernel.as_deref() == Some(rep.kernel.as_str()) && p.ground.as_deref() == Some(&inp.ground)
                    && p.adapter == Some(inp.adapter as u64);
                if listed && same && a.h0 <= p.h0 + CARRY_AFTER + CATCH_MAX {
                    return err(format!("shard {x}/{y} is cold but the last good build {} listed its carry with the same \
                                        kernel, ground and adapter (a lost carry: refusing the seam)", p.build));
                }
            }
            if let Some(want) = carry_in {
                // chain of custody: the carry is the last good build's, for this shard, at its carry hour
                any_warm = true;
                let p = prev.as_ref().ok_or("snowpack_build: a warm build needs the last good build \
                                             (--prev-manifest, --prev-validation)")?;
                if inp.start != p.h0 + CARRY_AFTER {
                    return err(format!("shard {x}/{y} does not start at {}'s carry hour", p.build));
                }
                match p.carry.binary_search_by_key(&(y, x), |c| (c.1, c.0)) {
                    Ok(i) if p.carry[i].2 == want => {}
                    _ => return err(format!("carry {x}/{y} is not the carry_out of the last good build {}", p.build)),
                }
                let d = a.carry_dir.ok_or("snowpack_build: a warm build needs --carry-dir")?;
                if snowpack::sha256(&read_file(&xy_path(d, x, y, "bsc"), CARRY_MAX)?) != want {
                    return err(format!("carry {x}/{y} is not the one the shard used"));
                }
            }
            let co = read_file(&staged_carry(a.out, x, y), CARRY_MAX)?;
            let co_sha = snowpack::sha256(&co);
            if stat_sha(&st, "carry_sha256")? != Some(co_sha) {
                return err(format!("carry out {x}/{y} differs from its stats"));
            }
            let cout = decode_carry(&co)?;
            if cout.hour != a.h0 + CARRY_AFTER || cout.cells.len() != inp.cells.len() || cout.kernel != kernel
                || cout.format != snowpack::FORMAT || cout.ground != inp.ground || cout.adapter != inp.adapter {
                return err(format!("carry out {x}/{y} not the build's"));
            }
            rep.carry_out.push((x, y, co_sha));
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
            walked.push((x, y, carry_in));
        }
    }
    if rep.shards_in == 0 {
        return err("no inputs");
    }
    if !any_warm {
        rep.prev_build = None;
    }
    if rep.bytes > BUILD_MAX {
        return err("build over its size cap");
    }
    if rep.filled * 1000 > FILL_PERMILLE * rep.cell_records {
        return err(format!("{} of {} cell-records filled, over {FILL_PERMILLE} permille", rep.filled,
                           rep.cell_records));
    }
    if rep.agree_rows >= AGREE_MIN_ROWS && rep.agree * 1000 < AGREE_PERMILLE * rep.agree_rows {
        return err(format!("IMS agreement {} of {} under {AGREE_PERMILLE} permille", rep.agree, rep.agree_rows));
    }
    // the rebuild check (a consistency check, see rebuild_cell): the cell AND its carry cell, from re-read files whose
    // bytes must still be the ones validated above
    picks.sort();
    picks.truncate(REBUILD_CELLS);
    picks.sort_by_key(|p| (p.2, p.1, p.4, p.3));
    let mut cache: Option<((u16, u16), Input, Option<Carry>, Carry, Option<snowpack::Shard>)> = None;
    for &(_, x, y, ci, cj) in &picks {
        if cache.as_ref().map(|c| c.0) != Some((x, y)) {
            let inp = decode_input(&read_file(&xy_path(a.inputs_dir, x, y, "bsi"), INPUT_MAX)?)?;
            let carry_in = walked.iter().find(|w| (w.0, w.1) == (x, y)).and_then(|w| w.2);
            let cin = match (carry_in, a.carry_dir) {
                (Some(want), Some(d)) => {
                    let b = read_file(&xy_path(d, x, y, "bsc"), CARRY_MAX)?;
                    if snowpack::sha256(&b) != want {
                        return err(format!("carry {x}/{y} changed during finish"));
                    }
                    Some(decode_carry(&b)?)
                }
                (Some(_), None) => return err("a warm build needs --carry-dir"),
                (None, _) => None,
            };
            let co = read_file(&staged_carry(a.out, x, y), CARRY_MAX)?;
            if rep.carry_out.iter().find(|c| (c.0, c.1) == (x, y)).map(|c| c.2) != Some(snowpack::sha256(&co)) {
                return err(format!("carry out {x}/{y} changed during finish"));
            }
            let pp = xy_path(a.out, x, y, "bsp");
            let shard = match refs.iter().find(|r| (r.x, r.y) == (x, y)) {
                Some(r) => {
                    let b = read_file(&pp, SHARD_MAX)?;
                    if snowpack::sha256(&b) != r.sha256 {
                        return err(format!("shard {x}/{y} changed during finish"));
                    }
                    Some(snowpack::decode_shard_unhashed(&b, x, y, a.h0, WINDOW_HOURS)?)
                }
                None => None,
            };
            cache = Some(((x, y), inp, cin, decode_carry(&co)?, shard));
        }
        let (_, inp, cin, cout, shard) = cache.as_ref().unwrap();
        let c = inp.cells.iter().find(|c| (c.ci, c.cj) == (ci, cj)).ok_or("snowpack_build: rebuild cell")?;
        let init = cin.as_ref().and_then(|p| find_carry(p, ci, cj));
        let (cell, present, carry) = rebuild_cell(inp, c, init, cin.is_none());
        let got = shard.as_ref().and_then(|s| s.cell(ci, cj));
        if got != if present { Some(&cell) } else { None } {
            return err(format!("cell ({ci},{cj}) rebuilt differently"));
        }
        if find_carry(cout, ci, cj) != Some(&carry) {
            return err(format!("carry cell ({ci},{cj}) rebuilt differently"));
        }
        rep.rebuilt += 1;
    }
    drop(cache);
    refs.sort_by_key(|r| (r.x, r.y));
    rep.shards_out = refs.len() as u64;
    let build = snowpack::id_for_inventory(a.h0, &refs);
    let mut inputs = a.sources.clone();
    if inputs.iter().any(|s| s.0 == "bsni" || s.0 == "bsnc" || s.0 == "carry_out") {
        return err("sources may not name bsni, bsnc or carry_out");
    }
    let carry_in: [u8; 32] = bsnc.finalize().into();
    rep.carry_in = Some(carry_in);
    inputs.push(("bsni".into(), bsni.finalize().into()));
    inputs.push(("bsnc".into(), carry_in));
    inputs.push(("carry_out".into(), carry_list_sha(&rep.carry_out)));
    inputs.sort();
    let m = snowpack::Manifest { build: build.clone(), h0: a.h0, hours: WINDOW_HOURS, cold_start: rep.cold_start,
                                 code_ref: a.code_ref.into(), inputs, shards: refs };
    let mb = snowpack::encode_manifest(&m)?;
    // promote the carries last (before validation.json and manifest.json): an atomic copy of the bytes validated (the
    // staged file stays, so finish can be rerun; finish removes the copies again if a later write fails)
    for &(x, y, h) in &rep.carry_out {
        let b = read_file(&staged_carry(a.out, x, y), CARRY_MAX)?;
        if snowpack::sha256(&b) != h {
            return err(format!("carry out {x}/{y} changed during finish"));
        }
        write_file(&promoted_carry(a.out, x, y), &b)?;
    }
    rep.good = true;
    rep.build = Some(build);
    Ok(mb)
}

/// --expect: the land shards, one "x y" per line (blank lines ignored).
fn parse_expect(text: &str) -> Result<Vec<(u16, u16)>, String> {
    let mut out = Vec::new();
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        let mut it = line.split_whitespace();
        match (it.next().and_then(|v| v.parse().ok()), it.next().and_then(|v| v.parse().ok()), it.next()) {
            (Some(x), Some(y), None) => out.push((x, y)),
            _ => return err(format!("bad expect line {line:?}")),
        }
    }
    Ok(out)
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

/// The kernel's identity: SHA-256 over the kernel sources and this file (LF line ends, each followed by a 0 byte).
/// The carry header holds it, so a carry from other code is never continued; validation.json reports it.
pub fn kernel_sha256() -> [u8; 32] {
    use sha2::{Digest, Sha256};
    static K: std::sync::OnceLock<[u8; 32]> = std::sync::OnceLock::new();
    *K.get_or_init(|| {
        let mut code = Sha256::new();
        for source in [include_str!("../snow.rs"), include_str!("../snowfield.rs"), include_str!("../snowobs.rs"),
                       include_str!("../snowobs/bands.rs"), include_str!("../snowpack/calendar.rs"),
                       include_str!("../snowpack.rs"), include_str!("snowpack_build.rs")] {
            code.update(source.replace("\r\n", "\n").as_bytes());
            code.update([0]);
        }
        code.finalize().into()
    })
}

fn metadata() -> String {
    format!("{{\"format\":\"BSNP-v{}\",\"carry\":\"BSNC-v{VERSION}\",\"input\":\"BSNI-v{VERSION}\",\
             \"kernel_sha256\":\"{}\",\"zstd\":\"{}\"}}", snowpack::FORMAT, snowpack::hex(&kernel_sha256()),
            zstd::zstd_safe::version_string())
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let opt = |k: &str| args.iter().position(|a| a == k).and_then(|i| args.get(i + 1)).map(|s| s.as_str());
    let text = |p: &str, cap: usize| -> Result<String, String> {
        String::from_utf8(read_file(Path::new(p), cap)?).map_err(|_| format!("snowpack_build: {p} is not UTF-8"))
    };
    let res: Result<(), String> = match args.first().map(|s| s.as_str()) {
        #[cfg(feature = "snowpack-assemble")]
        Some("assemble") => assemble::command(&args[1..]),
        #[cfg(feature = "snowpack-assemble")]
        Some("bake-regime") => assemble::bake_regime_command(&args[1..]),
        Some("metadata") => {
            println!("{}", metadata());
            Ok(())
        }
        Some("selftest") => goldens().map(|_| println!("goldens ok")),
        Some("shard") => match (opt("--input"), opt("--out")) {
            (Some(i), Some(o)) => shard_cmd(Path::new(i), opt("--carry").map(Path::new), Path::new(o)).map(|_| ()),
            _ => err("shard --input X.bsi [--carry PREV.bsc] --out DIR"),
        },
        Some("carry-check") => match (opt("--carry"), opt("--ground"), opt("--adapter").and_then(|a| a.parse().ok())) {
            (Some(c), Some(g), Some(ad)) => read_file(Path::new(c), CARRY_MAX).map(|b| match carry_check(&b, g, ad) {
                Ok(h) => println!("warm {h}"),
                Err(e) => println!("cold {e}"),
            }),
            _ => err("carry-check --carry PREV.bsc --ground ID --adapter N"),
        },
        Some("finish") => (|| {
            let (out, h0, code_ref, sources, inputs, expect) = match (opt("--out"), opt("--h0"), opt("--code-ref"),
                                                                       opt("--sources"), opt("--inputs-dir"),
                                                                       opt("--expect")) {
                (Some(a), Some(b), Some(c), Some(d), Some(e), Some(f)) => (a, b, c, d, e, f),
                _ => return err("finish --out DIR --h0 YYYYMMDDHH --code-ref REF --sources FILE --inputs-dir D \
                                 --expect FILE [--carry-dir D --prev-manifest FILE --prev-validation FILE]"),
            };
            let prev = match (opt("--prev-manifest"), opt("--prev-validation")) {
                (Some(m), Some(v)) => Some((Path::new(m), Path::new(v))),
                (None, None) => None,
                _ => return err("--prev-manifest and --prev-validation go together"),
            };
            let h0 = snowpack::h0_parse(h0).ok_or("snowpack_build: bad --h0")?;
            let expect = parse_expect(&text(expect, 1 << 20)?)?;
            let rep = finish(&FinishArgs { out: Path::new(out), h0, code_ref, sources: parse_sources(&text(sources, 1 << 20)?)?,
                                           inputs_dir: Path::new(inputs), carry_dir: opt("--carry-dir").map(Path::new),
                                           expect: &expect, prev, goldens: true });
            println!("{}", rep.json(h0).trim_end());
            if rep.good { Ok(()) } else { err(rep.error.unwrap_or_default()) }
        })(),
        _ => {
            let extra = if cfg!(feature = "snowpack-assemble") { "|assemble|bake-regime" } else { "" };
            err(format!("usage: snowpack_build shard|carry-check|finish|selftest|metadata{extra}"))
        }
    };
    if let Err(e) = res {
        eprintln!("{e}");
        let cold = args.first().map(|s| s.as_str()) == Some("shard") && e.contains(COLD_REQUIRED);
        std::process::exit(if cold { 3 } else { 1 });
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
    const GROUND: &str = "snowground-v2-test";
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
            InCell { ci, cj, z_cell, zmin, zmax, regime, clear_layer, sea: false, filled: 0, today, before, clear,
                     forcing }
        }).collect();
        Input { x: SX, y: SY, h0, hours: WINDOW_HOURS, start, adapter: ADAPTER_VERSION_TODO, ground: GROUND.into(),
                cells, seeds: vec![HALO] }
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
                    let mut roads = snowpack::cold_roads(&prof, recs[0], &site, regime as i64);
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
    fn j2b_cold_start_is_the_live_replays() {
        // a cell alone in its ring (a profile of one height): init_rows starts each row's roads as a live replay at the
        // row's height does, whatever the depth and the first hour's fall (Codex's fourth review; the hours after:
        // snowpack.rs a_cold_start_is_the_live_replays)
        let (mut x, mut seeded) = (712u64, 0);
        for case in 0..300u64 {
            let mut rec = Rec::try_from(&snowpack::sample_records(case, 1)[..]).unwrap();
            rec[F_DEPTH] = [MISSING, 0, 30, 136, 1500, 40_000][(case % 6) as usize];
            rec[F_PRECIP] = mixer(&mut x, 6001) as i32;
            rec[F_SNOWWE] = MISSING;
            let c = InCell { ci: 161, cj: 130, z_cell: 2000, zmin: 0, zmax: 4000, regime: (case / 6 % 5) as u8,
                             forcing: vec![rec], ..InCell::default() };
            let inp = Input { x: SX, y: SY, cells: vec![c], ..Input::default() };
            let (rows, _, _) = init_rows(&inp, &inp.cells[0], None, true);
            for rr in &rows {
                let live = snow::start_roads(snow::Lying::of_record(&rec, &rr.site), &rec, &rr.site,
                                             inp.cells[0].regime as i64);
                assert_eq!(rr.roads, live, "case {case} row {}: {rec:?}", rr.k);
                seeded += (live != [Road::default(); ROADS]) as usize;
            }
        }
        assert!(seeded > 500, "{seeded} rows with old snow");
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
            let cout = decode_carry(&builds[b].carry).unwrap();
            for c in &inp.cells {
                let init = carry.as_ref().and_then(|p| find_carry(p, c.ci, c.cj));
                let (cell, present, cc) = rebuild_cell(&inp, c, init, carry.is_none());
                assert!(present);
                assert_eq!(shard.cell(c.ci, c.cj), Some(&cell));
                assert_eq!(find_carry(&cout, c.ci, c.cj), Some(&cc));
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
        let hdr = 16 + 2 + 32 + 4 + 1 + GROUND.len();
        assert!(bad(&|r| r[hdr + 7 + 24] = 2)); // the first ground's crust
        assert!(bad(&|r| r[hdr + 7 + 3] = 0x80)); // a negative swe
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

    #[test]
    fn j2b_icy_roads_are_present() {
        // no snow anywhere, clean roads: a cell is in the pack from the hour its roads ice in the window, not for rain,
        // a frosty night, or ice only after the window (no reader asks for those hours)
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(|_| (0..LEN).map(dry).collect()).collect();
        let mut base = input(0, &all);
        base.seeds[0].3 = 0;
        for c in base.cells.iter_mut() {
            for o in [&mut c.today, &mut c.before, &mut c.clear] {
                for v in o.counts.iter_mut() {
                    *v = [v[0], 0, v[2], 0];
                }
            }
        }
        let first = COLD_CATCH as usize;
        // (hour of the window, hours, t, dew point, rain)
        let runs: [(&str, usize, usize, i32, i32, i32, bool); 5] = [
            ("freezing rain", 10, 6, -300, -300, 300, true),
            ("... in the last hour", 35, 1, -300, -300, 300, true),
            ("... after the window", 36, 6, -300, -300, 300, false),
            ("rain", 10, 6, 600, 500, 300, false),
            ("a frosty night", 10, 8, -300, -250, 0, false),
        ];
        for (what, from, n, t, td, p, want) in runs {
            let mut inp = base.clone();
            for r in &mut inp.cells[1].forcing[first + from..first + from + n] {
                (r[F_T2M], r[F_TD], r[F_TSURF], r[F_PRECIP]) = (t, td, t, p);
                (r[F_SNOWWE], r[F_SW], r[F_WIND], r[F_ZFREEZE]) = (0, 0, 20, 3000);
            }
            let ib = encode_input(&inp).unwrap();
            let built = build_shard(&ib, None).unwrap();
            assert_eq!(built.shard.is_some(), want, "{what}: {}", built.stats);
            let (cell, present, _) = rebuild_cell(&inp, &inp.cells[1], None, true);
            assert_eq!(present, want, "{what}: finish's re-step");
            if let Some(b) = built.shard {
                let s = snowpack::decode_shard_unhashed(&b, SX, SY, H0, WINDOW_HOURS).unwrap();
                assert_eq!(s.cells, vec![cell], "{what}");
                assert_eq!(s.cells[0].roads_out(0, from + n - 1).unwrap()[3].cond, snow::ICE, "{what}");
            }
        }
    }

    fn tmp(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("j2b-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    fn fin(out: &Path, ins: &Path, h0: u32, carry: Option<&Path>, expect: &[(u16, u16)], prev: Option<&Path>)
           -> Report {
        let (pm, pv) = prev.map(|p| (p.join("manifest.json"), p.join("validation.json"))).unzip();
        finish(&FinishArgs { out, h0, code_ref: "v0.0.0-test",
                             sources: vec![("gfs.2026112900.f001".to_string(), snowpack::sha256(b"x"))],
                             inputs_dir: ins, carry_dir: carry, expect, prev: pm.as_deref().zip(pv.as_deref()),
                             goldens: false })
    }

    fn validation(out: &Path) -> serde_json::Value {
        serde_json::from_slice(&std::fs::read(out.join("validation.json")).unwrap()).unwrap()
    }

    const EX: [(u16, u16); 1] = [(SX, SY)];

    #[test]
    fn j2b_finish_fails_closed() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("finish");
        let (ins1, out1, ins2, out2) = (d.join("in1"), d.join("out1"), d.join("in2"), d.join("out2"));
        write_file(&xy_path(&ins1, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        write_file(&xy_path(&ins2, SX, SY, "bsi"), &encode_input(&input(1, &all)).unwrap()).unwrap();
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        let rep = fin(&out1, &ins1, H0, None, &EX, None);
        assert!(rep.good, "{:?}", rep.error);
        assert_eq!((rep.rebuilt, rep.present, rep.cold_start), (3, 3, true));
        let m = snowpack::parse_manifest_unhashed(&std::fs::read(out1.join("manifest.json")).unwrap()).unwrap();
        assert_eq!(Some(m.build.clone()), rep.build);
        for k in ["bsni", "bsnc", "carry_out"] {
            assert!(m.inputs.iter().any(|i| i.0 == k), "{k}");
        }
        assert!(std::fs::read_to_string(out1.join("validation.json")).unwrap().starts_with("{\"good\":true"));
        // warm, from the cold build's promoted carry, continuing that good build
        shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), Some(&promoted_carry(&out1, SX, SY)), &out2).unwrap();
        let rep = fin(&out2, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, Some(&out1));
        assert!(rep.good && !rep.cold_start, "{:?}", rep.error);
        // without the carry it used, it fails
        assert!(!fin(&out2, &ins2, H0 + 6, None, &EX, Some(&out1)).good);
        assert!(!out2.join("manifest.json").exists());
        // a tampered shard: no manifest, validation.json says why
        let sp = xy_path(&out1, SX, SY, "bsp");
        let mut b = std::fs::read(&sp).unwrap();
        let n = b.len();
        b[n - 3] ^= 1;
        std::fs::write(&sp, &b).unwrap();
        let rep = fin(&out1, &ins1, H0, None, &EX, None);
        assert!(!rep.good);
        assert!(!out1.join("manifest.json").exists());
        let v = validation(&out1);
        assert_eq!(v["good"], serde_json::Value::Bool(false));
        assert!(v["error"].as_str().unwrap().contains("differs"));
        // a missing stats file (a shard that failed) fails the build
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        assert!(fin(&out1, &ins1, H0, None, &EX, None).good);
        std::fs::remove_file(xy_path(&out1.join("stats"), SX, SY, "json")).unwrap();
        assert!(!fin(&out1, &ins1, H0, None, &EX, None).good);
        // a failing shard leaves no outputs
        assert!(shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), None, &out1).is_err());
        for p in [xy_path(&out1, SX, SY, "bsp"), staged_carry(&out1, SX, SY), promoted_carry(&out1, SX, SY),
                  xy_path(&out1.join("stats"), SX, SY, "json")] {
            assert!(!p.exists(), "{}", p.display());
        }
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_kernel_mismatch_refuses_warm() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let cold = build_shard(&encode_input(&input(0, &all)).unwrap(), None).unwrap();
        let i1 = encode_input(&input(1, &all)).unwrap();
        assert_eq!(carry_check(&cold.carry, GROUND, ADAPTER_VERSION_TODO), Ok(H0 + CARRY_AFTER));
        assert!(build_shard(&i1, Some(&cold.carry)).is_ok());
        let c = decode_carry(&cold.carry).unwrap();
        assert_eq!((c.kernel, c.format, c.ground.as_str()), (kernel_sha256(), snowpack::FORMAT, GROUND));
        let tampered = |f: &dyn Fn(&mut Carry)| {
            let mut t = c.clone();
            f(&mut t);
            encode_carry(&t).unwrap()
        };
        for (what, b) in [("kernel_sha256", tampered(&|t| t.kernel[0] ^= 1)),
                          ("pack format", tampered(&|t| t.format += 1)),
                          ("ground pack", tampered(&|t| t.ground = "snowground-v3".into())),
                          ("adapter", tampered(&|t| t.adapter += 1))] {
            let e = build_shard(&i1, Some(&b)).unwrap_err();
            assert!(e.contains(COLD_REQUIRED) && e.contains(what), "{e}");
            assert!(carry_check(&b, GROUND, ADAPTER_VERSION_TODO).unwrap_err().contains(COLD_REQUIRED));
        }
        // a new adapter in the input: a cold start
        let mut i1a = input(1, &all);
        i1a.adapter += 1;
        let e = build_shard(&encode_input(&i1a).unwrap(), Some(&cold.carry)).unwrap_err();
        assert!(e.contains(COLD_REQUIRED) && e.contains("adapter"), "{e}");
        assert!(carry_check(&cold.carry, GROUND, ADAPTER_VERSION_TODO + 1).is_err());
        // an older carry version, or a new ground pack in the input: a cold start too
        let mut raw = inflate(&cold.carry, CARRY_MAX).unwrap();
        raw[4..6].copy_from_slice(&1u16.to_le_bytes());
        assert!(build_shard(&i1, Some(&deflate(&raw).unwrap())).unwrap_err().contains(COLD_REQUIRED));
        let mut i1g = input(1, &all);
        i1g.ground = "snowground-v3".into();
        assert!(build_shard(&encode_input(&i1g).unwrap(), Some(&cold.carry)).unwrap_err().contains(COLD_REQUIRED));
        // a damaged body is a hard error, not a silent cold start
        let mut raw = inflate(&cold.carry, CARRY_MAX).unwrap();
        raw.push(0);
        let e = build_shard(&i1, Some(&deflate(&raw).unwrap())).unwrap_err();
        assert!(!e.contains(COLD_REQUIRED), "{e}");
        // the input's ground id is checked like a name
        let mut bad = input(0, &all);
        bad.ground = "../x".into();
        assert!(encode_input(&bad).is_err());
    }

    #[test]
    fn j2b_expect_gap_fails() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("expect");
        let (ins, out) = (d.join("in"), d.join("out"));
        write_file(&xy_path(&ins, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        shard_cmd(&xy_path(&ins, SX, SY, "bsi"), None, &out).unwrap();
        let e = |r: Report| r.error.unwrap_or_default();
        assert!(e(fin(&out, &ins, H0, None, &[(SX, SY), (SX + 1, SY)], None)).contains("land shard 11/8 has no input"));
        assert!(!out.join("manifest.json").exists());
        assert!(e(fin(&out, &ins, H0, None, &[(SX + 1, SY)], None)).contains("not an expected land shard"));
        assert!(e(fin(&out, &ins, H0, None, &[], None)).contains("not an expected land shard"));
        assert!(e(fin(&out, &ins, H0, None, &[(SX, SY), (SX, SY)], None)).contains("repeated"));
        assert!(e(fin(&out, &ins, H0, None, &[(SHARDS_X, 0), (SX, SY)], None)).contains("outside the grid"));
        // a file of a shard without an input in the output: the manifest must list exactly what is uploaded
        let stray = xy_path(&out, SX + 1, SY, "bsp");
        write_file(&stray, b"x").unwrap();
        assert!(e(fin(&out, &ins, H0, None, &EX, None)).contains("has no input in this build"));
        remove(&stray);
        assert!(fin(&out, &ins, H0, None, &EX, None).good);
        assert_eq!(parse_expect("10 8\n\n11 8\n").unwrap(), vec![(10, 8), (11, 8)]);
        assert!(parse_expect("10\n").is_err() && parse_expect("a b\n").is_err() && parse_expect("1 2 3\n").is_err());
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_carry_staged_until_finish() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("staging");
        let (ins, out) = (d.join("in"), d.join("out"));
        write_file(&xy_path(&ins, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        let built = shard_cmd(&xy_path(&ins, SX, SY, "bsi"), None, &out).unwrap();
        let (staged, promoted) = (staged_carry(&out, SX, SY), promoted_carry(&out, SX, SY));
        assert!(staged.exists() && !promoted.exists());
        // a failed finish promotes nothing and lists no carry
        let rep = fin(&out, &ins, H0, None, &[(SX, SY), (SX + 1, SY)], None);
        assert!(!rep.good && staged.exists() && !promoted.exists() && !out.join("manifest.json").exists());
        let v = validation(&out);
        assert_eq!(v["carry_out"], serde_json::json!([]));
        assert_eq!(v["carry_out_sha256"], serde_json::Value::Null);
        assert_eq!(v["kernel_sha256"].as_str(), Some(snowpack::hex(&kernel_sha256()).as_str()));
        assert_eq!(v["code_ref"].as_str(), Some("v0.0.0-test"));
        // a good finish promotes the validated bytes and records them (item 15's fields)
        let rep = fin(&out, &ins, H0, None, &EX, None);
        assert!(rep.good, "{:?}", rep.error);
        assert_eq!(std::fs::read(&promoted).unwrap(), built.carry);
        let v = validation(&out);
        let sha = snowpack::sha256(&built.carry);
        assert_eq!(v["carry_out"], serde_json::json!([[SX, SY, snowpack::hex(&sha)]]));
        let list_sha = carry_list_sha(&[(SX, SY, sha)]);
        assert_eq!(v["carry_out_sha256"].as_str(), Some(snowpack::hex(&list_sha).as_str()));
        let m = snowpack::parse_manifest_unhashed(&std::fs::read(out.join("manifest.json")).unwrap()).unwrap();
        let input_of = |k: &str| m.inputs.iter().find(|i| i.0 == k).map(|i| snowpack::hex(&i.1));
        assert_eq!(input_of("carry_out"), Some(snowpack::hex(&list_sha)));
        assert_eq!(v["carry_in_sha256"].as_str().map(String::from), input_of("bsnc"));
        assert_eq!((v["prev_build"].clone(), v["ground"].as_str()), (serde_json::Value::Null, Some(GROUND)));
        assert_eq!(v["kernel_sha256"].as_str(), Some(snowpack::hex(&kernel_sha256()).as_str()));
        // the rebuild check compares the carry cell: a staged carry changed (stats patched to match) fails late,
        // and the promoted copy is taken back
        let mut c = decode_carry(&built.carry).unwrap();
        c.cells[0].rows[0].ground[0].swe += 1;
        let cb = encode_carry(&c).unwrap();
        std::fs::write(&staged, &cb).unwrap();
        let sp = xy_path(&out.join("stats"), SX, SY, "json");
        let mut st: serde_json::Value = serde_json::from_slice(&std::fs::read(&sp).unwrap()).unwrap();
        st["carry_sha256"] = snowpack::hex(&snowpack::sha256(&cb)).into();
        std::fs::write(&sp, serde_json::to_vec(&st).unwrap()).unwrap();
        let rep = fin(&out, &ins, H0, None, &EX, None);
        assert!(rep.error.as_deref().unwrap_or("").contains("carry cell"), "{:?}", rep.error);
        assert!(!promoted.exists() && !out.join("manifest.json").exists());
        // a new shard run takes back a promoted carry of its shard
        shard_cmd(&xy_path(&ins, SX, SY, "bsi"), None, &out).unwrap();
        assert!(fin(&out, &ins, H0, None, &EX, None).good && promoted.exists());
        shard_cmd(&xy_path(&ins, SX, SY, "bsi"), None, &out).unwrap();
        assert!(!promoted.exists());
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_chain_of_custody() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("custody");
        let (ins1, out1, ins2, out2, fake) = (d.join("in1"), d.join("out1"), d.join("in2"), d.join("out2"), d.join("fake"));
        write_file(&xy_path(&ins1, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        write_file(&xy_path(&ins2, SX, SY, "bsi"), &encode_input(&input(1, &all)).unwrap()).unwrap();
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        let first = fin(&out1, &ins1, H0, None, &EX, None);
        assert!(first.good);
        let carry = promoted_carry(&out1, SX, SY);
        shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), Some(&carry), &out2).unwrap();
        // a warm finish needs the last good build
        let rep = fin(&out2, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, None);
        assert!(rep.error.as_deref().unwrap_or("").contains("last good build"), "{:?}", rep.error);
        let rep = fin(&out2, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, Some(&out1));
        assert!(rep.good, "{:?}", rep.error);
        assert_eq!(rep.prev_build, first.build);
        let v = validation(&out2);
        assert_eq!(v["prev_build"].as_str(), first.build.as_deref());
        assert_eq!(v["cold_start"], serde_json::Value::Bool(false));
        // a valid carry that is not the last good build's (same kernel, ground, hour): refused
        let mut c = decode_carry(&std::fs::read(&carry).unwrap()).unwrap();
        c.cells[0].rows[0].ground[0].swe += 1;
        write_file(&xy_path(&fake.join("carry"), SX, SY, "bsc"), &encode_carry(&c).unwrap()).unwrap();
        shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), Some(&xy_path(&fake.join("carry"), SX, SY, "bsc")), &out2).unwrap();
        let rep = fin(&out2, &ins2, H0 + 6, Some(&fake.join("carry")), &EX, Some(&out1));
        assert!(rep.error.as_deref().unwrap_or("").contains("not the carry_out"), "{:?}", rep.error);
        assert!(!promoted_carry(&out2, SX, SY).exists());
        // the previous validation must be its manifest's good one, with the listed carries
        shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), Some(&carry), &out2).unwrap();
        let vp = out1.join("validation.json");
        let good_v = std::fs::read(&vp).unwrap();
        let mut pv: serde_json::Value = serde_json::from_slice(&good_v).unwrap();
        pv["carry_out"][0][2] = snowpack::hex(&[7u8; 32]).into();
        std::fs::write(&vp, serde_json::to_vec(&pv).unwrap()).unwrap();
        assert!(!fin(&out2, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, Some(&out1)).good);
        pv = serde_json::from_slice(&good_v).unwrap();
        pv["good"] = false.into();
        std::fs::write(&vp, serde_json::to_vec(&pv).unwrap()).unwrap();
        assert!(!fin(&out2, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, Some(&out1)).good);
        std::fs::write(&vp, &good_v).unwrap();
        assert!(fin(&out2, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, Some(&out1)).good);
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_month_local_midnight_utc_minus_5() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let mut inp = input(0, &all);
        let start = inp.start as i64;
        let local = |i: usize| (start + i as i64 - 5).rem_euclid(24) as i32; // a UTC-5 cell's local hour
        let n = inp.cells[0].forcing.len();
        let midnight = (100..n).find(|&i| local(i) == 0).unwrap();
        let utc0 = (100..n).find(|&i| (start + i as i64).rem_euclid(24) == 0).unwrap();
        assert_eq!(local(utc0), 19);
        let set = |inp: &mut Input, turn: usize, from: i32, to: i32| {
            for (i, r) in inp.cells[0].forcing.iter_mut().enumerate() {
                r[F_HOUR] = local(i);
                r[F_MONTH] = if i < turn { from } else { to };
            }
        };
        set(&mut inp, midnight, 1, 2);
        assert!(check_input(&inp).is_ok());
        assert!(build_shard(&encode_input(&inp).unwrap(), None).is_ok());
        set(&mut inp, midnight, 12, 1);
        assert!(check_input(&inp).is_ok());
        // the UTC month turns at 19:00 local here; an hour after midnight is not midnight either
        for turn in [utc0, midnight + 1, midnight - 1] {
            set(&mut inp, turn, 1, 2);
            assert!(check_input(&inp).unwrap_err().contains("hour or month jumps"), "turn at local {}", local(turn));
        }
        // two months in one step, or back a month: refused
        set(&mut inp, midnight, 1, 3);
        assert!(check_input(&inp).is_err());
        set(&mut inp, midnight, 2, 1);
        assert!(check_input(&inp).is_err());
    }

    /// Build b's input as a cold start (240 h of records before its H0).
    fn cold_input(b: usize, all: &[Vec<Rec>]) -> Input {
        let mut i = input(b, all);
        let start = i.h0 - COLD_CATCH;
        i.start = start;
        for (k, c) in i.cells.iter_mut().enumerate() {
            c.forcing = all[k][(start - BASE) as usize..(i.h0 + 42 - BASE) as usize].to_vec();
        }
        i
    }

    fn tree_has_tmp(d: &Path) -> bool {
        std::fs::read_dir(d).map(|it| it.flatten().any(|e| {
            let p = e.path();
            if p.is_dir() { tree_has_tmp(&p) } else { p.to_string_lossy().ends_with(".tmp") }
        })).unwrap_or(false)
    }

    #[test]
    fn j2b_fill_gaps_rule() {
        let n = 14;
        let clock: Vec<(i32, i32)> = (0..n).map(|i| ((i % 24) as i32, 7)).collect();
        let mut own: Vec<Option<Rec>> = (0..n).map(|i| { let mut r = dry(i); r[F_T2M] = 1000 + i as i32; Some(r) }).collect();
        // hours 3..=11 rejected: 3..=8 hold hour 2 (within 6 h), 9..=11 take the neighbours' mean
        for r in own.iter_mut().take(12).skip(3) {
            *r = None;
        }
        let nb = |t: i32, tw: i32| -> Vec<Option<Rec>> {
            (0..n).map(|i| { let mut r = dry(i); r[F_T2M] = t; r[F_TW] = tw; r[F_HOUR] = 99; Some(r) }).collect()
        };
        let (a, mut b) = (nb(100, MISSING), nb(101, 40));
        b[10] = None; // a neighbour's own gap is skipped, not filled first
        let (recs, filled) = fill_gaps(&own, &[a.clone(), b.clone()], &clock, 0).unwrap();
        assert_eq!((recs.len(), filled), (n, 9));
        for i in 3..=8 {
            let mut want = own[2].unwrap();
            want[F_HOUR] = clock[i].0;
            assert_eq!(recs[i], want, "hour {i} holds hour 2 with its own clock");
        }
        assert_eq!((recs[9][F_T2M], recs[9][F_TW], recs[9][F_HOUR], recs[9][F_MONTH]), (101, 40, 9, 7)); // round half up
        assert_eq!((recs[10][F_T2M], recs[10][F_TW]), (100, MISSING));
        assert_eq!(recs[12], own[12].unwrap());
        // the neighbours' order does not matter; a hold reaches into the look-back hours, which are not counted
        assert_eq!(fill_gaps(&own, &[b.clone(), a.clone()], &clock, 0).unwrap().0, recs);
        let (r2, f2) = fill_gaps(&own, &[a.clone()], &clock, 4).unwrap();
        assert_eq!((r2.len(), f2, r2[0][F_T2M]), (n - 4, 8, own[2].unwrap()[F_T2M]));
        // nothing within 6 h and no valid neighbour: the shard fails
        assert!(fill_gaps(&own, &[], &clock, 0).is_err());
        assert!(fill_gaps(&own, &[a[..5].to_vec()], &clock, 0).is_err());
        assert_eq!(FILL_HOLD_H, 6);
    }

    #[test]
    fn j2b_filled_and_sea_counted() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("filled");
        let (ins, out) = (d.join("in"), d.join("out"));
        let nrec = (COLD_CATCH + 42) as u64;
        let run = |inp: &Input| -> Report {
            write_file(&xy_path(&ins, SX, SY, "bsi"), &encode_input(inp).unwrap()).unwrap();
            shard_cmd(&xy_path(&ins, SX, SY, "bsi"), None, &out).unwrap();
            fin(&out, &ins, H0, None, &EX, None)
        };
        let mut inp = input(0, &all);
        inp.cells[0].filled = 5;
        inp.cells[1].sea = true;
        let rep = run(&inp);
        assert!(rep.good, "{:?}", rep.error);
        let st = std::fs::read_to_string(xy_path(&out.join("stats"), SX, SY, "json")).unwrap();
        assert!(st.contains("\"filled\":5,\"filled_cells\":1,") && st.contains("\"sea_forcing\":1"), "{st}");
        let v = validation(&out);
        assert_eq!((v["filled"].as_u64(), v["filled_cells"].as_u64(), v["sea_forcing"].as_u64()), (Some(5), Some(1), Some(1)));
        assert_eq!(v["cell_records"].as_u64(), Some(3 * nrec));
        assert_eq!(v["filled_by_shard"], serde_json::json!([[SX, SY, 5]]));
        assert_eq!(v["adapter"].as_u64(), Some(ADAPTER_VERSION_TODO as u64));
        // the stats must agree with the input
        let sp = xy_path(&out.join("stats"), SX, SY, "json");
        std::fs::write(&sp, st.replace("\"filled\":5,", "\"filled\":4,")).unwrap();
        assert!(fin(&out, &ins, H0, None, &EX, None).error.unwrap_or_default().contains("filled or sea_forcing"));
        // over FILL_PERMILLE of the build's cell-records: the build fails (9 of 846 > 10 permille)
        inp.cells[0].filled = 9;
        let rep = run(&inp);
        assert!(!rep.good && rep.error.as_deref().unwrap_or("").contains("permille"), "{:?}", rep.error);
        assert!(!out.join("manifest.json").exists());
        assert_eq!(validation(&out)["filled"].as_u64(), Some(9));
        // a count over the cell's records, unknown flag bits: refused
        inp.cells[0].filled = nrec as u16 + 1;
        assert!(check_input(&inp).is_err() && encode_input(&inp).is_err());
        inp.cells[0].filled = 0;
        let mut raw = inflate(&encode_input(&inp).unwrap(), INPUT_MAX).unwrap();
        let flags = 41 + GROUND.len();
        assert_eq!((raw[flags], raw[flags + 1]), (0, 0));
        raw[flags] = 2;
        assert!(decode_input(&deflate(&raw).unwrap()).unwrap_err().contains("flags"));
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_clock_stuck_hour() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let base = input(0, &all);
        // steps at the given records: -1 (the hour repeats, dh 0) or +1 (dh 2)
        let with = |steps: &[(usize, i32)]| {
            let mut i = base.clone();
            for (r, rec) in i.cells[1].forcing.iter_mut().enumerate() {
                let shift: i32 = steps.iter().filter(|s| s.0 <= r).map(|s| s.1).sum();
                rec[F_HOUR] = (rec[F_HOUR] + shift).rem_euclid(24);
            }
            check_input(&i)
        };
        assert!(with(&[(50, -1)]).is_ok());
        assert!(with(&[(50, -1), (200, 1)]).is_ok());
        assert!(with(&[(50, -1), (100, -1)]).is_ok());
        let e = with(&[(50, -1), (100, -1), (150, -1)]).unwrap_err();
        assert!(e.contains("stuck") && e.contains("record 150"), "{e}");
        assert!(with(&[(50, 1), (100, -1), (150, 1)]).unwrap_err().contains("stuck"));
    }

    #[test]
    fn j2b_atomic_writes_and_out_guard() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("atomic");
        let f = d.join("a").join("b.json");
        write_file(&f, b"one").unwrap();
        write_file(&f, b"two").unwrap();
        assert_eq!(std::fs::read(&f).unwrap(), b"two");
        assert!(!tree_has_tmp(&d));
        let (ins1, out1, ins2) = (d.join("in1"), d.join("out1"), d.join("in2"));
        write_file(&xy_path(&ins1, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        write_file(&xy_path(&ins2, SX, SY, "bsi"), &encode_input(&input(1, &all)).unwrap()).unwrap();
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        assert!(fin(&out1, &ins1, H0, None, &EX, None).good);
        assert!(!tree_has_tmp(&out1));
        let files = [out1.join("manifest.json"), out1.join("validation.json"), promoted_carry(&out1, SX, SY),
                     xy_path(&out1, SX, SY, "bsp")];
        let before: Vec<Vec<u8>> = files.iter().map(|p| std::fs::read(p).unwrap()).collect();
        // the last good build's directory as the next build's --out: refused, nothing touched
        let e = shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), Some(&promoted_carry(&out1, SX, SY)), &out1).unwrap_err();
        assert!(e.contains("holds the manifest.json of H0"), "{e}");
        let rep = fin(&out1, &ins2, H0 + 6, Some(&out1.join("carry")), &EX, Some(&out1));
        assert!(!rep.good && rep.error.as_deref().unwrap_or("").contains("refusing"), "{:?}", rep.error);
        let after: Vec<Vec<u8>> = files.iter().map(|p| std::fs::read(p).unwrap()).collect();
        assert_eq!(before, after);
        // a manifest.json that does not parse: refused too
        let out3 = d.join("out3");
        write_file(&out3.join("manifest.json"), b"{").unwrap();
        assert!(shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out3).unwrap_err().contains("does not parse"));
        assert!(!fin(&out3, &ins1, H0, None, &EX, None).good && !out3.join("validation.json").exists());
        // the same H0: a shard rerun takes the finished build down first (manifest.json, validation.json, carry)
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        for p in [&files[0], &files[1], &files[2]] {
            assert!(!p.exists(), "{}", p.display());
        }
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_lost_carry_refused() {
        let all: Vec<Vec<Rec>> = (0..CELLS.len()).map(series).collect();
        let d = tmp("lost");
        let (ins1, out1, ins2, out2) = (d.join("in1"), d.join("out1"), d.join("in2"), d.join("out2"));
        write_file(&xy_path(&ins1, SX, SY, "bsi"), &encode_input(&input(0, &all)).unwrap()).unwrap();
        write_file(&xy_path(&ins2, SX, SY, "bsi"), &encode_input(&cold_input(1, &all)).unwrap()).unwrap();
        shard_cmd(&xy_path(&ins1, SX, SY, "bsi"), None, &out1).unwrap();
        assert!(fin(&out1, &ins1, H0, None, &EX, None).good);
        shard_cmd(&xy_path(&ins2, SX, SY, "bsi"), None, &out2).unwrap();
        // the last good build listed a carry for the shard, nothing that keys it changed: a cold shard is refused
        let rep = fin(&out2, &ins2, H0 + 6, None, &EX, Some(&out1));
        assert!(rep.error.as_deref().unwrap_or("").contains("lost carry"), "{:?}", rep.error);
        assert!(!out2.join("manifest.json").exists());
        // a deliberate full cold restart (no previous build) is allowed
        assert!(fin(&out2, &ins2, H0 + 6, None, &EX, None).good);
        // allowed when the previous validation's kernel, ground or adapter differs
        let vp = out1.join("validation.json");
        let good_v = std::fs::read(&vp).unwrap();
        for (k, val) in [("kernel_sha256", serde_json::json!(snowpack::hex(&[3u8; 32]))),
                         ("ground", serde_json::json!("snowground-v1")), ("adapter", serde_json::json!(99))] {
            let mut pv: serde_json::Value = serde_json::from_slice(&good_v).unwrap();
            pv[k] = val;
            std::fs::write(&vp, serde_json::to_vec(&pv).unwrap()).unwrap();
            let rep = fin(&out2, &ins2, H0 + 6, None, &EX, Some(&out1));
            assert!(rep.good, "{k}: {:?}", rep.error);
        }
        std::fs::write(&vp, &good_v).unwrap();
        assert!(!fin(&out2, &ins2, H0 + 6, None, &EX, Some(&out1)).good);
        // a previous build that is not older: refused (a copy, as finish clears its own --out first)
        let same = d.join("same");
        for f in ["manifest.json", "validation.json"] {
            write_file(&same.join(f), &std::fs::read(out1.join(f)).unwrap()).unwrap();
        }
        let e = fin(&out1, &ins1, H0, None, &EX, Some(&same)).error.unwrap_or_default();
        assert!(e.contains("not older"), "{e}");
        let _ = std::fs::remove_dir_all(&d);
    }

    #[test]
    fn j2b_goldens() {
        goldens().unwrap();
        assert!(metadata().contains("kernel_sha256"));
    }
}
