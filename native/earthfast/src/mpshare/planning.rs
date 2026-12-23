//! The sharing hub belongs to one player. Reconnecting replaces its sender,
//! so requests, expiry and the token budget must stay on that same hub.
use pyo3::{exceptions::PyOSError, intern, prelude::*, types::*, IntoPyObjectExt};

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn mp_weight<'py>(ctx: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let budget = py.import("budget")?;
    let cpus = ctx.getattr("os")?.call_method0("cpu_count")?;
    let threads = if cpus.is_truthy()? {
        cpus
    } else {
        4.into_bound_py_any(py)?
    };
    let factor = if budget.call_method0("small_machine")?.is_truthy()? {
        0.5
    } else {
        1.0
    };
    py.import("builtins")?
        .call_method1("round", (threads.mul(factor)?, 1))
}

fn path<'py>(ctx: &Obj<'py>, cache: &Obj<'py>, name: &str) -> PyResult<Obj<'py>> {
    ctx.getattr("os")?
        .getattr("path")?
        .call_method1("join", (cache, ctx.getattr("SUBDIR")?, name))
}

#[pyfunction]
fn mp_init<'py>(
    ctx: &Obj<'py>,
    hub: &Obj<'py>,
    send: &Obj<'py>,
    cache: &Obj<'py>,
    store: &Obj<'py>,
) -> PyResult<()> {
    let py = ctx.py();
    hub.setattr("send_mod", send)?;
    hub.setattr("cache_dir", cache)?;
    hub.setattr("_store", store)?;
    hub.setattr("lock", ctx.getattr("threading")?.call_method0("Lock")?)?;
    let collections = ctx.getattr("collections")?;
    hub.setattr("out", collections.call_method0("deque")?)?;
    let builtins = py.import("builtins")?;
    let tokens = builtins.call_method1("float", (ctx.getattr("BURST")?,))?;
    let now = ctx.getattr("time")?.call_method0("monotonic")?;
    hub.setattr("tokens", tokens)?;
    hub.setattr("t_tokens", now)?;
    hub.setattr("parts", PyDict::new(py))?;
    hub.setattr("seq", 0)?;
    hub.setattr("stats", collections.call_method0("Counter")?)?;
    hub.setattr("code", py.None())?;
    hub.setattr("sent_hello", py.None())?;
    hub.setattr("wanted", PyDict::new(py))?;
    hub.setattr("missed", PyDict::new(py))?;
    hub.setattr("uploaded", PySet::empty(py)?)?;
    hub.setattr("probe_sent", false)?;
    let start = || -> PyResult<()> {
        let kw = PyDict::new(py);
        kw.set_item("exist_ok", true)?;
        ctx.getattr("os")?
            .call_method("makedirs", (path(ctx, cache, "out")?,), Some(&kw))?;
        let open = match ctx.getattr("open") {
            Ok(value) => value,
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) => {
                builtins.getattr("open")?
            }
            Err(e) => return Err(e),
        };
        open.call1((path(ctx, cache, "active")?, "w"))?
            .call_method0("close")?;
        Ok(())
    };
    if let Err(err) = start() {
        if !err.is_instance_of::<PyOSError>(py) {
            return Err(err);
        }
        if let Err(log_error) = ctx
            .getattr("log")
            .and_then(|log| log.call_method1("warning", ("share: %s", err.value(py))))
        {
            if !log_error.value(py).is(err.value(py)) {
                log_error.set_context(py, Some(err))
            }
            return Err(log_error);
        }
    }
    Ok(())
}

#[pyfunction]
fn mp_close(ctx: &Obj<'_>, hub: &Obj<'_>) -> PyResult<()> {
    let remove = || {
        ctx.getattr("os")?.call_method1(
            "remove",
            (path(ctx, &hub.getattr("cache_dir")?, "active")?,),
        )
    };
    match remove() {
        Err(e) if !e.is_instance_of::<PyOSError>(ctx.py()) => Err(e),
        _ => Ok(()),
    }
}

#[pyfunction]
fn mp_store<'py>(hub: &Obj<'py>) -> PyResult<Obj<'py>> {
    let key = intern!(hub.py(), "_store");
    if hub.getattr(key)?.is_callable() {
        hub.call_method0(key)
    } else {
        hub.getattr(key)
    }
}

fn cosine<'py>(ctx: &Obj<'py>, lat: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    if let Ok(v) = lat.cast_exact::<PyFloat>() {
        return libm::cos(v.value().to_radians()).into_bound_py_any(py);
    }
    let radians = ctx
        .getattr(intern!(py, "math"))?
        .call_method1(intern!(py, "radians"), (lat,))?;
    ctx.getattr(intern!(py, "dmath"))?
        .call_method1(intern!(py, "cos"), (radians,))
}

fn scale<'py>(ctx: &Obj<'py>, lat: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let cos = cosine(ctx, lat)?;
    let floor = PyFloat::new(py, 0.01);
    let divisor = if floor.gt(&cos)? {
        floor.into_any()
    } else {
        cos
    };
    PyFloat::new(py, 111320.0).as_any().mul(divisor)
}

// One scale per player position. For ordinary doubles this is the same
// deterministic libm cosine as the dmath extension. Keep numeric protocols
// for non-primitive coordinates and both observable center calls per key.
fn distance<'py>(
    ctx: &Obj<'py>,
    key: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    cos: Option<f64>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let center = intern!(py, "center");
    let dy = key.call_method0(center)?.get_item(0)?.sub(lat)?;
    let y2 = dy.mul(&dy)?;
    let dx = key.call_method0(center)?.get_item(1)?.sub(lon)?;
    if let (Some(c), Ok(x), Ok(y)) = (cos, dx.cast_exact::<PyFloat>(), y2.cast_exact::<PyFloat>()) {
        let x = x.value() * c;
        return (y.value() + x * x).into_bound_py_any(py);
    }
    let x = dx.mul(cosine(ctx, lat)?)?;
    y2.add(x.mul(&x)?)
}

fn candidates<'py>(
    ctx: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    vx: &Obj<'py>,
    vy: &Obj<'py>,
    map: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let cells = PyList::empty(py);
    let cos = lat
        .cast_exact::<PyFloat>()
        .ok()
        .map(|v| libm::cos(v.value().to_radians()));
    let zero = PyFloat::new(py, 0.).into_any();
    let radius = ctx.getattr("PREFETCH_M")?;
    let ahead = (
        vx.mul(ctx.getattr("AHEAD_S")?)?,
        vy.mul(ctx.getattr("AHEAD_S")?)?,
        radius.mul(0.6)?,
    );
    let kw = PyDict::new(py);
    kw.set_item("max_cells", 400)?;
    for (ax, ay, r) in [(zero.clone(), zero, radius), ahead] {
        if r.le(0)? || (ax.eq(0)? && ay.eq(0)? && !cells.is_empty()) {
            continue;
        }
        let keys = if let (Ok(y), Ok(x), Ok(e), Ok(n), Ok(rad)) = (
            lat.cast_exact::<PyFloat>(),
            lon.cast_exact::<PyFloat>(),
            ax.cast_exact::<PyFloat>(),
            ay.cast_exact::<PyFloat>(),
            r.cast_exact::<PyFloat>(),
        ) {
            let [s, w, n, e] =
                super::coverage::window(y.value(), x.value(), e.value(), n.value(), rad.value());
            map.call_method(intern!(py, "cells_for_bbox"), (s, w, n, e), Some(&kw))?
        } else {
            // Preserve numeric protocols for host scalars, including NumPy.
            let cl = lat.add(ay.div(111320.)?)?;
            let cg = lon.add(ax.div(scale(ctx, lat)?)?)?;
            let dl = r.div(111320.)?;
            let dg = r.div(scale(ctx, &cl)?)?;
            let bbox = (cl.sub(&dl)?, cg.sub(&dg)?, cl.add(dl)?, cg.add(dg)?);
            map.call_method(intern!(py, "cells_for_bbox"), bbox, Some(&kw))?
        };
        for key in keys.try_iter()? {
            let key = key?;
            let score = distance(ctx, &key, lat, lon, cos)?;
            let cell = (
                key.getattr(intern!(py, "z"))?,
                key.getattr(intern!(py, "x"))?,
                key.getattr(intern!(py, "y"))?,
            );
            cells.append((score, cell))?;
        }
    }
    // The cell tuple breaks equal distance ties. Preserve Python comparison
    // and hash semantics for custom cell providers and numeric subclasses.
    let builtins = py.import("builtins")?;
    builtins.call_method1("sorted", (builtins.call_method1("set", (cells,))?,))
}

#[pyfunction]
fn mp_prefetch<'py>(
    ctx: &Obj<'py>,
    hub: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    vx: &Obj<'py>,
    vy: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<usize> {
    let py = ctx.py();
    let store = hub.call_method0(intern!(py, "store"))?;
    if store.is_none() || hub.getattr(intern!(py, "code"))?.is_none() {
        return Ok(0);
    }
    let map = py.import("mapcells")?;
    let time = if now.is_none() {
        ctx.getattr("time")?.call_method0("monotonic")?
    } else {
        now.clone()
    };
    let cells = candidates(ctx, lat, lon, vx, vy, map.as_any())?;
    let items = PyList::empty(py);
    let asked = PySet::empty(py)?;
    for entry in hub
        .getattr(intern!(py, "wanted"))?
        .call_method0(intern!(py, "values"))?
        .try_iter()?
    {
        asked.add(entry?.get_item(1)?)?;
    }
    for pair in cells.try_iter()? {
        let cell = pair?.get_item(1)?;
        if asked.contains(&cell)? {
            continue;
        }
        let last = hub
            .getattr(intern!(py, "missed"))?
            .call_method1(intern!(py, "get"), (&cell, -1e9))?;
        if time
            .sub(last)?
            .lt(ctx.getattr(intern!(py, "ASK_AGAIN_S"))?)?
            || store
                .call_method1(intern!(py, "has"), (&cell,))?
                .is_truthy()?
            || ctx
                .call_method1(intern!(py, "local_only"), (&cell,))?
                .is_truthy()?
        {
            continue;
        }
        let key = intern!(py, "plans/{}/{}_{}_{}").call_method1(
            "format",
            (
                store.getattr(intern!(py, "signature"))?,
                cell.get_item(0)?,
                cell.get_item(1)?,
                cell.get_item(2)?,
            ),
        )?;
        let iid = ctx.call_method1(
            intern!(py, "item_id"),
            (hub.getattr(intern!(py, "code"))?, &key),
        )?;
        hub.getattr(intern!(py, "wanted"))?
            .set_item(&iid, (&key, &cell, &time))?;
        ctx.call_method1(
            intern!(py, "_mark"),
            (
                hub.getattr(intern!(py, "cache_dir"))?,
                store.getattr(intern!(py, "signature"))?,
                cell,
                true,
            ),
        )?;
        let item = PyDict::new(py);
        item.set_item(intern!(py, "iid"), iid)?;
        item.set_item(intern!(py, "key"), key)?;
        item.set_item("c", hub.getattr(intern!(py, "code"))?)?;
        items.append(item)?;
    }
    let step = ctx.getattr(intern!(py, "WANT_BATCH"))?;
    let builtins = py.import("builtins")?;
    for start in builtins
        .call_method1(intern!(py, "range"), (0, items.len(), &step))?
        .try_iter()?
    {
        let start = start?;
        let msg = PyDict::new(py);
        msg.set_item("t", "w")?;
        let span = builtins.call_method1(
            "slice",
            (&start, start.add(ctx.getattr(intern!(py, "WANT_BATCH"))?)?),
        )?;
        msg.set_item(intern!(py, "items"), items.as_any().get_item(span)?)?;
        hub.call_method1(intern!(py, "_queue"), (msg,))?;
    }
    // Expire only after requests have been queued. An unanswered cell is
    // eligible again on the next tick and never retried in the same tick.
    let mut expired = Vec::new();
    for pair in hub
        .getattr(intern!(py, "wanted"))?
        .call_method0(intern!(py, "items"))?
        .try_iter()?
    {
        let pair = pair?;
        if time
            .sub(pair.get_item(1)?.get_item(2)?)?
            .gt(ctx.getattr(intern!(py, "ASSEMBLE_S"))?)?
        {
            expired.push(pair.get_item(0)?);
        }
    }
    for iid in expired {
        let old = hub
            .getattr(intern!(py, "wanted"))?
            .call_method1(intern!(py, "pop"), (iid, py.None()))?;
        if !old.is_none() {
            ctx.call_method1(
                intern!(py, "_mark"),
                (
                    hub.getattr(intern!(py, "cache_dir"))?,
                    store.getattr(intern!(py, "signature"))?,
                    old.get_item(1)?,
                    false,
                ),
            )?;
        }
    }
    let stats = hub.getattr(intern!(py, "stats"))?;
    stats.set_item(
        intern!(py, "asked"),
        stats.get_item(intern!(py, "asked"))?.add(items.len())?,
    )?;
    Ok(items.len())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mp_weight, m)?)?;
    m.add_function(wrap_pyfunction!(mp_init, m)?)?;
    m.add_function(wrap_pyfunction!(mp_close, m)?)?;
    m.add_function(wrap_pyfunction!(mp_store, m)?)?;
    m.add_function(wrap_pyfunction!(mp_prefetch, m)?)?;
    Ok(())
}
