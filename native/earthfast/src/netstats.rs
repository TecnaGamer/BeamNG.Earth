//! Project daily and minute counters for the server's existing statistics
//! file and log. Keep the JSON codec and filesystem at the call site.
mod core;
use pyo3::{
    intern,
    prelude::*,
    types::{PyDict, PyInt, PyList, PyString, PyTuple},
};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn stats_loaded<'py>(document: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(document.py());
    if let Ok(doc) = document.cast::<PyDict>() {
        if let Some(hosts) = doc.get_item("hosts")? {
            if let Ok(rows) = hosts.cast::<PyDict>() {
                for (key, row) in rows.iter() {
                    if row.is_instance_of::<PyDict>() {
                        out.set_item(key, row)?;
                    }
                }
            }
        }
    }
    Ok(out)
}

/// Keep unknown fields on an untouched host. At activation only counters
/// survive. Breaker status and remaining budget must be derived afresh.
#[pyfunction]
fn stats_restore(day: &Dict, saved: &Dict) -> PyResult<()> {
    for (key, v) in saved.iter() {
        if day.contains(&key)? {
            day.set_item(key, v)?;
        }
    }
    Ok(())
}

/// Called with the Fetcher lock. Copy the host references and readings before
/// looking at any breaker, which takes a different lock.
#[pyfunction]
fn stats_rows<'py>(
    py: Python<'py>,
    hosts: &Dict<'py>,
    loaded: &Dict<'py>,
) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let out = PyDict::new(py);
    for (name, v) in loaded.iter() {
        if !hosts.contains(&name)? {
            out.set_item(name, v.cast::<PyDict>()?.copy()?)?;
        }
    }
    for (name, h) in hosts.iter() {
        out.set_item(
            name,
            h.getattr(intern!(py, "day"))?.cast::<PyDict>()?.copy()?,
        )?;
    }
    Ok((hosts.copy()?, out))
}

fn remaining<'py>(limit: &Value<'py>, used: &Value<'py>) -> PyResult<Value<'py>> {
    let py = limit.py();
    if limit.is_exact_instance_of::<PyInt>() && used.is_exact_instance_of::<PyInt>() {
        if let (Ok(l), Ok(n)) = (limit.extract::<i64>(), used.extract::<i64>()) {
            return Ok(core::remaining(l, n).into_pyobject(py)?.into_any());
        }
    }
    // Existing files may contain arbitrary precision Python integers.
    let delta = limit.sub(used)?;
    if delta.gt(0)? {
        Ok(delta)
    } else {
        Ok(0_i64.into_pyobject(py)?.into_any())
    }
}

/// Called outside the Fetcher lock on the private rows returned above.
#[pyfunction]
fn stats_finish(py: Python<'_>, hosts: &Dict, rows: &Dict) -> PyResult<()> {
    for (name, h) in hosts.iter() {
        let limit = h
            .getattr(intern!(py, "policy"))?
            .getattr(intern!(py, "daily_budget"))?;
        let row = rows.as_any().get_item(name)?;
        let left = if limit.is_none() {
            limit
        } else {
            remaining(&limit, &row.get_item(intern!(py, "requests"))?)?
        };
        row.set_item(intern!(py, "budget_left"), left)?;
        row.set_item(
            intern!(py, "breaker"),
            h.getattr(intern!(py, "breaker"))?
                .getattr(intern!(py, "state"))?,
        )?;
    }
    Ok(())
}

fn text(v: &Value) -> PyResult<String> {
    v.str()?.extract()
}

#[pyfunction]
fn stats_minute<'py>(
    py: Python<'py>,
    hosts: &Dict<'py>,
    counters: &Bound<'py, PyTuple>,
    reset: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let names = hosts.keys();
    names.sort()?;
    let parts = PyList::empty(py);
    let reset = reset.is_truthy()?;
    let zeros = PyDict::new(py);
    if reset {
        for k in counters.iter() {
            zeros.set_item(k, 0_i64)?;
        }
    }
    for name in names.iter() {
        let host = hosts.as_any().get_item(&name)?;
        let minute = host.getattr(intern!(py, "minute"))?;
        let mut active = false;
        for (_, v) in minute.cast::<PyDict>()?.iter() {
            if v.is_truthy()? {
                active = true;
                break;
            }
        }
        if active {
            let mut details = Vec::new();
            for key in core::DETAIL {
                let v = minute.get_item(key)?;
                if v.is_truthy()? {
                    details.push((key, text(&v)?));
                }
            }
            let requests = intern!(py, "requests");
            let suffix = core::minute(
                &text(&minute.get_item(requests)?)?,
                minute.get_item(intern!(py, "bytes"))?.extract()?,
                &text(&host.getattr(intern!(py, "day"))?.get_item(requests)?)?,
                details,
            );
            parts.append(name.add(suffix)?)?;
        }
        if reset {
            host.setattr(intern!(py, "minute"), zeros.copy()?)?;
        }
    }
    Ok(parts)
}

#[pyfunction]
fn stats_line<'py>(
    py: Python<'py>,
    parts: &Bound<'py, PyList>,
    down: &Value<'py>,
    offline: &Value<'py>,
) -> PyResult<Bound<'py, PyString>> {
    if down.is_truthy()? {
        let names = PyString::new(py, ", ").call_method1(intern!(py, "join"), (down,))?;
        parts.append(PyString::new(py, "circuit open: ").add(names)?)?;
    }
    if offline.is_truthy()? {
        parts.append("offline")?;
    }
    Ok(PyString::new(py, "; ")
        .call_method1(intern!(py, "join"), (parts,))?
        .cast_into::<PyString>()?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("NET_STATS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(stats_loaded, m)?)?;
    m.add_function(wrap_pyfunction!(stats_restore, m)?)?;
    m.add_function(wrap_pyfunction!(stats_rows, m)?)?;
    m.add_function(wrap_pyfunction!(stats_finish, m)?)?;
    m.add_function(wrap_pyfunction!(stats_minute, m)?)?;
    m.add_function(wrap_pyfunction!(stats_line, m)?)?;
    Ok(())
}
