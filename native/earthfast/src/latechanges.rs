//! Temporary numeric boundary. File access and coordinate projection stay with the caller.
#[path = "../../world-server/src/late_changes.rs"]
mod core;
use self::core::{Bounds, Field, Line};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArrayDyn,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Record<'py> = (
    usize,
    PyReadonlyArray2<'py, f64>,
    Option<[f64; 3]>,
    [Option<PyReadonlyArrayDyn<'py, f64>>; 4],
);
type Pair<'py> = (Vec<Record<'py>>, Vec<Record<'py>>);
type BoxTuple = (f64, f64, f64, f64);

fn lines<'a>(records: &'a [Record<'_>]) -> PyResult<Vec<Line<'a>>> {
    records
        .iter()
        .map(|(key, xy, widths, arrays)| {
            if xy.shape()[1] != 2 || !xy.is_c_contiguous() {
                return Err(PyValueError::new_err("expected contiguous station pairs"));
            }
            let mut fields = [None, None, None, None];
            for (slot, field) in fields.iter_mut().zip(arrays) {
                if let Some(a) = field {
                    if !a.is_c_contiguous() {
                        return Err(PyValueError::new_err("expected contiguous plan rows"));
                    }
                    *slot = Some(Field {
                        shape: a.shape(),
                        data: a.as_slice()?,
                    });
                }
            }
            Ok(Line {
                key: *key,
                xy: xy.as_slice()?.as_chunks::<2>().0,
                widths: *widths,
                fields,
            })
        })
        .collect()
}

#[pyfunction]
fn late_samples<'py>(
    py: Python<'py>,
    roads: Pair<'py>,
    decks: Pair<'py>,
    same: f64,
    step: f64,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let mut points = Vec::new();
    for (old, new) in [roads, decks] {
        core::samples(&lines(&old)?, &lines(&new)?, same, step, &mut points)
            .map_err(PyValueError::new_err)?;
    }
    Ok(
        Array2::from_shape_vec((points.len(), 2), points.into_flattened())
            .map_err(|_| PyValueError::new_err("invalid sample shape"))?
            .into_pyarray(py),
    )
}

#[pyfunction]
fn late_changed_boxes(
    lat: PyReadonlyArray1<'_, f64>,
    lon: PyReadonlyArray1<'_, f64>,
    cell: Bounds,
    bins: i64,
    step: f64,
) -> PyResult<Vec<BoxTuple>> {
    if lat.len() != lon.len() || bins < 1 {
        return Err(PyValueError::new_err(
            "invalid projected coordinates or grid",
        ));
    }
    Ok(
        core::boxes(lat.as_slice()?, lon.as_slice()?, cell, bins, step)
            .into_iter()
            .map(|[a, b, c, d]| (a, b, c, d))
            .collect(),
    )
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("LATE_CHANGE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(late_samples, m)?)?;
    m.add_function(wrap_pyfunction!(late_changed_boxes, m)?)?;
    Ok(())
}
