//! grading._mouth_ramps: how deep a tunnel's portal must lie for the streets over its first metres to have a roof under them.
//!
//! A tunnel under flat town ground is drawn closed where its box fits under that ground (roads.BURY_OPEN_M). The map
//! often puts the portal where the ground lies a metre or two too high for it: the tunnel stayed an open pit under the
//! streets that cross it (Prague, 120 m of it under three streets, while the other tube, 2 m lower,
//! was closed; GitHub #2202). The road before such a portal is lowered by what is missing.
//! Comparisons, IEEE products, sums and sqrt only, no hash order: the same on every machine.
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// m over the closed tunnel's floor its roof needs besides `cover`: the ground read is a grid's.
const SPARE_M: f64 = 0.1;
/// m either side of a street's middle over which its height is read: the elevation smears the edge of the lid.
const STREET_M: f64 = 5.0;
/// m of its way down to a street a buried tunnel's ramp has not fallen yet: half the street's width, and the rounding of
/// the ramp's upper end (tunnelchain.rs BURY_SMOOTH_M).
const LATE_M: f64 = 12.0;
/// m a portal is lowered by at least: less is no matter to the road before it (grading.MOUTH_HIGH_M).
const LEAST_M: f64 = 1.0;
/// m a street stands over the portal's height at least: the road comes in under a lid. Nearer to the street's level it
/// is the tunnel's own ramp that goes down, and a metre more left a deeper pit (Bucharest's Obor underpass).
const LID_M: f64 = 3.0;

/// The points every `step` m of the line l from its first point on, over at most `reach` m (the first one too).
pub fn sampled(l: &[[f64; 2]], step: f64, reach: f64) -> Vec<[f64; 2]> {
    let Some(&first) = l.first() else { return Vec::new() };
    let mut out = vec![first];
    let (mut run, mut next) = (0.0, step);
    for w in l.windows(2) {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let len = (d[0] * d[0] + d[1] * d[1]).sqrt();
        while len > 0.0 && next <= run + len && next <= reach {
            let t = (next - run) / len;
            out.push([w[0][0] + t * d[0], w[0][1] + t * d[1]]);
            next += step;
        }
        run += len;
    }
    out
}

/// The arcs of line p (points every `step` m) at which one of the lines crosses it, in their order: at more than 24
/// degrees, not one that ends on it.
pub fn crossings(p: &[[f64; 2]], step: f64, lines: &[&[[f64; 2]]]) -> Vec<f64> {
    let mut out = Vec::new();
    for (k, s) in p.windows(2).enumerate() {
        let r = [s[1][0] - s[0][0], s[1][1] - s[0][1]];
        for q in lines.iter().flat_map(|l| l.windows(2)) {
            let e = [q[1][0] - q[0][0], q[1][1] - q[0][1]];
            let den = r[0] * e[1] - r[1] * e[0];
            let size = ((r[0] * r[0] + r[1] * r[1]) * (e[0] * e[0] + e[1] * e[1])).sqrt();
            if size <= 0.0 || den.abs() <= 0.4 * size {
                continue;
            }
            let w = [q[0][0] - s[0][0], q[0][1] - s[0][1]];
            let (t, u) = ((w[0] * e[1] - w[1] * e[0]) / den, (w[0] * r[1] - w[1] * r[0]) / den);
            if (0.0..1.0).contains(&t) && (0.0..=1.0).contains(&u) {
                out.push((k as f64 + t) * step);
            }
        }
    }
    out.sort_by(f64::total_cmp);
    out
}

/// The height the portal of a tunnel of `long` m needs for the streets at the arcs `at` over it to have their roof: g the
/// ground every `step` m along it from the portal in, z the portal's own height; the floor falls from it at `grade` at
/// most (a buried tunnel's ramp). A street `boxed` m or more over the portal's height has the tunnel's box under it as it
/// is (Paris's Porte Maillot). None: it lies low enough, no street crosses it in its first half, or one of them needs
/// more than `most` m (a deeper pit under it would be no better).
pub fn room(g: &[f64], step: f64, at: &[f64], z: f64, long: f64, cover: f64, boxed: f64, grade: f64, most: f64) -> Option<f64> {
    if !z.is_finite() {
        return None;
    }
    let mut by = 0.0f64;
    for &s in at.iter().filter(|&&s| s <= 0.5 * long) {
        let top = g.iter().enumerate().filter(|(k, _)| (*k as f64 * step - s).abs() <= STREET_M).fold(f64::NEG_INFINITY, |m, (_, &v)| m.max(v));
        if !top.is_finite() {
            return None;
        }
        let need = z - grade * (s - LATE_M).max(0.0) - (top - cover - SPARE_M);
        if top - z >= boxed || need <= 0.0 {
            continue;
        }
        if top - z < LID_M {
            return None;
        }
        by = by.max(need);
    }
    (by > 0.0 && by <= most).then_some(z - by.max(LEAST_M))
}

fn pairs(a: &PyReadonlyArray1<'_, f64>) -> Vec<[f64; 2]> {
    a.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect()
}

fn offsets(a: &PyReadonlyArray1<'_, i64>, n: usize) -> PyResult<Vec<usize>> {
    let v: Option<Vec<usize>> = a.as_array().iter().map(|&v| usize::try_from(v).ok()).collect();
    v.filter(|v| v.first() == Some(&0) && v.last() == Some(&n) && v.windows(2).all(|w| w[0] <= w[1]))
        .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("tunnelroom: the offsets do not fit"))
}

/// sampled for the lines (xy flat, starts n + 1 offsets): (points flat, offsets).
#[pyfunction]
pub fn tunnel_first_metres<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>, step: f64,
                                reach: f64) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>)> {
    let p = pairs(&xy);
    let st = offsets(&starts, p.len())?;
    if !(step > 0.0) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnelroom: no step"));
    }
    let (mut out, mut to) = (Vec::new(), vec![0i64]);
    for w in st.windows(2) {
        out.extend(sampled(&p[w[0]..w[1]], step, reach).into_iter().flatten());
        to.push(out.len() as i64 / 2);
    }
    Ok((out.into_pyarray(py), to.into_pyarray(py)))
}

/// room per tunnel portal (NaN: none): xy flat, g and starts its first metres (tunnel_first_metres), z and long per
/// portal, lxy flat and lstarts the streets.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_portal_room<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, g: PyReadonlyArray1<'py, f64>,
                               starts: PyReadonlyArray1<'py, i64>, step: f64, z: PyReadonlyArray1<'py, f64>,
                               long: PyReadonlyArray1<'py, f64>, lxy: PyReadonlyArray1<'py, f64>,
                               lstarts: PyReadonlyArray1<'py, i64>, cover: f64, boxed: f64, grade: f64, most: f64)
                               -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (p, l) = (pairs(&xy), pairs(&lxy));
    let (st, ls) = (offsets(&starts, p.len())?, offsets(&lstarts, l.len())?);
    let (g, z, long) = (g.as_array().to_vec(), z.as_array().to_vec(), long.as_array().to_vec());
    if g.len() != p.len() || st.len() != z.len() + 1 || long.len() != z.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_portal_room: the arrays do not fit"));
    }
    let lines: Vec<&[[f64; 2]]> = ls.windows(2).map(|w| &l[w[0]..w[1]]).collect();
    let out: Vec<f64> = st.windows(2).enumerate().map(|(n, w)| {
        let at = crossings(&p[w[0]..w[1]], step, &lines);
        room(&g[w[0]..w[1]], step, &at, z[n], long[n], cover, boxed, grade, most).unwrap_or(f64::NAN)
    }).collect();
    Ok(out.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_first_metres_every_step() {
        let l = [[0.0, 0.0], [7.0, 0.0], [7.0, 20.0]];
        assert_eq!(sampled(&l, 5.0, 15.0), vec![[0.0, 0.0], [5.0, 0.0], [7.0, 3.0], [7.0, 8.0]]);
        assert!(sampled(&[], 5.0, 15.0).is_empty());
    }

    #[test]
    fn a_street_over_it_and_not_one_along_or_ending_beside_it() {
        let p: Vec<[f64; 2]> = (0..20).map(|k| [5.0 * k as f64, 0.0]).collect();
        let (over, along, side) = ([[32.0, -20.0], [32.0, 20.0]], [[0.0, -1.0], [95.0, 1.0]], [[50.0, 20.0], [50.0, 4.0]]);
        assert_eq!(crossings(&p, 5.0, &[&over, &along, &side]), vec![32.0]);
    }

    #[test]
    fn a_portal_as_low_as_the_streets_need() {
        // (the trench at 100 m, the town 4 m over it from 10 m on: 2.1 m are missing for 6 m of cover)
        let g: Vec<f64> = (0..30).map(|k| if k < 2 { 100.0 } else { 104.0 }).collect();
        let at = |s: &[f64], long: f64| room(&g, 5.0, s, 100.0, long, 6.0, 5.0, 0.0, 2.6);
        assert!((at(&[60.0], 600.0).unwrap() - 97.9).abs() < 1e-9);
        assert_eq!(at(&[], 600.0), None);
        assert_eq!(at(&[60.0], 100.0), None);           // (nearer to its other end)
        assert_eq!(at(&[2.0, 60.0], 600.0), None);      // (one of them in the trench itself: 6.1 m)
        // (a street 2.5 m over the road: no lid)
        assert_eq!(room(&g, 5.0, &[60.0], 101.5, 600.0, 6.0, 5.0, 0.08, 9.0), None);
        // (one 120 m in, 2 m over the road, that the ramp gets under holds nothing up)
        let low: Vec<f64> = (0..30).map(|k| if k < 2 { 100.0 } else if k < 20 { 104.0 } else { 102.0 }).collect();
        assert!((room(&low, 5.0, &[20.0, 120.0], 100.0, 600.0, 6.0, 5.0, 0.08, 2.6).unwrap() - 98.54).abs() < 1e-9);
        // (5 m under the town: its box fits)
        assert_eq!(room(&g, 5.0, &[60.0], 99.0, 600.0, 6.0, 5.0, 0.0, 2.6), None);
        // (down at 8 % from 12 m on: the nearer street needs the most, from 39 m on none does)
        let down = |s: &[f64]| room(&g, 5.0, s, 100.0, 600.0, 6.0, 5.0, 0.08, 2.6);
        assert!((down(&[20.0, 60.0]).unwrap() - 98.54).abs() < 1e-9);
        assert_eq!(down(&[60.0]), None);
        assert_eq!(down(&[35.0]), Some(99.0));          // (0.26 m are missing: a metre, or the road would keep its height)
    }
}
