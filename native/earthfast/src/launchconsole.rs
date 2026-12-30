//! Launcher policy as plain values, and Windows queries that do not wait. Python looks for programs, starts them and
//! writes launcher.log.
mod core;
use pyo3::prelude::*;
use pyo3::types::PyString;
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

/// Whether to open a terminal at all: not twice, and only on a desktop.
#[pyfunction]
fn launch_console_enabled(marked: bool, display: bool, wayland: bool) -> bool {
    core::can_open(marked, display, wayland)
}

/// The launcher's own command, and the terminals to try in order with their flags. configured: the player's TERMINAL
/// when Python found it.
#[pyfunction]
fn launch_console_plan(
    appimage: Option<OsString>,
    executable: OsString,
    script: Option<OsString>,
    args: Vec<OsString>,
    desktop: &Bound<'_, PyString>,
    configured: Option<OsString>,
    terminals: Vec<core::Terminal>,
) -> (Vec<OsString>, Vec<core::Terminal>) {
    (
        core::launcher(appimage, executable, script, args),
        core::ordered(&desktop.to_string_lossy(), configured, terminals),
    )
}

#[pyfunction]
fn launch_console_owned(marked: bool, windows: bool, count: Option<i32>) -> bool {
    core::own(marked, windows, count)
}

/// How many bytes of the log's end to keep, or None to leave it as it is.
#[pyfunction]
fn launch_console_keep(length: u64, limit: u64) -> Option<u64> {
    core::keep_bytes(length, limit)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_CONSOLE_ABI", 2)?;
    m.add_function(wrap_pyfunction!(launch_console_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_plan, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_owned, m)?)?;
    m.add_function(wrap_pyfunction!(launch_console_keep, m)?)?;
    m.add("LAUNCH_DESKTOP_ABI", 2)?;
    m.add_function(wrap_pyfunction!(desktop_console_count, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_wine, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_visible, m)?)?;
    Ok(())
}
