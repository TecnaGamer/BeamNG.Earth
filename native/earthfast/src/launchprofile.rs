//! Supervisor-side argv and profile handling. Keep earthd's parser as the
//! sole authority for converters, abbreviations, help and error diagnostics.
mod core;
use pyo3::exceptions::{PyAttributeError, PyException};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn launch_profile_default(testing: bool, env: &Obj<'_>, allowed: &Obj<'_>) -> PyResult<bool> {
    core::default_telemetry(testing, || allowed.call1(("on", false, env))?.extract())
}

#[pyfunction]
fn launch_profile<'py>(
    user: &Obj<'py>,
    options: &Obj<'py>,
    root: &Obj<'py>,
    windows: bool,
    cwd: &Obj<'py>,
    join: &Obj<'py>,
    ntpath: &Obj<'py>,
    parser: &Obj<'py>,
    refused: &Obj<'py>,
    cache_error: &Obj<'py>,
    schema: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = user.py();
    let own = if user.is_truthy()? {
        join.call1((cwd.call0()?, user))?
    } else {
        user.clone()
    };
    let reject = |text: Obj<'py>, status: Obj<'py>| {
        PyTuple::new(
            py,
            [
                own.clone(),
                py.None().into_bound(py),
                py.None().into_bound(py),
                text,
                status,
            ],
        )
    };
    let parse = || -> PyResult<Obj<'py>> {
        let argv = PyList::empty(py);
        argv.append("--user-dir")?;
        argv.append(&own)?;
        for value in options.try_iter()? {
            argv.append(value?.str()?)?;
        }
        let parsed = parser.call_method1("parse_args", (argv,))?;
        let cache = parsed.getattr("cache_dir")?;
        if !cache.is_none() {
            match cache_error.call1((cache,)) {
                Ok(problem) if problem.is_truthy()? => {
                    parser.call_method1("error", (format!("--cache-dir: {problem}"),))?;
                }
                Err(e) if !e.is_instance_of::<PyException>(py) => return Err(e),
                _ => {}
            }
        }
        let layout = schema.call_method1("layout_problem", (&parsed, schema.getattr("LIGHT")?))?;
        if layout.is_truthy()? {
            parser.call_method1("error", (layout,))?;
        }
        Ok(parsed)
    };
    let args = match parse() {
        Ok(v) => v,
        Err(e) if e.is_instance(py, refused) => {
            let values = e.value(py).getattr("args")?;
            return reject(values.get_item(0)?, values.get_item(1)?);
        }
        Err(e) if e.is_instance_of::<PyException>(py) => {
            let kind = e.get_type(py).getattr("__name__")?;
            let text = format!("earthd: error: {kind}: {}\n", e.value(py));
            return reject(
                text.into_pyobject(py)?.into_any(),
                1i32.into_pyobject(py)?.into_any(),
            );
        }
        Err(e) => return Err(e),
    };
    let profile = core::resolve(
        windows,
        user,
        args.getattr("user_dir")?,
        |raw| -> PyResult<bool> {
            Ok(raw.is_truthy()?
                && ntpath
                    .call_method1("splitdrive", (raw,))?
                    .get_item(0)?
                    .is_truthy()?
                && !ntpath.call_method1("isabs", (raw,))?.is_truthy()?)
        },
        |selected| {
            if selected.is_truthy()? {
                join.call1((root, selected))
            } else {
                Ok(selected)
            }
        },
    )?;
    match profile {
        core::Profile::DriveRelative(path) => {
            let text=format!("earthd: error: --user-dir {path}: a folder relative to a drive's current folder; give the full path\n");
            reject(
                text.into_pyobject(py)?.into_any(),
                2i32.into_pyobject(py)?.into_any(),
            )
        }
        core::Profile::Served(path) => PyTuple::new(
            py,
            [
                own,
                path,
                args,
                py.None().into_bound(py),
                py.None().into_bound(py),
            ],
        ),
    }
}

#[pyfunction]
fn launch_profile_reports(
    parsed: &Obj<'_>,
    env: &Obj<'_>,
    base: &Obj<'_>,
    allowed: &Obj<'_>,
) -> PyResult<bool> {
    if parsed.is_none() {
        return Ok(false);
    }
    let py = parsed.py();
    let read = |name: &str, default: Py<PyAny>| match parsed.getattr(name) {
        Err(e) if e.is_instance_of::<PyAttributeError>(py) => Ok(default.into_bound(py)),
        result => result,
    };
    let telemetry = read("telemetry", py.None())?;
    let offline = read(
        "offline",
        false.into_pyobject(py)?.to_owned().into_any().unbind(),
    )?;
    let environment = if env.is_none() {
        base.call0()?
    } else {
        env.clone()
    };
    allowed.call1((telemetry, offline, environment))?.extract()
}

#[pyfunction]
fn launch_profile_options<'py>(
    user: &Obj<'py>,
    recommended: &Obj<'py>,
    extra: &Obj<'py>,
    telemetry: &Obj<'py>,
    default: &Obj<'py>,
    parse: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let options = recommended.call_method0("copy")?;
    options.call_method1("extend", (extra,))?;
    let profile = parse.call1((user, &options))?;
    if profile.getattr("refused")?.is_none() {
        let enabled = if telemetry.is_none() {
            default.call0()?.is_truthy()?
        } else {
            telemetry.is_truthy()?
        };
        let args = profile.getattr("args")?;
        if core::append_telemetry(
            enabled,
            args.getattr("offline")?.is_truthy()?,
            !args.getattr("telemetry")?.is_none(),
        ) {
            // This one store option has no converter or dependent defaults.
            // Update the fresh namespace together with the outgoing argv,
            // avoiding a second parser build and all its converters.
            options.call_method1("append", ("--telemetry",))?;
            options.call_method1("append", ("on",))?;
            args.setattr("telemetry", "on")?;
        }
    }
    Ok((profile, options))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_PROFILE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_profile_default, m)?)?;
    m.add_function(wrap_pyfunction!(launch_profile, m)?)?;
    m.add_function(wrap_pyfunction!(launch_profile_reports, m)?)?;
    m.add_function(wrap_pyfunction!(launch_profile_options, m)?)?;
    Ok(())
}
