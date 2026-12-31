//! Manifest selection and scheduling. Session reads, locks, callbacks,
//! thread management and file publication belong to the host.
mod core;
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn mf_fetch_pin<'py>(ctx: &Obj<'py>, base: &Obj<'py>) -> PyResult<(Obj<'py>, &'static str)> {
    let url = intern!(ctx.py(), "{}/manifest.json").call_method1("format", (base,))?;
    Ok((url, "demand"))
}

#[pyfunction]
fn mf_parse_pin<'py>(
    ctx: &Obj<'py>,
    response: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    let py = ctx.py();
    let body = response.getattr(intern!(py, "body"))?;
    let text = body.call_method1("decode", ("utf-8",))?;
    let got = ctx.getattr("json")?.call_method1("loads", (&text,))?;
    if !got.is_instance_of::<PyDict>() {
        return Err(PyValueError::new_err("the manifest is not an object"));
    }
    Ok((got, text, body))
}

#[pyfunction]
fn mf_document<'py>(ctx: &Obj<'py>, text: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    if text.is_none() {
        return Ok(None);
    }
    match ctx.getattr("json")?.call_method1("loads", (text,)) {
        Ok(obj) => Ok(obj.is_instance_of::<PyDict>().then_some(obj)),
        Err(e) if e.is_instance_of::<PyValueError>(ctx.py()) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn mf_last_modified<'py>(ctx: &Obj<'py>, resp: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = ctx.py();
    let email = ctx.getattr("email")?.getattr("utils")?;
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
fn mf_known<'py>(ctx: &Obj<'py>, m: &Obj<'py>, recheck_s: &Obj<'py>) -> PyResult<(bool, Obj<'py>)> {
    let py = ctx.py();
    let built = intern!(py, "built");
    // An undecided manifest can change between the condition and the return.
    if m.getattr(intern!(py, "decided"))?.is_truthy()? || !m.getattr(built)?.is_none() {
        return Ok((false, m.getattr(built)?));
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
            return Ok((false, py.None().into_bound(py)));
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
            return Ok((false, py.None().into_bound(py)));
        }
    }
    m.setattr(intern!(py, "_pin_at"), now)?;
    Ok((true, py.None().into_bound(py)))
}

#[pyfunction]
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
fn mf_owner(pinned: bool, mine: bool, valid: bool, local: bool) -> &'static str {
    if pinned {
        "never"
    } else if mine {
        "mine"
    } else if valid && local {
        "check"
    } else {
        "never"
    }
}

#[pyfunction]
fn mf_current(decided: bool, offline: bool) -> &'static str {
    if decided {
        "selected"
    } else if offline {
        "missing"
    } else {
        "decide"
    }
}

/// The host holds the manifest lock until it publishes a new event.
#[pyfunction]
fn mf_first_request(decided: bool, in_flight: bool) -> &'static str {
    let action = core::first_request(
        decided.then_some(()),
        || Ok::<_, std::convert::Infallible>(in_flight.then_some(())),
        || Ok(()),
    )
    .unwrap();
    match action {
        core::FirstRequest::Decided(()) => "selected",
        core::FirstRequest::Wait(()) => "wait",
        core::FirstRequest::Fetch => "fetch",
    }
}

#[pyfunction]
fn mf_mine(won: bool, text: &Obj<'_>, chosen: &Obj<'_>) -> PyResult<bool> {
    Ok(won && !text.is_none() && chosen.eq(text)?)
}

#[pyfunction]
fn mf_refresh_due(now: &Obj<'_>, at: &Obj<'_>, busy: bool) -> PyResult<bool> {
    Ok(!at.is_none() && !now.lt(at)? && !busy)
}

#[pyfunction]
fn mf_failure<'py>(error: &Obj<'py>, wait: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = error.py();
    if error.is_none() {
        intern!(py, "no answer in {:.0f} s").call_method1("format", (wait,))
    } else {
        intern!(py, "{}: {}").call_method1("format", (error.get_type().name()?, error))
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MANIFEST_ABI", 2)?;
    m.add_function(wrap_pyfunction!(mf_fetch_pin, m)?)?;
    m.add_function(wrap_pyfunction!(mf_parse_pin, m)?)?;
    m.add_function(wrap_pyfunction!(mf_document, m)?)?;
    m.add_function(wrap_pyfunction!(mf_last_modified, m)?)?;
    m.add_function(wrap_pyfunction!(mf_init, m)?)?;
    m.add_function(wrap_pyfunction!(mf_ident, m)?)?;
    m.add_function(wrap_pyfunction!(mf_known, m)?)?;
    m.add_function(wrap_pyfunction!(mf_deadline, m)?)?;
    m.add_function(wrap_pyfunction!(mf_owner, m)?)?;
    m.add_function(wrap_pyfunction!(mf_current, m)?)?;
    m.add_function(wrap_pyfunction!(mf_first_request, m)?)?;
    m.add_function(wrap_pyfunction!(mf_mine, m)?)?;
    m.add_function(wrap_pyfunction!(mf_refresh_due, m)?)?;
    m.add_function(wrap_pyfunction!(mf_failure, m)?)?;
    Ok(())
}
