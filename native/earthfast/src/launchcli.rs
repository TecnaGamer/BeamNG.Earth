//! Launcher argument declarations and terminal policy. Delegate tokenization,
//! abbreviations, error rendering and help width to the same argparse host.
mod core;
use core::{Kind, Output};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launch_cli_parse<'py>(
    argparse: &Obj<'py>,
    wait_seconds: &Obj<'py>,
    argv: &Obj<'py>,
    game_options: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = argparse.py();
    let kw = PyDict::new(py);
    kw.set_item("description", core::DESCRIPTION)?;
    let parser = argparse.call_method("ArgumentParser", (), Some(&kw))?;
    let add = parser.getattr("add_argument")?;
    let mut flags = core::ARGUMENTS.iter();
    while let Some((flag, kind, help)) = flags.next() {
        kw.clear();
        match kind {
            // Keep the game-picker flags declared together in the public argparse adapter.
            Kind::Switch if *flag == "--choose-game" => {
                let Some(("--launch", Kind::Launch, launch_help)) = flags.next() else {
                    return Err(pyo3::exceptions::PyRuntimeError::new_err(
                        "missing --launch",
                    ));
                };
                let launch = game_options.call1((&parser, help, launch_help))?;
                if !launch
                    .getattr("choices")?
                    .eq(PyList::new(py, core::LAUNCH)?)?
                {
                    return Err(pyo3::exceptions::PyRuntimeError::new_err(
                        "launcher and native game modes differ",
                    ));
                }
                continue;
            }
            Kind::Switch => kw.set_item("action", "store_true")?,
            Kind::BeamMpWait => {
                kw.set_item("type", wait_seconds)?;
                kw.set_item("default", 30.0)?;
                kw.set_item("metavar", "SECONDS")?;
            }
            Kind::Path => kw.set_item("metavar", "PATH")?,
            Kind::Launch => {
                return Err(pyo3::exceptions::PyRuntimeError::new_err(
                    "missing --choose-game",
                ));
            }
            Kind::Text => (),
            Kind::Build(name) => {
                kw.set_item("dest", "build")?;
                kw.set_item("action", "store_const")?;
                kw.set_item("const", name)?;
            }
            Kind::Graphics => {
                kw.set_item("default", "")?;
                kw.set_item("choices", PyList::new(py, core::GRAPHICS)?)?;
            }
            Kind::Gpu => {
                kw.set_item("default", "auto")?;
                kw.set_item("choices", PyList::new(py, core::GPU)?)?;
                kw.set_item("metavar", "MODE")?;
            }
            Kind::Remainder => kw.set_item("nargs", argparse.getattr("REMAINDER")?)?,
            Kind::Language => kw.set_item("metavar", "LOCALE")?,
        }
        kw.set_item("help", help)?;
        add.call((flag,), Some(&kw))?;
        if *flag == "--beammp-launcher" {
            kw.clear();
            kw.set_item("metavar", "OWNER/NAME")?;
            kw.set_item("help", core::ALLOW_ADDON_HELP)?;
            add.call(("--allow-addon",), Some(&kw))?;
        }
    }
    parser.call_method1("parse_args", (argv,))
}

#[pyfunction]
fn launch_cli_configure(
    args: &Obj<'_>,
    configure: &Obj<'_>,
    language_folder: &Obj<'_>,
    windows: bool,
    sys: &Obj<'_>,
    console: &Obj<'_>,
    terminal: &Obj<'_>,
    log: &Obj<'_>,
) -> PyResult<bool> {
    let language = args.getattr("language")?;
    let kwargs = PyDict::new(args.py());
    kwargs.set_item("game", language_folder.call1((args,))?)?;
    configure.call((language,), Some(&kwargs))?;
    let output = core::output(
        windows,
        || {
            let stdout = sys.getattr("stdout")?;
            Ok::<bool, PyErr>(stdout.is_truthy()? && stdout.call_method0("isatty")?.is_truthy()?)
        },
        || Ok(!args.getattr("no_terminal")?.is_truthy()? && terminal.call0()?.is_truthy()?),
    )?;
    match output {
        Output::Reopened => return Ok(false),
        Output::Windows => {
            console.call0()?;
        }
        Output::Current => (),
        Output::File => {
            log.call0()?;
        }
    }
    Ok(true)
}

#[pyfunction]
fn launch_cli_failure(
    code: &Obj<'_>,
    fatal: bool,
    own_window: &Obj<'_>,
    pause: &Obj<'_>,
    problem: &Obj<'_>,
    translate: &Obj<'_>,
) -> PyResult<()> {
    if (fatal || (!code.is_none() && !code.eq(0)?)) && own_window.call0()?.is_truthy()? {
        if fatal {
            problem.call1((translate.call1(("launcher.fatal",))?,))?;
        }
        pause.call1((translate.call1(("launcher.close",))?,))?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_CLI_ABI", 2)?;
    m.add_function(wrap_pyfunction!(launch_cli_parse, m)?)?;
    m.add_function(wrap_pyfunction!(launch_cli_configure, m)?)?;
    m.add_function(wrap_pyfunction!(launch_cli_failure, m)?)?;
    Ok(())
}
