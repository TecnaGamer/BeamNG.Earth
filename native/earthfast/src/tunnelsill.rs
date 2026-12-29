//! The sill before a tunnel's floor at its mouth.
//!
//! The ground is cut away for a tunnel in whole squares of 1 m, and the floor begins at the mouth's own line, which runs
//! askew to them: a slit up to 0.5 m wide stayed open across the lanes, a jolt or a wheel in a hole at every such mouth
//! (Fort McHenry's west mouths, "grooves" in the drives). The floor goes on past its mouth by more than a square's
//! diagonal, along its own grade and a little lower, so that it ends under the ground of the road before it: never over its mouth's
//! own height, since the road before it may be level.

use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::prelude::*;

/// The outer corners (left, right) of the sill of a floor whose edges end at l and r and come from ln and rn (a row
/// further in): `reach` m on, `fall` m under the floor's own grade there, between 3 falls and a fifth of one under it. None where an edge has no length.
fn sill(l: [f64; 3], ln: [f64; 3], r: [f64; 3], rn: [f64; 3], reach: f64, fall: f64) -> Option<[[f64; 3]; 2]> {
    // (one way and one grade for both edges, their middle's: on a bend the two would spread or cross)
    let d: [f64; 3] = std::array::from_fn(|i| (l[i] + r[i] - ln[i] - rn[i]) / 2.0);
    let run = (d[0] * d[0] + d[1] * d[1]).sqrt();
    if !(run > 1e-6) || !d[2].is_finite() {
        return None;
    }
    let up = (d[2] / run * reach).clamp(-2.0 * fall, 0.8 * fall);
    let step = [d[0] / run * reach, d[1] / run * reach, up - fall];
    Some([l, r].map(|p| std::array::from_fn(|i| p[i] + step[i])))
}

/// (2, 3) the sill's outer corners, left and right, of a floor's edge rows (k, 3) at its start or its end; None: no
/// length to go by. See the module's text.
#[pyfunction]
pub fn tunnel_sill<'py>(py: Python<'py>, left: PyReadonlyArray2<'py, f64>, right: PyReadonlyArray2<'py, f64>, at_end: bool,
                        reach: f64, fall: f64) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
    let (l, r) = (left.as_array(), right.as_array());
    let k = l.nrows();
    if l.ncols() != 3 || r.ncols() != 3 || r.nrows() != k {
        return Err(pyo3::exceptions::PyValueError::new_err("a floor's edges are (k, 3) and equally long"));
    }
    if k < 2 {
        return Ok(None);
    }
    let row = |a: &numpy::ndarray::ArrayView2<'_, f64>, i: usize| [a[[i, 0]], a[[i, 1]], a[[i, 2]]];
    // (its way and grade from the first row a metre in: a row 0.1 m in gives no grade)
    let e = if at_end { k - 1 } else { 0 };
    let run = |i: usize| (0..2).map(|c| ((l[[e, c]] + r[[e, c]] - l[[i, c]] - r[[i, c]]) / 2.0).powi(2)).sum::<f64>();
    let inner = |j: usize| if at_end { k - 1 - j } else { j };
    let n = (1..k).map(inner).find(|&i| run(i) >= 1.0).unwrap_or(inner(k - 1));
    Ok(sill(row(&l, e), row(&l, n), row(&r, e), row(&r, n), reach, fall)
        .map(|c| numpy::ndarray::arr2(&c).into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_sill_goes_on_along_the_floors_grade_and_under_it() {
        // a floor falling 5 % into the hill towards +x: out of its mouth the sill climbs with the road, 0.1 m under it
        let got = sill([0.0, 4.0, 10.0], [10.0, 4.0, 9.5], [0.0, -4.0, 10.0], [10.0, -4.0, 9.5], 1.5, 0.1).unwrap();
        for (c, y) in got.iter().zip([4.0, -4.0]) {
            assert!((c[0] + 1.5).abs() < 1e-9 && (c[1] - y).abs() < 1e-9 && (c[2] - (10.0 + 0.075 - 0.1)).abs() < 1e-9, "{c:?}");
        }
    }

    #[test]
    fn a_sill_never_stands_over_a_level_road_before_it() {
        for g in [0.08, 0.12, 0.2, 5.0] {
            let got = sill([0.0, 4.0, 10.0], [10.0, 4.0, 10.0 - 10.0 * g], [0.0, -4.0, 10.0], [10.0, -4.0, 10.0 - 10.0 * g],
                           1.5, 0.1).unwrap();
            assert!(got.iter().all(|c| c[2] < 10.0 - 0.015 && c[2] > 9.9), "{g}: {got:?}");
            // (and a floor that climbs into the hill does not take it down with it)
            let got = sill([0.0, 4.0, 10.0], [10.0, 4.0, 10.0 + 10.0 * g], [0.0, -4.0, 10.0], [10.0, -4.0, 10.0 + 10.0 * g],
                           1.5, 0.1).unwrap();
            assert!(got.iter().all(|c| c[2] >= 9.7 - 1e-9), "{g}: {got:?}");
        }
    }

    #[test]
    fn a_bend_keeps_the_sills_width_and_no_length_gives_none() {
        let got = sill([0.0, 4.0, 0.0], [3.0, 5.0, 0.0], [0.0, -4.0, 0.0], [5.0, -3.0, 0.0], 1.5, 0.1).unwrap();
        assert!(((got[0][1] - got[1][1]) - 8.0).abs() < 1e-9 && (got[0][0] - got[1][0]).abs() < 1e-9);
        assert!(sill([0.0; 3], [0.0; 3], [1.0; 3], [1.0; 3], 1.5, 0.1).is_none());
    }
}
