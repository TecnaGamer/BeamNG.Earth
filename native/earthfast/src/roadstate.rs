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

/// Replay one window from its canonical seed, including bank and paint hysteresis.
fn replay(f: &[i32], upto: usize, site: Site, regime: i64) -> (KeyOut, KeyOut) {
    let hours: Vec<_> = f.chunks_exact(NF).map(|row| snow::downscale(row, &site)).collect();
    let depth = f.get(snow::F_DEPTH).copied().filter(|d| *d != MISSING).unwrap_or(0);
    let mut ground = snow::Ground::seed(depth as i64, (site.z - site.z_cell) as i64);
    let mut roads = f.chunks_exact(NF).next()
        .map(|r| snow::start_roads(snow::Lying::of_record(r, &site), r, &site, regime)).unwrap_or_default();
    let mut current = KeyOut { levels: [0; NL], wet: 0, bin: -1 };
    let mut previous = current;
    for (i, h) in hours.iter().enumerate().take(upto.saturating_add(1)) {
        previous = current;
        ground.step(h, false, snow::radiation_index(site.aspect, site.lat_e2, h.month));
        let treat = snow::look_ahead(h, hours[i + 1..].iter().copied(), regime, &roads);
        let rows: [RoadOut; 2 * CLASSES] = std::array::from_fn(|k| {
            let class = k % CLASSES;
            let bridge = k >= CLASSES;
            roads[k].step(h, class, bridge, regime, treat[k]);
            let veh = snow::AADT[class] * snow::DAY_CURVE[h.hour as usize] / 1000;
            roads[k].out(snow::pavement(h, veh, bridge))
        });
        let prev = if i == 0 { &[][..] } else { &previous.levels[..] };
        let d = ground.depth();
        let look = snowroad::look(&rows, d, snow::cover(d), ground.age as i64, ground.crust, h.t, regime,
                                  prev.get(P_BANK..P_DIRT).unwrap_or(&[]));
        current = KeyOut { levels: levels_of(&look, prev), wet: wet16(&rows), bin: snow::depth_bin(d, previous.bin) };
    }
    (previous, current)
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

const WORLD: i64 = 1 << 17; // road geotile zoom

fn neighbours(tiles: &[(i64, i64)], sorted: &[usize], i: usize) -> Vec<usize> {
    let (x, y) = tiles[i];
    [((x - 1).rem_euclid(WORLD), y), ((x + 1).rem_euclid(WORLD), y), (x, y - 1), (x, y + 1)].iter().filter_map(|&t| find(tiles, sorted, t)).collect()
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
        // Gauss-Seidel sweeps propagate a minimum along a whole row or column.
        // Values only decrease; the fixed point is unique even for disjoint patches.
        for &i in sorted.iter().chain(sorted.iter().rev()) {
            for &j in &nb[i] {
                for c in 0..out[i].len().min(out[j].len()) {
                    let ceiling = out[j][c] + 1;
                    if out[i][c] > ceiling {
                        out[i][c] = ceiling;
                        changed = true;
                    }
                }
            }
        }
        if !changed { return out; }
    }
}

type HourlyLevels = (Vec<i64>, Vec<i64>, i64);

/// Two independently smoothed hourly vectors and the distance to missing input.
fn targets(halo: &[(i64, i64)], states: &[HourlyLevels], sites: &[usize], centres: &[usize],
           offsets: Option<&[i64]>, second: i64) -> Vec<Vec<i64>> {
    let raw: Vec<_> = sites.iter().enumerate().map(|(i, &k)| {
        let Some((previous, current, wet)) = states.get(k) else { return vec![0; 2 * NL + 2] };
        let mut row = current.clone();
        row.extend(previous);
        row.push(offsets.map_or(*wet, |x| edge_wet(x[i], second - 64)));
        row.push(WET_STEPS);
        row
    }).collect();
    let smoothed = smooth(halo, &raw);
    centres.iter().map(|&i| smoothed[i].clone()).collect()
}

/// One easing tick: each tile whose levels are not its target's (and that is ready: its delay passed) steps every
/// component one level toward the target, unless that step would leave it more than one level from a neighbour's
/// shown level where it was not already; nearest the player first (squared tile distance, then the index), at most
/// max_changes tiles (urgent tiles first and outside the count: a tile under teleport cover). Returns the tiles
/// changed, in order; shown is updated in place.
pub fn ease(tiles: &[(i64, i64)], shown: &mut [Vec<i64>], target: &[Vec<i64>], ready: &[bool], urgent: &[bool],
            players: &[(i64, i64)], max_changes: usize, cursor: usize) -> (Vec<usize>, usize) {
    let sorted = index_of(tiles);
    let mut changed = Vec::new();
    let mut players = players.to_vec();
    players.sort_unstable();
    players.dedup();
    let n = players.len().max(1);
    // Within each footprint, nearest first. Interleave the footprints, with a
    // grant-based rotation so a pair of moving players cannot monopolise both slots.
    let mut groups = vec![Vec::new(); n];
    for i in 0..tiles.len() {
        if shown[i] == target[i] || urgent[i] || !ready[i] { continue; }
        let (distance, owner) = players.iter().enumerate().map(|(j, &(x, y))| {
            let dx = (tiles[i].0 - x).rem_euclid(WORLD);
            let (dx, dy) = (dx.min(WORLD - dx), tiles[i].1 - y);
            (dx * dx + dy * dy, j)
        }).min().unwrap_or((0, 0));
        groups[owner].push((distance, tiles[i], i));
    }
    for group in &mut groups {
        group.sort_unstable_by(|a, b| b.cmp(a)); // nearest first when popped
    }
    // Compute the urgent region as a batch. Both bounds extend the fixed
    // ordinary boundary inward, so adjacent covered tiles can jump together.
    if urgent.iter().any(|&u| u) {
        let bounds: Vec<_> = shown.iter().zip(urgent).map(|(v, &u)| {
            v.iter().flat_map(|&s| if u { [WET_STEPS, WET_STEPS] } else { [s, -s] }).collect()
        }).collect();
        let bounds = smooth(tiles, &bounds);
        for i in 0..tiles.len() {
            if !urgent[i] { continue; }
            let next: Vec<_> = target[i].iter().enumerate().map(|(c, &v)| {
                v.min(bounds[i][2*c]).max(-bounds[i][2*c+1])
            }).collect();
            if next != shown[i] { shown[i] = next; changed.push(i); }
        }
    }
    let mut next_cursor = cursor;
    let mut owner = cursor % n;
    let mut skipped = 0;
    let mut grants = 0;
    while grants < max_changes && skipped < n {
        skipped += 1;
        while let Some((_, _, i)) = groups[owner].pop() {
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
                grants += 1;
                skipped = 0;
                next_cursor = (owner + 1) % n;
                break;
            }
        }
        owner = (owner + 1) % n;
    }
    (changed, next_cursor)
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

    /// Previous and current levels of each site, and the current wetness.
    #[pyfunction]
    pub fn roadstate_eval(py: Python<'_>, forcing: PyReadonlyArray2<'_, i32>, upto: usize, z_cell: i32, lat_e2: i32, regime: i64,
                          keys: Vec<(i32, i32, i32)>, paired: bool) -> PyResult<Vec<(Vec<i64>, Vec<i64>, i64)>> {
        let a = forcing.as_array();
        if a.ncols() != NF || upto >= a.nrows() || (paired && upto == 0) {
            return Err(PyValueError::new_err("roadstate_eval: missing forcing row or columns"));
        }
        let f: Vec<i32> = a.iter().copied().collect();
        Ok(py.detach(|| keys.iter().map(|&(band, aspect, built)| {
            let site = Site { z: band * BAND_M + BAND_M / 2, z_cell, lat_e2, built, forest: false, aspect };
            let (previous, current) = if paired {
                // The union has one extra historical row. Each replay gets
                // its own initial state and exactly its own forecast horizon.
                (replay(&f[..f.len()-NF], upto-1, site, regime).1,
                 replay(&f[NF..], upto-1, site, regime).1)
            } else { replay(&f, upto, site, regime) };
            (previous.levels.to_vec(), current.levels.to_vec(), current.wet)
        }).collect()))
    }

    /// Outside this Manhattan halo even a completely dry tile cannot lower the
    /// centre by one step. Sampling its full support makes the envelope local.
    #[pyfunction]
    pub fn roadstate_halo(tiles: Vec<(i64, i64)>, zoom: u32) -> Vec<(i64, i64)> {
        let mut halo = std::collections::BTreeSet::new();
        let radius = WET_STEPS - 1;
        let end = 1i64 << zoom.min(32);
        for (x, y) in tiles {
            for dx in -radius..=radius {
                let dy = radius - dx.abs();
                for yy in y - dy..=y + dy {
                    if (0..end).contains(&yy) { halo.insert(((x + dx).rem_euclid(end), yy)); }
                }
            }
        }
        halo.into_iter().collect()
    }

    /// Resolve the full halo, then project only the requested centres.
    #[pyfunction]
    pub fn roadstate_targets(py: Python<'_>, halo: Vec<(i64, i64)>, states: Vec<HourlyLevels>, sites: Vec<usize>,
                             second: i64, centres: Vec<usize>, offsets: Option<Vec<i64>>)
                             -> PyResult<Vec<Vec<i64>>> {
        if sites.len() != halo.len() || offsets.as_ref().is_some_and(|v| v.len() != halo.len())
            || states.iter().any(|(p, c, _)| p.len() != NL || c.len() != NL)
            || centres.iter().any(|&i| i >= halo.len()) {
            return Err(PyValueError::new_err("roadstate_targets: inconsistent tile or level arrays"));
        }
        Ok(py.detach(|| targets(&halo, &states, &sites, &centres, offsets.as_deref(), second)))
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
                          urgent: Vec<bool>, players: Vec<(i64, i64)>, max_changes: usize, cursor: usize)
                          -> PyResult<(Vec<Vec<i64>>, Vec<usize>, usize)> {
        let n = tiles.len();
        if shown.len() != n || target.len() != n || ready.len() != n || urgent.len() != n
            || shown.iter().zip(&target).any(|(a, b)| a.len() != b.len()) {
            return Err(PyValueError::new_err("roadstate_ease: one shown, target, ready and urgent a tile"));
        }
        let mut s = shown;
        let (ch, cursor) = ease(&tiles, &mut s, &target, &ready, &urgent, &players, max_changes, cursor);
        Ok((s, ch, cursor))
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
        m.add_function(wrap_pyfunction!(roadstate_targets, m)?)?;
        m.add_function(wrap_pyfunction!(roadstate_halo, m)?)?;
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

    fn test_site(z_cell: i32, band: i32) -> Site {
        Site { z: band * BAND_M + BAND_M / 2, z_cell, lat_e2: 4650, ..Site::default() }
    }

    fn forcing_snowline(z: i32) -> (Vec<i32>, usize, i32) {
        let (f, _r, zc) = synth("snowline", z).unwrap();
        let n = f.len() / NF;
        (f, n - 1, zc)
    }

    #[test]
    fn a_fall_in_the_windows_first_hour_counts_once() {
        // the first record's depth has its own hour's fall in it (snow.rs start_roads): 80 mm of it are that hour's 6 mm of
        // water, so the first hour's road levels are as over bare ground
        let levels = |depth: i32| {
            let mut r = [MISSING; NF];
            (r[snow::F_T2M], r[snow::F_HOUR], r[snow::F_MONTH], r[snow::F_PRECIP]) = (-600, 0, 1, 600);
            r[snow::F_DEPTH] = depth;
            let site = Site { z: 300, z_cell: 300, lat_e2: 4500, ..Site::default() };
            (0..5).map(|regime| replay(&r, 0, site, regime).1.levels[..P_WALK].to_vec()).collect::<Vec<_>>()
        };
        assert_eq!(levels(80), levels(0));
        assert_ne!(levels(400), levels(0)); // (old snow under it)
    }

    #[test]
    fn snowline_white_above_bare_below() {
        let z = 2000;
        let (f, upto, zc) = forcing_snowline(z);
        let band = |dz: i32| (z + dz).div_euclid(BAND_M);
        let at = |band| test_site(zc, band);
        let above = replay(&f, upto, at(band(300)), 2).1;
        let below = replay(&f, upto, at(band(-250)), 2).1;
        // (above: the residential paint gone under the snow, sidewalks covered; below: bare skins, a wet road)
        assert!(above.levels[P_PAINT + 3] >= 2, "{:?}", above);
        assert!(above.levels[P_WALK + 3] >= 2, "{:?}", above);
        assert!(!bare(&above.levels));
        assert!(bare(&below.levels), "{:?}", below);
        assert!(below.wet >= 10, "{:?}", below);
        // the same key twice: the same result (pure); with its own levels as prev: stable
        assert_eq!(replay(&f, upto - 1, at(band(300)), 2).1, replay(&f, upto, at(band(300)), 2).0);
    }

    #[test]
    fn snow_from_before_the_window_lies_on_the_unsalted_streets() {
        // ten dry days at -6 degC in M2: under 40 cm at the window's start the paint of the service roads and of the plowed
        // but unsalted residential streets (3 cm packed) is hidden, and the salted roads are as they are over bare ground
        let levels = |depth: i32| {
            let f: Vec<i32> = (0..240).flat_map(|i| {
                let mut r = [MISSING; NF];
                (r[snow::F_T2M], r[snow::F_HOUR], r[snow::F_MONTH], r[snow::F_DEPTH]) = (-600, i % 24, 1, depth);
                r
            }).collect();
            replay(&f, 239, Site { z: 300, z_cell: 300, lat_e2: 4500, ..Site::default() }, 2).1.levels
        };
        let (bare, lying) = (levels(0), levels(400));
        assert_eq!((&bare[P_PAINT + 3..P_PAINT + 5], &lying[P_PAINT + 3..P_PAINT + 5]), (&[0, 0][..], &[2, 3][..]));
        assert_eq!(bare[P_PAINT..P_PAINT + 3], lying[P_PAINT..P_PAINT + 3]);
    }

    #[test]
    fn snowline_monotone_with_height() {
        let z = 1500;
        let (f, upto, zc) = forcing_snowline(z);
        let mut last = -1;
        for dz in (-300..=500).step_by(25) {
            let o = replay(&f, upto, test_site(zc, (z + dz).div_euclid(BAND_M)), 2).1;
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
            let (ch, _) = ease(&t, &mut shown, &target, &ready, &urgent, &[(103, 203)], 2, 0);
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
        let (ch, _) = ease(&t, &mut s2, &target, &ready, &urgent, &[(103, 203)], 1, 0);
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
        let (ch, _) = ease(&t, &mut shown, &target, &ready, &urgent, &[(101, 201)], 0, 0);
        assert_eq!(ch, vec![4]);
        assert_eq!(shown[4], vec![1]);
        assert!(shown.iter().enumerate().all(|(i, s)| i == 4 || s[0] == 0), "not ready: waits");
    }

    #[test]
    fn canonical_and_previous_are_independently_smoothed_across_dateline() {
        let halo = [(0, 2), (WORLD-1, 2)];
        let state = [(vec![3; NL], vec![0; NL], 16), (vec![0; NL], vec![3; NL], 0)];
        let out = targets(&halo, &state, &[0, 1], &[0, 1], None, 0);
        assert_eq!((out[0][NL], out[1][0], out[0][2*NL]), (1, 1, 1));
        let mut shown = vec![vec![0]; 2];
        let (grants, _) = ease(&[(WORLD-1, 2), (4, 2)], &mut shown, &vec![vec![2];2],
                               &[true;2], &[false;2], &[(0,2)], 1, 0);
        assert_eq!(grants, [0]);
    }

    #[test]
    fn rolling_budget_rotates_between_players_independent_of_pose_order() {
        let tiles = [(1, 1), (101, 101), (201, 201)];
        let choose = |players: &[(i64, i64)], tick| ease(&tiles, &mut vec![vec![0]; 3], &vec![vec![3]; 3],
            &[true; 3], &[false; 3], players, 2, tick).0;
        let reversed = [tiles[2], tiles[1], tiles[0]];
        for tick in 0..3 {
            assert_eq!(choose(&tiles, tick), choose(&reversed, tick));
            assert_eq!(choose(&tiles, tick), vec![tick, (tick + 1) % 3]);
        }
    }

    #[test]
    fn edge_field() {
        assert_eq!(edge_wet(-10, 0), WET_STEPS);
        assert_eq!(edge_wet(10, 0), 0);
        assert!(synth("edge", 0).is_some() && synth("nope", 0).is_none());
    }
}
