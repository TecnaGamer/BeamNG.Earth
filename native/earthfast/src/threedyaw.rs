//! Imported model orientation: the edge directions. (The outline's lookup and its cache are Python's, threedmr.osm_yaw:
//! they wait for OSM, which no frame of ours may do.)
use pyo3::prelude::*;
mod angle;
mod edges;
mod knn;
mod nearest;
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let api = PyModule::new(m.py(), "threedyaw")?;
    api.add_function(wrap_pyfunction!(knn::_knn_edge_histogram, &api)?)?;
    api.add_function(wrap_pyfunction!(edges::_edge_histogram, &api)?)?;
    api.add_function(wrap_pyfunction!(angle::_dominant_angle, &api)?)?;
    api.add_function(wrap_pyfunction!(angle::_yaw_from_angles, &api)?)?;
    m.add_submodule(&api)?;
    m.add("THREED_YAW_ABI", 2)
}
