//! Web Mercator cell keys, projections, geographic queries and layer dispatch.
use pyo3::prelude::*;

mod geom;
mod keys;
mod frame;
mod xy;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CELL_GRID_ABI", 1)?;
    m.add_function(wrap_pyfunction!(geom::cg_lat_of, m)?)?;
    m.add_function(wrap_pyfunction!(geom::cg_lon_of, m)?)?;
    m.add_function(wrap_pyfunction!(geom::cg_n, m)?)?;
    m.add_function(wrap_pyfunction!(geom::cg_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(geom::cg_center, m)?)?;
    m.add_function(wrap_pyfunction!(geom::cg_size_m, m)?)?;
    m.add_function(wrap_pyfunction!(keys::cg_str, m)?)?;
    m.add_function(wrap_pyfunction!(keys::cg_quadkey, m)?)?;
    m.add_function(wrap_pyfunction!(keys::cg_parent, m)?)?;
    m.add_function(wrap_pyfunction!(keys::cg_neighbours, m)?)?;
    m.add_function(wrap_pyfunction!(keys::cg_check, m)?)?;
    m.add_function(wrap_pyfunction!(keys::cg_parse, m)?)?;
    m.add_function(wrap_pyfunction!(frame::cg_cells_for_coords, m)?)?;
    m.add_function(wrap_pyfunction!(frame::cg_cells_for_frame_box, m)?)?;
    m.add_function(wrap_pyfunction!(frame::cg_cells_for_points, m)?)?;
    m.add_function(wrap_pyfunction!(frame::cg_load_cells, m)?)?;
    m.add_function(wrap_pyfunction!(xy::cg_tile_xy, m)?)?;
    Ok(())
}
