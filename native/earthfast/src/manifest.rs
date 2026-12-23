//! Dataset manifest acquisition, selection and refresh. Python supplies the
//! existing fetcher, timestamp parser, object hooks, and worker primitives.
mod core;
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

fn kw<'py>(py: Python<'py>, key: &str, value: bool) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(py);
    result.set_item(key, value)?;
    Ok(result)
}

fn locked<R>(m: &Obj<'_>, f: impl FnOnce() -> PyResult<R>) -> PyResult<R> {
    let py = m.py();
    let lock = m.getattr(intern!(py, "lock"))?;
    lock.call_method0(intern!(py, "acquire"))?;
    let res = f();
    lock.call_method0(intern!(py, "release"))?;
    res
}

// Preserve the original file bytes, including whitespace and line endings.
// The temporary name is private to this process and worker thread.
#[pyfunction]
fn mf_write_atomic<'py>(ctx: &Obj<'py>, path: &Obj<'py>, body: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    let os = ctx.getattr(intern!(py, "os"))?;
    let tmp = intern!(py, "{}.{}-{}.part").call_method1(
        "format",
        (
            path,
            os.call_method0("getpid")?,
            ctx.getattr("threading")?.call_method0("get_ident")?,
        ),
    )?;
    let remove = |original: &PyErr| -> PyResult<()> {
        match os.call_method1("remove", (&tmp,)) {
            Ok(_) => Ok(()),
            Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(()),
            Err(e) => {
                e.value(py).setattr("__context__", original.value(py))?;
                Err(e)
            }
        }
    };
    // Even an interrupted write must discard its partial file.
    if let Err(e) = ctx.call_method1("_mf_write", (&tmp, body)) {
        remove(&e)?;
        return Err(e);
    }
    if let Err(e) = os.call_method1("replace", (&tmp, path)) {
        if !e.is_instance_of::<PyOSError>(py) {
            return Err(e);
        }
        remove(&e)?;
        // On Windows another reader may keep an existing copy open.
        if !os
            .getattr("path")?
            .call_method1("exists", (path,))?
            .is_truthy()?
        {
            return Err(e);
        }
    }
    Ok(())
}

// Split request selection from response handling. A slow fetch can outlive
// the caller's deadline and must not retain an extension frame while waiting.
#[pyfunction]
fn mf_fetch_pin<'py>(ctx: &Obj<'py>, base: &Obj<'py>) -> PyResult<(Obj<'py>, &'static str)> {
    let url = intern!(ctx.py(), "{}/manifest.json").call_method1("format", (base,))?;
    Ok((url, "demand"))
}

#[pyfunction]
fn mf_parse_pin<'py>(
    ctx: &Obj<'py>,
    response: &Obj<'py>,
    d: &Obj<'py>,
    raw: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let body = response.getattr(intern!(py, "body"))?;
    let text = body.call_method1("decode", ("utf-8",))?;
    let got = ctx.getattr("json")?.call_method1("loads", (&text,))?;
    if !got.is_instance_of::<PyDict>() {
        return Err(PyValueError::new_err("the manifest is not an object"));
    }
    if d.is_truthy()? {
        let os = ctx.getattr("os")?;
        os.call_method("makedirs", (d,), Some(&kw(py, "exist_ok", true)?))?;
        let path = os
            .getattr("path")?
            .call_method1("join", (d, "manifest.json"))?;
        ctx.call_method1("write_atomic", (path, body))?;
    }
    if !raw.is_truthy()? {
        return Ok(got);
    }
    let timestamp = ctx.call_method1("_last_modified", (response,))?;
    Ok((got, text, timestamp).into_pyobject(py)?.into_any())
}

#[pyfunction]
fn mf_read_pin_text<'py>(ctx: &Obj<'py>, d: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = ctx.py();
    let missing = || (py.None().into_bound(py), py.None().into_bound(py));
    let read = || -> PyResult<_> {
        let paths = ctx.getattr("os")?.getattr("path")?;
        let path = paths.call_method1("join", (d, "manifest.json"))?;
        let now = ctx.getattr("time")?.call_method0("time")?;
        let age = now.sub(paths.call_method1("getmtime", (&path,))?)?;
        let text = ctx.call_method1("_mf_read_text", (path,))?;
        let parsed = ctx.getattr("json")?.call_method1("loads", (&text,))?;
        if parsed.is_instance_of::<PyDict>() {
            Ok((text, age))
        } else {
            Ok(missing())
        }
    };
    match read() {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            Ok(missing())
        }
        other => other,
    }
}

#[pyfunction]
fn mf_last_modified<'py>(ctx: &Obj<'py>, resp: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = ctx.py();
    let email = py.import("email.utils")?;
    let parse = || -> PyResult<_> {
        let headers = resp.getattr(intern!(py, "headers"))?;
        if !headers.is_truthy()? {
            return Ok(None);
        }
        let value = headers.call_method1(intern!(py, "get"), (intern!(py, "last-modified"),))?;
        if !value.is_truthy()? {
            return Ok(None);
        }
        let date = email.call_method1("parsedate_to_datetime", (value,))?;
        Ok(Some(date.call_method0("timestamp")?))
    };
    match parse() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyIndexError>(py)
                || e.is_instance_of::<PyAttributeError>(py) =>
        {
            Ok(None)
        }
        other => other,
    }
}

// Manifest state is still shared with dataset-specific Python callbacks.
// Set fields in initialization order, including on a partially failed init.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn mf_init<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    cache_dir: &Obj<'py>,
    fetcher: &Obj<'py>,
    name: &Obj<'py>,
    base: &Obj<'py>,
    ttl: &Obj<'py>,
    retry_s: &Obj<'py>,
    wait_s: &Obj<'py>,
    key: &Obj<'py>,
    on_change: &Obj<'py>,
    local: &Obj<'py>,
    recheck: &Obj<'py>,
) -> PyResult<()> {
    let py = ctx.py();
    m.setattr("name", name)?;
    m.setattr("cache_dir", cache_dir)?;
    if base.is_truthy()? {
        m.setattr("base", base)?;
    } else {
        let url = intern!(py, "{}/{}").call_method1("format", (ctx.getattr("PAGES")?, name))?;
        m.setattr("base", url)?;
    }
    let dir = if cache_dir.is_truthy()? {
        ctx.getattr("os")?
            .getattr("path")?
            .call_method1("join", (cache_dir, "pagesdata", name))?
    } else {
        py.None().into_bound(py)
    };
    m.setattr("dir", dir)?;
    m.setattr("fetcher", fetcher)?;
    m.setattr("ttl", ttl)?;
    m.setattr("retry_s", retry_s)?;
    m.setattr("wait_s", wait_s)?;
    m.setattr("key", key)?;
    m.setattr("on_change", on_change)?;
    m.setattr("local", local)?;
    m.setattr("recheck", recheck)?;
    m.setattr("lock", ctx.getattr("threading")?.call_method0("Lock")?)?;
    for field in ["manifest", "built", "data"] {
        m.setattr(field, py.None())?;
    }
    m.setattr("decided", false)?;
    m.setattr("mine", false)?;
    m.setattr("refresh_at", py.None())?;
    m.setattr("down_at", 0.0)?;
    let backoff = ctx.getattr("netfetch")?.getattr("Backoff")?;
    let ceiling = if ttl.gt(retry_s)? { ttl } else { retry_s };
    m.setattr("backoff", backoff.call1((retry_s, ceiling))?)?;
    m.setattr("fetching", py.None())?;
    m.setattr("missing", false)?;
    m.setattr("fault_none", true)?;
    m.setattr("any_build", false)?;
    m.setattr("_pages_seen", (-1e18_f64, py.None(), py.None()))
}

#[pyfunction]
fn mf_ident<'py>(_ctx: &Obj<'py>, m: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = m.py();
    let name = m.getattr(intern!(py, "name"))?;
    let base = m.getattr(intern!(py, "base"))?;
    if let (Ok(n), Ok(b)) = (name.cast_exact::<PyString>(), base.cast_exact::<PyString>()) {
        if let (Ok(n), Ok(b)) = (n.to_str(), b.to_str()) {
            return Ok(PyString::new(py, &format!("{n}|{b}")).into_any());
        }
    }
    intern!(py, "{}|{}").call_method1(intern!(py, "format"), (name, base))
}

// Only small plain integers and exact floats share the primitive clock
// arithmetic. Preserve Python operators for subclasses and custom values.
fn mf_seconds(v: &Obj<'_>) -> Option<f64> {
    if let Ok(x) = v.cast_exact::<PyFloat>() {
        return Some(x.value());
    }
    v.cast_exact::<PyInt>()
        .ok()?
        .extract::<i32>()
        .ok()
        .map(f64::from)
}

#[pyfunction]
fn mf_known<'py>(ctx: &Obj<'py>, m: &Obj<'py>, recheck_s: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let built = intern!(py, "built");
    // An undecided manifest can change between the condition and the return.
    if m.getattr(intern!(py, "decided"))?.is_truthy()? || !m.getattr(built)?.is_none() {
        return m.getattr(built);
    }

    let now = ctx
        .getattr(intern!(py, "time"))?
        .call_method0(intern!(py, "monotonic"))?;
    let last = match m.getattr(intern!(py, "_pin_at")) {
        Ok(v) => v,
        Err(e) if e.is_instance_of::<PyAttributeError>(py) => py.None().into_bound(py),
        Err(e) => return Err(e),
    };
    if !last.is_none() {
        if recheck_s.is_none() {
            return Ok(py.None().into_bound(py));
        }
        let due = match (
            now.cast_exact::<PyFloat>(),
            mf_seconds(&last),
            mf_seconds(recheck_s),
        ) {
            (Ok(now), Some(last), Some(interval)) => {
                core::pin_recheck_due(now.value(), last, interval)
            }
            _ => !now.sub(&last)?.le(recheck_s)?,
        };
        if !due {
            return Ok(py.None().into_bound(py));
        }
    }
    m.setattr(intern!(py, "_pin_at"), now)?;
    m.call_method(intern!(py, "_decide"), (), Some(&kw(py, "network", false)?))?;
    m.getattr(intern!(py, "built"))
}

#[pyfunction]
fn mf_current<'py>(ctx: &Obj<'py>, m: &Obj<'py>) -> PyResult<Plan<'py>> {
    let py = ctx.py();
    let source = m.getattr(intern!(py, "local"))?;
    if !source.is_none() {
        let dir = source.call0()?;
        if !dir.is_none() {
            let existing = locked(m, || m.getattr(intern!(py, "manifest")))?;
            if !existing.is_none() {
                return ready(existing);
            }
            let load = || {
                let path = ctx
                    .getattr("os")?
                    .getattr("path")?
                    .call_method1("join", (&dir, "manifest.json"))?;
                ctx.call_method1("_mf_load", (path,))
            };
            let got = match load() {
                Ok(v) => v,
                Err(e)
                    if e.is_instance_of::<PyOSError>(py)
                        || e.is_instance_of::<PyValueError>(py) =>
                {
                    ctx.getattr("log")?.call_method1(
                        "warning",
                        ("%s: %s: %s", m.getattr("name")?, dir, e.value(py)),
                    )?;
                    py.None().into_bound(py)
                }
                Err(e) => return Err(e),
            };
            return ready(m.call_method1(intern!(py, "_take"), (got,))?);
        }
    }
    if !m.getattr(intern!(py, "decided"))?.is_truthy()? {
        if m.getattr(intern!(py, "fetcher"))?.is_none() {
            return ready(py.None().into_bound(py));
        }
        return Ok((
            Some((
                m.getattr("_decide")?,
                PyTuple::empty(py),
                Some(kw(py, "network", true)?),
            )),
            "current".into_pyobject(py)?.into_any(),
        ));
    }
    ready(selected_manifest(m)?)
}

fn selected_manifest<'py>(m: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = m.py();
    if !m.getattr(intern!(py, "refresh_at"))?.is_none() {
        m.call_method0(intern!(py, "_maybe_refresh"))?;
    }
    m.getattr(intern!(py, "manifest"))
}

// Caller holds m.lock. Resolve the key and host before changing the selected
// manifest. A change callback must see all fields, including ownership.
fn mf_install<'py>(ctx: &Obj<'py>, m: &Obj<'py>, got: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let key = if got.is_none() {
        py.None().into_bound(py)
    } else {
        m.call_method1("key", (got,))?
    };
    let changed = key.rich_compare(m.getattr("built")?, pyo3::pyclass::CompareOp::Ne)?;
    let data = ctx.call_method1("data_url", (got,))?;
    m.setattr("manifest", got)?;
    m.setattr("built", key)?;
    m.setattr("data", data)?;
    Ok(changed)
}

#[pyfunction]
fn mf_take<'py>(ctx: &Obj<'py>, m: &Obj<'py>, got: &Obj<'py>) -> PyResult<Obj<'py>> {
    locked(m, || {
        if got.is_none() {
            m.setattr("down_at", ctx.getattr("time")?.call_method0("time")?)?;
        } else if mf_install(ctx, m, got)?.is_truthy()? {
            m.call_method0("_changed")?;
        }
        m.getattr("manifest")
    })
}

fn mf_pin_age<'py>(ctx: &Obj<'py>, m: &Obj<'py>) -> PyResult<Obj<'py>> {
    let now = ctx.getattr("time")?.call_method0("time")?;
    let path = ctx.getattr("os")?.getattr("path")?;
    let file = path.call_method1("join", (m.getattr("dir")?, "manifest.json"))?;
    now.sub(path.call_method1("getmtime", (file,))?)
}

fn mf_deadline<'py>(ctx: &Obj<'py>, m: &Obj<'py>, age: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let now = ctx.getattr("time")?.call_method0("time")?;
    let ttl = m.getattr("ttl")?;
    let zero = PyFloat::new(py, 0.0).into_any();
    let elapsed = if age.is_truthy()? { age } else { &zero };
    match (
        now.cast_exact::<PyFloat>(),
        mf_seconds(&ttl),
        mf_seconds(elapsed),
    ) {
        (Ok(now), Some(ttl), Some(age)) => {
            Ok(PyFloat::new(py, core::pin_refresh_at(now.value(), ttl, age)).into_any())
        }
        _ => {
            let remaining = ttl.sub(elapsed)?;
            now.add(if remaining.gt(&zero)? {
                remaining
            } else {
                zero
            })
        }
    }
}

#[pyfunction]
fn mf_adopt<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    text: &Obj<'py>,
    mine: &Obj<'py>,
    age: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let mut got = py.None().into_bound(py);
    if !text.is_none() {
        match ctx.getattr("json")?.call_method1("loads", (text,)) {
            Ok(obj) if obj.is_instance_of::<PyDict>() => got = obj,
            Ok(_) => (),
            Err(e) if e.is_instance_of::<PyValueError>(py) => (),
            Err(e) => return Err(e),
        }
    }
    let mut age = age.clone();
    let mut owner = mine.clone();
    // A seeded run never refreshes. Otherwise the main process also refreshes
    // on behalf of a worker that first made the decision.
    if !ctx
        .call_method1("session_pinned", (m.getattr("cache_dir")?,))?
        .is_none()
    {
        owner = false.into_pyobject(py)?.to_owned().into_any();
    } else if !owner.is_truthy()?
        && !got.is_none()
        && m.getattr("dir")?.is_truthy()?
        && ctx
            .call_method1("session_owner", (m.getattr("cache_dir")?,))?
            .is_truthy()?
    {
        owner = true.into_pyobject(py)?.to_owned().into_any();
        age = match mf_pin_age(ctx, m) {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyOSError>(py) => py.None().into_bound(py),
            Err(e) => return Err(e),
        };
    }
    locked(m, || {
        if m.getattr("decided")?.is_truthy()? {
            return m.getattr("manifest");
        }
        let changed = mf_install(ctx, m, &got)?;
        let own = owner.is_truthy()?;
        m.setattr("decided", true)?;
        m.setattr("mine", own)?;
        if owner.is_truthy()?
            && !got.is_none()
            && m.getattr("dir")?.is_truthy()?
            && !m.getattr("fetcher")?.is_none()
        {
            m.setattr("refresh_at", mf_deadline(ctx, m, &age)?)?;
        }
        if changed.is_truthy()? {
            m.call_method0("_changed")?;
        }
        m.getattr("manifest")
    })
}

#[pyfunction]
fn mf_changed<'py>(_ctx: &Obj<'py>, m: &Obj<'py>) -> PyResult<()> {
    let callback = m.getattr("on_change")?;
    if !callback.is_none() {
        callback.call0()?;
    }
    Ok(())
}

#[pyfunction]
fn mf_build<'py>(_ctx: &Obj<'py>, m: &Obj<'py>) -> PyResult<Plan<'py>> {
    let py = m.py();
    Ok((
        Some((m.getattr("current")?, PyTuple::empty(py), None)),
        "build".into_pyobject(py)?.into_any(),
    ))
}

fn manifest_thread<'py>(ctx: &Obj<'py>, m: &Obj<'py>, target: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let options = kw(py, "daemon", true)?;
    options.set_item("target", target)?;
    let name = intern!(py, "{}-manifest").call_method1("format", (m.getattr("name")?,))?;
    options.set_item("name", name)?;
    ctx.getattr("threading")?
        .call_method("Thread", (), Some(&options))
}

// Release ownership before waking a waiter. As in a finally clause, this also
// runs when publication, a callback, or the network thread itself failed.
fn finish_manifest<T>(m: &Obj<'_>, outcome: PyResult<T>) -> PyResult<T> {
    let event = locked(m, || {
        let old = m.getattr("fetching")?;
        m.setattr("fetching", m.py().None())?;
        Ok(old)
    })?;
    if !event.is_none() {
        event.call_method0("set")?;
    }
    outcome
}

fn publish_manifest<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    ident: &Obj<'py>,
    text: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    ctx.call_method1(
        "session_put",
        (m.getattr("cache_dir")?, ident, text, m.getattr("name")?),
    )
}

#[pyfunction]
fn mf_first_reply<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    out: &Obj<'py>,
    reply: &Obj<'py>,
) -> PyResult<()> {
    // A timeout may observe a partial result. Text and Last-Modified are
    // visible before the clock and key calls, whose results commit together.
    let doc = reply.get_item(0)?;
    let text = reply.get_item(1)?;
    let modified = reply.get_item(2)?;
    out.set_item("text", text)?;
    out.set_item("lm", modified)?;
    let at = ctx.getattr("time")?.call_method0("monotonic")?;
    let built = m.call_method1("key", (doc,))?;
    out.set_item("at", at)?;
    out.set_item("built", built)
}

fn no_manifest<'py>(ctx: &Obj<'py>, m: &Obj<'py>, error: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    locked(m, || {
        m.setattr("down_at", ctx.getattr("time")?.call_method0("time")?)?;
        let missing = error.is_instance(&ctx.getattr("netfetch")?.getattr("NotFound")?)?;
        m.setattr("missing", missing)
    })?;
    if !m.getattr("missing")?.is_truthy()? && m.getattr("fault_none")?.is_truthy()? {
        py.import("revisit")?.call_method0("fault")?;
    }
    let reason = if error.is_none() {
        intern!(py, "no answer in {:.0f} s").call_method1("format", (m.getattr("wait_s")?,))?
    } else {
        intern!(py, "{}: {}").call_method1("format", (error.get_type().name()?, error))?
    };
    ctx.getattr("log")?.call_method1(
        "info",
        (
            "%s manifest: none for this run (%s)",
            m.getattr("name")?,
            reason,
        ),
    )?;
    Ok(())
}

// Return through every Rust frame before a daemon blocks in Python. A
// caller may wait up to 90 seconds while the exit guard allows only three.
type Call<'py> = (Obj<'py>, Bound<'py, PyTuple>, Option<Bound<'py, PyDict>>);
type Plan<'py> = (Option<Call<'py>>, Obj<'py>);

fn ready(value: Obj<'_>) -> PyResult<Plan<'_>> {
    Ok((None, value))
}

fn wait_plan<'py>(
    m: &Obj<'py>,
    action: Obj<'py>,
    ident: Obj<'py>,
    out: Option<Obj<'py>>,
) -> PyResult<Plan<'py>> {
    let py = m.py();
    let args = (m.getattr("wait_s")?,).into_pyobject(py)?;
    let state = (ident, out).into_pyobject(py)?.into_any();
    Ok((Some((action, args, None)), state))
}

fn start_fetch<'py>(ctx: &Obj<'py>, m: &Obj<'py>, ident: Obj<'py>) -> PyResult<Plan<'py>> {
    let out = PyDict::new(ctx.py()).into_any();
    let target = ctx.call_method1("_mf_first_request", (m, &out))?;
    let thread = manifest_thread(ctx, m, &target)?;
    thread.call_method0("start")?;
    wait_plan(m, thread.getattr("join")?, ident, Some(out))
}

fn accept_reply<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    ident: &Obj<'py>,
    out: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let text = out.call_method1("get", ("text",))?;
    let error = out.call_method1("get", ("error",))?;
    if text.is_none() {
        no_manifest(ctx, m, &error)?;
    }
    let decision = publish_manifest(ctx, m, ident, &text)?;
    let got = decision.get_item(0)?;
    let won = decision.get_item(1)?;
    if !text.is_none() {
        locked(m, || {
            m.setattr(
                "_pages_seen",
                (
                    out.get_item("at")?,
                    out.get_item("built")?,
                    out.get_item("lm")?,
                ),
            )
        })?;
    }
    let mine = won.is_truthy()? && !text.is_none() && got.eq(&text)?;
    m.call_method1("_adopt", (got, mine, 0.0))
}

#[pyfunction]
fn mf_decide<'py>(ctx: &Obj<'py>, m: &Obj<'py>, network: &Obj<'py>) -> PyResult<Plan<'py>> {
    let py = ctx.py();
    let ident = m.call_method0("ident")?;
    let session = ctx.call_method1("session_get", (m.getattr("cache_dir")?, &ident))?;
    if session.get_item(0)?.is_truthy()? {
        return ready(m.call_method1("_adopt", (session.get_item(1)?, false))?);
    }
    let dir = m.getattr("dir")?;
    if dir.is_truthy()? {
        let disk = ctx.call_method1("read_pin_text", (dir,))?;
        let text = disk.get_item(0)?;
        if !text.is_none() {
            let pin = publish_manifest(ctx, m, &ident, &text)?;
            return ready(m.call_method1(
                "_adopt",
                (pin.get_item(0)?, pin.get_item(1)?, disk.get_item(1)?),
            )?);
        }
    }
    if !network.is_truthy()? {
        return ready(py.None().into_bound(py));
    }
    let request = locked(m, || {
        let decided = if m.getattr("decided")?.is_truthy()? {
            Some(m.getattr("manifest")?)
        } else {
            None
        };
        core::first_request(
            decided,
            || {
                let event = m.getattr("fetching")?;
                Ok((!event.is_none()).then_some(event))
            },
            || m.setattr("fetching", ctx.getattr("threading")?.call_method0("Event")?),
        )
    })?;
    match request {
        core::FirstRequest::Decided(doc) => ready(doc),
        core::FirstRequest::Wait(event) => wait_plan(m, event.getattr("wait")?, ident, None),
        core::FirstRequest::Fetch => match start_fetch(ctx, m, ident) {
            Ok(plan) => Ok(plan),
            Err(e) => finish_manifest(m, Err(e)),
        },
    }
}

#[pyfunction]
fn mf_resume<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    state: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let completed = || {
        if error.is_none() {
            Ok(())
        } else {
            Err(PyErr::from_value(error.clone()))
        }
    };
    if let Ok(step) = state.cast_exact::<PyString>() {
        completed()?;
        return match step.to_str()? {
            "current" => selected_manifest(m),
            "build" => m.getattr(intern!(py, "built")),
            _ => Err(PyValueError::new_err("invalid manifest continuation")),
        };
    }
    let (ident, out): (Obj<'py>, Option<Obj<'py>>) = state.extract()?;
    if let Some(reply) = out {
        // Only the leader owns the event, even if its join just failed.
        return finish_manifest(
            m,
            completed().and_then(|_| accept_reply(ctx, m, &ident, &reply)),
        );
    }
    completed()?;
    let doc = locked(m, || {
        if m.getattr("decided")?.is_truthy()? {
            return Ok(Some(m.getattr("manifest")?));
        }
        Ok(None)
    })?;
    if let Some(doc) = doc {
        return Ok(doc);
    }
    let winner = publish_manifest(ctx, m, &ident, &py.None().into_bound(py))?;
    m.call_method1("_adopt", (winner.get_item(0)?, false))
}

#[pyfunction]
fn mf_maybe_refresh<'py>(ctx: &Obj<'py>, m: &Obj<'py>) -> PyResult<()> {
    let now = ctx.getattr("time")?.call_method0("time")?;
    let start = locked(m, || {
        let at = m.getattr("refresh_at")?;
        if at.is_none()
            || now.lt(&at)?
            || !m.getattr("fetching")?.is_none()
            || !m
                .getattr("backoff")?
                .call_method1("due", (&now,))?
                .is_truthy()?
        {
            return Ok(false);
        }
        m.setattr("fetching", ctx.getattr("threading")?.call_method0("Event")?)?;
        m.setattr("refresh_at", m.py().None())?;
        Ok(true)
    })?;
    if start {
        manifest_thread(ctx, m, &m.getattr("_refresh")?)?.call_method0("start")?;
    }
    Ok(())
}

// The background I/O adapter forwards the original timestamp and either the
// reply or the error. Refresh never replaces a build in the current session.
#[pyfunction]
fn mf_refresh<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    now: &Obj<'py>,
    got: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<()> {
    let apply = || -> PyResult<()> {
        if !error.is_none() {
            if !error.is_instance_of::<PyException>() {
                return Err(PyErr::from_value(error.clone()));
            }
            return locked(m, || {
                let label = intern!(ctx.py(), "{} manifest")
                    .call_method1("format", (m.getattr("name")?,))?;
                ctx.getattr("netfetch")?.call_method1(
                    "refresh_failed",
                    (
                        ctx.getattr("log")?,
                        m.getattr("backoff")?,
                        now,
                        label,
                        error,
                    ),
                )?;
                m.setattr("refresh_at", m.getattr("backoff")?.getattr("until")?)
            });
        }
        let built = locked(m, || {
            m.getattr("backoff")?.call_method0("ok")?;
            m.setattr("refresh_at", now.add(m.getattr("ttl")?)?)?;
            m.call_method1("key", (got,))
        })?;
        if built.ne(m.getattr("built")?)? {
            ctx.getattr("log")?.call_method1(
                "info",
                (
                    "%s: build %s pinned for the next start (this run keeps %s)",
                    m.getattr("name")?,
                    built,
                    m.getattr("built")?,
                ),
            )?;
        }
        Ok(())
    };
    finish_manifest(m, apply())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MANIFEST_ABI", 1)?;
    m.add_function(wrap_pyfunction!(mf_write_atomic, m)?)?;
    m.add_function(wrap_pyfunction!(mf_fetch_pin, m)?)?;
    m.add_function(wrap_pyfunction!(mf_parse_pin, m)?)?;
    m.add_function(wrap_pyfunction!(mf_read_pin_text, m)?)?;
    m.add_function(wrap_pyfunction!(mf_last_modified, m)?)?;
    m.add_function(wrap_pyfunction!(mf_init, m)?)?;
    m.add_function(wrap_pyfunction!(mf_ident, m)?)?;
    m.add_function(wrap_pyfunction!(mf_known, m)?)?;
    m.add_function(wrap_pyfunction!(mf_current, m)?)?;
    m.add_function(wrap_pyfunction!(mf_take, m)?)?;
    m.add_function(wrap_pyfunction!(mf_adopt, m)?)?;
    m.add_function(wrap_pyfunction!(mf_changed, m)?)?;
    m.add_function(wrap_pyfunction!(mf_build, m)?)?;
    m.add_function(wrap_pyfunction!(mf_first_reply, m)?)?;
    m.add_function(wrap_pyfunction!(mf_decide, m)?)?;
    m.add_function(wrap_pyfunction!(mf_resume, m)?)?;
    m.add_function(wrap_pyfunction!(mf_maybe_refresh, m)?)?;
    m.add_function(wrap_pyfunction!(mf_refresh, m)?)?;
    Ok(())
}
