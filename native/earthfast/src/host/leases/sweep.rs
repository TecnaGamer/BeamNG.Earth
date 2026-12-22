//! Event-loop adapters for session ownership. Directory walks run through
//! the server's existing I/O callbacks, only on its designated worker.
mod core;
pub(super) use self::core::past_grace;
use self::core::{Candidate, Expired};
use super::*;

fn leased(conn: &Obj<'_>) -> PyResult<bool> {
    match conn.getattr("lease") {
        Ok(value) => Ok(!value.is_none()),
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(conn.py()) => Ok(false),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn claimed_sessions<'py>(s: &Obj<'py>) -> PyResult<Obj<'py>> {
    let claims = s.getattr("stream_leases")?.call_method0("sessions")?;
    for conn in s.getattr("connections")?.try_iter()? {
        let conn = conn?;
        if !leased(&conn)? {
            claims.call_method1("update", (conn.getattr("sessions")?,))?;
        }
    }
    Ok(claims)
}

fn restart_unclaimed(s: &Obj<'_>, owner: &Obj<'_>, others: &Obj<'_>, now: f64) -> PyResult<()> {
    let sessions = owner
        .getattr("sessions")?
        .call_method1("difference", (others,))?;
    for sid in sessions.try_iter()? {
        let sid = sid?;
        let orphans = s.getattr("orphans")?.cast_into::<PyDict>()?;
        if let Some(old) = orphans.get_item(&sid)? {
            let next = old
                .extract::<Option<f64>>()?
                .map_or(now, |prev| core::restart(prev, now));
            orphans.set_item(sid, next)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn drop_session_claims(s: &Obj<'_>, conn: &Obj<'_>) -> PyResult<()> {
    // A closed socket with a lease still has a potential owner.
    if !leased(conn)? {
        let others = s.call_method0("claimed_sessions")?;
        let now = s
            .py()
            .import("time")?
            .call_method0("monotonic")?
            .extract()?;
        restart_unclaimed(s, conn, &others, now)?;
        conn.setattr("sessions", PySet::empty(s.py())?)?;
    }
    Ok(())
}

#[pyfunction]
fn release_session(s: &Obj<'_>, sid: &Obj<'_>, log: &Obj<'_>) -> PyResult<()> {
    if s.getattr("orphans")?
        .call_method1("pop", (sid, s.py().None()))?
        .is_none()
    {
        return Ok(());
    }
    let paths = s.call_method1("_session_paths", (sid,))?;
    log.call_method1(
        "info",
        (
            "session %s released by the game: deleting its %d files",
            sid,
            paths.len()? as isize - 3,
        ),
    )?;
    s.call_method1("queue_delete", (paths,))?;
    Ok(())
}

#[pyfunction]
fn session_sweep_snapshot<'py>(
    s: &Obj<'py>,
    now: f64,
    interval: f64,
) -> PyResult<(Vec<String>, Vec<Candidate>, Obj<'py>)> {
    let claimed = s.call_method0("claimed_sessions")?.extract()?;
    let due = now - s.getattr("heartbeat_at")?.extract::<f64>()? >= interval;
    if due {
        s.setattr("heartbeat_at", now)?;
    }
    let orphans = s.getattr("orphans")?.cast_into::<PyDict>()?;
    let grace = s.getattr("orphan_s")?;
    let entries = orphans
        .iter()
        .map(|(k, v)| Ok((k.extract()?, v.extract()?)))
        .collect::<PyResult<_>>()?;
    let (beat, candidates) = core::snapshot(
        s.getattr("sid")?.extract()?,
        claimed,
        entries,
        now,
        due,
        grace.extract()?,
    );
    Ok((beat, candidates, grace))
}

#[pyfunction]
fn session_sweep_files<'py>(
    s: &Obj<'py>,
    heartbeat: Vec<String>,
    candidates: Vec<Candidate>,
    grace: f64,
    list_files: bool,
) -> PyResult<Vec<Expired<Obj<'py>>>> {
    core::scan(
        heartbeat,
        candidates,
        grace,
        list_files,
        |sid| s.call_method1("_touch", (sid,)).map(|_| ()),
        |sid| s.call_method1("_session_marker_age", (sid,))?.extract(),
        |sid| s.call_method1("_session_paths", (sid,)),
    )
}

#[pyfunction]
fn finish_session_sweep(
    s: &Obj<'_>,
    expired: Vec<Expired<Obj<'_>>>,
    log: &Obj<'_>,
) -> PyResult<Vec<String>> {
    let claimed = s.call_method0("claimed_sessions")?;
    let mut gone = Vec::new();
    for (sid, since, paths) in expired {
        let orphans = s.getattr("orphans")?.cast_into::<PyDict>()?;
        let current = orphans
            .get_item(&sid)?
            .map(|v| v.extract::<f64>())
            .transpose()?;
        if !core::may_release(since, current, claimed.contains(&sid)?) {
            continue;
        }
        orphans.del_item(&sid)?;
        log.call_method1(
            "info",
            (
                "session %s of an earlier run: no game claimed it, deleting it file by file",
                &sid,
            ),
        )?;
        if let Some(paths) = paths {
            s.call_method1("queue_delete", (paths,))?;
        }
        gone.push(sid);
    }
    Ok(gone)
}

fn detached(lease: &Obj<'_>, cutoff: f64) -> PyResult<bool> {
    Ok(lease.getattr("connection")?.is_none()
        && lease.getattr("detached_at")?.extract::<f64>()? <= cutoff)
}

#[pyfunction]
fn detached_terrain<'py>(s: &Obj<'py>, cutoff: f64) -> PyResult<Vec<Obj<'py>>> {
    let entries = s
        .getattr("stream_leases")?
        .getattr("entries")?
        .cast_into::<PyDict>()?;
    let mut out = Vec::new();
    for (_, lease) in entries.iter() {
        if lease.getattr("terrain_pinned")?.is_truthy()? && detached(&lease, cutoff)? {
            out.push(lease);
        }
    }
    Ok(out)
}

#[pyfunction]
fn release_detached_terrain(s: &Obj<'_>, leases: Vec<Obj<'_>>, cutoff: f64) -> PyResult<()> {
    for lease in leases {
        // A game can reconnect while the process check runs off the event loop.
        if detached(&lease, cutoff)? {
            let paths = s
                .getattr("block_files")?
                .call_method1("close", (lease.getattr("token")?,))?;
            s.call_method1("remove_revision_files", (paths,))?;
            lease.setattr("terrain_pinned", false)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn expire_stream_leases(s: &Obj<'_>, now: f64, grace: f64, log: &Obj<'_>) -> PyResult<usize> {
    let gone = s
        .getattr("stream_leases")?
        .call_method1("expire", (now, grace))?;
    if !gone.is_truthy()? {
        return Ok(0);
    }
    let others = s.call_method0("claimed_sessions")?;
    for lease in gone.try_iter()? {
        let lease = lease?;
        let token: String = lease.getattr("token")?.extract()?;
        let slots = lease.getattr("slots")?;
        log.call_method1("info",("stream lease %s: its game gone %.0f s: released (%d slots, %d anchors, %d sessions)",
            token.chars().take(8).collect::<String>(),now-lease.getattr("detached_at")?.extract::<f64>()?,
            slots.len()?,lease.getattr("anchors")?.len()?,lease.getattr("sessions")?.len()?))?;
        s.call_method1(
            "slots_let_go",
            (s.py().get_type::<PySet>().call1((slots,))?,),
        )?;
        restart_unclaimed(s, &lease, &others, now)?;
    }
    gone.len()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SESSION_SWEEP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(claimed_sessions, m)?)?;
    m.add_function(wrap_pyfunction!(drop_session_claims, m)?)?;
    m.add_function(wrap_pyfunction!(release_session, m)?)?;
    m.add_function(wrap_pyfunction!(session_sweep_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(session_sweep_files, m)?)?;
    m.add_function(wrap_pyfunction!(finish_session_sweep, m)?)?;
    m.add_function(wrap_pyfunction!(detached_terrain, m)?)?;
    m.add_function(wrap_pyfunction!(release_detached_terrain, m)?)?;
    m.add_function(wrap_pyfunction!(expire_stream_leases, m)?)
}
