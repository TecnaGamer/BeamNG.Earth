//! Worker-pool decisions. Python retains locks, executors, futures and
//! callback delivery. No executor operation runs under the state lock.
mod core;
use self::core::{Action, Decision, Generation, Progress, Watch};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn pool_cpu_seconds(py: Python<'_>, pid: u32) -> Option<f64> {
    py.detach(|| core::process_cpu(pid))
}

/// One native rolling window per CpuWatch. The Python watch lock serializes
/// sampling and snapshots; its advisory timestamp remains readable during IO.
#[pyclass]
struct PoolCpu(Watch);
#[pymethods]
impl PoolCpu {
    #[new]
    fn new() -> Self {
        Self(Watch::default())
    }

    fn sample(
        &mut self,
        cpu: &Obj<'_>,
        now: f64,
        pids: &Obj<'_>,
        default_reader: &Obj<'_>,
    ) -> PyResult<bool> {
        if !core::due(
            now,
            cpu.getattr("_last")?.extract()?,
            cpu.getattr("every")?.extract()?,
        ) {
            return Ok(false);
        }
        cpu.setattr("_last", now)?;
        let readings = pids.try_iter()?.map(|pid| {
            let pid = pid?;
            let read = cpu.getattr("read")?;
            if read.is(default_reader) {
                // A worker without a usable process id is unreadable.
                let Ok(id) = pid.extract::<u32>() else {
                    return Ok((0, None));
                };
                Ok::<_, PyErr>((id, pool_cpu_seconds(cpu.py(), id)))
            } else {
                let seconds = read.call1((&pid,))?.extract::<Option<f64>>()?;
                if seconds.is_none() {
                    return Ok((0, None));
                }
                Ok((pid.extract()?, seconds))
            }
        });
        self.0
            .sample(now, cpu.getattr("window")?.extract()?, readings)?;
        Ok(true)
    }

    fn needs_second(&self, pids: &Obj<'_>) -> PyResult<bool> {
        for pid in pids.try_iter()? {
            if self.0.first_sample(pid?.extract()?) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    fn progress<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        Ok(match self.0.progress() {
            Progress::Unreadable => py.None().into_bound(py),
            Progress::Short => PyString::new(py, "short").into_any(),
            Progress::Measured(usage) => usage.into_pyobject(py)?.into_any(),
        })
    }
}

#[pyfunction]
fn pool_oldest<'py>(live: &Bound<'py, PyDict>, now: f64) -> PyResult<Option<(f64, Obj<'py>)>> {
    let mut oldest: Option<(f64, Obj<'py>)> = None;
    // The future callbacks can release the GIL. Snapshot before pruning.
    for (fut, start) in live.iter().collect::<Vec<_>>() {
        if fut.call_method0("done")?.is_truthy()? {
            live.call_method1("pop", (&fut, live.py().None()))?;
        } else if start.is_none() {
            if fut.call_method0("running")?.is_truthy()? {
                live.set_item(&fut, now)?;
            }
        } else {
            let t = start.extract()?;
            if oldest.as_ref().is_none_or(|(prev, _)| t < *prev) {
                oldest = Some((t, fut));
            }
        }
    }
    Ok(oldest)
}

#[pyfunction]
fn pool_overdue(
    s: &Obj<'_>,
    ran: f64,
    limit: f64,
    thresholds: (f64, f64),
    fut: &Obj<'_>,
    what: &Obj<'_>,
    log: &Obj<'_>,
) -> PyResult<String> {
    let (ceiling, busy) = thresholds;
    let decision = core::overdue(ran, limit, ceiling, busy, || -> PyResult<Progress> {
        let got = s.getattr("cpu")?.call_method0("progress")?;
        Ok(if got.is_none() {
            Progress::Unreadable
        } else if got.eq("short")? {
            Progress::Short
        } else {
            Progress::Measured(got.extract()?)
        })
    })?;
    match decision {
        Decision::Wait => (),
        Decision::Ceiling => {
            let x = ceiling
                .into_pyobject(s.py())?
                .call_method1("__format__", ("g",))?
                .extract::<String>()?;
            return Ok(format!(
                "running for {ran:.0} s, past {x}x its {limit:.0} s"
            ));
        }
        Decision::Missing => {
            return Ok(format!(
                "running for {ran:.0} s, no answer from its process"
            ))
        }
        Decision::Idle((_, used, over, _)) => {
            let holders = s.getattr("_ext_pids")?;
            if holders.is_truthy()?
                && s.getattr("cpu")?
                    .call_method1("needs_second", (holders,))?
                    .is_truthy()?
            {
                return Ok(String::new());
            }
            return Ok(format!("running for {ran:.0} s, its processes idle ({used:.1} s CPU at most in the last {over:.0} s)"));
        }
        Decision::Busy((pid, used, over, total)) => {
            if !fut.is_none() {
                let warned = s.getattr("_warned")?;
                if warned.contains(fut)? {
                    return Ok(String::new());
                }
                warned.call_method1("add", (fut,))?;
            }
            let job = if what.is_truthy()? {
                what.clone()
            } else {
                PyString::new(s.py(), "a job").into_any()
            };
            log.call_method1("warning",(
                concat!("%s: %s running for %.0f s, past its %.0f s, but its processes are busy, not hung (pid %s: ",
                        "%.1f s CPU in the last %.0f s, %.0f s in all): waited for, not restarted (given up at %.0f s ",
                        "or once they idle)"),
                s.getattr("name")?,job,ran,limit,pid,used,over,total,limit*ceiling
            ))?;
        }
    }
    Ok(String::new())
}

#[pyfunction]
fn pool_cap(gated: bool, over: bool, relaxed: bool, workers: usize) -> Option<usize> {
    core::cap(gated, over, relaxed, workers)
}

#[pyfunction]
fn pool_open(s: &Obj<'_>, now: f64, slot: f64) -> PyResult<bool> {
    if !s.getattr("_state")?.eq("running")? {
        return Ok(true);
    }
    let Some(cap) = s.call_method0("_cap")?.extract::<Option<usize>>()? else {
        return Ok(true);
    };
    let handed = s.getattr("_handed")?.cast_into::<PyDict>()?;
    core::open(now, slot, cap, handed.iter().map(|(_, t)| t.extract()))
}

fn increment(s: &Obj<'_>, field: &str) -> PyResult<()> {
    s.setattr(field, s.getattr(field)?.extract::<usize>()? + 1)
}

/// Caller holds _L throughout. Only pool-local bookkeeping and pending
/// Future transitions run here. Returning stock requests creation outside _L.
#[pyfunction]
fn pool_choose<'py>(
    s: &Obj<'py>,
    now: f64,
    after: &Obj<'py>,
    respawn: f64,
    stock: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let held = s.getattr("_held")?;
    let queue = s.getattr("_gen")?;
    let tasks = s.getattr("tasks_per_child")?.extract::<usize>()?;
    while held.is_truthy()? && s.call_method1("_open", (now,))?.is_truthy()? {
        let job = held.call_method0("popleft")?;
        if tasks != 0 {
            job.setattr("token", s.call_method1("_hand", (now,))?)?;
            queue.call_method1("append", (job,))?;
        } else if job
            .getattr("outer")?
            .call_method0("set_running_or_notify_cancel")?
            .is_truthy()?
        {
            job.setattr("token", s.call_method1("_hand", (now,))?)?;
            return s.call_method1("_take", (job,)).map(Some);
        }
    }
    while tasks != 0 && !s.getattr("_state")?.eq("shut")? {
        let cell = s.getattr("_cell")?;
        if !cell.is(&s.getattr("_gen_cell")?) {
            s.setattr("_gen_cell", &cell)?;
            s.setattr("_gen_jobs", 0)?;
            s.setattr("_gen_kept", s.py().None())?;
        }
        let g = Generation {
            workers: s.getattr("workers")?.extract()?,
            tasks,
            jobs: s.getattr("_gen_jobs")?.extract()?,
            kept: cell.is(&s.getattr("_gen_kept")?),
            active: s.getattr("_gen_active")?.extract()?,
            queued: queue.is_truthy()?,
            running: s.getattr("_state")?.eq("running")?,
            unusable: cell.call_method0("unusable")?.is_truthy()?,
            spare: !s.getattr("_spare")?.is_none(),
            cooldown: now - s.getattr("_last")?.extract::<f64>()? < respawn,
        };
        match g.next() {
            Action::Wait => break,
            Action::Stock => return Ok(Some(stock.clone())),
            Action::Renew => {
                if s.call_method1("_renew", (cell, now, after))?.is_none() {
                    return Ok(Some(stock.clone()));
                }
            }
            Action::Rotate => {
                s.call_method1("_install", (false, after))?;
                increment(s, "rotations")?;
                s.setattr("_last_rotate", now)?;
            }
            Action::Give => {
                let job = queue.call_method0("popleft")?;
                if !job
                    .getattr("outer")?
                    .call_method0("set_running_or_notify_cancel")?
                    .is_truthy()?
                {
                    s.call_method1("_unhand", (job.getattr("token")?,))?;
                    continue;
                }
                job.setattr("gen", true)?;
                s.setattr("_gen_active", g.active + 1)?;
                s.setattr("_gen_jobs", g.jobs + 1)?;
                return s.call_method1("_take", (job,)).map(Some);
            }
        }
    }
    Ok(None)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("POOL_WATCH_ABI", 2)?;
    m.add_class::<PoolCpu>()?;
    m.add_function(wrap_pyfunction!(pool_cpu_seconds, m)?)?;
    m.add_function(wrap_pyfunction!(pool_oldest, m)?)?;
    m.add_function(wrap_pyfunction!(pool_overdue, m)?)?;
    m.add_function(wrap_pyfunction!(pool_cap, m)?)?;
    m.add_function(wrap_pyfunction!(pool_open, m)?)?;
    m.add_function(wrap_pyfunction!(pool_choose, m)?)
}
