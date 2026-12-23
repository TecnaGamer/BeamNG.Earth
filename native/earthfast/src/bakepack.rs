//! Baked region packs and their availability to road and plan caches.
use pyo3::prelude::*;
mod archive;
mod download;
mod policy;
mod query;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BAKE_PACK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(policy::bp_switches, m)?)?;
    m.add_function(wrap_pyfunction!(policy::bp_expect_for, m)?)?;
    m.add_function(wrap_pyfunction!(policy::bp_sync, m)?)?;
    m.add_function(wrap_pyfunction!(policy::bp_meta_init, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_packs, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_matches, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_find, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_plans_key, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_facts_key, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_writer_init, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_writer_add, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_writer_close, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_pack_init, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_pack_get, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_index_of, m)?)?;
    m.add_function(wrap_pyfunction!(download::bp_get, m)?)?;
    m.add_function(wrap_pyfunction!(download::bp_read_index, m)?)?;
    Ok(())
}
