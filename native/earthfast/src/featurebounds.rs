//! Map feature centres and bounds. The Python owner retains the per-frame caches.
mod core;
use self::core::{Layout, EMPTY};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn layout<'a>(
    parts: &'a PyReadonlyArray1<'_, i64>,
    rings: &'a PyReadonlyArray1<'_, i64>,
    coords: &'a PyReadonlyArray1<'_, i64>,
    xy: &PyReadonlyArray2<'_, f64>,
) -> PyResult<Layout<'a>> {
    if xy.shape()[1] != 2 || !xy.is_c_contiguous() {
        return Err(PyValueError::new_err(
            "expected contiguous coordinate pairs",
        ));
    }
    Layout::new(
        parts.as_slice()?,
        rings.as_slice()?,
        coords.as_slice()?,
        xy.shape()[0],
    )
    .map_err(PyValueError::new_err)
}

#[pyfunction]
fn feature_centres<'py>(
    py: Python<'py>,
    parts: PyReadonlyArray1<'py, i64>,
    rings: PyReadonlyArray1<'py, i64>,
    coords: PyReadonlyArray1<'py, i64>,
    xy: PyReadonlyArray2<'py, f64>,
    already_summed: bool,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let table = layout(&parts, &rings, &coords, &xy)?;
    let (x, y) = table.centres(xy.as_slice()?, already_summed);
    Ok((x.into_pyarray(py), y.into_pyarray(py)))
}

/// Preserve NumPy's layout-specific reduction order for signed zero
/// and NaNs only. In particular, a column slice may have a non-unit
/// stride. An unused tail requires a packed span as in mapgeom._reduce.
fn exact_extrema(py: Python<'_>, table: &Layout<'_>, xy: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    use pyo3::types::PySlice;
    let mut out = EMPTY.repeat(table.count());
    let mut rows = Vec::new();
    let mut starts = Vec::new();
    let last = table.point(table.count());
    let cropped = last < xy.len()?;
    let first = if cropped { table.point(0) } else { 0 };
    for i in 0..table.count() {
        let start = table.point(i);
        if start != table.point(i + 1) {
            rows.push(i);
            starts.push((start - first) as i64);
        }
    }
    if rows.is_empty() {
        return Ok(out);
    }
    let starts = starts.into_pyarray(py);
    let np = py.import("numpy")?;
    for axis in 0..2 {
        let values = xy.get_item((PySlice::new(py, first as isize, last as isize, 1), axis))?;
        let values = if cropped {
            values.call_method0("copy")?
        } else {
            values
        };
        for (op, col) in [("minimum", axis), ("maximum", axis + 2)] {
            let results = np
                .getattr(op)?
                .call_method1("reduceat", (&values, &starts))?
                .call_method1("astype", ("float64",))?
                .extract::<PyReadonlyArray1<f64>>()?;
            for (&i, &value) in rows.iter().zip(results.as_slice()?) {
                out[4 * i + col] = value;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
fn feature_boxes<'py>(
    py: Python<'py>,
    parts: PyReadonlyArray1<'py, i64>,
    rings: PyReadonlyArray1<'py, i64>,
    coords: PyReadonlyArray1<'py, i64>,
    xy: PyReadonlyArray2<'py, f64>,
    source: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let table = layout(&parts, &rings, &coords, &xy)?;
    let out = match table.boxes(xy.as_slice()?) {
        Some(bounds) => bounds,
        None => exact_extrema(py, &table, source)?,
    };
    Ok(Array2::from_shape_vec((table.count(), 4), out)
        .map_err(|e| PyValueError::new_err(e.to_string()))?
        .into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FEATURE_BOUNDS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(feature_centres, m)?)?;
    m.add_function(wrap_pyfunction!(feature_boxes, m)?)
}
