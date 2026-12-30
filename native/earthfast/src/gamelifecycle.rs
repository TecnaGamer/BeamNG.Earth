//! OS observations and process handles stay with the launcher. Their ordering,
//! filtering and timing follow the Rust lifecycle policy.
mod core;
mod query;
use core::Action;
use pyo3::exceptions::{PyIndexError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyInt, PySet, PyString};

#[pyfunction]
fn game_tasklist(py: Python<'_>, raw: &[u8], exe: &str) -> Vec<Py<PyAny>> {
    let text = String::from_utf8_lossy(raw);
    let int = py.get_type::<PyInt>();
    core::tasklist(&text, exe)
        .filter_map(|s| int.call1((s,)).ok().map(Bound::unbind))
        .collect()
}

#[pyfunction]
fn game_main_pids<'py>(
    pids: &Bound<'py, PyAny>,
    rows: &Bound<'py, PyAny>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let helpers = PySet::empty(pids.py())?;
    for row in rows.try_iter()? {
        let value = row?;
        let Ok(item) = value.cast::<PyDict>() else {
            continue;
        };
        let Some(command) = item.get_item("CommandLine")? else {
            continue;
        };
        if let Ok(text) = command.cast::<PyString>() {
            if core::cef_helper(&text.to_string_lossy()) {
                helpers.add(value.get_item("ProcessId")?)?;
            }
        }
    }
    let mut out = Vec::new();
    for pid in pids.try_iter()? {
        let pid = pid?;
        if !helpers.contains(&pid)? {
            out.push(pid)
        }
    }
    Ok(out)
}

#[pyfunction]
fn game_linux_pids(
    names: (&str, &str),
    entries: &Bound<'_, PyAny>,
    read: &Bound<'_, PyAny>,
    readlink: &Bound<'_, PyAny>,
) -> PyResult<Vec<u64>> {
    let py = entries.py();
    let mut out = Vec::new();
    for entry in entries.try_iter()? {
        let entry = entry?;
        let name = entry.cast::<PyString>()?.to_str()?;
        if name.is_empty() || !name.bytes().all(|c| c.is_ascii_digit()) {
            continue;
        }
        let check = || -> PyResult<bool> {
            let cmd = read.call1((format!("/proc/{name}/cmdline"),))?;
            core::game_command(
                cmd.cast::<PyBytes>()?.as_bytes(),
                [names.0, names.1],
                || {
                    // Unix links can contain non-UTF-8 bytes. The two game names
                    // are ASCII, so a lossy parent path cannot hide a match.
                    let link = readlink.call1((format!("/proc/{name}/exe"),))?;
                    Ok(link.cast::<PyString>()?.to_string_lossy().into_owned())
                },
            )
        };
        match check() {
            Ok(true) => out.push(py.get_type::<PyInt>().call1((name,))?.extract()?),
            Ok(false) => (),
            Err(e) if e.is_instance_of::<PyOSError>(py) => (),
            Err(e) => return Err(e),
        }
    }
    Ok(out)
}

#[pyfunction]
fn game_connected(windows: bool, port: u16, read: &Bound<'_, PyAny>) -> PyResult<bool> {
    if windows {
        return Ok(false);
    }
    let py = read.py();
    for path in ["/proc/net/tcp", "/proc/net/tcp6"] {
        let rows = match read.call1((path,)) {
            Ok(s) => s,
            Err(e) if e.is_instance_of::<PyOSError>(py) => continue,
            Err(e) => return Err(e),
        };
        let found = core::connected(rows.cast::<PyString>()?.to_str()?, port, |local| {
            let (_, digits) = local
                .rsplit_once(':')
                .ok_or_else(|| PyIndexError::new_err("list index out of range"))?;
            py.get_type::<PyInt>().call1((digits, 16))?.eq(port)
        })?;
        if found {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
fn game_alive(pids: &Bound<'_, PyAny>, connected: &Bound<'_, PyAny>) -> PyResult<Option<bool>> {
    if pids.is_truthy()? || connected.call0()?.is_truthy()? {
        return Ok(Some(true));
    }
    // A query timeout doesn't imply that a running process has disappeared.
    Ok((!pids.is_none()).then_some(false))
}

#[pyfunction]
fn game_windowless(
    pids: &Bound<'_, PyAny>,
    window: &Bound<'_, PyAny>,
    wait: &Bound<'_, PyAny>,
    sleep: &Bound<'_, PyAny>,
) -> PyResult<Option<bool>> {
    let check = || -> PyResult<Option<bool>> {
        let current = pids.call0()?;
        if !current.is_truthy()? {
            return Ok(None);
        }
        let visible = window.call1((current,))?;
        Ok(Some(
            visible.is_instance_of::<PyBool>() && !visible.is_truthy()?,
        ))
    };
    match check()? {
        Some(true) => {
            sleep.call1((wait,))?;
            Ok(Some(check()? == Some(true)))
        }
        other => Ok(other),
    }
}

#[pyfunction]
fn game_still_running(
    alive: &Bound<'_, PyAny>,
    wait: f64,
    step: &Bound<'_, PyAny>,
    sleep: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let mut elapsed = 0.;
    loop {
        if !alive.call0()?.is_truthy()? {
            return Ok(false);
        }
        if !(elapsed < wait) {
            return Ok(true);
        }
        sleep.call1((step,))?;
        elapsed += step.extract::<f64>()?;
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn game_wait(
    proc: &Bound<'_, PyAny>,
    server: &Bound<'_, PyAny>,
    windows: bool,
    times: (f64, f64, f64, f64, f64),
    clock: &Bound<'_, PyAny>,
    sleep: &Bound<'_, PyAny>,
    alive: &Bound<'_, PyAny>,
    dialog: &Bound<'_, PyAny>,
    stopped: &Bound<'_, PyAny>,
    say: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let (start, gone, windows_gone, restart_window, closed) = times;
    let timing = core::Timing {
        start,
        gone: if windows { windows_gone } else { gone },
        restart_window,
        closed,
    };
    let now = || clock.call0()?.extract::<f64>();
    let mut watch = core::Watch::new(now()?, windows, timing);
    loop {
        // Poll the owned server before either game process, including when
        // Windows cannot report game state for a prolonged period.
        if !server.is_none() {
            let code = server.call_method0("poll")?;
            if !code.is_none() {
                say.call1((stopped.call1((server, code))?,))?;
                return Ok(false);
            }
        }
        let stamp = now()?;
        let direct = !proc.is_none() && proc.call_method0("poll")?.is_none();
        let seen = alive.call0()?;
        let state = if seen.is_none() {
            None
        } else {
            Some(seen.is_truthy()?)
        };
        match watch.step(stamp, direct, state, || dialog.call0()?.is_truthy())? {
            Action::Wait => (),
            Action::Closed => return Ok(true),
            Action::Cancelled => {
                say.call1(("The BeamNG launch window closed without starting the game; stopping the world server.",))?;
                return Ok(false);
            }
            Action::Remind => {
                say.call1(("the game has not started yet (no BeamNG.drive process): start it from Steam; the server keeps running for it, Ctrl+C stops it",))?;
            }
        }
        sleep.call1((watch.interval(),))?;
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    query::register(m)?;
    m.add("GAME_LIFECYCLE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(game_main_pids, m)?)?;
    m.add_function(wrap_pyfunction!(game_tasklist, m)?)?;
    m.add_function(wrap_pyfunction!(game_linux_pids, m)?)?;
    m.add_function(wrap_pyfunction!(game_connected, m)?)?;
    m.add_function(wrap_pyfunction!(game_alive, m)?)?;
    m.add_function(wrap_pyfunction!(game_windowless, m)?)?;
    m.add_function(wrap_pyfunction!(game_still_running, m)?)?;
    m.add_function(wrap_pyfunction!(game_wait, m)?)?;
    Ok(())
}
