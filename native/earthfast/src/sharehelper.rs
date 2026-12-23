//! Headless planning for the BeamMP store.
use pyo3::prelude::*;
mod schedule;
mod cells;
mod store;
mod worker;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHARE_HELPER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(schedule::sh_main, m)?)?;
    m.add_function(wrap_pyfunction!(schedule::sh_prepare_env, m)?)?;
    m.add_function(wrap_pyfunction!(schedule::sh_set_namespace, m)?)?;
    m.add_function(wrap_pyfunction!(schedule::sh_run, m)?)?;
    m.add_function(wrap_pyfunction!(cells::sh_wanted_cells, m)?)?;
    m.add_function(wrap_pyfunction!(store::sh_b64, m)?)?;
    m.add_function(wrap_pyfunction!(store::sh_store_put, m)?)?;
    m.add_function(wrap_pyfunction!(store::sh_read, m)?)?;
    m.add_function(wrap_pyfunction!(worker::sh_init_worker, m)?)?;
    m.add_function(wrap_pyfunction!(worker::sh_warm_versions, m)?)?;
    m.add_function(wrap_pyfunction!(worker::sh_expect, m)?)?;
    m.add_function(wrap_pyfunction!(worker::sh_plan, m)?)?;
    Ok(())
}
