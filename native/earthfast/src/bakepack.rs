//! Baked region packs and their availability to road and plan caches.
use pyo3::prelude::*;
mod archive;
mod index;
mod policy;
mod query;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BAKE_PACK_ABI", 3)?;
    m.add_function(wrap_pyfunction!(policy::bp_switches, m)?)?;
    m.add_function(wrap_pyfunction!(policy::bp_meta_init, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_names, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_matches, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_eligible, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_plans_key, m)?)?;
    m.add_function(wrap_pyfunction!(query::bp_facts_key, m)?)?;
    m.add("BP_COPY_CHUNK", index::COPY_CHUNK)?;
    m.add("BP_LENGTH_BYTES", index::LENGTH_BYTES)?;
    m.add_function(wrap_pyfunction!(archive::bp_prefix, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_payload_start, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_check_magic, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_record_item, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_fields, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_position, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_complete, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_index_document, m)?)?;
    m.add_function(wrap_pyfunction!(archive::bp_index_row, m)?)?;
    Ok(())
}
