//! CDN switch freshness, stale-if-error, and nonblocking pose checks.
//! Share the launcher's bounded switch reader and the fetcher's cancellation
//! and backoff protocols while those services still live in the host.
use pyo3::{
    exceptions::{PyException, PyOSError, PyValueError},
    intern,
    prelude::*,
    types::{PyCFunction, PyDict, PyTuple},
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

fn refresh<'py>(
    cx: &Bound<'py, PyModule>,
    fetcher: &Obj<'py>,
    path: &Obj<'py>,
    backoff: &Obj<'py>,
    have_copy: bool,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let stale = cx
        .getattr("netfetch")?
        .call_method1("stale_ok", (have_copy,))?;
    let doc = with_lock(cx, stale, || {
        let host = cx.clone().unbind();
        let client = fetcher.clone().unbind();
        let get = PyCFunction::new_closure(
            py,
            Some(c"get"),
            None,
            move |args: &Bound<'_, PyTuple>,
                  _: Option<&Bound<'_, PyDict>>|
                  -> PyResult<Py<PyAny>> {
                let py = args.py();
                let get = client.bind(py).getattr("get")?;
                let options = PyDict::new(py);
                options.set_item("kind", "demand")?;
                options.set_item(
                    "max_bytes",
                    host.bind(py)
                        .getattr("overturepick")?
                        .getattr("SWITCH_MAX_BYTES")?,
                )?;
                Ok(get
                    .call((args.get_item(0)?,), Some(&options))?
                    .getattr("body")?
                    .unbind())
            },
        )?;
        cx.getattr("overturepick")?
            .call_method1("get_switch", (get,))
    })?;
    let pick = cx.getattr("overturepick")?;
    if doc.is_none() {
        let limit = pick.getattr("SWITCH_MAX_BYTES")?.str()?;
        return Err(PyValueError::new_err(format!(
            "not an object of at most {limit} bytes"
        )));
    }
    pick.call_method1("keep_switch", (path, &doc))?;
    backoff.call_method0("ok")?;
    Ok(doc)
}

#[pyfunction]
pub(super) fn tp_switch<'py>(
    cx: &Bound<'py, PyModule>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let path = switch_path(cx, cache_dir)?;
    let pick = cx.getattr(intern!(py, "overturepick"))?;
    if let Some(elapsed) = age(cx, &path)? {
        if elapsed.lt(cx.getattr(intern!(py, "SWITCH_TTL_S"))?)? {
            let doc = pick.call_method1(intern!(py, "read_switch_file"), (&path,))?;
            if !doc.is_none() {
                return Ok(doc);
            }
        }
    }
    // Read again after an invalid fresh copy; another process may replace the file.
    let old = pick.call_method1("read_switch_file", (&path,))?;
    let net = cx.getattr("netfetch")?;
    let lock = cx.getattr("_refresh")?.get_item("lock")?;
    with_lock(cx, net.call_method1("request_lock", (lock,))?, || {
        let backoff = cx.getattr("_refresh")?.get_item("backoff")?;
        if !old.is_none() {
            let now = cx.getattr("time")?.call_method0("monotonic")?;
            if !backoff.call_method1("due", (now,))?.is_truthy()? {
                return Ok(old);
            }
        }
        match refresh(cx, fetcher, &path, &backoff, !old.is_none()) {
            Ok(doc) => Ok(doc),
            Err(e) if e.is_instance(py, &net.getattr("RequestCancelled")?) => Err(e),
            Err(e) if e.is_instance_of::<PyException>(py) => {
                let error = e.value(py);
                let handle = cx.getattr("_tp_switch_except")?;
                let log = cx.getattr("log")?;
                if !old.is_none() {
                    let now = handle.call1((error, cx.getattr("time")?.getattr("monotonic")?))?;
                    handle.call1((
                        error,
                        net.getattr("refresh_failed")?,
                        log,
                        backoff,
                        now,
                        "cdn: the switch file",
                        error,
                    ))?;
                    Ok(old)
                } else {
                    handle.call1((
                        error,
                        log.getattr("info")?,
                        "cdn: no switch file (%s: %s): off",
                        error.get_type().name()?,
                        error,
                    ))?;
                    Ok(PyDict::new(py).into_any())
                }
            }
            Err(e) => Err(e),
        }
    })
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

#[pyfunction]
pub(super) fn tp_refresh_clouds<'py>(
    cx: &Bound<'py, PyModule>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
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
        let host = cx.clone().unbind();
        let client = fetcher.clone().unbind();
        let dir = cache_dir.clone().unbind();
        let run = PyCFunction::new_closure(
            py,
            Some(c"run"),
            None,
            move |args: &Bound<'_, PyTuple>, _: Option<&Bound<'_, PyDict>>| -> PyResult<()> {
                let py = args.py();
                let host = host.bind(py);
                if let Err(e) = host.call_method1("switch", (client.bind(py), dir.bind(py))) {
                    if !e.is_instance_of::<PyException>(py) {
                        return Err(e);
                    }
                    let error = e.value(py);
                    host.call_method1(
                        "_tp_switch_except",
                        (
                            error,
                            host.getattr("log")?.getattr("info")?,
                            "cdn: the cloud switch's refresh: %s: %s",
                            error.get_type().name()?,
                            error,
                        ),
                    )?;
                }
                Ok(())
            },
        )?;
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
