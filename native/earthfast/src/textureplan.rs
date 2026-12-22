mod core;
use pyo3::{exceptions::PyOSError, prelude::*, types::PyDict};
use std::{collections::HashMap, path::PathBuf};

// The caller supplies the codec identity and the source-read hook. Keep
// one buffer for the whole plan and release the GIL during disk reads.
#[pyclass]
struct Reader(Vec<u8>);

#[pymethods]
impl Reader {
    fn __call__(&mut self, py: Python<'_>, path: PathBuf) -> PyResult<String> {
        py.detach(|| core::digest(&path, &mut self.0))
            .map_err(|err| {
                let Some(code) = err.raw_os_error() else {
                    return err.into();
                };
                let code = if cfg!(windows) {
                    py.import("ctypes")
                        .and_then(|c| c.call_method1("WinError", (code,)))
                        .and_then(|e| e.getattr("errno"))
                        .and_then(|v| v.extract())
                        .unwrap_or(code)
                } else {
                    code
                };
                let message = py
                    .import("os")
                    .and_then(|os| os.call_method1("strerror", (code,)))
                    .and_then(|s| s.extract::<String>())
                    .unwrap_or_else(|_| err.to_string());
                PyOSError::new_err((code, message, path.into_os_string()))
            })
    }
}

#[pyfunction]
fn texture_plan<'py>(
    py: Python<'py>,
    root: PathBuf,
    entries: &Bound<'py, PyDict>,
    overrides: HashMap<String, PathBuf>,
    encoder: &str,
    read: &Bound<'py, PyAny>,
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
    let reader = Bound::new(py, Reader(vec![0; 128 * 1024]))?;
    let items = core::build(&root, input, overrides, encoder, |path, fallback| {
        read.call1((path.as_os_str(), fallback, &reader))?
            .extract::<String>()
    })?;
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
