//! The packs' index file as downloaded (bakepack._get). The host owns streams and JSON.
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

// The host's __exit__ sees the active exception and may suppress it.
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
