//! Key adapters for terraincache.py and terrainprefill.py.
mod core;
use pyo3::prelude::*;

#[pyfunction]
fn terrain_xxh64(data: &[u8], seed: u64) -> u64 {
    core::hash(data, seed)
}

#[pyfunction]
fn terrain_pack_key(paths: Vec<String>) -> String {
    core::key(&paths.iter().map(String::as_str).collect::<Vec<_>>())
}

#[pyfunction]
fn terrain_base_key(base: &str, ao: &str) -> String {
    core::key(&[base, base, base, ao])
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_KEY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_xxh64, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_pack_key, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_base_key, m)?)?;
    Ok(())
}
