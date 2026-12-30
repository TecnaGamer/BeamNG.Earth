//! Baked plan lookup. A stamp includes size and modification time as well as
//! the name. Stat the directory outside the lock; publish only a complete list.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyInt, PyList, PyString, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

/// Only matching archive names participate in a directory stamp. Use
/// Python string semantics for names containing filesystem surrogate escapes.
#[pyfunction]
pub(super) fn bp_names<'py>(
    entries: &Bound<'py, PyList>,
    suffix: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = entries.py();
    let names = PyList::empty(py);
    for name in entries.iter() {
        if name
            .call_method1(intern!(py, "endswith"), (suffix,))?
            .is_truthy()?
        {
            names.append(name)?;
        }
    }
    names.sort()?;
    Ok(names)
}

#[pyfunction]
pub(super) fn bp_eligible(has_cache: bool, endpoint_session: bool) -> bool {
    has_cache && !endpoint_session
}

fn pair<'py>(row: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if let Ok(t) = row.cast_exact::<PyTuple>() {
        if t.len() == 2 {
            return t.extract();
        }
    }
    let mut it = match row.try_iter() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(row.py())
                && !row.get_type().hasattr("__iter__")?
                && !row.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                row.get_type().name()?
            )));
        }
        other => other?,
    };
    let mut next = |n| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 2, got {n})"))
        })
    };
    let result = (next(0)?, next(1)?);
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn bp_matches<'py>(cx: &Ctx<'py>, pack: &Obj<'py>, expect: &Obj<'py>) -> PyResult<bool> {
    let py = cx.py();
    let meta = pack.getattr(intern!(py, "meta"))?;
    let plain = meta.cast_exact::<PyDict>().ok();
    for row in expect.call_method0(intern!(py, "items"))?.try_iter()? {
        let (key, want) = pair(&row?)?;
        let value = match plain {
            Some(d) => d.get_item(key)?.unwrap_or_else(|| py.None().into_bound(py)),
            None => meta.call_method1(intern!(py, "get"), (key,))?,
        };
        if !value.eq(want)? {
            return Ok(false);
        }
    }
    Ok(true)
}

// Built-in integer triples need no conversions through Python int. All other
// inputs must keep the order of __format__, indexing and int conversion.
fn key(signature: &Obj<'_>, cell: &Obj<'_>) -> Option<String> {
    let sig = signature.cast_exact::<PyString>().ok()?.to_str().ok()?;
    let tuple = cell.cast_exact::<PyTuple>().ok()?;
    let part = |i| {
        tuple
            .get_item(i)
            .ok()?
            .cast_exact::<PyInt>()
            .ok()?
            .extract::<i64>()
            .ok()
    };
    Some(format!(
        "plans/{sig}/{}_{}_{}",
        part(0)?,
        part(1)?,
        part(2)?
    ))
}

#[pyfunction]
pub(super) fn bp_plans_key<'py>(
    cx: &Ctx<'py>,
    signature: &Obj<'py>,
    cell: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let Some(s) = key(signature, cell) {
        return Ok(PyString::new(py, &s).into_any());
    }
    let prefix = intern!(py, "plans/{}/").call_method1(intern!(py, "format"), (signature,))?;
    let part = |i| py.get_type::<PyInt>().call1((cell.get_item(i)?,))?.str();
    intern!(py, "{}{}_{}_{}").call_method1(
        intern!(py, "format"),
        (prefix, part(0)?, part(1)?, part(2)?),
    )
}

#[pyfunction]
pub(super) fn bp_facts_key<'py>(
    cx: &Ctx<'py>,
    kind: &Obj<'py>,
    extra: &Obj<'py>,
    cell: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    // Keep custom formatters before the encoder. A normal string kind can
    // be combined with the JSON and cell in a single formatting operation.
    let prefix = if kind.is_exact_instance_of::<PyString>() {
        None
    } else {
        Some(intern!(py, "facts/{}/").call_method1(intern!(py, "format"), (kind,))?)
    };
    let json = cx
        .getattr(intern!(py, "json"))?
        .call_method1(intern!(py, "dumps"), (extra,))?;
    if let Some(prefix) = prefix {
        return intern!(py, "{}{}/{}").call_method1(intern!(py, "format"), (prefix, json, cell));
    }
    intern!(py, "facts/{}/{}/{}").call_method1(intern!(py, "format"), (kind, json, cell))
}
