//! The frame may be either an ENU or a world frame. Ask it for the anchor's
//! curved ground once per patch, including partial cache hits.
mod core;
use core::{Bounds, Error, Grid};
use numpy::{
    ndarray::{s, ArrayView1, ArrayView2},
    IntoPyArray, PyArray1, PyReadonlyArrayDyn,
};
use pyo3::{
    exceptions::{PyMemoryError, PyOverflowError, PyValueError, PyZeroDivisionError},
    prelude::*,
    types::PyDict,
};
use std::path::Path;

impl From<Error> for PyErr {
    fn from(err: Error) -> Self {
        match err {
            Error::Division => PyZeroDivisionError::new_err("float division by zero"),
            Error::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
            Error::Infinite => PyOverflowError::new_err("cannot convert float infinity to integer"),
            Error::TooLarge => PyMemoryError::new_err("terrain patch is too large"),
        }
    }
}

#[pyfunction]
fn patch_snap(x0: f64, y0: f64, x1: f64, y1: f64) -> Bounds {
    core::snap((x0, y0, x1, y1))
}
#[pyfunction]
#[pyo3(signature=(px0,py0,side=core::PIECE))]
fn patch_cell(px0: f64, py0: f64, side: f64) -> PyResult<String> {
    Ok(core::cell(px0, py0, side)?)
}
#[pyfunction]
#[pyo3(signature=(bounds,side=core::PIECE))]
fn patch_pieces(bounds: Bounds, side: f64) -> PyResult<Vec<Bounds>> {
    Ok(Grid::new(bounds, side)?.pieces().collect())
}
#[pyfunction]
#[pyo3(signature=(bounds,step=core::STEP))]
fn patch_grid<'py>(
    py: Python<'py>,
    bounds: Bounds,
    step: f64,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let g = Grid::new(bounds, step)?;
    Ok((g.x.into_pyarray(py), g.y.into_pyarray(py)))
}

#[pyfunction]
fn patch_build(
    py: Python<'_>,
    bounds: Bounds,
    prefix: &str,
    step: f64,
    sample: &Bound<'_, PyAny>,
    write: &Bound<'_, PyAny>,
) -> PyResult<(Vec<(String, (f64, f64))>, u128)> {
    let tiles = py.detach(|| core::plan(bounds, prefix, |path| Path::new(path).exists()))?;
    if tiles.iter().any(|t| !t.done) {
        let g = Grid::new(bounds, step)?;
        let (x, y) = g.points()?;
        let heights = sample.call1((x.into_pyarray(py), y.into_pyarray(py)))?;
        let z: PyReadonlyArrayDyn<'_, f64> = heights.extract()?;
        let z = ArrayView2::from_shape((g.y.len(), g.x.len()), z.as_slice()?)
            .map_err(|_| PyValueError::new_err("terrain patch height count"))?;
        let (xs, ys) = (ArrayView1::from(&g.x), ArrayView1::from(&g.y));
        let kwargs = PyDict::new(py);
        kwargs.set_item("collision_only", true)?;
        kwargs.set_item("material", core::MATERIAL)?;
        kwargs.set_item("close", false)?;
        for tile in tiles.iter().filter(|t| !t.done) {
            let (i, j, u, v) = tile.window(bounds, step);
            let (u, v) = (u.min(xs.len()), v.min(ys.len()));
            let (i, j) = (i.min(u), j.min(v));
            let (cx, cy) = tile.centre();
            let (pos, tris) = super::grid_mesh_views(
                py,
                xs.slice(s![i..u]),
                ys.slice(s![j..v]),
                z.slice(s![j..v, i..u]),
                cx,
                cy,
            )?;
            write.call((&tile.path, pos, tris), Some(&kwargs))?;
        }
    }
    let total = core::triangles(step, tiles.len())?;
    let parts = tiles
        .into_iter()
        .map(|tile| {
            let c = tile.centre();
            (tile.path, c)
        })
        .collect();
    Ok((parts, total))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_PATCH_ABI", 1)?;
    m.add("PATCH_STEP", core::STEP)?;
    m.add("PATCH_SNAP", core::SNAP)?;
    m.add("PATCH_MAX_SIDE", core::MAX_SIDE)?;
    m.add("PATCH_PIECE", core::PIECE)?;
    m.add("PATCH_MATERIAL", core::MATERIAL)?;
    m.add_function(wrap_pyfunction!(patch_build, m)?)?;
    m.add_function(wrap_pyfunction!(patch_cell, m)?)?;
    m.add_function(wrap_pyfunction!(patch_grid, m)?)?;
    m.add_function(wrap_pyfunction!(patch_pieces, m)?)?;
    m.add_function(wrap_pyfunction!(patch_snap, m)?)?;
    Ok(())
}
