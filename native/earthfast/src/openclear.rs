//! grading: the lanes of a road in a cut, clear of the ground kept over a roofed tunnel beside it.
//!
//! The ground over a covered tunnel stays ungraded some metres past its road (grading.TUNNEL_KEEP_M). Where two bores run
//! side by side and one is still in the open beside the other's roof, that strip reached into the open one's lanes and
//! stood there as a wall (Freiburg's Schuetzenalleetunnel, 4-6 m over the road before its mouths; GitHub #1744, #534).
//! Comparisons, IEEE products and sums only: the same on every machine.
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1, PyReadwriteArray2};
use pyo3::prelude::*;

use crate::pointgrid::{Box4, PointGrid};

/// One road's segment as graded: its ends, their heights, its carriageway's half width.
pub struct Seg {
    pub a: [f64; 2],
    pub b: [f64; 2],
    pub za: f64,
    pub zb: f64,
    pub half: f64,
}

/// The roofed tunnel at a point: its floor's height and the nearest point of its line (none near: floor -inf).
#[derive(Clone, Copy)]
pub struct Under {
    pub floor: f64,
    pub foot: [f64; 2],
}

/// A road no higher than this over the tunnel's floor lies beside the tunnel, whatever the ground's height: a street over
/// it stands on its roof. (Not a road whose line lies in the tunnel's own width: it shares the tunnel's place on the map.)
const BESIDE_M: f64 = 2.5;
/// (m the map's lines may be off for that)
const LINE_M: f64 = 0.5;
/// ... and no higher than this: its lanes are cleared over the tunnel's own roof as well (the map draws the two nearer than
/// they are wide), WIDE_M past them (the terrain's squares slope down from the next point kept), but for CORE_M either side
/// of the tunnel's line, and only where the road's whole half width fits beside BESIDE_CORE_M of it. Lines two half widths
/// apart or more are not nearer than they are wide: the roof's edge there is the portal's own ground (GitHub #84).
const LEVEL_M: f64 = 0.3;
/// ... nor deeper under it than this: beside a road well below the tunnel the roof's edge holds the tunnel's own side
/// (Paris's Porte Maillot, 2.6 m: a drop of 5 m at the edge of the road).
const LOWER_M: f64 = 1.0;
/// ... but to here for the points nearer to the road's line than to the tunnel's.
const LOWER_NEAR_M: f64 = 2.0;
const WIDE_M: f64 = 1.0;
const CORE_M: f64 = 3.0;
const BESIDE_CORE_M: f64 = 2.0;

/// keep (per point: the ground over a tunnel stays there, base) without the points on the carriageway (+ clear) of a
/// road more than drop under the ground. Kept all the same: a point on another road within drop of the ground or over
/// it (a street over the tunnel), a point over the roofed road itself (roof), and every point of a segment whose own
/// carriageway reaches over the roofed road (one road mapped over the other: half its width would be a cliff). A road at
/// the level of the tunnel (under, BESIDE_M) is beside it at any depth: where the ground falls to such a road, a ridge a
/// metre wide and up to 2.5 m high stood across the lanes (Baltimore's Harbor Tunnel). Pure.
#[allow(clippy::too_many_arguments)]
pub fn clear_lanes(keep: &mut [bool], pts: &[[f64; 2]], base: &[f64], roof: &[bool], under_: &[Under], segs: &[Seg], clear: f64, drop: f64) {
    let mut idx: Vec<usize> = (0..pts.len()).filter(|&i| keep[i] && pts[i][0].is_finite() && pts[i][1].is_finite()).collect();
    idx.sort_by(|&p, &q| pts[p][0].total_cmp(&pts[q][0]).then(p.cmp(&q)));
    let east: Vec<f64> = idx.iter().map(|&i| pts[i][0]).collect();
    let (mut low, mut high) = (vec![false; pts.len()], vec![false; pts.len()]);
    let mut level = vec![false; pts.len()];
    let mut under: Vec<usize> = Vec::new();
    for g in segs {
        let narrow = g.half + clear;
        let r = narrow + WIDE_M;
        let d = [g.b[0] - g.a[0], g.b[1] - g.a[1]];
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        let from = east.partition_point(|&v| v < g.a[0].min(g.b[0]) - r);
        let to = east.partition_point(|&v| v <= g.a[0].max(g.b[0]) + r);
        let (n0, n1) = (g.a[1].min(g.b[1]) - r, g.a[1].max(g.b[1]) + r);
        let mut over_roof = false;
        under.clear();
        for &i in &idx[from..to.max(from)] {
            let p = pts[i];
            if !(p[1] >= n0 && p[1] <= n1) {
                continue;
            }
            let u = (((p[0] - g.a[0]) * d[0] + (p[1] - g.a[1]) * d[1]) / l2).clamp(0.0, 1.0);
            let (x, y) = (p[0] - g.a[0] - u * d[0], p[1] - g.a[1] - u * d[1]);
            let off = (x * x + y * y).sqrt();
            if off > r {
                continue;
            }
            let (z, tube) = (g.za + u * (g.zb - g.za), under_[i]);
            let m = |q: [f64; 2]| ((q[0] - tube.foot[0]) * (q[0] - tube.foot[0]) + (q[1] - tube.foot[1]) * (q[1] - tube.foot[1])).sqrt();
            let apart = m([p[0] - x, p[1] - y]);
            let beside = apart >= g.half - LINE_M;
            let mapped_into = apart >= g.half + BESIDE_CORE_M && apart < 2.0 * g.half + clear;
            let lower = if m(p) > off { LOWER_NEAR_M } else { LOWER_M };
            if z <= tube.floor + LEVEL_M && z >= tube.floor - lower && z < base[i] && m(p) >= CORE_M && mapped_into {
                level[i] = true;
                continue;
            }
            if off > narrow {
                continue;
            }
            if z >= base[i] - drop && !(beside && (tube.floor - LOWER_M..=tube.floor + BESIDE_M).contains(&z)) {
                high[i] = true;
            } else {
                over_roof |= roof[i];
                under.push(i);
            }
        }
        if !over_roof {
            for &i in &under {
                low[i] = true;
            }
        }
    }
    for i in idx {
        if (low[i] && !roof[i] || level[i]) && !high[i] {
            keep[i] = false;
        }
    }
}

/// clear_lanes on keep in place. e, n, base, roof: per point; a, b, za, zb, half: per graded segment (PlanPack's).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_clear_lanes(py: Python<'_>, mut keep: PyReadwriteArray1<'_, bool>, e: PyReadonlyArray1<'_, f64>, n: PyReadonlyArray1<'_, f64>,
                          base: PyReadonlyArray1<'_, f64>, roof: PyReadonlyArray1<'_, bool>, floor: PyReadonlyArray1<'_, f64>,
                          foot: PyReadonlyArray2<'_, f64>, a: PyReadonlyArray2<'_, f64>,
                          b: PyReadonlyArray2<'_, f64>, za: PyReadonlyArray1<'_, f64>, zb: PyReadonlyArray1<'_, f64>,
                          half: PyReadonlyArray1<'_, f64>, clear: f64, drop: f64) {
    let pts: Vec<[f64; 2]> = e.as_array().iter().zip(n.as_array()).map(|(&x, &y)| [x, y]).collect();
    let base: Vec<f64> = base.as_array().to_vec();
    let roof: Vec<bool> = roof.as_array().to_vec();
    let under: Vec<Under> = floor.as_array().iter().zip(foot.as_array().rows()).map(|(&floor, f)| Under { floor, foot: [f[0], f[1]] }).collect();
    let (a, b) = (a.as_array(), b.as_array());
    let (za, zb, half) = (za.as_array(), zb.as_array(), half.as_array());
    let segs: Vec<Seg> = (0..za.len()).map(|k| Seg { a: [a[[k, 0]], a[[k, 1]]], b: [b[[k, 0]], b[[k, 1]]], za: za[k],
                                                     zb: zb[k], half: half[k] }).collect();
    let keep = keep.as_slice_mut().unwrap();
    crate::release(py, pts.len() * segs.len().max(1), || clear_lanes(keep, &pts, &base, &roof, &under, &segs, clear, drop));
}

/// The box round a line's points (k, ..), wider by r. (No finite point: no box holds anything.)
fn line_box<const W: usize>(line: &[[f64; W]], r: f64) -> Box4 {
    line.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY], |b, p| {
        [b[0].min(p[0] - r), b[1].min(p[1] - r), b[2].max(p[0] + r), b[3].max(p[1] + r)]
    })
}

/// mask: the points (e, n) over the line xy within hw of it, along it from keep_in inside its ends (points in mask
/// already stay). A point is in when any segment takes it: the same mask in any order. Pure.
pub fn over_line(mask: &mut [bool], e: &[f64], n: &[f64], xy: &[[f64; 2]], hw: f64, keep_in: f64) {
    if xy.len() < 2 {
        return;
    }
    let Some(grid) = PointGrid::new(e, n, line_box(xy, hw)) else { return };
    let seg: Vec<([f64; 2], f64, f64)> = xy.windows(2).map(|w| {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        (d, l2, l2.sqrt())
    }).collect();
    let total = seg.iter().fold(0.0, |s, g| s + g.2);
    let mut from = 0.0;
    for (w, &(d, l2, len)) in xy.windows(2).zip(&seg) {
        let (a, b) = (w[0], w[1]);
        let [lo_e, lo_n] = [a[0].min(b[0]) - hw, a[1].min(b[1]) - hw];
        let [hi_e, hi_n] = [a[0].max(b[0]) + hw, a[1].max(b[1]) + hw];
        grid.near([lo_e, lo_n, hi_e, hi_n], |i| {
            let (x, y) = (e[i], n[i]);
            if mask[i] || x < lo_e || x > hi_e || y < lo_n || y > hi_n {
                return;
            }
            let t = ((x - a[0]) * d[0] + (y - a[1]) * d[1]) / l2;
            if !(t > 0.0 && t < 1.0) {
                return;
            }
            let s = from + t * len;
            if !(s > keep_in && s < total - keep_in) {
                return;
            }
            mask[i] = ((x - a[0]) * d[1] - (y - a[1]) * d[0]).abs() / len <= hw;
        });
        from += len;
    }
}

/// (m past a tunnel's half width the points asked of the grid reach: the rounding of a segment's foot, 1e-9 m, is far
/// under it; each point's own distance decides)
const GRID_PAD_M: f64 = 1.0;

/// Into floor and foot (per point e, n; Under) the roofed tunnel l (its floor's line) for the points within hw of it,
/// none past its ends (the road's own tunnel ahead of it is not beside it): the lower floor where two lie there, the
/// first one where they are as low. Along the line the nearest segment, the first of two as near. Pure.
pub fn floor_under(floor: &mut [f64], foot: &mut [[f64; 2]], e: &[f64], n: &[f64], l: &[[f64; 3]], hw: f64) {
    let Some(grid) = PointGrid::new(e, n, line_box(l, hw + GRID_PAD_M)) else { return };
    let mut slot = vec![u32::MAX; e.len()];
    let mut best: Vec<(usize, f64, f64, [f64; 2])> = Vec::new();     // (the point, its distance squared, floor, foot)
    for k in 1..l.len() {
        let (a, d) = (l[k - 1], [l[k][0] - l[k - 1][0], l[k][1] - l[k - 1][1]]);
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        let (x0, x1) = (a[0].min(a[0] + d[0]) - hw, a[0].max(a[0] + d[0]) + hw);
        let (y0, y1) = (a[1].min(l[k][1]) - hw - GRID_PAD_M, a[1].max(l[k][1]) + hw + GRID_PAD_M);
        grid.near([x0, y0, x1, y1], |i| {
            if !(e[i] >= x0 && e[i] <= x1) {
                return;
            }
            let u = ((e[i] - a[0]) * d[0] + (n[i] - a[1]) * d[1]) / l2;
            if k == 1 && u < 0.0 || k + 1 == l.len() && u > 1.0 {
                return;
            }
            let u = u.clamp(0.0, 1.0);
            let (x, y) = (e[i] - a[0] - u * d[0], n[i] - a[1] - u * d[1]);
            let q = x * x + y * y;
            if !(q <= hw * hw) {
                return;
            }
            if slot[i] == u32::MAX {
                slot[i] = best.len() as u32;
                best.push((i, f64::INFINITY, 0.0, [0.0; 2]));
            }
            let b = &mut best[slot[i] as usize];
            if q < b.1 {
                *b = (i, q, a[2] + u * (l[k][2] - a[2]), [a[0] + u * d[0], a[1] + u * d[1]]);
            }
        });
    }
    for (i, q, z, at) in best {
        if q.is_finite() && (floor[i] == f64::NEG_INFINITY || z < floor[i]) {
            (floor[i], foot[i]) = (z, at);
        }
    }
}

/// over_line for one covered tunnel, or an UNGRADED road's carriageway (keep_in 0), into mask in place.
#[pyfunction]
pub fn over_tunnel(py: Python<'_>, mut mask: PyReadwriteArray1<'_, bool>, e: PyReadonlyArray1<'_, f64>, n: PyReadonlyArray1<'_, f64>,
                   xy: PyReadonlyArray2<'_, f64>, hw: f64, keep_in: f64) -> PyResult<()> {
    let line: Vec<[f64; 2]> = xy.as_array().rows().into_iter().map(|p| [p[0], p[1]]).collect();
    let (mask, e, n) = (mask.as_slice_mut()?, e.as_slice()?, n.as_slice()?);
    crate::release(py, e.len(), || over_line(mask, e, n, &line, hw, keep_in));
    Ok(())
}

/// floor_under for one roofed tunnel xyz, into floor and foot (k, 2) in place.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_floor_under(py: Python<'_>, mut floor: PyReadwriteArray1<'_, f64>, mut foot: PyReadwriteArray2<'_, f64>, e: PyReadonlyArray1<'_, f64>,
                          n: PyReadonlyArray1<'_, f64>, xyz: PyReadonlyArray2<'_, f64>, hw: f64) -> PyResult<()> {
    let line: Vec<[f64; 3]> = xyz.as_array().rows().into_iter().map(|p| [p[0], p[1], p[2]]).collect();
    let (floor, e, n) = (floor.as_slice_mut()?, e.as_slice()?, n.as_slice()?);
    let (foot, _) = foot.as_slice_mut()?.as_chunks_mut::<2>();
    crate::release(py, e.len(), || floor_under(floor, foot, e, n, &line, hw));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(segs: &[Seg]) -> Vec<(f64, bool)> {
        run_at(segs, f64::NEG_INFINITY, 10.0)
    }

    /// Points across x = 50 at y = -12..12 under ground at `ground` m, all kept; a roofed road along y = 8 (half 4).
    fn run_at(segs: &[Seg], floor: f64, ground: f64) -> Vec<(f64, bool)> {
        let pts: Vec<[f64; 2]> = (-12..=12).map(|y| [50.0, y as f64]).collect();
        let mut keep = vec![true; pts.len()];
        let roof: Vec<bool> = pts.iter().map(|p| (p[1] - 8.0).abs() <= 4.5).collect();
        let under: Vec<Under> = pts.iter().map(|p| Under { floor, foot: [p[0], 8.0] }).collect();
        clear_lanes(&mut keep, &pts, &vec![ground; pts.len()], &roof, &under, segs, 0.5, 2.0);
        pts.iter().zip(keep).map(|(p, k)| (p[1], k)).collect()
    }

    fn road(y: f64, z: f64) -> Seg {
        Seg { a: [0.0, y], b: [100.0, y], za: z, zb: z, half: 4.0 }
    }

    #[test]
    fn an_open_road_beside_a_roof_keeps_its_lanes() {
        for (y, k) in run(&[road(-2.0, 4.0)]) {
            assert_eq!(k, (y + 2.0).abs() > 4.5, "{y}");
        }
    }

    #[test]
    fn a_street_over_it_keeps_its_ground() {
        let street = Seg { a: [50.0, -50.0], b: [50.0, 50.0], za: 10.0, zb: 10.0, half: 3.0 };
        assert!(run(&[road(-2.0, 4.0), street]).iter().all(|v| v.1));
    }

    #[test]
    fn a_road_reaching_over_the_roofed_one_is_left() {
        assert!(run(&[road(1.0, 4.0)]).iter().all(|v| v.1));
    }

    #[test]
    fn a_road_near_the_ground_is_left() {
        assert!(run(&[road(-2.0, 9.0)]).iter().all(|v| v.1));
    }

    #[test]
    fn a_road_at_the_tunnels_level_is_clear_at_any_depth() {
        // (1.5 m under the ground: too near it for a road of unknown depth, clear beside a tunnel at its level, and
        // over a tunnel 6 m under it a street)
        assert!(run_at(&[road(-2.0, 4.0)], f64::NEG_INFINITY, 5.5).iter().all(|v| v.1));
        assert!(run_at(&[road(-2.0, 4.0)], -2.0, 5.5).iter().all(|v| v.1));
        for (y, k) in run_at(&[road(-2.0, 4.0)], 4.0, 5.5) {
            assert_eq!(k, (y + 2.0).abs() > 4.5, "{y}");
        }
        for (y, k) in run_at(&[road(-2.0, 4.0)], 2.0, 5.5) {
            assert_eq!(k, (y + 2.0).abs() > 4.5, "{y}");
        }
    }

    #[test]
    fn two_roads_nearer_than_they_are_wide() {
        // (7 m apart: the open one's lanes clear over the roof's edge; 5 m: one over the other, left)
        for (y, k) in run_at(&[road(1.0, 4.0)], 4.0, 10.0) {
            assert_eq!(k, !(-4.5..=5.0).contains(&y), "{y}");
        }
        assert!(run_at(&[road(3.0, 4.0)], 4.0, 10.0).iter().all(|v| v.1));
        // (the open one 2.5 m under the tunnel: the roof keeps its edge)
        assert!(run_at(&[road(1.0, 4.0)], 6.5, 10.0).iter().all(|v| v.1 || v.0 < 4.0));
        // (1.5 m under it: only the points nearer to the open one's line)
        for (y, k) in run_at(&[road(1.0, 4.0)], 5.5, 10.0) {
            assert_eq!(k, !(-4.5..4.5).contains(&y), "{y}");
        }
        // (9 m apart: each has its width, and the roof keeps its edge)
        for (y, k) in run_at(&[road(-1.0, 4.0)], 4.0, 10.0) {
            assert_eq!(k, (y + 1.0).abs() > 4.5, "{y}");
        }
    }

    /// over_line's plain answer: every point against every segment.
    fn plain_over(mask: &mut [bool], e: &[f64], n: &[f64], xy: &[[f64; 2]], hw: f64, keep_in: f64) {
        let mut sj = vec![0.0f64; xy.len()];
        for j in 1..xy.len() {
            let (dx, dy) = (xy[j][0] - xy[j - 1][0], xy[j][1] - xy[j - 1][1]);
            sj[j] = sj[j - 1] + (dx * dx + dy * dy).max(1e-12).sqrt();
        }
        for i in 0..e.len() {
            for j in 1..xy.len() {
                let (a, b) = (xy[j - 1], xy[j]);
                let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
                let l2 = (dx * dx + dy * dy).max(1e-12);
                let boxed = e[i] >= a[0].min(b[0]) - hw && e[i] <= a[0].max(b[0]) + hw
                    && n[i] >= a[1].min(b[1]) - hw && n[i] <= a[1].max(b[1]) + hw;
                let t = ((e[i] - a[0]) * dx + (n[i] - a[1]) * dy) / l2;
                let s = sj[j - 1] + t * l2.sqrt();
                let off = ((e[i] - a[0]) * dy - (n[i] - a[1]) * dx).abs() / l2.sqrt();
                mask[i] |= boxed && t > 0.0 && t < 1.0 && s > keep_in && s < sj[xy.len() - 1] - keep_in && off <= hw;
            }
        }
    }

    /// floor_under's plain answer: every point against every segment (the kernel up to earthfast 710).
    fn plain_floor(floor: &mut [f64], foot: &mut [[f64; 2]], e: &[f64], n: &[f64], l: &[[f64; 3]], hw: f64) {
        for i in 0..e.len() {
            let mut b = (f64::INFINITY, 0.0, [0.0; 2]);
            for k in 1..l.len() {
                let (a, d) = (l[k - 1], [l[k][0] - l[k - 1][0], l[k][1] - l[k - 1][1]]);
                let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
                if !(e[i] >= a[0].min(a[0] + d[0]) - hw && e[i] <= a[0].max(a[0] + d[0]) + hw) {
                    continue;
                }
                let u = ((e[i] - a[0]) * d[0] + (n[i] - a[1]) * d[1]) / l2;
                if k == 1 && u < 0.0 || k + 1 == l.len() && u > 1.0 {
                    continue;
                }
                let u = u.clamp(0.0, 1.0);
                let (x, y) = (e[i] - a[0] - u * d[0], n[i] - a[1] - u * d[1]);
                let q = x * x + y * y;
                if q <= hw * hw && q < b.0 {
                    b = (q, a[2] + u * (l[k][2] - a[2]), [a[0] + u * d[0], a[1] + u * d[1]]);
                }
            }
            if b.0.is_finite() && (floor[i] == f64::NEG_INFINITY || b.1 < floor[i]) {
                (floor[i], foot[i]) = (b.1, b.2);
            }
        }
    }

    #[test]
    fn the_binned_answers_are_the_plain_ones() {
        let mut seed = 7u64;
        let mut rnd = || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 33) as f64 / (1u64 << 31) as f64
        };
        let (mut hits, mut floors) = (0, 0);
        for round in 0..60 {
            // a terrain block's rows (turned a little), a road's samples in no order, points all in one place; on and
            // beside the bins' and boxes' edges by whole metres; some not finite
            let (at, turn) = ([-9000.0, 3500.0], if round % 2 == 0 { 0.0 } else { 0.013 });
            let mut p: Vec<[f64; 2]> = match round % 3 {
                0 => (0..80 * 80).map(|k| { let (c, r) = ((k % 80) as f64, (k / 80) as f64); [at[0] + c - turn * r, at[1] + r + turn * c] }).collect(),
                1 => (0..3000).map(|_| [at[0] + 90.0 * rnd() - 5.0, at[1] + 90.0 * rnd() - 5.0]).collect(),
                _ => vec![[at[0] + 40.0, at[1] + 40.0]; 5],
            };
            p.extend([[f64::NAN, at[1]], [at[0], f64::NAN], [f64::INFINITY, at[1]], [at[0], f64::NEG_INFINITY]]);
            let (e, n): (Vec<f64>, Vec<f64>) = p.iter().map(|q| (q[0], q[1])).unzip();
            let (mut mask, mut floor, mut foot) = (vec![false; p.len()], vec![f64::NEG_INFINITY; p.len()], vec![[0.0; 2]; p.len()]);
            let (mut mask2, mut floor2, mut foot2) = (mask.clone(), floor.clone(), foot.clone());
            for tunnel in 0..6 {
                // (through the block, one corner of it, or past it; vertices on whole metres, one twice; one point alone)
                let far = if tunnel == 5 { 4000.0 } else { 0.0 };
                let mut q = [at[0] + far + (120.0 * rnd()).floor() - 20.0, at[1] + (120.0 * rnd()).floor() - 20.0, 3.0];
                let d = [(9.0 * rnd()).floor() - 4.0, (9.0 * rnd()).floor() - 4.0];
                let mut l = vec![q];
                for k in 0..(if tunnel == 4 { 0 } else { 25 }) {
                    if k != 7 {
                        q = [q[0] + d[0] + (3.0 * rnd()).floor() - 1.0, q[1] + d[1] + (3.0 * rnd()).floor() - 1.0, q[2] + rnd() - 0.5];
                    }
                    l.push(q);
                }
                let xy: Vec<[f64; 2]> = l.iter().map(|q| [q[0], q[1]]).collect();
                let (hw, keep_in) = ([5.0, 10.1, 12.0][tunnel % 3], [0.0, 3.0][tunnel % 2]);
                over_line(&mut mask, &e, &n, &xy, hw, keep_in);
                plain_over(&mut mask2, &e, &n, &xy, hw, keep_in);
                assert_eq!(mask, mask2, "round {round} tunnel {tunnel}");
                floor_under(&mut floor, &mut foot, &e, &n, &l, hw);
                plain_floor(&mut floor2, &mut foot2, &e, &n, &l, hw);
                let bits = |f: &[f64], g: &[[f64; 2]]| f.iter().zip(g).map(|(a, b)| [a.to_bits(), b[0].to_bits(), b[1].to_bits()]).collect::<Vec<_>>();
                assert_eq!(bits(&floor, &foot), bits(&floor2, &foot2), "round {round} tunnel {tunnel}");
            }
            hits += mask.iter().filter(|&&m| m).count();
            floors += floor.iter().filter(|f| f.is_finite()).count();
        }
        assert!(hits > 10000 && floors > 10000, "{hits} {floors}");
    }
}
