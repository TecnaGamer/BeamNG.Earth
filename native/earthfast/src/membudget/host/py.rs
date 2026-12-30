//! Keep the Python-owned environment, monotonic clock and per-worker caches
//! at the boundary. Query the cgroup only after the machine reading succeeds.
use super::{os::Machine, *};
use pyo3::exceptions::{PyAttributeError, PyIndexError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyList};

#[pyfunction]
fn host_memory_dir(cached: Option<String>) -> String {
    cached.unwrap_or_else(|| membership(&Machine))
}

#[pyfunction]
fn host_memory_scope(dir: &str, root: &str, free: bool) -> PyResult<Option<f64>> {
    scope(&Machine, dir, root, free).map_err(|_| PyIndexError::new_err("list index out of range"))
}

fn cap(enabled: bool, query: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
    if enabled {
        query.call0()?.extract()
    } else {
        Ok(None)
    }
}

#[pyfunction]
#[pyo3(signature=(enabled,query,setting=None))]
fn host_memory_total(
    py: Python<'_>,
    enabled: bool,
    query: &Bound<'_, PyAny>,
    setting: Option<&Bound<'_, PyAny>>,
) -> PyResult<Option<f64>> {
    if let Some(value) = setting {
        // BNGE_TOTAL_GB accepts Python's float syntax, including Unicode digits.
        match py.get_type::<PyFloat>().call1((value,)) {
            Ok(n) => return n.extract().map(Some),
            Err(e) if e.is_instance_of::<PyValueError>(py) => {}
            Err(e) => return Err(e),
        }
    }
    match physical(&Machine, || cap(enabled, query)) {
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyAttributeError>(py) =>
        {
            Ok(None)
        }
        result => result,
    }
}

#[pyfunction]
fn host_memory_free(
    py: Python<'_>,
    enabled: bool,
    query: &Bound<'_, PyAny>,
) -> PyResult<Option<f64>> {
    match available(&Machine, || cap(enabled, query)) {
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyIndexError>(py) =>
        {
            Ok(Machine.windows().map(|(_, free)| free as f64 / 1e9))
        }
        result => result,
    }
}

#[pyfunction]
fn host_memory_weight(now: f64, cache: &Bound<'_, PyList>, interval: f64) -> PyResult<f64> {
    let previous = cache.get_item(0)?.extract()?;
    let at = cache.get_item(1)?.extract()?;
    let (w, stamp) = weight(&Machine, now, previous, at, interval);
    if stamp != at || previous.is_none() {
        cache.set_item(0, w)?;
        cache.set_item(1, stamp)?;
    }
    Ok(w)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("HOST_MEMORY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(host_memory_dir, m)?)?;
    m.add_function(wrap_pyfunction!(host_memory_scope, m)?)?;
    m.add_function(wrap_pyfunction!(host_memory_total, m)?)?;
    m.add_function(wrap_pyfunction!(host_memory_free, m)?)?;
    m.add_function(wrap_pyfunction!(host_memory_weight, m)?)?;
    Ok(())
}
