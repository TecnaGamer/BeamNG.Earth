//! Headless planning for the BeamMP store: the cells to plan, the store's and the spool's files. (The loop, its workers
//! and the map data's versions are server/sharehelper.py's: they wait for downloads.)
use pyo3::prelude::*;
mod cells;
mod store;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHARE_HELPER_ABI", 2)?;
    m.add_function(wrap_pyfunction!(cells::sh_wanted_cells, m)?)?;
    m.add_function(wrap_pyfunction!(store::sh_store_put, m)?)?;
    m.add_function(wrap_pyfunction!(store::sh_read, m)?)?;
    Ok(())
}
