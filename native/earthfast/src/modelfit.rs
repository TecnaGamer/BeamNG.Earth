//! How a 3dmr.eu model lies on the map's building outlines (threedmr.py, buildings.py): the model's plan seen from
//! above as a grid (silhouette), its overlap with an outline at a list of turns (fit_scores), the turn chosen from
//! them (fit_yaw), the share of a footprint standing under it (cover), and a building relation's outer rings put
//! together from their ways (join_ways).
//!
//! The grid is GRID cells along the plan's longer side, a cell filled when a triangle covers its centre or an edge
//! crosses it. Against an outline's outer ring the plan's courtyards and light wells are filled too; what it stands on
//! (cover) is asked of the plan as it is: a town inside a modelled wall is not under it. Pure f64 arithmetic in a fixed order, sin / cos from dm: the same bits everywhere.

use crate::dm::Dm;
use numpy::{PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

const GRID: usize = 128;
/// Degrees between the turns fit_yaw tries (threedmr.YAW_BIN_DEG, the edge histogram's own step).
const STEP_DEG: i32 = 5;
/// fit_yaw: an outline is the model's own building only at this overlap (area of both / area of either) or more ...
const MIN_FIT: f64 = 0.7;
/// ... and a turn replaces the one it starts from only when it raises the overlap by this much.
const MARGIN: f64 = 0.1;
/// Turns this near the best overlap are the same plan again (a rectangle half way round, a pentagon a fifth): the
/// smallest of them is taken.
const SAME: f64 = 0.02;
/// own_outline: an outline this share of the plan's area or more, and the plan of its, is about the model's size.
const SIZE: f64 = 0.5;
/// Samples along each side of a footprint's box (cover).
const COVER_N: usize = 32;

type P = [f64; 2];
/// (x0, y0, cell, rows): the grid's corner and cell size in metres, each row's filled cells as [from, to) pairs.
type Plan = (f64, f64, f64, Vec<Vec<u32>>);

fn points(a: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P>> {
    if a.shape()[1] < 2 {
        return Err(PyValueError::new_err("points (n, 2) wanted"));
    }
    Ok(a.as_array().rows().into_iter().map(|r| [r[0], r[1]]).collect())
}

fn area(r: &[P]) -> f64 {
    let n = r.len();
    let mut s = 0.0;
    for i in 0..n {
        let (a, b) = (r[i], r[(i + 1) % n]);
        s += (a[0] - r[0][0]) * (b[1] - r[0][1]) - (b[0] - r[0][0]) * (a[1] - r[0][1]);
    }
    s.abs() / 2.0
}

fn bounds(r: impl Iterator<Item = P>) -> [f64; 4] {
    let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
    for p in r {
        b = [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])];
    }
    b
}

/// Where the ring crosses the line at y, from left to right (even-odd: pairs are inside).
fn crossings(ring: &[P], y: f64, xs: &mut Vec<f64>) {
    xs.clear();
    let n = ring.len();
    for i in 0..n {
        let (a, b) = (ring[i], ring[(i + 1) % n]);
        if (a[1] <= y) != (b[1] <= y) {
            xs.push(a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]));
        }
    }
    xs.sort_by(f64::total_cmp);
}

fn silhouette(xy: &[P], tris: &[[usize; 3]], fill: bool) -> Plan {
    let b = bounds(tris.iter().flatten().map(|&i| xy[i]).filter(|p| p[0].is_finite() && p[1].is_finite()));
    let side = (b[2] - b[0]).max(b[3] - b[1]);
    if !(side > 0.0 && side.is_finite()) {
        return (0.0, 0.0, 1.0, Vec::new());
    }
    let cell = side / GRID as f64;
    // (one empty cell all round: the outside is one piece)
    let (x0, y0) = (b[0] - cell, b[1] - cell);
    let nx = (((b[2] - b[0]) / cell).ceil() as usize).clamp(1, GRID) + 2;
    let ny = (((b[3] - b[1]) / cell).ceil() as usize).clamp(1, GRID) + 2;
    let mut on = vec![false; nx * ny];
    let col = |x: f64| (((x - x0) / cell).floor().max(1.0) as usize).min(nx - 2);
    let row = |y: f64| (((y - y0) / cell).floor().max(1.0) as usize).min(ny - 2);
    let mut xs = Vec::new();
    for t in tris {
        let q = [xy[t[0]], xy[t[1]], xy[t[2]]];
        if q.iter().any(|p| !(p[0].is_finite() && p[1].is_finite())) {
            continue;
        }
        for i in 0..3 {
            let (a, c) = (q[i], q[(i + 1) % 3]);
            let n = (2.0 * (c[0] - a[0]).abs().max((c[1] - a[1]).abs()) / cell).ceil().max(1.0) as usize;
            for k in 0..=n {
                let f = k as f64 / n as f64;
                on[row(a[1] + (c[1] - a[1]) * f) * nx + col(a[0] + (c[0] - a[0]) * f)] = true;
            }
        }
        let e = bounds(q.into_iter());
        for j in row(e[1])..=row(e[3]) {
            crossings(&q, y0 + (j as f64 + 0.5) * cell, &mut xs);
            if let [l, r] = xs[..] {
                for i in col(l)..=col(r) {
                    let x = x0 + (i as f64 + 0.5) * cell;
                    if l <= x && x < r {
                        on[j * nx + i] = true;
                    }
                }
            }
        }
    }
    // fill: the outside flooded from the corner, what it does not reach is the plan, its yards with it
    let mut out: Vec<bool> = on.iter().map(|&v| !v && !fill).collect();
    let mut todo = if fill { vec![0usize] } else { Vec::new() };
    out[0] = true;
    while let Some(k) = todo.pop() {
        let (j, i) = (k / nx, k % nx);
        let near = [(j > 0, k.wrapping_sub(nx)), (j + 1 < ny, k + nx), (i > 0, k.wrapping_sub(1)), (i + 1 < nx, k + 1)];
        for (ok, m) in near {
            if ok && !on[m] && !out[m] {
                out[m] = true;
                todo.push(m);
            }
        }
    }
    let rows = (0..ny)
        .map(|j| {
            let mut runs = Vec::new();
            for i in 0..nx {
                let (here, left) = (!out[j * nx + i], i > 0 && !out[j * nx + i - 1]);
                if here != left {
                    runs.push(i as u32);
                }
            }
            runs // (the last column is outside: every run closed)
        })
        .collect();
    (x0, y0, cell, rows)
}

fn plan_area(p: &Plan) -> f64 {
    p.3.iter().flat_map(|r| r.chunks_exact(2)).map(|c| c[1].saturating_sub(c[0]) as u64).sum::<u64>() as f64 * p.2 * p.2
}

/// Overlap (area of both / area of either) of the plan turned by yaw degrees with the ring, their boxes' centres on
/// each other: threedmr.write_model stands a model by its box's centre.
fn score(plan: &Plan, ring: &[P], yaw: f64) -> f64 {
    let (x0, y0, cell, rows) = plan;
    let (am, ar) = (plan_area(plan), area(ring));
    if ring.len() < 3 || !(am > 0.0 && ar > 0.0 && ar.is_finite()) {
        return 0.0;
    }
    let (s, c) = yaw.to_radians().dsin_cos();
    let turned = bounds(rows.iter().enumerate().filter(|(_, r)| r.len() > 1).flat_map(|(j, r)| {
        [(r[0], j), (r[0], j + 1), (r[r.len() - 1], j), (r[r.len() - 1], j + 1)].map(|(i, j)| {
            let (x, y) = (x0 + i as f64 * cell, y0 + j as f64 * cell);
            [x * c - y * s, x * s + y * c]
        })
    }));
    let b = bounds(ring.iter().copied());
    let dx = (turned[0] + turned[2]) / 2.0 - (b[0] + b[2]) / 2.0;
    let dy = (turned[1] + turned[3]) / 2.0 - (b[1] + b[3]) / 2.0;
    let back: Vec<P> = ring
        .iter()
        .map(|p| {
            let (x, y) = (p[0] + dx, p[1] + dy);
            [x * c + y * s, y * c - x * s]
        })
        .collect();
    let mut both = 0u64;
    let mut xs = Vec::new();
    for (j, runs) in rows.iter().enumerate().filter(|(_, r)| r.len() > 1) {
        crossings(&back, y0 + (j as f64 + 0.5) * cell, &mut xs);
        for pair in xs.chunks_exact(2) {
            // (the cells whose centres lie in [pair[0], pair[1]))
            let lo = ((pair[0] - x0) / cell - 0.5).ceil().max(0.0) as u32;
            let hi = ((pair[1] - x0) / cell - 0.5).ceil().max(0.0) as u32;
            for run in runs.chunks_exact(2) {
                both += hi.min(run[1]).saturating_sub(lo.max(run[0])) as u64;
            }
        }
    }
    let both = both as f64 * cell * cell;
    both / (am + ar - both)
}

fn fit(plan: &Plan, ring: &[P], start: f64) -> (f64, f64) {
    let from = score(plan, ring, start);
    let n = 360 / STEP_DEG;
    let turns: Vec<i32> = (0..n).map(|k| k * STEP_DEG - 180 + STEP_DEG).collect(); // (-175 .. 180)
    let at: Vec<f64> = turns.iter().map(|&a| score(plan, ring, a as f64)).collect();
    let top = at.iter().copied().fold(0.0, f64::max);
    if top < MIN_FIT || top < from + MARGIN {
        return (start, from);
    }
    let m = turns.len();
    let mut best: Option<usize> = None;
    for i in 0..m {
        if at[i] >= top - SAME && at[i] >= at[(i + 1) % m] && at[i] >= at[(i + m - 1) % m] {
            // (the smallest turn; of two opposite ones the better, then the positive)
            let better = best.is_none_or(|b| {
                (turns[i].abs(), -at[i], -turns[i]) < (turns[b].abs(), -at[b], -turns[b])
            });
            if better {
                best = Some(i);
            }
        }
    }
    best.map_or((start, from), |i| (turns[i] as f64, at[i]))
}

fn cover(plan: &Plan, ring: &[P]) -> f64 {
    let (x0, y0, cell, rows) = plan;
    let b = bounds(ring.iter().copied());
    if ring.len() < 3 || !(b[2] > b[0] && b[3] > b[1]) {
        return 0.0;
    }
    let (sx, sy) = ((b[2] - b[0]) / COVER_N as f64, (b[3] - b[1]) / COVER_N as f64);
    let (mut all, mut under) = (0u32, 0u32);
    let mut xs = Vec::new();
    for j in 0..COVER_N {
        let y = b[1] + (j as f64 + 0.5) * sy;
        crossings(ring, y, &mut xs);
        let v = (y - y0) / cell;
        let row = if v >= 0.0 { rows.get(v as usize) } else { None };
        for i in 0..COVER_N {
            let x = b[0] + (i as f64 + 0.5) * sx;
            if !xs.chunks_exact(2).any(|p| p[0] <= x && x < p[1]) {
                continue;
            }
            all += 1;
            let u = (x - x0) / cell;
            if u >= 0.0 && row.is_some_and(|r| r.chunks_exact(2).any(|c| (c[0]..c[1]).contains(&(u as u32)))) {
                under += 1;
            }
        }
    }
    if all == 0 { 0.0 } else { under as f64 / all as f64 }
}

/// The model's own building among the outlines near it (nearest first) and whether the model's position (the origin)
/// is inside it: the first that holds the position and is about the model's size (SIZE), so not a kiosk in its yard;
/// else the first of its size no farther off than the model is long; else the first that holds the position.
fn own_outline(plan: &Plan, rings: &[Vec<P>]) -> Option<(usize, bool)> {
    let am = plan_area(plan);
    let sized = |r: &[P]| (am * SIZE..=am / SIZE).contains(&area(r));
    let holds = |r: &[P]| {
        let mut xs = Vec::new();
        crossings(r, 0.0, &mut xs);
        xs.chunks_exact(2).any(|p| p[0] <= 0.0 && 0.0 < p[1])
    };
    let long = plan.2 * GRID as f64;
    let near = |r: &[P]| {
        let b = bounds(r.iter().copied());
        ((b[0] + b[2]) / 2.0).dhypot((b[1] + b[3]) / 2.0) <= long
    };
    let find = |f: &dyn Fn(&[P]) -> bool| rings.iter().position(|r| f(r));
    find(&|r| holds(r) && sized(r))
        .map(|i| (i, true))
        .or_else(|| find(&|r| sized(r) && near(r)).map(|i| (i, false)))
        .or_else(|| find(&holds).map(|i| (i, true)))
}

/// The closed rings the ways make end to end, in the ways' order, each without its repeated last node.
fn join(ways: &[Vec<i64>]) -> Vec<Vec<i64>> {
    let mut left: Vec<Vec<i64>> = ways.iter().filter(|w| w.len() > 1).cloned().collect();
    let mut out = Vec::new();
    while !left.is_empty() {
        let mut ring = left.remove(0);
        while ring[0] != ring[ring.len() - 1] {
            let end = ring[ring.len() - 1];
            let Some(k) = left.iter().position(|w| w[0] == end || w[w.len() - 1] == end) else { break };
            let mut w = left.remove(k);
            if w[0] != end {
                w.reverse();
            }
            ring.extend_from_slice(&w[1..]);
        }
        if ring[0] == ring[ring.len() - 1] && ring.len() > 3 {
            ring.pop();
            out.push(ring);
        }
    }
    out
}

/// model_silhouette(xy (n, 2), tris (m, 3), fill) -> (x0, y0, cell, rows): the mesh's plan (Plan), its yards filled
/// or not.
#[pyfunction]
pub fn model_silhouette(py: Python<'_>, xy: PyReadonlyArray2<'_, f64>, tris: PyReadonlyArray2<'_, i64>, fill: bool)
                        -> PyResult<Plan> {
    let p = points(&xy)?;
    if tris.shape()[1] != 3 {
        return Err(PyValueError::new_err("triangles (m, 3) wanted"));
    }
    let mut t = Vec::with_capacity(tris.shape()[0]);
    for r in tris.as_array().rows() {
        let q = [r[0], r[1], r[2]];
        if q.iter().any(|&i| i < 0 || i as usize >= p.len()) {
            return Err(PyValueError::new_err("a triangle's vertex is not there"));
        }
        t.push(q.map(|i| i as usize));
    }
    Ok(py.detach(|| silhouette(&p, &t, fill)))
}

/// model_fit_score(plan, ring (k, 2), yaw) -> the overlap 0..1 of the plan turned by yaw degrees with the ring.
#[pyfunction]
pub fn model_fit_score(plan: Plan, ring: PyReadonlyArray2<'_, f64>, yaw: f64) -> PyResult<f64> {
    Ok(score(&plan, &points(&ring)?, yaw))
}

/// model_fit_yaw(plan, ring (k, 2), start) -> (yaw, overlap): the turn that lays the plan on the ring, start unless
/// another is clearly better (MIN_FIT, MARGIN).
#[pyfunction]
pub fn model_fit_yaw(py: Python<'_>, plan: Plan, ring: PyReadonlyArray2<'_, f64>, start: f64) -> PyResult<(f64, f64)> {
    let r = points(&ring)?;
    Ok(py.detach(|| fit(&plan, &r, start)))
}

/// model_own_outline(plan, [ring (k, 2), ...]) -> (index or None, holds): own_outline.
#[pyfunction]
pub fn model_own_outline(plan: Plan, rings: Vec<PyReadonlyArray2<'_, f64>>) -> PyResult<(Option<usize>, bool)> {
    let r = rings.iter().map(points).collect::<PyResult<Vec<_>>>()?;
    let got = own_outline(&plan, &r);
    Ok((got.map(|g| g.0), got.is_some_and(|g| g.1)))
}

/// model_cover(plan, ring (k, 2)) -> the share 0..1 of the ring's area under the plan (both in the plan's frame).
#[pyfunction]
pub fn model_cover(plan: Plan, ring: PyReadonlyArray2<'_, f64>) -> PyResult<f64> {
    Ok(cover(&plan, &points(&ring)?))
}

/// osm_join_ways([[node id, ...] per way]) -> [[node id, ...] per closed ring] (join).
#[pyfunction]
pub fn osm_join_ways(ways: Vec<Vec<i64>>) -> Vec<Vec<i64>> {
    join(&ways)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fan(r: &[P]) -> Vec<[usize; 3]> {
        (1..r.len() - 1).map(|i| [0, i, i + 1]).collect()
    }

    fn turned(r: &[P], deg: f64) -> Vec<P> {
        let (s, c) = deg.to_radians().dsin_cos();
        r.iter().map(|p| [p[0] * c - p[1] * s, p[0] * s + p[1] * c]).collect()
    }

    fn pentagon(r: f64) -> Vec<P> {
        (0..5).map(|k| { let (s, c) = (k as f64 * 72.0f64).to_radians().dsin_cos(); [r * c, r * s] }).collect()
    }

    #[test]
    fn a_plan_lies_on_its_own_outline() {
        let p = pentagon(200.0);
        let plan = silhouette(&p, &fan(&p), true);
        assert!((plan_area(&plan) / area(&p) - 1.0).abs() < 0.03);
        assert!(score(&plan, &p, 0.0) > 0.95);
        assert_eq!(fit(&plan, &p, 0.0).0, 0.0);
    }

    #[test]
    fn a_pentagon_is_turned_the_short_way_round() {
        let p = pentagon(200.0);
        let plan = silhouette(&turned(&p, -30.0), &fan(&p), true);
        assert_eq!(fit(&plan, &p, 0.0).0, 30.0);
    }

    #[test]
    fn a_rectangle_across_its_outline_is_turned_a_quarter() {
        let r = [[-30.0, -8.0], [30.0, -8.0], [30.0, 8.0], [-30.0, 8.0]];
        let plan = silhouette(&r, &fan(&r), true);
        assert_eq!(fit(&plan, &turned(&r, 90.0), 0.0).0, 90.0);
        assert_eq!(fit(&plan, &r, 0.0).0, 0.0);
        // a building of another size settles nothing
        let small = r.map(|p| [p[0] / 4.0, p[1] / 4.0]);
        assert_eq!(fit(&plan, &turned(&small, 40.0), 0.0).0, 0.0);
    }

    #[test]
    fn a_yard_is_filled_and_covers_what_stands_in_it() {
        let o = [[0.0, 0.0], [40.0, 0.0], [40.0, 40.0], [0.0, 40.0], [10.0, 10.0], [30.0, 10.0], [30.0, 30.0], [10.0, 30.0]];
        let t: Vec<[usize; 3]> = (0..4).flat_map(|i| { let j = (i + 1) % 4; [[i, j, 4 + j], [i, 4 + j, 4 + i]] }).collect();
        let plan = silhouette(&o, &t, true);
        let sq = |x: f64, y: f64, a: f64| [[x, y], [x + a, y], [x + a, y + a], [x, y + a]];
        assert_eq!(cover(&plan, &sq(18.0, 18.0, 4.0)), 1.0);
        assert_eq!(cover(&silhouette(&o, &t, false), &sq(18.0, 18.0, 4.0)), 0.0);
        assert_eq!(cover(&plan, &sq(50.0, 0.0, 10.0)), 0.0);
        assert!((cover(&plan, &sq(35.0, 10.0, 10.0)) - 0.5).abs() < 0.05);
    }

    #[test]
    fn the_own_outline_is_the_one_of_its_size() {
        let p = pentagon(200.0);
        let plan = silhouette(&p, &fan(&p), true);
        let sq = |x: f64, a: f64| vec![[x - a, -a], [x + a, -a], [x + a, a], [x - a, a]];
        assert_eq!(own_outline(&plan, &[sq(0.0, 12.0), p.clone()]), Some((1, true)));
        assert_eq!(own_outline(&plan, &[sq(0.0, 12.0), sq(350.0, 150.0)]), Some((1, false)));
        assert_eq!(own_outline(&plan, &[sq(0.0, 12.0), sq(900.0, 150.0)]), Some((0, true)));
        assert_eq!(own_outline(&plan, &[sq(90.0, 12.0)]), None);
    }

    #[test]
    fn ways_join_whatever_way_they_run() {
        assert_eq!(join(&[vec![1, 2, 3], vec![1, 5, 4, 3]]), vec![vec![1, 2, 3, 4, 5]]);
        assert_eq!(join(&[vec![1, 2, 3, 1], vec![7, 8, 9]]), vec![vec![1, 2, 3]]);
    }

    #[test]
    fn nothing_from_nothing() {
        let plan = silhouette(&[], &[], true);
        assert!(plan.3.is_empty());
        assert_eq!(score(&plan, &pentagon(1.0), 0.0), 0.0);
        assert_eq!(cover(&plan, &pentagon(1.0)), 0.0);
    }
}
