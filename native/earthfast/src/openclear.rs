//! grading: the lanes of a road in a cut, clear of the ground kept over a roofed tunnel beside it.
//!
//! The ground over a covered tunnel stays ungraded some metres past its road (grading.TUNNEL_KEEP_M). Where two bores run
//! side by side and one is still in the open beside the other's roof, that strip reached into the open one's lanes and
//! stood there as a wall (Freiburg's Schuetzenalleetunnel, 4-6 m over the road before its mouths; GitHub #1744, #534).
//! Comparisons, IEEE products and sums only: the same on every machine.
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1};
use pyo3::prelude::*;

/// One road's segment as graded: its ends, their heights, its carriageway's half width.
pub struct Seg {
    pub a: [f64; 2],
    pub b: [f64; 2],
    pub za: f64,
    pub zb: f64,
    pub half: f64,
}

/// keep (per point: the ground over a tunnel stays there, base) without the points on the carriageway (+ clear) of a
/// road more than drop under the ground. Kept all the same: a point on another road within drop of the ground or over
/// it (a street over the tunnel), a point over the roofed road itself (roof), and every point of a segment whose own
/// carriageway reaches over the roofed road (one road mapped over the other: half its width would be a cliff). Pure.
pub fn clear_lanes(keep: &mut [bool], pts: &[[f64; 2]], base: &[f64], roof: &[bool], segs: &[Seg], clear: f64, drop: f64) {
    let mut idx: Vec<usize> = (0..pts.len()).filter(|&i| keep[i] && pts[i][0].is_finite() && pts[i][1].is_finite()).collect();
    idx.sort_by(|&p, &q| pts[p][0].total_cmp(&pts[q][0]).then(p.cmp(&q)));
    let east: Vec<f64> = idx.iter().map(|&i| pts[i][0]).collect();
    let (mut low, mut high) = (vec![false; pts.len()], vec![false; pts.len()]);
    let mut under: Vec<usize> = Vec::new();
    for g in segs {
        let r = g.half + clear;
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
            if x * x + y * y > r * r {
                continue;
            }
            if g.za + u * (g.zb - g.za) >= base[i] - drop {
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
        if low[i] && !high[i] && !roof[i] {
            keep[i] = false;
        }
    }
}

/// clear_lanes on keep in place. e, n, base, roof: per point; a, b, za, zb, half: per graded segment (PlanPack's).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_clear_lanes(py: Python<'_>, mut keep: PyReadwriteArray1<'_, bool>, e: PyReadonlyArray1<'_, f64>, n: PyReadonlyArray1<'_, f64>,
                          base: PyReadonlyArray1<'_, f64>, roof: PyReadonlyArray1<'_, bool>, a: PyReadonlyArray2<'_, f64>,
                          b: PyReadonlyArray2<'_, f64>, za: PyReadonlyArray1<'_, f64>, zb: PyReadonlyArray1<'_, f64>,
                          half: PyReadonlyArray1<'_, f64>, clear: f64, drop: f64) {
    let pts: Vec<[f64; 2]> = e.as_array().iter().zip(n.as_array()).map(|(&x, &y)| [x, y]).collect();
    let base: Vec<f64> = base.as_array().to_vec();
    let roof: Vec<bool> = roof.as_array().to_vec();
    let (a, b) = (a.as_array(), b.as_array());
    let (za, zb, half) = (za.as_array(), zb.as_array(), half.as_array());
    let segs: Vec<Seg> = (0..za.len()).map(|k| Seg { a: [a[[k, 0]], a[[k, 1]]], b: [b[[k, 0]], b[[k, 1]]], za: za[k],
                                                     zb: zb[k], half: half[k] }).collect();
    let keep = keep.as_slice_mut().unwrap();
    crate::release(py, pts.len() * segs.len().max(1), || clear_lanes(keep, &pts, &base, &roof, &segs, clear, drop));
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Points across x = 50 at y = -12..12 under ground at 10 m, all kept; a roofed road along y = 8 (half 4).
    fn run(segs: &[Seg]) -> Vec<(f64, bool)> {
        let pts: Vec<[f64; 2]> = (-12..=12).map(|y| [50.0, y as f64]).collect();
        let mut keep = vec![true; pts.len()];
        let roof: Vec<bool> = pts.iter().map(|p| (p[1] - 8.0).abs() <= 4.5).collect();
        clear_lanes(&mut keep, &pts, &vec![10.0; pts.len()], &roof, segs, 0.5, 2.0);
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
}
