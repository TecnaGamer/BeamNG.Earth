//! BeamMP plan wire encoding, identifiers and bounded decompression.
use pyo3::prelude::*;
mod alphabet;
mod codes;
mod inflate;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MP_WIRE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(inflate::mw_inflate, m)?)?;
    m.add_function(wrap_pyfunction!(alphabet::mw_b64e, m)?)?;
    m.add_function(wrap_pyfunction!(alphabet::mw_b64d, m)?)?;
    m.add_function(wrap_pyfunction!(codes::mw_expect_code, m)?)?;
    m.add_function(wrap_pyfunction!(codes::mw_plans_code, m)?)?;
    m.add_function(wrap_pyfunction!(codes::mw_item_id, m)?)?;
    m.add_function(wrap_pyfunction!(codes::mw_share_code, m)?)?;
    m.add_function(wrap_pyfunction!(codes::mw_owner, m)?)?;
    Ok(())
}
