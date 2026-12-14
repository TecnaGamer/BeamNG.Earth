//! Chunked restore on the server's restore executor. One find can overlap one write.
//! All tile-cache publication and streamer wakes run on the loop. Each restored slot is
//! under a restore lease of its own (server/farowner.py): a chunk publishes a slot only
//! while its lease still holds it, and the batch's end releases its own leases only.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Obj<'py> = Bound<'py, PyAny>;

/// The far slot lease interface (server/farowner.py FAR_LEASE_ABI), by name: the VERSION
/// counter could not identify it (pr1588-fix numbered other kernels 682, Codex r259 #1).
pub(super) const FAR_LEASE_ABI: u32 = 1;

/// Does the server's Python speak this interface (Server.FAR_LEASE_ABI)? Checked FIRST by
/// every entry that holds or reads lease state (here, renewal.rs, matslots reclaim_server,
/// farstate reserve_restore, farselect pvs_reveal), before its arguments are read and before
/// it changes anything: an older server with this module stops there with this message, not
/// at a TypeError on its old call shape nor at a missing callback halfway through.
pub(super) fn lease_abi(s: &Obj<'_>) -> PyResult<()> {
    let have = s.getattr("FAR_LEASE_ABI").ok().and_then(|v| v.extract::<u32>().ok());
    if have == Some(FAR_LEASE_ABI) {
        return Ok(());
    }
    Err(pyo3::exceptions::PyRuntimeError::new_err(format!(
        "earthfast speaks the far slot lease interface {FAR_LEASE_ABI}, the server's Python {}: \
         install the server and its native module of one release",
        have.map_or("none".to_string(), |v| v.to_string())
    )))
}

/// The entry's arguments after the server, read only once lease_abi passed: a typed signature
/// converted them before the body ran, so dev's Python (other call shapes: no `publish`, no
/// `leases`, a list of keys) got a TypeError ahead of the named interface error, and its
/// keys stayed reserved (tq259 r259 step 4).
fn args<'py, const N: usize>(what: &str, args: &Bound<'py, PyTuple>) -> PyResult<[Obj<'py>; N]> {
    let given = args.len();
    args.iter().collect::<Vec<_>>().try_into().map_err(|_| {
        pyo3::exceptions::PyTypeError::new_err(format!(
            "{what}() takes {} positional arguments but {} were given",
            N + 1,
            given + 1
        ))
    })
}

/// Every connection's streamer woken: one that fails (its wake gone, a closed loop) does not keep
/// the others asleep (Codex r259b #4); the first error is returned after all were tried.
fn wake(s: &Obj<'_>) -> PyResult<()> {
    let mut first: Option<PyErr> = None;
    for c in s.getattr("connections")?.try_iter()? {
        if let Err(e) = c.and_then(|c| c.getattr("wake")?.call_method0("set").map(|_| ())) {
            first.get_or_insert(e);
        }
    }
    first.map_or(Ok(()), Err)
}

/// The batch's end (its future done): the leases no chunk published released (their
/// slots go to the usual build; a lease that went already changes nothing).
#[pyfunction]
#[pyo3(signature = (s, *rest))]
pub(super) fn restore_finished(s: &Obj<'_>, rest: &Bound<'_, PyTuple>) -> PyResult<()> {
    lease_abi(s)?;
    let [leases, future, log] = args::<3>("restore_finished", rest)?;
    let leases = leases.cast::<PyDict>()?;
    // release first, every lease even when one raises, then wake, then log (Codex r259b #4: a log
    // call that raised left the leases held and the streamers asleep)
    let mut released = false;
    let mut first: Option<PyErr> = None;
    for lease in leases.values() {
        match s.call_method1("_far_release", (lease,)).and_then(|r| r.is_truthy()) {
            Ok(r) => released |= r,
            Err(e) => {
                first.get_or_insert(e);
            }
        }
    }
    // (a release that raised may have freed its slot before raising: woken too, a spare wake costs a pass)
    if released || first.is_some() {
        if let Err(e) = wake(s) {
            first.get_or_insert(e);
        }
    }
    let logged = (|| -> PyResult<()> {
        if !future.call_method0("cancelled")?.is_truthy()? {
            let error = future.call_method0("exception")?;
            if !error.is_none() {
                log.call_method1("warning", ("far restore failed: %r", error))?;
            }
        }
        Ok(())
    })();
    match (first, logged) {
        (Some(e), _) | (None, Err(e)) => Err(e),
        (None, Ok(())) => Ok(()),
    }
}

/// A chunk on the loop: each slot's restored record published (as a build's: _tile_done,
/// which releases the lease first and publishes only if it still held the slot); a miss
/// releases its lease (the usual build then). Every slot is handled, a slot whose publication
/// raised has its lease released there, and the streamers are woken even when one slot's
/// publication raises (the first error is returned after): a release that freed a slot must
/// always wake the native restore_wait (Codex r259 #3).
#[pyfunction]
#[pyo3(signature = (s, *rest))]
pub(super) fn restore_publish(s: &Obj<'_>, rest: &Bound<'_, PyTuple>) -> PyResult<()> {
    lease_abi(s)?;
    let [cks, infos, leases] = args::<3>("restore_publish", rest)?;
    let (cks, infos, leases) = (&cks, infos.cast::<PyDict>()?, leases.cast::<PyDict>()?);
    let one = |ck: Obj<'_>, loop_: &Obj<'_>| -> PyResult<()> {
        let Some(lease) = leases.get_item(&ck)? else {
            return Ok(());
        };
        match infos.get_item(&ck)? {
            Some(info) if !info.is_none() => {
                let f = loop_.call_method0("create_future")?;
                f.call_method1("set_result", (info,))?;
                s.call_method1("_tile_done", (ck, f, lease))?;
            }
            _ => {
                s.call_method1("_far_release", (lease,))?;
            }
        }
        Ok(())
    };
    let mut first: Option<PyErr> = None;
    match s.py().import("asyncio").and_then(|a| a.call_method0("get_running_loop")) {
        Ok(loop_) => match cks.try_iter() {
            Ok(it) => {
                for ck in it {
                    let ck = match ck {
                        Ok(ck) => ck,
                        Err(e) => {
                            first.get_or_insert(e);
                            continue;
                        }
                    };
                    if let Err(e) = one(ck.clone(), &loop_) {
                        first.get_or_insert(e);
                        // its lease released now (still held if the publication raised before
                        // _tile_done's release; by identity: a no-op once released): its waiters
                        // go to a build at once, not behind the batch's later chunks (Codex r259b #4)
                        if let Ok(Some(lease)) = leases.get_item(&ck) {
                            if let Err(e) = s.call_method1("_far_release", (lease,)) {
                                first.get_or_insert(e);
                            }
                        }
                    }
                }
            }
            Err(e) => first = Some(e),
        },
        Err(e) => first = Some(e),
    }
    let woke = wake(s);
    match first {
        Some(e) => Err(e),
        None => woke,
    }
}

/// (s, anchor, tiles, loop, globals, first, chunk, publish)
#[pyfunction]
#[pyo3(signature = (s, *rest))]
pub(super) fn restore_batches<'py>(s: &Obj<'py>, rest: &Bound<'py, PyTuple>) -> PyResult<()> {
    lease_abi(s)?;
    let [anchor, tiles, loop_, globals, first, chunk, publish] = args::<7>("restore_batches", rest)?;
    let (anchor, loop_, publish) = (&anchor, &loop_, &publish);
    let (tiles, globals) = (tiles.cast::<PyList>()?, globals.cast::<PyDict>()?);
    let (first, chunk): (usize, usize) = (first.extract()?, chunk.extract()?);
    let py = s.py();
    let n = s.call_method0("fin_name_len")?;
    if !n.is_truthy()? || tiles.is_empty() {
        return Ok(());
    }
    let im = s.getattr("imagery")?;
    let fin = if !s.getattr("colormatch")?.is_none() || !s.getattr("deshadow")?.is_none() {
        let fin = PyDict::new(py);
        for src in im.getattr("chain")?.try_iter()? {
            let src = src?;
            let name = src.getattr("name")?;
            fin.set_item(
                &name,
                im.getattr("_fin_sigs")?
                    .call_method1("setdefault", (&name, im.call_method1("_fin_sig", (src,))?))?,
            )?;
        }
        fin.into_any()
    } else {
        py.None().into_bound(py)
    };
    let clock = py.import("time")?.getattr("perf_counter")?;
    let now = || clock.call0()?.extract::<f64>();
    let aid = anchor.getattr("id")?;
    let keys = |batch: &Bound<'py, PyList>| -> PyResult<Bound<'py, PyList>> {
        let ks = PyList::empty(py);
        for t in batch {
            ks.append(s.call_method1("far_ck", (&aid, t.getattr("key")?))?)?;
        }
        Ok(ks)
    };
    let find = globals
        .as_any()
        .get_item("blockworker")?
        .getattr("far_restore_find")?;
    let restore = super::restore_tiles::Restore {
        server: s,
        anchor,
        globals,
        name_len: n.extract()?,
        fin,
    };
    let submit = |at: usize, count: usize| -> PyResult<_> {
        let t0 = now()?;
        let batch = tiles.get_slice(at, (at + count).min(tiles.len()));
        let (specs, prep, why) = restore.prepare(&batch)?;
        let future = if specs.is_truthy()? {
            Some(s.getattr("far_pool")?.call_method1(
                "submit",
                (
                    &find,
                    &aid,
                    anchor.getattr("lat")?,
                    anchor.getattr("lon")?,
                    specs,
                ),
            )?)
        } else {
            None
        };
        Ok((batch, prep, why, future, t0))
    };
    let mut job = submit(0usize, first)?;
    let mut at = first;
    let stats = s.getattr("restore_stats")?;
    loop {
        let (batch, prep, why, future, t0) = job;
        let found = match future {
            Some(f) => f.call_method0("result")?,
            None => PyList::empty(py).into_any(),
        };
        let t1 = now()?;
        let mut more = at < tiles.len();
        if more && at == first {
            more = false;
            for f in found.try_iter()? {
                if !f?.is_none() {
                    more = true;
                    break;
                }
            }
        }
        let next = if more { Some(submit(at, chunk)?) } else { None };
        let (infos, t2) = restore.write(prep, &found, &why, t0)?;
        for (k, add) in [
            ("batches", 1),
            ("asked", batch.len()),
            ("restored", infos.len()),
        ] {
            stats.set_item(k, stats.get_item(k)?.extract::<usize>()? + add)?;
        }
        stats.set_item(
            "seconds",
            stats.get_item("seconds")?.extract::<f64>()? + (now()? - t0),
        )?;
        let reasons = if why.is_truthy()? {
            let sorted = py
                .import("builtins")?
                .call_method1("sorted", (why.call_method0("items")?,))?;
            py.get_type::<PyDict>().call1((sorted,))?
        } else {
            "-".into_pyobject(py)?.into_any()
        };
        globals.as_any().get_item("log")?.call_method1(
            "info",
            (
                "far restore: %d of %d tiles in %.0f ms (find %.0f, write %.0f); not kept: %s",
                infos.len(),
                batch.len(),
                1000. * (now()? - t0),
                1000. * (t1 - t0),
                1000. * (t2 - t1),
                reasons,
            ),
        )?;
        loop_.call_method1(
            "call_soon_threadsafe",
            (publish, keys(&batch)?, infos),
        )?;
        let Some(next) = next else {
            if at < tiles.len() {
                loop_.call_method1(
                    "call_soon_threadsafe",
                    (
                        publish,
                        keys(&tiles.get_slice(at, tiles.len()))?,
                        PyDict::new(py),
                    ),
                )?;
            }
            return Ok(());
        };
        at += chunk;
        job = next;
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_LEASE_ABI", FAR_LEASE_ABI)?;
    m.add_function(wrap_pyfunction!(restore_finished, m)?)?;
    m.add_function(wrap_pyfunction!(restore_publish, m)?)?;
    m.add_function(wrap_pyfunction!(restore_batches, m)?)
}
