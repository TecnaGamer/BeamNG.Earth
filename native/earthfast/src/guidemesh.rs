//! Value-only adapter. Sign art, files and mutable caller buffers stay outside Rust.
#[path = "../../world-server/src/guide_mesh.rs"]
mod core;

use core::{Face, Frame, Mesh, Pair, Point, UV};
use pyo3::{exceptions::PyValueError, prelude::*};

type Placement = (Point, Point, Point, Point, usize);
type Output = (Vec<Point>, Vec<Face>, Vec<Pair>, Vec<i64>);

fn start((centre, face, right, origin, base): Placement) -> PyResult<Mesh> {
    if base > isize::MAX as usize {
        return Err(PyValueError::new_err("invalid mesh offset"));
    }
    Ok(Mesh::new(
        Frame {
            centre,
            face,
            right,
            origin,
        },
        base,
    ))
}
fn finish(m: Mesh) -> Output {
    let b = m.batch;
    (b.points, b.triangles, b.uv, b.materials)
}

#[pyfunction]
fn guide_triangle(
    place: Placement,
    points: [Point; 3],
    material: i64,
    uv: Option<[Pair; 3]>,
) -> PyResult<Output> {
    let mut m = start(place)?;
    m.triangle(points, material, uv.unwrap_or([(0., 0.); 3]));
    Ok(finish(m))
}
#[pyfunction]
fn guide_quad(
    place: Placement,
    points: [Point; 4],
    material: i64,
    uv: Option<[Pair; 4]>,
) -> PyResult<Output> {
    let mut m = start(place)?;
    m.quad(points, material, uv.unwrap_or(UV));
    Ok(finish(m))
}
#[pyfunction]
fn guide_box(place: Placement, lo: Point, hi: Point, material: i64) -> PyResult<Output> {
    let mut m = start(place)?;
    m.cuboid(lo, hi, material);
    Ok(finish(m))
}
#[pyfunction]
fn guide_rectangle(
    place: Placement,
    width: f64,
    bottom: f64,
    height: f64,
    depth: f64,
    material: i64,
    offset: f64,
) -> PyResult<Output> {
    let mut m = start(place)?;
    m.rectangle(width, bottom, height, depth, material, offset);
    Ok(finish(m))
}
#[pyfunction]
fn guide_outline(width: f64, bottom: f64, height: f64, radius: f64, offset: f64) -> [Pair; 28] {
    core::outline(width, bottom, height, radius, offset)
}
#[pyfunction]
fn guide_rounded(
    place: Placement,
    size: Point,
    radius: f64,
    depth: f64,
    material: i64,
    sides: (bool, bool),
    offset: f64,
) -> PyResult<Output> {
    let mut m = start(place)?;
    let [w, b, h] = size;
    m.rounded(
        &core::outline(w, b, h, radius, offset),
        depth,
        material,
        sides.0,
        sides.1,
    );
    Ok(finish(m))
}
#[pyfunction]
fn guide_panel(
    place: Placement,
    width: f64,
    bottom: f64,
    height: f64,
    material: i64,
    offset: f64,
) -> PyResult<Output> {
    let mut m = start(place)?;
    m.panel(width, bottom, height, material, offset);
    Ok(finish(m))
}
#[pyfunction]
fn guide_bar(place: Placement, a: Point, b: Point, radius: f64) -> PyResult<Output> {
    let mut m = start(place)?;
    m.bar(a, b, radius);
    Ok(finish(m))
}
#[pyfunction]
fn guide_gantry(
    py: Python<'_>,
    place: Placement,
    poles: [f64; 2],
    bases: Vec<f64>,
    beam: f64,
) -> PyResult<Output> {
    let mut m = start(place)?;
    py.detach(move || {
        m.gantry(poles, &bases, beam)
            .map_err(PyValueError::new_err)?;
        Ok(finish(m))
    })
}
pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("GUIDE_MESH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(guide_triangle, m)?)?;
    m.add_function(wrap_pyfunction!(guide_quad, m)?)?;
    m.add_function(wrap_pyfunction!(guide_box, m)?)?;
    m.add_function(wrap_pyfunction!(guide_rectangle, m)?)?;
    m.add_function(wrap_pyfunction!(guide_outline, m)?)?;
    m.add_function(wrap_pyfunction!(guide_rounded, m)?)?;
    m.add_function(wrap_pyfunction!(guide_panel, m)?)?;
    m.add_function(wrap_pyfunction!(guide_bar, m)?)?;
    m.add_function(wrap_pyfunction!(guide_gantry, m)?)?;
    Ok(())
}
