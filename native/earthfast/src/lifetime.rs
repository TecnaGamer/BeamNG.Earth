//! Launcher guard installation, parent monitoring and bounded process shutdown.
mod core;
use self::core::{Action, Stop};
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;
fn kw<'py>(py: Python<'py>, key: &str, value: bool) -> PyResult<Bound<'py, PyDict>> {
    let options = PyDict::new(py);
    options.set_item(key, value)?;
    Ok(options)
}
// Keep the launcher's full integer conversion contract (including arbitrary
// precision, whitespace and invalid values) until the bootstrap is standalone.
#[pyfunction]
fn life_launcher_pid<'py>(ctx: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let parse = || -> PyResult<Obj<'py>> {
        let value = ctx
            .getattr("os")?
            .getattr("environ")?
            .call_method1("get", ("BNGEARTH_PARENT",))?;
        if value.is_truthy()? {
            py.get_type::<PyInt>().call1((value,))
        } else {
            py.get_type::<PyInt>().call0()
        }
    };
    match parse() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => py.get_type::<PyInt>().call0(),
        result => result,
    }
}

fn signal_setup_error(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyOSError>(py)
        || e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyValueError>(py)
}

#[pyfunction]
fn life_set_pdeathsig<'py>(ctx: &Obj<'py>, sig: &Obj<'py>) -> PyResult<bool> {
    let py = ctx.py();
    let request = || -> PyResult<bool> {
        let libc = py.import("ctypes")?.call_method(
            "CDLL",
            (py.None(),),
            Some(&kw(py, "use_errno", true)?),
        )?;
        let prctl = libc.getattr("prctl")?;
        let option = ctx.getattr("PR_SET_PDEATHSIG")?;
        let number = py.get_type::<PyInt>().call1((sig,))?;
        prctl.call1((option, number, 0, 0, 0))?.eq(0)
    };
    match request() {
        Err(e) if signal_setup_error(py, &e) || e.is_instance_of::<PyTypeError>(py) => Ok(false),
        result => result,
    }
}

// Linux reports creator-thread exit too. Only parent process loss stops the
// group. Attempt exit even if looking up or signalling the group failed.
fn check_signal_parent<'py>(ctx: &Obj<'py>, parent: &Obj<'py>) -> PyResult<()> {
    let os = ctx.getattr("os")?;
    if os.call_method0("getppid")?.ne(parent)? {
        let terminate = || -> PyResult<()> {
            let group = os.call_method1("getpgid", (0,))?;
            let term = ctx.getattr("signal")?.getattr("SIGTERM")?;
            os.call_method1("killpg", (group, term))?;
            Ok(())
        };
        let result = terminate();
        os.call_method1("_exit", (1,))?;
        result?;
    }
    Ok(())
}

#[pyfunction]
fn life_arm_parent_death<'py>(ctx: &Obj<'py>) -> PyResult<bool> {
    let py = ctx.py();
    let parent = ctx.call_method0("_launcher_pid")?;
    if ctx.getattr("IS_WIN")?.is_truthy()?
        || !ctx
            .getattr("sys")?
            .getattr("platform")?
            .call_method1("startswith", ("linux",))?
            .is_truthy()?
        || parent.le(0)?
    {
        return Ok(false);
    }
    let sig = ctx.getattr("PDEATH_SIG")?;
    if sig.is_none() {
        return Ok(false);
    }

    // Register first, then unblock the inherited signal, then arm the kernel.
    // The callback owns its launcher and pid until disarm restores the old one.
    let launcher = ctx.clone().unbind();
    let pid = parent.clone().unbind();
    let handler = PyCFunction::new_closure(py, None, None, move |args, _| {
        check_signal_parent(launcher.bind(args.py()), pid.bind(args.py()))?;
        Ok::<_, PyErr>(args.py().None())
    })?;
    let install = || -> PyResult<()> {
        let signal = ctx.getattr("signal")?;
        let previous = signal.call_method1("signal", (&sig, &handler))?;
        let state = ctx.getattr("_PDEATH")?;
        state.set_item("prev", previous)?;
        let unblock = signal.getattr("SIG_UNBLOCK")?;
        let mask = signal.call_method1("pthread_sigmask", (unblock, PySet::new(py, [&sig])?))?;
        state.set_item("mask", mask)
    };
    let installed = match install() {
        Ok(()) => true,
        Err(e) if signal_setup_error(py, &e) => false,
        Err(e) => return Err(e),
    };
    if !installed || !ctx.call_method1("_set_pdeathsig", (&sig,))?.is_truthy()? {
        ctx.call_method0("_put_back")?;
        return Ok(false);
    }
    // No signal is sent for a launcher lost before arming.
    check_signal_parent(ctx, &parent)?;
    Ok(true)
}

#[pyfunction]
fn life_disarm_parent_death(ctx: &Obj<'_>) -> PyResult<bool> {
    if !ctx.getattr("_PDEATH")?.contains("prev")? {
        return Ok(true);
    }
    // If the kernel is still armed the default handler would be fatal.
    if !ctx.call_method1("_set_pdeathsig", (0,))?.is_truthy()? {
        return Ok(false);
    }
    ctx.call_method0("_put_back")?.is_truthy()
}

#[pyfunction]
fn life_put_back(ctx: &Obj<'_>) -> PyResult<bool> {
    let py = ctx.py();
    let state = ctx.getattr("_PDEATH")?;
    if !state.contains("prev")? {
        return Ok(true);
    }
    let prev = state.call_method1("pop", ("prev",))?;
    let mask = state.call_method1("pop", ("mask", py.None()))?;
    let signal = ctx.getattr("signal")?;
    let sig = ctx.getattr("PDEATH_SIG")?;
    let restore_mask = || -> PyResult<()> {
        if !mask.is_none() && mask.contains(&sig)? {
            let block = signal.getattr("SIG_BLOCK")?;
            signal.call_method1("pthread_sigmask", (block, PySet::new(py, [&sig])?))?;
        }
        Ok(())
    };
    let mask_ok = match restore_mask() {
        Ok(()) => true,
        Err(e) if signal_setup_error(py, &e) => false,
        Err(e) => return Err(e),
    };
    // Still restore the handler if re-blocking the signal failed.
    let restore_handler = || -> PyResult<()> {
        let handler = if prev.is_none() {
            signal.getattr("SIG_DFL")?
        } else {
            prev
        };
        signal.call_method1("signal", (sig, handler))?;
        Ok(())
    };
    match restore_handler() {
        Ok(()) => Ok(mask_ok),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py) =>
        {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

// The process may still have to split its CPU affinity while single-threaded.
// Defer the watcher only if the kernel already protects us from parent loss.
fn watch_world_server(ctx: &Obj<'_>) -> PyResult<()> {
    let options = kw(ctx.py(), "world_server", true)?;
    ctx.call_method("watch_parent", (), Some(&options))?;
    Ok(())
}

#[pyfunction]
fn life_run_server<'py>(ctx: &Obj<'py>, argv: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let armed = if ctx.getattr("IS_WIN")?.is_truthy()? {
        None
    } else {
        match ctx.call_method0("arm_parent_death") {
            Ok(value) => Some(value),
            Err(e) if e.is_instance_of::<PyException>(py) => None,
            Err(e) => return Err(e),
        }
    };
    let active = || match &armed {
        Some(value) => value.is_truthy(),
        None => Ok(false),
    };
    if !active()? {
        watch_world_server(ctx)?;
    }
    ctx.call_method0("ensure_ca_certs")?;
    let sys = ctx.getattr("sys")?;
    let path = sys.getattr("path")?;
    let server = ctx
        .getattr("os")?
        .getattr("path")?
        .call_method1("join", (ctx.getattr("ROOT")?, "server"))?;
    path.call_method1("insert", (0, server))?;
    let earthd = ctx.call_method0("_life_import_earthd")?;
    if active()? {
        earthd.setattr("START_GUARD", ctx.getattr("_life_start_guard")?)?;
    }
    let args = PyList::new(py, ["earthd"])?.into_any().add(argv)?;
    sys.setattr("argv", args)?;
    // Leave the extension call before entering the long-lived event loop.
    earthd.getattr("main")
}

#[pyfunction]
fn life_start_guard(ctx: &Obj<'_>) -> PyResult<()> {
    // A failure starting the watcher must leave the signal guard armed.
    watch_world_server(ctx)?;
    if !ctx.call_method0("disarm_parent_death")?.is_truthy()? {
        let py = ctx.py();
        py.import("builtins")?.call_method(
            "print",
            ("[BeamNG.Earth] the parent-death signal could not be turned off: its launcher check stays",),
            Some(&kw(py, "flush", true)?),
        )?;
    }
    Ok(())
}

// Both the server and BeamMP shutdown paths use one bounded, threadless
// taskkill. Only a timely first wait says anything about the target tree.
#[pyfunction]
fn life_taskkill_tree<'py>(
    subprocess: &Obj<'py>,
    spawn: &Obj<'py>,
    pid: &Obj<'py>,
    timeout: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = subprocess.py();
    let start = || -> PyResult<Obj<'py>> {
        let args = PyList::new(py, ["taskkill", "/T", "/F", "/PID"])?;
        args.append(pid.str()?)?;
        let streams = PyDict::new(py);
        for key in ["stdin", "stdout", "stderr"] {
            streams.set_item(key, subprocess.getattr("DEVNULL")?)?;
        }
        spawn.call((args,), Some(&streams))
    };
    let child = match start() {
        Ok(process) => process,
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            return Ok(None)
        }
        Err(e) => return Err(e),
    };
    let options = PyDict::new(py);
    options.set_item("timeout", timeout)?;
    let expired = match child.call_method("wait", (), Some(&options)) {
        Ok(code) => return Ok(Some(code)),
        Err(e) => {
            let expired = subprocess.getattr("TimeoutExpired")?;
            if !e.is_instance(py, &expired) {
                return Err(e);
            }
            expired
        }
    };
    // Do not count the cleanup exit code as taskkill completing successfully.
    let cleanup = || -> PyResult<()> {
        child.call_method0("kill")?;
        options.set_item("timeout", 1)?;
        child.call_method("wait", (), Some(&options))?;
        Ok(())
    };
    if let Err(e) = cleanup() {
        if !e.is_instance_of::<PyOSError>(py) && !e.is_instance(py, &expired) {
            return Err(e);
        }
    }
    Ok(None)
}

// The driver runs blocking operations outside Rust frames. Each request is
// (next state, callable, positional args). None as the state means final I/O.
fn watch_start(ctx: &Obj<'_>, target: &Obj<'_>, name: &str) -> PyResult<()> {
    let args = kw(ctx.py(), "daemon", true)?;
    args.set_item("target", target)?;
    args.set_item("name", name)?;
    ctx.getattr("threading")?
        .call_method("Thread", (), Some(&args))?
        .call_method0("start")?;
    Ok(())
}

fn watch_best_effort(py: Python<'_>, result: PyResult<()>) -> PyResult<()> {
    match result {
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(()),
        other => other,
    }
}

#[pyfunction]
fn life_aside_channel<'py>(ctx: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let lines = py.import("queue")?.call_method0("SimpleQueue")?;
    let callbacks = ctx.call_method1("_life_log_callbacks", (lines,))?;
    // A failed log thread may lose messages but cannot prevent a stop.
    watch_best_effort(
        py,
        watch_start(ctx, &callbacks.get_item(0)?, "watch-parent-log"),
    )?;
    callbacks.get_item(1)
}

#[pyfunction]
fn life_aside_send<'py>(ctx: &Obj<'py>, lines: &Obj<'py>, text: &Obj<'py>) -> PyResult<()> {
    watch_best_effort(ctx.py(), lines.call_method1("put", (text,)).map(|_| ()))
}

#[pyfunction]
fn life_log_step<'py>(
    ctx: &Obj<'py>,
    lines: &Obj<'py>,
    printing: &Obj<'py>,
    value: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    if !error.is_none() {
        let err = PyErr::from_value(error.clone());
        if !printing.is_truthy()? || !err.is_instance_of::<PyException>(py) {
            return Err(err);
        }
    }
    if printing.is_none() || printing.is_truthy()? {
        return Ok((false, lines.getattr("get")?, PyTuple::empty(py))
            .into_pyobject(py)?
            .into_any());
    }
    if value.is_none() {
        return Ok(py.None().into_bound(py));
    }
    Ok((true, ctx.getattr("_life_print_line")?, (value,))
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
fn life_watch_parent<'py>(ctx: &Obj<'py>, world_server: &Obj<'py>) -> PyResult<()> {
    let parent = ctx.call_method0("_launcher_pid")?;
    if parent.le(0)? {
        return Ok(());
    }
    // Start the console drain before the watcher. Parent loss must never
    // require starting another thread or waiting for a console write.
    let aside = ctx.call_method0("_aside_channel")?;
    let run = ctx.call_method1("_life_watch_task", (parent, world_server, aside))?;
    watch_start(ctx, &run, "watch-parent")
}

fn watch_finish<'py>(ctx: &Obj<'py>, aside: &Obj<'py>, stop: Stop) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let ops = PyList::empty(py);
    for action in stop.actions(ctx.getattr("IS_WIN")?.is_truthy()?) {
        match *action {
            Action::Drain(limit) => ops.append((ctx.getattr("_life_drain")?, limit, true))?,
            Action::TerminateTree(limit) => {
                ops.append((ctx.getattr("_life_taskkill_self")?, limit, true))?
            }
            Action::SignalGroup => {
                let term = ctx.getattr("signal")?.getattr("SIGTERM")?;
                ops.append((ctx.getattr("_life_signal_group")?, term, true))?;
            }
            Action::Notify => ops.append((
                aside,
                "[BeamNG.Earth] the launcher is gone: the world server stops",
                false,
            ))?,
            Action::CloseLog => ops.append((aside, py.None(), false))?,
            Action::Grace(seconds) => {
                ops.append((ctx.getattr("time")?.getattr("sleep")?, seconds, false))?
            }
        }
    }
    Ok((py.None(), ctx.getattr("_life_final_io")?, (ops, 1))
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
fn life_watch_step<'py>(
    ctx: &Obj<'py>,
    parent: &Obj<'py>,
    world_server: &Obj<'py>,
    aside: &Obj<'py>,
    state: &Obj<'py>,
    value: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    // The continuation holds (Windows API or None, warning sent, open handle or None).
    let (api, mut warned, handle) = if state.is_none() {
        let api = if ctx.getattr("IS_WIN")?.is_truthy()? {
            ctx.call_method0("_life_kernel32")?
        } else {
            py.None().into_bound(py)
        };
        (api, false, py.None().into_bound(py))
    } else {
        (
            state.get_item(0)?,
            state.get_item(1)?.is_truthy()?,
            state.get_item(2)?,
        )
    };
    if !error.is_none() {
        if !handle.is_none() {
            api.call_method1("CloseHandle", (&handle,))?;
        }
        return Err(PyErr::from_value(error.clone()));
    }
    if api.is_none() {
        if !ctx.getattr("os")?.call_method0("getppid")?.eq(parent)? {
            return watch_finish(ctx, aside, Stop::ParentGone);
        }
    } else {
        let last_error = || py.import("ctypes")?.call_method0("get_last_error");
        let reason = if handle.is_none() {
            let h = api.call_method1("OpenProcess", (0x00100000, false, parent))?;
            if h.is_truthy()? {
                let prepare = || -> PyResult<Obj<'py>> {
                    let token = (&api, warned, &h);
                    if world_server.is_truthy()? {
                        let waiter = ctx
                            .call_method0("_srvrestart")?
                            .getattr("wait_parent_or_stop")?;
                        return Ok((token, waiter, (&h,)).into_pyobject(py)?.into_any());
                    }
                    Ok((token, api.getattr("WaitForSingleObject")?, (&h, u32::MAX))
                        .into_pyobject(py)?
                        .into_any())
                };
                let request = prepare();
                if request.is_err() {
                    api.call_method1("CloseHandle", (&h,))?;
                }
                return request;
            }
            let code = last_error()?;
            if code.eq(87)? {
                return watch_finish(ctx, aside, Stop::ParentGone);
            }
            code
        } else {
            // Capture GetLastError before closing the handle, even on a failed wait.
            let classify = || -> PyResult<Result<Stop, Obj<'py>>> {
                let server = world_server.is_truthy()?;
                // Keep Python's equality protocol for simulated and non-integer status values.
                let status = if value.is_exact_instance_of::<PyInt>() {
                    value.extract::<u32>().unwrap_or(u32::MAX)
                } else if server && value.eq(1)? {
                    1
                } else if value.eq(0)? {
                    0
                } else {
                    u32::MAX
                };
                match core::wait_result(server, status) {
                    Some(stop) => Ok(Ok(stop)),
                    None => Ok(Err(last_error()?)),
                }
            };
            let outcome = classify();
            api.call_method1("CloseHandle", (&handle,))?;
            match outcome? {
                Ok(stop) => return watch_finish(ctx, aside, stop),
                Err(code) => code,
            }
        };
        // Access denied and unknown wait results are inconclusive. Warn once.
        if !warned {
            let line = intern!(
                py,
                "[BeamNG.Earth] cannot confirm launcher state (Windows error {}); retrying"
            )
            .call_method1("format", (reason,))?;
            aside.call1((line,))?;
            warned = true;
        }
    }
    let token = (api, warned, py.None());
    Ok((token, ctx.getattr("time")?.getattr("sleep")?, (2,))
        .into_pyobject(py)?
        .into_any())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LIFETIME_ABI", 1)?;
    m.add_function(wrap_pyfunction!(life_launcher_pid, m)?)?;
    m.add_function(wrap_pyfunction!(life_set_pdeathsig, m)?)?;
    m.add_function(wrap_pyfunction!(life_arm_parent_death, m)?)?;
    m.add_function(wrap_pyfunction!(life_disarm_parent_death, m)?)?;
    m.add_function(wrap_pyfunction!(life_put_back, m)?)?;
    m.add_function(wrap_pyfunction!(life_run_server, m)?)?;
    m.add_function(wrap_pyfunction!(life_start_guard, m)?)?;
    m.add_function(wrap_pyfunction!(life_taskkill_tree, m)?)?;
    m.add_function(wrap_pyfunction!(life_aside_channel, m)?)?;
    m.add_function(wrap_pyfunction!(life_aside_send, m)?)?;
    m.add_function(wrap_pyfunction!(life_log_step, m)?)?;
    m.add_function(wrap_pyfunction!(life_watch_parent, m)?)?;
    m.add_function(wrap_pyfunction!(life_watch_step, m)?)?;
    Ok(())
}
