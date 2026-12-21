//! Launch preflight. Keep OS discovery, storage, UI and server parsing at
//! their existing host boundaries. Never install or start anything here.
mod core;
use pyo3::exceptions::PyAttributeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use pyo3::IntoPyObjectExt;

type Obj<'py> = Bound<'py, PyAny>;
type Preflight<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn empty_options(py: Python<'_>) -> PyResult<Obj<'_>> {
    (PyDict::new(py), PyList::empty(py), PyList::empty(py)).into_bound_py_any(py)
}

fn report<'py>(
    row: &Obj<'py>,
    translate: &Obj<'py>,
    label: &str,
    value: &Obj<'py>,
) -> PyResult<()> {
    row.call1((translate.call1((label,))?, value))?;
    Ok(())
}

#[pyfunction]
fn launch_preflight<'py>(
    args: &Obj<'py>,
    windows: bool,
    linux_build: &Obj<'py>,
    user_folder: &Obj<'py>,
    compat_tool: &Obj<'py>,
    options: &Obj<'py>,
    steam_path: &Obj<'py>,
    same_dir: &Obj<'py>,
    split: &Obj<'py>,
    gpu: &Obj<'py>,
    environ: &Obj<'py>,
    row: &Obj<'py>,
    translate: &Obj<'py>,
) -> PyResult<Preflight<'py>> {
    let py = args.py();
    let given = args.getattr("user_dir")?;
    let source = core::source(windows, given.is_truthy()?);
    let native = || PyString::new(py, "native").into_any();
    let (build, mut user) = match source {
        core::Source::Explicit => {
            let build = args.getattr("build")?;
            (if build.is_truthy()? { build } else { native() }, given)
        }
        core::Source::Windows => (native(), user_folder.call0()?),
        core::Source::Linux => linux_build
            .call1((args.getattr("build")?,))?
            .extract::<(Obj<'py>, Obj<'py>)>()?,
    };
    let tool = if source == core::Source::Linux {
        compat_tool.call0()?
    } else {
        py.None().into_bound(py)
    };
    let proton = build.eq("proton")?;
    let folder = "launcher.label.gameFolder";
    if source.use_steam_path(proton) {
        let own = steam_path.call1((options.call0()?,))?;
        if own.is_truthy()? && !same_dir.call1((&own, &user))?.is_truthy()? {
            let note = PyString::new(py, "{}  (your Steam launch options' -userpath)")
                .call_method1("format", (&own,))?;
            report(row, translate, folder, &note)?;
            user = own;
        }
    }
    let steam_args = if windows {
        empty_options(py)?
    } else {
        // The Steam command line may change during discovery. As in the
        // launcher, split the current line immediately before GPU planning.
        let line = options.call0()?;
        let parts = if line.is_truthy()? {
            let parts = split.call1((&line,))?;
            for item in parts.try_iter()? {
                if item?.is_truthy()? {
                    report(row, translate, "launcher.label.steamOptions", &line)?;
                    break;
                }
            }
            parts
        } else {
            empty_options(py)?
        };
        // Steam's explicit GPU choices affect planning. Only the calculated
        // additions are inherited by both the server and the game.
        let choices = PyDict::new(py);
        choices.call_method1("update", (environ,))?;
        choices.call_method1("update", (parts.get_item(0)?,))?;
        let kw = PyDict::new(py);
        kw.set_item("environ", choices)?;
        let (env, note) = gpu
            .call((args.getattr("gpu")?,), Some(&kw))?
            .extract::<(Obj<'py>, Obj<'py>)>()?;
        if env.is_truthy()? {
            environ.call_method1("update", (env,))?;
        }
        if note.is_truthy()? {
            row.call1(("GPU", note))?;
        }
        parts
    };
    let suffix = if proton {
        "  (the Windows build, Proton)"
    } else {
        ""
    };
    let message = if tool.is_truthy()? {
        PyString::new(py, "{}{}  (Steam compatibility tool: {})")
            .call_method1("format", (&user, suffix, tool))?
    } else if proton {
        user.add(suffix)?
    } else {
        user.clone()
    };
    report(row, translate, folder, &message)?;
    // Use the same forwarded options for validation and the eventual launch.
    let mut extra = args.getattr("extra")?;
    if let Ok(list) = extra.cast::<PyList>() {
        if !list.is_empty() && list.get_item(0)?.eq("--")? {
            extra = list.get_slice(1, list.len()).into_any();
        }
    }
    Ok((build, user, steam_args, extra))
}

fn game_folder<'py>(
    args: &Obj<'py>,
    paths: &Obj<'py>,
    say: &Obj<'py>,
    row: &Obj<'py>,
    translate: &Obj<'py>,
) -> PyResult<()> {
    let py = args.py();
    let path = match args.getattr("game_dir") {
        Ok(v) if v.is_truthy()? => v,
        Ok(_) => return Ok(()),
        Err(e) if e.is_instance_of::<PyAttributeError>(py) => return Ok(()),
        Err(e) => return Err(e),
    };
    let label = "launcher.label.game";
    if core::reset_folder(&path.cast::<PyString>()?.to_string_lossy()) {
        paths.call_method1("set_game_dir", ("default",))?;
        report(
            row,
            translate,
            label,
            &PyString::new(py, "found as before (the chosen folder forgotten)").into_any(),
        )?;
    } else if paths.call_method1("set_game_dir", (&path,))?.is_truthy()? {
        let msg = PyString::new(py, "{} (kept for the next starts)")
            .call_method1("format", (paths.call_method0("saved_game_dir")?,))?;
        report(row, translate, label, &msg)?;
    } else {
        let msg = PyString::new(py, "  --game-dir: BeamNG.drive is not in {}")
            .call_method1("format", (path,))?;
        say.call1((msg,))?;
    }
    Ok(())
}

#[pyfunction]
fn launch_resolution<'py>(
    args: &Obj<'py>,
    user: &Obj<'py>,
    build: &Obj<'py>,
    wine: &Obj<'py>,
    served: &Obj<'py>,
    output: &Obj<'py>,
    exit: &Obj<'py>,
    check_running: &Obj<'py>,
    paths: &Obj<'py>,
    say: &Obj<'py>,
    row: &Obj<'py>,
    translate: &Obj<'py>,
    resolve: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = args.py();
    let refused = served.getattr("refused")?;
    if !refused.is_none() {
        // A help request or refused option must finish before querying the
        // game, saving a folder, prompting, installing, or starting a server.
        let kw = PyDict::new(py);
        kw.set_item(
            "end",
            core::refusal_end(refused.call_method1("endswith", ("\n",))?.is_truthy()?),
        )?;
        output.call((refused,), Some(&kw))?;
        exit.call1((served.getattr("status")?,))?;
    }
    let running = check_running.call0()?;
    game_folder(args, paths, say, row, translate)?;
    let kw = PyDict::new(py);
    kw.set_item(
        "can_ask",
        core::can_ask(
            args.getattr("no_game")?.is_truthy()?,
            running.is_truthy()?,
            wine.is_truthy()?,
        ),
    )?;
    let launch = resolve.call((args, user, build), Some(&kw))?;
    Ok((running, launch))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_FLIGHT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_preflight, m)?)?;
    m.add_function(wrap_pyfunction!(launch_resolution, m)?)?;
    Ok(())
}
