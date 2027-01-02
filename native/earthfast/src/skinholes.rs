//! The road surfaces laid on the terrain where the terrain is cut away for a tunnel's opening (server/roadmesh.py build).
//! They followed the ground up behind the opening like a wall across it, which nothing stopped at: a motorway's lanes
//! over the mouth, or the tunnel's own approach (Malaga, GitHub #450).
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// A triangle beside an opening that comes down more than this (m) at a corner on the opening's edge hangs into it.
const HANG_M: f64 = 1.0;

/// Whether the triangle t stays with the squares of mask open (mask [j, i]: the square with its lower corner at
/// ((i0 + i) * cell, (j0 + j) * cell)): its middle in none of them, and it does not hang into one. follow_tris keeps a
/// surface at the road's level where the ground steps up; a triangle on the ground beside the opening then had its
/// corner on the shared edge down at the tunnel's floor, a tooth in front of the entrance.
fn stays(t: [[f64; 3]; 3], mask: &numpy::ndarray::ArrayView2<bool>, i0: i64, j0: i64, cell: f64) -> bool {
    let open = |x: f64, y: f64| {
        let (i, j) = ((x / cell).floor() - i0 as f64, (y / cell).floor() - j0 as f64);
        i >= 0.0 && j >= 0.0 && i < mask.ncols() as f64 && j < mask.nrows() as f64 && mask[[j as usize, i as usize]]
    };
    let mid = |k: usize| (t[0][k] + t[1][k] + t[2][k]) / 3.0;
    if open(mid(0), mid(1)) {
        return false;
    }
    let top = t.iter().fold(f64::NEG_INFINITY, |a, p| a.max(p[2]));
    let e = 1e-4 * cell;
    !t.iter().any(|p| top - p[2] > HANG_M
                  && [(-e, -e), (e, -e), (-e, e), (e, e)].iter().any(|d| open(p[0] + d.0, p[1] + d.1)))
}

/// (m,) bool: the triangles tris (m, 3) over pts (n, 3 or more) that stay with the squares of mask open (stays).
#[pyfunction]
pub fn tris_outside_holes<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, tris: PyReadonlyArray2<'py, i64>,
                               mask: PyReadonlyArray2<'py, bool>, i0: i64, j0: i64, cell: f64)
                               -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (p, t, m) = (pts.as_array(), tris.as_array(), mask.as_array());
    if p.ncols() < 3 || t.ncols() != 3 || t.iter().any(|&v| v < 0 || v as usize >= p.nrows()) || !(cell > 0.0) {
        return Err(pyo3::exceptions::PyValueError::new_err("points of three or more columns, triangles into them"));
    }
    let keep: Vec<bool> = t.rows().into_iter().map(|r| {
        let at = |k: usize| [p[[r[k] as usize, 0]], p[[r[k] as usize, 1]], p[[r[k] as usize, 2]]];
        stays([at(0), at(1), at(2)], &m, i0, j0, cell)
    }).collect();
    Ok(keep.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::arr2;

    #[test]
    fn a_triangle_goes_with_the_square_under_its_middle() {
        let m = arr2(&[[false, true], [false, false]]);
        let at = |x: f64, y: f64| stays([[x, y, 0.0], [x + 0.3, y, 0.0], [x, y + 0.3, 0.0]], &m.view(), -5, 2, 1.0);
        assert!(!at(-3.9, 2.1));                    // the square (-4, 2): open
        assert!(at(-4.9, 2.1) && at(-3.9, 3.1));    // beside and above it
        assert!(at(-2.9, 2.1) && at(-5.9, 2.1) && at(-3.9, 1.1) && at(f64::NAN, 2.1));      // off the mask
    }

    #[test]
    fn a_triangle_hanging_into_the_opening_goes_too() {
        let m = arr2(&[[false, true], [false, false]]);
        // on the ground over the open square (-4, 2), one corner on their shared edge (y = 3)
        let edge = |z: f64| stays([[-3.5, 3.0, z], [-3.2, 3.7, 4.0], [-3.8, 3.7, 4.0]], &m.view(), -5, 2, 1.0);
        assert!(!edge(0.0) && !edge(2.9));
        assert!(edge(4.0) && edge(3.1));            // level, or a slope: it stays
        // the low corner away from the opening; the high one at it
        assert!(stays([[-3.5, 3.0, 4.0], [-3.2, 3.7, 0.0], [-3.8, 3.7, 4.0]], &m.view(), -5, 2, 1.0));
    }
}
