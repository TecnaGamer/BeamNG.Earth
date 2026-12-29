//! Launcher I/O bridge. The child remains behind ServerProc's reap lock.
mod core;

use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};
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

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn launch_wait_ready(
    proc: &Bound<'_, PyAny>,
    path: &Bound<'_, PyAny>,
    port: i64,
    timeout: f64,
    clock: &Bound<'_, PyAny>,
    sleep: &Bound<'_, PyAny>,
    read_tail: &Bound<'_, PyAny>,
    report: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let now = || clock.call0()?.extract::<f64>();
    let alive = || proc.call_method0("poll").map(|code| code.is_none());
    let mut watch = core::Watch::new(now()?, timeout, port);
    while watch.pending(now()?) {
        if !alive()? {
            return Ok(false);
        }
        let mut check = || -> PyResult<Option<bool>> {
            let bytes = read_tail.call1((path,))?;
            let tail = bytes.cast::<PyBytes>()?.as_bytes();
            if watch.inspect(tail, |s| report.call1((s,)).map(|_| ()))? {
                return alive().map(Some);
            }
            Ok(None)
        };
        match check() {
            Ok(Some(ready)) => return Ok(ready),
            Ok(None) => (),
            Err(e) if e.is_instance_of::<PyOSError>(proc.py()) => (),
            Err(e) => return Err(e),
        }
        sleep.call1((0.25,))?;
    }
    Ok(false)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_MONITOR_ABI", 1)?;
    m.add("LAUNCH_TAIL_BYTES", core::TAIL_BYTES)?;
    m.add_function(wrap_pyfunction!(launch_log_rotate, m)?)?;
    m.add_function(wrap_pyfunction!(launch_log_phase, m)?)?;
    m.add_function(wrap_pyfunction!(launch_log_diagnostic, m)?)?;
    m.add_function(wrap_pyfunction!(launch_log_echo, m)?)?;
    m.add_function(wrap_pyfunction!(launch_wait_ready, m)?)?;
    Ok(())
}
