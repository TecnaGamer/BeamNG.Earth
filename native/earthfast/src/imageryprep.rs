//! Stream nearby regions to the existing queue and disk-cache adapters.
mod core;
use pyo3::{exceptions::PyValueError, prelude::*};

fn center(lat: f64, lon: f64, z: u32, wrap: bool) -> PyResult<core::Center> {
    if z > 30 {
        return Err(PyValueError::new_err("imagery region zoom beyond 30"));
    }
    Ok(core::Center::new(lat, lon, z, wrap))
}

#[pyclass]
struct Regions(Option<core::Scan>);
#[pymethods]
impl Regions {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }
    fn __next__(&mut self) -> Option<(core::Key, bool)> {
        self.0.as_mut()?.next()
    }
}

#[pyfunction]
fn imagery_regions(
    lat: f64,
    lon: f64,
    z: u32,
    radius: f64,
    near: Option<f64>,
) -> PyResult<Regions> {
    if lat.is_nan() || lon.is_nan() || radius.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    Ok(Regions(
        center(lat, lon, z, near.is_none())?.scan(radius, near),
    ))
}
#[pyfunction]
fn imagery_distance(origin: (f64, f64), key: core::Key, z: u32, wrap: bool) -> PyResult<f64> {
    Ok(center(origin.0, origin.1, z, wrap)?.distance(key))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("IMAGERY_PREP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(imagery_regions, m)?)?;
    m.add_function(wrap_pyfunction!(imagery_distance, m)?)?;
    Ok(())
}
