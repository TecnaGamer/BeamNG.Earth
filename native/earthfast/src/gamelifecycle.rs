//! OS observations and process handles stay with the launcher. Their ordering,
//! filtering and timing follow the Rust lifecycle policy.
mod core;
use core::Action;
use pyo3::exceptions::PyIndexError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PySet, PyString};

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

/// None requests the executable link, only if argv[0] was inconclusive.
#[pyfunction]
fn game_command(
    names: (&str, &str),
    cmd: &[u8],
    link: Option<&Bound<'_, PyString>>,
) -> Option<bool> {
    core::game_command(cmd, [names.0, names.1], || {
        link.map(|s| s.to_string_lossy().into_owned()).ok_or(())
    })
    .ok()
}

#[pyfunction]
fn game_connected(py: Python<'_>, rows: &str, port: u16) -> PyResult<bool> {
    core::connected(rows, port, |local| {
        let (_, digits) = local
            .rsplit_once(':')
            .ok_or_else(|| PyIndexError::new_err("list index out of range"))?;
        py.get_type::<PyInt>().call1((digits, 16))?.eq(port)
    })
}

#[pyfunction]
fn game_alive(found: bool, known: bool, connected: bool) -> Option<bool> {
    // A query timeout doesn't imply that a running process has disappeared.
    if found || connected {
        Some(true)
    } else {
        known.then_some(false)
    }
}

#[pyfunction]
fn game_windowless(recheck: bool, running: bool, hidden: bool) -> Option<bool> {
    if !running && !recheck {
        None
    } else {
        Some(running && hidden)
    }
}

#[pyfunction]
fn game_running_step(alive: bool, elapsed: f64, wait: f64) -> Option<bool> {
    if alive && elapsed < wait {
        None
    } else {
        Some(alive)
    }
}

#[pyclass]
struct GameWatch(core::Watch);

#[pymethods]
impl GameWatch {
    #[new]
    fn new(now: f64, windows: bool, times: (f64, f64, f64, f64, f64)) -> Self {
        let (start, gone, windows_gone, restart_window, closed) = times;
        Self(core::Watch::new(
            now,
            windows,
            core::Timing {
                start,
                gone: if windows { windows_gone } else { gone },
                restart_window,
                closed,
            },
        ))
    }

    #[getter]
    fn interval(&self) -> u8 {
        self.0.interval()
    }

    /// "dialog" is a request, not a state: ask whether the launch window is open and poll again with the same stamp,
    /// direct and alive. A caller that goes on without the answer never gets "cancelled" or "remind".
    fn poll(
        &mut self,
        stamp: f64,
        direct: bool,
        alive: Option<bool>,
        dialog: Option<bool>,
    ) -> &'static str {
        // The dialog branch has not changed state when it requests an observation.
        match self.0.step(stamp, direct, alive, || dialog.ok_or(())) {
            Err(()) => "dialog",
            Ok(Action::Wait) => "wait",
            Ok(Action::Closed) => "closed",
            Ok(Action::Cancelled) => "cancelled",
            Ok(Action::Remind) => "remind",
        }
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GAME_LIFECYCLE_ABI", 2)?;
    m.add_function(wrap_pyfunction!(game_main_pids, m)?)?;
    m.add_function(wrap_pyfunction!(game_tasklist, m)?)?;
    m.add_function(wrap_pyfunction!(game_command, m)?)?;
    m.add_function(wrap_pyfunction!(game_connected, m)?)?;
    m.add_function(wrap_pyfunction!(game_alive, m)?)?;
    m.add_function(wrap_pyfunction!(game_windowless, m)?)?;
    m.add_function(wrap_pyfunction!(game_running_step, m)?)?;
    m.add_class::<GameWatch>()?;
    Ok(())
}
