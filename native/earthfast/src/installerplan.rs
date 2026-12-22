//! Python bindings for the standalone installer user folder policy.
mod core;
use pyo3::{
    exceptions::PyEOFError,
    prelude::*,
    types::{PyDict, PyInt},
};
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
};

fn strings(paths: Vec<PathBuf>) -> Vec<OsString> {
    paths.into_iter().map(PathBuf::into_os_string).collect()
}

#[pyfunction]
fn installer_homes(py: Python<'_>, home: PathBuf, absolute: PathBuf) -> Vec<OsString> {
    py.detach(|| strings(core::homes(home, &absolute)))
}

#[pyfunction]
fn installer_native_dirs(homes: Vec<PathBuf>) -> Vec<OsString> {
    strings(core::native_dirs(&homes))
}

#[pyfunction]
fn installer_flatpak(py: Python<'_>, homes: Vec<PathBuf>) -> bool {
    py.detach(|| core::flatpak(&homes))
}

#[pyfunction]
fn installer_candidates(
    py: Python<'_>,
    native: Vec<PathBuf>,
    libraries: Vec<PathBuf>,
    app_id: &str,
    local: Option<PathBuf>,
) -> Vec<OsString> {
    py.detach(|| {
        strings(core::candidates(
            local.as_deref(),
            native,
            &libraries,
            app_id,
        ))
    })
}

struct Console<'a, 'py> {
    say: &'a Bound<'py, PyAny>,
    fail: &'a Bound<'py, PyAny>,
    ask: &'a Bound<'py, PyAny>,
    input: &'a Bound<'py, PyAny>,
    mkdir: &'a Bound<'py, PyAny>,
}

impl core::Console for Console<'_, '_> {
    type Error = PyErr;
    fn say(&self, message: &str) -> PyResult<()> {
        self.say.call1((message,))?;
        Ok(())
    }
    fn fail(&self, message: &str) -> PyResult<()> {
        self.fail.call1((message,))?;
        Ok(())
    }
    fn confirm(&self, message: &str, yes: bool) -> PyResult<bool> {
        self.ask.call1((message, yes))?.is_truthy()
    }
    fn create(&self, path: &Path) -> PyResult<()> {
        let kwargs = PyDict::new(self.mkdir.py());
        kwargs.set_item("exist_ok", true)?;
        self.mkdir.call((path.as_os_str(),), Some(&kwargs))?;
        Ok(())
    }
    fn number(&self, prompt: &str) -> PyResult<usize> {
        let py = self.input.py();
        let value = match self.input.call1((prompt,)) {
            Ok(v) => v.call_method0("strip")?,
            Err(e) if e.is_instance_of::<PyEOFError>(py) => return Ok(1),
            Err(e) => return Err(e),
        };
        if !value.is_truthy()? {
            return Ok(1);
        }
        // Keep the host's Unicode digit classes and conversion errors.
        if !value.call_method0("isdigit")?.is_truthy()? {
            return Ok(0);
        }
        let number = py.get_type::<PyInt>().call1((value,))?;
        Ok(number.extract().unwrap_or(0))
    }
}

#[pyfunction]
fn installer_choose<'py>(
    candidates: Vec<PathBuf>,
    windows: bool,
    app_id: &str,
    yes: bool,
    dry_run: bool,
    say: &Bound<'py, PyAny>,
    fail: &Bound<'py, PyAny>,
    ask: &Bound<'py, PyAny>,
    input: &Bound<'py, PyAny>,
    mkdir: &Bound<'py, PyAny>,
    given: Option<PathBuf>,
) -> PyResult<Option<OsString>> {
    let ui = Console {
        say,
        fail,
        ask,
        input,
        mkdir,
    };
    let plan = core::Selection {
        given,
        candidates,
        windows,
        app_id,
        yes,
        dry_run,
    };
    Ok(plan.choose(&ui)?.map(PathBuf::into_os_string))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INSTALLER_PLAN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(installer_homes, m)?)?;
    m.add_function(wrap_pyfunction!(installer_native_dirs, m)?)?;
    m.add_function(wrap_pyfunction!(installer_flatpak, m)?)?;
    m.add_function(wrap_pyfunction!(installer_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(installer_choose, m)?)?;
    Ok(())
}
