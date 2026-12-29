//! One BeamMP hub's ordered outbound queue. (What to send, hello, uploads and prefetch, is Python's:
//! it asks the map data's versions, which may wait for a download.) The lock covers the token
//! bucket, sequence reservation or deque mutation. Send callbacks run unlocked.
use pyo3::{
    exceptions::{PyUnboundLocalError, PyValueError},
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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mp_queue, m)?)?;
    m.add_function(wrap_pyfunction!(mp_pump, m)?)?;
    m.add_function(wrap_pyfunction!(mp_send_item, m)?)?;
    Ok(())
}
