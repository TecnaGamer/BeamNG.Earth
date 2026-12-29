//! Temporary binding for install.py's texture phase. The encoder and
//! optional-source diagnostics stay observable at the existing API.
mod core;
use pyo3::{
    prelude::*,
    types::{PyDict, PySet},
};
use std::path::PathBuf;

struct Bridge {
    encode: Py<PyAny>,
    todo: Py<PyDict>,
}
impl core::Encoder for Bridge {
    type Error = PyErr;
    fn encode(&mut self, jobs: Vec<core::Job>, threads: usize) -> PyResult<Vec<String>> {
        // The whole install is one native call: an interrupt leaves it here, between batches, with no stamp written.
        Python::attach(|py| {
            py.check_signals()?;
            let errs: Vec<String> = self.encode.bind(py).call1((jobs, threads))?.extract()?;
            py.check_signals()?;
            Ok(errs)
        })
    }
    fn retry(&mut self, name: &str) -> PyResult<()> {
        Python::attach(|py| {
            py.import("builtins")?.call_method1(
                "print",
                (format!(
                    "Cliffs: optional {name} could not be encoded; using bundled texture."
                ),),
            )?;
            Ok(())
        })
    }
    fn switched(&mut self, name: &str) -> PyResult<()> {
        Python::attach(|py| {
            let entry = self.todo.bind(py).as_any().get_item(name)?;
            entry.call_method1("update", (entry.get_item("fallback")?,))?;
            Ok(())
        })
    }
}

fn path(root: &std::path::Path, name: &str) -> PathBuf {
    let mut dst = root.to_path_buf();
    for part in name.split('/') {
        dst.push(part);
    }
    dst
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn texture_install<'py>(
    py: Python<'py>,
    root: PathBuf,
    todo: &Bound<'py, PyDict>,
    keep: &Bound<'py, PyAny>,
    cache: Option<PathBuf>,
    limit: usize,
    threads: usize,
    encode: Py<PyAny>,
) -> PyResult<(usize, usize, Vec<String>, Bound<'py, PyDict>)> {
    let mut plan = Vec::with_capacity(todo.len());
    for (name, e) in todo.iter() {
        let name = name.extract::<String>()?;
        let text =
            |field: &str| -> PyResult<String> { e.call_method1("get", (field, ""))?.extract() };
        let fallback = e.call_method1("get", ("fallback",))?;
        plan.push(core::Texture {
            dest: path(&root, &name),
            keep: keep.contains(&name)?,
            name,
            key: e.get_item("key")?.extract()?,
            source: text("path")?,
            format: text("format")?,
            role: text("role")?,
            derive: text("derive")?,
            fallback: if fallback.is_truthy()? {
                Some((
                    fallback.get_item("path")?.extract()?,
                    fallback.get_item("key")?.extract()?,
                ))
            } else {
                None
            },
        });
    }
    let mut bridge = Bridge {
        encode,
        todo: todo.clone().unbind(),
    };
    let result =
        py.detach(move || core::build(plan, cache.as_deref(), limit, threads, &mut bridge))?;
    let stamp = PyDict::new(py);
    for entry in result.stamp {
        let record = PyDict::new(py);
        record.set_item("key", entry.key)?;
        record.set_item("size", entry.size)?;
        record.set_item("sha256", entry.sha256)?;
        stamp.set_item(entry.name, record)?;
    }
    Ok((result.encoded, result.cached, result.errors, stamp))
}

#[pyfunction]
fn texture_reusable<'py>(
    py: Python<'py>,
    root: PathBuf,
    todo: &Bound<'py, PyDict>,
    stamp: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PySet>> {
    let mut checks = Vec::new();
    for (name, e) in todo.iter() {
        let Some(record) = stamp.get_item(&name)? else {
            continue;
        };
        let Ok(s) = record.cast::<PyDict>() else {
            continue;
        };
        if !s.call_method1("get", ("key",))?.eq(e.get_item("key")?)? {
            continue;
        }
        let size = s.call_method1("get", ("size",))?;
        let Ok(size) = size.extract::<u64>() else {
            continue;
        };
        let Ok(digest) = s.call_method1("get", ("sha256",))?.extract::<String>() else {
            continue;
        };
        checks.push((name.extract::<String>()?, size, digest));
    }
    let keep = py.detach(move || {
        let mut files = core::Files::new();
        checks
            .into_iter()
            .filter_map(|(name, size, hash)| {
                files
                    .matches(&path(&root, &name), size, &hash)
                    .then_some(name)
            })
            .collect::<Vec<_>>()
    });
    PySet::new(py, keep)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TEXTURE_INSTALL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(texture_install, m)?)?;
    m.add_function(wrap_pyfunction!(texture_reusable, m)?)?;
    Ok(())
}
