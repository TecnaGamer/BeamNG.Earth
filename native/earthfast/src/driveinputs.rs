//! Mapped driving features for planning and tile generation.
use pyo3::prelude::*;
mod barrier;
mod ford;
mod marks;
mod rail;
mod surface;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DRIVE_FEATURES_ABI", 2)?;
    m.add_function(wrap_pyfunction!(surface::df_settings, m)?)?;
    m.add_function(wrap_pyfunction!(surface::df_rough_gain, m)?)?;
    m.add_function(wrap_pyfunction!(surface::df_rough_resolve, m)?)?;
    m.add_function(wrap_pyfunction!(surface::df_ford_box, m)?)?;
    m.add_function(wrap_pyfunction!(surface::df_ford_sites, m)?)?;
    m.add_function(wrap_pyfunction!(surface::df_ford_rivers, m)?)?;
    m.add_function(wrap_pyfunction!(marks::df_arms_near, m)?)?;
    m.add_function(wrap_pyfunction!(marks::df_double_dash, m)?)?;
    m.add_function(wrap_pyfunction!(marks::df_mapped_marks, m)?)?;
    m.add_function(wrap_pyfunction!(marks::df_keys_box, m)?)?;
    m.add_function(wrap_pyfunction!(marks::df_node_rows, m)?)?;
    m.add_function(wrap_pyfunction!(marks::df_tile_teeth, m)?)?;
    m.add_function(wrap_pyfunction!(rail::df_signal_kind, m)?)?;
    m.add_function(wrap_pyfunction!(rail::df_rail_rows, m)?)?;
    m.add_function(wrap_pyfunction!(rail::df_rail_lines_of, m)?)?;
    m.add_function(wrap_pyfunction!(rail::df_lamp_tags, m)?)?;
    m.add_function(wrap_pyfunction!(rail::df_tile_kerbs, m)?)?;
    m.add_function(wrap_pyfunction!(barrier::df_infra_points, m)?)?;
    m.add_function(wrap_pyfunction!(barrier::df_routed_of, m)?)?;
    m.add_function(wrap_pyfunction!(barrier::df_on_roads, m)?)?;
    m.add_function(wrap_pyfunction!(barrier::df_barrier_rows, m)?)?;
    m.add_function(wrap_pyfunction!(barrier::df_prop_rows, m)?)?;
    m.add_function(wrap_pyfunction!(barrier::df_cattle_grid_chunks, m)?)?;
    Ok(())
}
