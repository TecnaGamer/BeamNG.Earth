//! Versioned, value-only policy for bulk restore. The server runs its own executor,
//! lease callbacks and filesystem operations after each call has returned.
use super::restore_tiles::{self, Batches};
use pyo3::prelude::*;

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
    let have = s
        .getattr("FAR_LEASE_ABI")
        .ok()
        .and_then(|v| v.extract::<u32>().ok());
    if have == Some(FAR_LEASE_ABI) {
        return Ok(());
    }
    Err(pyo3::exceptions::PyRuntimeError::new_err(format!(
        "earthfast speaks the far slot lease interface {FAR_LEASE_ABI}, the server's Python {}: \
         install the server and its native module of one release",
        have.map_or("none".to_string(), |v| v.to_string())
    )))
}

#[pyclass(module = "earthfast")]
struct FarRestorePlan {
    batches: Batches,
    first_end: usize,
}

#[pymethods]
impl FarRestorePlan {
    #[new]
    fn new(length: usize, first: usize, chunk: usize) -> PyResult<Self> {
        let (batches, initial) = Batches::start(length, first, chunk).ok_or_else(|| {
            pyo3::exceptions::PyValueError::new_err("restore chunks must be positive")
        })?;
        Ok(Self {
            batches,
            first_end: initial.end,
        })
    }
    #[getter]
    fn first_end(&self) -> usize {
        self.first_end
    }

    fn advance(&mut self, hit: bool) -> Option<(usize, usize)> {
        self.batches.advance(hit).map(|r| (r.start, r.end))
    }
    fn untried(&self) -> (usize, usize) {
        let r = self.batches.untried();
        (r.start, r.end)
    }
    #[staticmethod]
    fn sizes(px: usize, min: usize, max: usize) -> Vec<usize> {
        restore_tiles::sizes(px, min, max)
    }
    #[staticmethod]
    fn zoom_indices(level: i64) -> (usize, Option<usize>) {
        restore_tiles::zoom_indices(level)
    }
    #[staticmethod]
    fn prepare(texture: &str) -> String {
        restore_tiles::prepare(texture)
    }
    #[staticmethod]
    fn write(global: bool, masks: bool, provided: Vec<String>) -> (bool, Option<&'static str>) {
        restore_tiles::write(global, masks, &provided)
    }
    #[staticmethod]
    fn complete(required: Vec<String>, supplied: Vec<String>) -> bool {
        restore_tiles::complete(&required, &supplied)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_LEASE_ABI", FAR_LEASE_ABI)?;
    m.add("FAR_RESTORE_ABI", 1)?;
    m.add_class::<FarRestorePlan>()
}
