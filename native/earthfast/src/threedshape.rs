//! Imported model geometry.
use pyo3::prelude::*;
mod level;
mod local;
mod stl;
mod wedge;
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let api = PyModule::new(m.py(), "threedshape")?;
    api.add_function(wrap_pyfunction!(wedge::_wedge_mask, &api)?)?;
    api.add_function(wrap_pyfunction!(level::_support_z, &api)?)?;
    api.add_function(wrap_pyfunction!(level::rotate_xz, &api)?)?;
    api.add_function(wrap_pyfunction!(local::_load_stl, &api)?)?;
    api.add_function(wrap_pyfunction!(local::load_local_model, &api)?)?;
    m.add_submodule(&api)?;
    m.add("THREED_SHAPE_ABI", 1)
}
