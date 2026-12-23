//! Capped bake pack downloads through the server's admitted HTTPS sessions.
//! The host owns request policy, certificate selection, streams and JSON.
use pyo3::{
    exceptions::{PyOSError, PyUnboundLocalError, PyValueError},
    intern,
    prelude::*,
    types::PyDict,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn open<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    match cx.dict().get_item(intern!(py, "open"))? {
        Some(f) => Ok(f),
        None => py
            .import(intern!(py, "builtins"))?
            .getattr(intern!(py, "open")),
    }
}

// Exit a manager even when a later manager cannot be entered. The session
// classifies failures and releases admission slots in the exit callback.
fn managed<'py, T>(
    cx: &Ctx<'py>,
    owner: Obj<'py>,
    body: impl FnOnce(&Obj<'py>) -> PyResult<T>,
) -> PyResult<Option<T>> {
    let py = cx.py();
    let exit = owner.getattr(intern!(py, "__exit__"))?;
    let resource = owner.call_method0(intern!(py, "__enter__"))?;
    match body(&resource) {
        Ok(v) => {
            exit.call1((py.None(), py.None(), py.None()))?;
            Ok(Some(v))
        }
        Err(e) => {
            if cx
                .call_method1(intern!(py, "_bp_exit_error"), (exit, e.value(py)))?
                .is_truthy()?
            {
                Ok(None)
            } else {
                Err(e)
            }
        }
    }
}

#[pyfunction]
pub(super) fn bp_get<'py>(
    cx: &Ctx<'py>,
    net: &Obj<'py>,
    url: &Obj<'py>,
    path: &Obj<'py>,
    cap: &Obj<'py>,
) -> PyResult<()> {
    let py = cx.py();
    let http = py.import(intern!(py, "urllib.request"))?;
    let netfetch = py.import(intern!(py, "netfetch"))?;
    let tmp = path.add(".part")?;
    let kind = PyDict::new(py);
    kind.set_item(intern!(py, "kind"), intern!(py, "demand"))?;
    let session = net.call_method(intern!(py, "session"), (url,), Some(&kind))?;
    managed(cx, session, |s| {
        let init = PyDict::new(py);
        init.set_item(intern!(py, "headers"), s.getattr(intern!(py, "headers"))?)?;
        let req = http.call_method(intern!(py, "Request"), (url,), Some(&init))?;
        let opts = PyDict::new(py);
        opts.set_item(intern!(py, "timeout"), 60)?;
        opts.set_item(
            intern!(py, "context"),
            netfetch.call_method0(intern!(py, "windows_ssl_context"))?,
        )?;
        let response = http.call_method(intern!(py, "urlopen"), (req,), Some(&opts))?;
        managed(cx, response, |resp| {
            let file = open(cx)?.call1((&tmp, intern!(py, "wb")))?;
            managed(cx, file, |out| {
                s.setattr(intern!(py, "status"), resp.getattr(intern!(py, "status"))?)?;
                // Compare the inclusive limit before each write. Never collect a
                // whole region in memory or count an incomplete body as success.
                // The host accepts arbitrary-size counters and caps.
                let mut n = 0_u8.into_pyobject(py)?.into_any();
                loop {
                    let chunk = resp.call_method1(intern!(py, "read"), (1 << 20,))?;
                    if !chunk.is_truthy()? {
                        break;
                    }
                    n = n.add(chunk.len()?)?;
                    if n.gt(cap)? {
                        let text = intern!(py, "{}: over {} bytes")
                            .call_method1(intern!(py, "format"), (url, cap))?;
                        return Err(PyOSError::new_err(text.unbind()));
                    }
                    out.call_method1(intern!(py, "write"), (chunk,))?;
                }
                s.setattr(intern!(py, "nbytes"), n)
            })?;
            Ok(())
        })?;
        Ok(())
    })?;
    cx.getattr(intern!(py, "os"))?
        .call_method1(intern!(py, "replace"), (tmp, path))?;
    Ok(())
}

#[pyfunction]
pub(super) fn bp_read_index<'py>(cx: &Ctx<'py>, ip: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    let read = || {
        let opts = PyDict::new(py);
        opts.set_item(intern!(py, "encoding"), intern!(py, "utf-8"))?;
        let owner = open(cx)?.call((ip,), Some(&opts))?;
        let value = managed(cx, owner, |file| {
            cx.getattr(intern!(py, "json"))?
                .call_method1(intern!(py, "load"), (file,))
        })?
        .ok_or_else(|| {
            PyUnboundLocalError::new_err(
                "cannot access local variable 'got' where it is not associated with a value",
            )
        })?;
        Ok(value.is_instance_of::<PyDict>().then_some(value))
    };
    let result: PyResult<_> = read();
    match result {
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(None)
        }
        other => other,
    }
}
