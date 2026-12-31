//! Terrain lattice adapters. No cache, file, DEM or other callback enters this module.
#[path = "../../world-server/src/terrain/lattice.rs"]
mod lattice;
use lattice::{Error, Heights, Key, Lattice};
use numpy::{
    ndarray::Zip, IntoPyArray, PyArray1, PyReadonlyArrayDyn, PyReadwriteArrayDyn,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyMemoryError, PyOverflowError, PyValueError},
    prelude::*,
};

fn grid(square: f64, chunk: i64) -> PyResult<Lattice> {
    Lattice::new(square, chunk).ok_or_else(|| PyValueError::new_err("invalid terrain spacing"))
}

#[pyfunction]
fn terrain_first(center: f64, size: usize, square: f64) -> PyResult<Option<i64>> {
    match grid(square, 1)?.first(center, size) {
        Ok(k) => Ok(Some(k)),
        Err(Error::Fraction) => Ok(None),
        Err(Error::Invalid) => Err(PyValueError::new_err("cannot convert float NaN to integer")),
        Err(Error::Overflow) => Err(PyOverflowError::new_err(if center.is_infinite() {
            "cannot convert float infinity to integer"
        } else {
            "terrain index exceeds int64"
        })),
    }
}

#[pyfunction]
fn terrain_axis(
    py: Python<'_>,
    start: i64,
    n: i64,
    square: f64,
) -> PyResult<Bound<'_, PyArray1<f64>>> {
    if n <= 0 {
        return Ok(PyArray1::zeros(py, [0], false));
    }
    Ok(grid(square, 1)?
        .axis(start, n as usize)
        .map_err(|_| PyMemoryError::new_err("terrain axis too large"))?
        .into_pyarray(py))
}

type Entry = (usize, usize, Key);

#[pyfunction]
fn terrain_chunks(start: Key, size: usize, chunk: i64) -> PyResult<Option<Vec<Entry>>> {
    let Some(chunks) = grid(1., chunk)?.chunks(start, size) else {
        return Ok(None);
    };
    let mut out = Vec::new();
    out.try_reserve_exact(chunks.side.saturating_mul(chunks.side))
        .map_err(|_| PyMemoryError::new_err("terrain block too large"))?;
    out.extend(chunks.entries());
    Ok(Some(out))
}

#[pyfunction]
fn terrain_quantum(relief: f64, ladder: Vec<f64>, step: f64, margin: f64, survey: bool) -> isize {
    lattice::quantum_index(relief, &ladder, step, margin, survey).map_or(-1, |i| i as isize)
}

// The caller supplies a fresh output in NumPy keep-order, including for
// transposed, sliced and zero-dimensional inputs.
fn transform<T: numpy::Element + Copy + Into<f64>>(
    src: PyReadonlyArrayDyn<T>,
    mut dst: PyReadwriteArrayDyn<f64>,
    mode: Heights,
) -> PyResult<()> {
    if !src.is_aligned() || !dst.is_aligned() {
        return Err(PyValueError::new_err("unaligned terrain grid"));
    }
    if src.shape() != dst.shape() {
        return Err(PyValueError::new_err("terrain grid shape mismatch"));
    }
    if (src.is_c_contiguous() && dst.is_c_contiguous())
        || (src.is_fortran_contiguous() && dst.is_fortran_contiguous())
    {
        mode.fill(src.as_slice()?, dst.as_slice_mut()?);
    } else {
        Zip::from(dst.as_array_mut())
            .and(src.as_array())
            .for_each(|out, &v| *out = mode.sample(v.into()));
    }
    Ok(())
}
#[pyfunction]
fn terrain_quantise(
    src: PyReadonlyArrayDyn<f64>,
    dst: PyReadwriteArrayDyn<f64>,
    q: f64,
    metres: bool,
) -> PyResult<()> {
    transform(
        src,
        dst,
        if metres {
            Heights::Snapped(q)
        } else {
            Heights::Index(q)
        },
    )
}

#[pyfunction]
fn terrain_heights(
    src: &Bound<PyAny>,
    dst: PyReadwriteArrayDyn<f64>,
    base: f64,
    maximum: f64,
) -> PyResult<()> {
    let mode = Heights::Stored {
        base,
        scale: maximum / 65536.,
    };
    if let Ok(values) = src.extract::<PyReadonlyArrayDyn<u16>>() {
        transform(values, dst, mode)
    } else {
        transform(src.extract::<PyReadonlyArrayDyn<f64>>()?, dst, mode)
    }
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("TERRAIN_GRID_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_first, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_axis, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_quantum, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_quantise, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_heights, m)?)?;
    Ok(())
}
