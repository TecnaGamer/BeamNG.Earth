//! Transitional adapters for the ordered JSON codec, arbitrary Python keys,
//! and the launcher's existing storage and window callbacks.
use earth_launcher::approvals::{self as core, History, Question, Save};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::path::PathBuf;

#[pyclass]
struct ApprovalLock(Option<std::fs::File>);

#[pymethods]
impl ApprovalLock {
    fn __enter__(&self) {}
    fn __exit__(
        &mut self,
        _ty: &Bound<'_, PyAny>,
        _value: &Bound<'_, PyAny>,
        _trace: &Bound<'_, PyAny>,
    ) {
        self.0.take();
    }
}

#[pyfunction]
fn approval_lock(py: Python<'_>, path: PathBuf) -> ApprovalLock {
    ApprovalLock(py.detach(move || core::lock(&path)))
}

type Dict<'py> = Bound<'py, PyDict>;
type Obj<'py> = Bound<'py, PyAny>;
type Records<'py> = (Dict<'py>, Dict<'py>);

fn dictionary<'py>(value: Option<Obj<'py>>) -> Option<Dict<'py>> {
    value?.cast_into::<PyDict>().ok()
}

#[pyfunction]
fn approval_read<'py>(
    py: Python<'py>,
    path: PathBuf,
    run: &Obj<'py>,
    unsaved: &Obj<'py>,
    loads: &Obj<'py>,
) -> PyResult<Records<'py>> {
    let value = match py.detach(move || core::read(&path)) {
        None => None,
        Some(text) => match loads.call1((text,)) {
            Ok(v) => dictionary(Some(v)),
            Err(e) if e.is_instance_of::<PyValueError>(py) => None,
            Err(e) => return Err(e),
        },
    };
    let doc = value.unwrap_or_else(|| PyDict::new(py));
    let allowed = dictionary(doc.get_item("allowed")?).unwrap_or_else(|| PyDict::new(py));
    if !unsaved.is_none() {
        return Ok((allowed, unsaved.cast::<PyDict>()?.clone()));
    }
    let out = PyDict::new(py);
    if let Some(refused) = dictionary(doc.get_item("refused")?) {
        if refused.call_method1("get", ("run",))?.eq(run)? {
            if let Some(items) = dictionary(refused.get_item("items")?) {
                for (k, v) in items.iter() {
                    if v.is_instance_of::<PyList>() {
                        out.set_item(k, v)?;
                    }
                }
            }
        }
    }
    Ok((allowed, out))
}

// PyO3's io::Error conversion only sets the message. Callers distinguish
// errno, the temporary path and the destination of a failed replacement.
fn file_error(e: core::FileError) -> PyErr {
    let Some(n) = e.cause.raw_os_error() else {
        return e.cause.into();
    };
    let text = e.cause.to_string();
    let message = text
        .strip_suffix(&format!(" (os error {n})"))
        .unwrap_or(&text)
        .to_owned();
    let winerror = cfg!(windows).then_some(n);
    PyOSError::new_err((
        n,
        message,
        e.path.into_os_string(),
        winerror,
        e.destination.map(PathBuf::into_os_string),
    ))
}

#[pyfunction]
fn approval_write<'py>(
    obj: &Obj<'py>,
    allowed: &Dict<'py>,
    items: &Dict<'py>,
    pid: u32,
    dumps: &Obj<'py>,
) -> PyResult<()> {
    let py = obj.py();
    let path = obj.getattr("path")?.extract::<PathBuf>()?;
    let doc = PyDict::new(py);
    doc.set_item("allowed", allowed)?;
    let refused = PyDict::new(py);
    refused.set_item("run", obj.getattr("run")?)?;
    refused.set_item("items", items)?;
    doc.set_item("refused", refused)?;
    let kw = PyDict::new(py);
    kw.set_item("indent", 2)?;
    let text = dumps.call((doc,), Some(&kw))?.extract::<String>()?;
    py.detach(move || core::publish(&path, pid, &text))
        .map_err(file_error)?;
    obj.setattr("_unsaved", py.None())
}

#[pyfunction]
fn approval_allowed<'py>(obj: &Obj<'py>, key: &Obj<'py>) -> PyResult<bool> {
    if !key.is_truthy()? {
        return Ok(false);
    }
    obj.call_method0("_read")?.get_item(0)?.contains(key)
}

#[pyfunction]
fn approval_allow<'py>(
    obj: &Obj<'py>,
    key: &Obj<'py>,
    since: &Obj<'py>,
    date: &Obj<'py>,
) -> PyResult<bool> {
    if !since.is_none() && !obj.call_method1("forgets", (key,))?.eq(since)? {
        return Ok(false);
    }
    let (allowed, items): Records = obj.call_method0("_read")?.extract()?;
    allowed.set_item(key, date.call1(("%Y-%m-%d",))?)?;
    items.call_method1("pop", (key, obj.py().None()))?;
    obj.call_method1("_write", (allowed, items))?;
    Ok(true)
}

#[pyfunction]
fn approval_forget<'py>(obj: &Obj<'py>, key: &Obj<'py>) -> PyResult<()> {
    // Invalidate an outstanding prompt even if reading or writing fails.
    let next = obj.call_method1("forgets", (key,))?.add(1)?;
    obj.getattr("_forgets")?.set_item(key, next)?;
    let path = obj.getattr("path")?.extract::<PathBuf>()?;
    obj.py()
        .detach(move || core::check_readable(&path).map_err(|e| core::FileError::at(&path, e)))
        .map_err(file_error)?;
    let (allowed, items): Records = obj.call_method0("_read")?.extract()?;
    if !allowed
        .call_method1("pop", (key, obj.py().None()))?
        .is_none()
    {
        obj.call_method1("_write", (allowed, items))?;
    }
    Ok(())
}

#[pyfunction]
fn approval_refuse<'py>(obj: &Obj<'py>, key: &Obj<'py>, answer: &Obj<'py>) -> PyResult<()> {
    let (allowed, items): Records = obj.call_method0("_read")?.extract()?;
    items
        .call_method1("setdefault", (key, PyList::empty(obj.py())))?
        .call_method1("append", (answer,))?;
    match obj.call_method1("_write", (allowed, &items)) {
        Ok(_) => Ok(()),
        Err(e) if e.is_instance_of::<PyOSError>(obj.py()) => obj.setattr("_unsaved", items),
        Err(e) => Err(e),
    }
}

struct Dialog<'a, 'py> {
    obj: &'a Obj<'py>,
    key: &'a Obj<'py>,
    text: &'a Obj<'py>,
    opening: &'a Obj<'py>,
    since: Obj<'py>,
}
impl Question for Dialog<'_, '_> {
    type Error = PyErr;
    fn allowed(&self) -> PyResult<bool> {
        self.obj.call_method1("allowed", (self.key,))?.is_truthy()
    }
    fn history(&self) -> PyResult<History> {
        let (allowed, items): Records = self.obj.call_method0("_snapshot")?.extract()?;
        let previous = items.get_item(self.key)?;
        let mut total = 0;
        for (_, value) in items.iter() {
            total += value.len()?;
        }
        Ok(History {
            allowed: allowed.contains(self.key)?,
            refused: match &previous {
                Some(list) => list.contains("no")?,
                None => false,
            },
            attempts: match previous {
                Some(list) => list.len()?,
                None => 0,
            },
            total,
        })
    }
    fn removed(&self) -> PyResult<bool> {
        Ok(!self
            .obj
            .call_method1("forgets", (self.key,))?
            .eq(&self.since)?)
    }
    fn prompt(&self) -> PyResult<String> {
        if self.opening.is_truthy()? {
            self.opening.call0()?;
        }
        self.obj
            .call_method1(
                "confirm",
                ("BeamNG.Earth", self.text, "Allow", "Don't allow"),
            )?
            .extract()
    }
    fn remember(&self) -> PyResult<Save> {
        match self.obj.call_method1("allow", (self.key, &self.since)) {
            Ok(v) => Ok(if v.is_truthy()? {
                Save::Saved
            } else {
                Save::Removed
            }),
            Err(e) if e.is_instance_of::<PyOSError>(self.obj.py()) => Ok(Save::Unsaved),
            Err(e) => Err(e),
        }
    }
    fn refuse(&self, answer: &str) -> PyResult<()> {
        self.obj.call_method1("_refuse", (self.key, answer))?;
        Ok(())
    }
}

#[pyfunction]
fn approval_ask<'py>(
    obj: &Obj<'py>,
    key: &Obj<'py>,
    text: &Obj<'py>,
    keep: &Obj<'py>,
    opening: &Obj<'py>,
    since: &Obj<'py>,
) -> PyResult<String> {
    let since = if since.is_none() {
        obj.call_method1("forgets", (key,))?
    } else {
        since.clone()
    };
    core::ask(
        &Dialog {
            obj,
            key,
            text,
            opening,
            since,
        },
        keep.is_truthy()?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_APPROVALS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(approval_lock, m)?)?;
    m.add_function(wrap_pyfunction!(approval_read, m)?)?;
    m.add_function(wrap_pyfunction!(approval_write, m)?)?;
    m.add_function(wrap_pyfunction!(approval_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(approval_allow, m)?)?;
    m.add_function(wrap_pyfunction!(approval_forget, m)?)?;
    m.add_function(wrap_pyfunction!(approval_refuse, m)?)?;
    m.add_function(wrap_pyfunction!(approval_ask, m)?)?;
    Ok(())
}
