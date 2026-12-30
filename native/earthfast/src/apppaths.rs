//! Python edge of the launcher path and file chooser policy.
use earth_launcher::app_paths as core;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use std::path::PathBuf;

/// What a permission window's exit code and output mean: "yes", "no", "timeout", or None (not an answer: the caller
/// tries the next tool). Python runs the window: it waits for the player.
#[pyfunction]
fn app_confirm_answer(
    tool: &str,
    code: i64,
    stdout: &[u8],
    stderr: &[u8],
    allow: &str,
) -> Option<&'static str> {
    core::confirmation::answer(tool, code, stdout, stderr, allow)
}

#[pyfunction]
fn app_path_typed<'py>(path: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(text) = path.to_str() {
        return Ok(PyString::new(path.py(), core::typed(text)).into_any());
    }
    // A Linux path whose bytes are not UTF-8 (sys.argv keeps them as lone surrogates) has no &str: Python's own
    // strip keeps it as it is.
    path.call_method0("strip")?
        .call_method1("strip", ("\"",))?
        .call_method1("strip", ("'",))?
        .call_method0("strip")
}

#[pyfunction]
fn app_path_reset(path: &Bound<'_, PyAny>, cache: bool) -> PyResult<bool> {
    if path.is_exact_instance_of::<PyString>() {
        return Ok(core::reset(
            &path.cast::<PyString>()?.to_string_lossy(),
            cache,
        ));
    }
    // The settings API accepts Python objects. Let their string operations
    // preserve the caller's exceptions before any directory is touched.
    let value = path
        .call_method0("strip")?
        .call_method1("strip", ("\"",))?
        .call_method0("lower")?;
    Ok((cache && value.eq("")?) || value.eq("default")?)
}

#[pyfunction]
fn app_path_problem(py: Python<'_>, path: &Bound<'_, PyString>) -> PyResult<Option<String>> {
    let path = path.to_string_lossy();
    let path = path.as_ref();
    // CPython's isalpha uses Unicode letter classes, a smaller set than
    // Rust's Alphabetic property. This also keeps the runtime's Unicode version.
    let mut error = None;
    let relative = core::drive_relative(path, |letter| {
        if letter.is_ascii() {
            return letter.is_ascii_alphabetic();
        }
        match PyString::new(py, &letter.to_string())
            .call_method0("isalpha")
            .and_then(|v| v.is_truthy())
        {
            Ok(yes) => yes,
            Err(e) => {
                error = Some(e);
                false
            }
        }
    });
    if let Some(e) = error {
        return Err(e);
    }
    Ok(relative.then(|| core::drive_message(path)))
}

mod permission;

#[pyfunction]
fn app_game_folder(py: Python<'_>, path: PathBuf, windows: bool) -> Option<std::ffi::OsString> {
    py.detach(|| core::game_folder(&path, windows))
        .map(PathBuf::into_os_string)
}

#[pyfunction]
fn app_steam_library(path: PathBuf) -> bool {
    core::steam_library(&path)
}

#[pyfunction]
fn app_launch_mode(raw: &str) -> Option<&'static str> {
    core::launch_mode(raw)
}

// Titles pass through unchanged. Linux filenames in the message can contain
// surrogate-escaped bytes, so preserve those code points in both directions.
#[pyfunction]
fn app_linux_question<'py>(
    py: Python<'py>,
    title: &Bound<'py, PyAny>,
    text: &Bound<'py, PyString>,
    limit: &str,
    which: &Bound<'py, PyAny>,
    tools: &Bound<'py, PyAny>,
) -> PyResult<Vec<(String, Vec<Bound<'py, PyAny>>, Bound<'py, PyDict>)>> {
    use core::linux_question::{self, Arg};
    use pyo3::types::PyBytes;
    let points: Vec<u32> = if let Ok(s) = text.to_str() {
        s.chars().map(u32::from).collect()
    } else {
        let raw = text.call_method1("encode", ("utf-32-le", "surrogatepass"))?;
        raw.cast::<PyBytes>()?
            .as_bytes()
            .chunks_exact(4)
            .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
            .collect()
    };
    let body = linux_question::message(&points);
    let timeout = which.call1(("timeout",))?.is_truthy()?;
    let [first, second] = linux_question::ORDER;
    let names: Vec<String> = tools.call1(((first, second),))?.extract()?;
    let mut commands = Vec::new();
    for name in names {
        let parts = linux_question::command(&name, timeout, limit, &body)
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(name.clone()))?;
        let mut argv = Vec::with_capacity(parts.len());
        for arg in parts {
            argv.push(match arg {
                Arg::Title => title.clone(),
                Arg::Literal(s) => PyString::new(py, s).into_any(),
                Arg::Text(chars) => {
                    let raw: Vec<u8> = chars.into_iter().flat_map(u32::to_le_bytes).collect();
                    PyBytes::new(py, &raw).call_method1("decode", ("utf-32-le", "surrogatepass"))?
                }
            });
        }
        commands.push((name, argv, PyDict::new(py)));
    }
    Ok(commands)
}

/// The dialog programs to look for, in order. Python looks for them on PATH, which can wait for a network drive.
#[pyfunction]
fn app_dialog_candidates(
    display: bool,
    gamescope: bool,
    desktop: &str,
    order: Option<Vec<String>>,
) -> Vec<String> {
    core::tools_in_order(display, gamescope, desktop, order)
}

/// The file or folder window's command and extra environment. Python finds the program, starts it and waits for it.
/// script: Windows, only for PowerShell.
#[pyfunction]
#[pyo3(signature = (windows, want, title, start, name, tool, script=None))]
#[allow(clippy::too_many_arguments)]
fn app_picker_command<'py>(
    py: Python<'py>,
    windows: bool,
    want: &str,
    title: &str,
    start: &Bound<'py, PyString>,
    name: &str,
    tool: &str,
    script: Option<String>,
) -> PyResult<Option<(Vec<String>, Bound<'py, PyDict>)>> {
    let folder = want == "folder";
    let start = start.to_string_lossy();
    let start = start.as_ref();
    let cmd = if windows {
        core::windows_command(tool, title, start, name, folder, script)
    } else {
        let Some(c) = core::linux_command(tool, folder, title, start) else {
            return Ok(None);
        };
        c
    };
    let env = PyDict::new(py);
    for (k, v) in cmd.env {
        env.set_item(k, v)?;
    }
    Ok(Some((cmd.argv, env)))
}

#[pyfunction]
fn app_dialog_result(code: i64, output: &str) -> (&'static str, Option<&str>) {
    core::result(code, output)
}

/// See core::path_entry. Python asks, opens the window and checks the path: each of them can wait.
#[pyfunction]
fn app_path_entry(input: &Bound<'_, PyString>, window: bool) -> Option<String> {
    core::path_entry(&input.to_string_lossy(), window).map(str::to_owned)
}

mod approvals;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_PATHS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_path_typed, m)?)?;
    m.add("APP_CONFIRM_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_confirm_answer, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_reset, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_problem, m)?)?;
    permission::register(m)?;
    m.add_function(wrap_pyfunction!(app_game_folder, m)?)?;
    m.add_function(wrap_pyfunction!(app_steam_library, m)?)?;
    m.add_function(wrap_pyfunction!(app_launch_mode, m)?)?;
    m.add("APP_LINUX_QUESTION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_linux_question, m)?)?;
    m.add("APP_PICKER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_dialog_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(app_picker_command, m)?)?;
    m.add_function(wrap_pyfunction!(app_dialog_result, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_entry, m)?)?;
    approvals::register(m)
}
