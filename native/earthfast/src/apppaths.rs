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

#[pyfunction]
fn app_dialog_tools(
    display: bool,
    gamescope: bool,
    desktop: &str,
    order: Option<Vec<String>>,
    which: &Bound<'_, PyAny>,
) -> PyResult<Vec<String>> {
    let mut found = Vec::new();
    for name in core::tools_in_order(display, gamescope, desktop, order) {
        if which.call1((name.as_str(),))?.is_truthy()? {
            found.push(name);
        }
    }
    Ok(found)
}

#[pyfunction]
fn app_dialog_command<'py>(
    py: Python<'py>,
    windows: bool,
    want: &str,
    title: &str,
    start: &Bound<'py, PyString>,
    name: &str,
    tool: &str,
    which: &Bound<'py, PyAny>,
    script: &Bound<'py, PyAny>,
) -> PyResult<Option<(Vec<String>, Bound<'py, PyDict>)>> {
    let folder = want == "folder";
    let start = start.to_string_lossy();
    let start = start.as_ref();
    let cmd = if windows {
        let mut ps = which.call1(("powershell",))?;
        if !ps.is_truthy()? {
            ps = which.call1(("powershell.exe",))?;
        }
        if !ps.is_truthy()? {
            return Ok(None);
        }
        core::windows_command(
            ps.extract()?,
            title,
            start,
            name,
            script.call1((folder,))?.extract()?,
        )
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

struct Console<'a, 'py> {
    read: &'a Bound<'py, PyAny>,
    browse: &'a Bound<'py, PyAny>,
    notice: &'a Bound<'py, PyAny>,
    accept: &'a Bound<'py, PyAny>,
}

impl<'py> core::Console for Console<'_, 'py> {
    type Error = PyErr;
    type Value = Bound<'py, PyAny>;
    fn read(&mut self, window: bool) -> PyResult<Option<String>> {
        let answer = self.read.call1((window,))?;
        if answer.is_none() {
            return Ok(None);
        }
        Ok(Some(
            answer.cast::<PyString>()?.to_string_lossy().into_owned(),
        ))
    }
    fn browse(&mut self) -> PyResult<(String, Option<String>)> {
        self.browse.call0()?.extract()
    }
    fn notice(&mut self, index: usize, path: Option<&str>) -> PyResult<()> {
        self.notice.call1((index, path))?;
        Ok(())
    }
    fn accept(&mut self, path: &str) -> PyResult<Option<Self::Value>> {
        let answer = self.accept.call1((path,))?;
        Ok(answer.is_truthy()?.then_some(answer))
    }
}

#[pyfunction]
fn app_path_prompt<'py>(
    tries: i64,
    read: &Bound<'py, PyAny>,
    browse: &Bound<'py, PyAny>,
    notice: &Bound<'py, PyAny>,
    accept: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    core::prompt(
        &mut Console {
            read,
            browse,
            notice,
            accept,
        },
        tries,
    )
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
    m.add_function(wrap_pyfunction!(app_dialog_tools, m)?)?;
    m.add_function(wrap_pyfunction!(app_dialog_command, m)?)?;
    m.add_function(wrap_pyfunction!(app_dialog_result, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_prompt, m)?)?;
    approvals::register(m)
}
