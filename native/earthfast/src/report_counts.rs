//! Process snapshots are indexed by (pid, instance). Keep the last raw
//! values, even malformed detail counts, for the next interval. The Python
//! caller owns reading and unlinking worker files.
mod core;

use core::FIELDS;
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    prelude::*,
    types::{PyDict, PyInt, PyString},
};
use std::cmp::Ordering;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

fn integer<'py>(v: Value<'py>) -> PyResult<Value<'py>> {
    if v.is_exact_instance_of::<PyInt>() {
        Ok(v)
    } else {
        v.py().get_type::<PyInt>().call1((v,))
    }
}

// int() also accepts strings, floats and bools. Preserve arbitrary-width
// integer arithmetic on out-of-range counters without truncating the value.
fn gain<'py>(
    now: Option<Value<'py>>,
    last: Option<Value<'py>>,
    zero: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if now.is_none() && last.is_none() {
        return Ok(None);
    }
    let now = now.map(integer).transpose()?;
    let last = last.map(integer).transpose()?;
    let now = now.as_ref().unwrap_or(zero);
    let last = last.as_ref().unwrap_or(zero);
    if now.is(last) {
        return Ok(None);
    }
    if let (Ok(a), Ok(b)) = (now.extract::<i64>(), last.extract::<i64>()) {
        let delta = core::gain(a, b);
        return if delta == 0 {
            Ok(None)
        } else {
            Ok(Some(delta.into_pyobject(now.py())?.into_any()))
        };
    }
    if now.gt(last)? {
        Ok(Some(now.sub(last)?))
    } else {
        Ok(None)
    }
}

fn add(row: &Dict, key: &Value, delta: &Value) -> PyResult<()> {
    match row.get_item(key)? {
        Some(n) => row.set_item(key, n.add(delta)?),
        None => row.set_item(key, delta),
    }
}

fn snapshot<'py>(hosts: &Dict<'py>) -> PyResult<Dict<'py>> {
    let copy = PyDict::new(hosts.py());
    for (host, row) in hosts.iter() {
        copy.set_item(host, row.cast::<PyDict>()?.copy()?)?;
    }
    Ok(copy)
}

fn row<'py>(table: &Dict<'py>, key: &Value<'py>, empty: &Dict<'py>) -> PyResult<Dict<'py>> {
    match table.get_item(key)? {
        Some(v) => Ok(v.cast_into::<PyDict>()?),
        None => Ok(empty.clone()),
    }
}

#[pyfunction]
fn report_deltas<'py>(
    py: Python<'py>,
    totals: &Dict<'py>,
    seen: &Dict<'py>,
    carry: &Dict<'py>,
    carry_dem: &Dict<'py>,
) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let hosts_out = snapshot(carry)?;
    let dem = carry_dem.copy()?;
    let empty = PyDict::new(py);
    let zero = 0_i64.into_pyobject(py)?.into_any();
    let blank = PyDict::new(py);
    let fields = FIELDS.map(|(key, name)| (PyString::new(py, key), PyString::new(py, name)));
    for (key, _) in &fields {
        blank.set_item(key, &zero)?;
    }
    for (instance, pair) in totals.iter() {
        let (hosts, detail) = pair.extract::<(Value, Value)>()?;
        if !hosts.is_instance_of::<PyDict>() {
            hosts.getattr("items")?;
        }
        let hosts = hosts.cast_into::<PyDict>()?;
        let (prev, prev_d) = match seen.get_item(&instance)? {
            Some(v) => v.extract::<(Dict, Dict)>()?,
            None => (empty.clone(), empty.clone()),
        };
        for (host, raw) in hosts.iter() {
            // Ask for get on an invalid worker row to preserve the original
            // AttributeError instead of silently treating it as a missing host.
            if !raw.is_instance_of::<PyDict>() {
                raw.getattr("get")?;
            }
            let now = raw.cast_into::<PyDict>()?;
            let before = row(&prev, &host, &empty)?;
            let out = match hosts_out.get_item(&host)? {
                Some(v) => v.cast_into::<PyDict>()?,
                None => {
                    let v = blank.copy()?;
                    hosts_out.set_item(&host, &v)?;
                    v
                }
            };
            // Newly allocated rows already contain all output keys.
            let sparse = out.len() < FIELDS.len();
            for (key, name) in &fields {
                let n = gain(now.get_item(name)?, before.get_item(name)?, &zero)?;
                if let Some(n) = n {
                    add(&out, key.as_any(), &n)?;
                } else if sparse && !out.contains(key)? {
                    out.set_item(key, &zero)?;
                }
            }
        }
        if !detail.is_instance_of::<PyDict>() {
            detail.getattr("items")?;
        }
        let detail = detail.cast_into::<PyDict>()?;
        for (key, v) in detail.iter() {
            match gain(Some(v), prev_d.get_item(&key)?, &zero) {
                Ok(Some(n)) => add(&dem, key.str()?.as_any(), &n)?,
                Ok(None) => (),
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyTypeError>(py) =>
                {
                    ()
                }
                Err(e) => return Err(e),
            }
        }
        // Commit only completed instances. A later invalid host must not
        // cause the preceding workers to be counted a second time.
        seen.set_item(instance, (snapshot(&hosts)?, detail.copy()?))?;
    }
    let active = PyDict::new(py);
    for (host, v) in hosts_out.iter() {
        for (_, count) in v.cast::<PyDict>()?.iter() {
            if count.is_truthy()? {
                active.set_item(host, &v)?;
                break;
            }
        }
    }
    let kept = PyDict::new(py);
    for (key, n) in dem.iter() {
        if n.is_truthy()? {
            kept.set_item(key, n)?;
        }
    }
    Ok((active, kept))
}

#[pyfunction]
fn report_details<'py>(dem: Dict<'py>, limit: usize) -> PyResult<Dict<'py>> {
    if dem.len() <= limit {
        return Ok(dem);
    }
    let py = dem.py();
    // The normal bounded case needs no Python comparisons or arithmetic.
    // A worker JSON key can contain unpaired surrogates, and counts can
    // exceed u64. Keep Python's lossless representations in those cases.
    let native: Option<Vec<_>> = dem
        .iter()
        .map(|(key, n)| Some((key.extract::<String>().ok()?, n.extract::<u64>().ok()?)))
        .collect();
    if let Some(mut rows) = native {
        let (keep, tail) = core::rank(&mut rows, limit);
        let out = PyDict::new(py);
        for (key, n) in &rows[..keep] {
            out.set_item(key, n)?;
        }
        add(
            &out,
            "other".into_pyobject(py)?.as_any(),
            tail.into_pyobject(py)?.as_any(),
        )?;
        return Ok(out);
    }

    let mut rows: Vec<_> = dem.iter().collect();
    let mut error = None;
    let keep = core::partition(&mut rows, limit, |a, b| {
        let order = b.1.compare(&a.1).and_then(|o| {
            if o == Ordering::Equal {
                a.0.compare(&b.0)
            } else {
                Ok(o)
            }
        });
        order.unwrap_or_else(|e| {
            error = Some(e);
            Ordering::Equal
        })
    });
    if let Some(e) = error {
        return Err(e);
    }
    let out = PyDict::new(py);
    for (key, n) in &rows[..keep] {
        out.set_item(key, n)?;
    }
    let other = "other".into_pyobject(py)?.into_any();
    for (_, n) in &rows[keep..] {
        add(&out, &other, n)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("REPORT_COUNTS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(report_deltas, m)?)?;
    m.add_function(wrap_pyfunction!(report_details, m)?)?;
    Ok(())
}
