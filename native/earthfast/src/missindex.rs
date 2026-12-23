//! Negative cache for missing DEM and imagery tiles.
mod core;
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn mi_parse<'py>(ctx: &Obj<'py>, data: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = ctx.py();
    let out = PyDict::new(py);
    let raw;
    let bytes = if let Ok(b) = data.cast::<PyBytes>() {
        b.as_bytes()
    } else {
        // Preserve the bytes-like interface and invalid input errors.
        let end = data
            .call_method1("rfind", (PyBytes::new(py, b"\n"),))?
            .extract::<isize>()?;
        if end < 0 {
            return Ok(out);
        }
        raw = py.get_type::<PyBytes>().call1((data,))?;
        raw.cast::<PyBytes>()?.as_bytes()
    };
    let max = ctx.getattr(intern!(py, "MAX_T"))?.extract::<f64>()?;
    for row in core::rows(bytes, max) {
        match row {
            core::Row::Set(y, t) => out.set_item(y, t as f64)?,
            core::Row::Clear(y) => {
                out.call_method1("pop", (y, py.None()))?;
            }
            core::Row::Numeric(y, t) => {
                let id = match py.get_type::<PyInt>().call1((PyBytes::new(py, y),)) {
                    Ok(v) => v,
                    Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
                    Err(e) => return Err(e),
                };
                let secs = match py.get_type::<PyFloat>().call1((PyBytes::new(py, t),)) {
                    Ok(v) => v.extract::<f64>()?,
                    Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
                    Err(e) => return Err(e),
                };
                if id.lt(0)? || !(0.0 <= secs && secs < max) {
                    continue;
                }
                if secs == 0.0 {
                    out.call_method1("pop", (id, py.None()))?;
                } else {
                    out.set_item(id, secs)?;
                }
            }
        }
    }
    Ok(out)
}

#[pyfunction]
fn mi_split<'py>(ctx: &Obj<'py>, path: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = ctx.py();
    let os = ctx.getattr(intern!(py, "os"))?;
    let suffix = ctx.getattr(intern!(py, "SUFFIX"))?;
    let sep = os.getattr(intern!(py, "sep"))?;
    let alt = os.getattr(intern!(py, "altsep"))?;
    let miss = || (py.None().into_bound(py), py.None().into_bound(py));
    // The ordinary UTF-8 path needs no intermediate tuple or Python strings.
    if path.is_exact_instance_of::<PyString>() {
        if let (Ok(full), Ok(sep), Ok(suf)) = (
            path.extract::<&str>(),
            sep.extract::<&str>(),
            suffix.extract::<&str>(),
        ) {
            let (d, leaf) = full.rsplit_once(sep).unwrap_or(("", full));
            if alt.is_none() || !leaf.contains(alt.extract::<&str>()?) {
                let Some(stem) = leaf.strip_suffix(suf) else {
                    return Ok(miss());
                };
                if stem.is_ascii() && !suf.is_empty() && stem.len() <= 19 {
                    let Some(y) = core::unsigned(stem.as_bytes()) else {
                        return Ok(miss());
                    };
                    return Ok((
                        PyString::new(py, d).into_any(),
                        y.into_pyobject(py)?.into_any(),
                    ));
                }
            }
        }
    }
    let parts = path.call_method1("rpartition", (sep,))?;
    let mut d = parts.get_item(0)?;
    let mut name = parts.get_item(2)?;
    if alt.is_truthy()? && name.contains(alt)? {
        let split = os.getattr("path")?.call_method1("split", (path,))?;
        d = split.get_item(0)?;
        name = split.get_item(1)?;
    }
    if !name.call_method1("endswith", (&suffix,))?.is_truthy()? {
        return Ok(miss());
    }
    let stem = name.get_item(PySlice::new(py, 0, -(suffix.len()? as isize), 1))?;
    if !stem.call_method0("isdigit")?.is_truthy()? {
        return Ok(miss());
    }
    Ok((d, py.get_type::<PyInt>().call1((stem,))?))
}
#[pyfunction]
fn mi_marker<'py>(ctx: &Obj<'py>, d: &Obj<'py>, y: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let path = ctx
        .getattr(intern!(py, "os"))?
        .getattr(intern!(py, "path"))?;
    let suffix = ctx.getattr(intern!(py, "SUFFIX"))?;
    let leaf = if y.is_exact_instance_of::<PyInt>() && suffix.is_exact_instance_of::<PyString>() {
        y.str()?.add(suffix)?
    } else {
        intern!(py, "{}{}").call_method1(intern!(py, "format"), (y, suffix))?
    };
    path.call_method1(intern!(py, "join"), (d, leaf))
}

fn memo_locked<R>(ctx: &Obj<'_>, action: impl FnOnce() -> PyResult<R>) -> PyResult<R> {
    let lock = ctx.getattr("_lock")?;
    lock.call_method0("__enter__")?;
    let result = action();
    lock.call_method1(
        "__exit__",
        (ctx.py().None(), ctx.py().None(), ctx.py().None()),
    )?;
    result
}
#[pyfunction]
fn mi_column<'py>(ctx: &Obj<'py>, d: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let os = ctx.getattr(intern!(py, "os"))?;
    let p = d
        .add(os.getattr(intern!(py, "sep"))?)?
        .add(ctx.getattr(intern!(py, "NAME"))?)?;
    let stat = match os.call_method1(intern!(py, "stat"), (&p,)) {
        Ok(s) => s,
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            if ctx.getattr("_memo")?.contains(&p)? {
                memo_locked(ctx, || {
                    ctx.getattr("_memo")?.call_method1("pop", (&p, py.None()))
                })?;
            }
            return ctx.getattr("_EMPTY");
        }
        Err(e) => return Err(e),
    };
    let key = (
        stat.getattr(intern!(py, "st_ino"))?,
        stat.getattr(intern!(py, "st_size"))?,
        stat.getattr(intern!(py, "st_mtime_ns"))?,
    )
        .into_pyobject(py)?;
    let cache = ctx.getattr(intern!(py, "_memo"))?;
    let old = if cache.is_exact_instance_of::<PyDict>() {
        cache
            .cast::<PyDict>()?
            .get_item(&p)?
            .unwrap_or_else(|| py.None().into_bound(py))
    } else {
        cache.call_method1(intern!(py, "get"), (&p,))?
    };
    if !old.is_none() && old.get_item(0)?.eq(&key)? {
        return old.get_item(1);
    }
    let data = match ctx.call_method1("_mi_read", (&p,)) {
        Ok(b) => b,
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            return if old.is_none() {
                ctx.getattr("_EMPTY")
            } else {
                old.get_item(1)
            }
        }
        Err(e) => return Err(e),
    };
    let ys = ctx.call_method1("parse", (data,))?;
    memo_locked(ctx, || {
        let cache = ctx.getattr("_memo")?;
        cache.call_method1("pop", (&p, py.None()))?;
        cache.set_item(p, (key, &ys))?;
        while cache.len()? > ctx.getattr("MEMO_COLUMNS")?.extract::<usize>()? {
            let first = cache
                .try_iter()?
                .next()
                .ok_or_else(|| PyStopIteration::new_err(()))??;
            cache.del_item(first)?;
        }
        Ok(())
    })?;
    Ok(ys)
}
#[pyfunction]
fn mi_source_of<'py>(ctx: &Obj<'py>, d: &Obj<'py>) -> PyResult<Obj<'py>> {
    let path = ctx.getattr("os")?.getattr("path")?;
    path.call_method1("dirname", (path.call_method1("dirname", (d,))?,))
}
#[pyfunction]
fn mi_yes(ctx: &Obj<'_>, d: &Obj<'_>) -> PyResult<()> {
    let flags = ctx.getattr("_colflag")?;
    if flags.len()?
        > ctx
            .getattr("MEMO_COLUMNS")?
            .extract::<usize>()?
            .saturating_mul(4)
    {
        flags.call_method0("clear")?;
    }
    flags.set_item(d, true)
}
#[pyfunction]
fn mi_migrated<'py>(ctx: &Obj<'py>, d: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let yes = || true.into_pyobject(py).map(|v| v.to_owned().into_any());
    if ctx.getattr(intern!(py, "_colflag"))?.contains(d)? {
        return Ok(yes()?);
    }
    let src = ctx.call_method1("_source_of", (d,))?;
    let f = ctx.getattr("_flags")?.call_method1("get", (&src,))?;
    if !f.is_none() && f.get_item(0)?.is_truthy()? {
        ctx.call_method1("_yes", (d,))?;
        return Ok(yes()?);
    }
    let now = ctx.getattr("time")?.call_method0("monotonic")?;
    if !f.is_none()
        && now
            .sub(f.get_item(1)?)?
            .lt(ctx.getattr("FLAG_RECHECK_S")?)?
    {
        return Ok(false.into_pyobject(py)?.to_owned().into_any());
    }
    let path = ctx.getattr("os")?.getattr("path")?;
    let flag = path.call_method1("join", (&src, ctx.getattr("MIGRATED")?))?;
    let ok = path.call_method1("exists", (flag,))?;
    ctx.getattr("_flags")?.set_item(src, (&ok, now))?;
    if ok.is_truthy()? {
        ctx.call_method1("_yes", (d,))?;
    }
    Ok(ok)
}
#[pyfunction]
fn mi_when<'py>(ctx: &Obj<'py>, path: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let parts = ctx.call_method1(intern!(py, "split"), (path,))?;
    let d = parts.get_item(0)?;
    if !d.is_none() {
        let t = ctx
            .call_method1(intern!(py, "column"), (&d,))?
            .call_method1(intern!(py, "get"), (parts.get_item(1)?,))?;
        if !t.is_none() {
            return Ok(t);
        }
        if ctx
            .call_method1(intern!(py, "migrated"), (d,))?
            .is_truthy()?
        {
            return Ok(py.None().into_bound(py));
        }
    }
    match ctx
        .getattr("os")?
        .getattr("path")?
        .call_method1("getmtime", (path,))
    {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(py.None().into_bound(py)),
        res => res,
    }
}
#[pyfunction]
fn mi_known(ctx: &Obj<'_>, path: &Obj<'_>) -> PyResult<bool> {
    Ok(!ctx
        .call_method1(intern!(ctx.py(), "when"), (path,))?
        .is_none())
}

#[pyfunction]
fn mi_group<'py>(ctx: &Obj<'py>, paths: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = ctx.py();
    let cols = PyDict::new(py);
    for path in paths.try_iter()? {
        let p = path?;
        let parts = ctx.call_method1(intern!(py, "split"), (&p,))?;
        let d = parts.get_item(0)?;
        if d.is_none() {
            let msg = intern!(py, "not a tile marker path: {}").call_method1("format", (p,))?;
            return Err(PyValueError::new_err(msg.unbind()));
        }
        let ys = match cols.get_item(&d)? {
            Some(v) => v,
            None => {
                let l = PyList::empty(py);
                cols.set_item(d, &l)?;
                l.into_any()
            }
        };
        ys.call_method1(intern!(py, "append"), (parts.get_item(1)?,))?;
    }
    Ok(cols)
}
#[pyfunction]
fn mi_notify(ctx: &Obj<'_>, path: &Obj<'_>, added: &Obj<'_>) -> PyResult<()> {
    let py = ctx.py();
    let listeners = ctx.getattr(intern!(py, "listeners"))?;
    if listeners.is_exact_instance_of::<PyList>() && listeners.is_empty()? {
        return Ok(());
    }
    let callbacks = py.get_type::<PyList>().call1((listeners,))?;
    for f in callbacks.try_iter()? {
        ctx.call_method1("_mi_call_listener", (f?, path, added))?;
    }
    Ok(())
}
#[pyfunction]
fn mi_record(ctx: &Obj<'_>, paths: &Obj<'_>, disk: &Obj<'_>, t: &Obj<'_>) -> PyResult<()> {
    let py = ctx.py();
    let paths = if paths.is_instance_of::<PyString>() {
        PyList::new(py, [paths])?.into_any()
    } else {
        paths.clone()
    };
    let stamp = if t.is_none() {
        ctx.getattr("time")?.call_method0("time")?
    } else {
        py.get_type::<PyFloat>().call1((t,))?
    };
    let cols = ctx.call_method1("_group", (paths,))?;
    for entry in cols.call_method0("items")?.try_iter()? {
        let entry = entry?;
        let d = entry.get_item(0)?;
        let ys = entry.get_item(1)?;
        let p = ctx
            .getattr("os")?
            .getattr("path")?
            .call_method1("join", (&d, ctx.getattr("NAME")?))?;
        // The clock is shared by a batch. Format it lazily to preserve Python
        // rounding, negative zero and exceptions without redoing it per tile.
        let mut suffix: Option<Vec<u8>> = None;
        let mut lines = Vec::new();
        for y in ys.try_iter()? {
            let y = y?;
            if y.is_exact_instance_of::<PyInt>() && stamp.is_exact_instance_of::<PyFloat>() {
                lines.extend_from_slice(y.str()?.to_str()?.as_bytes());
                if suffix.is_none() {
                    let text =
                        intern!(py, " {:.0f}\n").call_method1(intern!(py, "format"), (&stamp,))?;
                    suffix = Some(text.cast::<PyString>()?.to_str()?.as_bytes().to_vec());
                }
                if let Some(tail) = &suffix {
                    lines.extend_from_slice(tail);
                }
            } else {
                let row =
                    intern!(py, "{} {:.0f}\n").call_method1(intern!(py, "format"), (y, &stamp))?;
                lines.extend_from_slice(row.cast::<PyString>()?.to_str()?.as_bytes());
            }
        }
        ctx.call_method1("_append", (&p, PyBytes::new(py, &lines)))?;
        if !disk.is_none() {
            disk.call_method1("wrote", (p,))?;
        }
        for y in ys.try_iter()? {
            let path = ctx.call_method1(intern!(py, "marker"), (&d, y?))?;
            ctx.call_method1(intern!(py, "_notify"), (path, true))?;
        }
    }
    Ok(())
}
#[pyfunction]
fn mi_clear(ctx: &Obj<'_>, path: &Obj<'_>, disk: &Obj<'_>) -> PyResult<bool> {
    let py = ctx.py();
    let parts = ctx.call_method1("split", (path,))?;
    let d = parts.get_item(0)?;
    let y = parts.get_item(1)?;
    if d.is_none() {
        match ctx.getattr("os")?.call_method1("remove", (path,)) {
            Ok(_) => (),
            Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(false),
            Err(e) => return Err(e),
        }
        if !disk.is_none() {
            disk.call_method1("forget", (path,))?;
        }
        return Ok(true);
    }
    let mut had = false;
    if ctx.call_method1("column", (&d,))?.contains(&y)? {
        let p = ctx
            .getattr("os")?
            .getattr("path")?
            .call_method1("join", (&d, ctx.getattr("NAME")?))?;
        let line = intern!(py, "{} 0\n")
            .call_method1("format", (y,))?
            .call_method0("encode")?;
        ctx.call_method1("_append", (&p, line))?;
        if !disk.is_none() {
            disk.call_method1("wrote", (p,))?;
        }
        had = true;
    }
    if !ctx.call_method1("migrated", (&d,))?.is_truthy()? {
        let removed = (|| -> PyResult<()> {
            ctx.getattr("os")?.call_method1("remove", (path,))?;
            had = true;
            if !disk.is_none() {
                disk.call_method1("forget", (path,))?;
            }
            Ok(())
        })();
        if let Err(e) = removed {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
        }
    }
    if had {
        ctx.call_method1("_notify", (path, false))?;
    }
    Ok(had)
}

// The CRT implements append by seeking. Use the original byte-range lock and
// one write per column, even when completing a previous writer's torn line.
fn migration_open<'py>(os: &Obj<'py>, p: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = os.py();
    let flags = os
        .getattr("O_RDWR")?
        .bitor(os.getattr("O_APPEND")?)?
        .bitor(os.getattr("O_CREAT")?)?;
    let flags = match os.getattr("O_BINARY") {
        Ok(binary) => flags.bitor(binary)?,
        Err(err) if err.is_instance_of::<PyAttributeError>(py) => flags.bitor(0)?,
        Err(err) => return Err(err),
    };
    os.call_method1("open", (p, flags, 0o644))
}

fn migration_lock(ctx: &Obj<'_>, os: &Obj<'_>, fd: &Obj<'_>, lock: bool) -> PyResult<bool> {
    let py = ctx.py();
    let msvcrt = py.import("msvcrt")?;
    let result = (|| {
        os.call_method1(
            "lseek",
            (fd, ctx.getattr("LOCK_AT")?, os.getattr("SEEK_SET")?),
        )?;
        let how = msvcrt.getattr(if lock { "LK_LOCK" } else { "LK_UNLCK" })?;
        msvcrt.call_method1("locking", (fd, how, 1))
    })();
    match result {
        Ok(_) => Ok(true),
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(false),
        Err(e) => Err(e),
    }
}

fn migration_context(py: Python<'_>, new: PyErr, prior: PyErr) -> PyErr {
    if !new.value(py).is(prior.value(py)) {
        new.set_context(py, Some(prior));
    }
    new
}

#[pyfunction]
fn mi_append<'py>(ctx: &Obj<'py>, p: &Obj<'py>, data: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    let os = ctx.getattr("os")?;
    let fd = match migration_open(&os, p) {
        Ok(fd) => fd,
        Err(first) if first.is_instance_of::<PyFileNotFoundError>(py) => (|| {
            let kwargs = PyDict::new(py);
            kwargs.set_item("exist_ok", true)?;
            let folder = os.getattr("path")?.call_method1("dirname", (p,))?;
            os.call_method("makedirs", (folder,), Some(&kwargs))?;
            migration_open(&os, p)
        })()
        .map_err(|e| migration_context(py, e, first))?,
        Err(e) => return Err(e),
    };
    let mut locked = false;
    let write: PyResult<()> = (|| {
        if ctx.getattr("IS_WIN")?.is_truthy()? {
            locked = migration_lock(ctx, &os, &fd, true)?;
        }
        let size = os.call_method1("fstat", (&fd,))?.getattr("st_size")?;
        let line = PyBytes::new(py, b"\n");
        let joined;
        let payload = if size.is_truthy()? {
            os.call_method1("lseek", (&fd, size.sub(1)?, os.getattr("SEEK_SET")?))?;
            if os.call_method1("read", (&fd, 1))?.ne(&line)? {
                joined = line.as_any().add(data)?;
                &joined
            } else {
                data
            }
        } else {
            data
        };
        os.call_method1("write", (&fd, payload))?;
        Ok(())
    })();
    let close = (|| {
        if locked {
            migration_lock(ctx, &os, &fd, false)?;
        }
        os.call_method1("close", (&fd,))
    })();
    match (write, close) {
        (result, Ok(_)) => result,
        (Ok(()), Err(e)) => Err(e),
        (Err(orig), Err(e)) => Err(migration_context(py, e, orig)),
    }
}

// Direct callers of migrate may omit the cache walk's directory listing.
#[pyfunction]
fn mi_legacy<'py>(ctx: &Obj<'py>, d: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = ctx.py();
    let out = PyList::empty(py);
    let scan = match ctx.getattr("os")?.call_method1("scandir", (d,)) {
        Ok(scan) => scan,
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(out),
        Err(e) => return Err(e),
    };
    scan.call_method0("__enter__")?;
    let read: PyResult<()> = (|| {
        let kw = PyDict::new(py);
        kw.set_item("follow_symlinks", false)?;
        for entry in scan.try_iter()? {
            let entry = entry?;
            let name = entry.getattr("name")?;
            let suffix = ctx.getattr("SUFFIX")?;
            if !name.call_method1("endswith", (&suffix,))?.is_truthy()? {
                continue;
            }
            let stem = name.get_item(PySlice::new(py, 0, -(suffix.len()? as isize), 1))?;
            if !stem.call_method0("isdigit")?.is_truthy()? {
                continue;
            }
            let row = (|| {
                let y = py.get_type::<PyInt>().call1((&stem,))?;
                let modified = entry
                    .call_method("stat", (), Some(&kw))?
                    .getattr("st_mtime")?;
                out.append((y, modified))
            })();
            match row {
                Err(e) if e.is_instance_of::<PyOSError>(py) => (),
                other => other?,
            }
        }
        Ok(())
    })();
    match read {
        Ok(()) => {
            scan.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
        }
        Err(e) => {
            let closed = scan
                .call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))
                .and_then(|v| v.is_truthy());
            match closed {
                Ok(true) => (),
                Ok(false) => return Err(e),
                Err(close) => return Err(migration_context(py, close, e)),
            }
        }
    }
    Ok(out)
}

fn migration_pair<'py>(item: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if let Ok(t) = item.cast_exact::<PyTuple>() {
        if t.len() == 2 {
            return Ok((t.get_item(0)?, t.get_item(1)?));
        }
    }
    let mut it = item.try_iter().map_err(|err| {
        if err.is_instance_of::<PyTypeError>(item.py())
            && !item.get_type().hasattr("__iter__").unwrap_or(false)
        {
            PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                item.get_type()
                    .name()
                    .map(|s| s.to_string())
                    .unwrap_or_default()
            ))
        } else {
            err
        }
    })?;
    let missing =
        |n| PyValueError::new_err(format!("not enough values to unpack (expected 2, got {n})"));
    let a = it.next().transpose()?.ok_or_else(|| missing(0))?;
    let b = it.next().transpose()?.ok_or_else(|| missing(1))?;
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok((a, b))
}

#[pyfunction]
fn mi_migrate<'py>(
    ctx: &Obj<'py>,
    d: &Obj<'py>,
    disk: &Obj<'py>,
    found: &Obj<'py>,
) -> PyResult<Option<usize>> {
    let py = ctx.py();
    let rows = if found.is_none() {
        ctx.call_method1("legacy", (d,))?
    } else {
        found.clone()
    };
    if !rows.is_truthy()? {
        return Ok(Some(0));
    }
    let have = ctx.call_method1("column", (d,))?;
    let sorted = py.import("builtins")?.getattr("sorted")?.call1((&rows,))?;
    let lines = PyList::empty(py);
    let template = intern!(py, "{} {:.0f}\n");
    for item in sorted.try_iter()? {
        let (y, t) = migration_pair(&item?)?;
        if !have.contains(&y)? {
            lines.append(template.call_method1("format", (y, t))?)?;
        }
    }
    let os = ctx.getattr("os")?;
    let p = os
        .getattr("path")?
        .call_method1("join", (d, ctx.getattr("NAME")?))?;
    if !lines.is_empty() {
        let appended = (|| {
            let text = intern!(py, "").call_method1("join", (&lines,))?;
            ctx.call_method1("_append", (&p, text.call_method0("encode")?))
        })();
        match appended {
            Ok(_) => (),
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                ctx.getattr("log")
                    .and_then(|log| {
                        log.call_method1(
                            "debug",
                            ("missindex: %s not migrated: %s", d, e.value(py)),
                        )
                    })
                    .map_err(|err| migration_context(py, err, e))?;
                return Ok(None);
            }
            Err(e) => return Err(e),
        }
        if !disk.is_none() {
            disk.call_method1("wrote", (&p,))?;
        }
    }
    // Append in sorted order, but forget and publish in the caller's original order.
    let mut count = 0;
    for item in rows.try_iter()? {
        let (y, _) = migration_pair(&item?)?;
        let marker = ctx.call_method1("marker", (d, y))?;
        match os.call_method1("remove", (&marker,)) {
            Ok(_) => (),
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => (),
            Err(e) if e.is_instance_of::<PyOSError>(py) => continue,
            Err(e) => return Err(e),
        }
        count += 1;
        if !disk.is_none() {
            disk.call_method1("forget", (&marker,))?;
        }
        ctx.call_method1("_notify", (&marker, true))?;
    }
    Ok(Some(count))
}

#[pyfunction]
fn mi_flag_sources<'py>(ctx: &Obj<'py>, base: &Obj<'py>, skip: &Obj<'py>) -> PyResult<usize> {
    let py = ctx.py();
    let os = ctx.getattr("os")?;
    let names = match os.call_method1("listdir", (base,)) {
        Ok(names) => names,
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(0),
        Err(e) => return Err(e),
    };
    let path = os.getattr("path")?;
    let mut count = 0;
    for name in names.try_iter()? {
        let src = path.call_method1("join", (base, name?))?;
        let flag = path.call_method1("join", (&src, ctx.getattr("MIGRATED")?))?;
        let result: PyResult<bool> = (|| {
            if skip.contains(&src)?
                || path.call_method1("exists", (&flag,))?.is_truthy()?
                || !path.call_method1("isdir", (&src,))?.is_truthy()?
                || path.call_method1("islink", (&src,))?.is_truthy()?
            {
                return Ok(false);
            }
            for zoom in os.call_method1("listdir", (&src,))?.try_iter()? {
                if zoom?.call_method0("isdigit")?.is_truthy()? {
                    let open = match ctx.getattr("open") {
                        Ok(value) => value,
                        Err(e) if e.is_instance_of::<PyAttributeError>(py) => {
                            py.import("builtins")?.getattr("open")?
                        }
                        Err(e) => return Err(e),
                    };
                    open.call1((&flag, "wb"))?.call_method0("close")?;
                    return Ok(true);
                }
            }
            Ok(false)
        })();
        match result {
            Ok(true) => count += 1,
            Ok(false) => (),
            Err(e) if e.is_instance_of::<PyOSError>(py) => (),
            Err(e) => return Err(e),
        }
    }
    Ok(count)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MISS_INDEX_ABI", 1)?;
    m.add_function(wrap_pyfunction!(mi_parse, m)?)?;
    m.add_function(wrap_pyfunction!(mi_split, m)?)?;
    m.add_function(wrap_pyfunction!(mi_marker, m)?)?;
    m.add_function(wrap_pyfunction!(mi_column, m)?)?;
    m.add_function(wrap_pyfunction!(mi_source_of, m)?)?;
    m.add_function(wrap_pyfunction!(mi_yes, m)?)?;
    m.add_function(wrap_pyfunction!(mi_migrated, m)?)?;
    m.add_function(wrap_pyfunction!(mi_when, m)?)?;
    m.add_function(wrap_pyfunction!(mi_known, m)?)?;
    m.add_function(wrap_pyfunction!(mi_group, m)?)?;
    m.add_function(wrap_pyfunction!(mi_notify, m)?)?;
    m.add_function(wrap_pyfunction!(mi_record, m)?)?;
    m.add_function(wrap_pyfunction!(mi_clear, m)?)?;
    m.add_function(wrap_pyfunction!(mi_append, m)?)?;
    m.add_function(wrap_pyfunction!(mi_legacy, m)?)?;
    m.add_function(wrap_pyfunction!(mi_migrate, m)?)?;
    m.add_function(wrap_pyfunction!(mi_flag_sources, m)?)?;
    Ok(())
}
