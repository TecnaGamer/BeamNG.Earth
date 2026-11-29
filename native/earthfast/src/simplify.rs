//! Ramer-Douglas-Peucker on closed rings, the kernel behind `mapgeom.simplify_rings`.
//!
//! A ring arrives as f64 rows (x, y[, z…]); the distance is measured in every column, as the Python loop did
//! (`sq(p - p0).sum(1)` over the whole row). The split point, the clip to the segment's ends and the "keep at least four
//! vertices, else return the ring itself" rule are the same as `mapgeom.simplify_ring`'s, so a building outlines the
//! same walls before and after the port: only the loop left Python. No rounding is introduced: the arithmetic is the
//! same order of operations (`a + t*b`, never `mul_add`), and the comparisons are the same `>` on `tol * tol`.
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// The rows to keep of an open polyline (`sidewalks.simplify`): Douglas-Peucker on the clipped segment distance over
/// every column, ends always kept, and fewer than three rows means all of them. The split point is the first maximum of
/// the squared distance, as numpy's `argmax` picked it, and a row is split on only when that distance is over
/// `tol * tol`.
pub fn simplify_index_rows(pts: &[Vec<f64>], cols: usize, tol: f64) -> Vec<usize> {
    let k = pts.len();
    if k <= 2 || cols == 0 {
        return (0..k).collect();
    }
    let tol2 = tol * tol;
    let mut keep = vec![false; k];
    keep[0] = true;
    keep[k - 1] = true;
    let mut stack: Vec<(usize, usize)> = vec![(0, k - 1)];
    while let Some((a, b)) = stack.pop() {
        if b - a < 2 {
            continue;
        }
        let mut pick = a + 1;
        let mut worst = f64::NEG_INFINITY;
        for i in (a + 1)..b {
            let d2 = seg_dist2(&pts[i], &pts[a], &pts[b]);
            if d2 > worst {
                worst = d2;
                pick = i;
            }
        }
        if worst > tol2 {
            keep[pick] = true;
            stack.push((a, pick));
            stack.push((pick, b));
        }
    }
    (0..k).filter(|&i| keep[i]).collect()
}

/// The rows to keep of a polyline whose height matters too (`roads.simplify`): the distance is the perpendicular one to
/// the chord in xy (`|ab x ap| / |ab|`, not clipped to the chord), and with `ztol` a row is also kept where its height is
/// more than `ztol` off the chord's own, counted as `dz * tol / ztol` so one comparison decides both.
pub fn simplify_polyline_rows(pts: &[Vec<f64>], cols: usize, tol: f64, ztol: Option<f64>) -> Vec<usize> {
    let k = pts.len();
    if k < 3 || cols < 2 {
        return (0..k).collect();
    }
    let mut keep = vec![false; k];
    keep[0] = true;
    keep[k - 1] = true;
    let mut stack: Vec<(usize, usize)> = vec![(0, k - 1)];
    while let Some((i, j)) = stack.pop() {
        if j - i < 2 {
            continue;
        }
        let (ax, ay) = (pts[i][0], pts[i][1]);
        let (dx, dy) = (pts[j][0] - ax, pts[j][1] - ay);
        let l = dx.hypot(dy);
        let mut pick = i + 1;
        let mut worst = f64::NEG_INFINITY;
        for m in (i + 1)..j {
            let d = if l < 1e-9 {
                (pts[m][0] - ax).hypot(pts[m][1] - ay)
            } else {
                (dx * (pts[m][1] - ay) - dy * (pts[m][0] - ax)).abs() / l
            };
            let d = match ztol {
                Some(z) if cols >= 3 && z != 0.0 => {
                    let t = if l >= 1e-9 {
                        (((pts[m][0] - ax) * dx + (pts[m][1] - ay) * dy) / (l * l)).clamp(0.0, 1.0)
                    } else {
                        0.0
                    };
                    let dz = (pts[m][2] - (pts[i][2] + t * (pts[j][2] - pts[i][2]))).abs() * (tol / z);
                    if dz > d { dz } else { d }
                }
                _ => d,
            };
            if d > worst {
                worst = d;
                pick = m;
            }
        }
        if worst > tol {
            keep[pick] = true;
            stack.push((i, pick));
            stack.push((pick, j));
        }
    }
    (0..k).filter(|&i| keep[i]).collect()
}

/// Squared distance from `p` to the segment `a`-`b`, in every column (as the numpy broadcast did).
fn seg_dist2(p: &[f64], a: &[f64], b: &[f64]) -> f64 {
    let mut l2 = 0.0;
    for c in 0..a.len() {
        let s = b[c] - a[c];
        l2 += s * s;
    }
    if l2 > 0.0 {
        let mut dot = 0.0;
        for c in 0..a.len() {
            dot += (p[c] - a[c]) * (b[c] - a[c]);
        }
        let mut t = dot / l2;
        if t < 0.0 {
            t = 0.0;                        // np.clip(t, 0.0, 1.0)
        } else if t > 1.0 {
            t = 1.0;
        }
        let mut d2 = 0.0;
        for c in 0..a.len() {
            let s = b[c] - a[c];
            let d = (p[c] - a[c]) - t * s;
            d2 += d * d;
        }
        d2
    } else {
        // (the two ends are one point: the distance to it, as the Python took `rel` itself then)
        let mut d2 = 0.0;
        for c in 0..a.len() {
            let d = p[c] - a[c];
            d2 += d * d;
        }
        d2
    }
}

/// One ring: the rows to keep, in order. Fewer than four kept rows: every row (the ring kept whole).
pub fn simplify_ring_rows(pts: &[Vec<f64>], cols: usize, tol: f64) -> Vec<usize> {
    let k = pts.len();
    let all = || (0..k).collect::<Vec<usize>>();
    if k <= 4 || cols == 0 {
        return all();
    }
    let tol2 = tol * tol;
    let mut keep = vec![false; k];
    // a closed ring's ends are one point: split it at the vertex farthest from the first (the first maximum, as argmax)
    let mut far = 0;
    let mut best = f64::NEG_INFINITY;
    for i in 0..k {
        let mut d2 = 0.0;
        for c in 0..cols {
            let d = pts[i][c] - pts[0][c];
            d2 += d * d;
        }
        if d2 > best {
            best = d2;
            far = i;
        }
    }
    keep[0] = true;
    keep[far] = true;
    keep[k - 1] = true;
    let mut stack: Vec<(usize, usize)> = vec![(0, far), (far, k - 1)];
    while let Some((a, b)) = stack.pop() {
        if b - a < 2 {
            continue;
        }
        let mut pick = a + 1;
        let mut worst = f64::NEG_INFINITY;
        for i in (a + 1)..b {
            let d2 = seg_dist2(&pts[i], &pts[a], &pts[b]);
            if d2 > worst {
                worst = d2;
                pick = i;
            }
        }
        if worst > tol2 {
            keep[pick] = true;
            stack.push((a, pick));
            stack.push((pick, b));
        }
    }
    let kept: Vec<usize> = (0..k).filter(|&i| keep[i]).collect();
    if kept.len() >= 4 {
        kept
    } else {
        all()
    }
}

/// `mapgeom.simplify_rings`: each ring simplified at `tol`, in one call (a ring per call costs more in the crossing
/// than in the loop: the building and polygon outlines are rings of ten to a few hundred vertices).
#[pyfunction]
pub fn simplify_rings<'py>(py: Python<'py>, rings: Vec<PyReadonlyArray2<'py, f64>>, tol: f64)
                           -> PyResult<Vec<Bound<'py, PyArray2<f64>>>> {
    let mut out = Vec::with_capacity(rings.len());
    for (n, ring) in rings.iter().enumerate() {
        let a = ring.as_array();
        let (k, cols) = (a.shape()[0], a.shape()[1]);
        if cols < 2 {
            return Err(PyValueError::new_err(format!("simplify_rings: ring {n} has {cols} columns")));
        }
        let rows: Vec<Vec<f64>> = (0..k).map(|i| (0..cols).map(|c| a[[i, c]]).collect()).collect();
        let keep = simplify_ring_rows(&rows, cols, tol);
        let mut flat = Vec::with_capacity(keep.len() * cols);
        for &i in &keep {
            flat.extend_from_slice(&rows[i]);
        }
        let arr = numpy::ndarray::Array2::from_shape_vec((keep.len(), cols), flat)
            .map_err(|e| PyValueError::new_err(format!("simplify_rings: {e}")))?;
        out.push(arr.into_pyarray(py));
    }
    Ok(out)
}

/// `sidewalks.simplify`: the kept row indices of one polyline, in one call.
#[pyfunction]
pub fn simplify_indices<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, tol: f64)
                             -> PyResult<Bound<'py, numpy::PyArray1<i64>>> {
    let a = pts.as_array();
    let (k, cols) = (a.shape()[0], a.shape()[1]);
    let rows: Vec<Vec<f64>> = (0..k).map(|i| (0..cols).map(|c| a[[i, c]]).collect()).collect();
    let keep: Vec<i64> = simplify_index_rows(&rows, cols, tol).into_iter().map(|i| i as i64).collect();
    Ok(numpy::ndarray::Array1::from_vec(keep).into_pyarray(py))
}

/// `roads.simplify`: one polyline simplified at `tol` (and `ztol` for its heights), every column of the kept rows kept.
#[pyfunction]
#[pyo3(signature = (pts, tol, ztol=None))]
pub fn simplify_polyline<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, tol: f64, ztol: Option<f64>)
                              -> PyResult<Bound<'py, PyArray2<f64>>> {
    let a = pts.as_array();
    let (k, cols) = (a.shape()[0], a.shape()[1]);
    if cols < 2 {
        return Err(PyValueError::new_err(format!("simplify_polyline: {cols} columns")));
    }
    let rows: Vec<Vec<f64>> = (0..k).map(|i| (0..cols).map(|c| a[[i, c]]).collect()).collect();
    let keep = simplify_polyline_rows(&rows, cols, tol, ztol);
    let mut flat = Vec::with_capacity(keep.len() * cols);
    for &i in &keep {
        flat.extend_from_slice(&rows[i]);
    }
    let arr = numpy::ndarray::Array2::from_shape_vec((keep.len(), cols), flat)
        .map_err(|e| PyValueError::new_err(format!("simplify_polyline: {e}")))?;
    Ok(arr.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ring(v: &[(f64, f64)]) -> (Vec<Vec<f64>>, usize) {
        (v.iter().map(|&(x, y)| vec![x, y]).collect(), 2)
    }

    #[test]
    fn a_small_ring_is_kept_whole() {
        let (p, c) = ring(&[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]);
        assert_eq!(simplify_ring_rows(&p, c, 1.0), vec![0, 1, 2, 3]);
    }

    #[test]
    fn collinear_vertices_go_and_a_corner_stays() {
        // a square's side drawn with points on it: the middle ones are within tol of the line, the corners are not
        let (p, c) = ring(&[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (3.0, 0.0), (3.0, 3.0), (3.0, 6.0), (0.0, 6.0),
                            (0.0, 3.0), (0.0, 0.0)]);
        let keep = simplify_ring_rows(&p, c, 0.5);
        let kept: Vec<Vec<f64>> = keep.iter().map(|&i| p[i].clone()).collect();
        assert_eq!(kept, vec![vec![0.0, 0.0], vec![3.0, 0.0], vec![3.0, 6.0], vec![0.0, 6.0], vec![0.0, 0.0]]);
    }

    #[test]
    fn a_tight_tolerance_keeps_everything_it_must() {
        let (p, c) = ring(&[(0.0, 0.0), (1.0, 0.4), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0), (0.0, 0.0)]);
        assert_eq!(simplify_ring_rows(&p, c, 0.1).len(), 6, "0.4 m off the line is kept at 0.1 m");
        let loose = simplify_ring_rows(&p, c, 0.5);
        assert_eq!(loose.len(), 5, "and dropped at 0.5 m");
        assert!(!loose.contains(&1));
    }

    #[test]
    fn the_first_farthest_vertex_splits_the_ring() {
        // two candidates at the same distance: the lower index wins, as numpy's argmax does
        let (p, c) = ring(&[(0.0, 0.0), (5.0, 0.0), (0.0, 5.0), (0.0, 0.0), (0.0, 1.0)]);
        let keep = simplify_ring_rows(&p, c, 0.0);
        assert_eq!(keep[1], 1);
    }

    #[test]
    fn degenerate_repeats_do_not_loop_forever() {
        let (p, c) = ring(&[(1.0, 1.0); 9]);
        let keep = simplify_ring_rows(&p, c, 0.0);
        assert!(keep.len() >= 4);
        assert_eq!(keep[0], 0);
        assert_eq!(*keep.last().unwrap(), 8);
    }

    #[test]
    fn columns_beyond_the_first_two_are_kept() {
        let p = vec![vec![0.0, 0.0, 7.0], vec![1.0, 0.0, 7.0], vec![2.0, 0.0, 7.0], vec![2.0, 2.0, 7.0],
                     vec![0.0, 2.0, 7.0], vec![0.0, 0.0, 7.0]];
        let keep = simplify_ring_rows(&p, 3, 0.5);
        for &i in &keep {
            assert_eq!(p[i][2], 7.0);
        }
    }

    fn line(v: &[(f64, f64)]) -> (Vec<Vec<f64>>, usize) {
        (v.iter().map(|&(x, y)| vec![x, y]).collect(), 2)
    }

    #[test]
    fn a_short_open_line_is_kept_whole() {
        let (p, c) = line(&[(0.0, 0.0), (5.0, 0.0)]);
        assert_eq!(simplify_index_rows(&p, c, 1.0), vec![0, 1]);
        assert_eq!(simplify_polyline_rows(&p, c, 1.0, None), vec![0, 1]);
    }

    #[test]
    fn a_straight_open_line_keeps_its_ends() {
        let (p, c) = line(&[(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (3.0, 0.0)]);
        assert_eq!(simplify_index_rows(&p, c, 0.01), vec![0, 3]);
        assert_eq!(simplify_polyline_rows(&p, c, 0.01, None), vec![0, 3]);
    }

    #[test]
    fn a_bend_is_kept_at_its_own_tolerance() {
        let (p, c) = line(&[(0.0, 0.0), (5.0, 0.3), (10.0, 0.0)]);
        assert_eq!(simplify_index_rows(&p, c, 0.1), vec![0, 1, 2], "0.3 m off the line is kept at 0.1 m");
        assert_eq!(simplify_index_rows(&p, c, 0.5), vec![0, 2]);
        assert_eq!(simplify_polyline_rows(&p, c, 0.1, None), vec![0, 1, 2]);
        assert_eq!(simplify_polyline_rows(&p, c, 0.5, None), vec![0, 2]);
    }

    #[test]
    fn a_rise_on_a_straight_line_is_kept_when_its_height_matters() {
        // a deck drawn straight in xy but rising 2 m in the middle: xy alone drops the rise, ztol keeps it
        let p = vec![vec![0.0, 0.0, 0.0], vec![5.0, 0.0, 2.0], vec![10.0, 0.0, 0.0]];
        assert_eq!(simplify_polyline_rows(&p, 3, 0.25, None), vec![0, 2]);
        assert_eq!(simplify_polyline_rows(&p, 3, 0.25, Some(0.05)), vec![0, 1, 2]);
    }

    #[test]
    fn the_first_farthest_vertex_splits_an_open_line() {
        let (p, c) = line(&[(0.0, 0.0), (2.0, 1.0), (2.0, -1.0), (4.0, 0.0)]);
        let keep = simplify_index_rows(&p, c, 0.5);
        assert_eq!(keep[1], 1, "the lower index wins a tie, as argmax does");
    }

    #[test]
    fn a_degenerate_open_line_keeps_its_ends() {
        let (p, c) = line(&[(1.0, 1.0); 6]);
        let keep = simplify_index_rows(&p, c, 0.0);
        assert_eq!(keep, vec![0, 5]);
    }
}
