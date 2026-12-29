//! Enumerate cache inputs without keeping the server tree or whole native
//! libraries in memory. Only the legacy SHA-1 digest uses a hashlib adapter.
mod core;
use pyo3::{prelude::*, types::PyBytes};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{self, Read},
    path::PathBuf,
};

#[pyfunction]
fn revisit_sources(py: Python<'_>, root: PathBuf, storage: Vec<String>) -> PyResult<Vec<String>> {
    py.detach(|| Ok(core::closure(&root, &core::names(&root)?, &storage)))
}

#[pyfunction]
fn revisit_source_id<'py>(
    py: Python<'py>,
    root: PathBuf,
    storage: Vec<String>,
    mut digest: Bound<'py, PyAny>,
) -> PyResult<String> {
    let files = py.detach(|| -> io::Result<_> {
        let names = core::names(&root)?;
        let mut files = core::closure(&root, &names, &storage);
        files.extend(names.into_iter().filter(|n| n.starts_with("earthfast")));
        Ok(files)
    })?;
    let mut buffer = vec![0; 256 * 1024];
    for name in files {
        let Ok(mut file) = fs::File::open(root.join(&name)) else {
            continue;
        };
        // Commit a file only at EOF. A failed read must omit even the name.
        let trial = digest.call_method0("copy")?;
        trial.call_method1(
            "update",
            (PyBytes::new(py, format!("{name}\0").as_bytes()),),
        )?;
        loop {
            match py.detach(|| file.read(&mut buffer)) {
                Ok(0) => {
                    digest = trial;
                    break;
                }
                Ok(n) => {
                    trial.call_method1("update", (PyBytes::new(py, &buffer[..n]),))?;
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            }
        }
    }
    digest.call_method0("hexdigest")?.extract()
}

#[pyfunction]
fn revisit_all_source_id(py: Python<'_>, root: PathBuf) -> PyResult<String> {
    py.detach(|| {
        let mut digest = Sha256::new();
        let mut bytes = Vec::new();
        for name in core::names(&root)?
            .into_iter()
            .filter(|n| n.ends_with(".py"))
        {
            digest.update(name.as_bytes());
            digest.update([0]);
            bytes.clear();
            fs::File::open(root.join(name))?.read_to_end(&mut bytes)?;
            let mut start = 0;
            for (i, &b) in bytes.iter().enumerate() {
                if b == b'\r' && bytes.get(i + 1) == Some(&b'\n') {
                    digest.update(&bytes[start..i]);
                    start = i + 1;
                }
            }
            digest.update(&bytes[start..]);
        }
        Ok(format!("{:x}", digest.finalize())[..16].to_string())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("REVISIT_SOURCES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(revisit_sources, m)?)?;
    m.add_function(wrap_pyfunction!(revisit_source_id, m)?)?;
    m.add_function(wrap_pyfunction!(revisit_all_source_id, m)?)
}
