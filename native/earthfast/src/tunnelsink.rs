//! (BNE_ROADSYS=surface) A dry tunnel under flat ground entered below the street: its portals sunk to the depth its box
//! needs, the road down to them outside the mapped tunnel.
//!
//! The map ends an underpass where its roof does. The elevation shows the street there, so the floor started at the
//! street and all of the way down lay inside the mapped tunnel, an open trench through whatever the tunnel was mapped
//! to pass under (tunnelchain::Roof keeps the streets whole, at the price of no underpass where the tunnel is short).
//! The mapped road outside the portal is the real ramp: where it has the length for one before anything on the ground
//! meets it, the ramp goes there.
//!
//! tunnel_sink_wanted: does this end need it; tunnel_sink_ways: the ways out along the map's roads and how far each is
//! clear; tunnel_sink_ramps: the ramps. The grading lays them on the road plans as it does an underwater tunnel's
//! (tunnel_approach_apply). Pure: comparisons, IEEE products, sums and sqrt only.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;
use crate::tunnelapproach::{approach_walks, dist, lines_of, nearest};

/// m along a way out between the reads of another road's line
const READ_M: f64 = 2.0;
/// m past another road's carriageway a ramp may begin
const CLEAR_M: f64 = 1.0;
/// m the two carriageways of roads running side by side may overlap: the widths are mostly the class's, not the map's, and
/// a frontage road drawn that much into an underpass's ramp (Bucharest's Obor, Dubai) is beside it on the ground
const SIDE_M: f64 = 2.0;
/// m of a mapped level road past a ramp's foot, over which the grading eases back to the road's own height
const TAIL_M: f64 = 48.0;
/// m a ramp's grade is read over
const GRADE_RUN_M: f64 = 12.0;

/// Is the ground over a tunnel level from its portal on: no more than `rise` over the portal's within `look` m of it
/// (a tunnel into a hill has its cover soon), the ground beside it (sl, sr) within flat_m of it for at least half of
/// that, and no road on the ground beside it past its first `join` m (tunnelchain::HELD)? s, g from the portal inwards.
pub fn sink_wanted(s: &[f64], g: &[f64], sl: &[f64], sr: &[f64], look: f64, rise: f64, flat_m: f64, join: f64) -> bool {
    let n = s.len();
    if n < 2 || g.len() != n || sl.len() != n || sr.len() != n || !g[0].is_finite() {
        return false;
    }
    let (mut flat, mut all) = (0usize, 0usize);
    for i in 0..n {
        let at = s[i] - s[0];
        if at > look {
            break;
        }
        if !g[i].is_finite() || g[i] - g[0] > rise {
            return false;
        }
        if sl[i] == f64::INFINITY || sr[i] == f64::INFINITY {
            if at > join {
                return false;
            }
            continue;
        }
        all += 1;
        if (sl[i] - g[i]).abs() < flat_m && (sr[i] - g[i]).abs() < flat_m {
            flat += 1;
        }
    }
    all > 0 && 2 * flat >= all
}

/// How far along each way out (approach_walks' answer, its portal put before it) nothing on the ground is in a ramp's
/// way: another road's line whose carriageway (its half width) meets the way's own (half), crossing it, joining it or
/// beside it. A road that another portal's way out runs along, side by side with this one, is that tunnel's other
/// carriageway and goes down with it: the second answer, the pairs (portal, the other) that hold only together.
pub fn clear_runs(portals: &[[f64; 6]], ways: &[(Vec<[f64; 2]>, Vec<usize>)], lines: &[Vec<[f64; 2]>], halves: &[f64],
                  cos_par: f64) -> (Vec<f64>, Vec<(usize, usize)>) {
    let mut runs = Vec::with_capacity(ways.len());
    let mut pairs = Vec::new();
    for (q, (pts, along)) in ways.iter().enumerate() {
        let half = portals[q][5];
        let mut path = vec![[portals[q][0], portals[q][1]]];
        path.extend_from_slice(pts);
        if path.len() < 2 {
            runs.push(0.0);
            continue;
        }
        let mut arc = vec![0.0f64; path.len()];
        for k in 1..path.len() {
            arc[k] = arc[k - 1] + dist(path[k - 1], path[k]);
        }
        let mut bx = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        for v in &path {
            bx = [bx[0].min(v[0]), bx[1].min(v[1]), bx[2].max(v[0]), bx[3].max(v[1])];
        }
        let mut run = *arc.last().unwrap();
        for (li, l) in lines.iter().enumerate() {
            if along.contains(&li) || l.len() < 2 {
                continue;
            }
            let tol = half + halves[li];
            let twin = ways.iter().enumerate().find(|(o, w)| *o != q && w.1.contains(&li)).map(|w| w.0);
            for w in l.windows(2) {
                let (a, b) = (w[0], w[1]);
                if a[0].min(b[0]) > bx[2] + tol || a[0].max(b[0]) < bx[0] - tol || a[1].min(b[1]) > bx[3] + tol
                    || a[1].max(b[1]) < bx[1] - tol {
                    continue;
                }
                let sl = dist(a, b);
                if !(sl > 0.0) {
                    continue;
                }
                let m = (sl / READ_M).ceil().max(1.0) as usize;
                for i in 0..=m {
                    let t = i as f64 / m as f64;
                    let p = [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
                    let Some((d, k, tc, t0, _)) = nearest(&path, p) else { continue };
                    if d >= tol || (k == 0 && t0 < 0.0) || (k + 2 == path.len() && t0 > 1.0) {
                        continue;       // (clear of it; over the tunnel; past the way's end)
                    }
                    let (c, e) = (path[k], path[k + 1]);
                    let cs = ((b[0] - a[0]) * (e[0] - c[0]) + (b[1] - a[1]) * (e[1] - c[1])) / (sl * dist(c, e));
                    if let Some(o) = twin.filter(|_| cs.abs() >= cos_par) {
                        if !pairs.contains(&(q, o)) {
                            pairs.push((q, o));
                        }
                        continue;
                    }
                    if cs.abs() >= cos_par && d >= tol - SIDE_M {
                        continue;
                    }
                    let at = arc[k] + tc * dist(c, e);
                    run = run.min((at - halves[li] - CLEAR_M).max(0.0));
                }
            }
        }
        runs.push(run);
    }
    (runs, pairs)
}

/// One portal's ramp: its depth under the road's own surface g at each of the way's samples (step m apart from the
/// portal on), or None: no room. `need` deep at the portal, or as little as `least` where only that fits in `run`; no
/// steeper than `grade`, or up to `most` where only that fits; level at both its ends, its grade let in over `ease` m.
pub fn ramp(g: &[f64], step: f64, run: f64, need: f64, least: f64, grade: f64, most: f64, ease: f64) -> Option<Vec<f64>> {
    if g.len() < 2 || !(step > 0.0) || g.iter().any(|v| !v.is_finite()) {
        return None;
    }
    let run = run.min((g.len() - 1) as f64 * step);
    let (depth, gr) = [(need, grade), (need, most), (least, most)].into_iter()
        .find(|&(d, gr)| d / gr >= ease && d / gr + ease <= run)?;
    // (as gently as the run lets it between the two)
    let gr = (depth / (run - ease)).clamp(grade.min(gr), gr);
    let total = depth / gr + ease;
    let down = |x: f64| -> f64 {
        // the fall from the foot of the ramp, x m along it from either end (both ends alike)
        if x <= 0.0 { 0.0 } else if x < ease { gr * x * x / (2.0 * ease) } else { gr * (x - ease / 2.0) }
    };
    let drop: Vec<f64> = (0..g.len()).map(|i| {
        let x = i as f64 * step;            // (from the portal)
        let up = total - x;                 // (from the street)
        if up <= 0.0 { 0.0 } else if up <= total - ease { down(up) } else { depth - down(x) }
    }).collect();
    let k = ((GRADE_RUN_M / step).round() as usize).max(1);
    let z: Vec<f64> = g.iter().zip(&drop).map(|(a, b)| a - b).collect();
    let last = (total / step).ceil() as usize;
    if (0..z.len().saturating_sub(k)).take(last)
        .any(|i| (z[i + k] - z[i]).abs() > (most + 0.02) * k as f64 * step) {
        return None;
    }
    Some(drop)
}

/// sink_wanted for Python. prm: [look, rise, flat_m, join].
#[pyfunction]
pub fn tunnel_sink_wanted(s: PyReadonlyArray1<'_, f64>, g: PyReadonlyArray1<'_, f64>, side_l: PyReadonlyArray1<'_, f64>,
                          side_r: PyReadonlyArray1<'_, f64>, last: bool, prm: [f64; 4]) -> PyResult<bool> {
    let turn = |v: &[f64]| -> Vec<f64> { if last { v.iter().rev().copied().collect() } else { v.to_vec() } };
    let s = s.as_slice()?;
    let from: Vec<f64> = if last { s.iter().rev().map(|v| s[s.len() - 1] - v).collect() } else { s.to_vec() };
    Ok(sink_wanted(&from, &turn(g.as_slice()?), &turn(side_l.as_slice()?), &turn(side_r.as_slice()?), prm[0], prm[1],
                   prm[2], prm[3]))
}

/// The ways out of the portals ([px, py, ox, oy, step, half width] each) along the ground lines (xy flat, starts n + 1
/// offsets in points, halves their half widths): (the ways' samples flat, k + 1 offsets in samples, the length each is
/// clear for (clear_runs), the pairs flat). prm: [reach, join_m, node_m, cos_par].
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn tunnel_sink_ways<'py>(py: Python<'py>, portals: PyReadonlyArray1<'py, f64>, xy: PyReadonlyArray1<'py, f64>,
                             starts: PyReadonlyArray1<'py, i64>, halves: PyReadonlyArray1<'py, f64>, prm: [f64; 4])
                             -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>,
                                          Bound<'py, PyArray1<i64>>)> {
    let pr: Vec<[f64; 6]> = portals.as_slice()?.chunks_exact(6).map(|c| [c[0], c[1], c[2], c[3], c[4], c[5]]).collect();
    let lines = lines_of(xy.as_slice()?, starts.as_slice()?);
    let halves = halves.as_slice()?;
    if halves.len() != lines.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_sink_ways: a half width per line"));
    }
    let short: Vec<[f64; 5]> = pr.iter().map(|p| [p[0], p[1], p[2], p[3], p[4]]).collect();
    let ways = approach_walks(&short, &lines, prm[0], prm[1], prm[2], prm[3]);
    let (runs, pairs) = clear_runs(&pr, &ways, &lines, halves, prm[3]);
    let mut flat = Vec::new();
    let mut offs = vec![0i64];
    for (l, _) in &ways {
        for v in l {
            flat.extend_from_slice(v);
        }
        offs.push(offs.last().unwrap() + l.len() as i64);
    }
    let pairs: Vec<i64> = pairs.iter().flat_map(|&(a, b)| [a as i64, b as i64]).collect();
    Ok((flat.into_pyarray(py), offs.into_pyarray(py), runs.into_pyarray(py), pairs.into_pyarray(py)))
}

/// The portals' ramps over the ways of tunnel_sink_ways, each way's samples with its portal before them (xy flat,
/// starts k + 1 offsets in samples, g the road's own surface at each): per portal its depth (0: none, no room for it or
/// for one it holds only together with), and the ramps with a level tail TAIL_M past the way's end, as flat xy, heights,
/// surface and offsets. prm: [need, least, grade, most, ease].
#[pyfunction]
#[allow(clippy::type_complexity)]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_sink_ramps<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                              g: PyReadonlyArray1<'py, f64>, steps: PyReadonlyArray1<'py, f64>,
                              runs: PyReadonlyArray1<'py, f64>, pairs: PyReadonlyArray1<'py, i64>, prm: [f64; 5])
                              -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>,
                                           Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>)> {
    let ways = lines_of(xy.as_slice()?, starts.as_slice()?);
    let (g, steps, runs, starts) = (g.as_slice()?, steps.as_slice()?, runs.as_slice()?, starts.as_slice()?);
    if steps.len() != ways.len() || runs.len() != ways.len() || g.len() != ways.iter().map(Vec::len).sum::<usize>() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_sink_ramps: arrays do not fit"));
    }
    let pairs: Vec<(usize, usize)> = pairs.as_slice()?.chunks_exact(2).map(|c| (c[0] as usize, c[1] as usize)).collect();
    let mut got: Vec<Option<Vec<f64>>> = (0..ways.len())
        .map(|q| ramp(&g[starts[q] as usize..starts[q + 1] as usize], steps[q], runs[q], prm[0], prm[1], prm[2], prm[3],
                      prm[4]))
        .collect();
    together(&mut got, &pairs);
    let (mut depth, mut oxy, mut oz, mut og, mut offs) = (Vec::new(), Vec::new(), Vec::new(), Vec::new(), vec![0i64]);
    for (q, drop) in got.iter().enumerate() {
        depth.push(drop.as_ref().map_or(0.0, |d| d[0]));
        if let Some(d) = drop {
            let (w, gs) = (&ways[q], &g[starts[q] as usize..starts[q + 1] as usize]);
            for i in 0..w.len() {
                oxy.extend_from_slice(&w[i]);
                oz.push(gs[i] - d[i]);
                og.push(gs[i]);
            }
            let n = w.len();
            let (a, b) = (w[n - 2], w[n - 1]);
            let l = dist(a, b).max(1e-9);
            oxy.extend_from_slice(&[b[0] + (b[0] - a[0]) / l * TAIL_M, b[1] + (b[1] - a[1]) / l * TAIL_M]);
            oz.push(gs[n - 1] - d[n - 1]);
            og.push(gs[n - 1]);
        }
        offs.push(oz.len() as i64);
    }
    Ok((depth.into_pyarray(py), oxy.into_pyarray(py), oz.into_pyarray(py), og.into_pyarray(py), offs.into_pyarray(py)))
}

/// A portal whose ramp holds only together with one that has none has none either, until nothing changes.
fn together(got: &mut [Option<Vec<f64>>], pairs: &[(usize, usize)]) {
    loop {
        let mut again = false;
        for &(a, b) in pairs {
            if a < got.len() && b < got.len() && got[a].is_some() && got[b].is_none() {
                got[a] = None;
                again = true;
            }
        }
        if !again {
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const COS: f64 = 0.866;

    fn way(lines: &[Vec<[f64; 2]>], halves: &[f64], portals: &[[f64; 6]]) -> (Vec<f64>, Vec<(usize, usize)>) {
        let short: Vec<[f64; 5]> = portals.iter().map(|p| [p[0], p[1], p[2], p[3], p[4]]).collect();
        let ways = approach_walks(&short, lines, 130.0, 2.0, 1.0, COS);
        clear_runs(portals, &ways, lines, halves, COS)
    }

    #[test]
    fn a_ramp_runs_from_the_street_to_the_depth_within_its_grade() {
        let g = vec![10.0; 40];
        let d = ramp(&g, 4.0, 150.0, 6.5, 6.0, 0.06, 0.08, 16.0).unwrap();
        assert!((d[0] - 6.5).abs() < 1e-9 && d[32] == 0.0, "{d:?}");
        assert!(d.windows(2).all(|w| w[0] >= w[1] && w[0] - w[1] <= 0.06 * 4.0 + 1e-9), "{d:?}");
        // a short way: steeper, then not so deep, then none
        let d = ramp(&g, 4.0, 100.0, 6.5, 6.0, 0.06, 0.08, 16.0).unwrap();
        assert!((d[0] - 6.5).abs() < 1e-9 && d[25] == 0.0 && d.windows(2).all(|w| w[0] - w[1] <= 0.08 * 4.0 + 1e-9));
        assert!((ramp(&g, 4.0, 93.0, 6.5, 6.0, 0.06, 0.08, 16.0).unwrap()[0] - 6.0).abs() < 1e-9);
        assert!(ramp(&g, 4.0, 80.0, 6.5, 6.0, 0.06, 0.08, 16.0).is_none());
    }

    #[test]
    fn a_road_across_the_way_ends_it_and_the_other_carriageway_does_not() {
        let own = vec![[0.0, 0.0], [200.0, 0.0]];
        let p = [0.0, 0.0, 1.0, 0.0, 4.0, 4.0];
        let (r, _) = way(&[own.clone()], &[4.0], &[p]);
        assert!(r[0] >= 128.0, "{r:?}");
        // a street across it at 70 m, a slip road off it at 50 m, a street over the tunnel behind the portal
        let cross = vec![[70.0, -50.0], [70.0, 50.0]];
        let (r, _) = way(&[own.clone(), cross], &[4.0, 3.0], &[p]);
        assert!((r[0] - 66.0).abs() < 1e-6, "{r:?}");
        let slip = vec![[50.0, 0.0], [90.0, 20.0]];
        let (r, _) = way(&[own.clone(), slip], &[4.0, 3.0], &[p]);
        assert!((r[0] - 46.0).abs() < 1e-6, "{r:?}");
        let over = vec![[-6.0, -50.0], [-6.0, 50.0]];
        let (r, _) = way(&[own.clone(), over], &[4.0, 3.0], &[p]);
        assert!(r[0] >= 128.0, "{r:?}");
        // a frontage road, its edge a little over this one's
        let side = vec![[0.0, 6.5], [200.0, 6.5]];
        let (r, _) = way(&[own.clone(), side], &[4.0, 4.0], &[p]);
        assert!(r[0] >= 128.0, "{r:?}");
        // the other carriageway, half in this one: a street, then a tunnel's way out as well
        let other = vec![[0.0, 5.0], [200.0, 5.0]];
        let (r, pairs) = way(&[own.clone(), other.clone()], &[4.0, 4.0], &[p]);
        assert!(r[0] == 0.0 && pairs.is_empty(), "{r:?}");
        let (r, pairs) = way(&[own, other], &[4.0, 4.0], &[p, [0.0, 5.0, 1.0, 0.0, 4.0, 4.0]]);
        assert!(r[0] >= 128.0 && r[1] >= 128.0 && pairs == [(0, 1), (1, 0)], "{r:?} {pairs:?}");
        let mut got = vec![Some(vec![6.5]), None];
        together(&mut got, &pairs);
        assert!(got[0].is_none());
    }

    #[test]
    fn a_portal_is_sunk_under_level_ground_alone() {
        let s: Vec<f64> = (0..20).map(|i| i as f64 * 4.0).collect();
        let flat = vec![5.0; 20];
        let want = |g: &[f64], l: &[f64], r: &[f64]| sink_wanted(&s, g, l, r, 60.0, 4.0, 2.0, 8.0);
        assert!(want(&flat, &flat, &flat));
        let hill: Vec<f64> = s.iter().map(|v| 5.0 + 0.2 * v).collect();
        assert!(!want(&hill, &hill, &hill));
        let bank = vec![12.0; 20];
        assert!(!want(&flat, &bank, &flat) && !want(&flat, &bank, &bank));
        // a road on the ground beside it: at the portal, then on into the tunnel
        let mut held = flat.clone();
        held[0] = f64::INFINITY;
        assert!(want(&flat, &held, &held));
        held[5] = f64::INFINITY;
        assert!(!want(&flat, &held, &held));
    }
}
