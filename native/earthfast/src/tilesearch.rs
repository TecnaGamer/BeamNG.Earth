//! Python boundary for the shared snapped search planner.
#[path = "../../world-server/src/tile_search.rs"]
mod core;

use crate::geotiles::Frame;
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn geo_snap_search(
    lat: f64,
    lon: f64,
    x: f64,
    y: f64,
    radius: f64,
    spacing: f64,
) -> PyResult<(f64, f64, f64)> {
    let search = core::SnappedSearch::new(&Frame::new(lat, lon), x, y, radius, spacing)
        .ok_or_else(|| PyValueError::new_err("cannot convert float NaN to integer"))?;
    Ok((search.latitude, search.longitude, search.radius))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TILE_SEARCH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(geo_snap_search, m)?)
}
