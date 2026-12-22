//! Shared early-exit checks for direct starts and Steam's native Linux route.
mod core;
use core::{Outcome, Preflight};
use pyo3::exceptions::PySystemExit;
use pyo3::prelude::*;
use pyo3::types::PyString;
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launch_direct_check<'py>(
    install: &Obj<'py>,
    exe: &Obj<'py>,
    windows: bool,
    isfile: &Obj<'py>,
    sandboxed: &Obj<'py>,
    report: &Obj<'py>,
    say: &Obj<'py>,
    problem: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = exe.py();
    let installed = install.is_truthy()?;
    let store = if installed {
        install.getattr("store")?
    } else {
        PyString::new(py, "").into_any()
    };
    match core::check(
        windows,
        installed && exe.is_truthy()?,
        || isfile.call1((exe,))?.is_truthy(),
        || sandboxed.call1((exe,))?.is_truthy(),
    )? {
        Preflight::Missing => {
            // Keep filesystem paths as Python strings, including surrogate escapes.
            let name = if exe.is_truthy()? {
                exe.clone()
            } else {
                PyString::new(py, "(no game folder)").into_any()
            };
            let message = PyString::new(
                py,
                "BeamNG.drive's program for a start without Steam was not found: {}",
            )
            .call_method1("format", (name,))?;
            problem.call1((message, core::MISSING_HINT))?;
            return Err(PySystemExit::new_err(1));
        }
        Preflight::Sandboxed => {
            problem.call1((core::SANDBOX_MESSAGE, core::SANDBOX_HINT))?;
            return Err(PySystemExit::new_err(1));
        }
        Preflight::Ready => {
            report
                .call1((PyString::new(py, "starting without Steam ({})")
                    .call_method1("format", (exe,))?,))?;
            say.call1((core::NO_STEAM,))?;
            if store.eq("epic")? {
                say.call1((core::EPIC_SIGN_IN,))?;
            }
        }
    }
    Ok(store)
}

#[pyfunction]
fn launch_direct_error(exe: &Obj<'_>, error: &Obj<'_>, problem: &Obj<'_>) -> PyResult<()> {
    let message = PyString::new(
        exe.py(),
        "BeamNG.drive could not be started without Steam: {} ({})",
    )
    .call_method1("format", (exe, error))?;
    problem.call1((
        message,
        "Check that the folder is the game's, or start through Steam with --launch steam.",
    ))?;
    Err(PySystemExit::new_err(1))
}

#[pyfunction]
#[pyo3(signature=(proc, meanwhile, seconds, clock, say, *, direct=None))]
fn launch_game_startup<'py>(
    proc: &Obj<'py>,
    meanwhile: &Obj<'py>,
    seconds: f64,
    clock: &Obj<'py>,
    say: &Obj<'py>,
    direct: Option<(Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>)>,
) -> PyResult<Option<Obj<'py>>> {
    if meanwhile.is_truthy()? {
        meanwhile.call0()?;
    }
    let time = clock.getattr("time")?;
    let poll = proc.getattr("poll")?;
    let sleep = clock.getattr("sleep")?;
    let outcome = core::observe(
        direct,
        seconds,
        || time.call0()?.extract::<f64>(),
        || Ok(poll.call0()?.is_none()),
        |s| sleep.call1((s,)).map(|_| ()),
    )?;
    let py = proc.py();
    match outcome {
        Outcome::Running => Ok(Some(proc.clone())),
        Outcome::RetrySteam => {
            let message = PyString::new(
                py,
                "the direct start ended (code {}); starting the game through Steam instead",
            )
            .call_method1("format", (proc.getattr("returncode")?,))?;
            say.call1((message,))?;
            Ok(None)
        }
        Outcome::Failed((exe, store, log, problem)) => {
            let hint = core::failure_hint(store.extract::<&str>().unwrap_or_default());
            let detail = PyString::new(py, "{}The game's own log may say why: {}")
                .call_method1("format", (hint, log.call0()?))?;
            let message = PyString::new(
                py,
                "BeamNG.drive ended right after its start without Steam (exit code {}): {}",
            )
            .call_method1("format", (proc.getattr("returncode")?, exe))?;
            problem.call1((message, detail))?;
            Err(PySystemExit::new_err(1))
        }
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_STARTUP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_direct_check, m)?)?;
    m.add_function(wrap_pyfunction!(launch_direct_error, m)?)?;
    m.add_function(wrap_pyfunction!(launch_game_startup, m)?)?;
    Ok(())
}
