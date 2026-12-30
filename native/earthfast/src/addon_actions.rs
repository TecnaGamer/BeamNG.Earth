//! No native frame spans a prompt, lock, download or process operation.
mod core;
use pyo3::prelude::*;

#[pyfunction]
fn companion_install_error(installable: bool, consent: bool) -> Option<&'static str> {
    core::install_error(installable, consent)
}

#[pyfunction]
fn companion_launch_order(needs_prompt: Vec<bool>) -> Vec<usize> {
    core::launch_order(&needs_prompt)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_ACTIONS_ABI", 2)?;
    m.add_function(wrap_pyfunction!(companion_install_error, m)?)?;
    m.add_function(wrap_pyfunction!(companion_launch_order, m)?)?;
    Ok(())
}
