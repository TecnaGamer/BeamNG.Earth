//! NumPy bindings to the CHM window and crown candidate kernels.
mod core;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyReadonlyArray3, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Array<'py, T> = Bound<'py, PyArray1<T>>;
type Window<'py> = (
    Array<'py, f64>,
    Array<'py, f64>,
    Array<'py, bool>,
    Array<'py, bool>,
);
type Peaks<'py> = (Bound<'py, PyArray2<f32>>, Array<'py, i64>, Array<'py, i64>);

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_CANOPY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(veg_canopy_window, m)?)?;
    m.add_function(wrap_pyfunction!(veg_canopy, m)?)?;
    Ok(())
}

#[pyfunction]
fn veg_canopy_window<'py>(
    py: Python<'py>,
    grid: &Bound<'py, PyAny>,
    geometry: (f64, f64, f64, f64),
    bounds: (f64, f64, f64, f64),
) -> PyResult<Option<Window<'py>>> {
    let shape = grid.cast::<numpy::PyUntypedArray>()?.shape();
    if shape.len() != 2 {
        return Err(PyValueError::new_err("expected a canopy grid"));
    }
    Ok(
        core::window((shape[0], shape[1]), geometry, bounds).map(|w| {
            (
                w.x.into_pyarray(py),
                w.y.into_pyarray(py),
                w.cols.into_pyarray(py),
                w.rows.into_pyarray(py),
            )
        }),
    )
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_canopy<'py>(
    py: Python<'py>,
    grid: &Bound<'py, PyAny>,
    nodata: Option<f64>,
    cols: PyReadonlyArray1<'py, bool>,
    rows: PyReadonlyArray1<'py, bool>,
    blocked: PyReadonlyArray2<'py, bool>,
    deck: PyReadonlyArray2<'py, bool>,
    road: PyReadonlyArray2<'py, bool>,
    curb: PyReadonlyArray2<'py, bool>,
    push: PyReadonlyArray3<'py, f32>,
    scale: f64,
    bush: f32,
    tree: f32,
) -> PyResult<Peaks<'py>> {
    let (n, w) = (rows.shape()[0], cols.shape()[0]);
    let raw = grid.cast::<numpy::PyUntypedArray>()?;
    if !raw.is_c_contiguous()
        || !blocked.is_c_contiguous()
        || !deck.is_c_contiguous()
        || !road.is_c_contiguous()
        || !curb.is_c_contiguous()
        || !push.is_c_contiguous()
    {
        return Err(PyValueError::new_err("canopy inputs must be row-major"));
    }
    if [
        raw.shape(),
        blocked.shape(),
        deck.shape(),
        road.shape(),
        curb.shape(),
    ]
    .iter()
    .any(|s| **s != [n, w])
        || push.shape() != [3, n, w]
    {
        return Err(PyValueError::new_err("inconsistent canopy grid dimensions"));
    }
    let masks = core::Masks {
        rows: rows.as_slice()?,
        cols: cols.as_slice()?,
        blocked: blocked.as_slice()?,
        deck: deck.as_slice()?,
        road: road.as_slice()?,
        curb: curb.as_slice()?,
        push: push.as_slice()?,
    };
    let missing = nodata.unwrap_or(255.);
    let out = if let Ok(bytes) = grid.extract::<PyReadonlyArray2<'py, u8>>() {
        let src = bytes.as_slice()?;
        let null = (missing as u8 as f64 == missing).then_some(missing as u8);
        py.detach(|| masks.candidates(src, null, scale, bush, tree))
    } else {
        let floats = grid.extract::<PyReadonlyArray2<'py, f32>>()?;
        let src = floats.as_slice()?;
        py.detach(|| masks.candidates(src, Some(missing as f32), scale, bush, tree))
    }
    .map_err(PyValueError::new_err)?;
    let hs = Array2::from_shape_vec((n, w), out.heights)
        .map_err(|e| PyValueError::new_err(e.to_string()))?
        .into_pyarray(py);
    Ok((hs, out.rows.into_pyarray(py), out.cols.into_pyarray(py)))
}
