//! Road wear, surface overlays and puddles.
use pyo3::prelude::*;
mod puddles;
mod settings;
mod tiles;
mod verges;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_WEAR_ABI", 2)?;
    m.add_function(wrap_pyfunction!(settings::rw_small, m)?)?;
    m.add_function(wrap_pyfunction!(settings::rw_grid, m)?)?;
    m.add_function(wrap_pyfunction!(settings::rw_tier_of, m)?)?;
    m.add_function(wrap_pyfunction!(settings::rw_fall_of, m)?)?;
    m.add_function(wrap_pyfunction!(settings::rw_wear_key, m)?)?;
    m.add_function(wrap_pyfunction!(verges::rw_seed, m)?)?;
    m.add_function(wrap_pyfunction!(verges::rw_condition, m)?)?;
    m.add_function(wrap_pyfunction!(verges::rw_verge_points, m)?)?;
    m.add_function(wrap_pyfunction!(verges::rw_verges, m)?)?;
    m.add_function(wrap_pyfunction!(tiles::rw_tile_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(tiles::rw_surface_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(puddles::rw_puddle_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(puddles::rw_puddle_spots, m)?)?;
    Ok(())
}
