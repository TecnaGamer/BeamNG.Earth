//! Launcher I/O bridge. The child remains behind ServerProc's reap lock.
mod core;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use std::path::PathBuf;

#[pyfunction]
fn launch_log_rotate(py: Python<'_>, path: PathBuf, keep: i64) {
    // A writer can still own the log on Windows. Rotation is best effort.
    let _ = py.detach(|| core::rotate(&path, keep));
}

#[pyfunction]
fn launch_log_phase(tail: &[u8]) -> Option<String> {
    core::phase(&String::from_utf8_lossy(tail))
}

#[pyfunction]
fn launch_log_diagnostic(tail: &[u8], code: Option<i64>) -> String {
    core::diagnostic(tail, code)
}

fn record(py: Python<'_>, line: &str) -> PyResult<bool> {
    let bytes = line.as_bytes();
    if bytes.len() < 5 {
        return Ok(false);
    }
    if bytes[..4].is_ascii() {
        return Ok(bytes[4] == b'-' && bytes[..4].iter().all(u8::is_ascii_digit));
    }
    // Match str.isdigit on Unicode input too, including non-decimal digits.
    let Some((i, '-')) = line.char_indices().nth(4) else {
        return Ok(false);
    };
    PyString::new(py, &line[..i])
        .call_method0("isdigit")?
        .extract()
}

#[pyfunction]
fn launch_log_echo(lines: &Bound<'_, PyAny>, state: &Bound<'_, PyDict>) -> PyResult<Vec<String>> {
    let mut echo = core::Echo {
        traceback: state.get_item("tb")?.map(|v| v.is_truthy()).transpose()?,
        connected: state
            .get_item("connected")?
            .map(|v| v.is_truthy())
            .transpose()?
            .unwrap_or(false),
    };
    let mut output = Vec::new();
    for entry in lines.try_iter()? {
        let entry = entry?;
        let line = entry.cast::<PyString>()?.to_str()?;
        let (before, connected) = (echo.traceback, echo.connected);
        if let Some(message) = echo.line(line, record(lines.py(), line)?) {
            output.push(message);
        }
        // Synchronize changes in insertion order as the caller consumes a stream.
        if before != echo.traceback {
            state.set_item("tb", echo.traceback)?;
        }
        if connected != echo.connected {
            state.set_item("connected", echo.connected)?;
        }
    }
    Ok(output)
}

#[pyclass]
struct LaunchWatch(core::Watch);

#[pymethods]
impl LaunchWatch {
    #[new]
    fn new(start: f64, timeout: f64, port: i64) -> Self {
        Self(core::Watch::new(start, timeout, port))
    }

    fn pending(&self, now: f64) -> bool {
        self.0.pending(now)
    }

    /// Pause before committing a new phase. A failed console write must
    /// leave the phase eligible for announcement on the next observation.
    fn inspect(&mut self, tail: &[u8], reported: bool) -> (Option<String>, bool) {
        match self.0.inspect(tail, |step| {
            if reported {
                Ok(())
            } else {
                Err(step.to_owned())
            }
        }) {
            Err(step) => (Some(step), false),
            Ok(ready) => (None, ready),
        }
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_MONITOR_ABI", 2)?;
    m.add("LAUNCH_TAIL_BYTES", core::TAIL_BYTES)?;
    m.add_function(wrap_pyfunction!(launch_log_rotate, m)?)?;
    m.add_function(wrap_pyfunction!(launch_log_phase, m)?)?;
    m.add_function(wrap_pyfunction!(launch_log_diagnostic, m)?)?;
    m.add_function(wrap_pyfunction!(launch_log_echo, m)?)?;
    m.add_class::<LaunchWatch>()?;
    Ok(())
}
