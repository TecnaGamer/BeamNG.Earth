//! Terrain revision ownership and the connection event adapters.
mod core;

use self::core::Centre;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList};

#[pyclass(module = "earthfast")]
#[derive(Default)]
struct BlockFiles(core::BlockFiles);

#[pymethods]
impl BlockFiles {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn holds(&self, lease: &str) -> bool {
        self.0.holds(lease)
    }

    fn hold(&mut self, lease: String, paths: Vec<String>) -> u64 {
        self.0.hold(lease, paths)
    }

    fn hold_legacy(&mut self, lease: String, centre: Centre, paths: Vec<String>) -> u64 {
        self.0.hold_legacy(lease, centre, paths)
    }

    fn leave_legacy(&mut self, lease: &str, current: Option<Centre>, pending: Option<Centre>) -> Vec<String> {
        self.0.leave_legacy(lease, current, pending)
    }

    fn retire(&mut self, paths: Vec<String>) -> Vec<String> {
        self.0.retire(paths)
    }

    fn release(&mut self, lease: &str, tickets: Vec<u64>) -> Vec<String> {
        self.0.release(lease, tickets)
    }

    fn resume(&mut self, lease: &str, held: Vec<u64>) -> Vec<String> {
        self.0.resume(lease, held)
    }

    fn close(&mut self, lease: &str) -> Vec<String> {
        self.0.close(lease)
    }
}

type Obj<'py> = Bound<'py, PyAny>;

/// Lua encodes an empty array as either [] or {}. Validate the whole array
/// before changing ownership. In particular, true must never release ticket 1.
fn snapshot(value: Option<Obj<'_>>) -> Option<Vec<u64>> {
    let value = value?;
    if value.cast::<PyDict>().is_ok_and(|d| d.is_empty()) {
        return Some(Vec::new());
    }
    let list = value.cast::<PyList>().ok()?;
    let mut tickets = Vec::new();
    for v in list {
        if v.is_instance_of::<PyBool>() || !(v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>()) {
            return None;
        }
        tickets.push(core::ticket(v.extract::<f64>().ok()?)?);
    }
    Some(tickets)
}

enum Action {
    Resume(Vec<u64>),
    Release(Vec<u64>),
    Unload,
    RefreshPin,
}

fn apply(conn: &Obj<'_>, lease: &Obj<'_>, action: Action) -> PyResult<()> {
    let server = conn.getattr("s")?;
    let files = server.getattr("block_files")?.cast_into::<BlockFiles>()?;
    let token = lease.getattr("token")?.extract::<String>()?;
    let ready = match action {
        Action::Resume(held) => Some(files.try_borrow_mut()?.resume(&token, held)),
        Action::Release(tickets) => Some(files.try_borrow_mut()?.release(&token, tickets)),
        Action::Unload => {
            conn.setattr("terrain_unloaded", true)?;
            Some(files.try_borrow_mut()?.close(&token))
        }
        Action::RefreshPin => None,
    };
    // The remover calls BlockFiles.retire again. Never hold a borrow across it.
    if let Some(paths) = ready {
        server.call_method1("remove_revision_files", (paths,))?;
    }
    let pinned = files.try_borrow()?.holds(&token);
    lease.setattr("terrain_pinned", pinned)
}

/// Only the first hello on a transport carries a complete surviving set.
/// A fresh lease must not release deliveries belonging to a previous one.
#[pyfunction]
fn terrain_lease_hello(conn: &Obj<'_>, msg: &Bound<'_, PyDict>, lease_id: &Obj<'_>) -> PyResult<()> {
    let enabled = msg
        .get_item("terrainFiles")?
        .map(|v| v.eq(1))
        .transpose()?
        .unwrap_or(false)
        && conn.getattr("lease")?.getattr("resumable")?.is_truthy()?;
    conn.setattr("terrain_files", enabled)?;
    if enabled
        && msg
            .get_item("leaseId")?
            .map(|v| v.eq(lease_id))
            .transpose()?
            .unwrap_or(false)
    {
        if let Some(held) = snapshot(msg.get_item("terrainHeld")?) {
            apply(conn, &conn.getattr("lease")?, Action::Resume(held))?;
        }
    }
    Ok(())
}

#[pyfunction]
fn terrain_lease_release(conn: &Obj<'_>, msg: &Bound<'_, PyDict>) -> PyResult<()> {
    if !conn
        .getattr("terrain_files")
        .is_ok_and(|v| v.is_truthy().unwrap_or(false))
    {
        return Ok(());
    }
    let lease = conn.getattr("lease")?;
    if !lease.getattr("connection")?.is(conn) {
        return Ok(());
    }
    let action = if msg
        .get_item("unloaded")?
        .is_some_and(|v| v.is(&PyBool::new(conn.py(), true)))
    {
        Action::Unload
    } else if let Some(tickets) = snapshot(msg.get_item("tickets")?) {
        Action::Release(tickets)
    } else {
        Action::RefreshPin
    };
    apply(conn, &lease, action)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<BlockFiles>()?;
    m.add("TERRAIN_LEASE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_lease_hello, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_lease_release, m)?)
}
