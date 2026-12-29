//! BeamMP UI, platform and process adapters for the launcher supervisor.
mod core;
use core::{Choice, Skip};
use pyo3::exceptions::{PyAttributeError, PyEOFError, PyOSError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyString};

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launchmp_wait(value: &Obj<'_>) -> PyResult<Option<f64>> {
    let py = value.py();
    match py.get_type::<PyFloat>().call1((value,)) {
        Ok(number) => {
            let seconds = number.extract()?;
            Ok(core::valid_wait(seconds).then_some(seconds))
        }
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn launchmp_disclosure(
    entries: [(String, String); 3],
    english: &Obj<'_>,
    translated: &Obj<'_>,
) -> PyResult<Option<(String, String)>> {
    core::disclosure(
        &entries,
        |k, v| english.call1((k, v))?.extract(),
        |k| translated.call1((k,))?.extract(),
    )
}

#[pyfunction]
fn launchmp_install<'py>(
    windows: bool,
    disclosure: Option<(String, String)>,
    ask: &Obj<'py>,
    say: &Obj<'py>,
    missing: &Obj<'py>,
    existing: &Obj<'py>,
    disable: &Obj<'py>,
    skip: &Obj<'py>,
    download: &Obj<'py>,
    build: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some((notice, choices)) = disclosure else {
        missing.call0()?;
        return Ok(None);
    };
    say.call1((notice,))?;
    let py = ask.py();
    let answer = match ask.call1((choices,)) {
        Ok(v) if v.is_truthy()? => v.call_method0("strip")?.call_method0("casefold")?,
        Ok(_) => PyString::new(py, "").into_any(),
        Err(e) if e.is_instance_of::<PyEOFError>(py) || e.is_instance_of::<PyOSError>(py) => {
            return Ok(None)
        }
        Err(e) => return Err(e),
    };
    match core::choice(&answer.cast::<PyString>()?.to_string_lossy()) {
        Choice::Existing => return existing.call0().map(Some),
        Choice::Never => {
            disable.call0()?;
            say.call1(("  Not installed, and not asked again. To use multiplayer later, turn on \"Start BeamMP with BeamNG.Earth\"",))?;
            say.call1(("  in the game: Pause menu, Mods, BeamNG.Earth.",))?;
        }
        Choice::Skip => {
            skip.call0()?;
        }
        Choice::Install => {
            let exe = if windows { download } else { build }.call0()?;
            if windows && exe.is_truthy()? {
                say.call1(("  Windows Firewall may ask whether the BeamMP launcher may use the network: allow it, or multiplayer cannot connect.",))?;
            }
            return Ok(Some(exe));
        }
    }
    Ok(None)
}

fn option<'py>(args: &Obj<'py>, name: &str) -> PyResult<Obj<'py>> {
    match args.getattr(name) {
        Err(e) if e.is_instance_of::<PyAttributeError>(args.py()) => {
            Ok(args.py().None().into_bound(args.py()))
        }
        other => other,
    }
}

fn managed(beam: &Obj<'_>, path: &Obj<'_>, dd: &Obj<'_>, exe: &Obj<'_>) -> PyResult<bool> {
    exe.eq(path.call_method1("join", (dd, "beammp", beam.getattr("EXE")?))?)
}

fn version_text(version: &Obj<'_>) -> PyResult<String> {
    if version.is_truthy()? {
        Ok(format!(" v{version}"))
    } else {
        Ok(String::new())
    }
}

#[pyfunction]
fn launchmp_start<'py>(
    windows: bool,
    proton: bool,
    user: &Obj<'py>,
    args: &Obj<'py>,
    launch: &Obj<'py>,
    beam: &Obj<'py>,
    paths: &Obj<'py>,
    path: &Obj<'py>,
    data_dir: &Obj<'py>,
    wine: &Obj<'py>,
    say: &Obj<'py>,
    status: &Obj<'py>,
    running: &Obj<'py>,
    absent: &Obj<'py>,
    confirm: &Obj<'py>,
    install: &Obj<'py>,
    disclosure: &Obj<'py>,
    missing: &Obj<'py>,
    rebuild: &Obj<'py>,
    support: &Obj<'py>,
    watch: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = beam.py();
    let eligibility = core::eligible(
        option(args, "no_beammp")?.is_truthy()?,
        windows,
        proton,
        || wine.call0()?.is_truthy(),
        || beam.call_method0("running")?.is_truthy(),
        || {
            let dd = data_dir.call0()?;
            let own = paths.call_method0("saved_game_dir")?;
            let outside = if !launch.is_none() && launch.getattr("install")?.is_truthy()? {
                !launch.getattr("install")?.getattr("store")?.eq("steam")?
            } else {
                own.is_truthy()?
                    && !paths
                        .call_method1("in_steam_library", (own,))?
                        .is_truthy()?
            };
            Ok((dd, outside))
        },
        |dd| beam.call_method1("on_launch", (user, dd))?.is_truthy(),
    )?;
    let dd = match eligibility {
        Ok(dd) => dd,
        Err(reason) => {
            match reason {
                Skip::Disabled => return Ok(None),
                Skip::Proton => status.call1(("BeamMP not started with the Windows build under Proton / Wine (start it yourself)",))?,
                Skip::Running => status.call1((running.call0()?,))?,
                Skip::Outside => status.call1(("BeamMP not started: on Linux BeamMP needs BeamNG.drive in a Steam library for now (its launcher finds the game only there). Single player works as usual.",))?,
                Skip::Off => status.call1(("BeamMP not started (turned off: BeamNG.Earth settings, \"Start BeamMP with BeamNG.Earth\")",))?,
            };
            return Ok(None);
        }
    };
    let custom = option(args, "beammp_launcher")?;
    if custom.is_truthy()? {
        let message = if beam.call_method1("remember", (&dd, &custom))?.is_truthy()? {
            format!(
                "  BeamMP launcher: {} (kept for the next starts)",
                beam.call_method1("remembered", (&dd,))?
            )
        } else {
            format!(
                "  --beammp-launcher: no {} at {custom}",
                beam.getattr("EXE")?
            )
        };
        say.call1((message,))?;
    } else {
        confirm.call1((&dd, user))?;
    }
    let saved = beam.call_method1("remembered", (&dd,))?;
    if saved.is_truthy()?
        && paths
            .call_method1("in_user_folder", (&saved, user))?
            .is_truthy()?
    {
        beam.call_method1("forget_launcher", (&dd,))?;
        say.call1((format!("  BeamMP launcher {saved}: not used, it is in the game's user folder; move it elsewhere"),))?;
    }
    let kwargs = PyDict::new(py);
    kwargs.set_item("user_dir", user)?;
    let mut exe = beam.call_method("find", (&dd,), Some(&kwargs))?;
    if exe.is_truthy()?
        && !windows
        && beam.call_method1("rebuild_due", (&dd,))?.is_truthy()?
        && managed(beam, path, &dd, &exe)?
    {
        // A previously approved local build has aged out. A damaged
        // installation notice must never trigger another build.
        if disclosure.call1((false,))?.is_none() {
            missing.call0()?;
        } else {
            let updated = rebuild.call1((&dd,))?;
            if updated.is_truthy()? {
                exe = updated;
            }
        }
    }
    if !exe.is_truthy()? {
        exe = install.call1((user, &dd))?;
    }
    if !exe.is_truthy()? {
        status.call1((absent.call0()?,))?;
        return Ok(None);
    }
    if !windows {
        let reason = beam.call_method1("system_too_old", (&exe,))?;
        if reason.is_truthy()? {
            status.call1((format!("BeamMP cannot start: {reason}"),))?;
            return Ok(None);
        }
    }
    let log = path.call_method1("join", (&dd, "logs", "beammp-launcher.log"))?;
    let kw = PyDict::new(py);
    kw.set_item(
        "user_path",
        windows && !launch.is_none() && launch.getattr("mode")?.eq("direct")?,
    )?;
    let proc = beam.call_method("start", (&exe, user, &log), Some(&kw))?;
    let ready = core::ready(
        || {
            let timeout = match args.getattr("beammp_wait") {
                Err(e) if e.is_instance_of::<PyAttributeError>(py) => {
                    PyFloat::new(py, 30.).into_any()
                }
                v => v?,
            };
            let text = timeout.call_method1("__format__", ("g",))?;
            status.call1((format!(
                "starting BeamMP (up to {text}s; --no-beammp skips this) ..."
            ),))?;
            let kw = PyDict::new(py);
            kw.set_item("timeout", timeout)?;
            beam.call_method("wait_ready", (&proc,), Some(&kw))?
                .is_truthy()
        },
        || {
            let version = beam.call_method1(
                "log_version",
                (beam.call_method1("read_log", (&log, &exe))?,),
            )?;
            status.call1((format!(
                "BeamMP{} ready: in the game, Multiplayer, then a server running BeamNG.Earth",
                version_text(&version)?
            ),))?;
            support.call0()?;
            watch.call1((&proc, &log, &exe, &dd, version))?;
            Ok(())
        },
        || beam.call_method1("stop", (&proc,)).map(|_| ()),
    )?;
    if !ready {
        let sibling = path.call_method1(
            "join",
            (path.call_method1("dirname", (&exe,))?, "Launcher.log"),
        )?;
        status.call1((format!("BeamMP did not become ready; continuing in single player. Use --beammp-wait for a longer wait, or --no-beammp to skip it. Logs: {log}; {sibling}"),))?;
        return Ok(None);
    }
    Ok(Some(proc))
}

#[pyfunction]
fn launchmp_watch(
    proc: &Obj<'_>,
    log: &Obj<'_>,
    exe: &Obj<'_>,
    dd: &Obj<'_>,
    version: &Obj<'_>,
    windows: bool,
    beam: &Obj<'_>,
    path: &Obj<'_>,
    sleep: &Obj<'_>,
    problem: &Obj<'_>,
) -> PyResult<()> {
    let outdated = core::incompatible(
        |n| sleep.call1((n,)).map(|_| ()),
        || proc.call_method0("poll").map(|v| !v.is_none()),
        || {
            beam.call_method1("log_too_old", (beam.call_method1("read_log", (log, exe))?,))?
                .is_truthy()
        },
    )?;
    if !outdated {
        return Ok(());
    }
    if !windows && managed(beam, path, dd, exe)? {
        let kw = PyDict::new(beam.py());
        kw.set_item("rebuild", true)?;
        beam.call_method("save_settings", (dd,), Some(&kw))?;
        problem.call1(("BeamMP's launcher built here is older than BeamMP's mod (\"Invalid lua communication\").",
                        "It is built again from BeamMP's newest source at the next start of BeamNG.Earth."))?;
    } else {
        problem.call1((format!("BeamMP's launcher{} ({exe}) cannot talk to BeamMP's mod in the game (\"Invalid lua communication\" in its log): it is older than the mod it downloaded.",version_text(version)?),
                       "Update BeamMP's launcher (on Linux: build the latest from github.com/BeamMP/BeamMP-Launcher). Multiplayer will not work until then; single player is not affected."))?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_MP_ABI", 2)?;
    m.add_function(wrap_pyfunction!(launchmp_wait, m)?)?;
    m.add_function(wrap_pyfunction!(launchmp_disclosure, m)?)?;
    m.add_function(wrap_pyfunction!(launchmp_install, m)?)?;
    m.add_function(wrap_pyfunction!(launchmp_start, m)?)?;
    m.add_function(wrap_pyfunction!(launchmp_watch, m)?)?;
    Ok(())
}
