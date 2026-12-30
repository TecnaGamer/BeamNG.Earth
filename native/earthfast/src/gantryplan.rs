#[path = "../../world-server/src/gantry.rs"]
mod core;
use core::{Point, Size};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn gantry_dimensions(longest: f64, names: usize, symbols: usize, direction: Option<f64>) -> Size {
    core::dimensions(longest, names, symbols, direction)
}
#[pyfunction]
fn gantry_edge(travel: Point, start: Point, end: Point, t: f64, width: f64) -> (Point, f64) {
    core::road_edge(travel, start, end, t, width)
}

#[pyclass(module = "earthfast")]
struct GantrySites(core::Sites);
#[pymethods]
impl GantrySites {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }
    fn __next__(&mut self) -> Option<(f64, Point)> {
        self.0.next()
    }
}

type Plan = (Vec<(f64, f64)>, bool, GantrySites, GantrySites);
#[pyfunction]
fn gantry_layout(
    boards: Vec<Size>,
    centre: Point,
    right: Point,
    edge: f64,
    exit_side: Option<f64>,
) -> PyResult<Plan> {
    let plan = core::layout(&boards, exit_side, edge).ok_or_else(|| {
        PyValueError::new_err("expected overhead boards or a through and exit pair")
    })?;
    let [left, right] = plan.supports(centre, right);
    Ok((
        plan.panels,
        plan.edge_limited,
        GantrySites(left),
        GantrySites(right),
    ))
}
#[pyfunction]
fn gantry_span_allowed(left: f64, right: f64) -> bool {
    core::span_allowed(left, right)
}
#[pyfunction]
fn gantry_bottom(road: f64, bases: Point) -> f64 {
    core::bottom(road, bases)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GANTRY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(gantry_dimensions, m)?)?;
    m.add_function(wrap_pyfunction!(gantry_edge, m)?)?;
    m.add_function(wrap_pyfunction!(gantry_layout, m)?)?;
    m.add_function(wrap_pyfunction!(gantry_span_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(gantry_bottom, m)?)
}
