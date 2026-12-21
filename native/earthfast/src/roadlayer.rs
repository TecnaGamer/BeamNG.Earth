//! Road layer cache. All column and metadata iteration follows the input
//! mapping order. NumPy owns dtype descriptions and the loaded buffers.
mod core;
use crate::roadnet::{cachecols::road_cache_items, pyobj::unpack};
use core::{FEATURES, RULES};
use numpy::{PyArrayDescrMethods, PyUntypedArray, PyUntypedArrayMethods};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PyTuple},
};

fn unkept(error: &Bound<'_, PyAny>, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(error.call1((message,))?))
}

fn sparse<'py>(
    values: &Bound<'py, PyAny>,
    encode: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = values.py();
    let rows = values.call_method0("tolist")?.cast_into::<PyList>()?;
    let at = PyList::empty(py);
    let data = PyList::empty(py);
    for (i, x) in rows.iter().enumerate() {
        if !x.is_none() {
            at.append(i)?;
            data.append(encode.call1((x,))?)?;
        }
    }
    let out = PyDict::new(py);
    out.set_item("n", rows.len())?;
    out.set_item("at", at)?;
    out.set_item("v", data)?;
    Ok(out)
}

#[pyfunction]
fn road_layer_encode<'py>(
    f: &Bound<'py, PyAny>,
    known: &Bound<'py, PyAny>,
    state_names: &Bound<'py, PyTuple>,
    encode: &Bound<'py, PyAny>,
    error: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyDict>, Bound<'py, PyDict>)> {
    let py = f.py();
    let fields = f.getattr("__dict__")?.cast_into::<PyDict>()?;
    let mut extra = Vec::<String>::new();
    for name in fields.keys().iter() {
        if !known.contains(&name)? {
            extra.push(name.extract()?);
        }
    }
    if !extra.is_empty() {
        extra.sort();
        return Err(unkept(error, &format!("state {}", extra.join(",")))?);
    }
    let arrays = PyDict::new(py);
    let objects = PyDict::new(py);
    for name in FEATURES {
        let v = f.getattr(name)?;
        if v.is_none() {
            continue;
        }
        if !v.is_instance_of::<PyUntypedArray>() {
            return Err(unkept(error, name)?);
        }
        arrays.set_item(format!("f.{name}"), v)?;
    }
    let attrs = f.getattr("attrs")?.cast_into::<PyDict>()?;
    for (key, v) in attrs.iter() {
        let name: String = key.extract()?;
        let Ok(array) = v.cast::<PyUntypedArray>() else {
            return Err(unkept(error, &format!("attr {name}"))?);
        };
        if array.dtype().has_object() {
            if array.ndim() != 1 {
                return Err(unkept(error, &format!("attr {name}"))?);
            }
            objects.set_item(&key, sparse(&v, encode)?)?;
        } else {
            arrays.set_item(format!("a.{name}"), v)?;
        }
    }
    let rules = f.getattr("rules")?.cast_into::<PyDict>()?;
    for (key, rule) in rules.iter() {
        let name: String = key.extract()?;
        for col in RULES {
            let v = rule.getattr(col)?;
            if !v
                .cast::<PyUntypedArray>()
                .is_ok_and(|a| !a.dtype().has_object())
            {
                return Err(unkept(error, &format!("rule {name}.{col}"))?);
            }
            arrays.set_item(format!("r.{name}.{col}"), v)?;
        }
    }
    let state = PyDict::new(py);
    for key in state_names.iter() {
        if let Some(v) = fields.get_item(&key)? {
            state.set_item(key, encode.call1((v,))?)?;
        }
    }
    let meta = PyDict::new(py);
    meta.set_item("layer", f.getattr("layer")?)?;
    meta.set_item("attrs", attrs.keys())?;
    meta.set_item("rules", rules.keys())?;
    meta.set_item("objs", objects)?;
    meta.set_item("state", state)?;
    Ok((arrays, meta))
}

#[pyfunction]
fn road_layer_decode<'py>(
    arrays: &Bound<'py, PyDict>,
    meta: &Bound<'py, PyAny>,
    features: &Bound<'py, PyAny>,
    rule: &Bound<'py, PyAny>,
    array_value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = meta.py();
    let np = py.import("numpy")?;
    let copy = np.getattr("array")?;
    let own = |name: &str| -> PyResult<Bound<'py, PyAny>> {
        match arrays.get_item(name)? {
            Some(a) if !a.is_none() => copy.call1((a,)),
            _ => Ok(py.None().into_bound(py)),
        }
    };
    let mut args = vec![meta.get_item("layer")?];
    for name in FEATURES {
        args.push(own(&format!("f.{name}"))?);
    }
    let f = features.call1(PyTuple::new(py, args)?)?;
    let objects = meta.get_item("objs")?.cast_into::<PyDict>()?;
    let attrs = f.getattr("attrs")?;
    for key in meta.get_item("attrs")?.try_iter()? {
        let key = key?;
        let column = if let Some(o) = objects.get_item(&key)? {
            let n = py
                .get_type::<pyo3::types::PyInt>()
                .call1((o.get_item("n")?,))?;
            let col = np.call_method1("full", (n, py.None(), "object"))?;
            road_cache_items(&col, &o.get_item("at")?, &o.get_item("v")?, array_value)?;
            col
        } else {
            own(&format!("a.{}", key.extract::<String>()?))?
        };
        attrs.set_item(key, column)?;
    }
    let rules = f.getattr("rules")?;
    for key in meta.get_item("rules")?.try_iter()? {
        let key = key?;
        let name: String = key.extract()?;
        let cols = RULES
            .map(|col| own(&format!("r.{name}.{col}")))
            .into_iter()
            .collect::<PyResult<Vec<_>>>()?;
        rules.set_item(key, rule.call1(PyTuple::new(py, cols)?)?)?;
    }
    let state = meta.get_item("state")?.cast_into::<PyDict>()?;
    road_cache_items(
        &f.getattr("__dict__")?,
        &state.keys(),
        &state.values(),
        array_value,
    )?;
    Ok(f)
}

#[pyfunction]
fn road_layer_blob<'py>(
    arrays: &Bound<'py, PyDict>,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyAny>)> {
    let py = arrays.py();
    let np = py.import("numpy")?;
    let descr = np
        .getattr("lib")?
        .getattr("format")?
        .getattr("dtype_to_descr")?;
    let table = PyList::empty(py);
    let buffers = PyList::empty(py);
    let mut offset = 0usize;
    for (name, v) in arrays.iter() {
        let mut a = v.cast_into::<PyUntypedArray>()?;
        if !a.is_c_contiguous() {
            a = np
                .call_method1("ascontiguousarray", (a,))?
                .cast_into::<PyUntypedArray>()?;
        }
        let row = PyList::empty(py);
        row.append(name)?;
        row.append(descr.call1((a.dtype(),))?)?;
        row.append(PyList::new(py, a.shape().to_vec())?)?;
        row.append(offset)?;
        table.append(row)?;
        let bytes = a.getattr("nbytes")?.extract::<usize>()?;
        offset = offset
            .checked_add(bytes)
            .ok_or_else(|| PyValueError::new_err("road layer too large"))?;
        buffers.append(a)?;
    }
    // bytes.join consumes each C-contiguous buffer directly. One immutable
    // snapshot leaves this call, even when the writer runs on another thread.
    let raw = PyBytes::new(py, b"").call_method1("join", (buffers,))?;
    Ok((table, raw))
}

#[pyfunction]
fn road_layer_unblob<'py>(
    table: &Bound<'py, PyAny>,
    raw: &Bound<'py, PyAny>,
    dtype: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = table.py();
    let frombuffer = py.import("numpy")?.getattr("frombuffer")?;
    let out = PyDict::new(py);
    let len = raw.len()?;
    for row in table.try_iter()? {
        let entry = unpack(&row?, 4)?;
        let dt = dtype.call1((&entry[1],))?;
        let shape: Vec<usize> = entry[2].extract()?;
        let offset = entry[3].extract::<usize>()?;
        let size = dt.getattr("itemsize")?.extract::<usize>()?;
        let n = core::count(&shape, size, offset, len)
            .ok_or_else(|| PyValueError::new_err(format!("{} past the end", entry[0])))?;
        let a = frombuffer
            .call1((raw, dt, n, offset))?
            .call_method1("reshape", (&entry[2],))?;
        out.set_item(&entry[0], a)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_LAYER_IO_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_layer_encode, m)?)?;
    m.add_function(wrap_pyfunction!(road_layer_decode, m)?)?;
    m.add_function(wrap_pyfunction!(road_layer_blob, m)?)?;
    m.add_function(wrap_pyfunction!(road_layer_unblob, m)?)?;
    Ok(())
}
