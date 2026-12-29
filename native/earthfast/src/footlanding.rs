//! The landings of a walkway bridge (footbridges.add): within LAND_M of each end the deck's two edges ease into the
//! bank's crossfall and its slope into the approach's, by at most MAX_GRADE, the middle left as it is. From teddante's
//! PR #1605, without its two faults:
//! - Seams. An end is landed only where its whole landing, with the step to the first unchanged row, lies `alone` m
//!   inside the drawn box (ex): deeper than any neighbouring tile draws. One tile alone draws such an end, so nothing
//!   two tiles could compute differently (their ground, their roads, their copy of the way) meets at a seam; an end
//!   nearer to the edge stays level in both.
//! - Clearance. A road under any part of the landing (its whole footprint, not its rows only) leaves that end level.
//!
//! Plain arithmetic and square roots only, no order but the input's: the same bits on every machine.

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// m from an end the landing reaches (footbridges.END_M: where the deck may meet the ground), at most a quarter span.
const LAND_M: f64 = 3.0;
/// The most the landing tips the deck across, and changes its slope along.
const MAX_GRADE: f64 = 0.10;
/// m kept between the landing's footprint and a carriageway's edge.
const ROAD_GAP_M: f64 = 0.1;

type P2 = [f64; 2];

fn sub(a: P2, b: P2) -> P2 {
    [a[0] - b[0], a[1] - b[1]]
}

fn cross(a: P2, b: P2) -> f64 {
    a[0] * b[1] - a[1] * b[0]
}

fn len(a: P2) -> f64 {
    (a[0] * a[0] + a[1] * a[1]).sqrt()
}

fn point_seg(p: P2, a: P2, b: P2) -> f64 {
    let d = sub(b, a);
    let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
    let v = sub(p, a);
    let t = ((v[0] * d[0] + v[1] * d[1]) / l2).clamp(0.0, 1.0);
    len([v[0] - t * d[0], v[1] - t * d[1]])
}

/// The distance between the segments a-b and c-d (0 where they cross).
fn seg_seg(a: P2, b: P2, c: P2, d: P2) -> f64 {
    let (ab, cd) = (sub(b, a), sub(d, c));
    let (s0, s1) = (cross(ab, sub(c, a)), cross(ab, sub(d, a)));
    let (t0, t1) = (cross(cd, sub(a, c)), cross(cd, sub(b, c)));
    if s0 * s1 < 0.0 && t0 * t1 < 0.0 {
        return 0.0;
    }
    point_seg(a, c, d).min(point_seg(b, c, d)).min(point_seg(c, a, b)).min(point_seg(d, a, b))
}

/// One end's rows from the end inwards: those the landing moves, then the first it leaves.
struct End {
    rows: Vec<usize>,
    reach: f64,
}

fn end_of(s: &[f64], last: bool) -> Option<End> {
    let n = s.len();
    if n < 3 || !(s[n - 1] > 0.0) {
        return None;
    }
    let reach = LAND_M.min(s[n - 1] / 4.0);
    let at = |k: usize| if last { n - 1 - k } else { k };
    let from = |i: usize| if last { s[n - 1] - s[i] } else { s[i] };
    let moved = (0..n).take_while(|&k| from(at(k)) < reach).count();
    (moved < n).then(|| End { rows: (0..=moved).map(at).collect(), reach })
}

/// The ground points the landing of one end reads (its left and right corner, the approach `reach` m before it), or
/// None where that end stays level.
#[allow(clippy::too_many_arguments)]
fn points(xy: &[P2], u: &[P2], s: &[f64], half: f64, ex: [f64; 4], alone: f64, oa: &[P2], ob: &[P2], hw: &[f64],
          last: bool) -> Option<[P2; 3]> {
    let e = end_of(s, last)?;
    let line: Vec<P2> = e.rows.iter().map(|&i| xy[i]).collect();
    if !line.iter().all(|p| p[0] >= ex[0] + alone && p[0] <= ex[2] - alone && p[1] >= ex[1] + alone && p[1] <= ex[3] - alone) {
        return None;
    }
    let (i, d) = (e.rows[0], sub(line[0], line[1]));
    let l = len(d);
    if !(l > 0.0) {
        return None;
    }
    let approach = [line[0][0] + d[0] * e.reach / l, line[0][1] + d[1] * e.reach / l];
    let mut path = vec![approach];
    path.extend(&line);
    for k in 0..oa.len() {
        let gap = hw[k] + half + ROAD_GAP_M;
        if path.windows(2).any(|w| !(seg_seg(w[0], w[1], oa[k], ob[k]) > gap)) {
            return None;
        }
    }
    let side = [u[i][0] * half, u[i][1] * half];
    Some([[line[0][0] + side[0], line[0][1] + side[1]], [line[0][0] - side[0], line[0][1] - side[1]], approach])
}

/// The left and right edge heights of one end's rows moved into the bank (ground: at `points`' three).
fn land(s: &[f64], z: &[f64], half: f64, ground: [f64; 3], last: bool, zl: &mut [f64], zr: &mut [f64]) {
    let Some(e) = end_of(s, last) else { return };
    if !ground.iter().all(|g| g.is_finite()) {
        return;
    }
    let (i, next) = (e.rows[0], e.rows[1]);
    let step = (s[next] - s[i]).abs();
    if !(step > 0.0) {
        return;
    }
    let grade = ((z[i] - ground[2]) / e.reach - (z[next] - z[i]) / step).clamp(-MAX_GRADE, MAX_GRADE);
    let tip = half * MAX_GRADE;
    let (a, b) = ((ground[0] - z[i]).clamp(-tip, tip), (ground[1] - z[i]).clamp(-tip, tip));
    for &r in &e.rows[..e.rows.len() - 1] {
        let d = (s[r] - s[i]).abs();
        let t = d / e.reach;
        let left = (1.0 - t) * (1.0 - t);
        let centre = z[r] + d * left * grade;
        let fade = left * (1.0 + 2.0 * t);
        zl[r] = centre + fade * a;
        zr[r] = centre + fade * b;
    }
}

fn rows2(a: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P2>> {
    let v = a.as_array();
    if v.ncols() < 2 {
        return Err(PyValueError::new_err("points as (n, 2)"));
    }
    Ok(v.rows().into_iter().map(|r| [r[0], r[1]]).collect())
}

fn col(a: &PyReadonlyArray1<'_, f64>) -> Vec<f64> {
    a.as_array().iter().copied().collect()
}

/// (ends (2,) bool-ish: which of the first and the last end are landed, the ground points to read (3 per such end)).
/// xy, u (its left unit), s: the piece's rows; half: half the deck's width; ex: the drawn box; alone: m inside it that
/// no other tile draws; oa, ob, hw: the carriageways' centreline segments and half widths.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn foot_landing_points<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, u: PyReadonlyArray2<'py, f64>,
                            s: PyReadonlyArray1<'py, f64>, half: f64, ex: (f64, f64, f64, f64), alone: f64,
                            oa: PyReadonlyArray2<'py, f64>, ob: PyReadonlyArray2<'py, f64>,
                            hw: PyReadonlyArray1<'py, f64>) -> PyResult<((bool, bool), Bound<'py, PyArray2<f64>>)> {
    let (xy, u, s, oa, ob, hw) = (rows2(&xy)?, rows2(&u)?, col(&s), rows2(&oa)?, rows2(&ob)?, col(&hw));
    if u.len() != xy.len() || s.len() != xy.len() || ob.len() != oa.len() || hw.len() != oa.len() {
        return Err(PyValueError::new_err("arrays of one length each"));
    }
    let ex = [ex.0, ex.1, ex.2, ex.3];
    let got = [false, true].map(|last| points(&xy, &u, &s, half, ex, alone, &oa, &ob, &hw, last));
    let flat: Vec<f64> = got.iter().flatten().flatten().flatten().copied().collect();
    let n = flat.len() / 2;
    let pts = numpy::ndarray::Array2::from_shape_vec((n, 2), flat).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(((got[0].is_some(), got[1].is_some()), pts.into_pyarray(py)))
}

/// The heights of the deck's left and right edge, (n,) each: z with the ends of `ends` landed on the ground read at
/// foot_landing_points' points.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn foot_landing<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>, half: f64,
                     ends: (bool, bool), ground: PyReadonlyArray1<'py, f64>)
    -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let (s, z, g) = (col(&s), col(&z), col(&ground));
    if z.len() != s.len() || g.len() != 3 * (usize::from(ends.0) + usize::from(ends.1)) {
        return Err(PyValueError::new_err("a height per row, three ground heights per landed end"));
    }
    let (mut zl, mut zr) = (z.clone(), z.clone());
    let mut at = g.chunks_exact(3);
    for (on, last) in [(ends.0, false), (ends.1, true)] {
        if let (true, Some(h)) = (on, if on { at.next() } else { None }) {
            land(&s, &z, half, [h[0], h[1], h[2]], last, &mut zl, &mut zr);
        }
    }
    Ok((zl.into_pyarray(py), zr.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(foot_landing_points, m)?)?;
    m.add_function(wrap_pyfunction!(foot_landing, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const EX: [f64; 4] = [-2.0, -2.0, 258.0, 258.0];

    /// A straight span along x from x0, rows every 2 m.
    fn span(x0: f64, n: usize) -> (Vec<P2>, Vec<P2>, Vec<f64>) {
        ((0..n).map(|k| [x0 + 2.0 * k as f64, 128.0]).collect(), vec![[0.0, 1.0]; n], (0..n).map(|k| 2.0 * k as f64).collect())
    }

    fn at(x0: f64, road: &[(P2, P2, f64)], last: bool) -> Option<[P2; 3]> {
        let (xy, u, s) = span(x0, 16);
        let (a, b, h): (Vec<_>, Vec<_>, Vec<_>) = (road.iter().map(|r| r.0).collect(), road.iter().map(|r| r.1).collect(),
                                                   road.iter().map(|r| r.2).collect());
        points(&xy, &u, &s, 1.0, EX, 7.0, &a, &b, &h, last)
    }

    #[test]
    fn corners_and_approach() {
        assert_eq!(at(100.0, &[], false), Some([[100.0, 129.0], [100.0, 127.0], [97.0, 128.0]]));
        assert_eq!(at(100.0, &[], true), Some([[130.0, 129.0], [130.0, 127.0], [133.0, 128.0]]));
    }

    #[test]
    fn only_an_end_no_other_tile_draws() {
        // (a neighbour draws to 4 m inside this tile's box, x = 4 and x = 252)
        assert!(at(4.0, &[], false).is_none() && at(4.0, &[], true).is_some());
        assert!(at(5.0, &[], false).is_some());
        assert!(at(221.5, &[], true).is_none() && at(221.0, &[], true).is_some());
        // the other way round: the rows moved lie inside, the first unchanged one does not
        assert!(at(245.0, &[], false).is_some() && at(247.5, &[], false).is_none());
    }

    #[test]
    fn a_road_between_the_rows_leaves_the_end_level() {
        // rows at x = 100, 102 (moved) and 104 (not); a street's edge between the last two, and beside the deck's edge
        let north = |x: f64, hw: f64| [([x, 100.0], [x, 160.0], hw)];
        assert!(at(100.0, &north(103.0, 0.4), false).is_none(), "crossing between two rows, on none");
        assert!(at(100.0, &north(106.0, 3.0), false).is_none(), "its edge between two rows");
        assert!(at(100.0, &north(110.0, 3.0), false).is_some(), "past the landing: the deck's own check");
        assert!(at(100.0, &[([90.0, 132.0], [140.0, 132.0], 3.0)], false).is_none(), "along the deck's edge");
        assert!(at(100.0, &[([90.0, 132.2], [140.0, 132.2], 3.0)], false).is_some());
    }

    #[test]
    fn eases_both_ends_and_keeps_the_middle() {
        let (_, _, s) = span(100.0, 16);
        let z = vec![10.0; 16];
        let (mut l, mut r) = (z.clone(), z.clone());
        land(&s, &z, 1.0, [10.06, 9.94, 10.0], false, &mut l, &mut r);
        land(&s, &z, 1.0, [12.0, 10.0, f64::NAN], true, &mut l, &mut r);
        assert!((l[0] - 10.06).abs() < 1e-12 && (r[0] - 9.94).abs() < 1e-12, "on the bank");
        assert!(l[1] > 10.0 && l[1] < 10.06 && (l[1] + r[1] - 20.0).abs() < 1e-12);
        assert_eq!((&l[2..], &r[2..]), (&z[2..], &z[2..]), "no ground: that end level");
        land(&s, &z, 1.0, [12.0, 0.0, 10.0], true, &mut l, &mut r);
        assert_eq!((l[15], r[15]), (10.0 + MAX_GRADE, 10.0 - MAX_GRADE), "a noisy shoulder is bounded");
        assert_eq!(&l[2..14], &z[2..14]);
    }
}
