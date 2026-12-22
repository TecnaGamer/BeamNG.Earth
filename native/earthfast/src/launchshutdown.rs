//! Supervisor waiting and shutdown policy. The host provides the existing
//! lock-protected poll and signal operations, clock and process interfaces.
mod core;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Obj<'py> = Bound<'py, PyAny>;

fn poll<'py>(proc: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let code = proc.call_method0("poll")?;
    Ok((!code.is_none()).then_some(code))
}

#[pyfunction]
fn launch_process_wait<'py>(
    proc: &Obj<'py>,
    timeout: &Obj<'py>,
    step: &Obj<'py>,
    clock: &Obj<'py>,
    sleep: &Obj<'py>,
    expired: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let deadline = if timeout.is_none() {
        None
    } else {
        Some(clock.call0()?.add(timeout)?)
    };
    core::poll_until(
        || poll(proc),
        || {
            if let Some(end) = &deadline {
                if clock.call0()?.ge(end)? {
                    return Err(PyErr::from_value(expired.call0()?));
                }
            }
            Ok(())
        },
        || sleep.call1((step,)).map(|_| ()),
    )
}

#[pyfunction]
fn launch_session_wait(proc: &Obj<'_>, sleep: &Obj<'_>) -> PyResult<()> {
    core::poll_until(|| poll(proc), || Ok(()), || sleep.call1((0.5,)).map(|_| ())).map(|_| ())
}

#[pyfunction]
fn launch_shutdown<'py>(
    proc: &Obj<'py>,
    windows: bool,
    notify: &Obj<'py>,
    request: &Obj<'py>,
    tree: &Obj<'py>,
    terminate: &Obj<'py>,
    force: &Obj<'py>,
    timeout_error: &Obj<'py>,
) -> PyResult<()> {
    if proc.is_none() || poll(proc)?.is_some() {
        return Ok(());
    }
    notify.call0()?;
    let py = proc.py();
    let timed = |seconds: u8| {
        let kw = PyDict::new(py);
        kw.set_item("timeout", seconds)?;
        Ok::<_, PyErr>(kw)
    };
    core::stop(
        windows,
        || request.call0()?.is_truthy(),
        |seconds| {
            Ok(!tree
                .call((proc.getattr("pid")?,), Some(&timed(seconds)?))?
                .is_none())
        },
        || terminate.call0().map(|_| ()),
        |seconds| proc.call_method1("wait", (seconds,)).map(|_| ()),
        || force.call0().map(|_| ()),
        |seconds| {
            proc.call_method("wait", (), Some(&timed(seconds)?))
                .map(|_| ())
        },
        |e: &PyErr| e.is_instance_of::<PyOSError>(py) || e.is_instance(py, timeout_error),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_SHUTDOWN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_process_wait, m)?)?;
    m.add_function(wrap_pyfunction!(launch_session_wait, m)?)?;
    m.add_function(wrap_pyfunction!(launch_shutdown, m)?)?;
    Ok(())
}
