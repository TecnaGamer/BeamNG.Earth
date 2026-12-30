#[path = "../../world-server/src/route_marker.rs"]
mod core;
use core::{Art, Border, Face, Panel, Point, Road, Template, XY};
use pyo3::{
    exceptions::{PyIndexError, PyZeroDivisionError},
    prelude::*,
};

#[pyfunction]
fn marker_layout(rows: Vec<(bool, f64, bool, bool)>) -> PyResult<(Vec<Panel>, f64, f64, f64)> {
    let rows: Vec<_> = rows
        .into_iter()
        .map(|(artwork, aspect, direction, plaque)| Template {
            artwork,
            aspect,
            direction,
            plaque,
        })
        .collect();
    let l = core::layout(&rows).ok_or_else(|| PyZeroDivisionError::new_err("division by zero"))?;
    Ok((l.panels, l.total, l.width, l.height))
}
#[pyfunction]
fn marker_query(point: XY, bounds: [f64; 4], margin: f64) -> bool {
    core::in_query(point, bounds, margin)
}
#[pyfunction]
fn marker_walk(points: Vec<XY>, cross: Vec<XY>, side: f64, width: f64, walk: f64) -> Vec<XY> {
    let line: Vec<_> = points.into_iter().zip(cross).collect();
    core::sidewalk(&line, side, width, walk)
}
#[pyfunction]
fn marker_road(
    direction: XY,
    rows: Vec<(f64, String, XY, Option<f64>)>,
    left: bool,
) -> Option<(usize, XY, XY)> {
    let rows: Vec<_> = rows
        .into_iter()
        .map(|(distance, id, tangent, one_way)| Road {
            distance,
            id,
            tangent,
            one_way,
        })
        .collect();
    core::choose(direction, &rows, left)
}
#[pyfunction]
fn marker_crossing(distance: f64, tangent: XY, travel: XY) -> bool {
    core::crossing(distance, tangent, travel)
}
#[pyfunction]
fn marker_sites(
    at: XY,
    right: XY,
    cross: [XY; 2],
    t: f64,
    road: f64,
    width: f64,
    mapped: Option<XY>,
) -> (Vec<XY>, [f64; 3]) {
    let s = core::sites(at, right, cross, t, road, width, mapped);
    (s.points, s.clearances)
}
#[pyfunction]
fn marker_samples(centre: XY, right: XY, road: XY, width: f64, posts: Vec<f64>) -> Vec<XY> {
    core::samples(centre, right, road, width, &posts)
}
#[pyfunction]
fn marker_heights(width: f64, values: Vec<f64>) -> Option<(f64, Vec<f64>)> {
    core::heights(width, &values)
}
#[pyfunction]
fn marker_supports(
    posts: Vec<f64>,
    bases: Vec<f64>,
    bottom: f64,
    height: f64,
) -> Vec<(Point, Point)> {
    core::supports(&posts, &bases, bottom, height)
}
#[pyfunction]
fn marker_plaques(bottom: f64, height: f64) -> [f64; 4] {
    core::plaques(bottom, height)
}
#[pyfunction]
fn marker_art(
    ring: Vec<XY>,
    y: f64,
    b: f64,
    w: f64,
    h: f64,
    profile: Option<Vec<Face>>,
) -> PyResult<Vec<Art>> {
    if w == 0. || h == 0. {
        return Err(PyZeroDivisionError::new_err("float division by zero"));
    }
    core::art(&ring, profile.as_deref(), y, b, w, h)
        .ok_or_else(|| PyIndexError::new_err("invalid shield triangle"))
}
#[pyfunction]
fn marker_backing(
    py: Python<'_>,
    start: usize,
    points: Vec<Point>,
    faces: Vec<Face>,
    origin: Point,
    face: Point,
) -> Vec<Point> {
    py.detach(move || core::backing(start, &points, &faces, origin, face))
}
#[pyfunction]
fn marker_borders(rings: [Vec<XY>; 3], border: i64, fill: i64) -> (Vec<Border>, Vec<[Point; 3]>) {
    core::borders(&rings, border, fill)
}
pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("ROUTE_MARKER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(marker_layout, m)?)?;
    m.add_function(wrap_pyfunction!(marker_query, m)?)?;
    m.add_function(wrap_pyfunction!(marker_walk, m)?)?;
    m.add_function(wrap_pyfunction!(marker_road, m)?)?;
    m.add_function(wrap_pyfunction!(marker_crossing, m)?)?;
    m.add_function(wrap_pyfunction!(marker_sites, m)?)?;
    m.add_function(wrap_pyfunction!(marker_samples, m)?)?;
    m.add_function(wrap_pyfunction!(marker_heights, m)?)?;
    m.add_function(wrap_pyfunction!(marker_supports, m)?)?;
    m.add_function(wrap_pyfunction!(marker_plaques, m)?)?;
    m.add_function(wrap_pyfunction!(marker_art, m)?)?;
    m.add_function(wrap_pyfunction!(marker_backing, m)?)?;
    m.add_function(wrap_pyfunction!(marker_borders, m)?)?;
    Ok(())
}
