mod core;
use pyo3::{prelude::*, types::PyDict};
use std::{collections::HashMap, path::PathBuf};

#[pyfunction]
fn texture_plan<'py>(
    py: Python<'py>,
    root: PathBuf,
    entries: &Bound<'py, PyDict>,
    overrides: HashMap<String, PathBuf>,
    on_error: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut input = Vec::with_capacity(entries.len());
    let mut metadata = HashMap::with_capacity(entries.len());
    for (name, record) in entries.iter() {
        let e = record.cast::<PyDict>()?;
        let name: String = name.extract()?;
        metadata.insert(name.clone(), e.copy()?);
        input.push(core::Entry {
            name,
            source: record.get_item("source")?.extract()?,
            format: record.get_item("format")?.extract()?,
            role: record.get_item("role")?.extract()?,
            derive: e
                .get_item("derive")?
                .map(|d| d.extract())
                .transpose()?
                .unwrap_or_default(),
        });
    }
    let items = match py.detach(|| core::plan(&root, input, overrides, super::texdds::TEXDDS_ID)) {
        Ok(items) => items,
        Err(failure) => {
            let code = failure.error.raw_os_error();
            on_error.call1((code, failure.path, failure.fallback))?;
            return Err(failure.error.into());
        }
    };
    let out = PyDict::new(py);
    for item in items {
        let e = &metadata[&item.name];
        e.set_item("path", item.selected.path.as_os_str())?;
        e.set_item("key", item.selected.key)?;
        if let Some(backup) = item.fallback {
            let fallback = PyDict::new(py);
            fallback.set_item("path", backup.path.as_os_str())?;
            fallback.set_item("key", backup.key)?;
            e.set_item("fallback", fallback)?;
        }
        out.set_item(item.name, e)?;
    }
    Ok(out)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TEXTURE_PLAN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(texture_plan, m)?)?;
    Ok(())
}
