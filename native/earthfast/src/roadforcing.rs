//! Temporary in-memory boundary for the native host's hourly snow rules.
#[allow(dead_code)] // The standalone host also uses the message builders in this module.
#[path = "snow_forcing/core.rs"]
mod core;
use crate::snow::{F_PRECIP, F_T2M, MISSING, NF};
use numpy::{ndarray::Array2, IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyOSError, PyOverflowError, PyValueError},
    prelude::*,
    types::{PyBool, PyFloat, PyInt, PyList, PyTuple},
};

type Rows<'py> = (Bound<'py, PyArray2<i32>>, Vec<i64>);
#[pyfunction]
fn snow_hourly_rows<'py>(
    py: Python<'py>,
    stamps: &Bound<'py, PyList>,
    columns: Vec<Bound<'py, PyList>>,
    offset: i64,
) -> PyResult<Rows<'py>> {
    if columns.len() != core::FIELDS.len() {
        return Err(PyValueError::new_err("wrong number of hourly columns"));
    }
    let mut times = Vec::with_capacity(stamps.len());
    for t in stamps.iter() {
        if t.is_instance_of::<PyInt>() {
            times.push(t.extract::<i64>()?);
        } else if t.is_instance_of::<PyFloat>() {
            let v = t.extract::<f64>()?;
            if v.is_nan() {
                return Err(PyValueError::new_err("cannot convert float NaN to integer"));
            }
            if v.is_infinite() {
                return Err(PyOverflowError::new_err(
                    "cannot convert float infinity to integer",
                ));
            }
            if !(-9223372036854775808.0..9223372036854775808.0).contains(&v) {
                return Err(PyOverflowError::new_err(
                    "timestamp out of range for platform time_t",
                ));
            }
            times.push(v as i64);
        }
    }
    // Bad timestamps change the row count but do not shift measurement columns.
    let mut rows = vec![MISSING; times.len() * NF];
    for ((_, col, scale), values) in core::FIELDS.into_iter().zip(columns) {
        for (row, val) in rows.as_chunks_mut::<NF>().0.iter_mut().zip(values.iter()) {
            if val.is_instance_of::<PyBool>()
                || !(val.is_instance_of::<PyInt>() || val.is_instance_of::<PyFloat>())
            {
                continue;
            }
            row[col] = core::scaled(val.extract()?, scale).map_err(|v| {
                if v.is_infinite() {
                    PyOverflowError::new_err("cannot convert float infinity to integer")
                } else {
                    PyOverflowError::new_err(format!(
                        "Python integer {v:.0} out of bounds for int32"
                    ))
                }
            })?;
        }
    }
    core::calendar(&mut rows, &times, offset);
    let data = Array2::from_shape_vec((times.len(), NF), rows)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((data.into_pyarray(py), times))
}

#[pyfunction]
fn snow_request_hours(past: usize, ahead: usize, local: bool) -> PyResult<(usize, usize)> {
    let pad = usize::from(local);
    past.checked_add(2 * pad)
        .zip(ahead.checked_add(pad))
        .ok_or_else(|| PyOverflowError::new_err(core::INCOMPLETE))
}

#[pyfunction]
fn snow_forcing_window(
    times: Vec<i64>,
    rows: PyReadonlyArray2<i32>,
    slot: i64,
    local: bool,
    past: usize,
    ahead: usize,
    elevation: bool,
) -> PyResult<(usize, usize)> {
    let rows = rows.as_array();
    if rows.dim() != (times.len(), NF) {
        return Err(PyValueError::new_err("wrong hourly record shape"));
    }
    let count = ahead
        .checked_add(1)
        .ok_or_else(|| PyOSError::new_err(core::INCOMPLETE))?;
    core::forcing_window(&times, slot, local, past, count, elevation, |i| {
        rows[[i, F_T2M]] == MISSING || rows[[i, F_PRECIP]] == MISSING
    })
    .map_err(PyOSError::new_err)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_FORCING_ABI", 1)?;
    m.add(
        "SNOW_FIELD_NAMES",
        PyTuple::new(m.py(), core::FIELDS.map(|(name, _, _)| name))?,
    )?;
    m.add_function(wrap_pyfunction!(snow_hourly_rows, m)?)?;
    m.add_function(wrap_pyfunction!(snow_request_hours, m)?)?;
    m.add_function(wrap_pyfunction!(snow_forcing_window, m)?)
}
