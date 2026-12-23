//! One BeamMP hub's ordered outbound queue, sharing handshake and plan updates.
//! Share selection runs on the UI worker. The lock covers the token
//! bucket, sequence reservation or deque mutation. Send callbacks run unlocked.
use pyo3::{
    exceptions::{PyAttributeError, PyOSError, PyUnboundLocalError, PyValueError},
    intern,
    prelude::*,
    types::*,
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;

fn locked(hub: &Obj<'_>, op: impl FnOnce() -> PyResult<()>) -> PyResult<()> {
    let py = hub.py();
    let lock = hub.getattr(intern!(py, "lock"))?;
    lock.call_method0(intern!(py, "__enter__"))?;
    let exit = intern!(py, "__exit__");
    match op() {
        Ok(()) => {
            lock.call_method1(exit, (py.None(), py.None(), py.None()))?;
            Ok(())
        }
        Err(err) => {
            match lock.call_method1(exit, (err.get_type(py), err.value(py), err.traceback(py))) {
                Ok(ignore) if ignore.is_truthy()? => Ok(()),
                Ok(_) => Err(err),
                Err(exit_err) => {
                    exit_err.set_context(py, Some(err));
                    Err(exit_err)
                }
            }
        }
    }
}

#[pyfunction]
fn mp_queue(ctx: &Obj<'_>, hub: &Obj<'_>, obj: &Obj<'_>, front: &Obj<'_>) -> PyResult<()> {
    let py = ctx.py();
    let options = PyDict::new(py);
    options.set_item(intern!(py, "separators"), (",", ":"))?;
    let msg = ctx.getattr(intern!(py, "json"))?.call_method(
        intern!(py, "dumps"),
        (obj,),
        Some(&options),
    )?;
    locked(hub, || {
        let push = if front.is_truthy()? {
            intern!(py, "appendleft")
        } else {
            intern!(py, "append")
        };
        hub.getattr(intern!(py, "out"))?
            .call_method1(push, ((intern!(py, "S"), msg),))?;
        Ok(())
    })
}

// Base64 expands four characters for each three bytes. Charge the full
// serialized envelope, including its header. This is a fractional budget.
fn cost(text: &Obj<'_>) -> PyResult<f64> {
    Ok(text.len()? as f64 * 0.75)
}

fn first_cost(out: &Obj<'_>) -> PyResult<f64> {
    cost(&out.get_item(0)?.get_item(1)?)
}

fn clock<'py>(ctx: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    ctx.getattr(intern!(py, "time"))?
        .call_method0(intern!(py, "monotonic"))
}

fn pair<'py>(item: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if let Ok(t) = item.cast_exact::<PyTuple>() {
        if t.len() == 2 {
            return Ok((t.get_item(0)?, t.get_item(1)?));
        }
    }
    let mut it = item.try_iter()?;
    let mut next = |n| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 2, got {n})"))
        })
    };
    let to = next(0)?;
    let msg = next(1)?;
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok((to, msg))
}

// Keep ordinary clock arithmetic unboxed until storing the new balance.
// A full bucket is the cap object, even when the computed value is equal.
// Numeric subclasses must still see their own operators in evaluation order.
fn refill<'py>(
    ctx: &Obj<'py>,
    cap: Obj<'py>,
    prev: Obj<'py>,
    now: &Obj<'py>,
    last: Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let rate = intern!(py, "OUT_BPS");
    let balance = if now.is_exact_instance_of::<PyFloat>() && last.is_exact_instance_of::<PyFloat>()
    {
        let delta = now.extract::<f64>()? - last.extract::<f64>()?;
        let bps = ctx.getattr(rate)?;
        if bps.is_exact_instance_of::<PyFloat>()
            && (prev.is_exact_instance_of::<PyFloat>() || prev.is_exact_instance_of::<PyInt>())
        {
            let amount = prev.extract::<f64>()? + delta * bps.extract::<f64>()?;
            amount.into_bound_py_any(py)?
        } else {
            prev.add(delta.into_bound_py_any(py)?.mul(bps)?)?
        }
    } else {
        prev.add(now.sub(last)?.mul(ctx.getattr(rate)?)?)?
    };
    Ok(if balance.lt(&cap)? { balance } else { cap })
}

#[pyfunction]
fn mp_pump<'py>(ctx: &Obj<'py>, hub: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let now = clock(ctx)?;
    let tokens = intern!(py, "tokens");
    let timestamp = intern!(py, "t_tokens");
    let rate = intern!(py, "OUT_BPS");
    let burst = intern!(py, "BURST");
    let queue = intern!(py, "out");
    let mut batch = None;
    let mut wait = None;
    locked(hub, || {
        let balance = refill(
            ctx,
            ctx.getattr(burst)?,
            hub.getattr(tokens)?,
            &now,
            hub.getattr(timestamp)?,
        )?;
        hub.setattr(tokens, balance)?;
        hub.setattr(timestamp, &now)?;
        // A custom context manager can suppress a refill error before
        // dispatch has a batch. Do not conflate that with an empty queue.
        let sent = batch.insert(Vec::new());
        while hub.getattr(queue)?.is_truthy()? {
            let enough = hub.getattr(tokens)?.ge(first_cost(&hub.getattr(queue)?)?)?;
            // One oversized message may go when the bucket is completely full.
            if !enough && (!sent.is_empty() || !hub.getattr(tokens)?.ge(ctx.getattr(burst)?)?) {
                break;
            }
            let item = hub.getattr(queue)?.call_method0(intern!(py, "popleft"))?;
            let (to, msg) = pair(&item)?;
            let left = hub.getattr(tokens)?;
            let debit = cost(&msg)?;
            let remaining =
                if left.is_exact_instance_of::<PyFloat>() || left.is_exact_instance_of::<PyInt>() {
                    left.sub(debit)?
                } else {
                    py.import("operator")?.call_method1("isub", (left, debit))?
                };
            hub.setattr(tokens, remaining)?;
            sent.push((to, msg));
        }
        if hub.getattr(queue)?.is_truthy()? {
            let missing = first_cost(&hub.getattr(queue)?)?
                .into_bound_py_any(py)?
                .sub(hub.getattr(tokens)?)?;
            let delay = missing.div(ctx.getattr(rate)?)?;
            wait = Some(if delay.gt(0.005)? {
                delay
            } else {
                0.005.into_bound_py_any(py)?
            });
        } else {
            wait = Some(py.None().into_bound(py));
        }
        Ok(())
    })?;
    let sent = batch.ok_or_else(|| {
        PyUnboundLocalError::new_err(
            "cannot access local variable 'sent' where it is not associated with a value",
        )
    })?;
    for (to, msg) in sent {
        let send = hub.getattr(intern!(py, "send_mod"))?;
        let envelope = PyDict::new(py);
        envelope.set_item(intern!(py, "type"), intern!(py, "share_out"))?;
        envelope.set_item(intern!(py, "to"), to)?;
        envelope.set_item(intern!(py, "d"), msg)?;
        send.call1((envelope,))?;
    }
    wait.ok_or_else(|| {
        PyUnboundLocalError::new_err(
            "cannot access local variable 'wait' where it is not associated with a value",
        )
    })
}

#[pyfunction]
fn mp_hello(ctx: &Obj<'_>, hub: &Obj<'_>) -> PyResult<bool> {
    let py = hub.py();
    if !ctx.call_method0(intern!(py, "shares_plans"))?.is_truthy()? {
        return Ok(false);
    }
    let pc = hub.call_method0(intern!(py, "store"))?;
    if pc.is_none() || pc.getattr(intern!(py, "persist"))?.is_none() {
        return Ok(false);
    }
    let expect = pc.call_method0(intern!(py, "_bake_expect"))?;
    let versions = expect.call_method1(intern!(py, "get"), (intern!(py, "versions"),))?;
    if versions.is_truthy()? {
        for version in versions.call_method0("values")?.try_iter()? {
            if version?.is_none() {
                return Ok(false);
            }
        }
    }
    let code = ctx.call_method1(intern!(py, "plans_code"), (&expect,))?;
    let last = intern!(py, "sent_hello");
    if code.eq(hub.getattr(last)?)? {
        return Ok(true);
    }
    hub.setattr("code", &code)?;
    let push = hub.getattr("_queue")?;
    let packet = PyDict::new(py);
    let codes = PyDict::new(py);
    let expects = PyDict::new(py);
    let options = PyDict::new(py);
    codes.set_item("plans", &code)?;
    expects.set_item(&code, expect)?;
    packet.set_item(intern!(py, "t"), "hello")?;
    packet.set_item("codes", codes)?;
    packet.set_item("expects", expects)?;
    options.set_item("front", true)?;
    push.call((packet,), Some(&options))?;
    hub.setattr(last, &code)?;
    hub.getattr("wanted")?.call_method0("clear")?;
    hub.getattr("missed")?.call_method0("clear")?;
    ctx.getattr("log")?.getattr("info")?.call1((
        "share: hello to the BeamMP server (plans code %s, signature %s)",
        code,
        pc.getattr("signature")?,
    ))?;
    Ok(true)
}

#[pyfunction]
fn mp_upload_built(ctx: &Obj<'_>, hub: &Obj<'_>) -> PyResult<usize> {
    let py = ctx.py();
    let pc = hub.call_method0("store")?;
    if pc.is_none() || hub.getattr(intern!(py, "code"))?.is_none() {
        return Ok(0);
    }
    // An archive-on namespace has no queue. Never walk another session's
    // queue, even when its signature happens to match this one.
    let revisit = py.import("revisit")?;
    let out = ctx.getattr("out_dir")?;
    let root = hub.getattr("cache_dir")?;
    let ns = revisit
        .getattr("namespace")?
        .call1((hub.getattr("cache_dir")?,))?;
    let dir = out.call1((root, ns))?;
    if dir.is_none() {
        return Ok(0);
    }
    let names = match ctx.getattr("os")?.call_method1("listdir", (&dir,)) {
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(0),
        result => result?,
    };
    let mut count = 0;
    for name in names.try_iter()? {
        let name = name?;
        let matched = ctx.getattr("re")?.call_method1(
            "fullmatch",
            (r"plans_(w[01]s[01])_(\d+)_(\d+)_(\d+)", &name),
        )?;
        // Consume every marker in this namespace, even stale ones, but
        // leave entries another worker already claimed alone.
        let removed = (|| -> PyResult<()> {
            let remove = ctx.getattr("os")?.getattr("remove")?;
            let path = ctx
                .getattr("os")?
                .getattr("path")?
                .call_method1("join", (&dir, &name))?;
            remove.call1((path,))?;
            Ok(())
        })();
        match removed {
            Err(e) if e.is_instance_of::<PyOSError>(py) => continue,
            result => result?,
        }
        if !matched.is_truthy()?
            || matched
                .call_method1("group", (1,))?
                .ne(pc.getattr("signature")?)?
        {
            continue;
        }
        let coord = |i: usize| {
            py.get_type::<PyInt>()
                .call1((matched.call_method1("group", (i,))?,))
        };
        let cell = (coord(2)?, coord(3)?, coord(4)?).into_pyobject(py)?;
        if hub.getattr("uploaded")?.contains(&cell)? {
            continue;
        }
        let got = pc.call_method1("_kept", (&cell,))?;
        if got.is_none() {
            continue;
        }
        let send = hub.getattr("send_item")?;
        let key = intern!(py, "plans/{}/{}_{}_{}").call_method1(
            "format",
            (
                pc.getattr("signature")?,
                cell.get_item(0)?,
                cell.get_item(1)?,
                cell.get_item(2)?,
            ),
        )?;
        send.call1((key, got.call_method0("read")?))?;
        hub.getattr("uploaded")?.call_method1("add", (cell,))?;
        count += 1;
    }
    Ok(count)
}

fn increment<'py>(value: &Obj<'py>, amount: usize) -> PyResult<Obj<'py>> {
    if value.is_exact_instance_of::<PyInt>() {
        value.add(amount)
    } else {
        value
            .py()
            .import("operator")?
            .call_method1("iadd", (value, amount))
    }
}

// Send one chunk at a time. Avoid building a slice object and two integer
// offsets for each piece of the usual zlib byte string. A queued callback
// can change CHUNK between packets, so retain its per-piece lookup.
fn piece<'py>(ctx: &Obj<'py>, data: &Obj<'py>, i: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let width = intern!(py, "CHUNK");
    let chunk = ctx.getattr(width)?;
    if let Ok(raw) = data.cast_exact::<PyBytes>() {
        if chunk.is_exact_instance_of::<PyInt>() {
            if let Ok(size) = chunk.extract::<usize>() {
                let bytes = raw.as_bytes();
                let start = i.extract::<usize>()?.saturating_mul(size).min(bytes.len());
                let end = start.saturating_add(size).min(bytes.len());
                if start == 0 && end == bytes.len() {
                    return Ok(data.clone());
                }
                return Ok(PyBytes::new(py, &bytes[start..end]).into_any());
            }
        }
    }
    let start = i.mul(chunk)?;
    let end = i.add(1)?.mul(ctx.getattr(width)?)?;
    let slice = py.get_type::<PySlice>().call1((start, end))?;
    data.get_item(slice)
}

#[pyfunction]
fn mp_send_item(ctx: &Obj<'_>, hub: &Obj<'_>, key: &Obj<'_>, data: &Obj<'_>) -> PyResult<()> {
    let py = ctx.py();
    let zlib = py.import("zlib")?;
    if hub.getattr(intern!(py, "code"))?.is_none()
        || data
            .len()?
            .into_bound_py_any(py)?
            .gt(ctx.getattr("ITEM_MAX")?)?
    {
        return Ok(());
    }
    let bytes = zlib.call_method1("compress", (data, 6))?;
    let iid = ctx
        .getattr("item_id")?
        .call1((hub.getattr(intern!(py, "code"))?, key))?;
    let mut sid = None;
    locked(hub, || {
        hub.setattr("seq", increment(&hub.getattr("seq")?, 1)?)?;
        sid = Some(intern!(py, "u{}").call_method1("format", (hub.getattr("seq")?,))?);
        Ok(())
    })?;
    let ceil = ctx.getattr("math")?.getattr("ceil")?;
    let chunks = ceil.call1((bytes
        .len()?
        .into_bound_py_any(py)?
        .div(ctx.getattr("CHUNK")?)?,))?;
    let n = if chunks.gt(1)? {
        chunks
    } else {
        1.into_bound_py_any(py)?
    };
    for i in py
        .import("builtins")?
        .getattr("range")?
        .call1((&n,))?
        .try_iter()?
    {
        let i = i?;
        let enqueue = hub.getattr(intern!(py, "_queue"))?;
        let packet = PyDict::new(py);
        packet.set_item(intern!(py, "t"), "c")?;
        let id = sid.as_ref().ok_or_else(|| {
            PyUnboundLocalError::new_err(
                "cannot access local variable 'sid' where it is not associated with a value",
            )
        })?;
        packet.set_item(intern!(py, "id"), id)?;
        packet.set_item(intern!(py, "i"), &i)?;
        packet.set_item(intern!(py, "n"), &n)?;
        packet.set_item(intern!(py, "iid"), &iid)?;
        packet.set_item(intern!(py, "key"), key)?;
        packet.set_item(intern!(py, "c"), hub.getattr(intern!(py, "code"))?)?;
        packet.set_item(intern!(py, "k"), "plans")?;
        packet.set_item(intern!(py, "z"), 1)?;
        let encode = ctx.getattr(intern!(py, "b64e"))?;
        packet.set_item(intern!(py, "d"), encode.call1((piece(ctx, &bytes, &i)?,))?)?;
        enqueue.call1((packet,))?;
    }
    for (name, amount) in [("items_out", 1), ("bytes_out", bytes.len()?)] {
        let stats = hub.getattr("stats")?;
        stats.set_item(name, increment(&stats.get_item(name)?, amount)?)?;
    }
    Ok(())
}

#[pyfunction]
fn mp_tick(
    ctx: &Obj<'_>,
    hub: &Obj<'_>,
    lat: &Obj<'_>,
    lon: &Obj<'_>,
    vx: &Obj<'_>,
    vy: &Obj<'_>,
) -> PyResult<()> {
    let py = ctx.py();
    if !hub.call_method0("hello")?.is_truthy()? {
        return Ok(());
    }
    hub.call_method0("upload_built")?;
    if !lat.is_none() && !lon.is_none() {
        hub.call_method1("prefetch", (lat, lon, vx, vy))?;
    }
    let now = clock(ctx)?;
    let last = match hub.getattr("_stats_at") {
        Err(e) if e.is_instance_of::<PyAttributeError>(py) => 0.0.into_bound_py_any(py)?,
        result => result?,
    };
    if now.sub(last)?.ge(hub.getattr("STATS_S")?)? {
        hub.setattr("_stats_at", now)?;
        let st = hub.getattr("stats")?;
        ctx.getattr("log")?.getattr("info")?.call1((
             "share: sent %d plans (%.0f KB), asked %d, got %d (%.0f KB), missed %d, refused %d, queue %d",
             st.get_item("items_out")?, st.get_item("bytes_out")?.div(1024)?,st.get_item("asked")?,
             st.get_item("kept")?,st.get_item("bytes_in")?.div(1024)?,st.get_item("missed")?,
             st.get_item("refused")?,hub.getattr("out")?.len()?
        ))?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mp_queue, m)?)?;
    m.add_function(wrap_pyfunction!(mp_pump, m)?)?;
    m.add_function(wrap_pyfunction!(mp_hello, m)?)?;
    m.add_function(wrap_pyfunction!(mp_upload_built, m)?)?;
    m.add_function(wrap_pyfunction!(mp_send_item, m)?)?;
    m.add_function(wrap_pyfunction!(mp_tick, m)?)?;
    Ok(())
}
