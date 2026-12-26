//! Spatial queries and tag rules for stock road tile props.
use pyo3::prelude::*;
mod layers;
mod road;
mod shape;
mod tags;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORLD_PROPS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road::wp_near_roads, m)?)?;
    m.add_function(wrap_pyfunction!(road::wp_road_delta, m)?)?;
    m.add_function(wrap_pyfunction!(tags::wp_tags_of, m)?)?;
    m.add_function(wrap_pyfunction!(tags::wp_advertising, m)?)?;
    m.add_function(wrap_pyfunction!(tags::wp_board_rows, m)?)?;
    m.add_function(wrap_pyfunction!(tags::wp_water_scale, m)?)?;
    m.add_function(wrap_pyfunction!(tags::wp_pedestrian_lamp, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_ring_xy, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_centre, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_centres, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_area, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_inside, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_local_offset, m)?)?;
    m.add_function(wrap_pyfunction!(shape::wp_ll, m)?)?;
    m.add_function(wrap_pyfunction!(layers::wp_layer, m)?)?;
    m.add_function(wrap_pyfunction!(layers::wp_picked, m)?)?;
    m.add_function(wrap_pyfunction!(layers::wp_layer_lines, m)?)?;
    m.add_function(wrap_pyfunction!(layers::wp_polylines, m)?)?;
    m.add_function(wrap_pyfunction!(layers::wp_memo, m)?)?;
    Ok(())
}
