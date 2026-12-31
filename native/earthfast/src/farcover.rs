//! Far-field overlap adapters. Borrow the server's grids for the duration
//! of the computation, releasing the GIL for both terrain and swap workers.
pub(crate) mod core;
use self::core::{Bounds, Tile};
use numpy::{PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};

type Grid<'py> = PyReadonlyArray2<'py, f64>;
type Candidate<'py> = (Py<PyAny>, Bounds, Grid<'py>);
type Mesh<'py, T> = (Bounds, f64, PyReadonlyArray2<'py, T>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid far coverage grid or spacing")
}

fn tile<'a, T: numpy::Element>(
    bb: Bounds,
    size: f64,
    grid: &'a PyReadonlyArray2<'_, T>,
) -> PyResult<Tile<'a, T>> {
    let n = grid.shape()[0];
    if grid.shape()[1] != n || !grid.is_c_contiguous() {
        return Err(invalid());
    }
    Tile::new(bb, grid.as_slice()?, n, size).ok_or_else(invalid)
}

#[pyfunction]
fn far_cover_partials(
    sent: &Bound<'_, PyAny>,
    tile_type: &Bound<'_, PyAny>,
    block: Bounds,
) -> PyResult<Vec<(Py<PyAny>, Bounds)>> {
    let mut out = Vec::new();
    for item in sent.try_iter()? {
        let pair = item?;
        let t = pair.get_item(1)?;
        if t.is_instance(tile_type)? {
            let bb = t.getattr("bbox")?.extract()?;
            if core::partial(bb, block) {
                out.push((pair.get_item(0)?.unbind(), bb));
            }
        }
    }
    Ok(out)
}

#[pyfunction]
fn far_cover_sink(
    py: Python<'_>,
    grid: Grid<'_>,
    bb: Bounds,
    heights: Grid<'_>,
    origin: (f64, f64),
    square: f64,
    margin: f64,
) -> PyResult<Option<f64>> {
    let t = tile(bb, bb.2 - bb.0, &grid)?;
    let h = heights.as_array();
    let (n, width) = h.dim();
    if n != width || square <= 0. || !square.is_finite() {
        return Err(invalid());
    }
    Ok(py.detach(|| core::sink(&t, origin, square, n, margin, |y, x| h[[y, x]])))
}

#[pyfunction]
fn far_cover_block<'py>(
    py: Python<'py>,
    candidates: Vec<Candidate<'py>>,
    bytes: PyReadonlyArray2<'py, u8>,
    origin: (f64, f64),
    square: f64,
    quantization: (f64, f64),
    margin: f64,
) -> PyResult<Bound<'py, PyDict>> {
    // A .ter starts its little-endian samples at byte 5, which is unaligned
    // for u16. A PNG has a negative row stride. Borrow both as byte rows.
    let q = bytes.as_array();
    let (n, width) = q.dim();
    if n.checked_mul(2) != Some(width) || square <= 0. || !square.is_finite() {
        return Err(invalid());
    }
    let (base, scale) = quantization;
    let height = |y: usize, x: usize| {
        let sample = u16::from_le_bytes([q[[y, 2 * x]], q[[y, 2 * x + 1]]]);
        base + sample as f64 * scale
    };
    let tiles = candidates
        .iter()
        .map(|(_, bb, g)| tile(*bb, bb.2 - bb.0, g))
        .collect::<PyResult<Vec<_>>>()?;
    let sinks: Vec<_> = py.detach(|| {
        tiles
            .iter()
            .map(|t| core::sink(t, origin, square, n, margin, height))
            .collect()
    });
    let out = PyDict::new(py);
    for ((key, _, _), sink) in candidates.iter().zip(sinks) {
        if let Some(m) = sink {
            out.set_item(key, core::round_up(m).ok_or_else(invalid)?)?;
        }
    }
    Ok(out)
}

fn meshes<'a, T: numpy::Element>(side: &'a [Mesh<'_, T>]) -> PyResult<Vec<Tile<'a, T>>> {
    side.iter()
        .map(|(bb, size, grid)| tile(*bb, *size, grid))
        .collect()
}

fn compare<T: numpy::Element + Copy + Into<f64> + Sync>(
    py: Python<'_>,
    adds: Vec<Mesh<'_, T>>,
    removes: Vec<Mesh<'_, T>>,
) -> PyResult<(f64, f64)> {
    let (adds, removes) = (meshes(&adds)?, meshes(&removes)?);
    py.detach(|| core::group_deltas(&adds, &removes))
        .ok_or_else(invalid)
}

#[pyfunction]
fn far_group_deltas(
    py: Python<'_>,
    adds: Vec<Mesh<'_, f64>>,
    removes: Vec<Mesh<'_, f64>>,
) -> PyResult<(f64, f64)> {
    compare(py, adds, removes)
}

#[pyfunction]
fn far_group_deltas_f32(
    py: Python<'_>,
    adds: Vec<Mesh<'_, f32>>,
    removes: Vec<Mesh<'_, f32>>,
) -> PyResult<(f64, f64)> {
    compare(py, adds, removes)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_COVER_ABI", 1)?;
    m.add("FAR_DELTA_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_group_deltas_f32, m)?)?;
    m.add_function(wrap_pyfunction!(far_cover_partials, m)?)?;
    m.add_function(wrap_pyfunction!(far_cover_sink, m)?)?;
    m.add_function(wrap_pyfunction!(far_cover_block, m)?)?;
    m.add_function(wrap_pyfunction!(far_group_deltas, m)?)
}
