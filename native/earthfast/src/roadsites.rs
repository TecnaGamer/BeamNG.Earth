//! Terrain and surface providers run between these two calls, outside Rust.
use crate::{geotiles, roadstate::sites};
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{exceptions::PyValueError, prelude::*};

type Coordinates<'py> = (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>);
#[pyfunction]
fn road_site_samples(
    py: Python<'_>,
    keys: Vec<(i64, i64)>,
    zoom: u32,
    step: f64,
) -> PyResult<Coordinates<'_>> {
    if zoom >= 64 {
        return Err(PyValueError::new_err("invalid road tile zoom"));
    }
    let centres = keys.into_iter().map(|(x, y)| geotiles::centre(zoom, x, y));
    let (la, lo) = sites::samples(centres, step);
    Ok((la.into_pyarray(py), lo.into_pyarray(py)))
}

#[pyfunction]
fn road_site_keys(
    lat: PyReadonlyArray1<f64>,
    heights: PyReadonlyArray2<f64>,
    urban: f64,
    step: f64,
    complete: bool,
    classes: Option<PyReadonlyArray1<f64>>,
) -> PyResult<Vec<(i32, i32, i32, bool)>> {
    let lat = lat.as_array();
    let h = heights.as_array();
    if h.nrows() != 5 {
        return Err(PyValueError::new_err("expected five rows of site heights"));
    }
    let cover = classes.as_ref().map(|v| v.as_array());
    // Match zip when a provider returns a short batch.
    let n = lat
        .len()
        .min(h.ncols())
        .min(cover.as_ref().map_or(lat.len(), |v| v.len()));
    Ok((0..n)
        .map(|i| {
            let z = std::array::from_fn(|j| h[[j, i]]);
            let site = sites::classify(
                lat[i],
                z,
                step,
                cover.as_ref().map(|v| v[i]),
                urban,
                complete,
            );
            (site.band, site.aspect, site.built, site.cacheable)
        })
        .collect())
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_SITES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_site_samples, m)?)?;
    m.add_function(wrap_pyfunction!(road_site_keys, m)?)
}
