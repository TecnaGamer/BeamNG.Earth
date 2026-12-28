//! CDN switch freshness, stale-if-error, and nonblocking pose checks.
//! Share the launcher's bounded switch reader and the fetcher's cancellation
//! and backoff protocols while those services still live in the host.
//! The request itself is cdn.py's: a daemon thread waiting for the network with
//! Rust frames below it delays the interpreter's exit and can crash it.
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    intern,
    prelude::*,
    types::PyDict,
};

type Obj<'py> = Bound<'py, PyAny>;

fn with_lock<'py>(
    cx: &Bound<'py, PyModule>,
    manager: Obj<'py>,
    body: impl FnOnce() -> PyResult<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let exit = manager.getattr(intern!(py, "__exit__"))?;
    manager.call_method0(intern!(py, "__enter__"))?;
    match body() {
        Ok(value) => {
            exit.call1((py.None(), py.None(), py.None()))?;
            Ok(value)
        }
        Err(e) => {
            let error = e.value(py);
            let suppressed = cx.call_method1(
                "_tp_switch_except",
                (error, exit, error.get_type(), error, e.traceback(py)),
            )?;
            if suppressed.is_truthy()? {
                Ok(py.None().into_bound(py))
            } else {
                Err(e)
            }
        }
    }
}

fn switch_path<'py>(cx: &Bound<'py, PyModule>, cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    cx.getattr(intern!(py, "os"))?
        .getattr(intern!(py, "path"))?
        .call_method1(intern!(py, "join"), (cache, "cdn", "cdn.json"))
}

fn age<'py>(cx: &Bound<'py, PyModule>, path: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    let result = (|| {
        let now = cx
            .getattr(intern!(py, "time"))?
            .call_method0(intern!(py, "time"))?;
        let mtime = cx
            .getattr(intern!(py, "os"))?
            .getattr(intern!(py, "path"))?
            .call_method1(intern!(py, "getmtime"), (path,))?;
        now.sub(mtime)
    })();
    match result {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(None),
        other => other.map(Some),
    }
}

/// The switch file's path, its document when the copy on disk is fresh, else the copy at any age.
#[pyfunction]
pub(super) fn tp_switch_copy<'py>(
    cx: &Bound<'py, PyModule>,
    cache_dir: &Obj<'py>,
) -> PyResult<(Obj<'py>, Option<Obj<'py>>, Option<Obj<'py>>)> {
    let py = cx.py();
    let path = switch_path(cx, cache_dir)?;
    let read = || -> PyResult<Option<Obj<'py>>> {
        let doc = cx
            .getattr(intern!(py, "overturepick"))?
            .call_method1(intern!(py, "read_switch_file"), (&path,))?;
        Ok((!doc.is_none()).then_some(doc))
    };
    if let Some(elapsed) = age(cx, &path)? {
        if elapsed.lt(cx.getattr(intern!(py, "SWITCH_TTL_S"))?)? {
            if let Some(doc) = read()? {
                return Ok((path, Some(doc), None));
            }
        }
    }
    // Read again after an invalid fresh copy; another process may replace the file.
    let old = read()?;
    Ok((path, None, old))
}

/// Is the net asked (under the refresh lock)? Always without a copy, else once the backoff is over.
#[pyfunction]
pub(super) fn tp_switch_due(cx: &Bound<'_, PyModule>, have_copy: bool) -> PyResult<bool> {
    if !have_copy {
        return Ok(true);
    }
    let backoff = cx.getattr("_refresh")?.get_item("backoff")?;
    let now = cx.getattr("time")?.call_method0("monotonic")?;
    backoff.call_method1("due", (now,))?.is_truthy()
}

/// Keep the document the net answered with; None (not an object, too large) is an error like a failed request.
#[pyfunction]
pub(super) fn tp_switch_keep<'py>(
    cx: &Bound<'py, PyModule>,
    path: &Obj<'py>,
    doc: Obj<'py>,
) -> PyResult<Obj<'py>> {
    let pick = cx.getattr("overturepick")?;
    if doc.is_none() {
        let limit = pick.getattr("SWITCH_MAX_BYTES")?.str()?;
        return Err(PyValueError::new_err(format!(
            "not an object of at most {limit} bytes"
        )));
    }
    pick.call_method1("keep_switch", (path, &doc))?;
    cx.getattr("_refresh")?
        .get_item("backoff")?
        .call_method0("ok")?;
    Ok(doc)
}

/// The switch after a failed request (called in Python's except block, so the log sees the active
/// exception): the copy on disk and a backoff, else everything off.
#[pyfunction]
pub(super) fn tp_switch_failed<'py>(
    cx: &Bound<'py, PyModule>,
    old: Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let log = cx.getattr("log")?;
    if !old.is_none() {
        let backoff = cx.getattr("_refresh")?.get_item("backoff")?;
        let now = cx.getattr("time")?.call_method0("monotonic")?;
        cx.getattr("netfetch")?.call_method1(
            "refresh_failed",
            (log, backoff, now, "cdn: the switch file", error),
        )?;
        return Ok(old);
    }
    log.call_method1(
        "info",
        (
            "cdn: no switch file (%s: %s): off",
            error.get_type().name()?,
            error,
        ),
    )?;
    Ok(PyDict::new(py).into_any())
}

#[pyfunction]
pub(super) fn tp_clouds_on<'py>(
    cx: &Bound<'py, PyModule>,
    cache_dir: &Obj<'py>,
    fetcher: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if !cache_dir.is_truthy()? {
        return Ok(false.into_pyobject(py)?.to_owned().into_any());
    }
    let path = switch_path(cx, cache_dir)?;
    let stale = match age(cx, &path)? {
        Some(elapsed) => elapsed.ge(cx.getattr(intern!(py, "SWITCH_TTL_S"))?)?,
        None => true,
    };
    if stale && !fetcher.is_none() {
        cx.call_method1(intern!(py, "_refresh_clouds"), (fetcher, cache_dir))?;
    }
    let pick = cx.getattr(intern!(py, "overturepick"))?;
    let doc = pick.call_method1(intern!(py, "read_switch_file"), (path,))?;
    pick.call_method1(intern!(py, "radar_clouds"), (doc,))
}

/// Start the refresh `run` (Python's: it waits for the network) in a daemon thread, one at a time.
#[pyfunction]
pub(super) fn tp_refresh_clouds<'py>(
    cx: &Bound<'py, PyModule>,
    run: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let state = cx.getattr("_clouds")?;
    with_lock(cx, state.get_item("lock")?, || {
        let thread = state.get_item("thread")?;
        let now = cx.getattr("time")?.call_method0("monotonic")?;
        if (!thread.is_none() && thread.call_method0("is_alive")?.is_truthy()?)
            || now.lt(state.get_item("next")?)?
        {
            return Ok(py.None().into_bound(py));
        }
        state.set_item("next", now.add(cx.getattr("CLOUDS_RETRY_S")?)?)?;
        let options = PyDict::new(py);
        options.set_item("target", run)?;
        options.set_item("name", "cdn-clouds-switch")?;
        options.set_item("daemon", true)?;
        let new = cx
            .getattr("threading")?
            .call_method("Thread", (), Some(&options))?;
        state.set_item("thread", &new)?;
        new.call_method0("start")?;
        Ok(new)
    })
}
