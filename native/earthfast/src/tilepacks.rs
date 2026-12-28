//! Packed tiles, coverage bitmaps and dataset selection.
use pyo3::prelude::*;
mod bitmap;
mod codec;
mod index;
mod pack;
mod policy;
mod switch;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TILE_PACKS_ABI", 2)?;
    m.add_function(wrap_pyfunction!(codec::tp_pack_of, m)?)?;
    m.add_function(wrap_pyfunction!(codec::tp_tile_at, m)?)?;
    m.add_function(wrap_pyfunction!(codec::tp_path, m)?)?;
    m.add_function(wrap_pyfunction!(codec::tp_build, m)?)?;
    m.add_function(wrap_pyfunction!(codec::tp_parse, m)?)?;
    m.add_function(wrap_pyfunction!(index::tp_index_layout, m)?)?;
    m.add_function(wrap_pyfunction!(index::tp_index_build, m)?)?;
    m.add_function(wrap_pyfunction!(index::tp_index_check, m)?)?;
    m.add_function(wrap_pyfunction!(index::tp_index_has, m)?)?;
    m.add_function(wrap_pyfunction!(switch::tp_switch_copy, m)?)?;
    m.add_function(wrap_pyfunction!(switch::tp_switch_due, m)?)?;
    m.add_function(wrap_pyfunction!(switch::tp_switch_keep, m)?)?;
    m.add_function(wrap_pyfunction!(switch::tp_switch_failed, m)?)?;
    m.add_function(wrap_pyfunction!(switch::tp_clouds_on, m)?)?;
    m.add_function(wrap_pyfunction!(switch::tp_refresh_clouds, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_max_lat, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_chain, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_dem_release, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_decisions_on, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_lidarz_on, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_snowpack_version, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_word_ok, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_bnwt_base, m)?)?;
    m.add_function(wrap_pyfunction!(policy::tp_cip_build, m)?)?;
    Ok(())
}
