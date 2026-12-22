//! Windows Steam and direct-start handoff. The host owns process creation,
//! registry/filesystem access, localized notices and the Steam watcher.
mod core;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launch_windows_direct<'py>(
    win_args: &Obj<'py>,
    options_line: &Obj<'py>,
    folder: &Obj<'py>,
    options: &Obj<'py>,
    split: &Obj<'py>,
    program: &Obj<'py>,
    spawn: &Obj<'py>,
    say: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = win_args.py();
    let dir = folder.call0()?;
    if !dir.is_truthy()? {
        return Ok(None);
    }
    let line = if options_line.is_none() {
        options.call0()?
    } else {
        options_line.clone()
    };
    // A direct Windows launch adopts Steam's game arguments only. The
    // environment and command wrapper belong to the other launch route.
    let opts = if line.is_truthy()? {
        Some(split.call1((line,))?.get_item(2)?)
    } else {
        None
    };
    let result = (|| {
        let argv = PyList::empty(py);
        argv.append(program.call1((&dir,))?)?;
        argv.call_method1("extend", (win_args,))?;
        if let Some(args) = opts {
            argv.call_method1("extend", (args,))?;
        }
        spawn.call1((argv, &dir))
    })();
    match result {
        Ok(process) => Ok(Some(process)),
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            let msg = PyString::new(py, "  could not start {} ({})")
                .call_method1("format", (program.call1((dir,))?, e.value(py)))?;
            say.call1((msg,))?;
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn launch_windows_retry<'py>(
    steam: &Obj<'py>,
    client: &Obj<'py>,
    link: &Obj<'py>,
    say: &Obj<'py>,
) -> PyResult<()> {
    let py = steam.py();
    match core::retry(
        steam.is_truthy()?,
        || client.call0().map(|_| ()),
        || link.call0().map(|_| ()),
    ) {
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            let msg = PyString::new(py, "  ({})").call_method1("format", (e.value(py),))?;
            say.call1((msg,))?;
            Ok(())
        }
        v => v,
    }
}

#[pyfunction]
fn launch_windows_alive(pids: &Obj<'_>, launcher: &Obj<'_>) -> PyResult<bool> {
    Ok(pids.call0()?.is_truthy()? || launcher.call0()?.is_truthy()?)
}

#[pyfunction]
fn launch_windows_handoff<'py>(
    ask: &Obj<'py>,
    retry: &Obj<'py>,
    direct: &Obj<'py>,
    alive: &Obj<'py>,
    log: &Obj<'py>,
    steam_up: &Obj<'py>,
    meanwhile: &Obj<'py>,
    handoff: &Obj<'py>,
    echo: &Obj<'py>,
    announce_direct: &Obj<'py>,
    problem: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let kw = PyDict::new(ask.py());
    kw.set_item("steam_up", steam_up)?;
    kw.set_item("meanwhile", meanwhile)?;
    let (how, process) = handoff
        .call((ask, retry, direct, alive, log), Some(&kw))?
        .extract::<(Obj<'py>, Obj<'py>)>()?;
    let action = how
        .cast::<PyString>()
        .map(|name| core::after_handoff(&name.to_string_lossy()))
        .unwrap_or(core::Action::Done);
    match action {
        core::Action::WaitForSteam => {
            echo.call1((log, alive))?;
        }
        core::Action::Direct => {
            announce_direct.call0()?;
        }
        core::Action::Explain => {
            problem.call1((core::FAILED, core::HINT))?;
        }
        core::Action::Done => (),
    }
    Ok(process)
}

#[pyfunction]
fn launch_windows_dialog(output: &Obj<'_>) -> PyResult<bool> {
    Ok(output.is_truthy()? && core::launcher_running(output.cast::<PyBytes>()?.as_bytes()))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_HANDOFF_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_windows_direct, m)?)?;
    m.add_function(wrap_pyfunction!(launch_windows_retry, m)?)?;
    m.add_function(wrap_pyfunction!(launch_windows_alive, m)?)?;
    m.add_function(wrap_pyfunction!(launch_windows_handoff, m)?)?;
    m.add_function(wrap_pyfunction!(launch_windows_dialog, m)?)?;
    Ok(())
}
