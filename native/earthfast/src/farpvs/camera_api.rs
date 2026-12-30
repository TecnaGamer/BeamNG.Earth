//! Scalar adapter for the per-pose visibility policy.
use super::camera::{self, CameraError, LookAhead};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
};

fn error(e: CameraError) -> PyErr {
    match e {
        CameraError::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
        CameraError::Infinite => {
            PyOverflowError::new_err("cannot convert float infinity to integer")
        }
        CameraError::Overflow => PyOverflowError::new_err((34, "Numerical result out of range")),
    }
}

#[pyfunction]
fn far_pvs_region(
    x: f64,
    y: f64,
    vx: f64,
    vy: f64,
    rules: (f64, f64, f64, f64, f64),
) -> PyResult<(f64, f64, f64)> {
    let (min_half, max_half, seconds, margin, step) = rules;
    LookAhead {
        min_half,
        max_half,
        seconds,
        margin,
        step,
    }
    .region(x, y, vx, vy, crate::py_hypot(vx, vy))
    .map_err(error)
}

#[pyfunction]
fn far_pvs_class(
    clear: f64,
    classes: Vec<f64>,
    margin: f64,
    previous: Option<usize>,
) -> Option<usize> {
    camera::eye_class(clear, &classes, margin, previous)
}

#[pyfunction]
fn far_pvs_ppr(height: f64, fov: f64, minimum: f64) -> PyResult<f64> {
    camera::pixels_per_radian(height, fov, minimum).map_err(error)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_CAMERA_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_pvs_region, m)?)?;
    m.add_function(wrap_pyfunction!(far_pvs_class, m)?)?;
    m.add_function(wrap_pyfunction!(far_pvs_ppr, m)?)
}
