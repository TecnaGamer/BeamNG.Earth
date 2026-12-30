//! One short-lived accumulator per far texture batch. It retains no client,
//! tile key, visibility cache or Python callback.
mod core;
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn error(e: core::Error) -> PyErr {
    match e {
        core::Error::Length => {
            PyValueError::new_err("far tile widths, limits and scopes must have equal length")
        }
        core::Error::Index => PyIndexError::new_err("far tile vote index out of range"),
    }
}

#[pyclass(module = "earthfast")]
struct TileVotes(core::Votes);

#[pymethods]
impl TileVotes {
    #[new]
    fn new(full: Vec<i64>, limits: Vec<i64>, global_tiles: Vec<bool>) -> PyResult<Self> {
        core::Votes::new(&full, &limits, &global_tiles)
            .map(Self)
            .map_err(error)
    }

    fn pending(&self, same_anchor: bool) -> Vec<usize> {
        self.0.pending(same_anchor)
    }

    #[pyo3(signature=(positions,widths))]
    fn observe(&mut self, positions: Vec<usize>, widths: Option<Vec<i64>>) -> PyResult<()> {
        self.0.observe(&positions, widths.as_deref()).map_err(error)
    }

    fn widths(&self) -> Vec<i64> {
        self.0.widths()
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TILE_VOTES_ABI", 1)?;
    m.add_class::<TileVotes>()
}
