//! Share one read-only climate grid with landcover, snow and cliffs.
mod core;
use numpy::{ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
};
use std::path::PathBuf;

#[pyfunction]
fn climate_grid(py: Python<'_>, path: PathBuf) -> PyResult<Bound<'_, PyArray2<u8>>> {
    let data = py.detach(|| core::read_grid(&path))?;
    let array = Array2::from_shape_vec((core::HEIGHT, core::WIDTH), data)
        .map_err(|_| PyValueError::new_err("invalid climate grid"))?
        .into_pyarray(py);
    array.call_method1("setflags", (false,))?;
    Ok(array)
}

fn check(grid: &[u8]) -> PyResult<()> {
    if grid.len() != core::WIDTH * core::HEIGHT {
        return Err(PyValueError::new_err("invalid climate grid"));
    }
    Ok(())
}

#[pyfunction]
fn climate_point(grid: PyReadonlyArray2<'_, u8>, lat: f64, lon: f64) -> PyResult<u8> {
    if lat.is_infinite() {
        return Err(PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    if lat.is_nan() || !lon.is_finite() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    let g = grid.as_slice()?;
    check(g)?;
    Ok(core::point(g, lat, lon))
}

#[pyfunction]
fn climate_cliffs<'py>(
    py: Python<'py>,
    grid: PyReadonlyArray2<'py, u8>,
    lat: PyReadonlyArray1<'py, f64>,
    lon: PyReadonlyArray1<'py, f64>,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let (g, la, lo) = (grid.as_slice()?, lat.as_slice()?, lon.as_slice()?);
    check(g)?;
    if la.len() != lo.len() {
        return Err(PyValueError::new_err("climate coordinate lengths differ"));
    }
    Ok(py.detach(|| core::cliff_cells(g, la, lo)).into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CLIMATE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(climate_grid, m)?)?;
    m.add_function(wrap_pyfunction!(climate_point, m)?)?;
    m.add_function(wrap_pyfunction!(climate_cliffs, m)?)?;
    Ok(())
}
