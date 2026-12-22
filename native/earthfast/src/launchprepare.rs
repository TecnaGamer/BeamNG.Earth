//! World-server command and environment preparation. Existing childenv adapters
//! own the host's key folding and overlay behavior, including Windows aliases.
mod core;
use pyo3::exceptions::{PyException, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn prepare_server_command<'py>(
    parsed: &Obj<'py>,
    options: &Obj<'py>,
    executable: &Obj<'py>,
    script: &Obj<'py>,
) -> PyResult<(Obj<'py>, Bound<'py, PyList>)> {
    let refused = parsed.getattr("refused")?;
    if !refused.is_none() {
        let reason = refused.call_method0("strip")?;
        return Err(PyRuntimeError::new_err(format!(
            "the world server's options are refused: {reason}"
        )));
    }
    let argv = PyList::empty(parsed.py());
    argv.append(executable)?;
    if !script.is_none() {
        argv.append(script)?;
    }
    argv.append("--server")?;
    argv.append("--user-dir")?;
    argv.append(parsed.getattr("user_dir")?)?;
    argv.call_method1("extend", (options,))?;
    Ok((parsed.getattr("profile")?, argv))
}

fn optional<'py>(value: &Obj<'py>) -> Option<Obj<'py>> {
    (!value.is_none()).then(|| value.clone())
}

// Missing game discovery or settings support never prevents a start. Do not
// swallow KeyboardInterrupt, SystemExit or other BaseException subclasses.
fn best_effort<T>(py: Python<'_>, value: PyResult<T>) -> PyResult<Option<T>> {
    match value {
        Ok(v) => Ok(Some(v)),
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn prepare_server_env<'py>(
    user: &Obj<'py>,
    read: &Obj<'py>,
    running: &Obj<'py>,
    times: &Obj<'py>,
    child: &Obj<'py>,
    environ: &Obj<'py>,
    linux: bool,
    game_dir: &Obj<'py>,
    settings: &Obj<'py>,
    serialize: &Obj<'py>,
    square: &Obj<'py>,
    experimental: &Obj<'py>,
    ground: &Obj<'py>,
    pid: &Obj<'py>,
    snapshot_key: &str,
    unreadable: &Obj<'py>,
    restart: &Obj<'py>,
    cliffs: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = child.py();
    let env = child.call_method1("canonical", (environ,))?;
    if linux {
        env.call_method1("setdefault", ("DISABLE_GAMESCOPE_WSI", "1"))?;
    }
    best_effort(
        py,
        game_dir.call0().and_then(|folder| {
            if folder.is_truthy()? {
                env.set_item("BNGEARTH_GAME_DIR", folder.str()?)?;
            }
            Ok(())
        }),
    )?;
    if let Some(value) = core::running(optional(running).map(|v| v.is_truthy()).transpose()?) {
        env.set_item("BNGEARTH_GAME_AT_START", value)?;
    }
    let view = if read.is_none() {
        settings.call1((user,))?
    } else {
        read.clone()
    };
    let data = view.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    if data.len() < 2 {
        return Err(PyValueError::new_err(format!(
            "not enough values to unpack (expected at least 2, got {})",
            data.len()
        )));
    }
    let frozen = data.get(3).and_then(optional);
    let snapshot = core::snapshot(
        data[0].clone(),
        data[1].is_truthy()?,
        data.get(2).and_then(optional),
        |map| {
            let encoded = serialize
                .call1((map,))
                .and_then(|v| v.extract::<(Obj<'py>, bool)>());
            Ok::<_, PyErr>(best_effort(py, encoded)?.and_then(|(text, fits)| fits.then_some(text)))
        },
        || {
            (
                PyDict::new(py).into_any(),
                PyString::new(py, "{}").into_any(),
            )
        },
    )?;
    if !env
        .call_method1("get", ("BNGE_GROUND_SQUARE",))?
        .is_truthy()?
    {
        let value = square.call1((user, &snapshot.settings))?;
        if value.is_truthy()? {
            env.set_item("BNGE_GROUND_SQUARE", value)?;
        }
    }
    experimental.call1((user, &env, &snapshot.settings))?;
    ground.call1((user, &env, &snapshot.settings))?;
    // Publish owned fields last. Neither a developer override nor a Windows
    // spelling alias may change the parent or hand the child a second view.
    let overlay = environ.call_method1("get", ("BNGE_SERVER_ENV", ""))?;
    child.call_method1("overlay", (&env, overlay))?;
    child.call_method1("put", (&env, "BNGEARTH_PARENT", pid.call0()?.str()?))?;
    child.call_method1("put", (&env, snapshot_key, &snapshot.text))?;
    if !snapshot.readable {
        unreadable.call0()?;
    }
    restart.call1((user, &env, times, &snapshot.settings))?;
    let frozen_env = cliffs.call0().and_then(|module| {
        if let Some(choice) = frozen {
            child.call_method1("put", (&env, module.getattr("CHOICES_ENV")?, choice))?;
            Ok(env.clone())
        } else {
            module.call_method1("frozen_env", (&env, &snapshot.settings))
        }
    });
    let ready = match best_effort(py, frozen_env)? {
        Some(prepared) => prepared,
        None => {
            child.call_method1("put", (&env, "BNGEARTH_CLIFF_CHOICES", "{}"))?;
            env
        }
    };
    child.call_method1("canonical", (ready,))
}

#[pyfunction]
fn prepare_server_assets(
    env: &Obj<'_>,
    args: &Obj<'_>,
    child: &Obj<'_>,
    offline_key: &str,
    release: &Obj<'_>,
    normalize: &Obj<'_>,
    fallback: &Obj<'_>,
    prepare: &Obj<'_>,
) -> PyResult<()> {
    let mode = env
        .call_method1("get", ("BNE_CLIFFS", "off"))?
        .call_method0("strip")?
        .call_method0("lower")?;
    core::prepare(
        core::cliffs_enabled(&mode.cast::<PyString>()?.to_string_lossy()),
        || {
            // The server already parsed and validated the exact argument. An
            // explicit value may itself start with "--", or even be empty.
            let given = args.getattr("cache_dir")?;
            let cache = if given.is_none() {
                fallback.call0()?
            } else {
                normalize.call1((given,))?
            };
            child.call_method1("put", (env, "BNGE_CACHE_DIR", cache))?;
            if args.getattr("offline")?.is_truthy()? {
                child.call_method1("put", (env, offline_key, "1"))?;
            }
            Ok(())
        },
        || prepare.call1((env,)).map(|_| ()),
        || {
            env.call_method1("pop", (offline_key, env.py().None()))
                .map(|_| ())
        },
        || {
            if release.is_truthy()? {
                child.call_method1("put", (env, "BNGE_OVERTURE_RELEASE", release))?;
            }
            Ok(())
        },
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_PREPARE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(prepare_server_command, m)?)?;
    m.add_function(wrap_pyfunction!(prepare_server_env, m)?)?;
    m.add_function(wrap_pyfunction!(prepare_server_assets, m)?)?;
    Ok(())
}
