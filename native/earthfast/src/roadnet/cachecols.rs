//! Restore roadlayercache's JSON object columns and retained layer state in encoded order.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use super::pyobj::unpack;

fn restore<'py>(v: Bound<'py, PyAny>, array: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if !v.is_exact_instance_of::<PyList>() && !v.is_exact_instance_of::<PyDict>() { return Ok(v); }
    // The native stack also needs the interpreter's recursion guard for nested cache records.
    if unsafe { pyo3::ffi::Py_EnterRecursiveCall(c" while restoring a road cache object".as_ptr()) } != 0 {
        return Err(PyErr::fetch(v.py()));
    }
    struct Recursion;
    impl Drop for Recursion {
        fn drop(&mut self) { unsafe { pyo3::ffi::Py_LeaveRecursiveCall() } }
    }
    let _guard = Recursion;
    let py = v.py();
    if let Ok(rows) = v.cast_exact::<PyList>() {
        let out = PyList::empty(py);
        for item in rows.iter() { out.append(restore(item, array)?)?; }
        return Ok(out.into_any());
    }
    let Ok(dict) = v.cast_exact::<PyDict>() else { return Ok(v); };
    if dict.len() == 1 {
        if let Some(rows) = dict.get_item("\0t")? {
            let items = rows.try_iter()?.map(|x| restore(x?, array)).collect::<PyResult<Vec<_>>>()?;
            return Ok(PyTuple::new(py, items)?.into_any());
        }
        if let Some(rows) = dict.get_item("\0d")? {
            let out = PyDict::new(py);
            for row in rows.try_iter()? {
                let pair = unpack(&row?, 2)?;
                out.set_item(restore(pair[0].clone(), array)?, restore(pair[1].clone(), array)?)?;
            }
            return Ok(out.into_any());
        }
        for (mark, scalar) in [("\0a", false), ("\0s", true)] {
            if let Some(spec) = dict.get_item(mark)? { return array.call1((spec, scalar)); }
        }
    }
    let out = PyDict::new(py);
    for (k,x) in dict.iter() { out.set_item(k, restore(x, array)?)?; }
    Ok(out.into_any())
}

/// Fill the already sized NumPy object column (or the layer's state dict).
/// Inputs are JSON values produced by encode and read with the host JSON decoder.
#[pyfunction]
pub fn road_cache_items<'py>(target: &Bound<'py, PyAny>, keys: &Bound<'py, PyAny>,
                            values: &Bound<'py, PyAny>, array: &Bound<'py, PyAny>) -> PyResult<()> {
    for (key, value) in keys.try_iter()?.zip(values.try_iter()?) {
        target.set_item(key?, restore(value?, array)?)?;
    }
    Ok(())
}
