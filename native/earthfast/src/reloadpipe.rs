//! The launcher sends one command. Never retry a partial write (it may
//! already have reached the game) or wait on a stale Unix FIFO.
use super::profileprefs::with_file;
use pyo3::{
    basic::CompareOp,
    exceptions::PyOSError,
    prelude::*,
    types::{PyBool, PyDict},
};

type Object<'py> = Bound<'py, PyAny>;

fn send<'py>(
    command: &Object<'py>,
    windows: &Object<'py>,
    pipe: &Object<'py>,
    os: &Object<'py>,
    open: &Object<'py>,
) -> PyResult<Object<'py>> {
    let py = command.py();
    if windows.is_truthy()? {
        // The Windows listener accepts a completed write without inspecting
        // its return value. Preserve unbuffered binary I/O and close errors.
        let kw = PyDict::new(py);
        kw.set_item("buffering", 0)?;
        with_file(open.call((pipe, "wb"), Some(&kw))?, |file| {
            file.call_method1("write", (command,))?;
            Ok(py.None().into_bound(py))
        })?;
        return Ok(PyBool::new(py, true).to_owned().into_any());
    }
    let flags = os.getattr("O_WRONLY")?.bitor(os.getattr("O_NONBLOCK")?)?;
    let fd = os.call_method1("open", (pipe, flags))?;
    let result = os
        .call_method1("write", (&fd, command))
        .and_then(|n| n.rich_compare(command.len()?, CompareOp::Eq));
    // As in try/finally, even length/comparison errors must close the handle.
    if let Err(close) = os.call_method1("close", (fd,)) {
        if let Err(write) = result {
            if !close.value(py).is(write.value(py)) {
                close.set_context(py, Some(write));
            }
        }
        return Err(close);
    }
    result
}

#[pyfunction]
fn reload_pipe<'py>(
    command: &Object<'py>,
    windows: &Object<'py>,
    pipe: &Object<'py>,
    os: &Object<'py>,
    open: &Object<'py>,
) -> PyResult<Object<'py>> {
    let py = command.py();
    match send(command, windows, pipe, os, open) {
        Err(err) if err.is_instance_of::<PyOSError>(py) => {
            Ok(PyBool::new(py, false).to_owned().into_any())
        }
        other => other,
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RELOAD_PIPE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(reload_pipe, m)?)?;
    Ok(())
}
