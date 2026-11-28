//! Local road state, phase L1 (~/bnge-tests/localweather/LOCAL_ROAD_STATE_DESIGN.md; server/roadstate.py,
//! BNE_ROAD_STATE=local with winter's roads on): the road state per 256 m road geotile instead of one state for the
//! scene, so a pass is white above the snowline and bare below it in one view, and a change rolls through the area.
//!
//! A tile's state comes from its state key (forcing cell, 25 m elevation band, aspect class, built-up flag): the W1
//! kernel (snow.rs state) runs once per key and UTC hour at the band's centre, its road rows give W3's look
//! (snowroad.rs look), and the look is quantized to the tile's LEVELS (paint shown, deck and sidewalk cover, bank and
//! dirt bins) with hysteresis per key, plus a wetness in 1/16 steps (the mod's instance darkening). The skins are
//! drawn with fixed level materials named by those levels (server/snowroad.py rs_*), so a tile's skin is a pure
//! function of its levels (its revisit key holds them all).
//!
//! In space: the targets are smoothed so that neighbouring tiles differ by at most one step (smooth: the lower
//! Lipschitz envelope, never more snow or water than a tile's own state); in time: a tile steps one level at a time
//! toward its target (ease), nearest the player first, at most a few tiles a tick, and never into a difference of
//! more than one step with a neighbour; an hourly change waits a per-tile delay (delay_s) so that it rolls.
//!
//! Integers everywhere (levels, keys, the order); the only floats are the DEM heights a key is made from (site_key:
//! plain comparisons and differences, no libm). Tiles are walked in a fixed order (sorted by distance then index),
//! never by a hash map's.

use crate::snow::{self, RoadOut, Site, CLASSES, MISSING, NF};
use crate::snowroad::{self, Look, WALKS};

/// Levels of a tile: paint hidden per class (0 shown .. 3 gone), deck cover per class (0 .. 3), sidewalk cover per
/// slot (0 .. 3), bank bin per class (0 .. 4), dirt bin per class (0 .. 2).
pub const P_PAINT: usize = 0;
pub const P_DECK: usize = P_PAINT + CLASSES;
pub const P_WALK: usize = P_DECK + CLASSES;
pub const P_BANK: usize = P_WALK + WALKS;
pub const P_DIRT: usize = P_BANK + CLASSES;
pub const NL: usize = P_DIRT + CLASSES;
/// The state key's elevation band (m), as the snow state's re-fetch step (snow.py REZ_M).
pub const BAND_M: i32 = 25;
/// The wetness steps of the instance darkening.
pub const WET_STEPS: i64 = 16;
/// Permille edges of the three-step levels (paint hidden, deck cover) and the hysteresis either side (a quarter of a
/// step: a level changes only once the value is that far past the edge).
pub const EDGES_PERMILLE: [i64; 3] = [167, 500, 833];
pub const HYST_PERMILLE: i64 = 83;
/// Sidewalk cover (eighths) edges and hysteresis.
pub const EDGES_WALK: [i64; 3] = [1, 3, 6];
pub const HYST_WALK: i64 = 0;
/// A tile's slope (rise over run, permille) below which it is flat for the aspect.
pub const FLAT_PERMILLE: i64 = 50;
/// The wetness (permille) of each road condition (snow.rs CONDITION_NAMES order; the mod's wetlook.CONDITION_WET).
pub const COND_WET: [i64; 13] = [0, 350, 800, 800, 150, 500, 400, 900, 1000, 300, 200, 200, 300];

/// The level of v among three ascending edges, held at prev unless v is hyst past the edge it crosses (prev < 0:
/// none yet).
pub fn quant(v: i64, edges: &[i64; 3], prev: i64, hyst: i64) -> i64 {
    let raw = edges.iter().filter(|&&e| v >= e).count() as i64;
    if !(0..=3).contains(&prev) || raw == prev {
        return raw;
    }
    if raw > prev {
        // (leaving prev upward: past its upper edge by hyst)
        if v >= edges[prev as usize] + hyst { raw } else { prev }
    } else if v < edges[(prev - 1) as usize] - hyst {
        raw
    } else {
        prev
    }
}

/// A look's levels (prev: the key's last levels, empty for none: the hysteresis).
pub fn levels_of(look: &Look, prev: &[i64]) -> [i64; NL] {
    let p = |i: usize| if prev.len() == NL { prev[i] } else { -1 };
    let mut out = [0i64; NL];
    for k in 0..CLASSES {
        out[P_PAINT + k] = quant(1000 - look.marking[k].clamp(0, 1000), &EDGES_PERMILLE, p(P_PAINT + k), HYST_PERMILLE);
        out[P_DECK + k] = quant(look.deck_cover[k].clamp(0, 1000), &EDGES_PERMILLE, p(P_DECK + k), HYST_PERMILLE);
        out[P_BANK + k] = look.bank_bin[k].clamp(0, 4);
        out[P_DIRT + k] = if out[P_BANK + k] > 0 { look.dirt[k].clamp(0, 2) } else { 0 };
    }
    for s in 0..WALKS {
        let w = look.walks[s];
        let cover = if w[0] == snowroad::W_CLEAR { 0 } else { w[1].clamp(0, 8) };
        out[P_WALK + s] = quant(cover, &EDGES_WALK, p(P_WALK + s), HYST_WALK);
    }
    out
}

/// Are the levels bare (no snow drawn on the tile's skins: drawn as with winter off)?
pub fn bare(levels: &[i64]) -> bool {
    levels[..P_DIRT].iter().all(|&v| v == 0)
}

/// The wetness of road rows (P0..P4) in WET_STEPS: the wettest class's (a tile holds several).
pub fn wet16(roads: &[RoadOut]) -> i64 {
    let w = roads.iter().take(CLASSES).map(|r| COND_WET[(r.cond as usize).min(12)]).max().unwrap_or(0);
    (w * WET_STEPS + 500) / 1000
}

/// One state key's result: its levels, its wetness (WET_STEPS) and the ground's depth bin (hysteresis).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct KeyOut {
    pub levels: [i64; NL],
    pub wet: i64,
    pub bin: i64,
}

/// The state of one key (band index, aspect -1/0/1, built-up permille) from a cell's forcing: the W1 kernel at the
/// band's centre, W3's look, the levels. prev: the key's last levels (empty: none), prev_bin its depth bin (-1).
#[allow(clippy::too_many_arguments)]
pub fn eval_key(f: &[i32], upto: usize, z_cell: i32, lat_e2: i32, regime: i64, band: i32, aspect: i32, built: i32,
                prev: &[i64], prev_bin: i64) -> KeyOut {
    let site = Site { z: band * BAND_M + BAND_M / 2, z_cell, lat_e2, built: built.clamp(0, 1000), forest: false,
                      aspect: aspect.signum() };
    let regime = regime.clamp(0, 4);
    let (g, roads, _bands, _lake) = snow::state(f, upto, &site, regime, prev_bin);
    let prev_banks: Vec<i64> = if prev.len() == NL { prev[P_BANK..P_BANK + CLASSES].to_vec() } else { vec![-1; CLASSES] };
    let look = snowroad::look(&roads, g[0], g[9], g[5], g[6] != 0, g[10], regime, &prev_banks);
    KeyOut { levels: levels_of(&look, prev), wet: wet16(&roads), bin: g[8] }
}

/// A tile's state key parts from the DEM at its centre and four points `step_m` north, south, east and west (m):
/// (band index, aspect -1 facing the pole / 0 flat / +1 facing the equator). north: the latitude is north of the
/// equator (the pole is north).
pub fn site_key(zc: f64, zn: f64, zs: f64, ze: f64, zw: f64, step_m: f64, north: bool) -> (i32, i32) {
    let band = if zc.is_finite() { (zc / BAND_M as f64).floor() as i32 } else { 0 };
    let ok = [zn, zs, ze, zw].iter().all(|v| v.is_finite()) && step_m > 0.0;
    if !ok {
        return (band, 0);
    }
    // (permille rise over run; the ground falling toward the pole faces it)
    let gy = ((zn - zs) * 1000.0 / (2.0 * step_m)).round() as i64;
    let gx = ((ze - zw) * 1000.0 / (2.0 * step_m)).round() as i64;
    let toward_pole = if north { -gy } else { gy };
    if gx * gx + gy * gy < FLAT_PERMILLE * FLAT_PERMILLE {
        return (band, 0);
    }
    // (facing the pole or the equator by more than it faces east or west: else flat)
    if toward_pole.abs() * 2 < gx.abs() {
        return (band, 0);
    }
    (band, if toward_pole > 0 { -1 } else { 1 })
}

/// A tile's fixed delay (s, 0..max_s) before it follows a change of its target (an hourly step rolls through the area
/// instead of flipping it): splitmix64 of its index.
pub fn delay_s(gx: i64, gy: i64, max_s: i64) -> i64 {
    if max_s <= 0 {
        return 0;
    }
    let mut x = (gx as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15) ^ (gy as u64).wrapping_add(0xD1B5_4A32_D192_ED03);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^= x >> 31;
    (x % (max_s as u64 + 1)) as i64
}

fn index_of(tiles: &[(i64, i64)]) -> Vec<usize> {
    let mut idx: Vec<usize> = (0..tiles.len()).collect();
    idx.sort_by_key(|&i| tiles[i]);
    idx
}

fn find(tiles: &[(i64, i64)], sorted: &[usize], t: (i64, i64)) -> Option<usize> {
    sorted.binary_search_by_key(&t, |&i| tiles[i]).ok().map(|p| sorted[p])
}

fn neighbours(tiles: &[(i64, i64)], sorted: &[usize], i: usize) -> Vec<usize> {
    let (x, y) = tiles[i];
    [(x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)].iter().filter_map(|&t| find(tiles, sorted, t)).collect()
}

/// The lower Lipschitz envelope of each component over the tiles' 4-neighbour grid: out[i] = min over the tiles j
/// connected to i of (v[j] + their grid distance), so neighbours differ by at most one step and no tile gets more
/// than its own value. The unique fixed point of out = min(v, min of the neighbours + 1): the same whatever the order.
pub fn smooth(tiles: &[(i64, i64)], v: &[Vec<i64>]) -> Vec<Vec<i64>> {
    let sorted = index_of(tiles);
    let nb: Vec<Vec<usize>> = (0..tiles.len()).map(|i| neighbours(tiles, &sorted, i)).collect();
    let mut out: Vec<Vec<i64>> = v.to_vec();
    loop {
        let mut changed = false;
        let prev = out.clone();
        for i in 0..tiles.len() {
            for c in 0..out[i].len() {
                for &j in &nb[i] {
                    if let Some(&w) = prev[j].get(c) {
                        if w + 1 < out[i][c] {
                            out[i][c] = w + 1;
                            changed = true;
                        }
                    }
                }
            }
        }
        if !changed {
            return out;
        }
    }
}

/// One easing tick: each tile whose levels are not its target's (and that is ready: its delay passed) steps every
/// component one level toward the target, unless that step would leave it more than one level from a neighbour's
/// shown level where it was not already; nearest the player first (squared tile distance, then the index), at most
/// max_changes tiles (urgent tiles first and outside the count: a tile shown for the first time). Returns the tiles
/// changed, in order; shown is updated in place.
pub fn ease(tiles: &[(i64, i64)], shown: &mut [Vec<i64>], target: &[Vec<i64>], ready: &[bool], urgent: &[bool],
            player: (i64, i64), max_changes: usize) -> Vec<usize> {
    let sorted = index_of(tiles);
    let mut order: Vec<usize> = (0..tiles.len()).collect();
    let d2 = |i: usize| {
        let (dx, dy) = (tiles[i].0 - player.0, tiles[i].1 - player.1);
        dx * dx + dy * dy
    };
    order.sort_by_key(|&i| (!urgent.get(i).copied().unwrap_or(false), d2(i), tiles[i]));
    let mut changed = Vec::new();
    let mut counted = 0usize;
    for &i in &order {
        let is_urgent = urgent.get(i).copied().unwrap_or(false);
        if !is_urgent && (counted >= max_changes || !ready.get(i).copied().unwrap_or(false)) {
            continue;
        }
        if shown[i] == target[i] {
            continue;
        }
        if is_urgent {
            shown[i] = target[i].clone();
            changed.push(i);
            continue;
        }
        let nb = neighbours(tiles, &sorted, i);
        let mut next = shown[i].clone();
        for c in 0..next.len().min(target[i].len()) {
            let cur = shown[i][c];
            let want = cur + (target[i][c] - cur).signum();
            if want == cur {
                continue;
            }
            let ok = nb.iter().all(|&j| {
                let w = shown[j].get(c).copied().unwrap_or(want);
                (want - w).abs() <= 1 || (want - w).abs() < (cur - w).abs()
            });
            if ok {
                next[c] = want;
            }
        }
        if next != shown[i] {
            shown[i] = next;
            changed.push(i);
            counted += 1;
        }
    }
    changed
}

/// The dev-only synthetic fields (the design's section 9 test fields, BNE_RS_FIELD): deterministic forcings like the
/// winter presets, the same on every machine. `snowline`: z_ref m is the place's ground; the forcing cell sits there
/// with its freezing level 100 m above it: two dry days at +0.55 degC, a saturated 14 h storm of 1.5 mm/h, 10 dry h
/// after (snow above the line, rain and wet roads below), regime M4. `edge`: rain (2 mm/h for 3 h after a dry day at +10 degC):
/// the wet side of the edge (the edge itself: edge_wet). (records [n x NF], regime, cell elevation m).
pub fn synth(name: &str, z_ref: i32) -> Option<(Vec<i32>, i64, i32)> {
    // (hours, t, td, precip / h, freezing level above the cell m)
    let plan: &[(usize, i32, i32, i32, i32)] = match name {
        "snowline" => &[(48, 55, -100, 0, 100), (14, 55, 55, 150, 100), (10, 55, 0, 0, 100)],
        "edge" => &[(24, 1000, 600, 0, 2000), (3, 1000, 950, 200, 2000)],
        _ => return None,
    };
    let mut out = Vec::new();
    let mut hour = 0i32;
    for &(n, t, td, p, zf) in plan {
        for _ in 0..n {
            let local = hour % 24;
            let day = (8..16).contains(&local);
            let cloud = if p > 0 { 100 } else { 70 };
            let mut r = [MISSING; NF];
            r[snow::F_T2M] = t;
            r[snow::F_TD] = td;
            r[snow::F_PRECIP] = p;
            r[snow::F_WIND] = 20;
            r[snow::F_SW] = if day { 150 * (100 - cloud) / 100 + 20 } else { 0 };
            r[snow::F_TSURF] = t;
            r[snow::F_ZFREEZE] = z_ref + zf;
            r[snow::F_DEPTH] = 0;
            r[snow::F_RH] = if p > 0 { 100 } else { 80 };
            r[snow::F_HOUR] = local;
            r[snow::F_MONTH] = 1;
            r[snow::F_CLOUD] = cloud;
            out.extend_from_slice(&r);
            hour += 1;
        }
    }
    // (snowline: regime M4, the alpine passes' packed-snow policy (Stelvio and Pikes Peak are Dfc / ET): main roads
    // plowed, not salted, so the snow stays on the road above the line; edge: M2)
    Some((out, if name == "snowline" { 4 } else { 2 }, z_ref))
}

/// The `edge` field's wetness of a tile whose centre is x m east of the anchor, the edge at edge_x m: wet west of it.
pub fn edge_wet(x_m: i64, edge_x_m: i64) -> i64 {
    if x_m < edge_x_m { WET_STEPS } else { 0 }
}

pub mod py {
    use super::*;
    use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;

    /// The state of every key of one forcing cell (eval_key): forcing [n x NF] int32, the current row, the cell's
    /// elevation, latitude x 100, the regime; keys [(band, aspect, built)], prev [levels (NL) + [depth bin]] per key
    /// (empty: none). -> per key: levels (NL), wetness (WET_STEPS), depth bin.
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    pub fn roadstate_eval(forcing: PyReadonlyArray2<'_, i32>, upto: usize, z_cell: i32, lat_e2: i32, regime: i64,
                          keys: Vec<(i32, i32, i32)>, prev: Vec<Vec<i64>>) -> PyResult<Vec<Vec<i64>>> {
        let a = forcing.as_array();
        if a.ncols() != NF {
            return Err(PyValueError::new_err(format!("roadstate_eval: forcing needs {NF} columns, has {}", a.ncols())));
        }
        if prev.len() != keys.len() {
            return Err(PyValueError::new_err("roadstate_eval: one prev a key"));
        }
        let f: Vec<i32> = a.iter().copied().collect();
        Ok(keys.iter().zip(&prev).map(|(&(band, aspect, built), p)| {
            let (lv, bin) = if p.len() == NL + 1 { (&p[..NL], p[NL]) } else { (&p[..0], -1) };
            let o = eval_key(&f, upto, z_cell, lat_e2, regime, band, aspect, built, lv, bin);
            let mut v = o.levels.to_vec();
            v.push(o.wet);
            v.push(o.bin);
            v
        }).collect())
    }

    /// (band, aspect) of a tile from its DEM heights (site_key).
    #[pyfunction]
    pub fn roadstate_site(zc: f64, zn: f64, zs: f64, ze: f64, zw: f64, step_m: f64, north: bool) -> (i32, i32) {
        site_key(zc, zn, zs, ze, zw, step_m, north)
    }

    /// The lower envelope (smooth) of per-tile vectors.
    #[pyfunction]
    pub fn roadstate_smooth(tiles: Vec<(i64, i64)>, values: Vec<Vec<i64>>) -> PyResult<Vec<Vec<i64>>> {
        if tiles.len() != values.len() {
            return Err(PyValueError::new_err("roadstate_smooth: one value a tile"));
        }
        Ok(smooth(&tiles, &values))
    }

    /// One easing tick (ease): -> (the new shown levels, the indices changed in order).
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    pub fn roadstate_ease(tiles: Vec<(i64, i64)>, shown: Vec<Vec<i64>>, target: Vec<Vec<i64>>, ready: Vec<bool>,
                          urgent: Vec<bool>, player: (i64, i64), max_changes: usize)
                          -> PyResult<(Vec<Vec<i64>>, Vec<usize>)> {
        let n = tiles.len();
        if shown.len() != n || target.len() != n || ready.len() != n || urgent.len() != n {
            return Err(PyValueError::new_err("roadstate_ease: one shown, target, ready and urgent a tile"));
        }
        let mut s = shown;
        let ch = ease(&tiles, &mut s, &target, &ready, &urgent, player, max_changes);
        Ok((s, ch))
    }

    #[pyfunction]
    pub fn roadstate_delay_s(gx: i64, gy: i64, max_s: i64) -> i64 {
        delay_s(gx, gy, max_s)
    }

    /// A synthetic field's forcing (synth): (records [n x NF] int32, regime, cell elevation m), or None.
    #[pyfunction]
    pub fn roadstate_synth<'py>(py: Python<'py>, name: &str, z_ref: i32)
                                -> Option<(Bound<'py, PyArray2<i32>>, i64, i32)> {
        let (f, regime, z) = synth(name, z_ref)?;
        let n = f.len() / NF;
        let arr = numpy::ndarray::Array2::from_shape_vec((n, NF), f).ok()?.into_pyarray(py);
        Some((arr, regime, z))
    }

    #[pyfunction]
    pub fn roadstate_edge_wet(x_m: i64, edge_x_m: i64) -> i64 {
        edge_wet(x_m, edge_x_m)
    }

    pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(roadstate_eval, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_site, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_smooth, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_ease, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_delay_s, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_synth, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_edge_wet, m)?)?;
        m.add("ROADSTATE_NL", NL)?;
        m.add("ROADSTATE_LAYOUT", vec![P_PAINT, P_DECK, P_WALK, P_BANK, P_DIRT])?;
        m.add("ROADSTATE_WET_STEPS", WET_STEPS)?;
        m.add("ROADSTATE_BAND_M", BAND_M)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quant_hysteresis() {
        let e = EDGES_PERMILLE;
        assert_eq!(quant(0, &e, -1, 83), 0);
        assert_eq!(quant(600, &e, -1, 83), 2);
        // (from 1 up: past 500 + 83)
        assert_eq!(quant(560, &e, 1, 83), 1);
        assert_eq!(quant(590, &e, 1, 83), 2);
        // (from 2 down: below 500 - 83)
        assert_eq!(quant(450, &e, 2, 83), 2);
        assert_eq!(quant(400, &e, 2, 83), 1);
        assert_eq!(quant(1000, &e, 0, 83), 3);
        assert_eq!(quant(0, &e, 3, 83), 0);
    }

    fn forcing_snowline(z: i32) -> (Vec<i32>, usize, i32) {
        let (f, _r, zc) = synth("snowline", z).unwrap();
        let n = f.len() / NF;
        (f, n - 1, zc)
    }

    #[test]
    fn snowline_white_above_bare_below() {
        let z = 2000;
        let (f, upto, zc) = forcing_snowline(z);
        let band = |dz: i32| (z + dz).div_euclid(BAND_M);
        let above = eval_key(&f, upto, zc, 4650, 2, band(300), 0, 0, &[], -1);
        let below = eval_key(&f, upto, zc, 4650, 2, band(-250), 0, 0, &[], -1);
        // (above: the residential paint gone under the snow, sidewalks covered; below: bare skins, a wet road)
        assert!(above.levels[P_PAINT + 3] >= 2, "{:?}", above);
        assert!(above.levels[P_WALK + 3] >= 2, "{:?}", above);
        assert!(!bare(&above.levels));
        assert!(bare(&below.levels), "{:?}", below);
        assert!(below.wet >= 10, "{:?}", below);
        // the same key twice: the same result (pure); with its own levels as prev: stable
        let again = eval_key(&f, upto, zc, 4650, 2, band(300), 0, 0, &above.levels, above.bin);
        assert_eq!(again.levels, above.levels);
    }

    #[test]
    fn snowline_monotone_with_height() {
        let z = 1500;
        let (f, upto, zc) = forcing_snowline(z);
        let mut last = -1;
        for dz in (-300..=500).step_by(25) {
            let o = eval_key(&f, upto, zc, 4650, 2, (z + dz).div_euclid(BAND_M), 0, 0, &[], -1);
            let s: i64 = o.levels[P_PAINT..P_BANK].iter().sum();
            assert!(s >= last, "more snow higher up: {dz} m {s} < {last}");
            last = s;
        }
        assert!(last > 0);
    }

    #[test]
    fn site_keys() {
        assert_eq!(site_key(1012.0, 1000.0, 1000.0, 1000.0, 1000.0, 64.0, true), (40, 0));
        // (falling toward the north at 20 %: faces the pole in the north, the equator in the south)
        assert_eq!(site_key(1000.0, 990.0, 1015.6, 1000.0, 1000.0, 64.0, true), (40, -1));
        assert_eq!(site_key(1000.0, 990.0, 1015.6, 1000.0, 1000.0, 64.0, false), (40, 1));
        // (east-west slope: flat for the aspect)
        assert_eq!(site_key(1000.0, 1000.0, 1000.0, 990.0, 1015.6, 64.0, true), (40, 0));
        assert_eq!(site_key(-7.0, f64::NAN, 0.0, 0.0, 0.0, 64.0, true), (-1, 0));
    }

    #[test]
    fn delays_spread_and_fixed() {
        let mut seen = std::collections::BTreeSet::new();
        for gx in 0..30 {
            for gy in 0..30 {
                let d = delay_s(gx, gy, 1200);
                assert!((0..=1200).contains(&d));
                assert_eq!(d, delay_s(gx, gy, 1200));
                seen.insert(d / 100);
            }
        }
        assert!(seen.len() >= 12, "spread over the 20 min");
        assert_eq!(delay_s(3, 4, 0), 0);
    }

    fn grid(n: i64) -> Vec<(i64, i64)> {
        let mut t = Vec::new();
        for y in 0..n {
            for x in 0..n {
                t.push((100 + x, 200 + y));
            }
        }
        t
    }

    #[test]
    fn smooth_is_lipschitz_and_below() {
        let t = grid(6);
        let v: Vec<Vec<i64>> = t.iter().map(|&(x, _)| vec![if x >= 103 { 3 } else { 0 }, 16 - (x - 100) * 5]).collect();
        let s = smooth(&t, &v);
        let sorted = index_of(&t);
        for i in 0..t.len() {
            for c in 0..2 {
                assert!(s[i][c] <= v[i][c]);
                for j in neighbours(&t, &sorted, i) {
                    assert!((s[i][c] - s[j][c]).abs() <= 1);
                }
            }
        }
        // (order-independent: the tiles in another order, the same values per tile)
        let mut rt = t.clone();
        rt.reverse();
        let rv: Vec<Vec<i64>> = v.iter().rev().cloned().collect();
        let rs = smooth(&rt, &rv);
        for (i, r) in rs.iter().enumerate() {
            assert_eq!(*r, s[t.len() - 1 - i]);
        }
    }

    #[test]
    fn ease_steps_rate_capped_and_converges() {
        let t = grid(7);
        let n = t.len();
        let target: Vec<Vec<i64>> = smooth(&t, &t.iter().map(|&(x, y)| vec![((x - 100) + (y - 200)) % 4, 3]).collect::<Vec<_>>());
        let mut shown = vec![vec![0, 0]; n];
        let ready = vec![true; n];
        let urgent = vec![false; n];
        let sorted = index_of(&t);
        let mut ticks = 0;
        while shown != target {
            let before = shown.clone();
            let ch = ease(&t, &mut shown, &target, &ready, &urgent, (103, 203), 2);
            assert!(ch.len() <= 2, "at most 2 tiles a tick");
            for &i in &ch {
                for c in 0..2 {
                    assert!((shown[i][c] - before[i][c]).abs() <= 1, "one step at a time");
                }
            }
            for i in 0..n {
                for j in neighbours(&t, &sorted, i) {
                    for c in 0..2 {
                        let d = (shown[i][c] - shown[j][c]).abs();
                        let d0 = (before[i][c] - before[j][c]).abs();
                        assert!(d <= 1 || d <= d0, "no new difference over one step");
                    }
                }
            }
            ticks += 1;
            assert!(ticks < 2000, "converges");
        }
        // (the first ones are the player's)
        let mut s2 = vec![vec![0, 0]; n];
        let ch = ease(&t, &mut s2, &target, &ready, &urgent, (103, 203), 1);
        assert_eq!(t[ch[0]], (103, 203));
    }

    #[test]
    fn ease_urgent_and_not_ready() {
        let t = grid(3);
        let n = t.len();
        let target = vec![vec![3]; n];
        let mut shown = vec![vec![0]; n];
        let mut urgent = vec![false; n];
        urgent[4] = true;
        let ready = vec![false; n];
        let ch = ease(&t, &mut shown, &target, &ready, &urgent, (101, 201), 0);
        assert_eq!(ch, vec![4]);
        assert_eq!(shown[4], vec![3]);
        assert!(shown.iter().enumerate().all(|(i, s)| i == 4 || s[0] == 0), "not ready: waits");
    }

    #[test]
    fn edge_field() {
        assert_eq!(edge_wet(-10, 0), WET_STEPS);
        assert_eq!(edge_wet(10, 0), 0);
        assert!(synth("edge", 0).is_some() && synth("nope", 0).is_none());
    }
}
