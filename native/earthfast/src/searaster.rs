//! NumPy bridge for sea cell preparation. Borrow the working planes and
//! transfer ownership of the finished cell directly to NumPy.
mod core;

use self::core::{Cell, Dem, Floor, Grid};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray2, PyReadonlyArray2, PyReadwriteArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

fn invalid() -> PyErr {
    PyValueError::new_err("invalid sea raster dimensions or layout")
}

type Mask<'py> = PyReadonlyArray2<'py, bool>;
type Output<'py, T> = Bound<'py, PyArray2<T>>;
type Planes<'py> = (Output<'py, f32>, Output<'py, f32>, Output<'py, bool>);

fn grid(shape: &[usize]) -> Grid {
    Grid {
        rows: shape[0],
        cols: shape[1],
    }
}

fn plane<T: numpy::Element>(
    py: Python<'_>,
    shape: (usize, usize),
    a: Vec<T>,
) -> PyResult<Output<'_, T>> {
    Ok(Array2::from_shape_vec(shape, a)
        .map_err(|_| invalid())?
        .into_pyarray(py))
}

#[pyfunction]
fn sea_bounds(py: Python<'_>, mask: Mask<'_>) -> PyResult<Option<(usize, usize, usize, usize)>> {
    if !mask.is_c_contiguous() {
        return Err(invalid());
    }
    let g = grid(mask.shape());
    let m = mask.as_slice()?;
    Ok(py.detach(|| g.bounds(m)))
}

#[pyfunction]
fn sea_touches(py: Python<'_>, mask: Mask<'_>, other: Mask<'_>, k: usize) -> PyResult<bool> {
    if !mask.is_c_contiguous() || !other.is_c_contiguous() || other.shape() != mask.shape() {
        return Err(invalid());
    }
    let g = grid(mask.shape());
    let (m, o) = (mask.as_slice()?, other.as_slice()?);
    Ok(py.detach(|| g.touches(m, o, k)))
}

#[pyfunction]
fn sea_remove_wide(
    py: Python<'_>,
    mask: Mask<'_>,
    steps: PyReadonlyArray2<'_, i16>,
    mut outline: PyReadwriteArray2<'_, bool>,
    k: usize,
) -> PyResult<()> {
    if !mask.is_c_contiguous()
        || !steps.is_c_contiguous()
        || !outline.is_c_contiguous()
        || steps.shape() != mask.shape()
        || outline.shape() != mask.shape()
        || k == 0
        || k > i16::MAX as usize
    {
        return Err(invalid());
    }
    let g = grid(mask.shape());
    let (m, s, o) = (mask.as_slice()?, steps.as_slice()?, outline.as_slice_mut()?);
    py.detach(|| g.remove_wide(m, s, o, k));
    Ok(())
}

fn dem<'a>(e: &'a PyReadonlyArray2<'_, f64>, config: (usize, usize, usize)) -> PyResult<Dem<'a>> {
    if !e.is_c_contiguous() {
        return Err(invalid());
    }
    let (step, y, x) = config;
    Ok(Dem {
        grid: grid(e.shape()),
        elevations: e.as_slice()?,
        step,
        origin: (y, x),
    })
}

#[pyfunction]
fn sea_river_levels<'py>(
    py: Python<'py>,
    mask: Mask<'py>,
    e: PyReadonlyArray2<'py, f64>,
    config: (usize, usize, usize),
    limits: (f64, usize, f64, f64),
) -> PyResult<Output<'py, f32>> {
    if !mask.is_c_contiguous() {
        return Err(invalid());
    }
    let g = grid(mask.shape());
    let d = dem(&e, config)?;
    let m = mask.as_slice()?;
    let (flat, radius, q, bank) = limits;
    let out = py
        .detach(|| d.levels(m, g.cols, flat, radius, q, bank))
        .ok_or_else(invalid)?;
    plane(py, (g.rows, g.cols), out)
}

#[pyfunction]
fn sea_lake_dry<'py>(
    py: Python<'py>,
    mask: Mask<'py>,
    e: PyReadonlyArray2<'py, f64>,
    config: (usize, usize, usize),
    threshold: f64,
) -> PyResult<Output<'py, bool>> {
    if !mask.is_c_contiguous() {
        return Err(invalid());
    }
    let g = grid(mask.shape());
    let d = dem(&e, config)?;
    let m = mask.as_slice()?;
    let out = py
        .detach(|| d.dry(m, g.cols, threshold))
        .ok_or_else(invalid)?;
    plane(py, (g.rows, g.cols), out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn sea_finish<'py>(
    py: Python<'py>,
    sea: Mask<'py>,
    mut depth: PyReadwriteArray2<'py, f32>,
    mut level: PyReadwriteArray2<'py, f32>,
    outline: Mask<'py>,
    config: (usize, usize, usize, usize),
    profile: (f32, f32, f32, f32, f32, f32, f32),
    steps: Option<PyReadonlyArray2<'py, i16>>,
    bathy: Option<PyReadonlyArray2<'py, f32>>,
    bands: Option<PyReadonlyArray2<'py, f32>>,
) -> PyResult<Option<Planes<'py>>> {
    let (size, pad, outline_pad, level_pad) = config;
    let n = sea.shape()[0];
    let shape = [n, n];
    if pad == 0
        || pad > n / 2
        || size == 0
        || size != n - 2 * pad
        || outline_pad > n * 2
        || level_pad > n * 2
        || sea.shape() != shape
        || depth.shape() != shape
        || level.shape() != shape
        || outline.shape() != shape
        || !sea.is_c_contiguous()
        || !depth.is_c_contiguous()
        || !level.is_c_contiguous()
        || !outline.is_c_contiguous()
        || steps
            .as_ref()
            .is_some_and(|a| a.shape() != shape || !a.is_c_contiguous())
        || [bathy.as_ref(), bands.as_ref()]
            .into_iter()
            .flatten()
            .any(|a| a.shape() != shape || !a.is_c_contiguous())
    {
        return Err(invalid());
    }
    let cell = Cell {
        n,
        pad,
        outline_pad,
        level_pad,
    };
    let (px, elevation, slope, cap, shore_slope, min, max) = profile;
    let floor = Floor {
        px,
        elevation,
        slope,
        cap,
        shore_slope,
        min,
        max,
    };
    let sea = sea.as_slice()?;
    let depth = depth.as_slice_mut()?;
    let level = level.as_slice_mut()?;
    let outline = outline.as_slice()?;
    let steps = steps.as_ref().map(|v| v.as_slice()).transpose()?;
    let bathy = bathy.as_ref().map(|v| v.as_slice()).transpose()?;
    let bands = bands.as_ref().map(|v| v.as_slice()).transpose()?;
    let planes = py.detach(|| {
        if let Some(s) = steps {
            floor.carve(sea, depth, level, s, bathy, bands)
        }
        cell.finish(depth, level, outline)
    });
    let side = (size + 2, size + 2);
    planes
        .map(|a| {
            Ok((
                plane(py, side, a.depth)?,
                plane(py, side, a.level)?,
                plane(py, side, a.outline)?,
            ))
        })
        .transpose()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SEA_RASTER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sea_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(sea_touches, m)?)?;
    m.add_function(wrap_pyfunction!(sea_remove_wide, m)?)?;
    m.add_function(wrap_pyfunction!(sea_river_levels, m)?)?;
    m.add_function(wrap_pyfunction!(sea_lake_dry, m)?)?;
    m.add_function(wrap_pyfunction!(sea_finish, m)?)?;
    Ok(())
}
