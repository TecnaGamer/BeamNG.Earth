//! Local AI graph geometry. All input coordinates and elevations are already in the anchor frame.
use crate::dm::Dm;
use numpy::{
    ndarray::{ArrayView1, ArrayView2},
    IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn speeds(xy: ArrayView2<'_, f64>, target: f64, curve: f64, brake: f64) -> Vec<f64> {
    let n = xy.nrows();
    let mut v2 = vec![target * target; n];
    let mut lengths = Vec::with_capacity(n.saturating_sub(1));
    let mut prev = (0., 0.);
    for i in 1..n {
        let (dx, dy) = (xy[[i, 0]] - xy[[i - 1, 0]], xy[[i, 1]] - xy[[i - 1, 1]]);
        let len = dx.dhypot(dy);
        if i >= 2 {
            let (ax, ay) = prev;
            let cross = (ax * dy - ay * dx).abs();
            let radius = if cross > 1e-6 {
                lengths[i - 2] * len * (ax + dx).dhypot(ay + dy) / (2. * cross)
            } else if ax * dx + ay * dy < 0. {
                0. // Collinear reversal.
            } else {
                f64::INFINITY
            };
            let floor = 10. / 3.6;
            let cap = curve * radius;
            // numpy.minimum and maximum propagate NaN. The braking passes below use Python min.
            if cap.is_nan() {
                v2[i - 1] = cap;
            } else if !v2[i - 1].is_nan() {
                v2[i - 1] = v2[i - 1].min(cap.max(floor * floor));
            }
        }
        prev = (dx, dy);
        lengths.push(len);
    }
    // Both approaches must slow down for a bend. Stay in squared speeds until both passes finish.
    for (i, &length) in lengths.iter().enumerate() {
        let bound = v2[i] + 2. * brake * length;
        if bound < v2[i + 1] {
            v2[i + 1] = bound;
        }
    }
    for (i, &length) in lengths.iter().enumerate().rev() {
        let bound = v2[i + 1] + 2. * brake * length;
        if bound < v2[i] {
            v2[i] = bound;
        }
    }
    for v in &mut v2 {
        *v = v.sqrt();
    }
    v2
}

#[pyfunction]
fn nav_speed_profile<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    width: f64,
    oneway: bool,
    limit: f64,
    urban: bool,
    settings: (f64, f64, f64, f64),
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let xy = xy.as_array();
    if xy.ncols() != 2 {
        return Err(PyValueError::new_err("expected XY road points"));
    }
    let (narrow, slow, curve, brake) = settings;
    let target = if urban && !oneway && width < narrow && slow < limit {
        slow
    } else {
        limit
    };
    Ok(speeds(xy, target, curve, brake).into_pyarray(py))
}

type Part<'py> = (PyReadonlyArray2<'py, f64>, PyReadonlyArray1<'py, f64>);

#[derive(Debug)]
enum ProfileError {
    Invalid(&'static str),
    MissingHeight(usize, usize),
}

impl From<ProfileError> for PyErr {
    fn from(error: ProfileError) -> Self {
        match error {
            ProfileError::Invalid(reason) => PyValueError::new_err(reason),
            ProfileError::MissingHeight(index, size) => PyIndexError::new_err(format!(
                "index {index} is out of bounds for axis 0 with size {size}"
            )),
        }
    }
}

/// The end tolerance is measured along the winning segment, not across it. A nearby lane
/// section may borrow a bridge's height sideways but a node beyond its end must stay on ground.
fn project(
    xy: ArrayView2<'_, f64>,
    z: ArrayView1<'_, f64>,
    x: f64,
    y: f64,
    reach: f64,
    end_tol: Option<f64>,
) -> Result<Option<(f64, f64)>, ProfileError> {
    let n = xy.nrows();
    if n < 2 {
        return Err(ProfileError::Invalid(
            "attempt to get argmin of an empty sequence",
        ));
    }
    if xy.ncols() != 2 {
        return Err(ProfileError::Invalid("expected XY part vertices"));
    }
    let mut best = f64::INFINITY;
    let mut k = 0;
    let mut fraction = 0.;
    let mut past = 0.;
    for i in 0..n - 1 {
        let (a, b) = (xy[[i, 0]], xy[[i, 1]]);
        let (dx, dy) = (xy[[i + 1, 0]] - a, xy[[i + 1, 1]] - b);
        let l2 = (dx * dx + dy * dy).max(1e-12);
        let raw = ((x - a) * dx + (y - b) * dy) / l2;
        let t = raw.clamp(0., 1.);
        let dist = (a + t * dx - x).dhypot(b + t * dy - y);
        // argmin picks the first NaN, which then fails the strict reach comparison.
        if dist.is_nan() {
            return Ok(None);
        }
        if dist < best {
            best = dist;
            k = i;
            fraction = t;
            past = if i == 0 && raw < 0. {
                -raw * l2.sqrt()
            } else if i == n - 2 && raw > 1. {
                (raw - 1.) * l2.sqrt()
            } else {
                0.
            };
        }
    }
    if best < reach && !end_tol.is_some_and(|tol| past > tol) {
        if z.len() <= k + 1 {
            return Err(ProfileError::MissingHeight(k.max(z.len()), z.len()));
        }
        Ok(Some((best, z[k] + fraction * (z[k + 1] - z[k]))))
    } else {
        Ok(None)
    }
}

#[pyfunction]
#[pyo3(signature=(parts,x,y,reach,end_tol))]
fn nav_part_z(
    parts: Vec<Part<'_>>,
    x: f64,
    y: f64,
    reach: f64,
    end_tol: Option<f64>,
) -> PyResult<Option<f64>> {
    let mut height = None;
    let mut nearest = reach;
    for (xy, z) in parts {
        if let Some((dist, h)) = project(xy.as_array(), z.as_array(), x, y, nearest, end_tol)? {
            nearest = dist;
            height = Some(h);
        }
    }
    Ok(height)
}

#[pyfunction]
#[pyo3(signature=(parts,points,reach,end_tol))]
fn nav_open_floor(
    parts: Vec<Part<'_>>,
    points: PyReadonlyArray2<'_, f64>,
    reach: f64,
    end_tol: Option<f64>,
) -> PyResult<bool> {
    let points = points.as_array();
    if points.nrows() == 0 {
        return Ok(false);
    }
    if points.ncols() != 2 {
        return Err(PyValueError::new_err("expected XY tunnel points"));
    }
    // The same part must cover every point. Never bridge an unbuilt gap with two separate floors.
    'part: for (xy, z) in parts {
        let (xy, z) = (xy.as_array(), z.as_array());
        for p in points.rows() {
            if project(xy, z, p[0], p[1], reach, end_tol)?.is_none() {
                continue 'part;
            }
        }
        return Ok(true);
    }
    Ok(false)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("NAV_PROFILE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(nav_speed_profile, m)?)?;
    m.add_function(wrap_pyfunction!(nav_part_z, m)?)?;
    m.add_function(wrap_pyfunction!(nav_open_floor, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::{arr1, arr2};
    #[test]
    fn first_segment_and_strict_reach() {
        let xy = arr2(&[[0., 0.], [4., 0.], [0., 0.]]);
        let z = arr1(&[0., 4., 20.]);
        let hit = |x, y| project(xy.view(), z.view(), x, y, 1.5, None).unwrap();
        assert_eq!(hit(2., 1.), Some((1., 2.)));
        assert_eq!(hit(2., 1.5), None);
    }
    #[test]
    fn sideways_reach_and_ends() {
        let xy = arr2(&[[0., 0.], [4., 0.]]);
        let z = arr1(&[0., 4.]);
        let hit = |x| {
            project(xy.view(), z.view(), x, 3., 8., Some(1.5))
                .unwrap()
                .map(|v| v.1)
        };
        assert_eq!(hit(-1.5), Some(0.));
        assert_eq!(hit(-1.501), None);
        assert_eq!(hit(5.5), Some(4.));
        assert_eq!(hit(5.501), None);
    }
    #[test]
    fn slow_on_both_approaches() {
        let xy = arr2(&[[0., 0.], [10., 0.], [0., 0.]]);
        let v = speeds(xy.view(), f64::INFINITY, 2., 2.5);
        assert_eq!(v[1], 10. / 3.6);
        assert_eq!(v[0], v[2]);
        assert_eq!(v[0], (v[1] * v[1] + 50.).sqrt());
    }
}
