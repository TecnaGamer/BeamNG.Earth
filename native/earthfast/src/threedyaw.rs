//! Imported model orientation.
use pyo3::prelude::*;
mod angle;
mod cache;
mod edges;
mod knn;
mod nearest;
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let api = PyModule::new(m.py(), "threedyaw")?;
    api.add_function(wrap_pyfunction!(knn::_knn_edge_histogram, &api)?)?;
    api.add_function(wrap_pyfunction!(edges::_edge_histogram, &api)?)?;
    api.add_function(wrap_pyfunction!(angle::_dominant_angle, &api)?)?;
    api.add_function(wrap_pyfunction!(angle::_yaw_from_angles, &api)?)?;
    api.add_function(wrap_pyfunction!(cache::_ring_cache_path, &api)?)?;
    api.add_function(wrap_pyfunction!(cache::_seed_ring_cache, &api)?)?;
    api.add_function(wrap_pyfunction!(cache::osm_yaw, &api)?)?;
    m.add_submodule(&api)?;
    m.add("THREED_YAW_ABI", 1)
}
