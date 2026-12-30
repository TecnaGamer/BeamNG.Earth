//! Launcher policy and noninteractive desktop observations.
mod core;
use pyo3::prelude::*;
use std::ffi::OsString;

#[cfg(windows)]
mod desktop;

#[pyfunction]
fn desktop_console_count() -> Option<i32> {
    #[cfg(windows)]
    return Some(desktop::console_count());
    #[cfg(not(windows))]
    None
}

#[pyfunction]
fn desktop_wine() -> bool {
    #[cfg(windows)]
    return desktop::wine();
    #[cfg(not(windows))]
    false
}

#[pyfunction]
fn desktop_visible(py: Python<'_>, pids: Vec<u32>) -> Option<bool> {
    #[cfg(windows)]
    return Some(py.detach(|| desktop::visible(&pids)));
    #[cfg(not(windows))]
    {
        let _ = (py, pids);
        None
    }
}

#[pyfunction]
fn desktop_update_accepted(reply: i32) -> bool {
    reply == 6 // IDYES
}

#[pyfunction]
fn launch_console_enabled(marked: bool, display: bool, wayland: bool) -> PyResult<bool> {
    core::can_open(|key| {
        Ok(match key {
            core::MARKER => marked,
            "DISPLAY" => display,
            "WAYLAND_DISPLAY" => wayland,
            _ => false,
        })
    })
}

#[pyfunction]
fn launch_console_plan(
    appimage: Option<OsString>,
    executable: OsString,
    script: Option<OsString>,
    args: Vec<OsString>,
    desktop: &Bound<'_, pyo3::types::PyString>,
    configured: Option<OsString>,
    terminals: Vec<core::Terminal>,
) -> (Vec<OsString>, Vec<core::Terminal>) {
    let mut choices = Vec::with_capacity(terminals.len() + 1);
    if let Some(name) = configured {
        choices.push((name, vec!["-e".into()]));
    }
    choices.extend(core::ordered(&desktop.to_string_lossy(), &terminals).cloned());
    (core::launcher(appimage, executable, script, args), choices)
}

#[pyfunction]
fn launch_console_owned(marked: bool, windows: bool, count: Option<i32>) -> PyResult<bool> {
    core::own(marked, windows, || Ok(count))
}

#[pyfunction]
fn launch_console_keep(length: u64, limit: usize) -> Option<usize> {
    core::keep_bytes(length, limit)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_CONSOLE_ABI", 2)?;
    m.add("LAUNCH_DESKTOP_ABI", 2)?;
    m.add_function(wrap_pyfunction!(desktop_console_count, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_wine, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_visible, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_update_accepted, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_plan, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_owned, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_keep, m)?)?;
    Ok(())
}
