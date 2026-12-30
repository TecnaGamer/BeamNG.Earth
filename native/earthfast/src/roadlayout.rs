//! Retained size of the source layouts rampmerges and mergesigns reuse. The
//! cache itself stays in Python: building a layout can wait for a download.
mod core;

use numpy::PyUntypedArray;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};

type Obj<'py> = Bound<'py, PyAny>;

fn children<'py>(v: &Obj<'py>, out: &mut Vec<Obj<'py>>) -> PyResult<()> {
    if v.is_none()
        || v.is_exact_instance_of::<PyString>()
        || v.is_exact_instance_of::<PyFloat>()
        || v.is_exact_instance_of::<PyInt>()
        || v.is_exact_instance_of::<PyBool>()
    {
        return Ok(());
    }
    if v.cast::<PyUntypedArray>().is_ok() {
        // A small view can pin an entire decoded cell.
        let base = v.getattr(intern!(v.py(), "base"))?;
        if !base.is_none() {
            out.push(base);
        }
    } else if let Ok(d) = v.cast::<PyDict>() {
        if v.is_exact_instance_of::<PyDict>() {
            for (k, item) in d.iter() {
                out.push(k);
                out.push(item);
            }
        } else {
            for pair in d.call_method0("items")?.try_iter()? {
                let (k, item) = pair?.extract::<(Obj<'_>, Obj<'_>)>()?;
                out.push(k);
                out.push(item);
            }
        }
    } else if v.is_exact_instance_of::<PyList>() {
        out.extend(v.cast::<PyList>()?.iter());
    } else if v.is_exact_instance_of::<PyTuple>() {
        out.extend(v.cast::<PyTuple>()?.iter());
    } else if v.cast::<PyList>().is_ok()
        || v.cast::<PyTuple>().is_ok()
        || v.cast::<PySet>().is_ok()
        || v.cast::<PyFrozenSet>().is_ok()
    {
        for item in v.try_iter()? {
            out.push(item?);
        }
    } else if let Some(attrs) = v.getattr_opt(intern!(v.py(), "__dict__"))? {
        out.push(attrs);
    }
    Ok(())
}

/// Recursive retained bytes, including shared NumPy storage.
#[pyfunction(signature = (value, seen=None))]
fn road_layout_size<'py>(value: Obj<'py>, seen: Option<&Obj<'py>>) -> PyResult<u128> {
    let sizeof = value.py().import("sys")?.getattr("getsizeof")?;
    core::retained(
        value,
        |v| v.as_ptr() as usize,
        |v, pending| {
            if let Some(seen) = seen {
                let id = v.as_ptr() as usize;
                if seen.contains(id)? {
                    return Ok(0);
                }
                seen.call_method1("add", (id,))?;
            }
            let n = sizeof.call1((v,))?.extract()?;
            children(v, pending)?;
            Ok(n)
        },
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_LAYOUT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_layout_size, m)?)
}
