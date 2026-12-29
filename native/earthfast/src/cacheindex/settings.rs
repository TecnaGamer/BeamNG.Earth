//! Cache size limit, snapshots and wire status. The status read stays lock-free.
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn ci_cap_bytes<'py>(ctx: &Obj<'py>, gb: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let gb = py.get_type::<PyFloat>().call1((gb,))?;
    let value = gb.extract::<f64>()?;
    let max = ctx.getattr("MAX_CAP_GB")?;
    if !(0.0..=max.extract::<f64>()?).contains(&value) {
        let msg = intern!(
            py,
            "cache cap {!r} GB: a number from 0 to {:g} (0 = unlimited)"
        )
        .call_method1("format", (&gb, &max))?;
        return Err(PyValueError::new_err(msg.extract::<String>()?));
    }
    // Match Python's ties-to-even convention and return an integer for the wire.
    gb.mul(ctx.getattr("GB")?)?.call_method0("__round__")
}

#[pyfunction]
fn ci_cap<'py>(cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    cache.getattr(intern!(cache.py(), "_cap"))
}

#[pyfunction]
fn ci_set_cap<'py>(ctx: &Obj<'py>, cache: &Obj<'py>, gb: &Obj<'py>) -> PyResult<bool> {
    let py = cache.py();
    let bytes = ctx.call_method1("cap_bytes", (gb,))?;
    let lock = cache.getattr("_lock")?;
    lock.call_method0("__enter__")?;
    let change = (|| -> PyResult<bool> {
        if bytes.eq(cache.getattr("_cap")?)? {
            return Ok(false);
        }
        cache.setattr("_cap", bytes)?;
        cache.setattr("_dirty", true)?;
        Ok(true)
    })();
    if let Err(e) = &change {
        lock.call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))?;
    } else {
        lock.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
    }
    if !change? {
        return Ok(false);
    }
    cache.setattr("_last_save", -1e18)?;
    cache.getattr("_wake")?.call_method0("set")?;
    Ok(true)
}

#[pyfunction]
fn ci_sizes<'py>(cache: &Obj<'py>, keys: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = cache.py();
    let list = PyList::empty(py);
    if keys.is_none() {
        let entries = cache.getattr(intern!(py, "_entries"))?;
        if let Ok(dict) = entries.cast_exact::<PyDict>() {
            // Normal records are exact two-element lists. Iterate an items view
            // instead if records are supplied by a custom mapping.
            for (key, entry) in dict.iter() {
                let size = entry.get_item(0)?;
                if !size.is_none() {
                    list.append((key, entry.get_item(0)?))?
                }
            }
        } else {
            for item in entries.call_method0("items")?.try_iter()? {
                let item = item?;
                let key = item.get_item(0)?;
                let entry = item.get_item(1)?;
                if !entry.get_item(0)?.is_none() {
                    list.append((key, entry.get_item(0)?))?
                }
            }
        }
    } else {
        for key in keys.try_iter()? {
            let key = key?;
            let entry = cache
                .getattr(intern!(py, "_entries"))?
                .call_method1(intern!(py, "get"), (&key,))?;
            if !entry.is_none() && !entry.get_item(0)?.is_none() {
                list.append((key, entry.get_item(0)?))?
            }
        }
    }
    Ok(list)
}

#[pyfunction]
fn ci_usage<'py>(cache: &Obj<'py>) -> PyResult<(Obj<'py>, usize)> {
    let py = cache.py();
    Ok((
        cache.getattr(intern!(py, "_used"))?,
        cache.getattr(intern!(py, "_entries"))?.len()?,
    ))
}

#[pyfunction]
fn ci_message<'py>(
    ctx: &Obj<'py>,
    cache: &Obj<'py>,
    cleared: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = cache.py();
    let value = cache.call_method0(intern!(py, "usage"))?;
    let (used, files) = value.extract::<(Obj<'py>, Obj<'py>)>()?;
    let m = PyDict::new(py);
    let int = py.get_type::<PyInt>();
    m.set_item("type", "cache")?;
    m.set_item("v", ctx.getattr("MSG_VERSION")?)?;
    m.set_item("usedBytes", int.call1((used,))?)?;
    m.set_item("capBytes", int.call1((cache.getattr("_cap")?,))?)?;
    m.set_item("files", files)?;
    m.set_item("ready", cache.getattr("ready")?)?;
    m.set_item("managed", cache.getattr("managed")?)?;
    if !cleared.is_none() {
        m.set_item("clearedBytes", int.call1((cleared,))?)?;
    }
    if !cache.getattr("pinned_bytes")?.is_none() {
        m.set_item("pinnedBytes", int.call1((cache.getattr("pinned_bytes")?,))?)?;
    }
    Ok(m)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ci_cap_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(ci_cap, m)?)?;
    m.add_function(wrap_pyfunction!(ci_set_cap, m)?)?;
    m.add_function(wrap_pyfunction!(ci_sizes, m)?)?;
    m.add_function(wrap_pyfunction!(ci_usage, m)?)?;
    m.add_function(wrap_pyfunction!(ci_message, m)?)?;
    Ok(())
}
