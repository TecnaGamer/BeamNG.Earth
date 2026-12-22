//! Temporary adapter from the installer dictionary to the shared typed writer.
mod core;
use pyo3::{prelude::*, types::PyDict};
use std::path::PathBuf;

#[pyfunction]
fn texture_stamp(py: Python<'_>, path: PathBuf, records: &Bound<'_, PyDict>) -> PyResult<()> {
    let mut items = Vec::with_capacity(records.len());
    for (name, e) in records.iter() {
        items.push(core::Entry {
            name: name.extract()?,
            key: e.get_item("key")?.extract()?,
            size: e.get_item("size")?.extract()?,
            digest: e.get_item("sha256")?.extract()?,
        });
    }
    py.detach(move || core::publish(&path, items))?;
    Ok(())
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TEXTURE_STAMP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(texture_stamp, m)?)?;
    Ok(())
}
