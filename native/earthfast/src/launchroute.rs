//! Initial launcher routing and ordered Steam requests. Process creation
//! stays in the original host functions, including the native Linux path.
mod core;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launch_steam_command<'py>(
    windows: bool,
    app: &Obj<'py>,
    args: &Obj<'py>,
    which: &Obj<'py>,
    environ: &Obj<'py>,
    gpu_keys: &Obj<'py>,
    running: &Obj<'py>,
    say: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = app.py();
    let link = || {
        let options = PyString::new(py, " ").call_method1("join", (args,))?;
        PyString::new(py, "steam://run/{}//{}/").call_method1("format", (app, options))
    };
    if windows {
        return link();
    }
    let steam = which.call1(("steam",))?;
    let command = PyList::empty(py);
    if steam.is_truthy()? {
        command.append(steam)?;
        command.append("-applaunch")?;
        command.append(app)?;
        command.call_method1("extend", (args,))?;
    } else {
        command.append("xdg-open")?;
        command.append(link()?)?;
    }
    for key in gpu_keys.try_iter()? {
        if environ.call_method1("get", (key?,))?.is_truthy()? {
            if running.call0()?.is_truthy()? {
                say.call1((core::GPU_NOTICE,))?;
            }
            break;
        }
    }
    Ok(command.into_any())
}

#[pyfunction]
fn launch_game_arguments<'py>(
    environ: &Obj<'py>,
    wrapper: &Obj<'py>,
    gfx: &Obj<'py>,
    renderers: &Obj<'py>,
) -> PyResult<(Obj<'py>, Bound<'py, PyList>, Obj<'py>)> {
    let split = |key: &str| {
        environ
            .call_method1("get", (key, ""))?
            .call_method0("split")
    };
    let prefix = split("BNGE_GAME_WRAPPER")?;
    if wrapper.is_truthy()? {
        prefix.call_method1("extend", (wrapper,))?;
    }
    let win_args = PyList::empty(gfx.py());
    if gfx.is_truthy()? {
        win_args.append("-gfx")?;
        win_args.append(renderers.call_method1("get", (gfx, gfx))?)?;
    }
    let extra = split("BNGE_GAME_ARGS")?;
    win_args.call_method1("extend", (&extra,))?;
    Ok((prefix, win_args, extra))
}

fn chosen<'py>(launch: &Obj<'py>) -> PyResult<Obj<'py>> {
    if !launch.is_none() {
        let install = launch.getattr("install")?;
        if install.is_truthy()? {
            return install.getattr("root");
        }
    }
    Ok(launch.py().None().into_bound(launch.py()))
}

#[pyfunction]
fn launch_game_route<'py>(
    launch: &Obj<'py>,
    windows: bool,
    build: &Obj<'py>,
    args: &Obj<'py>,
    paths: &Obj<'py>,
    wine: &Obj<'py>,
    folder: &Obj<'py>,
    direct: &Obj<'py>,
    watch: &Obj<'py>,
    start: &Obj<'py>,
    steam: &Obj<'py>,
    report: &Obj<'py>,
    say: &Obj<'py>,
) -> PyResult<(bool, Obj<'py>, Obj<'py>)> {
    let py = launch.py();
    let none = || py.None().into_bound(py);
    if !launch.is_none() && launch.getattr("mode")?.eq("direct")? {
        return Ok((true, direct.call0()?, none()));
    }
    // Only outside-library folders selected by the player should suppress
    // the native Windows Steam handoff when no explicit mode was supplied.
    let own = if launch.is_none() {
        let saved = paths.call_method0("saved_game_dir")?;
        if saved.is_truthy()?
            && !paths
                .call_method1("in_steam_library", (&saved,))?
                .is_truthy()?
        {
            saved
        } else {
            none()
        }
    } else if launch.getattr("mode")?.eq("folder")? {
        chosen(launch)?
    } else {
        none()
    };
    match core::route(
        windows,
        !windows && build.eq("proton")?,
        args.is_truthy()?,
        own.is_truthy()?,
        || wine.call0()?.is_truthy(),
    )? {
        core::Route::WatchSteam => return Ok((true, watch.call0()?, none())),
        core::Route::WindowsLauncher => {
            let mut dir = if own.is_truthy()? {
                own.clone()
            } else {
                chosen(launch)?
            };
            if !dir.is_truthy()? {
                dir = folder.call0()?;
            }
            if dir.is_truthy()? {
                let line = PyString::new(py, "starting ({})").call_method1("format", (&dir,))?;
                report.call1((line,))?;
                match start.call1((dir,)) {
                    Ok(process) => return Ok((true, process, none())),
                    Err(e) if e.is_instance_of::<PyOSError>(py) => {
                        let line = PyString::new(py, "could not start it ({}); asking Steam")
                            .call_method1("format", (e.value(py),))?;
                        say.call1((line,))?;
                    }
                    Err(e) => return Err(e),
                }
            }
        }
        core::Route::Proton => {
            report.call1(("starting through Steam (the Windows build, Proton)",))?;
            steam.call1((args,))?;
            return Ok((true, none(), none()));
        }
        core::Route::Native => (),
    }
    // A native Linux start or a failed Windows request continues through
    // the existing host path with the selected folder, if any.
    Ok((false, none(), own))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_ROUTE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_steam_command, m)?)?;
    m.add_function(wrap_pyfunction!(launch_game_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(launch_game_route, m)?)?;
    Ok(())
}
