//! What a companion program is started with, and its record for the page.
//! Python owns the process: every start, poll, wait and kill is there.
use crate::childenv::{child_canonical, child_drop_worker_only, child_put};
use pyo3::{
    prelude::*,
    types::{PyBool, PyDict, PyList, PyString},
};

const WINDOWS_FLAGS: u32 = 0x08000000 | 0x00000200; // no window, new process group

#[pyfunction]
fn companion_command<'py>(
    py: Python<'py>,
    frozen: bool,
    exe: &Bound<'py, PyAny>,
    launcher: &Bound<'py, PyAny>,
    script: &Bound<'py, PyAny>,
    args: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let argv = PyList::empty(py);
    argv.append(exe)?;
    if !frozen {
        argv.append(launcher)?;
    }
    argv.append("--run-addon")?;
    argv.append(script)?;
    argv.call_method1("extend", (args,))?;
    Ok(argv)
}

/// The child's environment and Popen's keywords. `fold`: names that differ only
/// in case are one (childenv.WIN).
#[pyfunction]
fn companion_launch<'py>(
    base: &Bound<'py, PyDict>,
    feed: &str,
    extra: &Bound<'py, PyDict>,
    pid: u32,
    fold: bool,
    windows: bool,
) -> PyResult<(Bound<'py, PyDict>, Bound<'py, PyDict>)> {
    let py = base.py();
    let text = |s: &str| PyString::new(py, s).into_any();
    let env = child_canonical(py, base.as_any(), fold)?;
    child_put(&env, &text("PYTHONUNBUFFERED"), &text("1"), fold)?;
    if !feed.is_empty() {
        child_put(&env, &text("BNE_FEED"), &text(feed), fold)?;
    }
    for (key, value) in extra.iter() {
        child_put(&env, &key, &value, fold)?;
    }
    // The parent guard comes after the add-on's variables, in any case variant:
    // Windows keeps the last of several, so an option cannot empty it. A companion
    // is no worker and never receives the ledger key, via its options either.
    let parent = text(&pid.to_string());
    child_put(&env, &text("BNGEARTH_PARENT"), &parent, fold)?;
    child_drop_worker_only(&env)?;
    let keywords = PyDict::new(py);
    if windows {
        keywords.set_item("creationflags", WINDOWS_FLAGS)?;
    } else {
        keywords.set_item("start_new_session", true)?;
    }
    Ok((env, keywords))
}

/// `state` is the installation record, None when the add-on is not installed.
#[pyfunction]
fn companion_info<'py>(
    py: Python<'py>,
    state: Option<&Bound<'py, PyDict>>,
    running: bool,
    exit: &Bound<'py, PyAny>,
    log: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    out.set_item("installed", state.is_some())?;
    let Some(state) = state else {
        out.set_item("running", false)?;
        out.set_item("autostart", false)?;
        return Ok(out);
    };
    for (name, key) in [("version", "tag"), ("sha256", "sha256")] {
        match state.get_item(key)? {
            Some(value) => out.set_item(name, value.str()?)?,
            None => out.set_item(name, "")?,
        }
    }
    out.set_item("running", running)?;
    let autostart = state.get_item("autostart")?;
    out.set_item(
        "autostart",
        autostart.is_some_and(|v| v.is(PyBool::new(py, true))),
    )?;
    if running {
        out.set_item("exit", py.None())?;
    } else {
        out.set_item("exit", exit)?;
    }
    out.set_item("log", log)?;
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("COMPANION_PROCESS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(companion_command, m)?)?;
    m.add_function(wrap_pyfunction!(companion_launch, m)?)?;
    m.add_function(wrap_pyfunction!(companion_info, m)?)
}
