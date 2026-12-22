//! Python boundary for the installer's managed file selection.
mod core;
use pyo3::{
    exceptions::PyOSError,
    prelude::*,
    types::{PyBytes, PyDict, PyFrozenSet, PyList, PySet, PyString, PyTuple},
};
use std::{collections::HashSet, path::PathBuf};

// Only plain containers of exact strings have membership equivalent to a
// snapshot. A generator, a subclass or an object with __contains__ must be
// consulted lazily, after checking the generated files for that entry.
fn plain_inputs(
    path: &Bound<'_, PyAny>,
    generated: &Bound<'_, PyAny>,
    skip: &Bound<'_, PyAny>,
) -> Option<(PathBuf, HashSet<String>)> {
    let root = path.cast_exact::<PyString>().ok()?.to_str().ok()?;
    if root.contains('\0') {
        return None;
    }
    let mut names = HashSet::new();
    for items in [generated, skip] {
        if !(items.is_exact_instance_of::<PyTuple>()
            || items.is_exact_instance_of::<PySet>()
            || items.is_exact_instance_of::<PyFrozenSet>()
            || items.is_exact_instance_of::<PyList>())
        {
            return None;
        }
        for item in items.try_iter().ok()? {
            let item = item.ok()?;
            if !item.is_exact_instance_of::<PyString>() {
                return None;
            }
            names.insert(item.extract().ok()?);
        }
    }
    Some((root.into(), names))
}

#[pyfunction]
fn install_tree_hash(
    py: Python<'_>,
    path: &Bound<'_, PyAny>,
    generated: &Bound<'_, PyAny>,
    skip: &Bound<'_, PyAny>,
) -> PyResult<String> {
    if let Some((root, names)) = plain_inputs(path, generated, skip) {
        return checked(py, py.detach(|| core::tree_hash(&root, &names)));
    }

    // os.walk and relpath honor PathLike conversions and host-specific bytes
    // errors at the point of use. A skipped surrogate filename is never encoded.
    let os = py.import("os")?;
    let paths = os.getattr("path")?;
    let join = paths.getattr("join")?;
    let relpath = paths.getattr("relpath")?;
    let sep = os.getattr("sep")?;
    let mut tree = core::Tree::new();
    for row in os.call_method1("walk", (path,))?.try_iter()? {
        let row = row?;
        let dir = row.get_item(0)?;
        row.get_item(1)?.cast::<PyList>()?.sort()?;
        let files = row.get_item(2)?.cast_into::<PyList>()?;
        files.sort()?;
        for name in files.iter() {
            let full = join.call1((&dir, name))?;
            let rel = relpath
                .call1((&full, path))?
                .call_method1("replace", (&sep, "/"))?;
            if generated.contains(&rel)? || skip.contains(&rel)? {
                continue;
            }
            let key = rel.call_method0("encode")?.cast_into::<PyBytes>()?;
            let full = full.extract::<PathBuf>()?;
            let bytes = key.as_bytes();
            checked(py, py.detach(|| tree.file(full, bytes)))?;
        }
    }
    Ok(tree.finish())
}

fn checked<T>(py: Python<'_>, result: Result<T, core::Error>) -> PyResult<T> {
    match result {
        Ok(hash) => Ok(hash),
        Err(core::Error::Encoding(name)) => {
            // Ask the host codec for the same offending character and position.
            name.into_pyobject(py)?.call_method0("encode")?;
            Err(PyOSError::new_err("invalid mod filename"))
        }
        Err(core::Error::Read(path, error)) => {
            let Some(code) = error.raw_os_error() else {
                return Err(error.into());
            };
            #[cfg(windows)]
            {
                let exc = py.import("ctypes")?.call_method1("WinError", (code,))?;
                exc.setattr("filename", path.as_os_str())?;
                Err(PyErr::from_value(exc))
            }
            #[cfg(not(windows))]
            {
                let message: String = py
                    .import("os")?
                    .call_method1("strerror", (code,))?
                    .extract()?;
                Err(PyOSError::new_err((code, message, path.into_os_string())))
            }
        }
    }
}

#[pyfunction]
fn install_unchanged<'py>(
    py: Python<'py>,
    dest: PathBuf,
    src: PathBuf,
) -> PyResult<Bound<'py, PyDict>> {
    let files = py.detach(|| core::unchanged(&dest, &src));
    let out = PyDict::new(py);
    for (path, times) in files {
        out.set_item(path, times)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INSTALL_FILES_ABI", 2)?;
    m.add_function(wrap_pyfunction!(install_tree_hash, m)?)?;
    m.add_function(wrap_pyfunction!(install_unchanged, m)?)?;
    Ok(())
}
