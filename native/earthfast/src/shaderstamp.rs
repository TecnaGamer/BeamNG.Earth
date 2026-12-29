//! Adapter for the launcher's -noLoadShaderCache rule: the rule itself is earth_launcher::shader_stamp.
use earth_launcher::shader_stamp as core;
use pyo3::prelude::*;
use std::path::PathBuf;
use std::time::Duration;

const FILES: usize = 300_000;

/// (game folder, user folder, our mod's name, the patched game files, the command line, the preloaded libraries)
type Inputs = (PathBuf, PathBuf, String, Vec<String>, Vec<std::ffi::OsString>, Vec<PathBuf>);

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

/// What was true before a start, kept by the launcher until the game has ended.
#[pyclass(frozen)]
struct ShaderStampBefore(core::Before);

/// alone() -> no other game runs, asked once; what it raises goes on to the caller.
/// -> (proven, why, an old store lies set aside, what the end is compared with)
#[pyfunction]
fn shader_stamp_begin(
    py: Python<'_>,
    what: Inputs,
    alone: Py<PyAny>,
    seconds: f64,
) -> PyResult<(bool, String, bool, Option<ShaderStampBefore>)> {
    let what = inputs(what);
    let alone = || Python::attach(|py| alone.call0(py)?.extract::<bool>(py));
    let s = py.detach(|| core::begin(&what, alone, limits(seconds)))?;
    // (a stop that came after that question: Python would raise it only when the answer is on its way, and nobody would
    // know that a store lies aside)
    if let Err(stop) = py.check_signals() {
        if s.aside {
            let _ = core::started(&what.user, false); // (else it stays there, as when the launcher is killed)
        }
        return Err(stop);
    }
    Ok((s.proven, s.why, s.aside, s.before.map(ShaderStampBefore)))
}

/// None: recorded. Else why not.
#[pyfunction]
fn shader_stamp_end(
    py: Python<'_>,
    what: Inputs,
    before: &Bound<'_, ShaderStampBefore>,
    code: Option<i32>,
    alone: bool,
    seconds: f64,
) -> Option<String> {
    let before = before.get().0.clone();
    py.detach(|| core::end(&inputs(what), &before, code, alone, limits(seconds)).err())
}

#[pyfunction]
fn shader_stamp_forget(user: PathBuf) -> PyResult<()> {
    Ok(core::forget(&user)?)
}

/// Some seconds after the spawn: the game runs, or it does not and Steam starts it instead. False: another start gave the
/// old store back meanwhile.
#[pyfunction]
fn shader_stamp_started(user: PathBuf, runs: bool) -> PyResult<bool> {
    Ok(core::started(&user, runs)?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHADER_STAMP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(shader_stamp_begin, m)?)?;
    m.add_function(wrap_pyfunction!(shader_stamp_end, m)?)?;
    m.add_function(wrap_pyfunction!(shader_stamp_forget, m)?)?;
    m.add_function(wrap_pyfunction!(shader_stamp_started, m)?)?;
    Ok(())
}
