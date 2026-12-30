//! Adapter for the launcher's process controls, clock and status renderer.
use core::{Action, Parser, Timing, Watch};
use earth_launcher::steam as core;
use pyo3::prelude::*;
use std::path::PathBuf;

#[pyfunction]
fn steam_log_position(py: Python<'_>, path: Option<PathBuf>) -> Option<u64> {
    py.detach(|| core::position(path.as_deref()?))
}
#[pyfunction]
fn steam_log_read(
    py: Python<'_>,
    path: Option<PathBuf>,
    mut pos: Option<u64>,
) -> (Option<u64>, Vec<String>) {
    let lines = py.detach(|| {
        path.and_then(|p| core::read(&p, &mut pos).ok())
            .unwrap_or_default()
    });
    (pos, lines)
}

#[pyfunction]
fn steam_news(app: &str, lines: &Bound<'_, PyAny>) -> PyResult<Vec<(&'static str, String)>> {
    let parser = Parser::new(app);
    let mut out = vec![];
    for item in lines.try_iter()? {
        let line = item?.extract::<String>()?;
        if let Some((kind, text)) = parser.news(&line) {
            out.push((kind, text.into()));
        }
    }
    Ok(out)
}
#[pyfunction]
fn steam_step_text(step: &str) -> Option<String> {
    core::describe(step)
}

#[pyclass]
struct SteamWatch(Watch);

#[pymethods]
impl SteamWatch {
    #[new]
    fn new(app: &str, times: (f64, f64, f64, f64, f64), cold: bool) -> Self {
        Self(Watch::new(app, timing(times), cold))
    }

    fn poll(&mut self, now: f64, lines: Vec<String>) -> Vec<(&'static str, Option<String>)> {
        self.0
            .poll(now, &lines, false)
            .into_iter()
            .map(|a| match a {
                Action::Say(text) => ("say", Some(text)),
                Action::Retry => ("retry", None),
                Action::Direct => ("direct", None),
                Action::Steam => ("steam", None),
                Action::Started => ("started", None),
            })
            .collect()
    }
}

fn timing(times: (f64, f64, f64, f64, f64)) -> Timing {
    let (retry, direct, cold, settle, slow) = times;
    Timing {
        retry,
        direct,
        cold,
        settle,
        slow,
    }
}

/// Steam's later steps after the hand-off. The caller's thread keeps the loop and the sleep: one call is one poll, so no
/// thread waits inside this module while the launcher exits.
#[pyclass]
struct SteamEcho {
    watch: Watch,
}

#[pymethods]
impl SteamEcho {
    #[new]
    fn new(app: &str, times: (f64, f64, f64, f64, f64)) -> Self {
        Self {
            watch: Watch::new(app, timing(times), false),
        }
    }

    /// The texts to say for the log's new lines, now seconds after the start, and whether Steam started the game (the
    /// echo is over then).
    fn poll(&mut self, now: f64, lines: Vec<String>) -> (Vec<String>, bool) {
        let mut texts = Vec::new();
        let mut started = false;
        for action in self.watch.poll(now, &lines, true) {
            match action {
                Action::Say(text) => texts.push(text),
                Action::Started => started = true,
                _ => {}
            }
        }
        (texts, started)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("STEAM_ECHO_ABI", 2)?;
    m.add_function(wrap_pyfunction!(steam_news, m)?)?;
    m.add_function(wrap_pyfunction!(steam_step_text, m)?)?;
    m.add_function(wrap_pyfunction!(steam_log_read, m)?)?;
    m.add_function(wrap_pyfunction!(steam_log_position, m)?)?;
    m.add_class::<SteamWatch>()?;
    m.add_class::<SteamEcho>()?;
    Ok(())
}
