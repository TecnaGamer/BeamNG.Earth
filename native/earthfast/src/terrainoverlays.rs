mod core;
use pyo3::{
    prelude::*,
    types::{PyList, PySet, PyString},
};
use std::{collections::HashSet, path::PathBuf};

#[pyfunction]
fn terrain_overlays(
    py: Python<'_>,
    mods: PathBuf,
    off: HashSet<String>,
    listing: &Bound<'_, PyAny>,
    warn: &Bound<'_, PyAny>,
) -> PyResult<(HashSet<String>, bool)> {
    let mut snapshot = py.detach(|| core::Snapshot::scan(&mods, &off));
    let mut unknown = !snapshot.errors.is_empty();
    for (path, e) in snapshot.errors {
        warn.call1(("terrain prefill: mods folder %s: %s", path, e.to_string()))?;
    }
    for path in snapshot.archives {
        let entries = listing.call1((path,))?;
        if entries.is_none() {
            unknown = true;
            continue;
        }
        let mut archive = core::Archive::default();
        for item in entries.cast::<PyList>()?.iter() {
            if !archive.visit(item.cast::<PyString>()?.to_str()?) {
                break;
            }
        }
        archive.finish(&mut snapshot.found);
    }
    Ok((snapshot.found, unknown))
}

#[pyfunction]
fn terrain_overridden(
    user: PathBuf,
    vfs: &str,
    found: &Bound<'_, PySet>,
    unknown: bool,
) -> PyResult<bool> {
    core::replacement(&user, vfs, unknown, |key| found.contains(key))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_OVERLAYS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_overlays, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_overridden, m)?)?;
    Ok(())
}
