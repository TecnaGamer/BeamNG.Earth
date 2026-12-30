//! Temporary server boundary. Keep the original NumPy slice as a view.
use super::*;
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::{PyInt, PyList, PySlice},
};

fn finite(t: f64) -> PyResult<f64> {
    if t.is_finite() {
        Ok(t)
    } else {
        Err(PyValueError::new_err("cannot convert float NaN to integer"))
    }
}

#[pyfunction]
fn snow_hour_index(times: &Bound<'_, PyAny>, now: f64) -> PyResult<usize> {
    let hour = slot(finite(now)?, HOUR) * HOUR;
    Ok(current_row(times.len()?, hour, |i| times.get_item(i)?.extract())?.unwrap_or(0))
}

#[pyfunction]
fn snow_window<'py>(
    py: Python<'py>,
    recs: &Bound<'py, PyAny>,
    times: &Bound<'py, PyAny>,
    now: f64,
    past: i64,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>, usize)> {
    let found = window(times.len()?, finite(now)?, past, |i| {
        times.get_item(i)?.extract()
    })?;
    if let Some(w) = found {
        let slice = PySlice::new(py, w.first as isize, isize::MAX, 1);
        Ok((recs.get_item(&slice)?, times.get_item(slice)?, w.current))
    } else {
        Ok((
            recs.get_item(PySlice::new(py, 0, 0, 1))?,
            PyList::empty(py).into_any(),
            0,
        ))
    }
}

#[pyfunction]
fn snow_slot(now: f64, width: f64) -> PyResult<i64> {
    if width == 0.0 {
        return Err(pyo3::exceptions::PyZeroDivisionError::new_err(
            "float floor division by zero",
        ));
    }
    Ok(finite(slot(now, width))? as i64)
}

#[pyfunction]
fn snow_midnight(now: f64) -> PyResult<f64> {
    if now.is_infinite() {
        return Err(PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(midnight_after(finite(now)?))
}

#[pyfunction]
fn snow_retry(fails: &Bound<'_, PyAny>, initial: f64, cap: f64, service: bool) -> PyResult<f64> {
    let v = if service && !fails.is_exact_instance_of::<PyInt>() {
        fails.py().get_type::<PyInt>().call1((fails,))?
    } else {
        fails.clone()
    };
    let n = match v.extract::<i64>() {
        Ok(n) => n,
        Err(e) if e.is_instance_of::<PyOverflowError>(v.py()) => {
            if v.lt(0)? {
                i64::MIN
            } else {
                i64::MAX
            }
        }
        Err(e) => return Err(e),
    };
    Ok(delay(n, initial, cap, service))
}

#[pyfunction]
fn snow_held(now: f64, since: f64, until: f64) -> bool {
    held(now, since, until)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SNOW_CLOCK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(snow_hour_index, m)?)?;
    m.add_function(wrap_pyfunction!(snow_window, m)?)?;
    m.add_function(wrap_pyfunction!(snow_slot, m)?)?;
    m.add_function(wrap_pyfunction!(snow_midnight, m)?)?;
    m.add_function(wrap_pyfunction!(snow_retry, m)?)?;
    m.add_function(wrap_pyfunction!(snow_held, m)?)?;
    Ok(())
}
