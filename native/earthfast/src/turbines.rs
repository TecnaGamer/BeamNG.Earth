//! Wind turbine selection and placement.
use pyo3::prelude::*;
mod cover;
mod draw;
mod ring;
mod size;
mod source;
mod store;
mod table;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WIND_TURBINE_ABI", 3)?;
    m.add_function(wrap_pyfunction!(size::wt_length_m, m)?)?;
    m.add_function(wrap_pyfunction!(size::wt_dimensions, m)?)?;
    m.add_function(wrap_pyfunction!(size::wt_small, m)?)?;
    m.add_function(wrap_pyfunction!(size::wt_sized, m)?)?;
    m.add_function(wrap_pyfunction!(size::wt_keep, m)?)?;
    m.add_function(wrap_pyfunction!(draw::wt_near, m)?)?;
    m.add_function(wrap_pyfunction!(draw::wt_points, m)?)?;
    m.add_function(wrap_pyfunction!(draw::wt_rows_for_features, m)?)?;
    m.add_function(wrap_pyfunction!(draw::wt_tile_owned, m)?)?;
    m.add_function(wrap_pyfunction!(cover::wt_probes, m)?)?;
    m.add_function(wrap_pyfunction!(cover::wt_built_hit, m)?)?;
    m.add_function(wrap_pyfunction!(ring::wt_way_ring, m)?)?;
    m.add_function(wrap_pyfunction!(source::wt_active_tags, m)?)?;
    m.add_function(wrap_pyfunction!(source::wt_is_wind_turbine, m)?)?;
    m.add_function(wrap_pyfunction!(source::wt_features_from_document, m)?)?;
    m.add_function(wrap_pyfunction!(source::wt_selected_from_document, m)?)?;
    m.add_function(wrap_pyfunction!(draw::wt_snapshot_near, m)?)?;
    m.add_function(wrap_pyfunction!(draw::wt_tile_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(store::wt_check_digest, m)?)?;
    m.add_function(wrap_pyfunction!(store::wt_check_selection, m)?)?;
    m.add_function(wrap_pyfunction!(store::wt_mirror_key, m)?)?;
    m.add_function(wrap_pyfunction!(store::wt_reusable, m)?)?;
    m.add_function(wrap_pyfunction!(store::wt_validate, m)?)?;
    Ok(())
}
