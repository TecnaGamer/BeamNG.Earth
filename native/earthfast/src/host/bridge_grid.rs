//! Transitional adapter for the lane worker. No map or frame objects cross
//! this boundary. The tile vectors become independent NumPy arrays.
use super::bridge_steps::{bridge_tiles, Error};
use numpy::{ndarray::Array2, IntoPyArray, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::PyDict,
};

fn error(e: Error) -> PyErr {
    match e {
        Error::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
        Error::Infinite => PyOverflowError::new_err("cannot convert float infinity to integer"),
        Error::TooLong => PyValueError::new_err("Maximum allowed size exceeded"),
        Error::InvalidGrid => PyValueError::new_err("invalid bridge step spacing or zoom"),
    }
}

#[pyfunction]
fn bridge_step_tiles<'py>(
    py: Python<'py>,
    lat: f64,
    lon: f64,
    zoom: u32,
    spacing: f64,
    lines: Vec<PyReadonlyArray2<'py, f64>>,
) -> PyResult<Bound<'py, PyDict>> {
    let lines = lines
        .into_iter()
        .map(|line| {
            let a = line.as_array();
            if a.ncols() != 2 {
                return Err(PyValueError::new_err(
                    "expected bridge points with two coordinates",
                ));
            }
            Ok(a.rows().into_iter().map(|p| [p[0], p[1]]).collect())
        })
        .collect::<PyResult<Vec<_>>>()?;
    let tiles = py
        .detach(move || bridge_tiles([lat, lon], zoom, spacing, &lines))
        .map_err(error)?;
    let out = PyDict::new(py);
    for (key, steps) in tiles {
        let a = Array2::from_shape_vec((steps.len(), 4), steps.into_flattened())
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        out.set_item(key, a.into_pyarray(py))?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BRIDGE_STEPS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(bridge_step_tiles, m)?)
}
