//! Process supervision for third-party add-ons. Keep host paths, argv and
//! environment values as Python objects until they reach the OS adapter.
mod core;

use pyo3::{
    exceptions::PyRuntimeError,
    prelude::*,
    types::{PyDict, PyList},
};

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

#[pyfunction]
fn companion_start(
    runner: &Bound<'_, PyAny>,
    aid: &Bound<'_, PyAny>,
    args: &Bound<'_, PyAny>,
    extra: &Bound<'_, PyAny>,
) -> PyResult<()> {
    core::start(
        || {
            let state = runner.call_method1("installed", (aid,))?;
            if state.is_none() {
                return Err(PyRuntimeError::new_err("not installed"));
            }
            Ok(state)
        },
        || {
            let allow = runner.getattr("allow")?;
            if allow.is_none() {
                return Err(PyRuntimeError::new_err("it has no permission to run"));
            }
            let why = allow.call1((aid,))?;
            if why.is_truthy()? {
                let err = runner.py().get_type::<PyRuntimeError>().call1((why,))?;
                return Err(PyErr::from_value(err));
            }
            Ok(())
        },
        || runner.call_method1("running", (aid,))?.is_truthy(),
        |state| {
            runner.call_method1("_spawn", (aid, state, args, extra))?;
            Ok(())
        },
    )
}

#[pyfunction]
fn companion_launch<'py>(
    childenv: &Bound<'py, PyAny>,
    os: &Bound<'py, PyAny>,
    feed: &Bound<'py, PyAny>,
    extra: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyDict>)> {
    let env = childenv.call_method1("canonical", (os.getattr("environ")?,))?;
    let put = childenv.getattr("put")?;
    put.call1((&env, "PYTHONUNBUFFERED", "1"))?;
    if feed.is_truthy()? {
        put.call1((&env, "BNE_FEED", feed))?;
    }
    if extra.is_truthy()? {
        for pair in extra.call_method0("items")?.try_iter()? {
            let (key, value) = pair?.extract::<(Bound<'_, PyAny>, Bound<'_, PyAny>)>()?;
            put.call1((&env, key, value))?;
        }
    }
    // Write the parent last even on Windows with case-folded keys. A companion
    // must never receive the worker ledger key, including via user options.
    put.call1((&env, "BNGEARTH_PARENT", os.call_method0("getpid")?.str()?))?;
    childenv.call_method1("drop_worker_only", (&env,))?;
    let flags = PyDict::new(os.py());
    if os.getattr("name")?.eq("nt")? {
        flags.set_item("creationflags", core::WINDOWS_FLAGS)?;
    } else {
        flags.set_item("start_new_session", true)?;
    }
    Ok((env, flags))
}

#[pyfunction]
fn companion_running(
    procs: &Bound<'_, PyDict>,
    exits: &Bound<'_, PyDict>,
    aid: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let Some(entry) = procs.get_item(aid)?.filter(|v| !v.is_none()) else {
        return Ok(false);
    };
    let child = entry.get_item(0)?;
    if child.call_method0("poll")?.is_none() {
        return Ok(true);
    }
    exits.set_item(aid, child.getattr("returncode")?)?;
    procs.del_item(aid)?;
    Ok(false)
}

struct Process<'py> {
    handle: Bound<'py, PyAny>,
    timeout: Bound<'py, PyAny>,
}
impl core::Child for Process<'_> {
    type Error = PyErr;
    fn running(&self) -> PyResult<bool> {
        Ok(self.handle.call_method0("poll")?.is_none())
    }
    fn terminate(&self) -> PyResult<()> {
        self.handle.call_method0("terminate")?;
        Ok(())
    }
    fn wait(&self, seconds: f64) -> PyResult<bool> {
        match self.handle.call_method1("wait", (seconds,)) {
            Ok(_) => Ok(true),
            Err(e) if e.is_instance(self.handle.py(), &self.timeout) => Ok(false),
            Err(e) => Err(e),
        }
    }
    fn kill(&self) -> PyResult<()> {
        self.handle.call_method0("kill")?;
        Ok(())
    }
}

#[pyfunction]
fn companion_stop<'py>(
    entry: &Bound<'py, PyAny>,
    aid: &Bound<'py, PyAny>,
    exits: &Bound<'py, PyDict>,
    timeout: &Bound<'py, PyAny>,
) -> PyResult<bool> {
    if entry.is_none() {
        return Ok(false);
    }
    core::stop(&Process {
        handle: entry.get_item(0)?,
        timeout: timeout.clone(),
    })?;
    // A player stop isn't a crash, even when terminate produced a nonzero code.
    exits.call_method1("pop", (aid, entry.py().None()))?;
    Ok(true)
}

#[pyfunction]
fn companion_info<'py>(
    runner: &Bound<'py, PyAny>,
    aid: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = runner.py();
    let state = runner.call_method1("installed", (aid,))?;
    let out = PyDict::new(py);
    out.set_item("installed", !state.is_none())?;
    if state.is_none() {
        out.set_item("running", false)?;
        out.set_item("autostart", false)?;
        return Ok(out);
    }
    let running = runner.call_method1("running", (aid,))?;
    out.set_item("version", state.call_method1("get", ("tag", ""))?.str()?)?;
    out.set_item("sha256", state.call_method1("get", ("sha256", ""))?.str()?)?;
    out.set_item("running", &running)?;
    out.set_item(
        "autostart",
        state
            .call_method1("get", ("autostart",))?
            .is(pyo3::types::PyBool::new(py, true)),
    )?;
    if running.is_truthy()? {
        out.set_item("exit", py.None())?;
    } else {
        out.set_item(
            "exit",
            runner.getattr("exits")?.call_method1("get", (aid,))?,
        )?;
    }
    out.set_item("log", runner.call_method1("_log_path", (aid,))?)?;
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("COMPANION_PROCESS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(companion_command, m)?)?;
    m.add_function(wrap_pyfunction!(companion_start, m)?)?;
    m.add_function(wrap_pyfunction!(companion_launch, m)?)?;
    m.add_function(wrap_pyfunction!(companion_running, m)?)?;
    m.add_function(wrap_pyfunction!(companion_stop, m)?)?;
    m.add_function(wrap_pyfunction!(companion_info, m)?)
}
