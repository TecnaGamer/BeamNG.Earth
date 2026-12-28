//! Imported model geometry.
use pyo3::prelude::*;
mod level;
mod stl;
mod wedge;
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let api = PyModule::new(m.py(), "threedshape")?;
    api.add_function(wrap_pyfunction!(wedge::_wedge_mask, &api)?)?;
    api.add_function(wrap_pyfunction!(level::_support_z, &api)?)?;
    api.add_function(wrap_pyfunction!(level::rotate_xz, &api)?)?;
    api.add_function(wrap_pyfunction!(stl::stl_mesh, &api)?)?;
    m.add_submodule(&api)?;
    m.add("THREED_SHAPE_ABI", 2)
}
