//! Array adapter for measured road geometry.
use super::pyobj::CArr2;
use crate::dm as linear;
use pyo3::prelude::*;

#[path = "geometry.rs"]
mod geometry;
pub(super) use geometry::length;

/// Circle radius in metres from the first two columns of a ring's points.
/// roads.ring_radius's circle of a ring's points ll (k, 2: lon, lat): its radius in m, None for fewer than 5 points, a
/// fit off by more than 15 % of its radius, or a radius outside 3-80 m.
#[pyfunction]
pub fn ring_radius(ll: CArr2<'_, f64>) -> PyResult<Option<f64>> {
    let p = ll.as_array();
    if p.ncols() < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("ring_radius: (k, 2) lon / lat"));
    }
    if p.ncols() == 2 {
        if let Some(flat) = p.as_slice() {
            let xy = flat.as_chunks::<2>().0;
            return Ok(geometry::radius(xy.len(), |i| xy[i]));
        }
    }
    Ok(geometry::radius(p.nrows(), |i| [p[[i, 0]], p[[i, 1]]]))
}
