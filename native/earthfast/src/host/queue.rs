//! Future adapters. No pool lock spans a wait, completion or preemption.
mod core;
use self::core::{End, Job, Queued};
use pyo3::exceptions::{PyAttributeError, PyException};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Obj<'py> = Bound<'py, PyAny>;

struct Future<'py> {
    module: Obj<'py>,
    fut: Obj<'py>,
    timeout: Obj<'py>,
    kwargs: Bound<'py, PyDict>,
    waited: Obj<'py>,
    abandon: Obj<'py>,
    pool: Obj<'py>,
    what: Obj<'py>,
    submitted: f64,
}

impl<'py> Future<'py> {
    fn new(module: Obj<'py>, fut: Obj<'py>) -> Self {
        let py = module.py();
        let none = py.None().into_bound(py);
        Self {
            module,
            fut,
            kwargs: PyDict::new(py),
            timeout: none.clone(),
            waited: none.clone(),
            abandon: none.clone(),
            pool: none.clone(),
            what: none,
            submitted: 0.,
        }
    }
    fn timeout_error(&self) -> PyResult<Obj<'py>> {
        self.module
            .getattr("concurrent")?
            .getattr("futures")?
            .getattr("TimeoutError")
    }
    fn abandoned(&self) -> PyResult<Obj<'py>> {
        Err(PyErr::from_value(
            self.module.getattr("Abandoned")?.call0()?,
        ))
    }
}

impl<'py> Job for Future<'py> {
    type Value = Obj<'py>;
    type Error = PyErr;
    fn poll(&self, seconds: f64) -> PyResult<Option<Self::Value>> {
        self.kwargs
            .set_item(intern!(self.fut.py(), "timeout"), seconds)?;
        match self
            .fut
            .call_method(intern!(self.fut.py(), "result"), (), Some(&self.kwargs))
        {
            Ok(v) => Ok(Some(v)),
            Err(e) if e.is_instance(self.fut.py(), &self.timeout_error()?) => Ok(None),
            Err(e) => Err(e),
        }
    }
    fn done(&self) -> PyResult<bool> {
        self.fut
            .call_method0(intern!(self.fut.py(), "done"))?
            .is_truthy()
    }
    fn result(&self, with_timeout: bool) -> PyResult<Self::Value> {
        if with_timeout {
            self.kwargs
                .set_item(intern!(self.fut.py(), "timeout"), &self.timeout)?;
            self.fut
                .call_method(intern!(self.fut.py(), "result"), (), Some(&self.kwargs))
        } else {
            self.fut.call_method0(intern!(self.fut.py(), "result"))
        }
    }
    fn cancelled(&self) -> PyResult<bool> {
        self.module
            .getattr("v2host")?
            .call_method0("cancelled")?
            .is_truthy()
    }
}

impl Queued for Future<'_> {
    fn running(&self) -> PyResult<bool> {
        self.fut
            .call_method0(intern!(self.fut.py(), "running"))?
            .is_truthy()
    }
    fn can_abandon(&self) -> bool {
        !self.abandon.is_none()
    }
    fn abandon(&self) -> PyResult<bool> {
        self.abandon.call0()?.is_truthy()
    }
    fn cancel(&self) -> PyResult<bool> {
        self.fut.call_method0("cancel")?.is_truthy()
    }
    fn waited(&self) -> PyResult<()> {
        if !self.waited.is_none() {
            let now = self
                .module
                .getattr("time")?
                .call_method0("perf_counter")?
                .extract::<f64>()?;
            self.waited
                .call_method1("append", (now - self.submitted,))?;
        }
        Ok(())
    }
    fn now(&self) -> PyResult<f64> {
        self.module
            .getattr("time")?
            .call_method0("monotonic")?
            .extract()
    }
    fn watched(&self) -> PyResult<bool> {
        Ok(!self.pool.is_none() && self.pool.hasattr("overdue")?)
    }
    fn period(&self) -> PyResult<f64> {
        self.pool.getattr("cpu")?.getattr("every")?.extract()
    }
    fn check(&self, ran: f64, _limit: f64, now: f64) -> PyResult<()> {
        self.pool.call_method1("cpu_sample", (now,))?;
        let why = self
            .pool
            .call_method1("overdue", (ran, &self.timeout, now, &self.fut, &self.what))?;
        if why.is_truthy()? {
            return Err(PyErr::from_value(self.timeout_error()?.call1((why,))?));
        }
        Ok(())
    }
}

#[pyfunction]
fn queue_wait<'py>(
    module: Obj<'py>,
    fut: Obj<'py>,
    timeout: Obj<'py>,
    waited: Obj<'py>,
    abandon: Obj<'py>,
    pool: Obj<'py>,
    what: Obj<'py>,
    submitted: f64,
    scheduled: bool,
) -> PyResult<Obj<'py>> {
    let mut job = Future::new(module, fut);
    let limit = timeout.extract::<Option<f64>>()?;
    job.timeout = timeout;
    job.waited = waited;
    job.abandon = abandon;
    job.pool = pool;
    job.what = what;
    job.submitted = submitted;
    let end = if scheduled {
        core::scheduled(&job, job.module.getattr("V2_POLL_S")?.extract()?, limit)?
    } else {
        core::result(&job, job.module.getattr("QUEUED_POLL_S")?.extract()?, limit)?
    };
    match end {
        End::Value(v) => Ok(v),
        End::Timeout => Err(PyErr::from_value(job.timeout_error()?.call0()?)),
        End::Abandoned | End::Preempt => job.abandoned(),
    }
}

#[pyfunction]
fn queue_slot<'py>(
    module: Obj<'py>,
    s: &Obj<'py>,
    slot: &Obj<'py>,
    fut: Obj<'py>,
    func: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if s.getattr("sched")?.is_none() {
        return fut.call_method0("result");
    }
    let poll = module.getattr("SLOT_POLL_S")?.extract()?;
    let grace = module.getattr("PREEMPT_GRACE_S")?.extract()?;
    let job = Future::new(module, fut);
    if let End::Value(v) = core::slot(&job, poll, grace)? {
        return Ok(v);
    }
    let count = s.getattr("preempts")?.extract::<usize>()? + 1;
    s.setattr("preempts", count)?;
    let name = match func.getattr("__name__") {
        Ok(name) => name,
        Err(e) if e.is_instance_of::<PyAttributeError>(s.py()) => {
            "job".into_pyobject(s.py())?.into_any()
        }
        Err(e) => return Err(e),
    };
    const MESSAGE:&str="%s: a job of a place left (%s) still running %.1f s after: its process restarted (%d so far)";
    job.module
        .getattr("log")?
        .call_method1("info", (MESSAGE, s.getattr("name")?, name, grace, count))?;
    job.kwargs.clear();
    job.kwargs.set_item("force", true)?;
    slot.call_method(
        "recycle",
        ("preempted: a job of a place left",),
        Some(&job.kwargs),
    )?;
    // Start the replacement immediately. It may already be shutting down.
    if let Err(e) = slot.call_method1("submit", (job.module.getattr("os")?.getattr("getpid")?,)) {
        if !e.is_instance_of::<PyException>(s.py()) {
            return Err(e);
        }
    }
    job.abandoned()
}

#[pyfunction]
fn queue_complete(
    module: &Obj<'_>,
    inner: &Obj<'_>,
    outer: &Obj<'_>,
    generation: &Obj<'_>,
) -> PyResult<()> {
    if inner.call_method0("cancelled")?.is_truthy()? {
        let exc = if generation.is_none() {
            module
                .getattr("concurrent")?
                .getattr("futures")?
                .getattr("CancelledError")?
                .call0()?
        } else {
            module.call_method1(
                "BrokenProcessPool",
                (format!("{} job cancelled with its pool", generation.str()?),),
            )?
        };
        outer.call_method1("set_exception", (exc,))?;
    } else {
        let exc = inner.call_method0("exception")?;
        if exc.is_none() {
            outer.call_method1("set_result", (inner.call_method0("result")?,))?;
        } else {
            outer.call_method1("set_exception", (exc,))?;
        }
    }
    Ok(())
}

#[pyfunction]
fn queue_sample(slots: &Obj<'_>, now: &Obj<'_>) -> PyResult<bool> {
    core::each(slots.try_iter()?, |p| {
        p.call_method1(intern!(slots.py(), "cpu_sample"), (now,))?
            .is_truthy()
    })
}

#[pyfunction]
fn queue_recycle(slots: &Obj<'_>, why: &Obj<'_>, force: &Obj<'_>, fut: &Obj<'_>) -> PyResult<bool> {
    core::each(slots.try_iter()?, |p| {
        p.call_method1("recycle", (why, force, fut))?.is_truthy()
    })
}

#[pyfunction]
fn queue_rotate(
    slots: &Obj<'_>,
    why: &Obj<'_>,
    now: &Obj<'_>,
    cell: &Obj<'_>,
    no_backlog: &Obj<'_>,
) -> PyResult<bool> {
    let kwargs = PyDict::new(slots.py());
    kwargs.set_item("no_backlog", no_backlog)?;
    if !cell.is_none() {
        kwargs.set_item("cell", cell)?;
    }
    core::each(slots.try_iter()?, |p| {
        if !cell.is_none() && !p.getattr("_cell")?.is(cell) {
            return Ok(false);
        }
        p.call_method("rotate", (why, now), Some(&kwargs))?
            .is_truthy()
    })
}

#[pyfunction]
fn queue_overdue<'py>(
    s: &Obj<'py>,
    ran: &Obj<'py>,
    limit: &Obj<'py>,
    now: &Obj<'py>,
    fut: &Obj<'py>,
    what: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let slot = s.call_method1("_slot_of", (fut,))?;
    let args = (ran, limit, now, s.py().None(), what);
    if !slot.is_none() {
        return slot.call_method1("overdue", args);
    }
    let empty = "".into_pyobject(s.py())?.into_any();
    let mut why = empty.clone();
    for p in s.getattr("slots")?.try_iter()? {
        why = p?.call_method1("overdue", (ran, limit, now, s.py().None(), what))?;
        if !why.is_truthy()? {
            return Ok(empty);
        }
    }
    Ok(why)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("POOL_QUEUE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(queue_wait, m)?)?;
    m.add_function(wrap_pyfunction!(queue_slot, m)?)?;
    m.add_function(wrap_pyfunction!(queue_complete, m)?)?;
    m.add_function(wrap_pyfunction!(queue_sample, m)?)?;
    m.add_function(wrap_pyfunction!(queue_recycle, m)?)?;
    m.add_function(wrap_pyfunction!(queue_rotate, m)?)?;
    m.add_function(wrap_pyfunction!(queue_overdue, m)?)
}
