//! Plain repository names in, permission keys and display text out.
//! Formatting, printing and saving the player's choice belong to the host.
use earth_launcher::app_paths::permission;
use pyo3::prelude::*;

#[pyfunction]
fn app_addon_key(repo: &str) -> Option<String> {
    permission::addon_key(repo)
}

#[pyfunction]
fn app_answer_templates() -> Vec<(&'static str, &'static str)> {
    permission::ANSWERS.to_vec()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_PERMISSION_VALUES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_addon_key, m)?)?;
    m.add_function(wrap_pyfunction!(app_answer_templates, m)?)?;
    Ok(())
}
