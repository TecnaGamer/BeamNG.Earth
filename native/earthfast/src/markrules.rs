//! National marking rules, painted ramp geometry and turn lanes.
use pyo3::prelude::*;
mod arrow;
mod gores;
mod lane;
mod stop;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MARK_RULES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(gores::mk_dashes, m)?)?;
    m.add_function(wrap_pyfunction!(gores::mk_nearest, m)?)?;
    m.add_function(wrap_pyfunction!(gores::mk_resample, m)?)?;
    m.add_function(wrap_pyfunction!(gores::mk_gores, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_style, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_count, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_vals, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_no_change, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_bus_flags, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_bus_boundary, m)?)?;
    m.add_function(wrap_pyfunction!(lane::mk_lane_plan, m)?)?;
    m.add_function(wrap_pyfunction!(arrow::mk_m20, m)?)?;
    m.add_function(wrap_pyfunction!(arrow::mk_arrow_kind, m)?)?;
    m.add_function(wrap_pyfunction!(arrow::mk_point_back, m)?)?;
    m.add_function(wrap_pyfunction!(arrow::mk_arrows, m)?)?;
    m.add_function(wrap_pyfunction!(arrow::mk_arrow_quad, m)?)?;
    m.add_function(wrap_pyfunction!(stop::mk_way_in, m)?)?;
    m.add_function(wrap_pyfunction!(stop::mk_past_crossing, m)?)?;
    m.add_function(wrap_pyfunction!(stop::mk_stop_lines, m)?)?;
    m.add_function(wrap_pyfunction!(stop::mk_wait_lines, m)?)?;
    m.add_function(wrap_pyfunction!(stop::mk_give_way_lines, m)?)?;
    Ok(())
}
