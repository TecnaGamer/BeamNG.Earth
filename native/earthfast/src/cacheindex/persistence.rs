//! Download cache TSV persistence. Keep file contexts and platform replacement in the host.
mod rows;
use pyo3::{exceptions::*, intern, prelude::*, types::*, IntoPyObjectExt};
type Obj<'py> = Bound<'py, PyAny>;

fn index_path<'py>(ctx: &Obj<'py>, cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    let join = ctx.getattr("os")?.getattr("path")?.getattr("join")?;
    join.call1((cache.getattr("root")?, ctx.getattr("INDEX_FILE")?))
}

fn convert_cap<'py>(ctx: &Obj<'py>, value: &str) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let convert = ctx.getattr("cap_bytes")?;
    let amount = py.get_type::<PyInt>().call1((value,))?;
    convert.call1((amount.div(ctx.getattr("GB")?)?,))
}

fn insert<'py>(cache: &Obj<'py>, row: &str) -> PyResult<bool> {
    let py = cache.py();
    let Some((ts, bytes, key)) = rows::fields(row) else {
        return Ok(false);
    };
    let last = if let Some(n) = rows::small_uint(ts) {
        n as f64
    } else {
        match py.get_type::<PyFloat>().call1((ts,)) {
            Ok(x) => x.extract::<f64>()?,
            Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(false),
            Err(e) => return Err(e),
        }
    };
    let size = if let Some(n) = rows::small_uint(bytes) {
        n.into_bound_py_any(py)?
    } else {
        match py.get_type::<PyInt>().call1((bytes,)) {
            Ok(x) if x.lt(0)? => return Ok(false),
            Ok(x) => x,
            Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(false),
            Err(e) => return Err(e),
        }
    };
    if !last.is_finite() || rows::bad_segments(key) {
        return Ok(false);
    }
    // Preserve the cache's platform-specific path policy and callback order.
    let k = PyString::new(py, key);
    let validate = cache.getattr(intern!(py, "_key"))?;
    let path = cache.call_method1(intern!(py, "_path"), (&k,))?;
    if validate.call1((path,))?.ne(&k)? {
        return Ok(false);
    }
    let limit = cache.getattr(intern!(py, "started"))?.sub(1)?;
    let time = if limit.lt(last)? {
        limit
    } else {
        last.into_bound_py_any(py)?
    };
    let entry = PyList::new(py, [size, time])?;
    cache.getattr(intern!(py, "_entries"))?.set_item(k, entry)?;
    Ok(true)
}

#[pyfunction]
fn ci_load_index<'py>(ctx: &Obj<'py>, cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let path = index_path(ctx, cache)?;
    let body = ctx.call_method1("_ci_read", (&path,))?;
    let mut cap = py.None().into_bound(py);
    if body.is_none() {
        return Ok(cap);
    }
    // Text mode already normalized platform line endings. Do not split on other Unicode separators.
    let text = body.extract::<&str>()?;
    let mut lines = text.split('\n');
    let first = lines.next().unwrap_or_default();
    let mut head = first.split('\t');
    if !ctx
        .getattr("INDEX_HEADER")?
        .eq(head.next().unwrap_or_default())?
    {
        let preview: String = first.chars().take(60).collect();
        ctx.getattr("log")?.call_method1(
            "warning",
            (
                "cache: index %s damaged (header %r): last uses from the files' times",
                path,
                preview,
            ),
        )?;
        return Ok(cap);
    }
    for field in head {
        if let Some(v) = field.strip_prefix("cap=") {
            cap = match convert_cap(ctx, v) {
                Ok(n) => n,
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyOverflowError>(py) =>
                {
                    py.None().into_bound(py)
                }
                Err(e) => return Err(e),
            }
        }
    }
    let mut bad = 0usize;
    for line in lines {
        if !line.is_empty() && !insert(cache, line)? {
            bad += 1;
        }
    }
    if bad > 0 {
        ctx.getattr("log")?
            .call_method1("warning", ("cache: index: %d damaged lines skipped", bad))?;
    }
    Ok(cap)
}

// Serialize a row with the same integer truncation and UTF-8 output as the original writer.
// Preserve Python formatting for arbitrary precision, surrogate keys and object protocols.
fn row<'py>(k: &Obj<'py>, entry: &Obj<'py>, buf: &mut String) -> PyResult<Option<Obj<'py>>> {
    use std::fmt::Write;
    let py = k.py();
    if entry.get_item(0)?.is_none() {
        return Ok(None);
    }
    let time = entry.get_item(1)?;
    let seconds = if time.is_exact_instance_of::<PyInt>() {
        time.extract::<i64>().ok()
    } else if time.is_exact_instance_of::<PyFloat>() {
        let x = time.extract::<f64>()?;
        ((i64::MIN as f64..-(i64::MIN as f64)).contains(&x)).then_some(x as i64)
    } else {
        None
    };
    if let Some(s) = seconds {
        let size = entry.get_item(0)?;
        if size.is_exact_instance_of::<PyInt>() && k.is_exact_instance_of::<PyString>() {
            if let (Ok(bytes), Ok(key)) = (size.extract::<i64>(), k.extract::<&str>()) {
                buf.clear();
                writeln!(buf, "{s}\t{bytes}\t{key}").expect("write to String");
                return Ok(Some(PyString::new(py, buf).into_any()));
            }
        }
        return Ok(Some(
            intern!(py, "{}\t{}\t{}\n").call_method1("format", (s, size, k))?,
        ));
    }
    let integer = py.get_type::<PyInt>().call1((time,))?;
    Ok(Some(intern!(py, "{}\t{}\t{}\n").call_method1(
        "format",
        (integer, entry.get_item(0)?, k),
    )?))
}

fn locked<T>(cache: &Obj<'_>, op: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    let lock = cache.getattr("_lock")?;
    let py = cache.py();
    lock.call_method0("__enter__")?;
    let result = op();
    match &result {
        Ok(_) => {
            lock.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
        }
        Err(e) => {
            lock.call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))?;
        }
    };
    result
}

#[pyfunction]
fn ci_save<'py>(ctx: &Obj<'py>, cache: &Obj<'py>) -> PyResult<bool> {
    let py = ctx.py();
    if !cache.getattr("managed")?.is_truthy()? {
        return Ok(false);
    }
    let snap = locked(cache, || {
        if !cache.getattr("_dirty")?.is_truthy()? {
            return Ok(None);
        }
        let lines = PyList::empty(py);
        let mut buf = String::new();
        for pair in cache
            .getattr("_entries")?
            .call_method0("items")?
            .try_iter()?
        {
            let (k, e): (Obj<'_>, Obj<'_>) = pair?.extract()?;
            if let Some(line) = row(&k, &e, &mut buf)? {
                lines.append(line)?;
            }
        }
        let cap = cache.getattr("_cap")?;
        cache.setattr("_dirty", false)?;
        Ok(Some((lines, cap)))
    })?;
    let Some((lines, cap)) = snap else {
        return Ok(false);
    };
    let path = index_path(ctx, cache)?;
    let ident = ctx.getattr("threading")?.call_method0("get_ident")?;
    let tmp = intern!(py, "{}.{}.tmp").call_method1("format", (&path, ident))?;
    let outcome = ctx.call_method1("_ci_write", (cache, tmp, path, cap, lines))?;
    if !outcome.is_none() {
        return Ok(false);
    }
    cache.setattr("_last_save", cache.call_method0("now")?)?;
    Ok(true)
}

#[pyfunction]
fn ci_emit<'py>(
    file: &Obj<'py>,
    header: &Obj<'py>,
    cap: &Obj<'py>,
    lines: &Obj<'py>,
) -> PyResult<()> {
    let write = file.getattr("write")?;
    write.call1((intern!(file.py(), "{}\tcap={}\n").call_method1("format", (header, cap))?,))?;
    file.call_method1("writelines", (lines,))?;
    Ok(())
}

// Called while the platform's OSError is active, including when logging itself raises.
#[pyfunction]
fn ci_io_failure<'py>(
    log: &Obj<'py>,
    cache: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Option<bool>> {
    if cache.is_none() {
        if !error.is_instance_of::<PyFileNotFoundError>() {
            log.call_method1(
                "warning",
                (
                    "cache: index unreadable (%s): last uses from the files' times",
                    error,
                ),
            )?;
        }
        return Ok(None);
    }
    log.call_method1("warning", ("cache: index not saved: %s", error))?;
    locked(cache, || cache.setattr("_dirty", true))?;
    Ok(Some(false))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ci_load_index, m)?)?;
    m.add_function(wrap_pyfunction!(ci_save, m)?)?;
    m.add_function(wrap_pyfunction!(ci_emit, m)?)?;
    m.add_function(wrap_pyfunction!(ci_io_failure, m)?)?;
    Ok(())
}
