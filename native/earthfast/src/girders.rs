//! The girders of a Revamped deck under the road as it is drawn (roadmesh.deck). The deck's top comes from the road
//! system's faces, which come down to the ground over a bridge's last metres; the girders were hung under the bridge's
//! own height line, which does not: their tops stood through the lanes there (GitHub #2172, up to 0.8 m).
//!
//! IEEE + - * / and sorted orders only: the same bytes on every platform.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// m: a top farther than this over or under a girder's own height line is another deck's.
const REACH_M: f64 = 4.0;
const CELL_M: f64 = 4.0;

/// The height of triangle t at (x, y); None outside it.
fn height(t: &[[f64; 3]; 3], x: f64, y: f64) -> Option<f64> {
    let [a, b, c] = t;
    let d = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    if d.abs() < 1e-9 {
        return None;
    }
    let u = ((x - a[0]) * (c[1] - a[1]) - (y - a[1]) * (c[0] - a[0])) / d;
    let v = ((b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])) / d;
    const E: f64 = 1e-9;
    if u < -E || v < -E || u + v > 1.0 + E {
        return None;
    }
    Some(a[2] + u * (b[2] - a[2]) + v * (c[2] - a[2]))
}

/// The heights of a girder's rows (x, y, the height line's z) on the tops: at each row the top nearest its z within
/// REACH_M; a row off every top (past the deck's edge, in a gap) keeps its height over the nearest row that has one;
/// a girder with no top at all keeps its line.
pub(crate) fn follow(tops: &[[[f64; 3]; 3]], rows: &[Vec<[f64; 3]>]) -> Vec<Vec<f64>> {
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    for p in rows.iter().flatten() {
        for k in 0..2 {
            lo[k] = lo[k].min(p[k]);
            hi[k] = hi[k].max(p[k]);
        }
    }
    if !(lo[0] <= hi[0] && lo[1] <= hi[1]) {
        return rows.iter().map(|r| r.iter().map(|p| p[2]).collect()).collect();
    }
    let nx = ((hi[0] - lo[0]) / CELL_M) as usize + 1;
    let ny = ((hi[1] - lo[1]) / CELL_M) as usize + 1;
    let cell = |v: f64, k: usize, n: usize| (((v - lo[k]) / CELL_M).max(0.0) as usize).min(n - 1);
    let mut grid: Vec<Vec<u32>> = vec![Vec::new(); nx * ny];
    for (i, t) in tops.iter().enumerate() {
        let min = |k: usize| t[0][k].min(t[1][k]).min(t[2][k]);
        let max = |k: usize| t[0][k].max(t[1][k]).max(t[2][k]);
        if max(0) < lo[0] || min(0) > hi[0] || max(1) < lo[1] || min(1) > hi[1] {
            continue;
        }
        for cy in cell(min(1), 1, ny)..=cell(max(1), 1, ny) {
            for cx in cell(min(0), 0, nx)..=cell(max(0), 0, nx) {
                grid[cy * nx + cx].push(i as u32);
            }
        }
    }
    rows.iter().map(|r| {
        let off: Vec<Option<f64>> = r.iter().map(|p| {
            let mut best: Option<f64> = None;
            for &i in &grid[cell(p[1], 1, ny) * nx + cell(p[0], 0, nx)] {
                if let Some(z) = height(&tops[i as usize], p[0], p[1]) {
                    let d = z - p[2];
                    // (two as near, one over and one under it: the lower, which hides the girder under both)
                    if d.abs() <= REACH_M && best.is_none_or(|b| d.abs() < b.abs() || (d.abs() == b.abs() && d < b)) {
                        best = Some(d);
                    }
                }
            }
            best
        }).collect();
        r.iter().enumerate().map(|(i, p)| {
            let near = (0..off.len()).filter(|&j| off[j].is_some()).min_by_key(|&j| (i.abs_diff(j), j));
            p[2] + near.and_then(|j| off[j]).unwrap_or(0.0)
        }).collect()
    }).collect()
}

/// follow() for roadmesh.deck: tops (n, 9) the deck tops' triangles, pts (g * k, 3) g girders' edges of k rows each.
#[pyfunction]
pub fn girder_tops<'py>(py: Python<'py>, tops: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>, k: usize)
                        -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (tops, pts) = (tops.as_array(), pts.as_array());
    if tops.ncols() != 9 || pts.ncols() != 3 || k == 0 || pts.nrows() % k != 0 {
        return Err(PyValueError::new_err("girder_tops: tops (n, 9), pts (g * k, 3)"));
    }
    let t: Vec<[[f64; 3]; 3]> = tops.rows().into_iter()
        .map(|r| [[r[0], r[1], r[2]], [r[3], r[4], r[5]], [r[6], r[7], r[8]]]).collect();
    let p: Vec<[f64; 3]> = pts.rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let rows: Vec<Vec<[f64; 3]>> = p.chunks(k).map(|c| c.to_vec()).collect();
    Ok(py.detach(|| follow(&t, &rows)).concat().into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A deck 10 m wide along x, its top at z(x), in strips of 5 m.
    fn deck(x0: i32, x1: i32, z: impl Fn(f64) -> f64) -> Vec<[[f64; 3]; 3]> {
        (x0..x1).step_by(5).flat_map(|a| {
            let (a, b) = (a as f64, a as f64 + 5.0);
            let p = |x: f64, y: f64| [x, y, z(x)];
            [[p(a, -5.0), p(b, -5.0), p(b, 5.0)], [p(a, -5.0), p(b, 5.0), p(a, 5.0)]]
        }).collect()
    }

    fn line(x0: i32, x1: i32, z: f64) -> Vec<[f64; 3]> {
        (x0..=x1).step_by(5).map(|x| [x as f64, 2.0, z]).collect()
    }

    /// (GitHub #2172: a deck whose top comes down 1.2 m over its last 30 m)
    #[test]
    fn a_girder_comes_down_with_the_road_at_the_bridges_end() {
        let z = |x: f64| if x > 30.0 { 10.0 - 0.04 * (x - 30.0) } else { 10.0 };
        let got = &follow(&deck(0, 60, z), &[line(0, 60, 10.0)])[0];
        for (i, g) in got.iter().enumerate() {
            assert!((g - z(5.0 * i as f64)).abs() < 1e-9, "row {i}: {g}");
        }
    }

    #[test]
    fn a_girder_keeps_to_its_own_deck_of_two() {
        let mut tops = deck(0, 40, |_| 10.0);
        tops.extend(deck(0, 40, |_| 16.0));
        assert!(follow(&tops, &[line(0, 40, 10.3)])[0].iter().all(|&g| (g - 10.0).abs() < 1e-9));
        assert!(follow(&tops, &[line(0, 40, 15.6)])[0].iter().all(|&g| (g - 16.0).abs() < 1e-9));
        assert!(follow(&tops, &[line(0, 40, 25.0)])[0].iter().all(|&g| g == 25.0));
    }

    #[test]
    fn a_row_past_the_deck_goes_on_with_the_nearest_ones() {
        let got = &follow(&deck(10, 40, |_| 9.0), &[line(0, 50, 10.0)])[0];
        assert!(got.iter().all(|&g| (g - 9.0).abs() < 1e-9), "{got:?}");
    }
}
