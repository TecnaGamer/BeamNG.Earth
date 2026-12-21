//! Run the ordered terrain cache plan with the current Python decoder,
//! source resolution, pacing and atomic file writer.
mod core;
use pyo3::{
    exceptions::PyException,
    prelude::*,
    types::{PyDict, PyList, PySet, PyTuple},
};
use std::path::PathBuf;

enum Outcome {
    Fresh,
    Written,
    Skipped(String),
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn terrain_run(
    py: Python<'_>,
    out: &Bound<'_, PyDict>,
    dir: PathBuf,
    want: &Bound<'_, PyDict>,
    layers: &Bound<'_, PyDict>,
    keys: Vec<String>,
    only_wet: bool,
    src: &Bound<'_, PyAny>,
    pacer: &Bound<'_, PyAny>,
    fresh: &Bound<'_, PyAny>,
    encode: &Bound<'_, PyAny>,
    write: &Bound<'_, PyAny>,
    active: &Bound<'_, PyAny>,
    callback: &Bound<'_, PyAny>,
    warn: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let mut gate = core::Gate::default();
    gate.plan(layers.extract()?);
    let enabled = !callback.is_none() && active.is_truthy()?;
    let tell = |gate: &mut core::Gate, abort| -> PyResult<()> {
        if enabled {
            if let Some(names) = gate.ready(abort) {
                callback.call1((active, names))?;
            }
        }
        Ok(())
    };
    let written = out.as_any().get_item("written")?.cast_into::<PyList>()?;
    let skipped = out.as_any().get_item("skipped")?.cast_into::<PyList>()?;
    let mut current = 0usize;
    let process = |key: &str, pack: &Bound<'_, PyAny>| -> PyResult<Outcome> {
        // Set iteration order is visible through the source callbacks.
        let names = PySet::new(py, pack.getattr("sources")?.cast::<PyTuple>()?.iter())?;
        for path in names.iter() {
            if src.call_method1("overridden", (path,))?.is_truthy()? {
                return Ok(Outcome::Skipped(
                    "source replaced by a mod or the user folder".into(),
                ));
            }
        }
        let mut missing = false;
        let mut newest = f64::NEG_INFINITY;
        for path in names.iter() {
            let t = src.call_method1("mtime", (path,))?;
            if t.is_none() {
                missing = true;
            } else {
                newest = newest.max(t.extract()?);
            }
        }
        if missing {
            return Ok(Outcome::Skipped("source missing".into()));
        }
        let path = dir.join(format!("{key}.dds"));
        let px = pack.getattr("px")?;
        if fresh.call1((&path, &px, newest))?.is_truthy()? {
            return Ok(Outcome::Fresh);
        }
        let data = encode.call1((pack, src))?;
        if data.is_none() {
            return Ok(Outcome::Skipped(format!("source not {px} px 8-bit")));
        }
        py.detach(|| std::fs::create_dir_all(&dir))?;
        write.call1((path, data, newest))?;
        Ok(Outcome::Written)
    };
    let result = (|| -> PyResult<()> {
        tell(&mut gate, false)?;
        for key in keys {
            let wet = gate.waiting(&key);
            if only_wet && !wet {
                continue;
            }
            let pack = want.as_any().get_item(&key)?;
            if !wet {
                pacer.call_method0("hold")?;
            }
            let outcome = process(&key, &pack)?;
            match &outcome {
                Outcome::Fresh => current += 1,
                Outcome::Written => written.append(&key)?,
                Outcome::Skipped(why) => skipped.append((&key, why))?,
            }
            if wet {
                gate.complete(&key, !matches!(outcome, Outcome::Skipped(_)));
                tell(&mut gate, false)?;
            }
            if matches!(outcome, Outcome::Written) {
                pacer.call_method0("idle")?;
            }
        }
        Ok(())
    })();
    out.set_item("fresh", current)?;
    if let Err(err) = result {
        if !err.is_instance_of::<PyException>(py) {
            return Err(err);
        }
        let kwargs = PyDict::new(py);
        kwargs.set_item("exc_info", err.value(py))?;
        warn.call(("terrain prefill: %s", err.value(py)), Some(&kwargs))?;
        tell(&mut gate, true)?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PREFILL_RUN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_run, m)?)
}
