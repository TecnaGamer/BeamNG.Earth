//! Adapter for the launcher's -noLoadShaderCache rule: the rule itself is earth_launcher::shader_stamp.
use earth_launcher::shader_stamp as core;
use pyo3::prelude::*;
use std::path::PathBuf;
use std::time::Duration;

const FILES: usize = 300_000;

/// (game folder, user folder, our mod's name, the patched game files, the command line, the preloaded libraries)
type Inputs = (
    PathBuf,
    PathBuf,
    String,
    Vec<String>,
    Vec<std::ffi::OsString>,
    Vec<PathBuf>,
);

fn inputs(i: Inputs) -> core::Inputs {
    core::Inputs {
        game: i.0,
        user: i.1,
        own_mod: i.2,
        patched: i.3,
        words: i.4.into_iter().map(|w| core::raw(&w)).collect(),
        libs: i.5,
        cards: core::CARDS.into(),
    }
}

fn limits(seconds: f64) -> core::Limits {
    core::Limits {
        files: FILES,
        time: Duration::try_from_secs_f64(seconds).unwrap_or_default(),
    }
}

/// One start to be recorded, kept by the launcher until the game has ended.
#[pyclass]
struct ShaderStampRecord(core::Record);

#[pymethods]
impl ShaderStampRecord {
    /// The start is known to run. None: well. Else why it cannot be recorded.
    fn started(&self, py: Python<'_>) -> Option<String> {
        py.detach(|| self.0.started().err())
    }

    /// The game has ended. None: recorded. Else why not.
    fn end(&self, py: Python<'_>, what: Inputs, code: Option<i32>, seconds: f64) -> Option<String> {
        py.detach(|| core::end(&inputs(what), &self.0, code, limits(seconds)).err())
    }
}

/// Single-use continuation. Process discovery happens in Python between
/// prepare and finish, with no attached Rust call spanning that wait.
#[pyclass]
struct ShaderStampCheck {
    inputs: core::Inputs,
    pending: Option<Result<core::Pending, String>>,
}

#[pymethods]
impl ShaderStampCheck {
    #[getter]
    fn needs_probe(&self) -> bool {
        matches!(self.pending, Some(Ok(_)))
    }

    fn finish(
        &mut self,
        py: Python<'_>,
        alone: bool,
    ) -> PyResult<(bool, String, Option<ShaderStampRecord>)> {
        let pending = self.pending.take().ok_or_else(|| {
            pyo3::exceptions::PyRuntimeError::new_err("shader check already finished")
        })?;
        let s = py.detach(|| core::finish(&self.inputs, pending, alone));
        Ok((s.proven, s.why, s.record.map(ShaderStampRecord)))
    }
}

#[pyfunction]
fn shader_stamp_prepare(py: Python<'_>, what: Inputs, seconds: f64) -> ShaderStampCheck {
    let inputs = inputs(what);
    let pending = py.detach(|| core::prepare(&inputs, limits(seconds)));
    ShaderStampCheck {
        inputs,
        pending: Some(pending),
    }
}

#[pyfunction]
fn shader_stamp_forget(py: Python<'_>, user: PathBuf) -> PyResult<()> {
    Ok(py.detach(|| core::forget(&user))?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHADER_STAMP_ABI", 4)?;
    m.add_function(wrap_pyfunction!(shader_stamp_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(shader_stamp_forget, m)?)?;
    Ok(())
}
