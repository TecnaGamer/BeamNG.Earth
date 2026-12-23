//! Parking spaces, street and lot markings, elevation and tile clipping.
use pyo3::prelude::*;
mod paint;
mod stalls;
mod street;
mod tiles;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PARK_PLAN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(tiles::pk_lot_unpaved, m)?)?;
    m.add_function(wrap_pyfunction!(tiles::pk_lot_rings, m)?)?;
    m.add_function(wrap_pyfunction!(tiles::pk_tile_lot_spots, m)?)?;
    m.add_function(wrap_pyfunction!(tiles::pk_finish_markings, m)?)?;
    m.add_function(wrap_pyfunction!(street::pk_owns, m)?)?;
    m.add_function(wrap_pyfunction!(street::pk_curb_spots, m)?)?;
    m.add_function(wrap_pyfunction!(street::pk_clear_of, m)?)?;
    m.add_function(wrap_pyfunction!(street::pk_aisle_spots, m)?)?;
    m.add_function(wrap_pyfunction!(street::pk_hits, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_groups, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_clip_seg, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_line_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_boxed_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_aisle_side_segs, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_aisle_markings, m)?)?;
    m.add_function(wrap_pyfunction!(paint::pk_drop_covered, m)?)?;
    m.add_function(wrap_pyfunction!(stalls::pk_lot_rows, m)?)?;
    m.add_function(wrap_pyfunction!(stalls::pk_lot_spots, m)?)?;
    m.add_function(wrap_pyfunction!(stalls::pk_row_segs, m)?)?;
    m.add_function(wrap_pyfunction!(stalls::pk_lot_markings, m)?)?;
    Ok(())
}
