//! Which country (or region) a point lies in, from polygon borders (server/countrybounds.py is the glue; PR #505's
//! regional scenery picks its poles, delineators, signs and STOP lettering by the country at each object).
//!
mod bands;
pub(crate) use bands::Map;
use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn maps() -> &'static Mutex<HashMap<String, Arc<Map>>> {
    static M: OnceLock<Mutex<HashMap<String, Arc<Map>>>> = OnceLock::new();
    M.get_or_init(|| Mutex::new(HashMap::new()))
}

pub(crate) fn map(path: &str) -> PyResult<Arc<Map>> {
    let mut m = maps().lock().unwrap();
    if let Some(x) = m.get(path) { return Ok(x.clone()); }
    let x = Arc::new(Map::open(path).map_err(PyValueError::new_err)?);
    m.insert(path.to_owned(), x.clone());
    Ok(x)
}

/// The codes of a band file (index i is code i + 1 of country_index; 0 = unknown).
#[pyfunction]
pub fn country_codes(path: &str) -> PyResult<Vec<String>> { Ok(map(path)?.codes.clone()) }

/// Per point (lats, lons in degrees): its code's index + 1 into country_codes(path), 0 where unknown.
#[pyfunction]
pub fn country_index<'py>(py: Python<'py>, path: &str, lats: PyReadonlyArray1<'py, f64>, lons: PyReadonlyArray1<'py, f64>)
        -> PyResult<Bound<'py, PyArray1<u16>>> {
    let m = map(path)?;
    let (la, lo) = (lats.as_array().to_vec(), lons.as_array().to_vec());
    if la.len() != lo.len() { return Err(PyValueError::new_err("lats and lons differ in length")); }
    let out: Result<Vec<u16>, String> = py.detach(|| la.iter().zip(&lo).map(|(&a, &b)| m.at(a, b)).collect());
    Ok(out.map_err(PyValueError::new_err)?.into_pyarray(py))
}
