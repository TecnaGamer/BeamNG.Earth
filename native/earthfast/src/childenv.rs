//! Launcher adapter. Values may contain arbitrary platform strings.
//! Keep them opaque, including the original Python objects on copies.
use earth_launcher::childenv as core;
use pyo3::{
    prelude::*,
    types::{PyBytes, PyDict, PyString},
};

fn bytes(key: &Bound<'_, PyAny>) -> PyResult<Vec<u8>> {
    // Keys from os.environ can include undecodable bytes on Unix.
    if let Ok(text) = key.extract::<&str>() {
        return Ok(text.as_bytes().to_owned());
    }
    key.call_method1("encode", ("utf-8", "surrogatepass"))?
        .extract()
}
fn string<'py>(py: Python<'py>, value: &[u8]) -> PyResult<Bound<'py, PyAny>> {
    match std::str::from_utf8(value) {
        Ok(s) => Ok(PyString::new(py, s).into_any()),
        Err(_) => PyBytes::new(py, value).call_method1("decode", ("utf-8", "surrogatepass")),
    }
}

#[pyfunction]
pub(crate) fn child_canonical<'py>(
    py: Python<'py>,
    mapping: &Bound<'py, PyAny>,
    win: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    if !win {
        out.call_method1("update", (mapping,))?;
        return Ok(out);
    }
    let mut items = Vec::new();
    for pair in mapping.call_method0("items")?.try_iter()? {
        let pair = pair?;
        items.push((bytes(&pair.get_item(0)?)?, pair.get_item(1)?));
    }
    for (k, v) in core::canonical(items) {
        out.set_item(string(py, &k)?, v)?;
    }
    Ok(out)
}

fn remove(env: &Bound<'_, PyDict>, matches: impl Fn(&[u8]) -> bool) -> PyResult<()> {
    let mut discard = Vec::new();
    for (k, _) in env.iter() {
        if matches(&bytes(&k)?) {
            discard.push(k);
        }
    }
    for key in discard {
        env.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn child_put<'py>(
    env: &Bound<'py, PyDict>,
    key: &Bound<'py, PyAny>,
    value: &Bound<'py, PyAny>,
    win: bool,
) -> PyResult<Bound<'py, PyDict>> {
    if win {
        let name = bytes(key)?.to_ascii_uppercase();
        remove(env, |k| k.eq_ignore_ascii_case(&name))?;
        env.set_item(string(env.py(), &name)?, value)?;
    } else {
        env.set_item(key, value)?;
    }
    Ok(env.clone())
}

#[pyfunction]
fn child_overlay<'py>(
    env: &Bound<'py, PyDict>,
    text: &Bound<'py, PyAny>,
    win: bool,
) -> PyResult<Bound<'py, PyDict>> {
    if !text.is_truthy()? {
        return Ok(env.clone());
    }
    let py = env.py();
    let mut entries = Vec::new();
    // Use this runtime's Unicode whitespace definition, including U+001C..U+001F.
    for item in text.call_method0("split")?.try_iter()? {
        if let Some((k, v)) = core::assignment(&bytes(&item?)?) {
            entries.push((k.to_vec(), v.to_vec()));
        }
    }
    if win && !entries.is_empty() {
        entries = core::canonical(entries);
        let names: std::collections::HashSet<_> = entries.iter().map(|e| e.0.as_slice()).collect();
        remove(env, |key| {
            names.contains(key.to_ascii_uppercase().as_slice())
        })?;
    }
    for (key, value) in entries {
        env.set_item(string(py, &key)?, string(py, &value)?)?;
    }
    Ok(env.clone())
}

#[pyfunction]
pub(crate) fn child_drop_worker_only<'py>(
    env: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    remove(env, core::worker_only)?;
    Ok(env.clone())
}

/// Apply the shared rules to a new dict. Keep the original value objects,
/// including surrogate-escaped path bytes, and the insertion order of keys.
#[pyfunction]
fn child_external<'py>(
    env: &Bound<'py, PyAny>,
    program: &str,
    packaged: bool,
    windows: bool,
) -> PyResult<Bound<'py, PyDict>> {
    use core::Program;
    let target = match program {
        "game" => Program::GameOrTool,
        "audio" => Program::Audio { windows },
        "browser" => Program::Browser,
        _ => {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "unknown child program",
            ))
        }
    };
    let out = if let Ok(dict) = env.cast_exact::<PyDict>() {
        dict.copy()?
    } else {
        let copied = PyDict::new(env.py());
        copied.call_method1("update", (env,))?;
        copied
    };
    if target.exclude_workers() {
        remove(&out, core::worker_only)?;
    }
    let original = match target {
        Program::GameOrTool if packaged => out.get_item(core::SAVED_PATH)?.filter(|v| !v.is_none()),
        // The synth treats an empty saved path as unset, unlike the game.
        Program::Audio { windows: false } if packaged => match out.get_item(core::SAVED_PATH)? {
            Some(v) if v.is_truthy()? => Some(v),
            _ => None,
        },
        _ => None,
    };
    for (name, value) in target.changes(packaged, original) {
        if let Some(value) = value {
            out.set_item(name, value)?;
        } else if out.contains(name)? {
            out.del_item(name)?;
        }
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CHILD_ENV_ABI", 1)?;
    m.add("EXTERNAL_ENV_ABI", 1)?;
    m.add_function(wrap_pyfunction!(child_external, m)?)?;
    m.add(
        "CHILD_WORKER_ONLY",
        pyo3::types::PyTuple::new(m.py(), core::WORKER_ONLY.iter().copied())?,
    )?;
    m.add_function(wrap_pyfunction!(child_canonical, m)?)?;
    m.add_function(wrap_pyfunction!(child_put, m)?)?;
    m.add_function(wrap_pyfunction!(child_overlay, m)?)?;
    m.add_function(wrap_pyfunction!(child_drop_worker_only, m)?)?;
    Ok(())
}
