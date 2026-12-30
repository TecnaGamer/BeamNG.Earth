//! Dataset decisions shared by a server and its workers. Python retains the
//! process-local objects, platform file interfaces and JSON codec during migration.
mod core;
use pyo3::{
    exceptions::{
        PyFileExistsError, PyKeyError, PyOSError, PyRuntimeError, PyTypeError, PyValueError,
    },
    intern,
    prelude::*,
    types::{PyDict, PyList, PySlice, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;

fn mkdir(os: &Obj<'_>, dir: &Obj<'_>) -> PyResult<()> {
    let kw = PyDict::new(os.py());
    kw.set_item("exist_ok", true)?;
    os.call_method("makedirs", (dir,), Some(&kw))?;
    Ok(())
}

// File operations and calls to the decision provider must run outside this lock.
fn locked<R>(ctx: &Obj<'_>, f: impl FnOnce() -> PyResult<R>) -> PyResult<R> {
    let py = ctx.py();
    let lock = ctx.getattr(intern!(py, "_PROC_LOCK"))?;
    lock.call_method0(intern!(py, "acquire"))?;
    let result = f();
    lock.call_method0(intern!(py, "release"))?;
    result
}

#[pyfunction]
fn pin_entry<'py>(ctx: &Obj<'py>, sdir: &Obj<'py>, ident: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let name = if let Ok(s) = ident.cast_exact::<PyString>() {
        let text = s.to_str()?;
        core::file_name(text, text.as_bytes())
    } else {
        let prefix = ident.call_method1("split", ("|", 1))?.get_item(0)?;
        let encoded = ident.call_method1("encode", ("utf-8",))?;
        core::file_name(prefix.cast::<PyString>()?.to_str()?, encoded.extract()?)
    };
    ctx.getattr(intern!(py, "os"))?
        .getattr(intern!(py, "path"))?
        .call_method1(intern!(py, "join"), (sdir, name))
}

// Invalid and incomplete files should be retried. A complete decision with
// no string body is different: it deliberately pins the dataset to no data.
fn read_record<'py>(ctx: &Obj<'py>, path: &Obj<'py>) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = ctx.py();
    match ctx.call_method1(intern!(py, "_pin_load"), (path,)) {
        Ok(value) => Ok(value.cast_into::<PyDict>().ok()),
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

fn record_body<'py>(row: &Bound<'py, PyDict>) -> PyResult<Option<Obj<'py>>> {
    Ok(row
        .get_item(intern!(row.py(), "body"))?
        .filter(|v| v.is_instance_of::<PyString>()))
}

#[pyfunction]
fn pin_read_entry<'py>(
    ctx: &Obj<'py>,
    path: &Obj<'py>,
    ident: &Obj<'py>,
) -> PyResult<(bool, Option<Obj<'py>>)> {
    if let Some(row) = read_record(ctx, path)? {
        if !row.call_method1("get", ("ident",))?.ne(ident)? {
            return Ok((true, record_body(&row)?));
        }
    }
    Ok((false, None))
}

fn load_pins<'py>(ctx: &Obj<'py>, dir: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let path = ctx
        .getattr("os")?
        .getattr("path")?
        .call_method1("join", (dir, ctx.getattr("PINS_NAME")?))?;
    let idents = ctx.call_method1("_pin_load", (path,))?.get_item("idents")?;
    let builtins = py.import("builtins")?;
    let strings = builtins.call_method1("map", (py.get_type::<PyString>(), idents))?;
    builtins.call_method1("frozenset", (strings,))
}

#[pyfunction]
fn pin_session_pinned<'py>(ctx: &Obj<'py>, cache_dir: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let dir = ctx.call_method1(intern!(py, "session_dir"), (cache_dir,))?;
    if dir.is_none() {
        return Ok(dir);
    }
    let pinned = ctx.getattr(intern!(py, "_PINNED"))?.cast_into::<PyDict>()?;
    if let Some(value) = locked(ctx, || pinned.get_item(&dir))? {
        return Ok(value);
    }
    let value = match load_pins(ctx, &dir) {
        Ok(value) => value,
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py) =>
        {
            py.None().into_bound(py)
        }
        Err(e) => return Err(e),
    };
    locked(ctx, || pinned.call_method1("setdefault", (dir, value)))
}

#[pyfunction]
fn pin_session_entries<'py>(ctx: &Obj<'py>, cache_dir: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = ctx.py();
    let dir = ctx.call_method1(intern!(py, "session_dir"), (cache_dir,))?;
    let out = PyDict::new(py);
    if dir.is_none() {
        return Ok(out);
    }
    let os = ctx.getattr("os")?;
    let names = match os
        .call_method1("listdir", (&dir,))
        .and_then(|names| py.import("builtins")?.call_method1("sorted", (names,)))
    {
        Ok(names) => names,
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(out),
        Err(e) => return Err(e),
    };
    let marker = ctx.getattr("PINS_NAME")?;
    let path = os.getattr("path")?;
    for name in names.try_iter()? {
        let name = name?;
        if !name
            .call_method1(intern!(py, "endswith"), (intern!(py, ".json"),))?
            .is_truthy()?
            || name.eq(&marker)?
        {
            continue;
        }
        let file = path.call_method1(intern!(py, "join"), (&dir, name))?;
        let Some(row) = read_record(ctx, &file)? else {
            continue;
        };
        let Some(ident) = row.get_item(intern!(py, "ident"))? else {
            continue;
        };
        if ident.is_instance_of::<PyString>() && pin_entry(ctx, &dir, &ident)?.eq(file)? {
            out.set_item(ident, record_body(&row)?)?;
        }
    }
    Ok(out)
}
// Old sessions are best-effort cleanup. A failing stat or removal skips just that entry.
#[pyfunction]
fn pin_start_session<'py>(ctx: &Obj<'py>, cache_dir: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let shutil = py.import("shutil")?;
    let os = ctx.getattr(intern!(py, "os"))?;
    let path = os.getattr(intern!(py, "path"))?;
    let clock = ctx.getattr(intern!(py, "time"))?;
    let root = path.call_method1(intern!(py, "join"), (cache_dir, "pagesdata", "session"))?;
    let now = clock.call_method0(intern!(py, "time"))?;
    let ignore_io = |e: PyErr| {
        if e.is_instance_of::<PyOSError>(py) {
            Ok(())
        } else {
            Err(e)
        }
    };
    let sweep = || -> PyResult<()> {
        let entries = os.call_method1(intern!(py, "listdir"), (&root,))?;
        let kwargs = PyDict::new(py);
        kwargs.set_item(intern!(py, "ignore_errors"), true)?;
        let prune = |entry: &Obj<'py>| -> PyResult<()> {
            let modified = path.call_method1(intern!(py, "getmtime"), (entry,))?;
            if now
                .sub(modified)?
                .gt(ctx.getattr(intern!(py, "SESSION_KEEP_S"))?)?
            {
                shutil.call_method(intern!(py, "rmtree"), (entry,), Some(&kwargs))?;
            }
            Ok(())
        };
        for name in entries.try_iter()? {
            let entry = path.call_method1(intern!(py, "join"), (&root, name?))?;
            prune(&entry).or_else(ignore_io)?;
        }
        Ok(())
    };
    sweep().or_else(ignore_io)?;

    let pid = os.call_method0(intern!(py, "getpid"))?.str()?;
    let stamp = clock.call_method0(intern!(py, "time_ns"))?.str()?;
    // A coarse clock can return the same timestamp twice. Reusing even an
    // empty folder also reuses its cached decisions in _PROC and _PINNED.
    mkdir(&os, &root)?;
    let base = format!("{pid}_{stamp}");
    let mut name = base.clone();
    let mut attempt = 0_u64;
    let dir = loop {
        let candidate = path.call_method1(intern!(py, "join"), (&root, &name))?;
        match os.call_method1(intern!(py, "mkdir"), (&candidate,)) {
            Ok(_) => break candidate,
            Err(e) if e.is_instance_of::<PyFileExistsError>(py) => {
                attempt += 1;
                name = format!("{base}_{attempt}");
            }
            Err(e) => return Err(e),
        }
    };
    os.getattr(intern!(py, "environ"))?
        .set_item(ctx.getattr(intern!(py, "SESSION_ENV"))?, &dir)?;
    // Preserve the shared owner list across session changes.
    let owner = PyList::new(py, [&dir, &os.call_method0(intern!(py, "getpid"))?])?;
    ctx.getattr(intern!(py, "_OWNER"))?
        .set_item(PySlice::full(py), owner)?;
    Ok(dir)
}

#[pyfunction]
fn pin_session_owner<'py>(ctx: &Obj<'py>, cache_dir: &Obj<'py>) -> PyResult<bool> {
    let py = ctx.py();
    let dir = ctx.call_method1(intern!(py, "session_dir"), (cache_dir,))?;
    if dir.is_none() {
        return Ok(false);
    }
    let owner = ctx.getattr(intern!(py, "_OWNER"))?;
    let pid = ctx
        .getattr(intern!(py, "os"))?
        .call_method0(intern!(py, "getpid"))?;
    owner.eq(PyList::new(py, [dir, pid])?)
}

#[pyfunction]
fn pin_ensure_session<'py>(ctx: &Obj<'py>, cache_dir: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let dir = ctx.call_method1(intern!(py, "session_dir"), (cache_dir,))?;
    if dir.is_truthy()? {
        Ok(dir)
    } else {
        ctx.call_method1(intern!(py, "start_session"), (cache_dir,))
    }
}

#[pyfunction]
fn pin_session_dir<'py>(ctx: &Obj<'py>, cache_dir: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let os = ctx.getattr(intern!(py, "os"))?;
    let env = os.getattr(intern!(py, "environ"))?;
    let dir = env.call_method1(
        intern!(py, "get"),
        (ctx.getattr(intern!(py, "SESSION_ENV"))?,),
    )?;
    if !dir.is_truthy()? || !cache_dir.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    // Use the host's lexical path rules, including Windows case folding. Do not resolve symlinks.
    let same_cache = || -> PyResult<bool> {
        let path = os.getattr(intern!(py, "path"))?;
        let normalize = |value: Obj<'py>| {
            let absolute = path.call_method1(intern!(py, "abspath"), (value,))?;
            path.call_method1(intern!(py, "normcase"), (absolute,))
        };
        let parent = path.call_method1(intern!(py, "dirname"), (&dir,))?;
        let inherited = normalize(path.call_method1(intern!(py, "dirname"), (parent,))?)?;
        let local = normalize(
            path.call_method1(intern!(py, "join"), (cache_dir, intern!(py, "pagesdata")))?,
        )?;
        Ok(!inherited.ne(local)?)
    };
    match same_cache() {
        Ok(true) => Ok(dir),
        Err(e) if !e.is_instance_of::<PyTypeError>(py) && !e.is_instance_of::<PyValueError>(py) => {
            Err(e)
        }
        _ => Ok(py.None().into_bound(py)),
    }
}
// A cached None is a decision. Only a missing key can consult disk or run a callback.
#[pyfunction]
fn pin_session_get<'py>(
    ctx: &Obj<'py>,
    cache_dir: &Obj<'py>,
    ident: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let dir = ctx.call_method1(intern!(py, "session_dir"), (cache_dir,))?;
    let root = if dir.is_truthy()? { &dir } else { cache_dir };
    let key = (root, ident).into_pyobject(py)?;
    let cached = locked(ctx, || {
        ctx.getattr(intern!(py, "_PROC"))?
            .cast::<PyDict>()?
            .get_item(&key)
    })?;
    if let Some(body) = cached {
        return Ok((true, body).into_pyobject(py)?.into_any());
    }
    if dir.is_none() {
        return Ok((false, py.None()).into_pyobject(py)?.into_any());
    }
    let path = ctx.call_method1("_entry", (&dir, ident))?;
    let entry = ctx.call_method1("_read_entry", (path, ident))?;
    let found = entry.get_item(0)?;
    if found.is_truthy()? {
        let body = entry.get_item(1)?;
        let decided = locked(ctx, || {
            ctx.getattr("_PROC")?
                .call_method1("setdefault", (key, body))
        })?;
        return Ok((found, decided).into_pyobject(py)?.into_any());
    }
    if !ctx.call_method1("session_pinned", (cache_dir,))?.is_none() {
        ctx.getattr("log")?.call_method1(
            "warning",
            (
                "pagesdata %s: not in the run's pin set: no data this run",
                ident,
            ),
        )?;
        let put = ctx.call_method1("session_put", (cache_dir, ident, py.None(), "unpinned"))?;
        return Ok((true, put.get_item(0)?).into_pyobject(py)?.into_any());
    }
    Ok(entry)
}

// Hard links and Windows rename publish the complete record without replacing a winner.
// Filesystems without links still arbitrate through O_EXCL, but readers can see partial JSON.
fn publish_decision<'py>(
    ctx: &Obj<'py>,
    os: &Obj<'py>,
    dir: &Obj<'py>,
    path: &Obj<'py>,
    tmp: &Obj<'py>,
    rec: &Bound<'py, PyDict>,
) -> PyResult<bool> {
    let py = ctx.py();
    mkdir(os, dir)?;
    ctx.call_method1("_pin_dump", (tmp, rec))?;
    let method = if os.getattr("name")?.eq("nt")? {
        "rename"
    } else {
        "link"
    };
    match os.call_method1(method, (tmp, path)) {
        Ok(_) => return Ok(true),
        Err(e) if e.is_instance_of::<PyFileExistsError>(py) => return Ok(false),
        Err(e) if e.is_instance_of::<PyOSError>(py) => (),
        Err(e) => return Err(e),
    }
    let flags = os
        .getattr("O_WRONLY")?
        .bitor(os.getattr("O_CREAT")?)?
        .bitor(os.getattr("O_EXCL")?)?;
    match os
        .call_method1("open", (path, flags))
        .and_then(|fd| ctx.call_method1("_pin_fd_dump", (fd, rec)))
    {
        Ok(_) => Ok(true),
        Err(e) if e.is_instance_of::<PyFileExistsError>(py) => Ok(false),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn pin_session_put<'py>(
    ctx: &Obj<'py>,
    cache_dir: &Obj<'py>,
    ident: &Obj<'py>,
    body: &Obj<'py>,
    who: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let dir = ctx.call_method1("session_dir", (cache_dir,))?;
    let root = if dir.is_truthy()? { &dir } else { cache_dir };
    let key = (root, ident).into_pyobject(py)?;
    let mut body = body.clone();
    let mut won = true;
    if !dir.is_none() {
        let path = ctx.call_method1("_entry", (&dir, ident))?;
        let os = ctx.getattr("os")?;
        let time = ctx.getattr("time")?;
        let rec = PyDict::new(py);
        rec.set_item("ident", ident)?;
        rec.set_item("body", &body)?;
        rec.set_item("pid", os.call_method0("getpid")?)?;
        rec.set_item("by", who)?;
        rec.set_item("at", time.call_method0("time")?)?;
        let tmp = intern!(py, "{}.{}-{}.part").call_method1(
            "format",
            (
                &path,
                os.call_method0("getpid")?,
                ctx.getattr("threading")?.call_method0("get_ident")?,
            ),
        )?;
        let result = match publish_decision(ctx, &os, &dir, &path, &tmp, &rec) {
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                // Unwritable folder: retain this process's own decision.
                ctx.getattr("log")
                    .and_then(|log| {
                        log.call_method1(
                            "warning",
                            (
                                "pagesdata session %s: %s: %s",
                                ident,
                                e.get_type(py).name()?,
                                e.value(py),
                            ),
                        )
                    })
                    .map(|_| true)
            }
            other => other,
        };
        if let Err(e) = os.call_method1("remove", (tmp,)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
        }
        won = result?;
        if !won {
            let winner = core::await_winner(
                || {
                    let entry = ctx.call_method1("_read_entry", (&path, ident))?;
                    if entry.get_item(0)?.is_truthy()? {
                        Ok(Some(entry.get_item(1)?))
                    } else {
                        Ok(None)
                    }
                },
                |delay| time.call_method1("sleep", (delay,)).map(|_| ()),
            )?;
            if let Some(value) = winner {
                body = value;
            }
        }
    }
    // Another thread may have decided while this call was doing I/O.
    locked(ctx, || {
        let cache = ctx.getattr("_PROC")?;
        let cache = cache.cast::<PyDict>()?;
        if let Some(old) = cache.get_item(&key)? {
            return Ok((old, false).into_pyobject(py)?.into_any());
        }
        cache.set_item(key, &body)?;
        Ok((body, won).into_pyobject(py)?.into_any())
    })
}

#[pyfunction]
fn pin_seed_session<'py>(
    ctx: &Obj<'py>,
    cache_dir: &Obj<'py>,
    datasets: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let dir = ctx.call_method1("start_session", (cache_dir,))?;
    let sorted = py.import("builtins")?.getattr("sorted")?;
    for ident in sorted.call1((datasets,))?.try_iter()? {
        let ident = ident?;
        let body = datasets.get_item(&ident)?;
        if !body.is_none() && !body.is_instance_of::<PyString>() {
            let msg =
                intern!(py, "pin {}: not a manifest's text").call_method1("format", (&ident,))?;
            return Err(PyValueError::new_err(msg.unbind()));
        }
        let put = ctx.call_method1("session_put", (cache_dir, &ident, &body, "pins"))?;
        // A local-only decision is insufficient. Workers must see the same bytes on disk.
        if put.get_item(0)?.ne(&body)? || {
            let path = ctx.call_method1("_entry", (&dir, &ident))?;
            ctx.call_method1("_read_entry", (path, &ident))?
                .ne((true, &body))?
        } {
            let msg = intern!(py, "pin {}: the session holds another decision")
                .call_method1("format", (&ident,))?;
            return Err(PyRuntimeError::new_err(msg.unbind()));
        }
    }
    let path = ctx
        .getattr("os")?
        .getattr("path")?
        .call_method1("join", (&dir, ctx.getattr("PINS_NAME")?))?;
    let marker = PyDict::new(py);
    marker.set_item("idents", sorted.call1((datasets,))?)?;
    let data = ctx
        .getattr("json")?
        .call_method1("dumps", (marker,))?
        .call_method1("encode", ("utf-8",))?;
    ctx.call_method1("write_atomic", (path, data))?;
    locked(ctx, || {
        ctx.getattr("_PINNED")?
            .call_method1("pop", (&dir, py.None()))
    })?;
    Ok(dir)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SESSION_PINS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(pin_start_session, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_owner, m)?)?;
    m.add_function(wrap_pyfunction!(pin_ensure_session, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_dir, m)?)?;
    m.add_function(wrap_pyfunction!(pin_entry, m)?)?;
    m.add_function(wrap_pyfunction!(pin_read_entry, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_get, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_pinned, m)?)?;
    m.add_function(wrap_pyfunction!(pin_seed_session, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_entries, m)?)?;
    m.add_function(wrap_pyfunction!(pin_session_put, m)?)?;
    Ok(())
}
