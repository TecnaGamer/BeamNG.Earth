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
    fn started(&self) -> Option<String> {
        self.0.started().err()
    }

    /// The game has ended. None: recorded. Else why not.
    fn end(&self, py: Python<'_>, what: Inputs, code: Option<i32>, seconds: f64) -> Option<String> {
        py.detach(|| core::end(&inputs(what), &self.0, code, limits(seconds)).err())
    }
}

/// alone() -> no other game runs, asked once; what it raises goes on to the caller.
/// -> (proven, why, the start to be recorded or None)
#[pyfunction]
fn shader_stamp_begin(
    py: Python<'_>,
    what: Inputs,
    alone: Py<PyAny>,
    seconds: f64,
) -> PyResult<(bool, String, Option<ShaderStampRecord>)> {
    let what = inputs(what);
    let alone = || Python::attach(|py| alone.call0(py)?.extract::<bool>(py));
    let s = py.detach(|| core::begin(&what, alone, limits(seconds)))?;
    Ok((s.proven, s.why, s.record.map(ShaderStampRecord)))
}

#[pyfunction]
fn shader_stamp_forget(user: PathBuf) -> PyResult<()> {
    Ok(core::forget(&user)?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHADER_STAMP_ABI", 3)?;
    m.add_function(wrap_pyfunction!(shader_stamp_begin, m)?)?;
    m.add_function(wrap_pyfunction!(shader_stamp_forget, m)?)?;
    Ok(())
}
