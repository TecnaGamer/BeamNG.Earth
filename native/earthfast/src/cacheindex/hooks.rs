//! Cache keys and last-use accounting for download producers.
//! Keep dynamically supplied paths, callbacks, dictionaries and the profiled
//! read in their original host. No file I/O is performed under the cache lock.
use pyo3::{exceptions::PyOSError, intern, prelude::*, types::*, IntoPyObjectExt};
use std::borrow::Cow;
type Obj<'py> = Bound<'py, PyAny>;

fn tracked(ctx: &Obj<'_>, top: &Obj<'_>) -> PyResult<bool> {
    let py = ctx.py();
    Ok(ctx.getattr(intern!(py, "MANAGED"))?.contains(top)?
        || ctx.getattr(intern!(py, "KEPT"))?.contains(top)?
        || ctx.getattr(intern!(py, "MIRRORED"))?.contains(top)?)
}

#[pyfunction]
fn ci_key<'py>(ctx: &Obj<'py>, cache: &Obj<'py>, path: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = ctx.py();
    let prefix = cache.getattr(intern!(py, "_prefix"))?;
    // The walk and producer calls usually supply an exact absolute str.
    // Split the borrowed suffix without creating a list or a second path.
    // Keep the real OS path implementation for relative paths and retain
    // Python's string operations for filesystem surrogates and subclasses.
    if let (Ok(file), Ok(start)) = (
        path.cast_exact::<PyString>(),
        prefix.cast_exact::<PyString>(),
    ) {
        if let (Ok(file), Ok(start)) = (file.to_str(), start.to_str()) {
            if let Some(key) = file.strip_prefix(start) {
                let sep = ctx
                    .getattr(intern!(py, "os"))?
                    .getattr(intern!(py, "sep"))?;
                let normalized = match sep
                    .cast_exact::<PyString>()
                    .ok()
                    .and_then(|s| s.to_str().ok())
                {
                    Some("/") => Some(Cow::Borrowed(key)),
                    Some("\\") => Some(if key.contains('\\') {
                        Cow::Owned(key.replace('\\', "/"))
                    } else {
                        Cow::Borrowed(key)
                    }),
                    _ => None,
                };
                if let Some(key) = normalized {
                    let top = key.split_once('/').map_or(key.as_ref(), |(name, _)| name);
                    if !tracked(ctx, PyString::new(py, top).as_any())?
                        || key.ends_with(".tmp")
                        || key.ends_with(".tmp.npz")
                    {
                        return Ok(None);
                    }
                    return Ok(Some(PyString::new(py, &key).into_any()));
                }
            }
        }
    }
    let starts = intern!(py, "startswith");
    let absolute;
    let path = if path.call_method1(starts, (prefix,))?.is_truthy()? {
        path
    } else {
        absolute = ctx
            .getattr("os")?
            .getattr("path")?
            .call_method1("abspath", (path,))?;
        if !absolute
            .call_method1(starts, (cache.getattr("_prefix")?,))?
            .is_truthy()?
        {
            return Ok(None);
        }
        &absolute
    };
    let offset = cache.getattr("_prefix")?.len()?;
    let mut key = path.get_item(py.get_type::<PySlice>().call1((offset, py.None()))?)?;
    let sep = ctx.getattr("os")?.getattr("sep")?;
    if sep.ne("/")? {
        key = key.call_method1("replace", (sep, "/"))?;
    }
    let top = key.call_method1("split", ("/", 1))?.get_item(0)?;
    if !tracked(ctx, &top)?
        || key
            .call_method1("endswith", ((".tmp", ".tmp.npz"),))?
            .is_truthy()?
    {
        return Ok(None);
    }
    Ok(Some(key))
}

#[pyfunction]
fn ci_path<'py>(ctx: &Obj<'py>, cache: &Obj<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cache.py();
    let join = ctx
        .getattr(intern!(py, "os"))?
        .getattr(intern!(py, "path"))?
        .getattr(intern!(py, "join"))?;
    let root = cache.getattr(intern!(py, "root"))?;
    let parts = key.call_method1(intern!(py, "split"), (intern!(py, "/"),))?;
    // Preserve os.path.join's behavior on Windows drive and share components.
    // str.split makes a fresh list. Reuse it for *args without copying
    // every component into a second list. Keep subclass results untouched.
    if key.is_exact_instance_of::<PyString>() {
        let args = parts.cast::<PyList>()?;
        args.insert(0, root)?;
        return join.call1(args.to_tuple());
    }
    let args = PyList::new(py, [root])?;
    args.call_method1(intern!(py, "extend"), (parts,))?;
    join.call1(args.to_tuple())
}

fn locked(cache: &Obj<'_>, op: impl FnOnce() -> PyResult<()>) -> PyResult<()> {
    let py = cache.py();
    let lock = cache.getattr(intern!(py, "_lock"))?;
    lock.call_method0(intern!(py, "__enter__"))?;
    let exit = intern!(py, "__exit__");
    match op() {
        Ok(()) => {
            lock.call_method1(exit, (py.None(), py.None(), py.None()))?;
            Ok(())
        }
        Err(e) => match lock.call_method1(exit, (e.get_type(py), e.value(py), e.traceback(py))) {
            Ok(value) if value.is_truthy()? => Ok(()),
            Ok(_) => Err(e),
            Err(err) => {
                err.set_context(py, Some(e));
                Err(err)
            }
        },
    }
}

// Actual byte counters are arbitrary-size Python integers. Other numeric
// objects need in-place arithmetic, including its original type errors.
fn change_total<'py>(
    cache: &Obj<'py>,
    total: &Obj<'py>,
    delta: &Obj<'py>,
    remove: bool,
) -> PyResult<()> {
    let py = cache.py();
    let result = if total.is_exact_instance_of::<PyInt>() && delta.is_exact_instance_of::<PyInt>() {
        if remove {
            total.sub(delta)?
        } else {
            total.add(delta)?
        }
    } else {
        py.import("operator")?
            .call_method1(if remove { "isub" } else { "iadd" }, (total, delta))?
    };
    cache.setattr(intern!(py, "_used"), result)
}

fn notify(cache: &Obj<'_>, key: &Obj<'_>, added: bool) -> PyResult<()> {
    let attr = intern!(cache.py(), "on_change");
    if !cache.getattr(attr)?.is_none() {
        cache.call_method1(attr, (key, added))?;
    }
    Ok(())
}

fn known_bytes<'py>(entry: &Obj<'py>) -> PyResult<Obj<'py>> {
    let old = entry.get_item(0)?;
    if old.is_truthy()? {
        Ok(old)
    } else {
        0.into_bound_py_any(entry.py())
    }
}

#[pyfunction]
fn ci_used<'py>(cache: &Obj<'py>, path: &Obj<'py>, size: &Obj<'py>) -> PyResult<()> {
    let py = cache.py();
    let key = cache.call_method1(intern!(py, "_key"), (path,))?;
    if key.is_none() {
        return Ok(());
    }
    let time = cache.call_method0(intern!(py, "now"))?;
    locked(cache, || {
        let entries = intern!(py, "_entries");
        let total = intern!(py, "_used");
        let e = cache
            .getattr(entries)?
            .call_method1(intern!(py, "get"), (&key,))?;
        if e.is_none() {
            let row = PyList::new(py, [size, &time])?;
            cache.getattr(entries)?.set_item(&key, row)?;
            if !size.is_none() {
                change_total(cache, &cache.getattr(total)?, size, false)?;
            }
            notify(cache, &key, true)?;
        } else {
            e.set_item(1, time)?;
            if !size.is_none() && e.get_item(0)?.ne(size)? {
                let used = cache.getattr(total)?;
                change_total(cache, &used, &size.sub(known_bytes(&e)?)?, false)?;
                e.set_item(0, size)?;
            }
        }
        cache.setattr(intern!(py, "_dirty"), true)
    })
}

#[pyfunction]
fn ci_wrote<'py>(
    ctx: &Obj<'py>,
    cache: &Obj<'py>,
    path: &Obj<'py>,
    size: &Obj<'py>,
) -> PyResult<()> {
    let py = cache.py();
    let stat;
    let size = if size.is_none() {
        let query = || {
            ctx.getattr("os")?
                .getattr("path")?
                .call_method1("getsize", (path,))
        };
        stat = match query() {
            Ok(n) => n,
            Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(()),
            Err(e) => return Err(e),
        };
        &stat
    } else {
        size
    };
    ctx.getattr(intern!(py, "ioprofiler"))?
        .getattr(intern!(py, "monitor"))?
        .call_method1(intern!(py, "record_write"), (size,))?;
    cache.call_method1(intern!(py, "used"), (path, size))?;
    let cap = intern!(py, "_cap");
    if cache.getattr(cap)?.is_truthy()?
        && cache
            .getattr(intern!(py, "_used"))?
            .gt(cache.getattr(cap)?)?
    {
        cache
            .getattr(intern!(py, "_wake"))?
            .call_method0(intern!(py, "set"))?;
    }
    Ok(())
}

#[pyfunction]
fn ci_read<'py>(cache: &Obj<'py>, path: &Obj<'py>, parent: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cache.py();
    let used = intern!(py, "used");
    cache.call_method1(used, (path,))?;
    let data = parent.call_method1(intern!(py, "read"), (path,))?;
    if data.is_none() {
        cache.call_method1(intern!(py, "forget"), (path,))?;
    } else {
        cache.getattr(used)?.call1((path, data.len()?))?;
    }
    Ok(data)
}

#[pyfunction]
fn ci_forget<'py>(cache: &Obj<'py>, path: &Obj<'py>) -> PyResult<()> {
    let py = cache.py();
    let key = cache.call_method1(intern!(py, "_key"), (path,))?;
    if key.is_none() {
        return Ok(());
    }
    locked(cache, || {
        let row = cache
            .getattr(intern!(py, "_entries"))?
            .call_method1(intern!(py, "pop"), (&key, py.None()))?;
        if !row.is_none() {
            let total = cache.getattr(intern!(py, "_used"))?;
            change_total(cache, &total, &known_bytes(&row)?, true)?;
            cache.setattr(intern!(py, "_dirty"), true)?;
            notify(cache, &key, false)?;
        }
        Ok(())
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ci_key, m)?)?;
    m.add_function(wrap_pyfunction!(ci_path, m)?)?;
    m.add_function(wrap_pyfunction!(ci_used, m)?)?;
    m.add_function(wrap_pyfunction!(ci_wrote, m)?)?;
    m.add_function(wrap_pyfunction!(ci_read, m)?)?;
    m.add_function(wrap_pyfunction!(ci_forget, m)?)?;
    Ok(())
}
