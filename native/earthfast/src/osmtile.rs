//! OpenStreetMap road tags, tile filtering, line decoding and road-feature assembly.
use pyo3::prelude::*;
mod core;
mod features;
mod geom;
mod rows;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("OSM_TILE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(core::ot_way_id, m)?)?;
    m.add_function(wrap_pyfunction!(core::ot_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(core::ot_rows, m)?)?;
    m.add_function(wrap_pyfunction!(core::ot_tags_of, m)?)?;
    m.add_function(wrap_pyfunction!(core::ot_join, m)?)?;
    m.add_function(wrap_pyfunction!(features::ot_raceway_features, m)?)?;
    m.add_function(wrap_pyfunction!(features::ot_busway_features, m)?)?;
    m.add_function(wrap_pyfunction!(features::ot_appended_features, m)?)?;
    m.add_function(wrap_pyfunction!(features::ot_linestring, m)?)?;
    m.add_function(wrap_pyfunction!(rows::ot_cell_rows, m)?)?;
    m.add_function(wrap_pyfunction!(rows::ot_lane_rows, m)?)?;
    m.add_function(wrap_pyfunction!(rows::ot_from_tile, m)?)?;
    m.add_function(wrap_pyfunction!(rows::ot_geometry_from_tile, m)?)?;
    m.add_function(wrap_pyfunction!(geom::ot_seg_dist, m)?)?;
    m.add_function(wrap_pyfunction!(geom::ot_is_outline, m)?)?;
    m.add_function(wrap_pyfunction!(geom::ot_maybe_outline, m)?)?;
    m.add_function(wrap_pyfunction!(geom::ot_tags_and_ways, m)?)?;
    Ok(())
}
