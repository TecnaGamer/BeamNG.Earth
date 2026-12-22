//! Loaded only when freeze_support encounters an access-denied error. The
//! host retains the worker entry point and read-only platform process probe.
mod core;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launch_worker_parent<'py>(
    argv: &Obj<'py>,
    is_forking: &Obj<'py>,
    integer: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !is_forking.call1((argv,))?.is_truthy()? {
        return Ok(None);
    }
    // Avoid copying argv[2..]. The first parent token wins even if malformed.
    for token in argv.try_iter()?.skip(2) {
        let parts = token?.call_method1("partition", ("=",))?;
        if parts.get_item(0)?.eq("parent_pid")? {
            // Keep int's Unicode, sign, whitespace, range and underscore rules.
            return match integer.call1((parts.get_item(2)?,)) {
                Ok(pid) => Ok(pid.is_truthy()?.then_some(pid)),
                Err(e) if e.is_instance_of::<PyValueError>(argv.py()) => Ok(None),
                Err(e) => Err(e),
            };
        }
    }
    Ok(None)
}

#[pyfunction]
fn launch_worker_copy(error: &Obj<'_>, path: &Obj<'_>) -> PyResult<bool> {
    let mut tb = error.getattr("__traceback__")?;
    if tb.is_none() {
        return Ok(false);
    }
    loop {
        let next = tb.getattr("tb_next")?;
        if next.is_none() {
            break;
        }
        tb = next;
    }
    let code = tb.getattr("tb_frame")?.getattr("f_code")?;
    let filename = code.getattr("co_filename")?;
    let file = path.call_method1("basename", (&filename,))?;
    let parent = path.call_method1("dirname", (filename,))?;
    let package = path.call_method1("basename", (parent,))?;
    let function = code.getattr("co_name")?;
    // Unpaired filesystem surrogates cannot match these ASCII names.
    Ok(core::handle_copy(
        package.extract::<&str>().unwrap_or_default(),
        file.extract::<&str>().unwrap_or_default(),
        function.extract::<&str>().unwrap_or_default(),
    ))
}

#[pyfunction]
fn launch_worker_orphan<'py>(
    error: &Obj<'py>,
    path: &Obj<'py>,
    argv: &Obj<'py>,
    parent: &Obj<'py>,
    gone: &Obj<'py>,
    stderr: &Obj<'py>,
) -> PyResult<bool> {
    let orphan = core::orphan(
        launch_worker_copy(error, path)?,
        || {
            let pid = parent.call1((argv,))?;
            Ok((!pid.is_none()).then_some(pid))
        },
        |pid| gone.call1((pid,))?.is_truthy(),
    )?;
    if orphan {
        // A frozen GUI process can have no stderr, or a closed console.
        let written = stderr
            .call_method1("write", (core::MESSAGE,))
            .and_then(|_| stderr.call_method0("flush"));
        if let Err(e) = written {
            if !e.is_instance_of::<PyException>(stderr.py()) {
                return Err(e);
            }
        }
    }
    Ok(orphan)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_WORKER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_worker_parent, m)?)?;
    m.add_function(wrap_pyfunction!(launch_worker_copy, m)?)?;
    m.add_function(wrap_pyfunction!(launch_worker_orphan, m)?)?;
    Ok(())
}
