//! Source layout reuse for rampmerges and mergesigns. Keep callbacks and
//! shared Python objects visible to the GC in the caller's OrderedDict.
mod core;

use numpy::PyUntypedArray;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple,
    PyWeakrefReference,
};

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

fn locked<T>(lock: &Obj<'_>, run: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    lock.call_method0(intern!(lock.py(), "acquire"))?;
    let result = run();
    lock.call_method0(intern!(lock.py(), "release"))?;
    result
}

#[pyfunction]
fn road_layout_get<'py>(
    py: Python<'py>,
    cache: &Obj<'py>,
    frame: &Obj<'py>,
    cells: &Obj<'py>,
    variant: &Obj<'py>,
    build: &Obj<'py>,
    size_of: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let mut sources = Vec::new();
    for item in cells.try_iter()? {
        let item = item?;
        if !item.is_none() {
            sources.push(item);
        }
    }
    let lat = frame.getattr(intern!(py, "lat0"))?;
    let lon = frame.getattr(intern!(py, "lon0"))?;
    let h = frame.getattr(intern!(py, "h0"))?;
    let mut revisions = Vec::with_capacity(sources.len());
    for cell in &sources {
        let revision = match cell.getattr_opt(intern!(py, "_road_revision"))? {
            Some(r) => r,
            None => 0usize.into_pyobject(py)?.into_any(),
        };
        revisions.push((cell.as_ptr() as usize, revision));
    }
    let key = (lat, lon, h, PyTuple::new(py, revisions)?, variant).into_pyobject(py)?;
    let lock = cache.getattr(intern!(py, "lock"))?;
    let entries = cache.getattr(intern!(py, "entries"))?;
    let hit = locked(&lock, || {
        let got = entries.call_method1(intern!(py, "get"), (&key,))?;
        if got.is_none() {
            return Ok(None);
        }
        // IDs can be recycled after eviction of the source cell. Verify the
        // actual referents without ever comparing arrays by value.
        let refs = got.get_item(0)?;
        for (r, cell) in refs.cast::<PyTuple>()?.iter().zip(&sources) {
            if !r
                .cast::<PyWeakrefReference>()?
                .upgrade()
                .is_some_and(|obj| obj.is(cell))
            {
                return Ok(None);
            }
        }
        entries.call_method1(intern!(py, "move_to_end"), (&key,))?;
        got.get_item(1).map(Some)
    })?;
    if let Some(value) = hit {
        return Ok(value);
    }

    // Build and measure outside the lock: both can recurse or fail. A racing
    // miss can publish here too; replace its charge under the same lock.
    let value = build.call0()?;
    let size = size_of.call1((&value,))?;
    // Drop evicted layouts after releasing the lock. Their finalizers may
    // themselves use the cache.
    let mut retired = Vec::new();
    locked(&lock, || {
        let old = entries.call_method1("pop", (&key, py.None()))?;
        let mut bytes = cache.getattr("bytes")?;
        if !old.is_none() {
            bytes = bytes.sub(old.get_item(2)?)?;
            retired.push(old);
            cache.setattr("bytes", &bytes)?;
        }
        let max_bytes = cache.getattr("max_bytes")?;
        let max_entries = cache.getattr("max_entries")?;
        if size.le(&max_bytes)? && max_entries.gt(0)? {
            let refs = sources
                .iter()
                .map(PyWeakrefReference::new)
                .collect::<PyResult<Vec<_>>>()?;
            entries.set_item(&key, (PyTuple::new(py, refs)?, &value, &size))?;
            bytes = bytes.add(size)?;
        }
        while !entries.is_empty()? && (max_entries.lt(entries.len()?)? || bytes.gt(&max_bytes)?) {
            let oldest = entries.call_method1("popitem", (false,))?;
            bytes = bytes.sub(oldest.get_item(1)?.get_item(2)?)?;
            retired.push(oldest);
        }
        cache.setattr("bytes", bytes)
    })?;
    Ok(value)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_LAYOUT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_layout_size, m)?)?;
    m.add_function(wrap_pyfunction!(road_layout_get, m)?)
}
