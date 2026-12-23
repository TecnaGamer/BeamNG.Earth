//! Baked plan lookup. A stamp includes size and modification time as well as
//! the name. Stat the directory outside the lock; publish only a complete list.
use pyo3::{
    exceptions::{PyOSError, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyInt, PyList, PyString, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn stamp<'py>(
    cx: &Ctx<'py>,
    os: &Obj<'py>,
    paths: &Obj<'py>,
    dir: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = cx.py();
    let suffix = cx.getattr(intern!(py, "SUFFIX"))?;
    let names = PyList::empty(py);
    for entry in os
        .call_method1(intern!(py, "listdir"), (dir,))?
        .try_iter()?
    {
        let name = entry?;
        if name
            .call_method1(intern!(py, "endswith"), (&suffix,))?
            .is_truthy()?
        {
            names.append(name)?;
        }
    }
    names.sort()?;
    let mut fields = Vec::with_capacity(names.len());
    for name in names.iter() {
        let file = || paths.call_method1(intern!(py, "join"), (dir, &name));
        let size = paths.call_method1(intern!(py, "getsize"), (file()?,))?;
        let modified = paths.call_method1(intern!(py, "getmtime"), (file()?,))?;
        fields.push((name, size, modified));
    }
    PyTuple::new(py, fields)
}

fn listed<'py>(
    cx: &Ctx<'py>,
    cache: &Obj<'py>,
    paths: &Obj<'py>,
    dir: &Obj<'py>,
    stamp: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let seen = cx.getattr(intern!(py, "_seen"))?;
    let packs = cx.getattr(intern!(py, "_packs"))?;
    let out = PyList::empty(py);
    if seen.call_method1(intern!(py, "get"), (cache,))?.eq(stamp)? {
        return packs.call_method1(intern!(py, "get"), (cache, out));
    }
    for row in stamp.iter() {
        let name = row.get_item(0)?;
        let load = || {
            cx.call_method1(
                intern!(py, "Pack"),
                (paths.call_method1(intern!(py, "join"), (dir, &name))?,),
            )
        };
        match load() {
            Ok(pack) => out.append(pack)?,
            Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
                // Logging handlers may inspect the active exception.
                let warn = cx
                    .getattr(intern!(py, "log"))?
                    .getattr(intern!(py, "warning"))?;
                cx.call_method1(
                    intern!(py, "_bp_except"),
                    (e.value(py), warn, "bake pack %s: %s", name, e.value(py)),
                )?;
            }
            Err(e) => return Err(e),
        }
    }
    packs.set_item(cache, &out)?;
    seen.set_item(cache, stamp)?;
    if !out.is_empty() {
        let info = cx
            .getattr(intern!(py, "log"))?
            .getattr(intern!(py, "info"))?;
        let labels = PyList::empty(py);
        for p in out.iter() {
            let file =
                paths.call_method1(intern!(py, "basename"), (p.getattr(intern!(py, "path"))?,))?;
            let count = p.getattr(intern!(py, "items"))?.len()?;
            labels.append(
                intern!(py, "{} ({} items)").call_method1(intern!(py, "format"), (file, count))?,
            )?;
        }
        info.call1((
            "bake packs: %s",
            intern!(py, ", ").call_method1(intern!(py, "join"), (labels,))?,
        ))?;
    }
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn bp_packs<'py>(cx: &Ctx<'py>, cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let os = cx.getattr(intern!(py, "os"))?;
    let paths = os.getattr(intern!(py, "path"))?;
    let dir = paths.call_method1(
        intern!(py, "join"),
        (cache, cx.getattr(intern!(py, "SUBDIR"))?),
    )?;
    let snapshot = match stamp(cx, &os, &paths, &dir) {
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(PyList::empty(py).into_any()),
        other => other?,
    };
    let lock = cx.getattr(intern!(py, "_lock"))?;
    let exit = lock.getattr(intern!(py, "__exit__"))?;
    lock.call_method0(intern!(py, "__enter__"))?;
    match listed(cx, cache, &paths, &dir, &snapshot) {
        Ok(packs) => {
            exit.call1((py.None(), py.None(), py.None()))?;
            Ok(packs)
        }
        Err(e) => {
            if cx
                .call_method1(intern!(py, "_bp_exit_error"), (exit, e.value(py)))?
                .is_truthy()?
            {
                Ok(py.None().into_bound(py))
            } else {
                Err(e)
            }
        }
    }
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

#[pyfunction]
pub(super) fn bp_find<'py>(
    cx: &Ctx<'py>,
    cache: &Obj<'py>,
    key: &Obj<'py>,
    expect: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    let revisit = py.import(intern!(py, "revisit"))?;
    if !cache.is_truthy()?
        || revisit
            .call_method0(intern!(py, "endpoint_session"))?
            .is_truthy()?
    {
        return Ok(None);
    }
    for item in cx
        .call_method1(intern!(py, "packs"), (cache,))?
        .try_iter()?
    {
        let pack = item?;
        if pack.getattr(intern!(py, "items"))?.contains(key)?
            && cx
                .call_method1(intern!(py, "_matches"), (&pack, expect))?
                .is_truthy()?
        {
            let value = pack.call_method1(intern!(py, "get"), (key,))?;
            if !value.is_none() {
                return Ok(Some(value));
            }
        }
    }
    Ok(None)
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
