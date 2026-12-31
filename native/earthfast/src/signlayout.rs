#[path = "../../world-server/src/sign_layout.rs"]
mod core;

use core::{Approach, Decision, Envelope, Layout, Point};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

#[pyfunction]
fn sign_groups(rows: Vec<(Point, Point, Point, usize)>) -> Vec<Vec<usize>> {
    let rows: Vec<_> = rows
        .into_iter()
        .map(|(end, travel, before, label)| Approach {
            end,
            travel,
            before,
            label,
        })
        .collect();
    core::groups(&rows)
}

#[pyfunction]
fn sign_owns(bounds: [f64; 4], centre: Point) -> bool {
    core::owns(bounds, centre)
}

#[pyclass(frozen, module = "earthfast")]
struct SignEnvelope(Envelope);
#[pymethods]
impl SignEnvelope {
    #[new]
    fn new(
        centre: Point,
        z: f64,
        travel: Point,
        bottom: f64,
        width: f64,
        height: f64,
        panels: Option<Vec<(f64, f64, f64)>>,
    ) -> PyResult<Self> {
        let board = Envelope {
            centre,
            z,
            travel,
            bottom,
            half_width: width / 2.,
            height,
        };
        match panels {
            None => Ok(Self(board)),
            Some(items) => board
                .panels(&items)
                .map(Self)
                .ok_or_else(|| PyValueError::new_err("max() iterable argument is empty")),
        }
    }
    fn overlaps(&self, other: &Self, clearance: f64) -> bool {
        self.0.overlaps(&other.0, clearance)
    }
    fn merge(
        &self,
        other: &Self,
        same_distance: bool,
        exit: bool,
        other_exit: bool,
    ) -> Option<bool> {
        self.0.merge(&other.0, same_distance, exit, other_exit)
    }
    fn retries(&self) -> Vec<Point> {
        self.0.retries().to_vec()
    }
}

/// One per tile. The host interns labels and keeps records in the same order.
#[pyclass(module = "earthfast")]
struct SignLayout(Layout);
#[pymethods]
impl SignLayout {
    #[new]
    fn new() -> Self {
        Self(Layout::default())
    }
    fn inspect(&self, key: usize, sign: &SignEnvelope) -> (bool, Option<usize>) {
        match self.0.inspect(key, &sign.0) {
            Decision::Duplicate => (true, None),
            Decision::Clear => (false, None),
            Decision::Conflict(i) => (false, Some(i)),
        }
    }
    fn blocked(&self, sign: &SignEnvelope, skip: Option<usize>) -> bool {
        self.0.blocked(&sign.0, skip)
    }
    fn accept(&mut self, key: usize, sign: &SignEnvelope, replace: Option<usize>) -> PyResult<()> {
        if !self.0.accept(key, sign.0, replace) {
            return Err(PyIndexError::new_err("unknown sign to replace"));
        }
        Ok(())
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SIGN_LAYOUT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sign_groups, m)?)?;
    m.add_function(wrap_pyfunction!(sign_owns, m)?)?;
    m.add_class::<SignEnvelope>()?;
    m.add_class::<SignLayout>()
}
