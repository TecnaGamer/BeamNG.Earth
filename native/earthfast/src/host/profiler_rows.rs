//! Retire dropped telemetry before copying rows. Build each active row once,
//! keeping its timestamps private to the returned snapshot.
mod core;
use pyo3::{
    intern,
    prelude::*,
    types::{PyDict, PyList},
};

fn duration(row: &Bound<'_, PyDict>, key: &str, ms: f64) -> PyResult<()> {
    // Python max(0, ms) returns the integer zero for ties and negatives.
    if ms > 0.0 {
        row.set_item(key, ms)
    } else {
        row.set_item(key, 0)
    }
}

fn project<'py>(
    row: &Bound<'py, PyDict>,
    origin: f64,
    now: Option<f64>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = row.py();
    let out = row.copy()?;
    let submitted = row
        .get_item(intern!(py, "submitted"))?
        .map(|t| t.extract::<f64>())
        .transpose()?;
    let start = row
        .get_item(intern!(py, "start"))?
        .map(|t| t.extract::<f64>())
        .transpose()?;
    if let Some(t) = now {
        let (age, run, queue) = core::live(
            t,
            submitted.ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("submitted"))?,
            start,
        );
        duration(&out, "ageMs", age)?;
        if let Some(run) = run {
            duration(&out, "runMs", run)?
        } else {
            out.set_item(intern!(py, "runMs"), py.None())?
        }
        duration(&out, "queueMs", queue)?;
    }
    if let Some(t) = submitted {
        out.set_item(intern!(py, "submittedOffsetMs"), core::millis(t, origin))?
    }
    if let Some(t) = start {
        out.set_item(intern!(py, "startOffsetMs"), core::millis(t, origin))?
    }
    if let Some(t) = row.get_item(intern!(py, "end"))? {
        out.set_item(
            intern!(py, "endOffsetMs"),
            core::millis(t.extract()?, origin),
        )?
    }
    if let Some(t) = row.get_item(intern!(py, "doneAt"))? {
        out.set_item(
            intern!(py, "doneAtOffsetMs"),
            core::millis(t.extract()?, origin),
        )?
    }
    Ok(out)
}

#[pyfunction]
fn profiler_rows<'py>(
    active: &Bound<'py, PyDict>,
    recent: &Bound<'py, PyAny>,
    failed: &Bound<'py, PyDict>,
    limit: usize,
    now: f64,
    origin: f64,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyList>)> {
    let py = active.py();
    let root_key = intern!(py, "rootId");
    let outcome = intern!(py, "outcome");
    let done = intern!(py, "doneAt");
    for (id, value) in active.iter() {
        let row = value.cast::<PyDict>()?;
        if let Some(at) = row.get_item(done)? {
            if row
                .get_item(outcome)?
                .is_some_and(|v| v.extract::<&str>().ok() == Some("error"))
            {
                if let Some(root) = row.get_item(root_key)? {
                    if root.eq(&id)? {
                        // Dispatch OrderedDict.__setitem__ so eviction sees the new root.
                        failed.as_any().set_item(id, at)?;
                    }
                }
            }
        }
    }
    if failed.len() > limit {
        let opts = PyDict::new(py);
        opts.set_item("last", false)?;
        while failed.len() > limit {
            failed.call_method("popitem", (), Some(&opts))?;
        }
    }
    let live = PyList::empty(py);
    // Only the keys must be snapshotted: removals during iteration affect
    // later children of the same root.
    for id in active.keys().iter() {
        let value = active.as_any().get_item(&id)?;
        let row = value.cast::<PyDict>()?;
        let mut end = row
            .get_item(done)?
            .map(|v| v.extract::<f64>())
            .transpose()?;
        if end.is_none() {
            let root = row
                .get_item(root_key)?
                .unwrap_or_else(|| py.None().into_bound(py));
            if let Some(at) = failed.get_item(&root)? {
                end = Some(at.extract()?);
                row.set_item(done, at)?;
                row.set_item(outcome, "error")?;
            } else if let Some(ext) = row.get_item(intern!(py, "external"))? {
                if ext.is_truthy()? && !active.contains(root)? {
                    let t = row
                        .get_item(intern!(py, "observedAt"))?
                        .map(|v| v.extract())
                        .transpose()?
                        .unwrap_or(now);
                    if let Some(at) = core::lost(now, t) {
                        row.set_item(done, at)?;
                        row.set_item(outcome, "unknown")?;
                        end = Some(at);
                    }
                }
            }
        }
        if let Some(at) = end.filter(|&at| core::expired(now, at)) {
            row.set_item("incomplete", true)?;
            let submitted = row.as_any().get_item(intern!(py, "submitted"))?.extract()?;
            duration(row, "ageMs", core::millis(at, submitted))?;
            recent.call_method1("append", (row,))?;
            active.del_item(id)?;
        } else {
            live.append(project(row, origin, Some(now))?)?;
        }
    }
    let history = PyList::empty(py);
    for item in recent.try_iter()? {
        history.append(project(item?.cast::<PyDict>()?, origin, None)?)?;
    }
    Ok((live, history))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROFILER_ROWS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(profiler_rows, m)?)?;
    Ok(())
}
