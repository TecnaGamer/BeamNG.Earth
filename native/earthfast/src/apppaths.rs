//! Python edge of the launcher path and file chooser policy.
use earth_launcher::app_paths as core;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use std::path::PathBuf;

pyo3::import_exception!(subprocess, TimeoutExpired);
pyo3::import_exception!(subprocess, SubprocessError);

#[pyfunction]
fn app_confirm<'py>(
    commands: &Bound<'py, PyAny>,
    run: &Bound<'py, PyAny>,
    allow: &str,
) -> PyResult<&'static str> {
    let py = commands.py();
    for item in commands.try_iter()? {
        let (tool, argv, extra): (String, Bound<'py, PyAny>, Bound<'py, PyAny>) =
            item?.extract()?;
        let result = match run.call1((argv, extra)) {
            Ok(result) => result,
            Err(e) if e.is_instance_of::<TimeoutExpired>(py) => return Ok("timeout"),
            Err(e)
                if e.is_instance_of::<pyo3::exceptions::PyOSError>(py)
                    || e.is_instance_of::<SubprocessError>(py) =>
            {
                continue
            }
            Err(e) => return Err(e),
        };
        // A process returns bytes (or None when no stream was captured).
        let stdout = result.getattr("stdout")?;
        let stderr = result.getattr("stderr")?;
        let output = stdout.extract::<Option<&[u8]>>()?.unwrap_or_default();
        let diagnostics = stderr.extract::<Option<&[u8]>>()?.unwrap_or_default();
        let code = match result.getattr("returncode")?.extract::<i64>() {
            Ok(code) => code,
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(py) => continue,
            Err(e) => return Err(e),
        };
        if let Some(answer) = core::confirmation::answer(&tool, code, output, diagnostics, allow) {
            return Ok(answer);
        }
    }
    Ok("none")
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
        return Ok(core::reset(&path.cast::<PyString>()?.to_string_lossy(), cache));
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
        Ok(Some(answer.cast::<PyString>()?.to_string_lossy().into_owned()))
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

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_PATHS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_path_typed, m)?)?;
    m.add("APP_CONFIRM_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_confirm, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_reset, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_problem, m)?)?;
    m.add_function(wrap_pyfunction!(app_game_folder, m)?)?;
    m.add_function(wrap_pyfunction!(app_steam_library, m)?)?;
    m.add_function(wrap_pyfunction!(app_launch_mode, m)?)?;
    m.add_function(wrap_pyfunction!(app_dialog_tools, m)?)?;
    m.add_function(wrap_pyfunction!(app_dialog_command, m)?)?;
    m.add_function(wrap_pyfunction!(app_dialog_result, m)?)?;
    m.add_function(wrap_pyfunction!(app_path_prompt, m)?)?;
    Ok(())
}
