//! Far tile executor and event-loop boundaries. Keep the futures in their
//! owning runtimes. functools.partial exposes captured references to Python's
//! cycle collector, including a waiter whose retry holds the server alive.
use pyo3::{
    exceptions::{PyException, PyRuntimeError},
    intern,
    prelude::*,
    sync::PyOnceLock,
    types::{PyDict, PyList, PyTuple},
};

use super::{replaced, ADMIT, BIND, DISPATCH, RELEASE};

type Obj<'py> = Bound<'py, PyAny>;

// Share only unbound callbacks and standard-library helpers. Each job or
// waiter captures its own state in a GC-visible partial. Import lazily so
// loading earthfast alone does not pull in the event loop.
pub(super) struct Helpers {
    pub(super) asyncio: Py<PyModule>,
    futures: Py<PyModule>,
    partial: Py<PyAny>,
    claimed: Py<PyAny>,
    consume: Py<PyAny>,
    copy: Py<PyAny>,
    run: Py<PyAny>,
}

pub(super) fn helpers(py: Python<'_>) -> PyResult<&Helpers> {
    static HELPERS: PyOnceLock<Helpers> = PyOnceLock::new();
    HELPERS.get_or_try_init(py, || {
        Ok(Helpers {
            asyncio: py.import("asyncio")?.unbind(),
            futures: py.import("concurrent.futures")?.unbind(),
            partial: py.import("functools")?.getattr("partial")?.unbind(),
            claimed: wrap_pyfunction!(claimed, py)?.into_any().unbind(),
            consume: wrap_pyfunction!(consume, py)?.into_any().unbind(),
            copy: wrap_pyfunction!(copy, py)?.into_any().unbind(),
            run: wrap_pyfunction!(run, py)?.into_any().unbind(),
        })
    })
}

#[pyfunction]
fn claimed(cf: &Obj<'_>, job: &Obj<'_>, args: &Bound<'_, PyTuple>) -> PyResult<()> {
    let py = cf.py();
    if !cf
        .call_method0(intern!(py, "set_running_or_notify_cancel"))?
        .is_truthy()?
    {
        return Ok(());
    }
    // A worker reports even BaseException to its concurrent future.
    match job.call1(args) {
        Ok(value) => cf.call_method1(intern!(py, "set_result"), (value,))?,
        Err(error) => cf.call_method1(intern!(py, "set_exception"), (error.into_value(py),))?,
    };
    Ok(())
}

#[pyfunction(signature = (r#loop, pool, r#fn, *args))]
pub(super) fn dispatch<'py>(
    r#loop: &Obj<'py>,
    pool: &Obj<'py>,
    r#fn: &Obj<'py>,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let py = r#loop.py();
    if r#loop.call_method0(intern!(py, "is_closed"))?.is_truthy()? {
        return Err(PyRuntimeError::new_err("Event loop is closed"));
    }
    let cb = helpers(py)?;
    let cf = cb.futures.bind(py).call_method0(intern!(py, "Future"))?;
    let work = cb
        .partial
        .bind(py)
        .call1((cb.claimed.bind(py), &cf, r#fn, args))?;
    if let Err(error) = pool.call_method1(intern!(py, "submit"), (work,)) {
        // submit can raise *after* queuing work. Only a successful cancel
        // guarantees the caller can safely give up the slot.
        if cf.call_method0(intern!(py, "cancel"))?.is_truthy()? {
            return Err(error);
        }
    }
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "loop"), r#loop)?;
    cb.asyncio
        .bind(py)
        .call_method(intern!(py, "wrap_future"), (cf,), Some(&kw))
}

fn submit<'py>(
    api: &Bound<'py, PyModule>,
    r#loop: &Obj<'py>,
    pool: &Obj<'py>,
    r#fn: &Obj<'py>,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    match own!(api, DISPATCH, "dispatch") {
        None => dispatch(r#loop, pool, r#fn, args),
        Some(f) => {
            let mut all = vec![r#loop.clone(), pool.clone(), r#fn.clone()];
            all.extend(args.iter());
            f.call1(PyTuple::new(api.py(), all)?)
        }
    }
}

#[pyfunction(pass_module, signature = (s, ck, kind, r#loop, pool, r#fn, *args))]
pub(super) fn start<'py>(
    api: &Bound<'py, PyModule>,
    s: &Obj<'py>,
    ck: &Obj<'py>,
    kind: &Obj<'py>,
    r#loop: &Obj<'py>,
    pool: &Obj<'py>,
    r#fn: &Obj<'py>,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let lease = match own!(api, ADMIT, "admit") {
        Some(f) => f.call1((s, ck, kind))?,
        None => super::admit(api, s, ck, kind)?,
    };
    if lease.is_none() {
        return Ok(lease);
    }
    let fut = match submit(api, r#loop, pool, r#fn, args) {
        Ok(fut) => fut,
        Err(error) => {
            match own!(api, RELEASE, "release") {
                Some(f) => f.call1((s, &lease)).map(|_| ())?,
                None => super::release(api, s, &lease).map(|_| ())?,
            }
            return Err(error);
        }
    };
    match own!(api, BIND, "bind") {
        Some(f) => f.call1((s, &lease, &fut)).map(|_| ())?,
        None => super::bind(s, &lease, &fut)?,
    }
    Ok(lease)
}

// A prebuild may have no remaining consumer.
#[pyfunction]
fn consume<'py>(f: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = f.py();
    let cancelled = f.call_method0(intern!(py, "cancelled"))?;
    if cancelled.is_truthy()? {
        Ok(cancelled)
    } else {
        f.call_method0(intern!(py, "exception"))
    }
}

#[pyfunction]
fn copy(out: &Obj<'_>, f: &Obj<'_>) -> PyResult<()> {
    let py = out.py();
    if out.call_method0(intern!(py, "done"))?.is_truthy()? {
        if !f.call_method0(intern!(py, "cancelled"))?.is_truthy()? {
            f.call_method0(intern!(py, "exception"))?;
        }
    } else if f.call_method0(intern!(py, "cancelled"))?.is_truthy()? {
        out.call_method0(intern!(py, "cancel"))?;
    } else if !f.call_method0(intern!(py, "exception"))?.is_none() {
        // Retain both reads. Future subclasses can observe their order.
        let error = f.call_method0(intern!(py, "exception"))?;
        out.call_method1(intern!(py, "set_exception"), (error,))?;
    } else {
        let value = f.call_method0(intern!(py, "result"))?;
        out.call_method1(intern!(py, "set_result"), (value,))?;
    }
    Ok(())
}

#[pyfunction]
fn run(out: &Obj<'_>, again: &Obj<'_>, done: &Obj<'_>) -> PyResult<()> {
    let py = out.py();
    if out.call_method0(intern!(py, "done"))?.is_truthy()? {
        return Ok(());
    }
    match again.call0() {
        Ok(f) => f.call_method1(intern!(py, "add_done_callback"), (done,))?,
        Err(e) if e.is_instance_of::<PyException>(py) => {
            out.call_method1(intern!(py, "set_exception"), (e.into_value(py),))?
        }
        Err(e) => return Err(e),
    };
    Ok(())
}

#[pyfunction]
pub(super) fn after<'py>(s: &Obj<'py>, ck: &Obj<'py>, again: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = s.py();
    let cb = helpers(py)?;
    let out = cb
        .asyncio
        .bind(py)
        .call_method0(intern!(py, "get_running_loop"))?
        .call_method0(intern!(py, "create_future"))?;
    out.call_method1(intern!(py, "add_done_callback"), (cb.consume.bind(py),))?;
    let partial = cb.partial.bind(py);
    let done = partial.call1((cb.copy.bind(py), &out))?;
    let retry = partial.call1((cb.run.bind(py), &out, again, done))?;
    let waiters = s.getattr(intern!(py, "far_waiters"))?;
    let queue = match waiters.cast_exact::<PyDict>() {
        Ok(items) if super::plain(ck) => match items.get_item(ck)? {
            Some(queue) => queue,
            None => {
                let queue = PyList::empty(py).into_any();
                items.set_item(ck, &queue)?;
                queue
            }
        },
        _ => waiters.call_method1(intern!(py, "setdefault"), (ck, PyList::empty(py)))?,
    };
    match queue.cast_exact::<PyList>() {
        Ok(queue) => queue.append(retry)?,
        Err(_) => queue
            .call_method1(intern!(py, "append"), (retry,))
            .map(|_| ())?,
    }
    Ok(out)
}
