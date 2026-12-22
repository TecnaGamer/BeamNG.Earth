//! Bind the supervisor to its existing process handles, reentrant claim lock,
//! restart limiter, readiness callbacks and thread launcher.
mod core;
use core::Action;
use pyo3::prelude::*;

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn generation_again(
    owner: &Obj<'_>,
    code: &Obj<'_>,
    proc: &Obj<'_>,
    block: bool,
) -> PyResult<bool> {
    let observed = if proc.is_none() {
        owner.getattr("proc")?
    } else {
        proc.clone()
    };
    let lock = owner.getattr("_claim")?;
    if !lock.call_method1("acquire", (block,))?.is_truthy()? {
        // Non-blocking poll while another observer starts a successor.
        return Ok(true);
    }
    let decide = || {
        core::claim(
            owner.getattr("proc")?.is(&observed),
            owner.getattr("_ended")?.is(&observed),
            || owner.call_method1("_restart", (code,))?.is_truthy(),
            || owner.setattr("_ended", owner.getattr("proc")?),
        )
    };
    let result = decide();
    // Release even on a callback error or a Python interrupt.
    lock.call_method0("release")?;
    result
}

#[pyfunction]
fn generation_observe<'py>(
    owner: &Obj<'py>,
    wait: bool,
    timeout: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = owner.py();
    loop {
        let proc = owner.getattr(pyo3::intern!(py, "proc"))?;
        let code = if wait {
            proc.call_method1("wait", (timeout,))?
        } else {
            let code = proc.call_method0(pyo3::intern!(py, "poll"))?;
            if code.is_none() {
                return Ok(None);
            }
            code
        };
        if !generation_again(owner, &code, &proc, wait)? {
            return Ok(Some(code));
        }
        if !wait {
            return Ok(None);
        }
    }
}

#[pyfunction]
fn generation_restart(
    owner: &Obj<'_>,
    code: &Obj<'_>,
    policy: &Obj<'_>,
    time: &Obj<'_>,
    port_timeout: f64,
    refused: &Obj<'_>,
    notice: &Obj<'_>,
    busy: &Obj<'_>,
    stop: &Obj<'_>,
    watch: &Obj<'_>,
) -> PyResult<bool> {
    let action = core::action(
        owner.getattr("stopping")?.is_truthy()?,
        || policy.call_method1("wants_restart", (code,))?.is_truthy(),
        || {
            owner
                .getattr("limiter")?
                .call_method1("allow", (time.call_method0("time")?,))?
                .is_truthy()
        },
    )?;
    match action {
        Action::Stop => return Ok(false),
        Action::Refuse => {
            refused.call0()?;
            return Ok(false);
        }
        Action::Restart => {}
    }
    owner.setattr("restarts", owner.getattr("restarts")?.add(1)?)?;
    notice.call0()?;
    owner.call_method0("_clear_leftovers")?;
    core::await_port(
        port_timeout,
        || time.call_method0("monotonic")?.extract(),
        || busy.call1((owner.getattr("port")?,))?.is_truthy(),
        |dt| time.call_method1("sleep", (dt,)).map(|_| ()),
    )?;
    core::publish(
        owner.call_method0("start")?,
        |proc| owner.setattr("proc", proc),
        || owner.getattr("stopping")?.is_truthy(),
        |proc| stop.call1((proc,)).map(|_| ()),
        |proc| {
            if owner.getattr("log_path")?.is_truthy()? {
                watch.call1((proc,))?;
            }
            Ok(())
        },
    )
}

#[pyfunction]
fn generation_follow(
    proc: &Obj<'_>,
    log: &Obj<'_>,
    port: &Obj<'_>,
    ready: &Obj<'_>,
    policy: &Obj<'_>,
    running: &Obj<'_>,
    failed: &Obj<'_>,
) -> PyResult<()> {
    if ready.call1((proc, log, port))?.is_truthy()? {
        running.call0()?;
    } else if proc.call_method0("poll")?.is_none()
        || !policy
            .call0()?
            .call_method1("wants_restart", (proc.call_method0("poll")?,))?
            .is_truthy()?
    {
        failed.call0()?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_GENERATION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(generation_observe, m)?)?;
    m.add_function(wrap_pyfunction!(generation_again, m)?)?;
    m.add_function(wrap_pyfunction!(generation_restart, m)?)?;
    m.add_function(wrap_pyfunction!(generation_follow, m)?)?;
    Ok(())
}
