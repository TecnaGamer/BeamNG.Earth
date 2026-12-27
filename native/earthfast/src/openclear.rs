//! grading: the lanes of a road in a cut, clear of the ground kept over a roofed tunnel beside it.
//!
//! The ground over a covered tunnel stays ungraded some metres past its road (grading.TUNNEL_KEEP_M). Where two bores run
//! side by side and one is still in the open beside the other's roof, that strip reached into the open one's lanes and
//! stood there as a wall (Freiburg's Schuetzenalleetunnel, 4-6 m over the road before its mouths; GitHub #1744, #534).
//! Comparisons, IEEE products and sums only: the same on every machine.
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1, PyReadwriteArray2};
use pyo3::prelude::*;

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
/// m of open road before a mouth at least: a shorter one between two roofs is a gap in one of them, its ground theirs.
const OPEN_RUN_M: f64 = 15.0;

/// Where the roofed tunnel lies seen from the segment g of a road: past its end (1), before its start (-1), when it is the
/// road's own at its height; 0: around it (the segment is in the tunnel). None: a roof beside the road or under it. A roof on one side only
/// is ahead of the road, not under it: before its mouth the strip kept beside the other bore stood in the lanes, 6 m high
/// (Prague, GitHub #2202). On both sides it is one tunnel mapped in two parts.
fn ahead(g: &Seg, tube: &Under) -> Option<i32> {
    if tube.floor == f64::NEG_INFINITY {
        return None;
    }
    let d = [g.b[0] - g.a[0], g.b[1] - g.a[1]];
    let q = [tube.foot[0] - g.a[0], tube.foot[1] - g.a[1]];
    let l = (d[0] * d[0] + d[1] * d[1]).max(1e-12).sqrt();
    let on = (q[0] * d[0] + q[1] * d[1]) / l;
    let z = g.za + (on / l).clamp(0.0, 1.0) * (g.zb - g.za);
    let side = (q[0] * d[1] - q[1] * d[0]).abs() / l;
    if (z - tube.floor).abs() > LINE_M {
        None
    } else if on >= l - LINE_M {
        Some(1)
    } else if on <= LINE_M {
        Some(-1)
    } else {
        (side <= LINE_M).then_some(0)
    }
}

/// What clear_lanes found of a segment: the points its lanes would clear (past its end 1, before its start -1, else 0), whether its carriageway reaches over a roof
/// beside it or it lies in its own tunnel (inside), and that tunnel's past its end or before its start (ahead).
struct Seen {
    under: Vec<(usize, i8)>,
    over: bool,
    inside: bool,
    past: bool,
    before: bool,
}

/// Going from segment k along its road, away from the mouth it leads to (step -1: that lies past its end, 1: before its
/// start): is there another roof of the road's own within OPEN_RUN_M?
fn behind(segs: &[Seg], seen: &[Seen], k: usize, step: i64) -> bool {
    let (mut at, mut run) = (k, 0.0);
    loop {
        if seen[at].inside || if step < 0 { seen[at].before } else { seen[at].past } {
            return true;
        }
        let g = &segs[at];
        run += ((g.b[0] - g.a[0]) * (g.b[0] - g.a[0]) + (g.b[1] - g.a[1]) * (g.b[1] - g.a[1])).sqrt();
        let Some(next) = at.checked_add_signed(step as isize).filter(|&n| n < segs.len()) else { return false };
        let joined = if step < 0 { segs[next].b == g.a } else { segs[next].a == g.b };
        if run >= OPEN_RUN_M || !joined {
            return false;
        }
        at = next;
    }
}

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
    let mut seen: Vec<Seen> = Vec::with_capacity(segs.len());
    for g in segs {
        let mut under: Vec<(usize, i8)> = Vec::new();
        let narrow = g.half + clear;
        let r = narrow + WIDE_M;
        let d = [g.b[0] - g.a[0], g.b[1] - g.a[1]];
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        let from = east.partition_point(|&v| v < g.a[0].min(g.b[0]) - r);
        let to = east.partition_point(|&v| v <= g.a[0].max(g.b[0]) + r);
        let (n0, n1) = (g.a[1].min(g.b[1]) - r, g.a[1].max(g.b[1]) + r);
        let (mut over_roof, mut inside, mut past, mut before) = (false, false, false, false);
        for &i in &idx[from..to.max(from)] {
            let p = pts[i];
            if !(p[1] >= n0 && p[1] <= n1) {
                continue;
            }
            let along = ((p[0] - g.a[0]) * d[0] + (p[1] - g.a[1]) * d[1]) / l2;
            let u = along.clamp(0.0, 1.0);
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
            if z >= base[i] - drop && !(beside && (tube.floor - lower..=tube.floor + BESIDE_M).contains(&z)) {
                high[i] = true;
            } else {
                if roof[i] {
                    match ahead(g, &tube) {
                        Some(1) => past = true,
                        Some(-1) => before = true,
                        at => {
                            over_roof = true;
                            inside |= at.is_some();
                        }
                    }
                }
                under.push((i, if along > 1.0 { 1 } else if along < 0.0 { -1 } else { 0 }));
            }
        }
        seen.push(Seen { under, over: over_roof, inside, past, before });
    }
    for (k, v) in seen.iter().enumerate() {
        if !(v.under.is_empty() || v.over || v.past && behind(segs, &seen, k, -1) || v.before && behind(segs, &seen, k, 1)) {
            // (not behind the mouth: the ground there is the hill over the tunnel, round the segment's end)
            for &(i, _) in v.under.iter().filter(|&&(_, end)| !(v.past && end > 0 || v.before && end < 0)) {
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

/// Into floor and foot (per point e, n; Under) the roofed tunnel xyz (its floor's line) for the points within hw of it,
/// none past its ends (the road's own tunnel ahead of it is not beside it): the lower floor where two lie there.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_floor_under(mut floor: PyReadwriteArray1<'_, f64>, mut foot: PyReadwriteArray2<'_, f64>, e: PyReadonlyArray1<'_, f64>,
                          n: PyReadonlyArray1<'_, f64>, xyz: PyReadonlyArray2<'_, f64>, hw: f64) {
    let (e, n, l) = (e.as_array(), n.as_array(), xyz.as_array());
    let (floor, mut foot) = (floor.as_slice_mut().unwrap(), foot.as_array_mut());
    let mut best = vec![(f64::INFINITY, 0.0, [0.0; 2]); e.len()];
    for k in 1..l.shape()[0] {
        let (a, d) = ([l[[k - 1, 0]], l[[k - 1, 1]]], [l[[k, 0]] - l[[k - 1, 0]], l[[k, 1]] - l[[k - 1, 1]]]);
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        let (x0, x1) = (a[0].min(a[0] + d[0]) - hw, a[0].max(a[0] + d[0]) + hw);
        for (i, b) in best.iter_mut().enumerate() {
            if !(e[i] >= x0 && e[i] <= x1) {
                continue;
            }
            let u = ((e[i] - a[0]) * d[0] + (n[i] - a[1]) * d[1]) / l2;
            if k == 1 && u < 0.0 || k + 1 == l.shape()[0] && u > 1.0 {
                continue;
            }
            let u = u.clamp(0.0, 1.0);
            let (x, y) = (e[i] - a[0] - u * d[0], n[i] - a[1] - u * d[1]);
            let q = x * x + y * y;
            if q <= hw * hw && q < b.0 {
                *b = (q, l[[k - 1, 2]] + u * (l[[k, 2]] - l[[k - 1, 2]]), [a[0] + u * d[0], a[1] + u * d[1]]);
            }
        }
    }
    for (i, b) in best.iter().enumerate() {
        if b.0.is_finite() && (floor[i] == f64::NEG_INFINITY || b.1 < floor[i]) {
            floor[i] = b.1;
            (foot[[i, 0]], foot[[i, 1]]) = (b.2[0], b.2[1]);
        }
    }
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

    #[test]
    fn a_roads_own_tunnel_ahead_does_not_hold_the_strip_before_its_mouth() {
        // (across the road 1 m before its portal at x = 60 and 1 m past it; the strip there is another bore's)
        let pts: Vec<[f64; 2]> = [59.0, 61.0].iter().flat_map(|&x| (-6..=6).map(move |y| [x, y as f64])).collect();
        let roof: Vec<bool> = pts.iter().map(|p| p[0] > 60.0 && p[1].abs() <= 4.5).collect();
        let kept = |floor: f64, segs: &[Seg]| {
            let under: Vec<Under> = pts.iter().map(|p| Under { floor: if p[0] > 60.0 { floor } else { f64::NEG_INFINITY }, foot: [p[0], 0.0] }).collect();
            let mut keep = vec![true; pts.len()];
            clear_lanes(&mut keep, &pts, &vec![10.0; pts.len()], &roof, &under, segs, 0.5, 2.0);
            keep
        };
        let ends = |x0: f64, x1: f64, y: f64| Seg { a: [x0, y], b: [x1, y], za: 4.0, zb: 4.0, half: 4.0 };
        for (p, k) in pts.iter().zip(kept(4.0, &[ends(40.0, 60.0, 0.0), ends(60.0, 62.0, 0.0)])) {
            assert_eq!(k, p[1].abs() > 4.5 || p[0] > 60.0 && p[1].abs() <= 4.5, "{p:?}");
        }
        // (its roof narrower than its lanes: the hill behind the mouth stays beside it)
        let thin: Vec<bool> = pts.iter().map(|p| p[0] > 60.0 && p[1].abs() <= 2.0).collect();
        let under: Vec<Under> = pts.iter().map(|p| Under { floor: if p[0] > 60.0 { 4.0 } else { f64::NEG_INFINITY }, foot: [p[0], 0.0] }).collect();
        let mut keep = vec![true; pts.len()];
        clear_lanes(&mut keep, &pts, &vec![10.0; pts.len()], &thin, &under, &[ends(40.0, 60.0, 0.0)], 0.5, 2.0);
        assert!(pts.iter().zip(&keep).all(|(p, &k)| k == (p[0] > 60.0 || p[1].abs() > 4.5)), "{keep:?}");
        // (its tunnel mapped in two parts, the joint between them bare: no slot across the roof)
        let joint: Vec<bool> = pts.iter().map(|p| p[1].abs() <= 4.5).collect();
        let mid: Vec<[f64; 2]> = (-6..=6).map(|y| [60.0, y as f64]).collect();
        let all: Vec<[f64; 2]> = pts.iter().chain(&mid).copied().collect();
        let roofed: Vec<bool> = joint.into_iter().chain(mid.iter().map(|_| false)).collect();
        let under: Vec<Under> = all.iter().map(|p| Under { floor: 4.0, foot: [p[0], 0.0] }).collect();
        let mut keep = vec![true; all.len()];
        clear_lanes(&mut keep, &all, &vec![10.0; all.len()], &roofed, &under, &[ends(59.0, 61.0, 0.0), ends(59.5, 60.5, 0.0)], 0.5, 2.0);
        assert!(keep.iter().all(|&k| k), "{keep:?}");
        // (3 m of open road between two roofs: a gap in one tunnel, its sides stay; 20 m of it are a road before a mouth)
        for (gap, left) in [(3.0, true), (20.0, false)] {
            let x0 = 60.0 - gap;
            let p: Vec<[f64; 2]> = [x0 - 1.0, 59.0, 61.0].iter().flat_map(|&x| (-6..=6).map(move |y| [x, y as f64])).collect();
            let roofed: Vec<bool> = p.iter().map(|p| (p[0] < x0 || p[0] > 60.0) && p[1].abs() <= 4.5).collect();
            let under: Vec<Under> = p.iter().map(|p| Under { floor: if p[0] < x0 || p[0] > 60.0 { 4.0 } else { f64::NEG_INFINITY }, foot: [p[0], 0.0] }).collect();
            let segs: Vec<Seg> = (0..gap as usize).map(|k| ends(x0 + k as f64, x0 + k as f64 + 1.0, 0.0)).collect();
            let mut keep = vec![true; p.len()];
            clear_lanes(&mut keep, &p, &vec![10.0; p.len()], &roofed, &under, &segs, 0.5, 2.0);
            assert_eq!(keep[13 + 6], left, "{gap}");
        }
        // (another road mapped 2 m beside that tunnel, and a tunnel far below: left as before)
        assert!(kept(4.0, &[ends(40.0, 80.0, 2.0)]).iter().all(|&k| k));
        assert!(kept(-2.0, &[ends(40.0, 60.0, 0.0)]).iter().all(|&k| k));
    }
}
