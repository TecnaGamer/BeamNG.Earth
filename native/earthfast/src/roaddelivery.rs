//! In-memory adapter for road poses and wetness snapshots.
#[path = "../../world-server/src/road_delivery.rs"]
mod core;

use core::Frame;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};

#[pyfunction]
#[pyo3(signature = (same_frame, covered, distance, limit))]
fn road_pose(
    same_frame: Option<bool>,
    covered: bool,
    distance: f64,
    limit: f64,
) -> (bool, bool, bool) {
    let plan = core::pose(same_frame, covered, distance, limit);
    (
        plan.teleport,
        plan.frame == Frame::First,
        plan.frame == Frame::Reloaded,
    )
}

#[pyfunction]
fn road_tick_due(busy: bool, now: f64, last: f64, interval: f64) -> bool {
    core::tick_due(busy, now, last, interval)
}

#[pyfunction]
fn road_patch<'py>(
    py: Python<'py>,
    keys: &Bound<'py, PyList>,
    wet: &Bound<'py, PyList>,
    zoom: i64,
    previous: Option<&Bound<'py, PyDict>>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    if keys.len() != wet.len() {
        return Err(PyValueError::new_err("missing wetness for road tile"));
    }
    let mut rows = Vec::with_capacity(keys.len());
    for (tile, level) in keys.iter().zip(wet.iter()) {
        rows.push((tile.extract()?, level.extract()?));
    }
    let rows = core::ordered(rows);
    if let Some(last) = previous {
        if core::unchanged(&rows, zoom, last.len(), |name| {
            last.get_item(name)?.map(|v| v.extract::<i64>()).transpose()
        })? {
            return Ok(None);
        }
    }
    let current = PyDict::new(py);
    for (tile, level) in rows {
        current.set_item(core::key(zoom, tile), level)?;
    }
    Ok(Some(current))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_DELIVERY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_pose, m)?)?;
    m.add_function(wrap_pyfunction!(road_tick_due, m)?)?;
    m.add_function(wrap_pyfunction!(road_patch, m)?)
}
