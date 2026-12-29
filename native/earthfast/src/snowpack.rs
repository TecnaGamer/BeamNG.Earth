//! The planet snow pack (local weather S1b, tq 120; the format: docs/HOSTING.md "Snow pack"): one build per GFS
//! cycle includes each 0.25-degree land cell with non-default S road or ground state or any modeled or observed snow
//! in its window. It holds the hourly S1 snow field computed from Open-Meteo, NSIDC and GIBS. This module defines
//! the format: the decoder and its schema checks (every byte of a shard is data from
//! the network), the integer replay a reader does (the hourly rows, the roads from the kernel state), and the
//! deterministic encoder the builder (bin/snowpack_build, J2) and the tests use.
//!
//! Files (all under `snowpack/v1/`, the trust chain TLS -> index -> manifest SHA-256 -> shard SHA-256):
//!
//!   - `index.json` (at most INDEX_MAX bytes): the builds, oldest first, each with its manifest's size and SHA-256;
//!   - `<build>/manifest.json` (MANIFEST_MAX): the build's H0, hours, inputs and every shard's size and SHA-256;
//!   - `<build>/<x>/<y>.bsp` (SHARD_MAX, inflating to at most INFLATE_MAX): a 4 x 4 degree shard, x = ci / 16,
//!     y = cj / 16 of its cells (snowfield.py cell_of: ci from 180 W eastwards, cj from 90 N southwards).
//!
//! A shard is a 20-byte header (magic `BSNP`, format, x, y, hours, H0, the inflated length) and one zstd frame
//! (content size declared, equal to the header's) holding the body, little-endian throughout:
//!
//!   u16 cells, then per cell sorted by (cj, ci), unique:
//!     header  u16 ci, u16 cj, i16 z_cell, i16 zmin, i16 zmax, i16 k_lo, u8 rows, u8 regime
//!     O       u32 ims_day, u32 ims_before, u32 clear_day (YYYYMMDD, 0 none), u8 clear_layer (0 none, 1 + CLEAR_LAYERS)
//!     T       hour 0: rows x 6 u8; each later hour: u8 n, then n x (u8 row, 6 u8), the rows that changed, ascending
//!     S       per row: 3 Ground (6 i32, u8 crust), 3 BinState (i8 bin, i8 cand, u8 runs), 10 Road (12 i32)
//!     F       NF fields x (hours + 6) i16 (field-major; MISSING = -32768); the last 6 records are lookahead only
//!
//! T's 6 values are snowfield.rs ROW_COLS 1..=6 (pole cover, pole bin, equator cover, equator bin, forest bin, age
//! class): a row's height is (k_lo + i) x BAND_M. S is the kernel state entering hour 0 (after the record before H0):
//! the open ground facing the pole and the equator and the forest floor as snowfield::run_band, the settled bins as
//! cell_table's states, the 10 road classes (P0..P4, then bridges) at the row's band_site; replaying F's records 0..=h
//! from S gives the kernel at hour h. The encoding is canonical (an unchanged row is never listed, nothing pads):
//! decode then encode gives the same bytes, and the decoder refuses everything else.
//!
//! Integers only after the encoder's one quantization (`quantize`): no float is read back, every loop runs in a fixed
//! order, so a shard gives the same rows, roads and `selftest` number on every platform.

use crate::snow::{self, Ground, Road, RoadOut, AADT, CLASSES, COVER_OF_BIN, DAY_CURVE, MISSING, NF, SNOW_LOOKAHEAD};
use crate::snowfield::{self, band_rows, band_site, step_band, BinState, MAX_ROWS};
use crate::snowobs::BAND_M;
use sha2::{Digest, Sha256};

pub const MAGIC: [u8; 4] = *b"BSNP";
/// The shard codec's format (the header's u16; a change of layout is a new format and a new `snowpack/vN/`).
pub const FORMAT: u16 = 1;
/// The pack's path prefix and the manifests' / index's "version".
pub const PACK_DIR: &str = "snowpack/v1";
pub const HEADER: usize = 20;
/// Cells a shard side (4 degrees of 0.25-degree cells) and the grid's cells and shards.
pub const SHARD_CELLS: u16 = 16;
pub const CELLS_X: u16 = 1440;
pub const CELLS_Y: u16 = 720;
pub const SHARDS_X: u16 = CELLS_X / SHARD_CELLS;
pub const SHARDS_Y: u16 = CELLS_Y / SHARD_CELLS;
/// The normal replay window (H0..H0+35).
pub const WINDOW_HOURS: u16 = 36;
/// Maximum forcing records per cell, including SNOW_LOOKAHEAD beyond the replay window.
pub const MAX_HOURS: u16 = 48;
/// Values of a T row (snowfield.rs ROW_COLS 1..=6).
pub const ROW_VALS: usize = 6;
pub const ROADS: usize = 2 * CLASSES;
/// Size caps (bytes): checked before anything is parsed or inflated.
pub const INDEX_MAX: usize = 64 << 10;
pub const MANIFEST_MAX: usize = 4 << 20;
pub const SHARD_MAX: usize = 4 << 20;
pub const INFLATE_MAX: usize = 16 << 20;
const WINDOW_LOG_MAX: u32 = 24;
const BUILD_MAX: u64 = 150_000_000;
/// Builds an index lists at most (the design keeps 28: 7 days of 4 a day).
pub const INDEX_BUILDS_MAX: usize = 64;
/// Inputs a manifest lists at most.
pub const MANIFEST_INPUTS_MAX: usize = 4096;
/// The builder's zstd level (any level decodes; the level is part of the builder's bytes, not the format).
pub const ZSTD_LEVEL: i32 = 19;
/// The clear-day layers (snowfield.py CLEAR_LAYERS): a cell's clear_layer is 1 + the index, 0 none.
pub const CLEAR_LAYERS: [&str; 2] = ["VIIRS_NOAA20_NDSI_Snow_Cover", "MODIS_Terra_NDSI_Snow_Cover"];
/// Ground heights a cell header may carry (m): the Dead Sea shore to above Everest.
pub const Z_MIN: i16 = -500;
pub const Z_MAX: i16 = 9000;
/// Maximum ground and road counters accepted in a saved state.
const STATE_COUNT_MAX: i32 = 1_000_000;
// Leave room for a full 42-hour replay at the forcing caps without wrapping stored i32 state.
const STATE_MASS_MAX: i32 = 10_000_000;

/// The physical range of each forcing field in kernel units (snow.rs F_*), and whether it may be MISSING. A shard
/// outside them is refused; the encoder refuses to write one.
pub const F_RANGE: [(i32, i32); NF] = [
    (-9000, 6000),  // F_T2M 0.01 degC
    (-9900, 6000),  // F_TD
    (-9000, 6000),  // F_TW
    (0, 30000),     // F_PRECIP 0.01 mm in the hour
    (0, 30000),     // F_SNOWWE
    (0, 1500),      // F_WIND 0.1 m/s
    (0, 1500),      // F_SW W/m2
    (-9000, 8000),  // F_TSURF 0.01 degC
    (-1000, 12000), // F_ZFREEZE m
    (0, 30000),     // F_DEPTH mm
    (0, 100),       // F_RH %
    (0, 23),        // F_HOUR
    (1, 12),        // F_MONTH
    (0, 100),       // F_CLOUD %
];
pub const F_MISSING_OK: [bool; NF] =
    [true, true, true, true, true, true, true, true, true, true, true, false, false, true];
/// Each field's kernel units per physical unit (degC, mm, m/s, W/m2, m, %, hour, month): quantize's factor.
pub const F_SCALE: [f64; NF] = [100.0, 100.0, 100.0, 100.0, 100.0, 10.0, 1.0, 100.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0];

/// One forcing value from its physical unit (F_SCALE's) into kernel units, the only float step of the pack: times the
/// field's scale (one IEEE multiply, no fused operation), rounded half away from zero. NaN is MISSING where the field
/// allows it; outside F_RANGE is an error (the builder fails closed rather than clamp).
pub fn quantize(field: usize, v: f64) -> Result<i32, String> {
    if field >= NF {
        return Err(format!("snowpack: no forcing field {field}"));
    }
    if v.is_nan() {
        return if F_MISSING_OK[field] { Ok(MISSING) } else { Err(format!("snowpack: field {field} missing")) };
    }
    let (lo, hi) = F_RANGE[field];
    quantize_scaled(v, F_SCALE[field], lo, hi)
        .ok_or_else(|| format!("snowpack: field {field} value {v} outside {lo}..{hi}"))
}

pub(crate) fn quantize_scaled(value: f64, scale: f64, lo: i32, hi: i32) -> Option<i32> {
    let rounded = (value * scale).round();
    (f64::from(lo)..=f64::from(hi))
        .contains(&rounded)
        .then_some(rounded as i32)
}

// ---------------------------------------------------------------------------------------------------------------------
// Dates (proleptic Gregorian, integers only)

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

#[path = "snowpack/calendar.rs"]
mod calendar;
pub(crate) use calendar::civil_from_days;

fn ymd_valid(y: i64, m: i64, d: i64) -> bool {
    (2000..=2199).contains(&y) && (1..=12).contains(&m) && d >= 1 && civil_from_days(days_from_civil(y, m, d)) == (y, m, d)
}

/// A YYYYMMDD date (2000..2199) as a day number since 1970-01-01, or None.
pub fn ymd_day(v: u32) -> Option<i64> {
    let (y, m, d) = ((v / 10_000) as i64, (v / 100 % 100) as i64, (v % 100) as i64);
    ymd_valid(y, m, d).then(|| days_from_civil(y, m, d))
}

/// "YYYYMMDDHH" (UTC) as hours since 1970-01-01T00Z, or None.
pub fn h0_parse(s: &str) -> Option<u32> {
    if s.len() != 10 || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let n: u64 = s.parse().ok()?;
    let (ymd, hh) = ((n / 100) as u32, (n % 100) as i64);
    if hh > 23 {
        return None;
    }
    Some((ymd_day(ymd)? * 24 + hh) as u32)
}

/// Hours since 1970-01-01T00Z as "YYYYMMDDHH".
pub fn h0_text(h: u32) -> String {
    let (y, m, d) = civil_from_days(h as i64 / 24);
    format!("{y:04}{m:02}{d:02}{:02}", h % 24)
}

/// The UTC date (YYYYMMDD) of an hour since 1970.
fn h0_ymd(h: u32) -> u32 {
    let (y, m, d) = civil_from_days(h as i64 / 24);
    (y * 10_000 + m * 100 + d) as u32
}

// ---------------------------------------------------------------------------------------------------------------------
// The grid

/// The shard (x, y) of a 0.25-degree cell (ci, cj).
pub fn shard_of(ci: u16, cj: u16) -> (u16, u16) {
    (ci / SHARD_CELLS, cj / SHARD_CELLS)
}

/// A cell's latitude x 100 as snowfield.py passes it to the kernel: round((the cell's south edge + 0.125) x 100) in
/// Python, ties to even (the centre is always an odd number of half hundredths: 9000 - 25 cj - 12.5).
pub fn lat_e2_of(cj: u16) -> i32 {
    let twice = 18_000 - 50 * cj as i32 - 25; // (2 x the centre x 100: odd)
    let lo = (twice - 1).div_euclid(2);
    if lo % 2 == 0 { lo } else { lo + 1 }
}

/// A build id: `YYYYMMDDHH-<12 lowercase hex>`, its date part a valid hour. Returns H0 (hours since 1970).
pub fn build_h0(id: &str) -> Option<u32> {
    let b = id.as_bytes();
    if b.len() != 23 || b[10] != b'-' || !b[11..].iter().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    h0_parse(&id[..10])
}

#[cfg_attr(not(test), allow(dead_code))] // Used by the J5 reader.
pub fn manifest_path(build: &str) -> Result<String, String> {
    build_h0(build).ok_or_else(|| "snowpack: bad build id".to_string())?;
    Ok(format!("{PACK_DIR}/{build}/manifest.json"))
}

pub fn shard_path(build: &str, x: u16, y: u16) -> Result<String, String> {
    build_h0(build).ok_or_else(|| "snowpack: bad build id".to_string())?;
    if x >= SHARDS_X || y >= SHARDS_Y {
        return Err("snowpack: shard outside the grid".into());
    }
    Ok(format!("{PACK_DIR}/{build}/{x}/{y}.bsp"))
}

#[cfg_attr(not(test), allow(dead_code))] // Used by the J5 reader.
pub const INDEX_PATH: &str = "snowpack/v1/index.json";

// ---------------------------------------------------------------------------------------------------------------------
// Records

/// A row's kernel state entering hour 0: the open ground facing the pole and the equator and the forest floor
/// (snowfield::run_band's three packs), the settled bins (pole, equator, forest: cell_table's states), the road
/// classes P0..P4 then their bridges at the row's band_site.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RowState {
    pub ground: [Ground; 3],
    pub bins: [BinState; 3],
    pub roads: [Road; ROADS],
}

impl Default for BinState {
    fn default() -> Self {
        BinState::NONE
    }
}

/// One cell of a shard.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Cell {
    pub ci: u16,
    pub cj: u16,
    /// The model ground (m: the land corners' mean of the forcing's orography).
    pub z_cell: i16,
    /// The cell's lowest and highest ground (m), whose band_rows are the table's rows.
    pub zmin: i16,
    pub zmax: i16,
    pub k_lo: i16,
    /// The plow regime 0..4 (snow.rs regime_of_koppen).
    pub regime: u8,
    /// The satellite days used (O): IMS today and the day before (YYYYMMDD, 0 none), the clear MODIS / VIIRS day and
    /// its layer (1 + CLEAR_LAYERS, 0 none).
    pub ims_day: u32,
    pub ims_before: u32,
    pub clear_day: u32,
    pub clear_layer: u8,
    /// T: [hour][row] the settled row values (ROW_VALS).
    pub rows: Vec<Vec<[u8; ROW_VALS]>>,
    /// S: [row] the kernel state entering hour 0.
    pub state: Vec<RowState>,
    /// F: the window plus six lookahead records (snow.rs layout, kernel units, MISSING kept).
    pub forcing: Vec<[i32; NF]>,
}

/// A decoded shard: its place, its window (H0 in hours since 1970, the hours) and its cells sorted by (cj, ci).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Shard {
    pub x: u16,
    pub y: u16,
    pub h0: u32,
    pub hours: u16,
    pub cells: Vec<Cell>,
}

fn err<T>(m: impl Into<String>) -> Result<T, String> {
    Err(format!("snowpack: {}", m.into()))
}

fn check_row(v: &[u8; ROW_VALS]) -> Result<(), String> {
    let [pc, pb, ec, eb, fb, age] = *v;
    if pb > 6 || eb > 6 || fb > 6 || age > 3 || pc > 8 || ec > 8 {
        return err("row value out of range");
    }
    // (cell_table: a column's cover is its bin's at most, and 0 exactly without a bin; the age only with snow)
    if pc as i64 > COVER_OF_BIN[pb as usize] || ec as i64 > COVER_OF_BIN[eb as usize] || (pc == 0) != (pb == 0)
        || (ec == 0) != (eb == 0) || (age > 0 && pb == 0 && eb == 0) {
        return err("row values inconsistent");
    }
    Ok(())
}

pub fn check_state(s: &RowState) -> Result<(), String> {
    for g in &s.ground {
        if !(0..=STATE_MASS_MAX).contains(&g.swe) || !(0..=1000).contains(&g.rho)
            || !(0..=STATE_MASS_MAX).contains(&g.liquid) || !(0..=100_000).contains(&g.albedo)
            || !(0..=STATE_COUNT_MAX).contains(&g.age) || !(0..=STATE_COUNT_MAX).contains(&g.cold)
            || (g.swe == 0 && (g.rho > 0 || g.liquid > 0)) {
            return err("ground state out of range");
        }
    }
    // cell_table's elevation cap can change bin after settle, even to cand.
    for b in &s.bins {
        if !(-1..=6).contains(&b.bin) || !(-1..=6).contains(&b.cand) || !(0..=1).contains(&b.runs)
            || (b.cand >= 0) != (b.runs == 1) || (b.bin < 0 && b.cand >= 0) {
            return err("bin state out of range");
        }
    }
    for r in &s.roads {
        let v = road_ints(r);
        if v.iter().any(|&x| !(0..=STATE_MASS_MAX).contains(&x)) || r.passes > STATE_COUNT_MAX || r.polish > STATE_COUNT_MAX
            || r.since_plow > STATE_COUNT_MAX {
            return err("road state out of range");
        }
    }
    Ok(())
}

fn cap_saved_state(s: &mut RowState) {
    for g in &mut s.ground {
        g.swe = g.swe.min(STATE_MASS_MAX);
        g.liquid = g.liquid.min(STATE_MASS_MAX);
        g.age = g.age.min(STATE_COUNT_MAX);
        g.cold = g.cold.min(STATE_COUNT_MAX);
    }
    for road in &mut s.roads {
        let mut values = road_ints(road);
        for (i, value) in values.iter_mut().enumerate() {
            let cap = if (7..=9).contains(&i) { STATE_COUNT_MAX } else { STATE_MASS_MAX };
            *value = (*value).min(cap);
        }
        *road = road_of(values);
    }
}

fn check_date(v: u32, last: u32) -> Result<(), String> {
    if v != 0 && (ymd_day(v).is_none() || v > last) {
        return err("bad satellite day");
    }
    Ok(())
}

/// Everything a cell must satisfy in shard (x, y) of a window of `hours` from H0 (hours since 1970).
pub fn check_cell(c: &Cell, x: u16, y: u16, h0: u32, hours: u16) -> Result<(), String> {
    if c.ci >= CELLS_X || c.cj >= CELLS_Y || shard_of(c.ci, c.cj) != (x, y) {
        return err("cell outside its shard");
    }
    for z in [c.z_cell, c.zmin, c.zmax] {
        if !(Z_MIN..=Z_MAX).contains(&z) {
            return err("cell height out of range");
        }
    }
    if c.zmin > c.zmax {
        return err("cell zmin above zmax");
    }
    let (k_lo, n) = band_rows(c.zmin as i32, c.zmax as i32);
    if k_lo != c.k_lo as i32 || n > MAX_ROWS || n == 0 {
        return err("cell rows not its ground's");
    }
    if c.regime > 4 {
        return err("cell regime out of range");
    }
    let last = h0_ymd(check_window(x, y, h0, hours)?);
    check_date(c.ims_day, last)?;
    check_date(c.ims_before, last)?;
    check_date(c.clear_day, last)?;
    if c.ims_before != 0 && ymd_day(c.ims_before).map(|day| day + 1) != ymd_day(c.ims_day) {
        return err("IMS days must be consecutive");
    }
    if c.clear_layer as usize > CLEAR_LAYERS.len() || (c.clear_layer == 0) != (c.clear_day == 0) {
        return err("clear day without its layer");
    }
    if c.rows.len() != hours as usize || c.forcing.len() != hours as usize + SNOW_LOOKAHEAD || c.state.len() != n
        || c.rows.iter().any(|h| h.len() != n) {
        return err("cell parts not of the window's shape");
    }
    for h in &c.rows {
        for v in h {
            check_row(v)?;
        }
    }
    for s in &c.state {
        check_state(s)?;
    }
    for r in &c.forcing {
        for (f, &v) in r.iter().enumerate() {
            let ok = if v == MISSING { F_MISSING_OK[f] } else { v >= F_RANGE[f].0 && v <= F_RANGE[f].1 };
            if !ok {
                return err(format!("forcing field {f} out of range"));
            }
        }
    }
    Ok(())
}

pub fn road_ints(r: &Road) -> [i32; 12] {
    [r.loose, r.edge, r.packed, r.ice, r.water, r.salt, r.frost, r.passes, r.polish, r.since_plow, r.grit, r.banks]
}

pub fn road_of(v: [i32; 12]) -> Road {
    Road { loose: v[0], edge: v[1], packed: v[2], ice: v[3], water: v[4], salt: v[5], frost: v[6], passes: v[7],
           polish: v[8], since_plow: v[9], grit: v[10], banks: v[11] }
}

/// Check the replay window and its forcing tail. Return the last replayable UTC hour.
fn check_window(x: u16, y: u16, h0: u32, hours: u16) -> Result<u32, String> {
    if x >= SHARDS_X || y >= SHARDS_Y {
        return err("shard outside the grid");
    }
    let records = hours as usize + SNOW_LOOKAHEAD;
    if hours == 0 || records > MAX_HOURS as usize {
        return err("bad hour count");
    }
    let last = h0.checked_add(records as u32 - 1).ok_or("snowpack: H0 overflow")?;
    if h0_ymd(h0) < 20_000_101 || h0_ymd(last) > 21_991_231 {
        return err("H0 out of range");
    }
    Ok(last - SNOW_LOOKAHEAD as u32)
}

// ---------------------------------------------------------------------------------------------------------------------
// Body codec

struct Rd<'a> {
    b: &'a [u8],
    at: usize,
}

impl<'a> Rd<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], String> {
        if self.b.len() - self.at < n {
            return err("truncated body");
        }
        let s = &self.b[self.at..self.at + n];
        self.at += n;
        Ok(s)
    }
    fn u8(&mut self) -> Result<u8, String> {
        Ok(self.take(1)?[0])
    }
    fn i8(&mut self) -> Result<i8, String> {
        Ok(self.take(1)?[0] as i8)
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
    fn vals(&mut self) -> Result<[u8; ROW_VALS], String> {
        Ok(self.take(ROW_VALS)?.try_into().unwrap())
    }
}

fn f16(v: i32) -> i16 {
    if v == MISSING { i16::MIN } else { v as i16 }
}

fn f32_of(v: i16) -> i32 {
    if v == i16::MIN { MISSING } else { v as i32 }
}

/// The canonical body, with a builder diagnostic if saved state has to be capped for safe replay.
pub fn encode_body(s: &Shard) -> Result<Vec<u8>, String> {
    check_window(s.x, s.y, s.h0, s.hours)?;
    if s.cells.is_empty() || s.cells.len() > (SHARD_CELLS as usize).pow(2) {
        return err("bad cell count");
    }
    let mut out = Vec::new();
    out.extend_from_slice(&(s.cells.len() as u16).to_le_bytes());
    let mut prev: Option<(u16, u16)> = None;
    for original in &s.cells {
        let mut capped;
        let c = match check_cell(original, s.x, s.y, s.h0, s.hours) {
            Ok(()) => original,
            Err(reason) => {
                capped = original.clone();
                for row in &mut capped.state {
                    cap_saved_state(row);
                }
                check_cell(&capped, s.x, s.y, s.h0, s.hours)
                    .map_err(|error| format!("cell ({}, {}): {error}", original.ci, original.cj))?;
                eprintln!("snowpack: cell ({}, {}): capped saved state ({reason})", original.ci, original.cj);
                &capped
            }
        };
        if prev.is_some_and(|p| p >= (c.cj, c.ci)) {
            return err("cells not sorted by (cj, ci) and unique");
        }
        prev = Some((c.cj, c.ci));
        let n = c.state.len();
        for v in [c.ci, c.cj] {
            out.extend_from_slice(&v.to_le_bytes());
        }
        for v in [c.z_cell, c.zmin, c.zmax, c.k_lo] {
            out.extend_from_slice(&v.to_le_bytes());
        }
        out.push(n as u8);
        out.push(c.regime);
        for v in [c.ims_day, c.ims_before, c.clear_day] {
            out.extend_from_slice(&v.to_le_bytes());
        }
        out.push(c.clear_layer);
        for v in &c.rows[0] {
            out.extend_from_slice(v);
        }
        for h in 1..c.rows.len() {
            let changed: Vec<usize> = (0..n).filter(|&i| c.rows[h][i] != c.rows[h - 1][i]).collect();
            out.push(changed.len() as u8);
            for i in changed {
                out.push(i as u8);
                out.extend_from_slice(&c.rows[h][i]);
            }
        }
        for st in &c.state {
            for g in &st.ground {
                for v in [g.swe, g.rho, g.liquid, g.albedo, g.age, g.cold] {
                    out.extend_from_slice(&v.to_le_bytes());
                }
                out.push(g.crust as u8);
            }
            for b in &st.bins {
                out.extend_from_slice(&[b.bin as i8 as u8, b.cand as i8 as u8, b.runs as u8]);
            }
            for r in &st.roads {
                for v in road_ints(r) {
                    out.extend_from_slice(&v.to_le_bytes());
                }
            }
        }
        for f in 0..NF {
            for r in &c.forcing {
                out.extend_from_slice(&f16(r[f]).to_le_bytes());
            }
        }
    }
    if out.len() > INFLATE_MAX {
        return err("body over the inflate cap");
    }
    Ok(out)
}

/// The cells of a body for shard (x, y), window (h0, hours): every check of check_cell, the canonical deltas, every
/// byte used.
pub fn decode_body(raw: &[u8], x: u16, y: u16, h0: u32, hours: u16) -> Result<Vec<Cell>, String> {
    check_window(x, y, h0, hours)?;
    let mut rd = Rd { b: raw, at: 0 };
    let n_cells = rd.u16()? as usize;
    if n_cells == 0 || n_cells > (SHARD_CELLS as usize).pow(2) {
        return err("bad cell count");
    }
    let mut cells: Vec<Cell> = Vec::with_capacity(n_cells);
    for _ in 0..n_cells {
        let (ci, cj) = (rd.u16()?, rd.u16()?);
        if cells.last().is_some_and(|p| (p.cj, p.ci) >= (cj, ci)) {
            return err("cells not sorted by (cj, ci) and unique");
        }
        let (z_cell, zmin, zmax, k_lo) = (rd.i16()?, rd.i16()?, rd.i16()?, rd.i16()?);
        let n = rd.u8()? as usize;
        let regime = rd.u8()?;
        let (ims_day, ims_before, clear_day) = (rd.u32()?, rd.u32()?, rd.u32()?);
        let clear_layer = rd.u8()?;
        if n == 0 || n > MAX_ROWS {
            return err("bad row count");
        }
        // (the rows' shape is checked before anything sized by it is read: band_rows of the ground)
        if band_rows(zmin as i32, zmax as i32) != (k_lo as i32, n) {
            return err("cell rows not its ground's");
        }
        let mut rows: Vec<Vec<[u8; ROW_VALS]>> = Vec::with_capacity(hours as usize);
        let mut first = Vec::with_capacity(n);
        for _ in 0..n {
            first.push(rd.vals()?);
        }
        rows.push(first);
        for _ in 1..hours {
            let mut cur = rows.last().unwrap().clone();
            let k = rd.u8()? as usize;
            if k > n {
                return err("too many changed rows");
            }
            let mut last: Option<usize> = None;
            for _ in 0..k {
                let i = rd.u8()? as usize;
                if i >= n || last.is_some_and(|l| l >= i) {
                    return err("changed rows out of order");
                }
                last = Some(i);
                let v = rd.vals()?;
                if v == cur[i] {
                    return err("an unchanged row listed");
                }
                cur[i] = v;
            }
            rows.push(cur);
        }
        let mut state = Vec::with_capacity(n);
        for _ in 0..n {
            let mut st = RowState::default();
            for g in st.ground.iter_mut() {
                *g = Ground { swe: rd.i32()?, rho: rd.i32()?, liquid: rd.i32()?, albedo: rd.i32()?, age: rd.i32()?,
                              cold: rd.i32()?, crust: false };
                g.crust = match rd.u8()? {
                    0 => false,
                    1 => true,
                    _ => return err("bad crust flag"),
                };
            }
            for b in st.bins.iter_mut() {
                *b = BinState { bin: rd.i8()? as i64, cand: rd.i8()? as i64, runs: rd.u8()? as i64 };
            }
            for r in st.roads.iter_mut() {
                let mut v = [0i32; 12];
                for x in v.iter_mut() {
                    *x = rd.i32()?;
                }
                *r = road_of(v);
            }
            state.push(st);
        }
        let mut forcing = vec![[0i32; NF]; hours as usize + SNOW_LOOKAHEAD];
        for f in 0..NF {
            for r in forcing.iter_mut() {
                let v = rd.i16()?;
                if v == i16::MIN && !F_MISSING_OK[f] {
                    return err(format!("forcing field {f} missing"));
                }
                r[f] = f32_of(v);
            }
        }
        let c = Cell { ci, cj, z_cell, zmin, zmax, k_lo, regime, ims_day, ims_before, clear_day, clear_layer, rows,
                       state, forcing };
        check_cell(&c, x, y, h0, hours)?;
        cells.push(c);
    }
    if rd.at != raw.len() {
        return err("bytes after the last cell");
    }
    Ok(cells)
}

// ---------------------------------------------------------------------------------------------------------------------
// Shard files

/// What a manifest says of a shard: its place, size and SHA-256.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ShardRef {
    pub x: u16,
    pub y: u16,
    pub size: u32,
    pub sha256: [u8; 32],
}

pub fn sha256(b: &[u8]) -> [u8; 32] {
    Sha256::digest(b).into()
}

fn header(x: u16, y: u16, hours: u16, h0: u32, raw_len: u32) -> [u8; HEADER] {
    let mut h = [0u8; HEADER];
    h[..4].copy_from_slice(&MAGIC);
    h[4..6].copy_from_slice(&FORMAT.to_le_bytes());
    h[6..8].copy_from_slice(&x.to_le_bytes());
    h[8..10].copy_from_slice(&y.to_le_bytes());
    h[10..12].copy_from_slice(&hours.to_le_bytes());
    h[12..16].copy_from_slice(&h0.to_le_bytes());
    h[16..20].copy_from_slice(&raw_len.to_le_bytes());
    h
}

/// A body in a shard file: the header and one zstd frame at `level` (its content size written, no checksum: the
/// manifest's SHA-256 covers the file). Not checked: encode_shard is the builder's call.
pub fn wrap(x: u16, y: u16, h0: u32, hours: u16, raw: &[u8], level: i32) -> Result<Vec<u8>, String> {
    let mut c = zstd::bulk::Compressor::new(level).map_err(|e| format!("snowpack: zstd: {e}"))?;
    c.include_contentsize(true).map_err(|e| format!("snowpack: zstd: {e}"))?;
    c.include_checksum(false).map_err(|e| format!("snowpack: zstd: {e}"))?;
    let frame = c.compress(raw).map_err(|e| format!("snowpack: zstd: {e}"))?;
    let mut out = header(x, y, hours, h0, raw.len() as u32).to_vec();
    out.extend_from_slice(&frame);
    Ok(out)
}

fn check_frame_window(frame: &[u8]) -> Result<(), String> {
    let size = match frame.get(4) {
        // A single-segment zstd frame uses its content size as its window.
        Some(flags) if flags & 0x20 != 0 => zstd::zstd_safe::get_frame_content_size(frame).ok().flatten(),
        Some(_) => frame.get(5).map(|descriptor| {
            let base = 1u64 << (10 + (descriptor >> 3));
            base + (base / 8) * u64::from(descriptor & 7)
        }),
        None => None,
    };
    if size.is_some_and(|size| size <= 1 << WINDOW_LOG_MAX) {
        Ok(())
    } else {
        err("zstd frame window exceeds the cap or is missing")
    }
}

/// A shard file (the builder's): every check, the canonical body, zstd at `level`, at most SHARD_MAX bytes.
pub fn encode_shard(s: &Shard, level: i32) -> Result<Vec<u8>, String> {
    let raw = encode_body(s)?;
    let out = wrap(s.x, s.y, s.h0, s.hours, &raw, level)?;
    check_frame_window(&out[HEADER..])?;
    if out.len() > SHARD_MAX {
        return err("shard over the size cap");
    }
    Ok(out)
}

/// A shard file as its manifest lists it, in the window (h0, hours) of its build: size and SHA-256 first, then the
/// header (magic, format, the place, the window, the inflated length under INFLATE_MAX), exactly one zstd frame
/// declaring that length, inflated into a buffer of that length only, then the body's checks.
pub fn decode_shard(data: &[u8], want: &ShardRef, h0: u32, hours: u16) -> Result<Shard, String> {
    if data.len() > SHARD_MAX || data.len() != want.size as usize {
        return err("shard size not the manifest's");
    }
    if sha256(data) != want.sha256 {
        return err("shard SHA-256 not the manifest's");
    }
    decode_shard_unhashed(data, want.x, want.y, h0, hours)
}

/// decode_shard after the hash (the fuzz tests' and a local check's entry): the file's own checks only.
pub fn decode_shard_unhashed(data: &[u8], x: u16, y: u16, h0: u32, hours: u16) -> Result<Shard, String> {
    if data.len() <= HEADER || data.len() > SHARD_MAX {
        return err("shard size out of range");
    }
    if data[..4] != MAGIC || u16::from_le_bytes([data[4], data[5]]) != FORMAT {
        return err("not a snow pack shard of this format");
    }
    let le16 = |i: usize| u16::from_le_bytes([data[i], data[i + 1]]);
    let le32 = |i: usize| u32::from_le_bytes(data[i..i + 4].try_into().unwrap());
    if (le16(6), le16(8)) != (x, y) {
        return err("shard header not its path's");
    }
    if le16(10) != hours || le32(12) != h0 {
        return err("shard window not its build's");
    }
    let raw_len = le32(16) as usize;
    if !(2..=INFLATE_MAX).contains(&raw_len) {
        return err("declared body size out of range");
    }
    let frame = &data[HEADER..];
    match zstd::zstd_safe::find_frame_compressed_size(frame) {
        Ok(n) if n == frame.len() => {}
        _ => return err("not exactly one zstd frame"),
    }
    match zstd::zstd_safe::get_frame_content_size(frame) {
        Ok(Some(n)) if n == raw_len as u64 => {}
        _ => return err("zstd frame size not the header's"),
    }
    let mut d = zstd::bulk::Decompressor::new().map_err(|e| format!("snowpack: zstd: {e}"))?;
    d.window_log_max(WINDOW_LOG_MAX).map_err(|e| format!("snowpack: zstd: {e}"))?;
    let raw = d.decompress(frame, raw_len).map_err(|e| format!("snowpack: zstd: {e}"))?;
    if raw.len() != raw_len {
        return err("body shorter than declared");
    }
    let cells = decode_body(&raw, x, y, h0, hours)?;
    Ok(Shard { x, y, h0, hours, cells })
}

// ---------------------------------------------------------------------------------------------------------------------
// Manifest and index (JSON: any formatting reads; the encoders write one canonical form)

/// A build's manifest.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Manifest {
    pub build: String,
    pub h0: u32,
    pub hours: u16,
    /// A cold start (no previous build's state: the S-3 seed 240 h back, then a 240 h run).
    pub cold_start: bool,
    /// The BeamNG.Earth tag or commit the builder ran.
    pub code_ref: String,
    /// The inputs' names and SHA-256s (the weekly rebuild check), sorted by name.
    pub inputs: Vec<(String, [u8; 32])>,
    /// The shards, sorted by (x, y).
    pub shards: Vec<ShardRef>,
}

/// An index entry: a build, its window and its manifest's size and SHA-256.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct IndexEntry {
    pub build: String,
    pub h0: u32,
    pub hours: u16,
    pub manifest_size: u32,
    pub manifest_sha256: [u8; 32],
}

pub fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

pub fn unhex32(s: &str) -> Option<[u8; 32]> {
    let b = s.as_bytes();
    if b.len() != 64 || !b.iter().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    let mut out = [0u8; 32];
    for (i, o) in out.iter_mut().enumerate() {
        *o = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).ok()?;
    }
    Some(out)
}

fn name_ok(s: &str, max: usize) -> bool {
    let b = s.as_bytes();
    !b.is_empty() && b.len() <= max && b[0].is_ascii_alphanumeric()
        && b.iter().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b'-'))
}

type Obj = serde_json::Map<String, serde_json::Value>;

fn obj<'a>(v: &'a serde_json::Value, keys: &[&str], what: &str) -> Result<&'a Obj, String> {
    let o = v.as_object().ok_or_else(|| format!("snowpack: {what} not an object"))?;
    if o.len() != keys.len() || !keys.iter().all(|k| o.contains_key(*k)) {
        return err(format!("{what} keys not {keys:?}"));
    }
    Ok(o)
}

fn get_str<'a>(o: &'a Obj, k: &str) -> Result<&'a str, String> {
    o[k].as_str().ok_or_else(|| format!("snowpack: {k} not a string"))
}

fn get_uint(o: &Obj, k: &str, max: u64) -> Result<u64, String> {
    match o[k].as_u64() {
        Some(v) if v <= max => Ok(v),
        _ => err(format!("{k} not an integer 0..{max}")),
    }
}

fn get_sha(o: &Obj, k: &str) -> Result<[u8; 32], String> {
    unhex32(get_str(o, k)?).ok_or_else(|| format!("snowpack: {k} not a SHA-256"))
}

fn head_ok(o: &Obj) -> Result<(), String> {
    if o["format"].as_str() != Some("bsnp") || o["version"].as_u64() != Some(FORMAT as u64) {
        return err("not a snow pack v1 file");
    }
    Ok(())
}

fn window_of(o: &Obj, build: &str) -> Result<(u32, u16), String> {
    let h0 = h0_parse(get_str(o, "h0")?).ok_or_else(|| "snowpack: bad h0".to_string())?;
    if build_h0(build) != Some(h0) {
        return err("build id not its h0");
    }
    let hours = get_uint(o, "hours", MAX_HOURS as u64)? as u16;
    if hours == 0 {
        return err("bad hour count");
    }
    Ok((h0, hours))
}

const MANIFEST_KEYS: [&str; 9] = ["format", "version", "build", "h0", "hours", "cold_start", "code_ref", "inputs",
                                  "shards"];
const INDEX_KEYS: [&str; 3] = ["format", "version", "builds"];
const ENTRY_KEYS: [&str; 5] = ["build", "h0", "hours", "manifest_size", "manifest_sha256"];
const SHARD_KEYS: [&str; 4] = ["x", "y", "size", "sha256"];

/// The manifest of `build` as its index entry lists it (size and SHA-256 checked before parsing).
pub fn parse_manifest(data: &[u8], entry: &IndexEntry) -> Result<Manifest, String> {
    if data.len() > MANIFEST_MAX || data.len() != entry.manifest_size as usize {
        return err("manifest size not the index's");
    }
    if sha256(data) != entry.manifest_sha256 {
        return err("manifest SHA-256 not the index's");
    }
    let m = parse_manifest_unhashed(data)?;
    if m.build != entry.build || m.h0 != entry.h0 || m.hours != entry.hours {
        return err("manifest not its index entry's build");
    }
    Ok(m)
}

/// parse_manifest after the hash: the schema.
pub fn parse_manifest_unhashed(data: &[u8]) -> Result<Manifest, String> {
    if data.len() > MANIFEST_MAX {
        return err("manifest over the size cap");
    }
    let v: serde_json::Value = serde_json::from_slice(data).map_err(|e| format!("snowpack: manifest: {e}"))?;
    let o = obj(&v, &MANIFEST_KEYS, "manifest")?;
    head_ok(o)?;
    let build = get_str(o, "build")?.to_string();
    let (h0, hours) = window_of(o, &build)?;
    check_window(0, 0, h0, hours)?;
    let cold_start = o["cold_start"].as_bool().ok_or_else(|| "snowpack: cold_start not a boolean".to_string())?;
    let code_ref = get_str(o, "code_ref")?.to_string();
    if !name_ok(&code_ref, 64) {
        return err("bad code_ref");
    }
    let ins = o["inputs"].as_object().ok_or_else(|| "snowpack: inputs not an object".to_string())?;
    if ins.len() > MANIFEST_INPUTS_MAX {
        return err("too many inputs");
    }
    let mut inputs = Vec::with_capacity(ins.len());
    for (k, v) in ins {
        let sha = v.as_str().and_then(unhex32);
        match sha {
            Some(s) if name_ok(k, 128) => inputs.push((k.clone(), s)),
            _ => return err("bad input entry"),
        }
    }
    inputs.sort();
    let arr = o["shards"].as_array().ok_or_else(|| "snowpack: shards not an array".to_string())?;
    if arr.len() > SHARDS_X as usize * SHARDS_Y as usize {
        return err("too many shards");
    }
    let mut shards: Vec<ShardRef> = Vec::with_capacity(arr.len());
    let mut size = 0;
    for s in arr {
        let so = obj(s, &SHARD_KEYS, "shard entry")?;
        let r = ShardRef { x: get_uint(so, "x", SHARDS_X as u64 - 1)? as u16,
                           y: get_uint(so, "y", SHARDS_Y as u64 - 1)? as u16,
                           size: get_uint(so, "size", SHARD_MAX as u64)? as u32, sha256: get_sha(so, "sha256")? };
        if (r.size as usize) <= HEADER {
            return err("shard size out of range");
        }
        size += r.size as u64;
        if size > BUILD_MAX {
            return err("build over the size cap");
        }
        if shards.last().is_some_and(|p| (p.x, p.y) >= (r.x, r.y)) {
            return err("shards not sorted by (x, y) and unique");
        }
        shards.push(r);
    }
    if build != id_for_inventory(h0, &shards) {
        return err("build id does not match its shard inventory");
    }
    Ok(Manifest { build, h0, hours, cold_start, code_ref, inputs, shards })
}

/// Canonical UTF-8 bytes of the manifest's shards array (caller supplies entries in x, y order).
fn shard_inventory(shards: &[ShardRef]) -> String {
    let sh: Vec<String> = shards.iter().map(|s| format!("{{\"sha256\":\"{}\",\"size\":{},\"x\":{},\"y\":{}}}",
                                                         hex(&s.sha256), s.size, s.x, s.y)).collect();
    format!("[{}]", sh.join(","))
}

pub fn id_for_inventory(h0: u32, shards: &[ShardRef]) -> String {
    let digest = sha256(shard_inventory(shards).as_bytes());
    format!("{}-{}", h0_text(h0), &hex(&digest)[..12])
}

/// The canonical manifest JSON (keys sorted, no spaces, one line, a final newline).
pub fn encode_manifest(m: &Manifest) -> Result<Vec<u8>, String> {
    let mut ins = m.inputs.clone();
    ins.sort();
    let mut shards = m.shards.clone();
    shards.sort_by_key(|s| (s.x, s.y));
    let inputs: Vec<String> = ins.iter().map(|(k, s)| format!("\"{k}\":\"{}\"", hex(s))).collect();
    let text = format!("{{\"build\":\"{}\",\"code_ref\":\"{}\",\"cold_start\":{},\"format\":\"bsnp\",\"h0\":\"{}\",\
                        \"hours\":{},\"inputs\":{{{}}},\"shards\":{},\"version\":{FORMAT}}}\n",
                       m.build, m.code_ref, m.cold_start, h0_text(m.h0), m.hours, inputs.join(","), shard_inventory(&shards));
    let out = text.into_bytes();
    parse_manifest_unhashed(&out)?;          // (the builder writes nothing a reader would refuse)
    Ok(out)
}

/// The index: builds with strictly increasing H0, at most INDEX_BUILDS_MAX.
pub fn parse_index(data: &[u8]) -> Result<Vec<IndexEntry>, String> {
    if data.len() > INDEX_MAX {
        return err("index over the size cap");
    }
    let v: serde_json::Value = serde_json::from_slice(data).map_err(|e| format!("snowpack: index: {e}"))?;
    let o = obj(&v, &INDEX_KEYS, "index")?;
    head_ok(o)?;
    let arr = o["builds"].as_array().ok_or_else(|| "snowpack: builds not an array".to_string())?;
    if arr.len() > INDEX_BUILDS_MAX {
        return err("too many builds");
    }
    let mut out: Vec<IndexEntry> = Vec::with_capacity(arr.len());
    for e in arr {
        let eo = obj(e, &ENTRY_KEYS, "index entry")?;
        let build = get_str(eo, "build")?.to_string();
        let (h0, hours) = window_of(eo, &build)?;
        check_window(0, 0, h0, hours)?;
        let manifest_size = get_uint(eo, "manifest_size", MANIFEST_MAX as u64)? as u32;
        let manifest_sha256 = get_sha(eo, "manifest_sha256")?;
        if out.last().is_some_and(|p| p.h0 >= h0) {
            return err("builds not in increasing h0");
        }
        out.push(IndexEntry { build, h0, hours, manifest_size, manifest_sha256 });
    }
    Ok(out)
}

/// The canonical index JSON.
pub fn encode_index(entries: &[IndexEntry]) -> Result<Vec<u8>, String> {
    let es: Vec<String> = entries.iter().map(|e| format!(
        "{{\"build\":\"{}\",\"h0\":\"{}\",\"hours\":{},\"manifest_sha256\":\"{}\",\"manifest_size\":{}}}",
        e.build, h0_text(e.h0), e.hours, hex(&e.manifest_sha256), e.manifest_size)).collect();
    let out = format!("{{\"builds\":[{}],\"format\":\"bsnp\",\"version\":{FORMAT}}}\n", es.join(",")).into_bytes();
    parse_index(&out)?;
    Ok(out)
}

/// The build a session reads at UTC hour `now` (hours since 1970): the newest whose window H0..H0+hours-1 holds it.
pub fn pick(entries: &[IndexEntry], now: u32) -> Option<&IndexEntry> {
    entries.iter().rev().find(|e| e.h0 <= now && now < e.h0 + e.hours as u32)
}

// ---------------------------------------------------------------------------------------------------------------------
// Replay

impl Shard {
    /// Heap capacities of all decoded arrays plus the shard itself.
    pub fn decoded_bytes(&self) -> usize {
        use std::mem::size_of;

        size_of::<Self>() + self.cells.capacity() * size_of::<Cell>() +
            self.cells.iter().map(|c| {
                c.state.capacity() * size_of::<RowState>() +
                    c.forcing.capacity() * size_of::<[i32; NF]>() +
                    c.rows.capacity() * size_of::<Vec<[u8; ROW_VALS]>>() +
                    c.rows.iter().map(|r| r.capacity() * size_of::<[u8; ROW_VALS]>()).sum::<usize>()
            }).sum::<usize>()
    }

    /// The cell (ci, cj), or None (absent: no snow, no icy road there).
    pub fn cell(&self, ci: u16, cj: u16) -> Option<&Cell> {
        self.cells.binary_search_by_key(&(cj, ci), |c| (c.cj, c.ci)).ok().map(|i| &self.cells[i])
    }
}

/// Snow on the ground in a row's values (either open column has a bin).
fn row_has_cover(v: &[u8; ROW_VALS]) -> bool {
    v[0] > 0 || v[2] > 0
}

impl Cell {
    pub fn n_rows(&self) -> usize {
        self.state.len()
    }

    pub fn lat_e2(&self) -> i32 {
        lat_e2_of(self.cj)
    }

    /// The table rows at hour h as snowfield.py's look takes them from snowfield_table ([z m, pole cover, pole bin,
    /// equator cover, equator bin, age class]: ROW_COLS 0..=4 and 6), or None when no row has cover (snowfield.py:
    /// no Table, no key part: the key stays the one without snow).
    pub fn look(&self, h: usize) -> Option<Vec<[i64; 6]>> {
        let rows = self.rows.get(h)?;
        if !rows.iter().any(row_has_cover) {
            return None;
        }
        Some(rows.iter().enumerate().map(|(i, v)| {
            [((self.k_lo as i32 + i as i32) * BAND_M) as i64, v[0] as i64, v[1] as i64, v[2] as i64, v[3] as i64,
             v[5] as i64]
        }).collect())
    }

    fn records(&self) -> Vec<&[i32]> {
        self.forcing.iter().map(|r| &r[..]).collect()
    }

    /// The kernel at row `row` after hour h (F's records 0..=h stepped from S): its three ground packs, its roads and
    /// the hour as downscaled at the row's band_site. None: no such row or hour.
    pub fn replay(&self, row: usize, h: usize) -> Option<([Ground; 3], [Road; ROADS], snow::Hour)> {
        let st = self.state.get(row)?;
        if h >= self.rows.len() {
            return None;
        }
        let recs = self.records();
        let site = band_site((self.k_lo as i32 + row as i32) * BAND_M, self.z_cell as i32, self.lat_e2());
        let (mut g, mut roads) = (st.ground, st.roads);
        let mut last = snow::Hour::default();
        for i in 0..=h {
            last = step_band(&mut g, recs[i], &site);
            step_roads(&mut roads, &recs, i, &site, self.regime as i64);
        }
        Some((g, roads, last))
    }

    /// The road rows at row `row` after hour h, as snow.rs run_roads gives them (P0..P4, then bridges).
    pub fn roads_out(&self, row: usize, h: usize) -> Option<[RoadOut; ROADS]> {
        let (_g, roads, last) = self.replay(row, h)?;
        Some(road_outputs(&roads, &last))
    }

    /// A flat site at the requested elevation. Keep each intermediate
    /// ground bin for hysteresis, but render only the last hour's roads.
    /// Borrow the forcing rows, including the six-hour snow forecast.
    pub fn point(&self, h: usize, z: i32) -> Option<([i64; snow::GROUND_OUT], [RoadOut; ROADS])> {
        if self.state.is_empty() || h >= self.rows.len() || h >= MAX_HOURS as usize {
            return None;
        }
        let count = h + 1 + SNOW_LOOKAHEAD;
        let mut recs = [&[] as &[i32]; MAX_HOURS as usize + SNOW_LOOKAHEAD];
        for (row, values) in recs.iter_mut().zip(self.forcing.get(..count)?) {
            *row = values;
        }
        let site = band_site(z.clamp(Z_MIN as i32, Z_MAX as i32), self.z_cell as i32, self.lat_e2());
        let mut g = [0; snow::GROUND_OUT];
        g[8] = -1;
        let mut roads = [RoadOut::default(); ROADS];
        self.replay_site(&recs[..count], h, &site, |i, ground, hour, road| {
            g = snow::ground_out(ground, hour, g[8]);
            if i == h {
                roads = road_outputs(road, hour);
            }
        });
        Some((g, roads))
    }

    /// The closest saved elevation band supplies the initial state. From H0 on, replay at the site's
    /// elevation, aspect and built fraction, with the forcing's six-hour forecast tail.
    fn replay_site(&self, recs: &[&[i32]], h: usize, site: &snow::Site,
                   mut output: impl FnMut(usize, &Ground, &snow::Hour, &[Road; ROADS])) {
        let row = ((site.z + BAND_M / 2).div_euclid(BAND_M) - self.k_lo as i32)
            .clamp(0, self.n_rows() as i32 - 1) as usize;
        let st = &self.state[row];
        let [pole, equator, _] = st.ground;
        let mut ground = match site.aspect {
            -1 => pole,
            1 => equator,
            _ => Ground {
                swe: (pole.swe + equator.swe) / 2,
                rho: if pole.rho == 0 || equator.rho == 0 { pole.rho.max(equator.rho) }
                     else { (pole.rho + equator.rho) / 2 },
                liquid: (pole.liquid + equator.liquid) / 2,
                albedo: (pole.albedo + equator.albedo) / 2,
                age: pole.age.min(equator.age),
                cold: pole.cold.min(equator.cold),
                crust: pole.crust && equator.crust,
            },
        };
        let mut roads = st.roads;
        for i in 0..=h {
            let hour = snow::downscale(recs[i], site);
            ground.step(&hour, false, snow::radiation_index(site.aspect, site.lat_e2, hour.month));
            step_roads_at(&mut roads, recs, i, site, self.regime as i64, &hour);
            output(i, &ground, &hour, &roads);
        }
    }
}

fn road_outputs(roads: &[Road; ROADS], last: &snow::Hour) -> [RoadOut; ROADS] {
    std::array::from_fn(|k| {
        let veh = AADT[k % CLASSES] * DAY_CURVE[last.hour as usize] / 1000;
        roads[k].out(snow::pavement(last, veh, k >= CLASSES))
    })
}

/// One hour of the road classes at a site from record i (snow.rs run_roads' step: the 6 records after i say whether
/// snow or a wet road's freeze is ahead).
pub fn step_roads(roads: &mut [Road; ROADS], recs: &[&[i32]], i: usize, site: &snow::Site, regime: i64) {
    let h = snow::downscale(recs[i], site);
    step_roads_at(roads, recs, i, site, regime, &h);
}

fn step_roads_at(roads: &mut [Road; ROADS], recs: &[&[i32]], i: usize, site: &snow::Site, regime: i64,
                 h: &snow::Hour) {
    let treat = snow::look_ahead(h, recs[i + 1..].iter().map(|r| snow::downscale(r, site)), regime, roads);
    for (k, road) in roads.iter_mut().enumerate() {
        road.step(h, k % CLASSES, k >= CLASSES, regime, treat[k]);
    }
}

/// The roads of a row at a cold start, before its first record (the builder's and the sample's): the region's seed profile
/// under the live replays' own rule (snow::start_roads), its depth where it stands (snowfield::seed_source).
pub fn cold_roads(seed: &snowfield::SeedProfile, first: &[i32], site: &snow::Site, regime: i64) -> [Road; ROADS] {
    snow::start_roads(snowfield::seed_source(seed, site.z as i64), first, site, regime)
}

// ---------------------------------------------------------------------------------------------------------------------
// A synthetic build from the real kernels (the tests', the golden's and the reader's tests' data)

fn mix(x: &mut u64, m: u64) -> u64 {
    *x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = *x;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    (z ^ (z >> 31)) % m.max(1)
}

/// Hours of history a sample cell's kernel runs before H0.
pub const SAMPLE_LEAD: usize = 240;

/// A sample cell's drawn inputs: heights, regime, the region's seed profile, the maps' counts today and the day
/// before (rows k0..).
#[derive(Clone, Debug)]
pub struct SampleInputs {
    pub z_cell: i32,
    pub zmin: i32,
    pub zmax: i32,
    pub regime: u8,
    pub seed: snowfield::SeedProfile,
    pub k0: i32,
    pub today: Vec<[u32; 4]>,
    pub before: Vec<[u32; 4]>,
}

/// Draws a sample cell's inputs from `x` (as snowfield.rs selftest).
pub fn sample_inputs(x: &mut u64) -> SampleInputs {
    let z_cell = mix(x, 3000) as i32;
    let zmin = (z_cell - mix(x, 800) as i32).max(Z_MIN as i32 + 100);
    let zmax = z_cell + mix(x, 2500) as i32;
    let regime = mix(x, 5) as u8;
    let pts: Vec<(i32, i32)> = (0..9).map(|_| (z_cell + mix(x, 1200) as i32 - 600, mix(x, 800) as i32)).collect();
    let seed = snowfield::seed_profile(&pts);
    let (k0, nobs) = band_rows(zmin - 300, zmax + 300);
    let mut counts = |m: u64| -> Vec<[u32; 4]> {
        (0..nobs).map(|_| [mix(x, m) as u32, mix(x, m) as u32, mix(x, m) as u32, mix(x, m) as u32]).collect()
    };
    let today = counts(6);
    let before = counts(4);
    SampleInputs { z_cell, zmin, zmax, regime, seed, k0, today, before }
}

/// A cell as the builder would make it from at least SAMPLE_LEAD + hours + SNOW_LOOKAHEAD forcing records
/// and drawn inputs: the S1 field's tables hour by hour (cell_table with its settling chain, warmed 4 evaluations before H0),
/// the state entering H0 (run_band_state's packs at the record before H0, the chain's bins, the roads from the same
/// seed profile at the window's start: cold_roads), the window's forcing; satellite days from `x`.
pub fn sample_cell(recs_flat: &[i32], hours: usize, ci: u16, cj: u16, inp: &SampleInputs, x: &mut u64) -> Cell {
    let recs = snow::rows(recs_flat);
    let lat_e2 = lat_e2_of(cj);
    let (z_cell, zmin, zmax) = (inp.z_cell, inp.zmin, inp.zmax);
    let (k_lo, n) = band_rows(zmin, zmax);
    let mut prev: Vec<(i32, [BinState; 3])> = Vec::new();
    let mut rows = Vec::with_capacity(hours);
    let mut s_bins = Vec::new();
    for upto in SAMPLE_LEAD - 4..SAMPLE_LEAD + hours {
        if upto == SAMPLE_LEAD {
            s_bins = prev.clone();
        }
        let (_k, t, st, _runs) = snowfield::cell_table(recs_flat, upto, z_cell, lat_e2, zmin, zmax, &inp.seed,
                                                       &inp.today, inp.k0, &inp.before, inp.k0, &prev);
        prev = st;
        if upto >= SAMPLE_LEAD {
            rows.push(t.iter().map(|r| [r[1], r[2], r[3], r[4], r[5], r[6]].map(|v| v as u8)).collect::<Vec<_>>());
        }
    }
    let state = (0..n).map(|i| {
        let z = (k_lo + i as i32) * BAND_M;
        let site = band_site(z, z_cell, lat_e2);
        let seed = snowfield::seed_at(&inp.seed, z as i64);
        let (ground, _) = snowfield::run_band_state(&recs, SAMPLE_LEAD - 1, z, z_cell, lat_e2, seed);
        let mut roads = cold_roads(&inp.seed, recs[0], &site, inp.regime as i64);
        for r in 0..SAMPLE_LEAD {
            step_roads(&mut roads, &recs, r, &site, inp.regime as i64);
        }
        RowState { ground, bins: s_bins[i].1, roads }
    }).collect();
    let forcing = recs[SAMPLE_LEAD..SAMPLE_LEAD + hours + SNOW_LOOKAHEAD].iter()
        .map(|r| <[i32; NF]>::try_from(*r).unwrap()).collect();
    let ims_day = if mix(x, 4) == 0 { 0 } else { 20_261_128 + mix(x, 2) as u32 };
    let ims_before = if ims_day == 0 || mix(x, 3) == 0 { 0 } else { ims_day - 1 };
    let clear_layer = mix(x, 3) as u8;
    let clear_day = if clear_layer == 0 { 0 } else { 20_261_127 };
    Cell { ci, cj, z_cell: z_cell as i16, zmin: zmin as i16, zmax: zmax as i16, k_lo: k_lo as i16, regime: inp.regime,
           ims_day, ims_before, clear_day, clear_layer, rows, state, forcing }
}

/// snow.rs random_records with the pack's ranges (its random dew point can fall below F_RANGE; clamped).
pub fn sample_records(seed: u64, n: usize) -> Vec<i32> {
    let mut f = snow::random_records(seed, n);
    for r in f.as_chunks_mut::<NF>().0 {
        for (i, v) in r.iter_mut().enumerate() {
            if *v != MISSING {
                *v = (*v).clamp(F_RANGE[i].0, F_RANGE[i].1);
            }
        }
    }
    f
}

/// The forcing seed of a sample shard's k-th cell.
pub fn sample_seed(seed: u64, k: usize) -> u64 {
    seed.wrapping_mul(1000).wrapping_add(k as u64)
}

/// The sample build's H0: 2026-11-29T00Z.
pub const SAMPLE_H0: u32 = 498864;

/// A sample shard of `cells` cells (from snow.rs random_records, seed), in shard (x, y) = the seed's, window
/// SAMPLE_H0 + WINDOW_HOURS.
pub fn sample_shard(seed: u64, cells: usize) -> Shard {
    let mut x = seed ^ 0x5EED_5A3B;
    let (sx, sy) = (mix(&mut x, SHARDS_X as u64) as u16, mix(&mut x, SHARDS_Y as u64) as u16);
    let hours = WINDOW_HOURS as usize;
    let mut picked: Vec<(u16, u16)> = Vec::new();
    while picked.len() < cells.min(256) {
        let c = (sy * SHARD_CELLS + mix(&mut x, 16) as u16, sx * SHARD_CELLS + mix(&mut x, 16) as u16);
        if !picked.contains(&c) {
            picked.push(c);
        }
    }
    picked.sort();
    let out = picked.iter().enumerate().map(|(k, &(cj, ci))| {
        let f = sample_records(sample_seed(seed, k), SAMPLE_LEAD + hours + SNOW_LOOKAHEAD);
        let inp = sample_inputs(&mut x);
        sample_cell(&f, hours, ci, cj, &inp, &mut x)
    }).collect();
    Shard { x: sx, y: sy, h0: SAMPLE_H0, hours: hours as u16, cells: out }
}

pub type SampleBuild = (Shard, Vec<u8>, ShardRef, Vec<u8>, Vec<u8>);

/// A sample build with a one-entry shard inventory.
pub fn sample_build(seed: u64, cells: usize) -> Result<SampleBuild, String> {
    sample_build_at(seed, cells, SAMPLE_H0)
}

fn sample_build_at(seed: u64, cells: usize, h0: u32) -> Result<SampleBuild, String> {
    let mut s = sample_shard(seed, cells);
    s.h0 = h0;
    let file = encode_shard(&s, ZSTD_LEVEL)?;
    let r = ShardRef { x: s.x, y: s.y, size: file.len() as u32, sha256: sha256(&file) };
    let build = id_for_inventory(s.h0, &[r]);
    let m = Manifest { build: build.clone(), h0: s.h0, hours: s.hours, cold_start: false, code_ref: "sample".into(),
                       inputs: vec![("gfs.sample".into(), sha256(b"sample"))], shards: vec![r] };
    let mb = encode_manifest(&m)?;
    let idx = encode_index(&[IndexEntry { build, h0: s.h0, hours: s.hours, manifest_size: mb.len() as u32,
                                          manifest_sha256: sha256(&mb) }])?;
    Ok((s, file, r, mb, idx))
}

/// The determinism check: a sample shard's canonical body, then everything a reader computes from it (every cell's
/// look and every row's replayed ground and road outputs at every 7th hour), hashed in fixed order.
/// server/tests/test_snowpack.py checks the same golden. Compression is independent of the replay.
pub fn selftest(seed: u64, cells: usize) -> u64 {
    let s = sample_shard(seed, cells);
    let raw = encode_body(&s).expect("sample shard encodes");
    let mut h = snow::Fnv::new();
    for b in sha256(&raw) {
        h.add(b as i64);
    }
    let back = decode_body(&raw, s.x, s.y, s.h0, s.hours).expect("sample body decodes");
    for c in &back {
        for hr in (0..s.hours as usize).step_by(7) {
            for r in c.look(hr).unwrap_or_default() {
                for v in r {
                    h.add(v);
                }
            }
            for row in 0..c.n_rows() {
                let (ground, roads, last) = c.replay(row, hr).unwrap();
                for g in ground {
                    for v in [g.swe, g.rho, g.liquid, g.albedo, g.age, g.cold, i32::from(g.crust)] {
                        h.add(v as i64);
                    }
                }
                for o in road_outputs(&roads, &last) {
                    for v in [o.cond as i64, o.depth, o.tp, o.edge_cond as i64, o.edge_depth, o.grit as i64, o.track,
                              o.banks] {
                        h.add(v);
                    }
                }
            }
        }
    }
    h.0
}

#[cfg(not(snow_standalone))]
pub mod py {
    //! The reader's calls (server/snowpack.py, J5) and the tests'.
    use super::*;
    use crate::{roadstate, snowroad};
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;
    use pyo3::types::PyBytes;

    fn ve(e: String) -> PyErr {
        PyValueError::new_err(e)
    }

    fn sha_arg(s: &str) -> PyResult<[u8; 32]> {
        unhex32(s).ok_or_else(|| ve("snowpack: not a SHA-256 (64 lowercase hex)".into()))
    }

    type EntryOut = (String, u32, u16, u32, String);
    type PointOut = ([i64; snow::GROUND_OUT], Vec<[i64; 8]>);
    type RoadLevels = (Vec<i64>, Vec<i64>, i64);

    fn road_row(o: &RoadOut) -> [i64; 8] {
        [o.cond as i64, o.depth, o.tp, o.edge_cond as i64, o.edge_depth, o.grit as i64, o.track, o.banks]
    }

    fn entry_out(e: &IndexEntry) -> EntryOut {
        (e.build.clone(), e.h0, e.hours, e.manifest_size, hex(&e.manifest_sha256))
    }

    /// index.json's builds, oldest first: [(build, h0 hours since 1970, hours, manifest size, manifest SHA-256)].
    #[pyfunction]
    pub fn snowpack_index(data: &[u8]) -> PyResult<Vec<EntryOut>> {
        Ok(parse_index(data).map_err(ve)?.iter().map(entry_out).collect())
    }

    /// The build index.json says to read at UTC hour `now` (hours since 1970), or None.
    #[pyfunction]
    pub fn snowpack_pick(data: &[u8], now: u32) -> PyResult<Option<EntryOut>> {
        Ok(pick(&parse_index(data).map_err(ve)?, now).map(entry_out))
    }

    /// A manifest checked against its index entry (as snowpack_index returns it): (h0, hours, cold_start, code_ref,
    /// [(x, y, size, sha256)]).
    #[pyfunction]
    pub fn snowpack_manifest(data: &[u8], entry: EntryOut)
                             -> PyResult<(u32, u16, bool, String, Vec<(u16, u16, u32, String)>)> {
        let e = IndexEntry { build: entry.0, h0: entry.1, hours: entry.2, manifest_size: entry.3,
                             manifest_sha256: sha_arg(&entry.4)? };
        let m = parse_manifest(data, &e).map_err(ve)?;
        Ok((m.h0, m.hours, m.cold_start, m.code_ref,
            m.shards.iter().map(|s| (s.x, s.y, s.size, hex(&s.sha256))).collect()))
    }

    /// The shard (x, y) of a cell (ci, cj).
    #[pyfunction]
    pub fn snowpack_shard_of(ci: u16, cj: u16) -> (u16, u16) {
        shard_of(ci, cj)
    }

    /// A cell's latitude x 100 as the kernel takes it (snowfield.py's).
    #[pyfunction]
    pub fn snowpack_lat_e2(cj: u16) -> i32 {
        lat_e2_of(cj)
    }

    /// A decoded, checked shard.
    #[pyclass(frozen, module = "earthfast")]
    pub struct SnowShard {
        s: Shard,
    }

    #[pymethods]
    impl SnowShard {
        #[getter]
        fn x(&self) -> u16 {
            self.s.x
        }
        #[getter]
        fn y(&self) -> u16 {
            self.s.y
        }
        #[getter]
        fn h0(&self) -> u32 {
            self.s.h0
        }
        #[getter]
        fn hours(&self) -> u16 {
            self.s.hours
        }

        /// Memory retained by this decoded shard, including the expanded hourly tables.
        #[getter]
        fn decoded_bytes(&self) -> usize {
            self.s.decoded_bytes()
        }

        /// The cells present, sorted by (cj, ci): [(ci, cj)].
        fn cells(&self) -> Vec<(u16, u16)> {
            self.s.cells.iter().map(|c| (c.ci, c.cj)).collect()
        }

        /// A cell's header and satellite days: (z_cell, zmin, zmax, k_lo, rows, regime, ims_day, ims_before,
        /// clear_day, clear_layer), or None (absent).
        #[allow(clippy::type_complexity)]
        fn info(&self, ci: u16, cj: u16) -> Option<(i16, i16, i16, i16, usize, u8, u32, u32, u32, u8)> {
            self.s.cell(ci, cj).map(|c| (c.z_cell, c.zmin, c.zmax, c.k_lo, c.n_rows(), c.regime, c.ims_day,
                                         c.ims_before, c.clear_day, c.clear_layer))
        }

        /// The table at hour h (0 = H0): rows (z, pole cover, pole bin, equator cover, equator bin, age class), or
        /// None (absent cell, or no cover: no snow, no key part).
        fn look(&self, ci: u16, cj: u16, h: usize) -> PyResult<Option<Vec<[i64; 6]>>> {
            if h >= self.s.hours as usize {
                return Err(ve(format!("snowpack: hour {h} outside the window")));
            }
            Ok(self.s.cell(ci, cj).and_then(|c| c.look(h)))
        }

        /// The road rows of a cell's row at hour h (snow_state's road rows: [cond, depth, pavement, edge cond, edge
        /// depth, grit, track, banks] for P0..P4 then bridges), or None (absent cell, no such row or hour).
        fn roads(&self, py: Python<'_>, ci: u16, cj: u16, row: usize, h: usize) -> Option<Vec<[i64; 8]>> {
            let c = self.s.cell(ci, cj)?;
            let out = py.detach(|| c.roads_out(row, h))?;
            Some(out.iter().map(road_row).collect())
        }

        /// Point snow and road grip at a flat site.
        fn point(&self, py: Python<'_>, ci: u16, cj: u16, h: usize, z: i32) -> Option<PointOut> {
            let c = self.s.cell(ci, cj)?;
            let (g, roads) = py.detach(|| c.point(h, z))?;
            Some((g, roads.iter().map(road_row).collect()))
        }

        /// L1's previous and current hourly skin levels and wetness for each 25 m site key.
        fn road_levels(&self, py: Python<'_>, ci: u16, cj: u16, h: usize, keys: Vec<(i32, i32, i32)>)
                       -> Option<Vec<RoadLevels>> {
            let c = self.s.cell(ci, cj)?;
            if h >= self.s.hours as usize {
                return None;
            }
            Some(py.detach(|| {
                let recs = c.records();
                keys.iter().map(|&(band, aspect, built)| {
                    let z = (band as i64 * roadstate::BAND_M as i64 + (roadstate::BAND_M / 2) as i64)
                        .clamp(Z_MIN as i64, Z_MAX as i64) as i32;
                    let mut site = band_site(z, c.z_cell as i32, c.lat_e2());
                    site.aspect = aspect.signum();
                    site.built = built.clamp(0, 1000);
                    let mut previous = [0; roadstate::NL];
                    let mut current = previous;
                    let mut wet = 0;
                    let mut first = true;
                    c.replay_site(&recs, h, &site, |_, ground, hour, roads| {
                        let roads = &road_outputs(roads, hour);
                        previous = current;
                        let prev = if first { &[][..] } else { &previous[..] };
                        let depth = ground.depth();
                        let look = snowroad::look(roads, depth, snow::cover(depth), ground.age as i64, ground.crust,
                                                  hour.t, c.regime as i64,
                                                  prev.get(roadstate::P_BANK..roadstate::P_DIRT).unwrap_or(&[]));
                        current = roadstate::levels_of(&look, prev);
                        wet = roadstate::wet16(roads);
                        first = false;
                    });
                    let previous = if h == 0 { current } else { previous };
                    (previous.to_vec(), current.to_vec(), wet)
                }).collect()
            }))
        }

        /// A cell's forcing records [hours + 6][NF] (kernel units, MISSING = -2^31), or None.
        fn forcing(&self, ci: u16, cj: u16) -> Option<Vec<[i32; NF]>> {
            self.s.cell(ci, cj).map(|c| c.forcing.clone())
        }
    }

    /// A shard file checked against its manifest entry (size, SHA-256) and decoded in the build's window.
    #[pyfunction]
    pub fn snowpack_shard(py: Python<'_>, data: &[u8], x: u16, y: u16, size: u32, sha256: &str, h0: u32,
                          hours: u16) -> PyResult<SnowShard> {
        let want = ShardRef { x, y, size, sha256: sha_arg(sha256)? };
        let s = py.detach(|| decode_shard(data, &want, h0, hours)).map_err(ve)?;
        Ok(SnowShard { s })
    }

    /// A sample build (tests): (shard file, manifest, index) bytes.
    #[pyfunction]
    #[pyo3(signature = (seed, cells, h0=None))]
    pub fn snowpack_sample<'py>(py: Python<'py>, seed: u64, cells: usize, h0: Option<u32>)
                                -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
        let (_s, file, _r, mb, idx) = py.detach(|| match h0 {
            Some(h0) => sample_build_at(seed, cells.clamp(1, 16), h0),
            None => sample_build(seed, cells.clamp(1, 16)),
        }).map_err(ve)?;
        Ok((PyBytes::new(py, &file), PyBytes::new(py, &mb), PyBytes::new(py, &idx)))
    }

    #[pyfunction]
    pub fn snowpack_selftest(py: Python<'_>, seed: u64, cells: usize) -> u64 {
        py.detach(|| selftest(seed, cells.clamp(1, 16)))
    }

    pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(snowpack_index, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_pick, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_manifest, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_shard_of, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_lat_e2, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_shard, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_sample, m)?)?;
        m.add_function(wrap_pyfunction!(snowpack_selftest, m)?)?;
        m.add_class::<SnowShard>()?;
        m.add("SNOWPACK_FORMAT", FORMAT)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wrapped(s: &Shard, raw: &[u8]) -> Vec<u8> {
        wrap(s.x, s.y, s.h0, s.hours, raw, 3).unwrap()
    }

    #[test]
    fn dates_and_ids() {
        assert_eq!(h0_parse("1970010100"), None); // (before 2000)
        assert_eq!(h0_text(SAMPLE_H0), "2026112900");
        assert_eq!(h0_parse("2026112900"), Some(SAMPLE_H0));
        assert_eq!(h0_parse("2026022918"), None);
        assert_eq!(h0_parse("2028022918").map(h0_text).as_deref(), Some("2028022918"));
        assert_eq!(h0_parse("2026112924"), None);
        assert_eq!(h0_parse("+026112900"), None);
        assert_eq!(build_h0("2026112906-0123456789ab"), h0_parse("2026112906"));
        assert_eq!(build_h0("2026112906-0123456789AB"), None);
        assert_eq!(build_h0("2026112906-0123456789a"), None);
        assert_eq!(build_h0("2026112906_0123456789ab"), None);
        assert_eq!(INDEX_PATH, "snowpack/v1/index.json");
        assert_eq!(manifest_path("2026112906-0123456789ab").unwrap(),
                   "snowpack/v1/2026112906-0123456789ab/manifest.json");
        assert!(manifest_path("../../etc-0123456789ab").is_err());
        assert!(shard_path("../../etc-0123456789ab", 1, 1).is_err());
        assert_eq!(shard_path("2026112906-0123456789ab", 12, 9).unwrap(),
                   "snowpack/v1/2026112906-0123456789ab/12/9.bsp");
        assert!(shard_path("2026112906-0123456789ab", 90, 0).is_err());
        // every day 2000..2199 round-trips
        for d in days_from_civil(2000, 1, 1)..days_from_civil(2200, 1, 1) {
            let (y, m, dd) = civil_from_days(d);
            assert!(ymd_valid(y, m, dd));
            assert_eq!(days_from_civil(y, m, dd), d);
        }
    }

    #[test]
    fn lat_e2_is_snowfields() {
        // snowfield.py: round((90 - cj / 4 - 0.25 + 0.125) * 100), ties to even (exact in f64: x.5 values)
        for cj in 0..CELLS_Y {
            let south = 90.0 - cj as f64 * 0.25 - 0.25;
            let v = (south + 0.125) * 100.0;
            let r = v.round_ties_even() as i32;
            assert_eq!(lat_e2_of(cj), r, "cj {cj}");
        }
    }

    #[test]
    fn quantize_once() {
        assert_eq!(quantize(snow::F_T2M, -3.125), Ok(-313)); // (half away from zero)
        assert_eq!(quantize(snow::F_T2M, 2.5), Ok(250));
        assert_eq!(quantize(snow::F_WIND, 12.35), Ok(124));
        assert_eq!(quantize(snow::F_RH, f64::NAN), Ok(MISSING));
        assert!(quantize(snow::F_HOUR, f64::NAN).is_err());
        assert!(quantize(snow::F_RH, 100.6).is_err());
        assert!(quantize(snow::F_T2M, f64::INFINITY).is_err());
        assert!(quantize(NF, 0.0).is_err());
    }

    #[test]
    fn roundtrip_is_canonical() {
        let s = sample_shard(7, 5);
        let raw = encode_body(&s).unwrap();
        let back = decode_body(&raw, s.x, s.y, s.h0, s.hours).unwrap();
        assert_eq!(back, s.cells);
        assert_eq!(encode_body(&Shard { cells: back, ..s.clone() }).unwrap(), raw);
        let file = encode_shard(&s, ZSTD_LEVEL).unwrap();
        let r = ShardRef { x: s.x, y: s.y, size: file.len() as u32, sha256: sha256(&file) };
        assert_eq!(decode_shard(&file, &r, s.h0, s.hours).unwrap(), s);
        // a sample has snow somewhere and changes over its window (the delta part is exercised)
        assert!(s.cells.iter().any(|c| (0..36).any(|h| c.look(h).is_some())));
        assert!(s.cells.iter().any(|c| c.rows.windows(2).any(|w| w[0] != w[1])));
        assert!(s.cells.iter().any(|c| c.state.iter().any(|st| st.ground[0].swe > 0)));
        assert!(s.cells.iter().any(|c| c.state.iter().any(|st| st.roads.iter().any(|r| *r != Road::default()))));
    }

    #[test]
    fn codec_preserves_snowfield_table_columns() {
        // through the codec, the pack's look at every hour is what snowfield.py makes of snowfield_table's rows
        // (ROW_COLS 0..=4 and 6, a Table only with cover) along the same settling chain: the same key bytes
        let mut x = 77u64;
        for k in 0..3 {
            let f = sample_records(sample_seed(5, k), SAMPLE_LEAD + 36 + SNOW_LOOKAHEAD);
            let inp = sample_inputs(&mut x);
            let (ci, cj) = (640 + k as u16, 200);
            let c = sample_cell(&f, 36, ci, cj, &inp, &mut x.clone());
            let s = Shard { x: 40, y: 12, h0: SAMPLE_H0, hours: 36, cells: vec![c] };
            let raw = encode_body(&s).unwrap();
            let back = &decode_body(&raw, 40, 12, SAMPLE_H0, 36).unwrap()[0];
            let mut prev: Vec<(i32, [BinState; 3])> = Vec::new();
            for upto in SAMPLE_LEAD - 4..SAMPLE_LEAD + 36 {
                let (k_lo, t, st, _) = snowfield::cell_table(&f, upto, inp.z_cell, lat_e2_of(cj), inp.zmin, inp.zmax,
                                                             &inp.seed, &inp.today, inp.k0, &inp.before, inp.k0,
                                                             &prev);
                prev = st;
                if upto < SAMPLE_LEAD {
                    continue;
                }
                assert_eq!(k_lo, back.k_lo as i32);
                let look: Vec<[i64; 6]> = t.iter().map(|r| [r[0], r[1], r[2], r[3], r[4], r[6]]).collect();
                let field = if look.iter().any(|r| r[1] > 0 || r[3] > 0) { Some(look) } else { None };
                assert_eq!(back.look(upto - SAMPLE_LEAD), field, "cell {k} hour {}", upto - SAMPLE_LEAD);
            }
        }
    }

    #[test]
    fn replay_from_state_is_the_full_run() {
        // S + F replayed to hour h is the kernel run from the window's start to H0 + h: the ground packs (snowfield's
        // run_band) and the roads (snow.rs run_roads' loop at the row's site, from the profile's seed)
        let mut x = 99u64;
        for k in 0..3 {
            let f = sample_records(sample_seed(3, k), SAMPLE_LEAD + 48);
            let inp = sample_inputs(&mut x);
            let c = sample_cell(&f, 36, 700, 200 + k as u16, &inp, &mut x);
            let (x, y) = shard_of(c.ci, c.cj);
            let shard = Shard { x, y, h0: SAMPLE_H0, hours: 36, cells: vec![c] };
            let raw = encode_body(&shard).unwrap();
            let c = &decode_body(&raw, x, y, SAMPLE_H0, 36).unwrap()[0];
            assert_eq!(c.forcing.len(), 42);
            let recs = snow::rows(&f);
            for row in 0..c.n_rows() {
                let z = (c.k_lo as i32 + row as i32) * BAND_M;
                let site = band_site(z, c.z_cell as i32, c.lat_e2());
                let mut roads = cold_roads(&inp.seed, recs[0], &site, c.regime as i64);
                let full: Vec<_> = (0..SAMPLE_LEAD + 36).map(|i| {
                    step_roads(&mut roads, &recs, i, &site, c.regime as i64);
                    road_outputs(&roads, &snow::downscale(recs[i], &site))
                }).collect();
                for h in [0usize, 1, 17, 30, 31, 32, 33, 34, 35] {
                    let (g, _roads, _last) = c.replay(row, h).unwrap();
                    let (g_full, _) = snowfield::run_band_state(&recs, SAMPLE_LEAD + h, z, inp.z_cell, c.lat_e2(),
                                                                snowfield::seed_at(&inp.seed, z as i64));
                    assert_eq!(g, g_full, "row {row} hour {h}");
                    assert_eq!(c.roads_out(row, h).unwrap(), full[SAMPLE_LEAD + h], "row {row} hour {h}");
                }
            }
            assert!(c.replay(c.n_rows(), 0).is_none() && c.replay(0, 36).is_none());
        }
    }

    #[test]
    fn a_cold_starts_roads_enter_under_the_lying_snow() {
        // 40 cm at the cold start, ten dry days at -6 degC: S and the replayed window have the unplowed P4 covered, the
        // plowed but unsalted P3 packed (3 cm at most), the salted classes (M2) clean
        let f: Vec<i32> = (0..SAMPLE_LEAD + 48).flat_map(|i| {
            let mut r = [MISSING; NF];
            (r[snow::F_T2M], r[snow::F_HOUR], r[snow::F_MONTH]) = (-600, (i % 24) as i32, 1);
            r
        }).collect();
        let mut x = 17;
        let inp = SampleInputs { zmin: 0, zmax: 0, z_cell: 0, regime: 2, seed: snowfield::seed_profile(&[(0, 400)]),
                                 ..sample_inputs(&mut x) };
        let c = sample_cell(&f, 36, 640, 200, &inp, &mut x);
        let row = (-c.k_lo) as usize;
        for k in 0..ROADS {
            let (s, o) = (c.state[row].roads[k], c.roads_out(row, 35).unwrap()[k]);
            let depth = [0..=0, 0..=0, 0..=0, 250..=350, 501..=4000][k % CLASSES].clone();
            assert_eq!((s.loose + s.packed > 0, depth.contains(&o.depth)), (k % CLASSES >= 3, true), "{k} {s:?} {o:?}");
        }
        assert!(check_state(&c.state[row]).is_ok());
    }

    #[test]
    fn a_cold_starts_first_fall_counts_once() {
        // 80 mm at the cold start, all of them that hour's fall (6 mm of water at -6 degC): the roads enter as over bare
        // ground (snow::start_roads), not under the fall twice
        let f: Vec<i32> = (0..SAMPLE_LEAD + 48).flat_map(|i| {
            let mut r = [MISSING; NF];
            (r[snow::F_T2M], r[snow::F_HOUR], r[snow::F_MONTH]) = (-600, (i % 24) as i32, 1);
            r[snow::F_PRECIP] = if i == 0 { 600 } else { 0 };
            r
        }).collect();
        let roads = |depth: i32| {
            let mut x = 17;
            let inp = SampleInputs { zmin: 0, zmax: 0, z_cell: 0, regime: 2, seed: snowfield::seed_profile(&[(0, depth)]),
                                     ..sample_inputs(&mut x) };
            let c = sample_cell(&f, 36, 640, 200, &inp, &mut x);
            c.state.iter().map(|s| s.roads).collect::<Vec<_>>()
        };
        assert_eq!(roads(80), roads(0));
        assert_ne!(roads(400), roads(0));
    }

    #[test]
    fn a_cold_start_below_the_cell_keeps_the_live_old_snow() {
        // Codex's fourth review: a road at 300 m, the cell at 500 m under 136 mm, 6 mm of water falling in the first hour at
        // -10 degC, then dry. 88 mm of the depth are that fall, 48 are old, 24 of them 200 m down: the pack moved the
        // depth first, took the fall off after it and had none left (M2 P4 read 28.7 mm for the live 39.6)
        let f: Vec<i32> = (0..SAMPLE_LEAD + 48).flat_map(|i| {
            let mut r = [MISSING; NF];
            (r[snow::F_T2M], r[snow::F_HOUR], r[snow::F_MONTH]) = (-1000, (i % 24) as i32, 1);
            (r[snow::F_PRECIP], r[snow::F_DEPTH]) = if i == 0 { (600, 136) } else { (0, 0) };
            r
        }).collect();
        let mut bare = f.clone();
        bare[snow::F_DEPTH] = 0;
        let (recs, none) = (snow::rows(&f), snow::rows(&bare));
        for regime in 0..5u8 {
            let mut x = 17;
            let inp = SampleInputs { zmin: 300, zmax: 300, z_cell: 500, regime, seed: snowfield::seed_profile(&[(500, 136)]),
                                     ..sample_inputs(&mut x) };
            let c = sample_cell(&f, 36, 640, 200, &inp, &mut x);
            let (row, site) = ((2 - c.k_lo as i32) as usize, band_site(300, 500, c.lat_e2()));
            assert_eq!(cold_roads(&inp.seed, recs[0], &site, regime as i64)[4].edge, 240, "M{regime}"); // (24 mm)
            for h in [0, 35] {
                let live = snow::run_roads(&recs, SAMPLE_LEAD + h, &site, regime as i64);
                assert_eq!(c.roads_out(row, h).unwrap(), live, "M{regime} hour {h}");
                assert!(live[4].depth > snow::run_roads(&none, SAMPLE_LEAD + h, &site, regime as i64)[4].depth);
            }
        }
    }

    #[test]
    fn a_cold_start_is_the_live_replays() {
        // the pack's cold start from a profile of one height (the cell's own depth) is the live replay's start bit for bit,
        // so every road field is the same from the first hour on: any height within 2,000 m of the cell's, no depth, none, a
        // little, much or a bad value, any first-hour fall up to 60 mm of water, any weather, every regime and class
        const HOURS: usize = 6;
        let (mut x, mut seeded) = (712u64, 0);
        for case in 0..4000 {
            let z_cell = mix(&mut x, 3001) as i32;
            let z = z_cell + mix(&mut x, 4001) as i32 - 2000;
            let mut f = snow::random_records(mix(&mut x, 1 << 40), HOURS + SNOW_LOOKAHEAD);
            f[snow::F_DEPTH] = match mix(&mut x, 5) {
                0 => MISSING,
                1 => 0,
                2 => 1 + mix(&mut x, 60) as i32,
                3 => 60 + mix(&mut x, 1500) as i32,
                _ => i32::MAX - mix(&mut x, 2_147_000_000) as i32,
            };
            let p = mix(&mut x, 6001);
            f[snow::F_PRECIP] = p as i32;
            f[snow::F_SNOWWE] = if mix(&mut x, 4) == 0 { MISSING } else { (p * mix(&mut x, 1001) / 1000) as i32 };
            let recs = snow::rows(&f);
            let site = band_site(z, z_cell, lat_e2_of(mix(&mut x, CELLS_Y as u64) as u16));
            let seed = snowfield::seed_profile(&[(z_cell, f[snow::F_DEPTH])]);
            for regime in 0..5 {
                let mut pack = cold_roads(&seed, recs[0], &site, regime);
                let mut live = snow::start_roads(snow::Lying::of_record(recs[0], &site), recs[0], &site, regime);
                assert_eq!(pack, live, "case {case} M{regime} start: {site:?} {:?}", recs[0]);
                if z != z_cell && snow::downscale(recs[0], &site).snow > 0 && live != [Road::default(); ROADS] {
                    seeded += 1;
                }
                for h in 0..HOURS {
                    step_roads(&mut pack, &recs, h, &site, regime);
                    step_roads(&mut live, &recs, h, &site, regime);
                    assert_eq!(pack, live, "case {case} M{regime} hour {h}: {site:?} {:?}", recs[0]);
                }
                let last = snow::downscale(recs[HOURS - 1], &site);
                assert_eq!(road_outputs(&pack, &last), snow::run_roads(&recs, HOURS - 1, &site, regime),
                           "case {case} M{regime}: {site:?} {:?}", recs[0]);
            }
        }
        assert!(seeded > 1000, "{seeded} starts with a fall on old snow at another height");
    }

    #[test]
    fn last_hour_sees_snow_six_hours_later() {
        // History ends with snow too cold for salt. A thaw washes the road clean and dries it, then a trace of freezing
        // drizzle at H0+35 (under a black-ice film, so no reason to salt by itself: snow::look_ahead) makes a salted road
        // observably different if the forecast sees snow at H0+41.
        let mut f = Vec::new();
        for i in 0..SAMPLE_LEAD + 48 {
            let mut r = [MISSING; NF];
            let t = if i < SAMPLE_LEAD { -1200 } else if i < SAMPLE_LEAD + 30 { 800 } else { -200 };
            r[snow::F_T2M] = t;
            r[snow::F_TW] = t;
            if i >= SAMPLE_LEAD + 30 {
                r[snow::F_TD] = t; // (saturated: the drizzle's film stays)
            }
            r[snow::F_HOUR] = (i % 24) as i32;
            r[snow::F_MONTH] = 11;
            r[snow::F_PRECIP] = if i == SAMPLE_LEAD - 1 || i == SAMPLE_LEAD + 41 { 500 }
                                else if (SAMPLE_LEAD..SAMPLE_LEAD + 12).contains(&i) { 1500 }
                                else if i == SAMPLE_LEAD + 35 { 4 } else { 0 };
            if i == SAMPLE_LEAD + 35 {
                r[snow::F_SNOWWE] = 0; // freezing drizzle at the cell elevation
            }
            f.extend_from_slice(&r);
        }
        let mut x = 17;
        let inp = SampleInputs { zmin: 0, zmax: 0, z_cell: 0, regime: 1, ..sample_inputs(&mut x) };
        let cell = sample_cell(&f, 36, 640, 200, &inp, &mut x);
        let s = Shard { x: 40, y: 12, h0: SAMPLE_H0, hours: 36, cells: vec![cell] };
        let mut decoded = decode_body(&encode_body(&s).unwrap(), s.x, s.y, s.h0, s.hours).unwrap();
        let c = &mut decoded[0];
        let row = (-c.k_lo) as usize; // the band at z_cell = 0
        let initial = &c.state[row];
        assert!(initial.ground[0].swe > 0 && initial.roads[0] != Road::default());
        assert_ne!(c.replay(row, 0).unwrap().0[0].swe, initial.ground[0].swe);

        let recs = snow::rows(&f);
        let seed = snowfield::seed_at(&inp.seed, 0);
        let (ground, _) = snowfield::run_band_state(&recs, SAMPLE_LEAD, 0, 0, c.lat_e2(), seed);
        assert_eq!(c.replay(row, 0).unwrap().0, ground);
        let mut changed_state = c.clone();
        changed_state.state[row].ground[0].swe += 10_000;
        assert_ne!(changed_state.replay(row, 0).unwrap().0[0], ground[0]);

        let full = snow::run_roads(&recs, SAMPLE_LEAD + 35, &band_site(0, 0, c.lat_e2()), 1);
        assert_eq!(c.roads_out(row, 35).unwrap(), full);
        assert!(c.replay(row, 35).unwrap().1[0].salt > 0);
        c.forcing[41][snow::F_PRECIP] = 0;
        assert_eq!(c.replay(row, 35).unwrap().1[0].salt, 0);
        assert_ne!(c.roads_out(row, 35).unwrap()[1], full[1]); // (P1: P0's traffic sprays the trace off)
    }

    #[test]
    fn none_key_is_dev() {
        let mut s = sample_shard(5, 1);
        let (ci, cj) = (s.cells[0].ci, s.cells[0].cj);
        s.cells[0].rows[0].fill([0; ROW_VALS]);
        s.cells[0].rows[1].fill([0; ROW_VALS]);
        s.cells[0].rows[1][0] = [2, 3, 1, 2, 6, 1]; // separate forest bin and visible age
        let decode = |s: &Shard| {
            let file = encode_shard(s, 3).unwrap();
            let r = ShardRef { x: s.x, y: s.y, size: file.len() as u32, sha256: sha256(&file) };
            (id_for_inventory(s.h0, &[r]), decode_shard(&file, &r, s.h0, s.hours).unwrap())
        };
        let (id, first) = decode(&s);
        let cloud = &mut s.cells[0].forcing[41][snow::F_CLOUD];
        *cloud = if *cloud == 0 { 1 } else { 0 };
        let (other_id, second) = decode(&s);
        assert_ne!(id, other_id);
        for shard in [&first, &second] {
            assert!(shard.cell(ci ^ 1, cj).is_none());
            let cell = shard.cell(ci, cj).unwrap();
            assert!(cell.look(0).is_none());
            let z = cell.k_lo as i64 * BAND_M as i64;
            assert_eq!(cell.look(1).unwrap()[0], [z, 2, 3, 1, 2, 1]);
        }
        assert_eq!(first.cell(ci, cj).unwrap().look(1), second.cell(ci, cj).unwrap().look(1));
    }

    #[test]
    fn fuzzed_shards_are_refused() {
        let s = sample_shard(21, 3);
        let raw = encode_body(&s).unwrap();
        let file = wrapped(&s, &raw);
        assert!(decode_shard_unhashed(&file, s.x, s.y, s.h0, s.hours).is_ok());
        let mut x = 12345u64;
        let mut accepted = 0;
        // body bytes flipped (a valid frame round a damaged body): every decode returns, never panics; what it accepts
        // re-encodes to its own bytes (the canonical check)
        for _ in 0..4000 {
            let mut b = raw.clone();
            for _ in 0..1 + mix(&mut x, 3) {
                let i = mix(&mut x, b.len() as u64) as usize;
                b[i] ^= 1 << mix(&mut x, 8);
            }
            if let Ok(cells) = decode_body(&b, s.x, s.y, s.h0, s.hours) {
                accepted += 1;
                assert_eq!(encode_body(&Shard { cells, ..s.clone() }).unwrap(), b);
            }
        }
        // (flips in state counters or forcing values inside their ranges stay valid data: the hash chain refuses them)
        assert!(accepted < 4000);
        // truncated and extended bodies
        for n in [0, 1, 2, 3, 10, raw.len() / 2, raw.len() - 1] {
            assert!(decode_body(&raw[..n], s.x, s.y, s.h0, s.hours).is_err(), "{n}");
        }
        let mut longer = raw.clone();
        longer.push(0);
        assert!(decode_body(&longer, s.x, s.y, s.h0, s.hours).is_err());
        // file bytes flipped and truncated: header, frame
        for _ in 0..3000 {
            let mut b = file.clone();
            let i = mix(&mut x, b.len() as u64) as usize;
            b[i] ^= 1 << mix(&mut x, 8);
            let _ = decode_shard_unhashed(&b, s.x, s.y, s.h0, s.hours);
            let n = mix(&mut x, file.len() as u64) as usize;
            assert!(decode_shard_unhashed(&file[..n], s.x, s.y, s.h0, s.hours).is_err());
        }
        // random garbage
        for n in [0usize, 5, 20, 21, 100, 5000] {
            let g: Vec<u8> = (0..n).map(|_| mix(&mut x, 256) as u8).collect();
            assert!(decode_shard_unhashed(&g, s.x, s.y, s.h0, s.hours).is_err());
            let mut h = file[..HEADER].to_vec();
            h.extend_from_slice(&g);
            assert!(decode_shard_unhashed(&h, s.x, s.y, s.h0, s.hours).is_err());
        }
    }

    #[test]
    fn oversized_and_foreign_shards_are_refused() {
        let s = sample_shard(4, 2);
        let raw = encode_body(&s).unwrap();
        let file = wrapped(&s, &raw);
        let ok = |b: &[u8]| decode_shard_unhashed(b, s.x, s.y, s.h0, s.hours);
        assert!(ok(&file).is_ok());
        // the wrong place, window, magic, format
        assert!(decode_shard_unhashed(&file, s.x + 1, s.y, s.h0, s.hours).is_err());
        assert!(decode_shard_unhashed(&file, s.x, s.y, s.h0 + 6, s.hours).is_err());
        assert!(decode_shard_unhashed(&file, s.x, s.y, s.h0, s.hours - 1).is_err());
        for (i, v) in [(0usize, b'X'), (4, 2), (5, 1)] {
            let mut b = file.clone();
            b[i] = v;
            assert!(ok(&b).is_err());
        }
        // a declared size over the cap, or not the frame's
        for d in [INFLATE_MAX as u32 + 1, u32::MAX, raw.len() as u32 + 1, raw.len() as u32 - 1, 0] {
            let mut b = file.clone();
            b[16..20].copy_from_slice(&d.to_le_bytes());
            assert!(ok(&b).is_err(), "{d}");
        }
        // a frame without its content size (streamed), two frames, trailing bytes
        let mut streamed = file[..HEADER].to_vec();
        streamed.extend_from_slice(&zstd::stream::encode_all(&raw[..], 3).unwrap());
        let mut enc = zstd::stream::Encoder::new(Vec::new(), 3).unwrap();
        enc.include_contentsize(false).unwrap();
        std::io::Write::write_all(&mut enc, &raw).unwrap();
        let mut no_size = file[..HEADER].to_vec();
        no_size.extend_from_slice(&enc.finish().unwrap());
        assert!(ok(&no_size).is_err());
        let _ = ok(&streamed); // (encode_all may or may not write the size; either way no panic)
        let mut two = file.clone();
        two.extend_from_slice(&file[HEADER..]);
        assert!(ok(&two).is_err());
        let mut trail = file.clone();
        trail.push(0);
        assert!(ok(&trail).is_err());
        // a bomb: a small frame inflating past the cap is refused before inflating (its declared size)
        let big = vec![0u8; INFLATE_MAX + 1];
        let bomb = wrap(s.x, s.y, s.h0, s.hours, &big, 1).unwrap();
        assert!(bomb.len() < 10_000);
        assert!(ok(&bomb).is_err());
        // a file over the shard cap, and a size or hash not the manifest's
        assert!(ok(&vec![0u8; SHARD_MAX + 1]).is_err());
        let r = ShardRef { x: s.x, y: s.y, size: file.len() as u32, sha256: sha256(&file) };
        assert!(decode_shard(&file, &r, s.h0, s.hours).is_ok());
        assert!(decode_shard(&file, &ShardRef { size: r.size + 1, ..r }, s.h0, s.hours).is_err());
        let mut bad = r;
        bad.sha256[0] ^= 1;
        assert!(decode_shard(&file, &bad, s.h0, s.hours).is_err());
    }

    #[test]
    fn schema_checks_refuse_bad_records() {
        let s = sample_shard(8, 2);
        let bad = |f: &dyn Fn(&mut Shard)| {
            let mut t = s.clone();
            f(&mut t);
            encode_body(&t).is_err()
        };
        assert!(bad(&|t| t.cells.reverse()));
        assert!(bad(&|t| t.cells.push(t.cells[0].clone())));
        assert!(bad(&|t| t.cells.clear()));
        assert!(bad(&|t| t.cells[0].ci = 0));
        assert!(bad(&|t| t.cells[0].k_lo += 1));
        assert!(bad(&|t| t.cells[0].zmax = Z_MAX + 1));
        assert!(bad(&|t| t.cells[0].regime = 5));
        assert!(bad(&|t| t.cells[0].rows[3][0] = [9, 6, 0, 0, 0, 0]));
        assert!(bad(&|t| t.cells[0].rows[3][0] = [0, 1, 0, 0, 0, 0]));
        assert!(bad(&|t| t.cells[0].rows[3][0] = [0, 0, 0, 0, 0, 2]));
        assert!(bad(&|t| { t.cells[0].rows.pop(); }));
        assert!(bad(&|t| { t.cells[0].state.pop(); }));
        assert!(bad(&|t| t.cells[0].state[0].ground[0].rho = 1001));
        assert!(!bad(&|t| {
            t.cells[0].state[0].ground[0].age = 1_000_000;
            t.cells[0].state[0].ground[0].cold = 1_000_000;
        }));
        assert!(bad(&|t| t.cells[0].state[0].ground[0] = Ground { rho: 1, ..Ground::default() }));
        assert!(bad(&|t| t.cells[0].state[0].ground[0] = Ground { liquid: 1, ..Ground::default() }));
        assert!(bad(&|t| t.cells[0].state[0].bins[0] = BinState { bin: 2, cand: 3, runs: 0 }));
        assert!(!bad(&|t| t.cells[0].state[0].bins[0] = BinState { bin: 1, cand: 1, runs: 1 }));
        assert!(bad(&|t| { t.cells[0].forcing.pop(); }));
        assert!(bad(&|t| t.cells[0].forcing.last_mut().unwrap()[snow::F_HOUR] = 24));
        assert!(bad(&|t| t.cells[0].state[0].bins[0].runs = 2));
        assert!(bad(&|t| t.cells[0].state[0].roads[0].water = -1));
        assert!(bad(&|t| t.cells[0].forcing[0][snow::F_HOUR] = 24));
        assert!(bad(&|t| t.cells[0].forcing[0][snow::F_MONTH] = MISSING));
        assert!(bad(&|t| t.cells[0].forcing[0][snow::F_T2M] = 7000));
        assert!(bad(&|t| t.cells[0].forcing[0][snow::F_RH] = 101));
        assert!(bad(&|t| t.cells[0].ims_day = 20_261_131));
        assert!(bad(&|t| t.cells[0].ims_day = 20_261_205)); // (after the window)
        assert!(bad(&|t| { t.cells[0].ims_day = 20_261_128; t.cells[0].ims_before = 20_261_128; }));
        assert!(bad(&|t| { t.cells[0].clear_day = 20_261_127; t.cells[0].clear_layer = 0; }));
        assert!(bad(&|t| { t.cells[0].clear_day = 20_261_127; t.cells[0].clear_layer = 3; }));
        assert!(bad(&|t| { t.cells[0].ims_day = 20_261_128; t.cells[0].ims_before = 20_261_126; }));
        assert!(check_window(0, 0, SAMPLE_H0, 42).is_ok());
        assert!(check_window(0, 0, SAMPLE_H0, 43).is_err());
        assert!(check_window(0, 0, u32::MAX, 1).is_err());
        assert!(bad(&|t| t.hours = 0));
        assert!(bad(&|t| t.x = SHARDS_X));
        assert!(!bad(&|t| t.cells[0].forcing[0][snow::F_RH] = MISSING));
    }

    #[test]
    fn saved_state_caps_and_replays_for_42_hours() {
        let mut s = sample_shard(8, 2);
        s.hours = 42;
        for c in &mut s.cells {
            c.rows.resize(42, c.rows.last().unwrap().clone());
            let mut record = c.forcing[0];
            record[snow::F_T2M] = -3000;
            record[snow::F_TW] = -3000;
            record[snow::F_TSURF] = -3000;
            record[snow::F_PRECIP] = F_RANGE[snow::F_PRECIP].1;
            record[snow::F_SNOWWE] = F_RANGE[snow::F_SNOWWE].1;
            c.forcing = vec![record; 48];
        }
        s.cells[0].regime = 4; // Plowing transfers the road's stored snow to banks.
        let state = &mut s.cells[0].state[0];
        state.ground.fill(Ground {
            swe: STATE_MASS_MAX + 1, rho: 300, liquid: STATE_MASS_MAX + 1, age: STATE_COUNT_MAX + 1,
            cold: STATE_COUNT_MAX + 1, ..Ground::default()
        });
        state.roads.fill(road_of([STATE_MASS_MAX + 1; 12]));
        assert!(check_cell(&s.cells[0], s.x, s.y, s.h0, s.hours).is_err());
        let raw = encode_body(&s).unwrap();
        let cells = decode_body(&raw, s.x, s.y, s.h0, s.hours).unwrap();
        assert_eq!(cells[1], s.cells[1]);
        let c = &cells[0];
        assert_eq!(c.state[0].ground[0].swe, STATE_MASS_MAX);
        assert_eq!(c.state[0].ground[0].age, STATE_COUNT_MAX);
        assert_eq!(c.state[0].ground[0].cold, STATE_COUNT_MAX);
        assert_eq!(c.state[0].roads[0].banks, STATE_MASS_MAX);
        assert_eq!(c.state[0].roads[0].passes, STATE_COUNT_MAX);
        let (ground, roads, _) = c.replay(0, 41).unwrap();
        assert!(ground.iter().all(|g| g.swe > STATE_MASS_MAX && g.cold == STATE_COUNT_MAX + 42));
        assert!(roads[0].banks > STATE_MASS_MAX);

        let site = band_site(c.k_lo as i32 * BAND_M, c.z_cell as i32, c.lat_e2());
        let mut steps = 0;
        c.replay_site(&c.records(), 41, &site, |_, g, _, _| {
            steps += 1;
            assert!(g.swe > STATE_MASS_MAX);
        });
        assert_eq!(steps, 42);

        // Bypass the encoder's caps by mutating each persisted field independently.
        let n = c.n_rows();
        let state_offset = 2 + 27 + n * ROW_VALS + c.rows.windows(2).map(|hours| {
            1 + hours[0].iter().zip(&hours[1]).filter(|(a, b)| a != b).count() * (1 + ROW_VALS)
        }).sum::<usize>();
        let bounds = [("swe", 0, STATE_MASS_MAX), ("age", 4, STATE_COUNT_MAX), ("cold", 5, STATE_COUNT_MAX)];
        for (name, field, max) in bounds {
            let offset = state_offset + field * 4;
            let mut invalid = raw.clone();
            invalid[offset..offset + 4].copy_from_slice(&(max + 1).to_le_bytes());
            let error = decode_body(&invalid, s.x, s.y, s.h0, s.hours).unwrap_err();
            assert!(error.contains("ground state out of range"), "{name}: {error}");
        }
    }

    #[test]
    fn encoder_checks_zstd_window_size() {
        let s = sample_shard(1, 6);
        let file = encode_shard(&s, ZSTD_LEVEL).unwrap();
        assert!(check_frame_window(&file[HEADER..]).is_ok());

        let mut header = [0x28, 0xb5, 0x2f, 0xfd, 0, ((WINDOW_LOG_MAX - 10) << 3) as u8];
        assert!(check_frame_window(&header).is_ok());
        header[5] += 1;
        assert!(check_frame_window(&header).is_err());
    }

    #[test]
    fn manifest_and_index() {
        let (s, file, r, mb, idx) = sample_build(2, 2).unwrap();
        let es = parse_index(&idx).unwrap();
        assert_eq!(es.len(), 1);
        let e = pick(&es, s.h0 + 10).unwrap();
        assert!(pick(&es, s.h0 - 1).is_none() && pick(&es, s.h0 + 36).is_none() && pick(&es, s.h0 + 35).is_some());
        let m = parse_manifest(&mb, e).unwrap();
        assert_eq!(m.shards, vec![r]);
        assert_eq!(encode_manifest(&m).unwrap(), mb);
        assert_eq!(decode_shard(&file, &m.shards[0], m.h0, m.hours).unwrap(), s);
        // the manifest's hash and size are the index's; any other bytes are refused
        let mut mb2 = mb.clone();
        mb2.insert(1, b' ');
        assert!(parse_manifest(&mb2, e).is_err());
        assert!(parse_manifest_unhashed(&mb2).is_ok()); // (whitespace: still the schema)
        // schema
        let text = String::from_utf8(mb.clone()).unwrap();
        for (from, to) in [("\"format\":\"bsnp\"", "\"format\":\"bngp\""), ("\"version\":1", "\"version\":2"),
                           ("\"hours\":36", "\"hours\":43"), ("\"cold_start\":false", "\"cold_start\":0"),
                           ("\"code_ref\":\"sample\"", "\"code_ref\":\"../x\""),
                           ("\"code_ref\":\"sample\"", "\"code_ref\":\"sample\",\"extra\":1"),
                           ("\"h0\":\"2026112900\"", "\"h0\":\"2026112906\"")] {
            let t = text.replacen(from, to, 1);
            assert_ne!(t, text, "{from}");
            assert!(parse_manifest_unhashed(t.as_bytes()).is_err(), "{to}");
        }
        let wrong_digest = text.replace(&hex(&r.sha256), &"0".repeat(64));
        assert!(parse_manifest_unhashed(wrong_digest.as_bytes()).unwrap_err().contains("shard inventory"));
        let two = text.replacen("\"shards\":[", &format!("\"shards\":[{{\"sha256\":\"{}\",\"size\":99,\"x\":89,\"y\":44}},",
                                                         hex(&[0; 32])), 1);
        assert!(parse_manifest_unhashed(two.as_bytes()).is_err()); // (not sorted)
        assert!(parse_manifest_unhashed(&vec![b' '; MANIFEST_MAX + 1]).is_err());
        // index: increasing h0, caps, ids
        let it = String::from_utf8(idx.clone()).unwrap();
        assert!(parse_index(it.replacen("-", "_", 1).as_bytes()).is_err());
        let e2 = IndexEntry { h0: e.h0 + 6, build: format!("{}-{}", h0_text(e.h0 + 6), "0".repeat(12)), ..e.clone() };
        let both = encode_index(&[e.clone(), e2.clone()]).unwrap();
        assert_eq!(pick(&parse_index(&both).unwrap(), e.h0 + 7).unwrap().build, e2.build);
        assert_eq!(pick(&parse_index(&both).unwrap(), e.h0 + 5).unwrap().build, e.build);
        assert!(encode_index(&[e2.clone(), e.clone()]).is_err());
        assert!(parse_index(&vec![b' '; INDEX_MAX + 1]).is_err());
        assert!(parse_index(b"{\"builds\":[],\"format\":\"bsnp\",\"version\":1}").unwrap().is_empty());
        assert!(parse_index(b"[]").is_err());
        assert!(parse_index(b"{\"builds\":[],\"format\":\"bsnp\",\"version\":1").is_err());
    }

    /// Shared with the Python binding test on both CI platforms. Was 6581596832940474639 until tq712: the sample's roads
    /// start by the live replays' rule (cold_roads), and the start under another depth moves their bytes. Was
    /// 3874082706092066711 until tq719: its salted roads get no dose for a film that traffic clears (snow::look_ahead).
    const SELFTEST_1_6: u64 = 123_051_874_231_218_456;

    #[test]
    fn point_requires_the_whole_window_and_clamps_the_site() {
        let shard = sample_shard(123, 2);
        let mut cell = shard.cells[0].clone();
        let h = cell.rows.len() - 1;
        let low = cell.point(h, Z_MIN.into()).unwrap();
        let high = cell.point(0, Z_MAX.into()).unwrap();
        assert_eq!(cell.point(h, i32::MIN).unwrap(), low);
        assert_eq!(cell.point(0, i32::MAX).unwrap(), high);
        assert!(cell.point(h + 1, 0).is_none());
        cell.forcing.pop();
        assert!(cell.point(h, 0).is_none());
        cell.state.clear();
        assert!(cell.point(0, 0).is_none());
        assert!(shard.decoded_bytes() > std::mem::size_of::<Shard>());
    }

    #[test]
    fn selftest_golden() {
        let a = selftest(1, 6);
        assert_eq!(a, selftest(1, 6));
        assert_ne!(a, selftest(2, 6));
        assert_eq!(a, SELFTEST_1_6);
    }
}
