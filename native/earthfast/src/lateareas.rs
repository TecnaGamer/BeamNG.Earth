//! Temporary array boundary for the world server's late terrain checks.
//! Geotile lookups and publication remain with the caller.
#[path = "../../world-server/src/late_areas.rs"]
mod core;

use self::core::{Bounds, Cell};
use numpy::{PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::borrow::Cow;

type Boxes<'py> = PyReadonlyArray2<'py, f64>;

fn rows<'a>(array: &'a Boxes<'_>) -> PyResult<Cow<'a, [Bounds]>> {
    if array.shape()[1] != 4 {
        return Err(PyValueError::new_err("expected four coordinates per box"));
    }
    if array.is_c_contiguous() {
        if let Ok(data) = array.as_slice() {
            return Ok(Cow::Borrowed(data.as_chunks::<4>().0));
        }
    }
    // Retain row order for slices and column-major inputs.
    Ok(Cow::Owned(
        array
            .as_array()
            .rows()
            .into_iter()
            .map(|r| [r[0], r[1], r[2], r[3]])
            .collect(),
    ))
}

#[pyfunction]
fn late_touch(a: Boxes<'_>, b: Boxes<'_>, gap: f64) -> PyResult<bool> {
    Ok(core::touch(&rows(&a)?, &rows(&b)?, gap))
}

#[pyfunction]
fn late_links(
    cell: Cell,
    boxes: Boxes<'_>,
    prior: Vec<(Cell, Boxes<'_>)>,
    gap: f64,
) -> PyResult<Vec<Cell>> {
    let current = rows(&boxes)?;
    let mut links = Vec::new();
    for (other, old) in prior {
        if core::neighbors(cell, other) && core::touch(&current, &rows(&old)?, gap) {
            links.push(other);
        }
    }
    Ok(links)
}

#[pyfunction]
fn late_areas(log: Vec<(Cell, Vec<Cell>)>) -> Vec<Vec<usize>> {
    core::areas(&log)
}

#[pyfunction]
fn late_tiles_on(boxes: Boxes<'_>, tiles: Vec<Bounds>) -> PyResult<Vec<usize>> {
    Ok(core::tiles_on(&rows(&boxes)?, &tiles))
}

#[pyfunction]
fn late_on_block(boxes: Boxes<'_>, block: Bounds) -> PyResult<bool> {
    Ok(core::on_block(&rows(&boxes)?, block))
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("LATE_AREA_ABI", 1)?;
    m.add_function(wrap_pyfunction!(late_touch, m)?)?;
    m.add_function(wrap_pyfunction!(late_links, m)?)?;
    m.add_function(wrap_pyfunction!(late_areas, m)?)?;
    m.add_function(wrap_pyfunction!(late_tiles_on, m)?)?;
    m.add_function(wrap_pyfunction!(late_on_block, m)?)?;
    Ok(())
}
