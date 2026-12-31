//! What a median's barrier stands on where the ground between the two carriageways falls away under them (server/
//! medians.py tile_rows). Over an underpass the elevation's ground in the gap between two carriageways is the trench of
//! the road below: rails along the carriageways' edges followed it 6 m down, through the tunnel's roof into its lanes
//! (Malaga, GitHub #450).
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// m the ground under a barrier lies below the lower of its carriageways where it stops being the barrier's ground
/// (a grass median's ditch is no deeper) ...
const PIT_FROM_M: f64 = 1.5;
/// ... and from where on it has no say
const PIT_FULL_M: f64 = 3.0;
/// m from a carriageway's edge a rail still stands on that carriageway's ground
const EDGE_M: f64 = 1.0;
/// m the carriageway on the median's other side may lie further from the barrier's line than the nearer one
const SIDES_M: f64 = 0.5;

/// The height a barrier stands at over the point p: ground z, spread its rails' distance from the median's middle; the
/// carriageways (points, heights, half width). As the ground, or over a pit the carriageways' height for rails along
/// their edges; NaN (no barrier) for one in the middle of a pit.
fn seat(p: [f64; 2], z: f64, spread: f64, roads: &[(&[[f64; 2]], &[f64], f64)]) -> f64 {
    let mut got: Vec<(f64, f64)> = Vec::new();      // (from its edge, its height there)
    for (pts, zs, half) in roads {
        let mut best = (f64::INFINITY, f64::NAN);
        for i in 1..pts.len() {
            let (a, b) = (pts[i - 1], pts[i]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let t = (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy).max(1e-12)).clamp(0.0, 1.0);
            let (ex, ey) = (p[0] - a[0] - t * dx, p[1] - a[1] - t * dy);
            let d = (ex * ex + ey * ey).sqrt() - half;
            if d < best.0 {
                best = (d, zs[i - 1] + t * (zs[i] - zs[i - 1]));
            }
        }
        if best.1.is_finite() {
            got.push(best);
        }
    }
    let near = got.iter().fold(f64::INFINITY, |m, g| m.min(g.0));
    let low = got.iter().filter(|g| g.0 <= near + SIDES_M).fold(f64::INFINITY, |m, g| m.min(g.1));
    if !z.is_finite() || !low.is_finite() || low - z <= PIT_FROM_M {
        return z;
    }
    let v = ((low - z - PIT_FROM_M) / (PIT_FULL_M - PIT_FROM_M)).min(1.0);
    let up = v * v * (3.0 - 2.0 * v);
    if near - spread <= EDGE_M {
        z + (low - z) * up
    } else if up < 0.5 {
        z
    } else {
        f64::NAN
    }
}

/// seat for the points ends (n, 2) with the ground's heights z (n,) and the rails' spread (n,); the carriageways' points
/// pts (m, 2), heights zs (m,), offsets off (k + 1,) and half widths half (k,). (n,) heights.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn median_seat<'py>(py: Python<'py>, ends: PyReadonlyArray2<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                        spread: PyReadonlyArray1<'py, f64>, pts: PyReadonlyArray2<'py, f64>,
                        zs: PyReadonlyArray1<'py, f64>, off: PyReadonlyArray1<'py, i64>, half: PyReadonlyArray1<'py, f64>)
                        -> PyResult<Bound<'py, PyArray1<f64>>> {
    let bad = |s: &'static str| pyo3::exceptions::PyValueError::new_err(s);
    let (e, z, sp, p, h) = (ends.as_array(), z.as_array(), spread.as_array(), pts.as_array(), half.as_array());
    if e.ncols() != 2 || p.ncols() != 2 || e.nrows() != z.len() || sp.len() != z.len() {
        return Err(bad("one point, height and spread per end"));
    }
    let line: Vec<[f64; 2]> = p.rows().into_iter().map(|r| [r[0], r[1]]).collect();
    let lz = zs.as_array().to_vec();
    let off: Vec<usize> = off.as_array().iter().map(|&o| usize::try_from(o).unwrap_or(usize::MAX)).collect();
    if lz.len() != line.len() || off.len() != h.len() + 1 || off.windows(2).any(|w| w[0] > w[1]) || off[h.len()] != line.len() {
        return Err(bad("one height per point and the lines' offsets"));
    }
    let roads: Vec<(&[[f64; 2]], &[f64], f64)> =
        (0..h.len()).map(|k| (&line[off[k]..off[k + 1]], &lz[off[k]..off[k + 1]], h[k])).collect();
    let out: Vec<f64> = (0..z.len()).map(|i| seat([e[[i, 0]], e[[i, 1]]], z[i], sp[i], &roads)).collect();
    Ok(out.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Two carriageways along y, 6 m wide, gap m between their edges, at 7 and 7.4 m: a barrier's height in the middle.
    fn at(gap: f64, spread: f64, z: f64) -> f64 {
        let (e, w) = ([[3.0 + gap / 2.0, -50.0], [3.0 + gap / 2.0, 50.0]], [[-3.0 - gap / 2.0, -50.0], [-3.0 - gap / 2.0, 50.0]]);
        seat([0.0, 1.0], z, spread, &[(&e, &[7.0, 7.0], 3.0), (&w, &[7.4, 7.4], 3.0)])
    }

    #[test]
    fn rails_along_the_edges_stay_up_over_a_trench() {
        for z in [7.2, 6.8, 6.0, 5.5] {
            assert!(at(8.0, 3.25, z).to_bits() == z.to_bits(), "a ditch is the barrier's ground: {z}");
        }
        assert!((at(8.0, 3.25, 0.3) - 7.0).abs() < 1e-9);
        // (evenly between, never lower than where the ground is higher by a step)
        let up: Vec<f64> = (0..=20).map(|i| at(8.0, 3.25, 5.5 - 0.1 * f64::from(i))).collect();
        assert!(up.iter().all(|v| (4.9..=7.0).contains(v)), "{up:?}");
    }

    #[test]
    fn none_stands_in_the_middle_of_a_trench() {
        assert!(at(8.0, 0.25, 0.3).is_nan());
        assert!(at(8.0, 0.25, 6.0) == 6.0);
        // (a narrow gap's middle is the carriageways' own edge)
        assert!((at(2.0, 0.25, 0.3) - 7.0).abs() < 1e-9);
    }

    #[test]
    fn no_carriageway_no_change() {
        assert!(seat([0.0, 0.0], 1.0, 0.0, &[]) == 1.0);
        let l = [[0.0, 0.0], [10.0, 0.0]];
        assert!(seat([0.0, 0.0], 1.0, 0.0, &[(&l, &[f64::NAN, f64::NAN], 3.0)]) == 1.0);
    }
}
