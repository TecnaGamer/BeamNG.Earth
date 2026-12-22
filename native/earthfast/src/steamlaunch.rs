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

type Callback<'py> = Bound<'py, PyAny>;

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn steam_watch<'py>(
    app: &str,
    times: (f64, f64, f64, f64, f64),
    log: &Callback<'py>,
    alive: &Callback<'py>,
    clock: &Callback<'py>,
    sleep: &Callback<'py>,
    report: &Callback<'py>,
    echo: Option<f64>,
    launch: Option<(Callback<'py>, Callback<'py>, Callback<'py>)>,
    steam_up: Option<Callback<'py>>,
    meanwhile: Option<Callback<'py>>,
    say: Option<Callback<'py>>,
) -> PyResult<(&'static str, Option<Callback<'py>>)> {
    let cold = match steam_up {
        Some(up) if up.is_truthy()? => up.call0()?.is(&false.into_pyobject(clock.py())?),
        _ => false,
    };
    if cold {
        if let Some(say) = say {
            say.call1(("  (Steam is not running: it starts first, then the game)",))?;
        }
    }
    let (retry, direct, cold_delay, settle, slow) = times;
    let mut watch = Watch::new(
        app,
        Timing {
            retry,
            direct,
            cold: cold_delay,
            settle,
            slow,
        },
        cold,
    );
    let start = clock.call0()?.extract::<f64>()?;
    if let Some((ask, _, _)) = &launch {
        ask.call0()?;
        if let Some(cb) = meanwhile {
            if cb.is_truthy()? {
                cb.call0()?;
            }
        }
    }
    loop {
        let now = clock.call0()?.extract::<f64>()? - start;
        if echo.is_some_and(|limit| now >= limit) || alive.call0()?.is_truthy()? {
            return Ok(("started", None));
        }
        let lines = log.call_method0("read")?.extract::<Vec<String>>()?;
        for action in watch.poll(now, &lines, echo.is_some()) {
            match action {
                Action::Say(msg) => {
                    report.call1((msg,))?;
                }
                Action::Retry => {
                    if let Some((_, retry, _)) = &launch {
                        retry.call0()?;
                    }
                }
                Action::Direct => {
                    if let Some((_, _, direct)) = &launch {
                        let proc = direct.call0()?;
                        if !proc.is_none() {
                            return Ok(("direct", Some(proc)));
                        }
                    }
                    return Ok(("none", None));
                }
                Action::Steam => return Ok(("steam", None)),
                Action::Started => return Ok(("started", None)),
            }
        }
        if echo.is_some() {
            sleep.call1((2,))?;
        } else {
            sleep.call1((0.5,))?;
        }
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("STEAM_WATCH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(steam_news, m)?)?;
    m.add_function(wrap_pyfunction!(steam_step_text, m)?)?;
    m.add_function(wrap_pyfunction!(steam_log_read, m)?)?;
    m.add_function(wrap_pyfunction!(steam_log_position, m)?)?;
    m.add_function(wrap_pyfunction!(steam_watch, m)?)?;
    Ok(())
}
