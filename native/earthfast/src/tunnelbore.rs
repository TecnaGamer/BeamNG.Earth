//! roads.retaining_walls: a street's walls over a tunnel. The ground beside a street that runs over a tunnel's portal
//! falls into the motorway's trench, and the street's parapet or retaining wall was built all the way down to it: a
//! pillar in the motorway's lane under the vault (Fort McHenry's west mouth). Here a wall ends on the tube it crosses,
//! and none stands in an open trench's lanes. IEEE products, sums and comparisons only: the same on every machine.
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// Tunnel parts near a tile: points [x, y, floor], part i's from starts[i] to starts[i + 1], each part's half width
/// (m) and its roof over the floor (m; NaN: open to the sky).
pub struct Bores<'a> {
    pub pts: &'a [[f64; 3]],
    pub starts: &'a [usize],
    pub half: &'a [f64],
    pub roof: &'a [f64],
}

/// The wall's foot at p: `foot` where no bore lies between it and `top`, the highest roof it stands on where that is
/// under its top, NaN where no wall can stand (it is in the tube to its top, or in an open trench).
pub fn foot_over(p: [f64; 2], foot: f64, top: f64, b: &Bores) -> f64 {
    let mut out = foot;
    for i in 0..b.half.len() {
        let (s, e) = (b.starts[i], b.starts[i + 1]);
        for k in s..e.saturating_sub(1) {
            let (u, v) = (b.pts[k], b.pts[k + 1]);
            let (dx, dy) = (v[0] - u[0], v[1] - u[1]);
            let l2 = dx * dx + dy * dy;
            if l2 <= 0.0 {
                continue;
            }
            let t = ((p[0] - u[0]) * dx + (p[1] - u[1]) * dy) / l2;
            // (nothing past the part's own two ends: the approach's walls start there)
            if (t < 0.0 && k == s) || (t > 1.0 && k + 2 == e) {
                continue;
            }
            let t = t.clamp(0.0, 1.0);
            let (ox, oy) = (p[0] - u[0] - t * dx, p[1] - u[1] - t * dy);
            if ox * ox + oy * oy >= b.half[i] * b.half[i] {
                continue;
            }
            let floor = u[2] + t * (v[2] - u[2]);
            if floor >= top {
                continue;
            }
            let roof = floor + b.roof[i];
            if roof.is_nan() || roof >= top {
                return f64::NAN;
            }
            out = out.max(roof);
        }
    }
    out
}

/// foot_over per point xy (k, 2) with the wall's foot and top there (k,).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn wall_foot_over_bores<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, foot: PyReadonlyArray1<'py, f64>,
                                 top: PyReadonlyArray1<'py, f64>, pts: PyReadonlyArray2<'py, f64>,
                                 starts: PyReadonlyArray1<'py, i64>, half: PyReadonlyArray1<'py, f64>,
                                 roof: PyReadonlyArray1<'py, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (xy, pts) = (xy.as_array(), pts.as_array());
    let (foot, top) = (foot.as_array().to_vec(), top.as_array().to_vec());
    let (half, roof) = (half.as_array().to_vec(), roof.as_array().to_vec());
    let st: Vec<usize> = starts.as_array().iter().filter_map(|&v| usize::try_from(v).ok()).collect();
    let fits = xy.ncols() == 2 && pts.ncols() == 3 && foot.len() == xy.nrows() && top.len() == foot.len()
        && roof.len() == half.len() && st.len() == half.len() + 1 && starts.as_array().len() == st.len()
        && st.windows(2).all(|w| w[0] <= w[1]) && st[st.len() - 1] <= pts.nrows();
    if !fits {
        return Err(pyo3::exceptions::PyValueError::new_err("wall_foot_over_bores: the arrays do not fit"));
    }
    let p: Vec<[f64; 3]> = pts.rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let b = Bores { pts: &p, starts: &st, half: &half, roof: &roof };
    let got: Vec<f64> = xy.rows().into_iter().enumerate().map(|(i, r)| foot_over([r[0], r[1]], foot[i], top[i], &b)).collect();
    Ok(got.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    const LINE: [[f64; 3]; 3] = [[0.0, 0.0, -4.0], [20.0, 0.0, -4.0], [40.0, 0.0, -4.0]];

    fn at(x: f64, y: f64, foot: f64, top: f64, roof: f64) -> f64 {
        foot_over([x, y], foot, top, &Bores { pts: &LINE, starts: &[0, 3], half: &[8.0], roof: &[roof] })
    }

    #[test]
    fn a_wall_stands_on_the_tube_it_crosses() {
        assert_eq!(at(10.0, 1.0, -4.4, 3.2, 6.8), 2.8);
        assert_eq!(at(20.0, -7.9, -4.4, 3.2, 6.8), 2.8);
        // (over the roof already, or under the floor: as it was)
        assert_eq!(at(10.0, 1.0, 5.0, 8.0, 6.8), 5.0);
        assert_eq!(at(10.0, 1.0, -9.0, -5.0, 6.8), -9.0);
        // (in the tube to its top)
        assert!(at(10.0, 1.0, -4.4, 0.0, 6.8).is_nan());
    }

    #[test]
    fn none_stands_in_an_open_trench() {
        assert!(at(10.0, 1.0, -4.4, 3.2, f64::NAN).is_nan());
    }

    #[test]
    fn walls_beside_a_bore_and_past_its_end_stay() {
        assert_eq!(at(10.0, 8.1, -4.4, 3.2, 6.8), -4.4);
        assert_eq!(at(-0.5, 1.0, -4.4, 3.2, 6.8), -4.4);
        assert_eq!(at(40.5, 1.0, -4.4, 3.2, 6.8), -4.4);
    }
}
