mod core;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray2, PyReadonlyArray3, PyReadonlyArrayDyn,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn imagery_uniform(
    py: Python<'_>,
    a: PyReadonlyArrayDyn<'_, u8>,
    spread: u8,
    ocean: [u8; 3],
    tolerance: u8,
) -> PyResult<bool> {
    let c = match a.shape() {
        [_, _] => 1,
        [_, _, c] => *c,
        _ => return Err(PyValueError::new_err("expected a tile")),
    };
    let bytes = a.as_slice()?;
    if bytes.is_empty() {
        return Err(PyValueError::new_err("empty tile"));
    }
    Ok(py.detach(|| core::uniform(bytes, c, spread, ocean, tolerance)))
}

#[pyfunction]
fn imagery_holes<'py>(
    py: Python<'py>,
    rgb: PyReadonlyArray3<'py, u8>,
    limit: u8,
    k: usize,
    edge: usize,
) -> PyResult<Option<Bound<'py, PyArray2<bool>>>> {
    let (h, w, c) = rgb.as_array().dim();
    if c < 3 || k == 0 {
        return Err(PyValueError::new_err(
            "expected RGB and a positive block size",
        ));
    }
    let pixels = rgb.as_slice()?;
    let Some(mask) = py.detach(|| core::mask(pixels, w, h, c, limit, k, edge)) else {
        return Ok(None);
    };
    Ok(Some(
        Array2::from_shape_vec((h, w), mask)
            .map_err(|_| PyValueError::new_err("invalid mask size"))?
            .into_pyarray(py),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("IMAGERY_MASK_ABI", 1)?;
    m.add_function(wrap_pyfunction!(imagery_holes, m)?)?;
    m.add_function(wrap_pyfunction!(imagery_uniform, m)?)
}
