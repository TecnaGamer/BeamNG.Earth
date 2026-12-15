//! vegetation's species rules (Python only reads the maps and calls these): species_groups (after regional()) and what it calls: Eurasia's birches,
//! oaks, beeches, pines and spruces (the climate's and the maps' shares, the stands), North America's spruces and
//! birches, the Mediterranean's and the Mountains' rules, the biome rules (world_group: savannas, rainforests,
//! laurels, the south's beeches, eucalypts, maritime pines), the warm towns' palms, dead trees; and conifer_odds,
//! coast_palms, veteran_oaks and open_groups. No Python twin (PR #1545's review): ported from the numpy rules with the
//! same bits (group ids and floats); server/tests/test_species.py holds the outputs on a world grid, so a changed rule
//! changes them (bump vegetation.VERSION with it).
//!
//! The lookups into the maps stay in Python and come in as arrays: the koppen class, the ecoregion IDs (raw, and
//! Python's eco_med with the Mediterranean fringe), their biome and realm, the leaf type map's conifer share and the
//! evergreen broadleaves' share (both read on vegetation._on_grid's grid), the genus map's shares
//! (treegenus.shares, NaN where it has no say). Two lookups made on a subset of the trees go through
//! the callback `sea(lat, lon, deg) -> bool array`: vegetation._sea_within (the sea within the rings of deg): palm_factor's
//! reads it on the MAP_Q grid points (whatever the subset's size: one tree's group must not depend on its batch); the eucalypt plantations read it on their own trees.
//!
//! Inputs (Codex's slice B review, r1): every array is copied out of numpy (logical order: any strides, C or Fortran
//! order) and its borrow released before any Python runs (the callbacks could change an array under a held borrow:
//! numpy's release then panics inside extern "C", an abort); bool arrays are read as bytes, nonzero true (numpy's bool
//! storage can hold bytes Rust's bool cannot); the ecoregion ID lists are lists or tuples of at most MAX_ECO_IDS (no
//! allocation from a sequence's claimed length).
//!
//! Determinism (GitHub #1169): the powers are libm's (dm::libm), np.interp is numpy's algorithm (dm::interp1),
//! math.fsum is the exact sum (fsum below), and numpy's minimum / maximum / clip keep NaN as numpy does. Every
//! expression keeps the numpy rules' operation order: a fused or reassociated sum would change the bits.

use numpy::{Element, PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

use crate::dm::interp1;

// ---- vegetation.py's group ids (its GROUPS indices) ----
const DEC: u8 = 0;
const CON: u8 = 1;
const PINE_W: u8 = 4;
const PALM: u8 = 5;
const JUNIPER: u8 = 6;
const TROP: u8 = 10;
const MED: u8 = 11;
const EUC: u8 = 21;
const BIRCH: u8 = 26;
const OAK: u8 = 27;
const BEECH: u8 = 28;
const PINE_EU: u8 = 29;
const SPRUCE: u8 = 30;
const SNAG_BROAD: u8 = 31;
const SNAG_CON: u8 = 32;
const PALM_DRY: u8 = 33;
const DEC_OPEN: u8 = 43;
const BIRCH_OPEN: u8 = 45;
const BEECH_OPEN: u8 = 46;
const PINE_W_OPEN: u8 = 47;
const MED_OPEN: u8 = 48;
const TROP_OPEN: u8 = 49;
const CON_OPEN: u8 = 50;
const SPRUCE_OPEN: u8 = 51;
const PINE_EU_OPEN: u8 = 52;
const REDWOOD: u8 = 53;
const SAVANNA: u8 = 56;
const LAUREL: u8 = 57;
const PINE_MARITIME: u8 = 58;
const OAK_VETERAN: u8 = 60;
const OAK_WEST: u8 = 9;

// land cover (WorldCover's classes, vegetation.WC)
const WC_TREE: u8 = 10;
const WC_SHRUB: u8 = 20;
const WC_GRASS: u8 = 30;
const WC_BUILT: u8 = 50;
const WC_BARE: u8 = 60;
const WC_MANGROVE: u8 = 95;

// treegenus.py's columns
const T_LARIX: usize = 0;
const T_PICEA: usize = 1;
const T_PINUS: usize = 2;
const T_FAGUS: usize = 3;
const T_QUERCUS: usize = 4;
const T_OTHER_NEEDLE: usize = 5;
const T_OTHER_BROAD: usize = 6;

// the rules' constants (vegetation.py's notes name them)
const MAP_Q: f64 = 0.0025;
const EURASIA_BOX: [f64; 4] = [23.5, -25.0, 75.0, 180.0]; // south, west, north, east
const SPRUCE_LINE_M: f64 = 1100.0;
const SPRUCE_LINE_PER_DEG: f64 = 40.0;
const MOUNTAIN_FADE: (f64, f64) = (55.0, 60.0);
const MONTANE_M: f64 = 700.0;
const SPRUCE_RAMP_M: f64 = 300.0;
const SPRUCE_TAKES_BROAD: f64 = 0.7;
const BEECH_BELT_M: (f64, f64) = (800.0, 400.0);
const BEECH_UPHILL: f64 = 0.85;
const PINE_WOOD_SHARE: (f64, f64) = (0.5, 0.9);
const PINE_WOOD_BIRCH: f64 = 0.6;
const TREEGENUS_MIN: f64 = 0.01;
const SPRUCE_MOUNTAIN: f64 = 0.85;
const CONICAL_JAPAN: f64 = 0.7;
const CONICAL_CHINA: f64 = 0.5;
const CONICAL_CHINA_LAT: f64 = 32.0;
const ATLANTIC_SPRUCE: f64 = 0.6;
const ATLANTIC_SPRUCE_LAT: f64 = 50.0;
const ATLANTIC_SPRUCE_LON: f64 = 13.0;
const EAST_ASIA_LON: f64 = 100.0;
const SPRUCE_LON: (f64, f64) = (16.0, 21.0);
const SPRUCE_PLAIN_M: (f64, f64) = (120.0, 350.0);
const SPRUCE_PLAIN_LAT: f64 = 56.0;
const NA_SPRUCE_LAKES: f64 = 0.65;
const EAST_ASIA_BEECH: f64 = 0.35;
const NA_BEECH: f64 = 0.42;
const CONT_BEECH: f64 = 0.45;
const CONT_BEECH_LON: (f64, f64) = (20.0, 26.0);
const OTHER_SHARES: [f64; 3] = [0.03, 0.62, 0.35];
const JAPAN_SHARES: [f64; 3] = [0.15, 0.40, 0.45];
const BOREAL_LAT: f64 = 55.0;
const DRY_PALMS: [(i64, f64, f64, f64); 4] =
    [(8, 0.15, 0.0, 44.0), (4, 0.45, 0.15, 36.0), (6, 0.30, 0.03, 36.0), (14, 0.08, 0.0, 35.0)];
const PALM_COAST_DEG: f64 = 0.2;
const PALM_INLAND_DEG: f64 = 0.4;
const PALM_ELEV_M: (f64, f64) = (200.0, 450.0);
const PALM_INLAND_KEEP: f64 = 0.5;
const RAINFOREST_PALM_KEEP: f64 = 0.4;
const STEPPE_JUNIPER: f64 = 0.6;
const REDWOOD_MIN_M: f64 = 25.0;
const SAVANNA_LAT: f64 = 35.0;
const ECO_LAUREL_SHARE: f64 = 0.6;
const SOUTH_BEECH_LAT: f64 = -35.0;
const MARITIME_PINE_M: f64 = 1000.0;
const EUC_SHARE: f64 = 0.45;
const EUC_SEA_DEG: (f64, f64) = (0.8, 1.6);
const EUC_ELEV: (f64, f64) = (300.0, 700.0);
const SNAG_SHARE: f64 = 0.015;
const SNAG_H: (f64, f64) = (6.0, 18.0);
const CONIFER_TILT_H: f64 = 12.0;
const CONIFER_TILT: (f64, f64) = (0.5, 1.2);
const VETERAN_SHARE: f64 = 0.03;
const VETERAN_H: (f64, f64) = (11.0, 17.0);
const VETERAN_COVER: f64 = 0.6;
const VETERAN_LAT: (f64, f64) = (30.0, 62.0);
const COAST_PALM_M_LAT: f64 = 28.0;
const COAST_PALM_SHARE: f64 = 0.6;

// the knots (numpy's np.interp over these, in order)
const NORTH_CONIFER_FACTOR_LAT: [f64; 4] = [57.0, 60.0, 66.0, 69.0];
const NORTH_CONIFER_FACTOR_V: [f64; 4] = [1.0, 0.86, 0.86, 0.72];
const CONT_BIRCH_LON_X: [f64; 6] = [10.0, 20.0, 28.0, 40.0, 60.0, 90.0];
const CONT_BIRCH_LON_V: [f64; 6] = [0.10, 0.20, 0.45, 0.60, 0.60, 0.45];
const CONT_BIRCH_SOUTH_X: [f64; 4] = [40.0, 46.0, 50.0, 54.0];
const CONT_BIRCH_SOUTH_V: [f64; 4] = [0.1, 0.45, 0.85, 1.0];
const NORTH_BIRCH_X: [f64; 4] = [55.0, 58.0, 60.0, 62.0];
const NORTH_BIRCH_V: [f64; 4] = [0.30, 0.65, 0.85, 0.95];
const OCEANIC_BIRCH_X: [f64; 6] = [45.0, 50.0, 55.0, 60.0, 63.0, 66.0];
const OCEANIC_BIRCH_V: [f64; 6] = [0.05, 0.10, 0.20, 0.40, 0.75, 0.95];
const COLD_ARID_BIRCH_X: [f64; 3] = [40.0, 46.0, 52.0];
const COLD_ARID_BIRCH_V: [f64; 3] = [0.05, 0.15, 0.50];
const EAST_ASIA_BIRCH_X: [f64; 4] = [35.0, 40.0, 45.0, 50.0];
const EAST_ASIA_BIRCH_V: [f64; 4] = [0.05, 0.12, 0.30, 0.45];
const NA_BIRCH_X: [f64; 6] = [32.0, 38.0, 42.0, 46.0, 50.0, 54.0];
const NA_BIRCH_V: [f64; 6] = [0.02, 0.04, 0.10, 0.30, 0.60, 0.90];
const NA_SPRUCE_X: [f64; 4] = [38.0, 42.0, 45.0, 48.0];
const NA_SPRUCE_V: [f64; 4] = [0.25, 0.5, 0.8, 0.85];
const SPRUCE_LAT_X: [f64; 6] = [45.0, 50.0, 55.0, 60.0, 65.0, 70.0];
const SPRUCE_LAT_V: [f64; 6] = [0.08, 0.10, 0.28, 0.45, 0.35, 0.20];
const SPRUCE_CENTRAL_X: [f64; 7] = [45.0, 48.0, 52.0, 55.0, 60.0, 65.0, 70.0];
const SPRUCE_CENTRAL_V: [f64; 7] = [0.20, 0.45, 0.35, 0.35, 0.50, 0.40, 0.20];
const EUC_SOUTH_X: [f64; 2] = [38.5, 39.5];
const EUC_SOUTH_V: [f64; 2] = [0.3, 1.0];

// the eco ID sets that are fixed numbers (vegetation.py's ECO_* tuples)
const ECO_MED: [i64; 20] = [785, 787, 789, 790, 791, 792, 793, 794, 795, 796, 797, 798, 799, 803, 804, 805, 806, 596, 89, 90];
const ECO_LAUREL: [i64; 13] = [233, 236, 251, 268, 283, 643, 657, 659, 668, 670, 680, 681, 682];
const ECO_MARITIME_PINE: [i64; 2] = [648, 800];
const ECO_BROAD_SHARES: [i64; 2] = [648, 800]; // (the Cantabrian and northwest Iberian oak woods: their own shares)
const ECO_JUNIPER: [i64; 16] = [59, 652, 694, 695, 721, 723, 727, 730, 756, 757, 758, 792, 804, 814, 816, 834];
const ECO_NO_BEECH: [i64; 14] = [785, 787, 789, 790, 791, 792, 793, 796, 797, 798, 799, 803, 804, 805];

// the Koppen classes (vegetation.K_*)
const K_BOREAL: [i64; 8] = [19, 20, 23, 24, 27, 28, 29, 30];
const K_CONTINENTAL: [i64; 6] = [17, 18, 21, 22, 25, 26];
const K_OCEANIC: [i64; 4] = [12, 13, 15, 16];
const K_MED: [i64; 3] = [8, 9, 10];
const K_SUBTROPICAL: [i64; 2] = [11, 14];
const K_COLD_ARID: [i64; 2] = [5, 7];
const K_HOT_ARID: [i64; 2] = [4, 6];
const K_DRY_PALMS: [i64; 2] = [4, 6];
const K_TROPICS: [i64; 3] = [1, 2, 3];
const K_RAINFOREST: [i64; 2] = [1, 2];

// RESOLVE's biomes and realms (ecoregion.B_*, R_*)
const B_TROP_MOIST: i64 = 1;
const B_TROP_DRY: i64 = 2;
const B_TROP_CONIFER: i64 = 3;
const B_TEMP_BROAD: i64 = 4;
const B_TEMP_CONIFER: i64 = 5;
const B_TROP_GRASS: i64 = 7;
const B_TEMP_GRASS: i64 = 8;
const B_MONTANE_GRASS: i64 = 10;
const B_MEDITERRANEAN: i64 = 12;
const B_DESERT: i64 = 13;
const B_MANGROVE: i64 = 14;
const R_AUSTRALASIA: i64 = 3;
const R_NEOTROPIC: i64 = 6;

const BROAD_FROM: [u8; 4] = [DEC, OAK, BIRCH, BEECH];
const CONIFER_FROM: [u8; 3] = [CON, PINE_EU, SPRUCE];
const PALM_FROM: [u8; 5] = [DEC, BIRCH, OAK, BEECH, MED];
const COAST_PALM_FROM: [u8; 8] = [DEC, TROP, SAVANNA, LAUREL, MED, OAK, BEECH, BIRCH];
const EUC_FROM: [u8; 9] = [DEC, CON, MED, BIRCH, OAK, BEECH, PINE_EU, SPRUCE, PINE_MARITIME];
const SNAG_BROAD_FROM: [u8; 5] = [DEC, BIRCH, OAK, BEECH, OAK_WEST];
const SNAG_CONIFER_FROM: [u8; 4] = [CON, PINE_EU, SPRUCE, PINE_W];
const OPEN_FROM: [(u8, u8); 12] = [
    (DEC, DEC_OPEN), (OAK, DEC_OPEN), (BIRCH, BIRCH_OPEN), (BEECH, BEECH_OPEN), (PINE_W, PINE_W_OPEN),
    (MED, MED_OPEN), (TROP, TROP_OPEN), (CON, CON_OPEN), (SPRUCE, SPRUCE_OPEN), (PINE_EU, PINE_EU_OPEN),
    (SNAG_BROAD, DEC_OPEN), (SNAG_CON, CON_OPEN),
];

// ---- numpy's elementwise semantics ----

#[inline]
fn b2f(b: bool) -> f64 {
    if b { 1.0 } else { 0.0 }
}

/// np.clip(x, lo, hi): NaN stays NaN.
#[inline]
fn clip(x: f64, lo: f64, hi: f64) -> f64 {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

/// np.maximum / np.minimum: NaN wins.
#[inline]
fn npmax(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() { f64::NAN } else if a >= b { a } else { b }
}

#[inline]
fn npmin(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() { f64::NAN } else if a <= b { a } else { b }
}

/// np.fmax: the other argument where one is NaN.
#[inline]
fn fmax(a: f64, b: f64) -> f64 {
    if a.is_nan() {
        b
    } else if b.is_nan() {
        a
    } else if a >= b {
        a
    } else {
        b
    }
}

#[inline]
fn inl(v: i64, set: &[i64]) -> bool {
    set.contains(&v)
}

#[inline]
fn inu(v: u8, set: &[u8]) -> bool {
    set.contains(&v)
}

#[inline]
fn in_box(lat: f64, lon: f64, b: [f64; 4]) -> bool {
    lat >= b[0] && lat <= b[2] && lon >= b[1] && lon <= b[3]
}

#[inline]
fn north_america(lat: f64, lon: f64) -> bool {
    lat > 24.0 && lon > -170.0 && lon < -50.0
}

/// math.fsum: CPython's algorithm (Shewchuk's partials, the last rounding half-even): the exact sum, the same bits on
/// every CPU. Inputs are finite here (the clipped heights): the overflow case CPython raises on does not arise.
fn fsum(xs: &[f64]) -> f64 {
    let mut p: Vec<f64> = Vec::new();
    let mut special = 0.0f64;
    let mut inf_sum = 0.0f64;
    for &xsave in xs {
        let mut x = xsave;
        let n = p.len();
        let mut m = 0usize;
        for j in 0..n {
            let mut y = p[j];
            if x.abs() < y.abs() {
                std::mem::swap(&mut x, &mut y);
            }
            let hi = x + y;
            let yr = hi - x;
            let lo = y - yr;
            if lo != 0.0 {
                p[m] = lo;
                m += 1;
            }
            x = hi;
        }
        p.truncate(m);
        if x != 0.0 {
            if !x.is_finite() {
                if xsave.is_infinite() {
                    inf_sum += xsave;
                }
                special += xsave;
                p.clear();
            } else {
                p.push(x);
            }
        }
    }
    if special != 0.0 {
        return if inf_sum.is_nan() { f64::NAN } else { special };
    }
    let mut hi = 0.0f64;
    let mut n = p.len();
    if n > 0 {
        n -= 1;
        hi = p[n];
        let mut lo = 0.0f64;
        while n > 0 {
            let x = hi;
            n -= 1;
            let y = p[n];
            hi = x + y;
            let yr = hi - x;
            lo = y - yr;
            if lo != 0.0 {
                break;
            }
        }
        if n > 0 && ((lo < 0.0 && p[n - 1] < 0.0) || (lo > 0.0 && p[n - 1] > 0.0)) {
            let y = lo * 2.0;
            let x = hi + y;
            let yr = x - hi;
            if y == yr {
                hi = x;
            }
        }
    }
    hi
}

/// vegetation._on_grid's quantization: the MAP_Q grid point a coordinate rounds to (np.round: half to even).
#[inline]
fn quant(x: f64) -> f64 {
    (x / MAP_Q).round_ties_even() * MAP_Q
}

/// The point values of fn at the points, read at the MAP_Q grid points they round to whatever their number (F3 of
/// PR #1545's review: the PR read the points themselves under 64, so one tree's group depended on the batch size).
fn on_grid_points(lat: &[f64], lon: &[f64], f: &mut dyn FnMut(&[f64], &[f64]) -> PyResult<Vec<bool>>)
    -> PyResult<Vec<bool>> {
    let qa: Vec<f64> = lat.iter().map(|&v| quant(v)).collect();
    let qo: Vec<f64> = lon.iter().map(|&v| quant(v)).collect();
    f(&qa, &qo)
}

/// The conifer share on the leaf type map's grid and the coarse rule (vegetation._conifer_share, north=True).
struct Ctx<'a> {
    lat: &'a [f64],
    lon: &'a [f64],
    lcls: &'a [u8],
    has_elev: bool,
    ua: &'a [f64],
    ustand: Option<&'a [f64]>,
    eco: &'a [i64],
    bio: &'a [i64],
    realm: &'a [i64],
    cg: &'a [f64],
    evb: &'a [f64],
    sets: &'a [Vec<i64>],
}

/// The conifer share's factor in Europe's north (NORTH_CONIFER_FACTOR in north_ids' ecoregions), 1 elsewhere.
fn north_factor(lat: f64, eco_raw: i64, north_ids: &[i64]) -> f64 {
    if lat >= NORTH_CONIFER_FACTOR_LAT[0] && inl(eco_raw, north_ids) {
        interp1(lat, &NORTH_CONIFER_FACTOR_LAT, &NORTH_CONIFER_FACTOR_V)
    } else {
        1.0
    }
}

/// The coarse conifer share (a climate stand-in where the leaf type map has no forest).
fn coarse_conifer(lat: f64, lon: f64) -> f64 {
    let mut share = if lon < -100.0 { 0.7 } else { 0.2 };
    if lat.abs() > 45.0 {
        share = npmax(share, 0.6);
    }
    let alat = lat.abs();
    let mut other = if alat < 23.5 {
        0.02
    } else if alat < 35.0 {
        0.08
    } else if alat <= 45.0 {
        0.2
    } else {
        share
    };
    if lat > 30.0 && lat < 46.0 && lon > -10.0 && lon < 40.0 {
        other = 0.3;
    }
    if north_america(lat, lon) { share } else { other }
}

/// The share of conifers at a point: the leaf type map's (m, read on vegetation._on_grid's grid; NaN: no say), the
/// coarse rule where it has none and south of the tropics no less than it (the radiata plantations the map reads as
/// broadleaves), times the north factor when eco_raw and north_ids are given.
fn conifer_share_at(m: f64, lat: f64, lon: f64, north: Option<(i64, &[i64])>) -> f64 {
    let coarse = coarse_conifer(lat, lon);
    let mut m = m;
    if lat < -23.5 {
        m = fmax(m, coarse);
    }
    if m.is_nan() {
        m = coarse;
    }
    match north {
        Some((eco, ids)) => m * north_factor(lat, eco, ids),
        None => m,
    }
}

impl Ctx<'_> {
    /// conifer_share_at with the north factor (NORTH_CONIFER_ECO: sets[0]).
    fn conifer_share(&self, i: usize, eco_raw: i64) -> f64 {
        conifer_share_at(self.cg[i], self.lat[i], self.lon[i], Some((eco_raw, &self.sets[0])))
    }

    fn line(&self, i: usize) -> f64 {
        clip(SPRUCE_LINE_M + (50.0 - self.lat[i]) * SPRUCE_LINE_PER_DEG, 500.0, 1700.0)
    }
}

/// The continental climates' (birch, oak, beech) shares of the broadleaves (one tree; vegetation.py's notes, 35).
fn continental(lat: f64, lon: f64) -> [f64; 3] {
    let mut birch = interp1(lon, &CONT_BIRCH_LON_X, &CONT_BIRCH_LON_V) * interp1(lat, &CONT_BIRCH_SOUTH_X, &CONT_BIRCH_SOUTH_V);
    birch = npmax(birch, interp1(lat, &NORTH_BIRCH_X, &NORTH_BIRCH_V));
    let beech = CONT_BEECH * clip((CONT_BEECH_LON.1 - lon) / (CONT_BEECH_LON.1 - CONT_BEECH_LON.0), 0.0, 1.0);
    let rest = 1.0 - birch;
    [birch, rest * (1.0 - beech), rest * beech]
}

/// One tree outside the tropics (vegetation.py's notes, 36): the (birch, oak, beech) shares of its broadleaves.
#[allow(clippy::too_many_arguments)]
fn broad_share(lat: f64, lon: f64, k: i64, eco: i64, ea: bool, na: bool, montane: f64, conifer: f64,
               japan: bool) -> [f64; 3] {
    let mut sh = OTHER_SHARES;
    if ea {
        sh = continental(lat, lon);
    }
    let boreal = inl(k, &K_BOREAL) && lat >= BOREAL_LAT;
    let oceanic = inl(k, &K_OCEANIC);
    if ea {
        if oceanic {
            sh = [0.12, 0.48, 0.40];
        } else if inl(k, &K_MED) {
            sh = [0.05, 0.95, 0.0];
        } else if inl(k, &K_SUBTROPICAL) {
            sh = [0.05, 0.70, 0.25];
        } else if inl(k, &K_COLD_ARID) {
            sh = [0.30, 0.70, 0.0];
        }
    }
    if ea && oceanic {
        let ob = interp1(lat, &OCEANIC_BIRCH_X, &OCEANIC_BIRCH_V);
        sh = [ob, (1.0 - ob) * 0.5, (1.0 - ob) * 0.5];
    }
    if ea && inl(k, &K_COLD_ARID) {
        let cb = interp1(lat, &COLD_ARID_BIRCH_X, &COLD_ARID_BIRCH_V);
        sh = [cb, 1.0 - cb, 0.0];
    }
    if ea && lon >= EAST_ASIA_LON && !(inl(k, &K_MED) || inl(k, &K_COLD_ARID)) {
        let eb = interp1(lat, &EAST_ASIA_BIRCH_X, &EAST_ASIA_BIRCH_V);
        sh = [eb, (1.0 - eb) * (1.0 - EAST_ASIA_BEECH), (1.0 - eb) * EAST_ASIA_BEECH];
    }
    if ea && japan {
        sh = JAPAN_SHARES;
    }
    if na {
        let nb = interp1(lat, &NA_BIRCH_X, &NA_BIRCH_V);
        sh = [nb, (1.0 - nb) * (1.0 - NA_BEECH), (1.0 - nb) * NA_BEECH];
    }
    if boreal {
        sh = [1.0, 0.0, 0.0];
    }
    if inl(eco, &ECO_BROAD_SHARES) {
        sh = [0.25, 0.75, 0.0];
    }
    // the broadleaves of a pine or spruce forest: its birches, aspens and oaks, the beeches less
    let cold = inl(k, &K_BOREAL) || inl(k, &K_CONTINENTAL) || inl(k, &K_OCEANIC) || inl(k, &K_COLD_ARID);
    let f0 = clip((conifer - PINE_WOOD_SHARE.0) / (PINE_WOOD_SHARE.1 - PINE_WOOD_SHARE.0), 0.0, 1.0) * b2f(cold);
    let f = f0 * (1.0 - montane);
    let moved = sh[2] * f;
    sh[2] -= moved;
    sh[0] += moved * PINE_WOOD_BIRCH;
    sh[1] += moved * (1.0 - PINE_WOOD_BIRCH);
    // more beeches uphill
    let uphill = if boreal { 0.0 } else { montane };
    let s01 = sh[0] + sh[1];
    let gain = npmin(BEECH_UPHILL * uphill, s01);
    let rest = npmax(sh[0] + sh[1], 1e-9);
    sh[0] -= gain * sh[0] / rest;
    sh[1] -= gain * sh[1] / rest;
    sh[2] += gain;
    sh
}

/// The town palms' share factor (one tree of the candidates; vegetation.py's notes, 54).
fn palm_factor(is_dry: bool, coast: bool, part: bool, has_elev: bool, z: f64) -> f64 {
    let mut f = 1.0;
    if !is_dry {
        f = if coast { 1.0 } else if part { 0.75 } else { PALM_INLAND_KEEP };
    }
    if has_elev {
        let (lo, hi) = PALM_ELEV_M;
        f *= clip((hi - z) / (hi - lo), 0.0, 1.0);
    }
    f
}

/// The plantation share (one tree of the eucalypt ecoregions; vegetation.py's notes, 35).
fn eucalypt(lat: f64, z: f64, inland: f64) -> f64 {
    let south = interp1(lat, &EUC_SOUTH_X, &EUC_SOUTH_V);
    let up = clip((EUC_ELEV.1 - z) / (EUC_ELEV.1 - EUC_ELEV.0), 0.0, 1.0);
    EUC_SHARE * inland * south * up
}

/// The biome rules (one tree; vegetation.py's notes, 35). g is the tree's group on entry; returns the group.
fn world_group(c: &Ctx, i: usize, mut g: u8, eco: i64, bio: i64, realm: i64, z: f64, has_stand: bool) -> u8 {
    let (lat, lon, lcls) = (c.lat[i], c.lon[i], c.lcls[i]);
    let alat = lat.abs();
    let med = inl(eco, &ECO_MED);
    let laurel_eco = inl(eco, &ECO_LAUREL);
    let built = lcls == WC_BUILT;
    let hot = !laurel_eco
        && (inl(bio, &[B_TROP_MOIST, B_TROP_DRY, B_TROP_GRASS, B_MANGROVE])
            || (alat < 23.5
                && !inl(bio, &[B_TROP_CONIFER, B_TEMP_BROAD, B_TEMP_CONIFER, B_MONTANE_GRASS, B_MEDITERRANEAN,
                               B_DESERT, B_TEMP_GRASS])));
    let broad = inu(g, &BROAD_FROM) || (g == MED && !med);
    let desert = bio == B_DESERT && alat < SAVANNA_LAT && !med;
    let open_dry = inl(bio, &[B_TROP_DRY, B_DESERT]) && lcls != WC_TREE && alat < SAVANNA_LAT && !med;
    let acacia_from = inu(g, &BROAD_FROM) || g == TROP;
    let savanna = !built && lcls != WC_MANGROVE
        && (((acacia_from || broad) && ((bio == B_TROP_GRASS && hot) || open_dry)) || (acacia_from && desert));
    if savanna {
        g = SAVANNA;
    }
    if broad && !savanna && hot {
        g = TROP;
    }
    if inu(g, &CONIFER_FROM) && (hot || desert || bio == B_TROP_CONIFER || lat < -23.5) {
        g = PINE_W;
    }
    let australia = realm == R_AUSTRALASIA && lon > 110.0 && lon < 155.0;
    if has_stand {
        let cand = inu(g, &BROAD_FROM) && !hot && !med && !australia && alat < 45.0;
        if cand {
            let laurel_share = if laurel_eco { ECO_LAUREL_SHARE } else { 0.0 };
            let share = npmax(c.evb[i], laurel_share);
            if c.ustand.map(|u| u[i]).unwrap_or(f64::NAN) < share {
                g = LAUREL;
            }
        }
    }
    let south = lat < SOUTH_BEECH_LAT
        && (realm == R_NEOTROPIC || (realm == R_AUSTRALASIA && (lon > 160.0 || lat < -39.5)));
    if south && inu(g, &BROAD_FROM) {
        g = BEECH;
    }
    if australia && !built && !south && inu(g, &BROAD_FROM) {
        g = EUC;
    }
    if inu(g, &CONIFER_FROM) && (med || inl(eco, &ECO_MARITIME_PINE)) && z < MARITIME_PINE_M {
        g = PINE_MARITIME;
    }
    g
}

// ---- the inputs, owned (see the module's notes) ----

/// The most IDs one ecoregion set may hold (RESOLVE 2017 has 847 ecoregions; north_ids and eco_sets' lists).
const MAX_ECO_IDS: usize = 4096;

/// An array's values copied out in logical order (any strides; the borrow released on return, before the caller runs
/// any Python). Not for bool (own_bool: numpy's bool bytes need not be valid Rust bools).
fn own<T: Element + Copy>(a: &Bound<'_, PyArray1<T>>) -> PyResult<Vec<T>> {
    let r = a.try_readonly().map_err(|e| PyValueError::new_err(format!("species: {e}")))?;
    let v: Vec<T> = r.as_array().iter().copied().collect();
    Ok(v)
}

/// A bool array's values: numpy casts its bytes to uint8 (no Rust bool made of them), nonzero is true (as numpy reads
/// them).
fn own_bool(a: &Bound<'_, PyArray1<bool>>) -> PyResult<Vec<bool>> {
    let bytes = a.cast_array::<u8>(false)?;
    Ok(own(&bytes)?.into_iter().map(|b| b != 0).collect())
}

/// A 2-D array's values in logical (row-major) order whatever its memory order (a Fortran-order (n, 7) array's rows
/// were misread by i * 7 on its memory), and its shape.
fn own2(a: &Bound<'_, PyArray2<f64>>) -> PyResult<(Vec<f64>, Vec<usize>)> {
    let shape = a.shape().to_vec();
    let r = a.try_readonly().map_err(|e| PyValueError::new_err(format!("species: {e}")))?;
    let v: Vec<f64> = r.as_array().iter().copied().collect();
    Ok((v, shape))
}

/// The items of a list or tuple of at most max items (by index: the container's own items; never a sequence's claimed
/// length: a 48-byte object can claim 2**57 items and PyO3's Vec extraction reserves them first).
fn bounded_items<'py>(obj: &Bound<'py, PyAny>, max: usize, what: &str) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let too_long = |len: usize| PyValueError::new_err(format!("{what}: {len} items, at most {max}"));
    if let Ok(l) = obj.cast::<PyList>() {
        let len = l.len();
        if len > max {
            return Err(too_long(len));
        }
        (0..len).map(|i| l.get_item(i)).collect()
    } else if let Ok(t) = obj.cast::<PyTuple>() {
        let len = t.len();
        if len > max {
            return Err(too_long(len));
        }
        (0..len).map(|i| t.get_item(i)).collect()
    } else {
        Err(PyTypeError::new_err(format!("{what}: a list or tuple")))
    }
}

/// An ecoregion ID list (a list or tuple of ints, at most MAX_ECO_IDS).
fn id_list(obj: &Bound<'_, PyAny>, what: &str) -> PyResult<Vec<i64>> {
    bounded_items(obj, MAX_ECO_IDS, what)?.iter().map(|v| v.extract::<i64>()).collect()
}

/// species_groups' sea callback: the sea within the rings of deg (vegetation._sea_within), per point.
fn call_sea(sea: &Bound<'_, PyAny>, py: Python<'_>, lat: &[f64], lon: &[f64], deg: f64) -> PyResult<Vec<bool>> {
    let la = PyArray1::from_vec(py, lat.to_vec());
    let lo = PyArray1::from_vec(py, lon.to_vec());
    let r = sea.call1((la, lo, deg))?;
    let s = own_bool(r.cast::<PyArray1<bool>>()?)?;
    if s.len() != lat.len() {
        return Err(PyValueError::new_err("species_groups: the sea callback returned a wrong length"));
    }
    Ok(s)
}

/// The groups of the trees (the arrays of vegetation.species_groups; see the module's notes for the lookups).
#[pyfunction]
#[pyo3(signature = (group, height, lat, lon, lcls, koppen, elev, has_elev, u_broad, u_conifer, u_snag, u_palm,
                    u_alt, u_stand, eco_raw, eco, bio, realm, conifer_grid, treegenus, evergreen, eco_sets, sea))]
#[allow(clippy::too_many_arguments)]
fn species_groups<'py>(py: Python<'py>, group: Bound<'py, PyArray1<u8>>, height: Bound<'py, PyArray1<f64>>,
                       lat: Bound<'py, PyArray1<f64>>, lon: Bound<'py, PyArray1<f64>>,
                       lcls: Bound<'py, PyArray1<u8>>, koppen: Bound<'py, PyArray1<i64>>,
                       elev: Bound<'py, PyArray1<f64>>, has_elev: bool,
                       u_broad: Bound<'py, PyArray1<f64>>, u_conifer: Bound<'py, PyArray1<f64>>,
                       u_snag: Bound<'py, PyArray1<f64>>, u_palm: Bound<'py, PyArray1<f64>>,
                       u_alt: Bound<'py, PyArray1<f64>>, u_stand: Option<Bound<'py, PyArray1<f64>>>,
                       eco_raw: Bound<'py, PyArray1<i64>>, eco: Bound<'py, PyArray1<i64>>,
                       bio: Bound<'py, PyArray1<i64>>, realm: Bound<'py, PyArray1<i64>>,
                       conifer_grid: Bound<'py, PyArray1<f64>>, treegenus: Bound<'py, PyArray2<f64>>,
                       evergreen: Bound<'py, PyArray1<f64>>, eco_sets: Bound<'py, PyAny>,
                       sea: Bound<'py, PyAny>)
                       -> PyResult<Bound<'py, PyArray1<u8>>> {
    // (every input owned before the sea callback runs: the module's notes)
    let g0 = own(&group)?;
    let n = g0.len();
    let check = |len: usize| -> PyResult<()> {
        if len != n {
            return Err(PyValueError::new_err("species_groups: the arrays differ in length"));
        }
        Ok(())
    };
    let h = own(&height)?;
    let la = own(&lat)?;
    let lo = own(&lon)?;
    let lc = own(&lcls)?;
    let k = own(&koppen)?;
    let z_in = own(&elev)?;
    let ub = own(&u_broad)?;
    let uc = own(&u_conifer)?;
    let us = own(&u_snag)?;
    let up = own(&u_palm)?;
    let ua = own(&u_alt)?;
    let ustand_v = match &u_stand {
        Some(a) => Some(own(a)?),
        None => None,
    };
    let ustand = ustand_v.as_deref();
    let eco_r = own(&eco_raw)?;
    let ec = own(&eco)?;
    let bi = own(&bio)?;
    let re = own(&realm)?;
    let cg = own(&conifer_grid)?;
    let (tg, tg_shape) = own2(&treegenus)?;
    let evb = own(&evergreen)?;
    for len in [h.len(), la.len(), lo.len(), lc.len(), k.len(), z_in.len(), ub.len(), uc.len(), us.len(),
                up.len(), ua.len(), eco_r.len(), ec.len(), bi.len(), re.len(), cg.len(), evb.len()] {
        check(len)?;
    }
    if !genus_shape_ok(&tg_shape, n) {
        return Err(PyValueError::new_err("species_groups: treegenus is not (n, 7)"));
    }
    if let Some(s) = ustand {
        check(s.len())?;
    }
    let eco_sets: Vec<Vec<i64>> = {
        let sets = bounded_items(&eco_sets, 4, "species_groups: eco_sets")?;
        if sets.len() != 4 {
            return Err(PyValueError::new_err("species_groups: eco_sets needs four ID lists"));
        }
        sets.iter().map(|s| id_list(s, "species_groups: an eco_sets list")).collect::<PyResult<_>>()?
    };
    let zeros;
    let z: &[f64] = if has_elev {
        &z_in
    } else {
        zeros = vec![0.0f64; n];
        &zeros
    };
    let c = Ctx {
        lat: &la, lon: &lo, lcls: &lc, has_elev, ua: &ua, ustand, eco: &ec, bio: &bi, realm: &re, cg: &cg, evb: &evb,
        sets: &eco_sets,
    };
    // ---- pass 1: Eurasia's and North America's species, the broadleaves, the rainforests, the sparse palms
    let mut g: Vec<u8> = g0.to_vec();
    let mut ea_v = vec![false; n];
    let mut na_v = vec![false; n];
    for i in 0..n {
        let (lat_i, lon_i) = (la[i], lo[i]);
        let ea = in_box(lat_i, lon_i, EURASIA_BOX);
        let na = north_america(lat_i, lon_i);
        ea_v[i] = ea;
        na_v[i] = na;
        let kk = k[i];
        let line = c.line(i);
        let fade0 = clip((MOUNTAIN_FADE.1 - lat_i) / (MOUNTAIN_FADE.1 - MOUNTAIN_FADE.0), 0.0, 1.0);
        let dry = inl(kk, &K_COLD_ARID) || inl(kk, &K_HOT_ARID);
        let kmed = inl(kk, &K_MED);
        let beech_fade = fade0 * b2f(!(dry || (kmed && inl(ec[i], &ECO_NO_BEECH))));
        let fade = fade0 * b2f(!(dry || kmed));
        let montane = clip((z[i] - (line - MONTANE_M)) / MONTANE_M, 0.0, 1.0) * fade;
        let upper = clip((z[i] - line) / SPRUCE_RAMP_M, 0.0, 1.0) * fade;
        let mut gi = g[i];
        // the upper montane belt's broadleaves: most of them spruces
        if ea && gi == DEC && c.ua[i] < SPRUCE_TAKES_BROAD * upper {
            gi = CON;
        }
        // Europe's conifers: the pines against the spruces (the genus map's share, the climate's otherwise)
        if ea && gi == CON {
            let east = interp1(lat_i, &SPRUCE_LAT_X, &SPRUCE_LAT_V);
            let west = interp1(lat_i, &SPRUCE_CENTRAL_X, &SPRUCE_CENTRAL_V);
            let t = clip((lo[i] - SPRUCE_LON.0) / (SPRUCE_LON.1 - SPRUCE_LON.0), 0.0, 1.0);
            let upland = if lat_i >= SPRUCE_PLAIN_LAT {
                1.0
            } else {
                clip((z[i] - SPRUCE_PLAIN_M.0) / (SPRUCE_PLAIN_M.1 - SPRUCE_PLAIN_M.0), 0.0, 1.0)
            };
            let mut base = east + (west - east) * (1.0 - t) * upland;
            let japan = inl(c.eco[i], &c.sets[1]);
            if japan {
                base = npmax(base, CONICAL_JAPAN);
            }
            let atl = inl(kk, &K_OCEANIC) && lat_i > ATLANTIC_SPRUCE_LAT && lo[i] < ATLANTIC_SPRUCE_LON;
            if atl {
                base = npmax(base, ATLANTIC_SPRUCE);
            }
            if lo[i] >= EAST_ASIA_LON && lat_i < CONICAL_CHINA_LAT && !japan {
                base = npmax(base, CONICAL_CHINA);
            }
            let mut p = base + (SPRUCE_MOUNTAIN - base) * clip(2.0 * montane, 0.0, 1.0);
            let t_row = &tg[i * 7..i * 7 + 7];
            let needle = ((t_row[T_LARIX] + t_row[T_PICEA]) + t_row[T_PINUS]) + t_row[T_OTHER_NEEDLE];
            let p_tg = ((t_row[T_LARIX] + t_row[T_PICEA]) + t_row[T_OTHER_NEEDLE]) / needle;
            if !p_tg.is_nan() && needle > TREEGENUS_MIN {
                p = p_tg;
            }
            gi = if uc[i] < p { SPRUCE } else { PINE_EU };
        }
        // North America's remaining conifers (the spruces' and the pines' shares by latitude)
        if na && gi == CON {
            let mut p = interp1(lat_i, &NA_SPRUCE_X, &NA_SPRUCE_V);
            if inl(c.eco[i], &c.sets[2]) {
                p = npmin(p, NA_SPRUCE_LAKES);
            }
            gi = if uc[i] < p { SPRUCE } else { PINE_EU };
        }
        // Italy's broadleaves in the hot deserts and steppes
        if ea && gi == DEC && inl(kk, &K_HOT_ARID) {
            gi = MED;
        }
        // the broadleaves outside the tropics: birch, oak or beech by the climate, more beeches uphill
        if gi == DEC && lat_i.abs() >= 23.5 {
            let beech_up = clip((z[i] - (line - BEECH_BELT_M.0)) / (BEECH_BELT_M.0 - BEECH_BELT_M.1), 0.0, 1.0)
                * beech_fade;
            let conifer = c.conifer_share(i, eco_r[i]);
            let mut sh = broad_share(lat_i, lon_i, kk, c.eco[i], ea, na, beech_up, conifer,
                                     inl(c.eco[i], &c.sets[1]));
            let t_row = &tg[i * 7..i * 7 + 7];
            let broad = (t_row[T_FAGUS] + t_row[T_QUERCUS]) + t_row[T_OTHER_BROAD];
            let ok = !broad.is_nan() && broad > TREEGENUS_MIN;
            if ok {
                let f = t_row[T_FAGUS] / broad;
                let q = t_row[T_QUERCUS] / broad;
                let o = t_row[T_OTHER_BROAD] / broad;
                let denom = npmax((sh[0] + sh[1]) + sh[2], 1e-9);
                let r = [sh[0] / denom, sh[1] / denom, sh[2] / denom];
                sh = [o * r[0], q + o * r[1], f + o * r[2]];
            }
            let u = ub[i];
            gi = if u < sh[0] { BIRCH } else if u < sh[0] + sh[1] { OAK } else { BEECH };
        }
        // the rainforests: no temperate broadleaves, fewer palms in the forest
        let rain = inl(kk, &K_RAINFOREST) && lat_i.abs() < 23.5;
        if rain && gi == DEC {
            gi = TROP;
        }
        // a mangrove's trees (WorldCover 95, any climate) tropical broadleaves
        if lc[i] == WC_MANGROVE && inu(gi, &[DEC, MED, PALM, OAK, BIRCH, BEECH]) {
            gi = TROP;
        }
        if rain && gi == PALM && lc[i] != WC_BUILT && up[i] >= RAINFOREST_PALM_KEEP {
            gi = TROP;
        }
        g[i] = gi;
    }

    // ---- the warm towns' palms: the candidates (on pass 1's groups); their sea flags on _on_grid's grid
    let mut cand = vec![false; n];
    let mut ci_idx: Vec<usize> = Vec::new();
    for i in 0..n {
        let cd = !na_v[i] && la[i].abs() >= 23.5 && inu(g[i], &PALM_FROM);
        cand[i] = cd;
        if cd && inl(k[i], &[8, 4, 6, 14]) {
            ci_idx.push(i);
        }
    }
    let mut fit = vec![0.0f64; n];
    if !ci_idx.is_empty() {
        let rest_idx: Vec<usize> = ci_idx.iter().copied().filter(|&i| !inl(k[i], &K_DRY_PALMS)).collect();
        let mut coast = vec![false; n];
        let mut part = vec![false; n];
        if !rest_idx.is_empty() {
            let rl: Vec<f64> = rest_idx.iter().map(|&i| la[i]).collect();
            let ro: Vec<f64> = rest_idx.iter().map(|&i| lo[i]).collect();
            let mut f_c = |a: &[f64], b: &[f64]| call_sea(&sea, py, a, b, PALM_COAST_DEG);
            let cz = on_grid_points(&rl, &ro, &mut f_c)?;
            let mut f_p = |a: &[f64], b: &[f64]| call_sea(&sea, py, a, b, PALM_INLAND_DEG);
            let pz = on_grid_points(&rl, &ro, &mut f_p)?;
            for (j, &i) in rest_idx.iter().enumerate() {
                coast[i] = cz[j];
                part[i] = pz[j];
            }
        }
        for &i in &ci_idx {
            fit[i] = palm_factor(inl(k[i], &K_DRY_PALMS), coast[i], part[i], c.has_elev, z[i]);
        }
    }

    // ---- pass 2: the dry palms, the juniper steppes, the redwoods, the biomes
    let mut eucand = vec![false; n];
    for i in 0..n {
        let mut gi = g[i];
        if cand[i] {
            let built = lc[i] == WC_BUILT;
            for &(kk, p_town, p_out, lat_max) in DRY_PALMS.iter() {
                if k[i] == kk && la[i].abs() < lat_max
                    && up[i] < (if built { p_town } else { p_out }) * fit[i] {
                    gi = PALM_DRY;
                }
            }
        }
        if gi == PALM && !inl(k[i], &K_TROPICS) {
            gi = PALM_DRY;
        }
        // the Old World's juniper woodlands' open country
        let steppe = inl(c.eco[i], &ECO_JUNIPER) && inu(lc[i], &[WC_SHRUB, WC_GRASS, WC_BARE]) && h[i] < 9.0;
        if steppe && inu(gi, &[DEC, OAK, BIRCH, CON, PINE_EU, SPRUCE]) && up[i] < STEPPE_JUNIPER {
            gi = JUNIPER;
        }
        // the coast redwoods in their fog belt
        let (lat_i, lon_i) = (la[i], lo[i]);
        let redwood = lat_i > 35.8 && lat_i < 42.3 && lon_i < -122.0 - 0.45 * (lat_i - 37.0) && lon_i > -125.0;
        if gi == PINE_W && redwood && h[i] >= REDWOOD_MIN_M {
            gi = REDWOOD;
        }
        let eco_i = c.eco[i];
        gi = world_group(&c, i, gi, eco_i, c.bio[i], c.realm[i], z[i], ustand.is_some());
        g[i] = gi;
        if ustand.is_some() {
            let wood = lc[i] == WC_TREE && inu(gi, &EUC_FROM) && (inl(k[i], &K_MED) || inl(k[i], &K_OCEANIC));
            if wood && inl(eco_r[i], &c.sets[3]) {
                eucand[i] = true;
            }
        }
    }

    // the eucalypts' sea flags: pointwise on their candidates
    let mut sea8 = vec![false; n];
    let mut sea16 = vec![false; n];
    if eucand.iter().any(|&b| b) {
        let idx: Vec<usize> = (0..n).filter(|&i| eucand[i]).collect();
        let el: Vec<f64> = idx.iter().map(|&i| la[i]).collect();
        let eo: Vec<f64> = idx.iter().map(|&i| lo[i]).collect();
        let s8 = call_sea(&sea, py, &el, &eo, EUC_SEA_DEG.0)?;
        let s16 = call_sea(&sea, py, &el, &eo, EUC_SEA_DEG.1)?;
        for (j, &i) in idx.iter().enumerate() {
            sea8[i] = s8[j];
            sea16[i] = s16[j];
        }
    }

    // ---- pass 3: the eucalypt plantations, the dead trees
    for i in 0..n {
        let mut gi = g[i];
        if let Some(us_stand) = ustand {
            let wood = lc[i] == WC_TREE && inu(gi, &EUC_FROM) && (inl(k[i], &K_MED) || inl(k[i], &K_OCEANIC));
            if wood {
                let share = if eucand[i] {
                    let inland = if sea8[i] { 1.0 } else if sea16[i] { 0.5 } else { 0.0 };
                    eucalypt(la[i], z[i], inland)
                } else {
                    0.0
                };
                if us_stand[i] < share {
                    gi = EUC;
                }
            }
        }
        let forest = lc[i] == WC_TREE && la[i].abs() >= 23.5 && h[i] >= SNAG_H.0 && h[i] <= SNAG_H.1;
        if forest && us[i] < SNAG_SHARE {
            if inu(gi, &SNAG_BROAD_FROM) {
                gi = SNAG_BROAD;
            } else if inu(gi, &SNAG_CONIFER_FROM) {
                gi = SNAG_CON;
            }
        }
        g[i] = gi;
    }
    Ok(PyArray1::from_vec(py, g))
}

/// vegetation.conifer_odds: the chance of a conifer per tree (the mean weight kept to the share). The mean is the
/// batch's: the batch must be one cell's whole top list (its only caller, slice D; asserted in that caller's test), so
/// unlike the other kernels a tree's odds depend on the trees with it (the take-plan's accepted exception; Codex slice B
/// r1: alone 0.5, among 9,999 trees 12 m tall 0.293).
#[pyfunction]
#[pyo3(signature = (share, height, is_tree=None))]
fn conifer_odds<'py>(py: Python<'py>, share: Bound<'py, PyArray1<f64>>, height: Bound<'py, PyArray1<f64>>,
                     is_tree: Option<Bound<'py, PyArray1<bool>>>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let s = own(&share)?;
    let hgt = own(&height)?;
    if s.len() != hgt.len() {
        return Err(PyValueError::new_err("conifer_odds: the arrays differ in length"));
    }
    let w: Vec<f64> = hgt.iter().map(|&v| clip(v / CONIFER_TILT_H, CONIFER_TILT.0, CONIFER_TILT.1)).collect();
    let wt: Vec<f64> = match &is_tree {
        None => w.clone(),
        Some(t) => {
            let t = own_bool(t)?;
            if t.len() != w.len() {
                return Err(PyValueError::new_err("conifer_odds: is_tree differs in length"));
            }
            w.iter().zip(&t).filter(|(_, &b)| b).map(|(&v, _)| v).collect()
        }
    };
    let mean = if wt.is_empty() { 1.0 } else { fsum(&wt) / wt.len() as f64 };
    let out: Vec<f64> = s
        .iter()
        .zip(&w)
        .map(|(&sh, &wi)| {
            let share = clip(sh, 0.0, 1.0);
            let a = wi / mean;
            1.0 - libm::pow(1.0 - share, a)
        })
        .collect();
    Ok(PyArray1::from_vec(py, out))
}

/// vegetation.veteran_oaks: the forest's oaks and broadleaves VETERAN_H tall where the canopy is loose.
#[pyfunction]
fn veteran_oaks<'py>(py: Python<'py>, group: Bound<'py, PyArray1<u8>>, height: Bound<'py, PyArray1<f64>>,
                     lat: Bound<'py, PyArray1<f64>>, lcls: Bound<'py, PyArray1<u8>>,
                     cover: Bound<'py, PyArray1<f64>>, u: Bound<'py, PyArray1<f64>>)
                     -> PyResult<Bound<'py, PyArray1<u8>>> {
    let g0 = own(&group)?;
    let (h, la, lc, cv, uu) = (own(&height)?, own(&lat)?, own(&lcls)?, own(&cover)?, own(&u)?);
    let n = g0.len();
    if [h.len(), la.len(), lc.len(), cv.len(), uu.len()].iter().any(|&l| l != n) {
        return Err(PyValueError::new_err("veteran_oaks: the arrays differ in length"));
    }
    let mut g = g0.to_vec();
    for i in 0..n {
        let a = la[i].abs();
        if inu(g[i], &[OAK, DEC]) && lc[i] == WC_TREE && h[i] >= VETERAN_H.0 && h[i] <= VETERAN_H.1
            && a >= VETERAN_LAT.0 && a <= VETERAN_LAT.1 && cv[i] < VETERAN_COVER && uu[i] < VETERAN_SHARE {
            g[i] = OAK_VETERAN;
        }
    }
    Ok(PyArray1::from_vec(py, g))
}

/// vegetation.open_groups: the trees in the open in their _open twins.
#[pyfunction]
fn open_groups<'py>(py: Python<'py>, group: Bound<'py, PyArray1<u8>>, open_: Bound<'py, PyArray1<bool>>)
                    -> PyResult<Bound<'py, PyArray1<u8>>> {
    let g0 = own(&group)?;
    let o = own_bool(&open_)?;
    if o.len() != g0.len() {
        return Err(PyValueError::new_err("open_groups: the arrays differ in length"));
    }
    let mut g = g0;
    for i in 0..g.len() {
        if o[i] {
            if let Some(&(_, b)) = OPEN_FROM.iter().find(|(a, _)| *a == g[i]) {
                g[i] = b;
            }
        }
    }
    Ok(PyArray1::from_vec(py, g))
}

/// vegetation.coast_palms: the shore's broadleaves in the tropics' climates palms at COAST_PALM_SHARE. koppen: the
/// Koppen class of the points (a callback: climate.koppen_many, read on the candidates only).
#[pyfunction]
fn coast_palms<'py>(py: Python<'py>, group: Bound<'py, PyArray1<u8>>, lat: Bound<'py, PyArray1<f64>>,
                    lon: Bound<'py, PyArray1<f64>>, lcls: Bound<'py, PyArray1<u8>>,
                    coast: Bound<'py, PyArray1<bool>>, u: Bound<'py, PyArray1<f64>>,
                    koppen: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyArray1<u8>>> {
    // (every input owned before the koppen callback runs: the module's notes)
    let g0 = own(&group)?;
    let (la, lo, lc, cs, uu) = (own(&lat)?, own(&lon)?, own(&lcls)?, own_bool(&coast)?, own(&u)?);
    let n = g0.len();
    if [la.len(), lo.len(), lc.len(), cs.len(), uu.len()].iter().any(|&l| l != n) {
        return Err(PyValueError::new_err("coast_palms: the arrays differ in length"));
    }
    let mut g = g0.to_vec();
    let cand: Vec<usize> = (0..n)
        .filter(|&i| cs[i] && inu(g0[i], &COAST_PALM_FROM) && lc[i] != WC_MANGROVE && lc[i] != WC_BUILT
            && la[i].abs() < COAST_PALM_M_LAT)
        .collect();
    if !cand.is_empty() {
        let cl: Vec<f64> = cand.iter().map(|&i| la[i]).collect();
        let co: Vec<f64> = cand.iter().map(|&i| lo[i]).collect();
        let r = koppen.call1((PyArray1::from_vec(py, cl), PyArray1::from_vec(py, co)))?;
        let kv = own(r.cast::<PyArray1<i64>>()?)?;
        palms_by_koppen(&mut g, &cand, &kv, &uu).map_err(PyValueError::new_err)?;
    }
    Ok(PyArray1::from_vec(py, g))
}

/// species_groups' genus map input: (n, 7) rows of treegenus.py's columns.
fn genus_shape_ok(shape: &[usize], n: usize) -> bool {
    shape == [n, 7]     // (per axis: a (7, n) array has 7n items too, its rows misread)
}

/// coast_palms' last step: the candidates (cand, indices into g) whose Koppen class (kv, the callback's reply, one per
/// candidate) is the tropics' become palms at COAST_PALM_SHARE (uu: the hashed [0, 1) per tree).
fn palms_by_koppen(g: &mut [u8], cand: &[usize], kv: &[i64], uu: &[f64]) -> Result<(), String> {
    if kv.len() != cand.len() {
        return Err(format!("coast_palms: the koppen callback returned {} classes for {} points", kv.len(), cand.len()));
    }
    for (j, &i) in cand.iter().enumerate() {
        if inl(kv[j], &K_TROPICS) && uu[i] < COAST_PALM_SHARE {
            g[i] = PALM;
        }
    }
    Ok(())
}

/// vegetation._conifer_share: the conifer share per point (conifer_share_at). m: the leaf type map's share on
/// _on_grid's grid (NaN: no say); eco_raw: the raw ecoregion IDs for the north factor (None: without it, the maps'
/// own share); north_ids: NORTH_CONIFER_ECO's IDs.
#[pyfunction]
#[pyo3(signature = (m, lat, lon, eco_raw, north_ids))]
fn conifer_share<'py>(py: Python<'py>, m: Bound<'py, PyArray1<f64>>, lat: Bound<'py, PyArray1<f64>>,
                      lon: Bound<'py, PyArray1<f64>>, eco_raw: Option<Bound<'py, PyArray1<i64>>>,
                      north_ids: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (m, la, lo) = (own(&m)?, own(&lat)?, own(&lon)?);
    let north_ids = id_list(&north_ids, "conifer_share: north_ids")?;
    if la.len() != m.len() || lo.len() != m.len() {
        return Err(PyValueError::new_err("conifer_share: m, lat and lon differ in length"));
    }
    let eco = match &eco_raw {
        Some(a) => {
            let s = own(a)?;
            if s.len() != m.len() {
                return Err(PyValueError::new_err("conifer_share: eco_raw's length"));
            }
            Some(s)
        }
        None => None,
    };
    let eco = eco.as_deref();
    let out: Vec<f64> = (0..m.len())
        .map(|i| conifer_share_at(m[i], la[i], lo[i], eco.map(|e| (e[i], north_ids.as_slice()))))
        .collect();
    Ok(PyArray1::from_vec(py, out))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SPECIES_ABI", 1)?;   // (fast.SPECIES_ABI: these kernels' interface by name; 702 alone cannot say it)
    m.add_function(wrap_pyfunction!(conifer_share, m)?)?;
    m.add_function(wrap_pyfunction!(species_groups, m)?)?;
    m.add_function(wrap_pyfunction!(conifer_odds, m)?)?;
    m.add_function(wrap_pyfunction!(veteran_oaks, m)?)?;
    m.add_function(wrap_pyfunction!(open_groups, m)?)?;
    m.add_function(wrap_pyfunction!(coast_palms, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// on_grid_points' reads for n copies of one point: the values and the points the map was read at.
    fn reads(n: usize, lat: f64, lon: f64) -> (Vec<bool>, Vec<(f64, f64)>) {
        let mut seen: Vec<(f64, f64)> = Vec::new();
        let got = {
            // (a map that differs inside one MAP_Q cell: the raw point says false, the grid point true)
            let mut f = |a: &[f64], b: &[f64]| -> PyResult<Vec<bool>> {
                seen.extend(a.iter().copied().zip(b.iter().copied()));
                Ok(a.iter().map(|&v| v > 36.4145).collect())
            };
            on_grid_points(&vec![lat; n], &vec![lon; n], &mut f).unwrap()
        };
        (got, seen)
    }

    #[test]
    fn species_on_grid_reads_the_grid_point_whatever_the_batch_size() {
        // (F3, Codex on PR #1545: under 64 points the raw points were read, at 64 or more the grid's: one tree's
        // group depended on how many trees came with it; 36.414 N 4.626 E)
        let (lat, lon) = (36.4141, 4.6262);
        let q = (quant(lat), quant(lon));
        for n in [1usize, 7, 63, 64, 65] {
            let (got, seen) = reads(n, lat, lon);
            assert_eq!(got, vec![true; n], "n = {n}");
            assert!(seen.iter().all(|&p| p == q), "n = {n}: read off the grid {:?}", seen[0]);
        }
    }

    #[test]
    fn species_genus_shape_checked_per_axis() {
        assert!(genus_shape_ok(&[14, 7], 14));
        assert!(genus_shape_ok(&[0, 7], 0));
        assert!(!genus_shape_ok(&[7, 14], 14), "(7, n): the same count, rows misread");
        assert!(!genus_shape_ok(&[98, 1], 14));
        assert!(!genus_shape_ok(&[14, 6], 14));
    }

    #[test]
    fn species_short_or_long_koppen_reply_is_an_error_not_a_panic() {
        for kv in [vec![1i64, 1], vec![1i64, 1, 1, 1], vec![]] {
            let mut g = vec![DEC; 3];
            let r = palms_by_koppen(&mut g, &[0, 1, 2], &kv, &[0.0; 3]);
            assert!(r.is_err(), "reply of {}", kv.len());
            assert_eq!(g, vec![DEC; 3], "changed before the check");
        }
        let mut g = vec![DEC; 3];
        palms_by_koppen(&mut g, &[0, 2], &[1, 7], &[0.0; 3]).unwrap();
        assert_eq!(g, vec![PALM, DEC, DEC]);
    }
}
