//! One launcher generation's settings publication. Keep file, localization,
//! installation and host-specific environment adapters lazy and injectable.
mod core;
use pyo3::exceptions::{PyException, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Obj<'py> = Bound<'py, PyAny>;

// Only an ordinary Exception selects a fallback. Preserve interrupts and exits.
fn ordinary(py: Python<'_>, e: PyErr) -> PyResult<PyErr> {
    if e.is_instance_of::<PyException>(py) {
        Ok(e)
    } else {
        Err(e)
    }
}
fn optional<T>(py: Python<'_>, value: PyResult<T>) -> PyResult<Option<T>> {
    match value {
        Ok(v) => Ok(Some(v)),
        Err(e) => ordinary(py, e).map(|_| None),
    }
}

#[pyfunction]
fn launch_start_settings<'py>(
    user: &Obj<'py>,
    experiments: &Obj<'py>,
    cpu: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool, Obj<'py>)> {
    let py = user.py();
    let result = (|| {
        let exp = experiments.call0()?;
        let pin = cpu.call0()?;
        core::read_snapshot(
            || {
                let data = exp.call_method1("read_settings", (user,))?;
                Ok::<_, PyErr>(data.is_instance_of::<PyDict>().then_some(data))
            },
            |data| {
                let (text, fits) = pin
                    .call_method1("snapshot_text", (data,))?
                    .extract::<(Obj<'py>, bool)>()?;
                Ok(fits.then_some(text))
            },
        )
    })();
    Ok(match optional(py, result)?.flatten() {
        Some((data, text)) => (data, true, text),
        None => (
            PyDict::new(py).into_any(),
            false,
            PyString::new(py, "{}").into_any(),
        ),
    })
}

fn with_data<'py>(
    module: &Obj<'py>,
    method: &str,
    user: &Obj<'py>,
    settings: &Obj<'py>,
    env: Option<&Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let kw = PyDict::new(user.py());
    kw.set_item("d", settings)?;
    match env {
        Some(env) => module.call_method(method, (env, user), Some(&kw)),
        None => module.call_method(method, (user,), Some(&kw)),
    }
}

#[pyfunction]
fn launch_ground_square<'py>(
    user: &Obj<'py>,
    settings: &Obj<'py>,
    cpu: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    optional(
        user.py(),
        cpu.call0().and_then(|pin| {
            with_data(&pin, "player_settings", user, settings, None)?
                .call_method1("get", ("ground_square",))
        }),
    )
}

fn detail<'py>(py: Python<'py>, e: &PyErr) -> PyResult<Obj<'py>> {
    PyString::new(py, "{}: {}")
        .call_method1("format", (e.get_type(py).getattr("__name__")?, e.value(py)))
}

fn diagnostic(say: &Obj<'_>, translate: &Obj<'_>, key: &str, e: &PyErr) -> PyResult<()> {
    let py = say.py();
    let kw = PyDict::new(py);
    kw.set_item("detail", detail(py, e)?)?;
    say.call1((translate.call((key,), Some(&kw))?,))?;
    Ok(())
}

fn defaults<'py>(env: &Obj<'py>, experiments: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = env.py();
    let exp = experiments.call0()?;
    exp.call_method1("apply_defaults", (env,))?;
    let ids = PyList::empty(py);
    for id in exp.call_method1("chosen", (PyDict::new(py),))?.try_iter()? {
        let id = id?;
        if exp.call_method1("env_effective", (env, &id))?.is_truthy()? {
            ids.append(id)?;
        }
    }
    Ok(ids.into_any())
}

#[pyfunction]
fn launch_experiments<'py>(
    user: &Obj<'py>,
    env: &Obj<'py>,
    settings: &Obj<'py>,
    experiments: &Obj<'py>,
    say: &Obj<'py>,
    translate: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = env.py();
    match experiments
        .call0()
        .and_then(|exp| with_data(&exp, "apply", user, settings, Some(env)))
    {
        Ok(ids) => {
            if ids.is_truthy()? {
                let names = PyString::new(py, ", ").call_method1("join", (&ids,))?;
                let message = PyString::new(py, "Experimental features on (the settings page): {}")
                    .call_method1("format", (names,))?;
                say.call1((message,))?;
            }
            Ok(ids)
        }
        Err(e) => {
            diagnostic(
                say,
                translate,
                "launcher.settings.experimentsDefault",
                &ordinary(py, e)?,
            )?;
            match defaults(env, experiments) {
                Ok(ids) => Ok(ids),
                Err(e) => {
                    diagnostic(
                        say,
                        translate,
                        "launcher.settings.experimentsOff",
                        &ordinary(py, e)?,
                    )?;
                    Ok(PyList::empty(py).into_any())
                }
            }
        }
    }
}

fn resolve<'py>(exp: &Obj<'py>, user: &Obj<'py>, settings: &Obj<'py>) -> PyResult<Obj<'py>> {
    if settings.is_none() {
        exp.call_method1("read_settings", (user,))
    } else {
        Ok(settings.clone())
    }
}

#[pyfunction]
fn launch_ground_source<'py>(
    user: &Obj<'py>,
    env: &Obj<'py>,
    settings: &Obj<'py>,
    experiments: &Obj<'py>,
    restart: &Obj<'py>,
    say: &Obj<'py>,
    translate: &Obj<'py>,
) -> PyResult<()> {
    let py = env.py();
    let result = (|| {
        let exp = experiments.call0()?;
        restart
            .call0()?
            .call_method1("apply_ground_source", (env, resolve(&exp, user, settings)?))
    })();
    let name = "BNE_GEN_GROUND";
    if let Err(e) = result {
        let e = ordinary(py, e)?;
        let value = env.call_method1("get", (name,))?;
        let key = if value.is_truthy()? {
            let mode = value.call_method0("strip")?.call_method0("lower")?;
            core::ground_fallback(&mode.cast::<PyString>()?.to_string_lossy())
        } else {
            core::ground_fallback("")
        };
        return diagnostic(say, translate, key, &e);
    }
    if env.call_method1("get", (name,))?.is_truthy()? {
        let message = PyString::new(py, "Ground: BNE_GEN_GROUND={}")
            .call_method1("format", (env.get_item(name)?,))?;
        say.call1((message,))?;
    }
    Ok(())
}

#[pyfunction]
fn launch_restart_marks<'py>(
    user: &Obj<'py>,
    env: &Obj<'py>,
    times: &Obj<'py>,
    settings: &Obj<'py>,
    experiments: &Obj<'py>,
    restart: &Obj<'py>,
    base: &Obj<'py>,
    clear: &Obj<'py>,
    say: &Obj<'py>,
) -> PyResult<()> {
    let py = env.py();
    core::publish(
        || {
            let exp = experiments.call0()?;
            let supervisor = restart.call0()?.getattr("supervisor_env")?;
            let data = resolve(&exp, user, settings)?;
            let kw = PyDict::new(py);
            kw.set_item("base_env", base.call0()?)?;
            kw.set_item("times", times)?;
            supervisor.call((env, data), Some(&kw))?;
            Ok(())
        },
        |e: &PyErr| e.is_instance_of::<PyException>(py),
        || clear.call1((env,)).map(|_| ()),
        |e| {
            let message = PyString::new(py, "(the restart button is off: {})")
                .call_method1("format", (detail(py, &e)?,))?;
            say.call1((message,))?;
            Ok(())
        },
    )
}

#[pyfunction]
fn launch_clear_marks(env: &Obj<'_>, keys: &Obj<'_>) -> PyResult<()> {
    for key in keys.try_iter()? {
        env.call_method1("pop", (key?, env.py().None()))?;
    }
    Ok(())
}

#[pyfunction]
fn launch_restart_extra<'py>(
    own: &Obj<'py>,
    first: &Obj<'py>,
    profile: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = own.py();
    let strings = PyList::empty(py);
    for item in own.try_iter()? {
        strings.append(item?.str()?)?;
    }
    let parsed = profile.call1(("", strings))?;
    let refused = !parsed.getattr("refused")?.is_none();
    let explicit = !refused && !parsed.getattr("args")?.getattr("cache_dir")?.is_none();
    if !core::refresh_cache(refused, explicit) {
        return Ok(first.clone());
    }
    let cache = match cache_dir.call1((py.None(),)) {
        Ok(path) => path,
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(first.clone()),
        Err(e) => return Err(e),
    };
    let args = PyList::empty(py);
    if cache.is_truthy()? {
        args.append("--cache-dir")?;
        args.append(cache)?;
    }
    args.call_method1("extend", (own,))?;
    Ok(args.into_any())
}

#[pyfunction]
fn launch_base_env<'py>(child: &Obj<'py>, environ: &Obj<'py>) -> PyResult<Obj<'py>> {
    let env = child.call_method1("canonical", (environ,))?;
    child.call_method1(
        "overlay",
        (env, environ.call_method1("get", ("BNGE_SERVER_ENV", ""))?),
    )
}

#[pyfunction]
fn launch_install_env<'py>(
    user: &Obj<'py>,
    settings: &Obj<'py>,
    served: &Obj<'py>,
    freeze: &Obj<'py>,
    base: &Obj<'py>,
    offline_key: &str,
) -> PyResult<Obj<'py>> {
    let kw = PyDict::new(user.py());
    kw.set_item("env", base.call0()?)?;
    let env = freeze.call((user, settings), Some(&kw))?;
    let args = served.getattr("args")?;
    if !args.is_none() && args.getattr("offline")?.is_truthy()? {
        // Never add a preparation-only override to the shared frozen environment.
        let copy = PyDict::new(user.py());
        copy.call_method1("update", (env,))?;
        copy.set_item(offline_key, "1")?;
        Ok(copy.into_any())
    } else {
        Ok(env)
    }
}

#[pyfunction]
fn launch_first_start<'py>(
    user: &Obj<'py>,
    served: &Obj<'py>,
    read: &Obj<'py>,
    install: &Obj<'py>,
    choices: &Obj<'py>,
) -> PyResult<((Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>), Obj<'py>)> {
    let (settings, ok, text) =
        read.call1((served.getattr("profile")?,))?
            .extract::<(Obj<'py>, Obj<'py>, Obj<'py>)>()?;
    let env = install.call1((user, &settings, served))?;
    let frozen = env.call_method1("get", (choices.getattr("CHOICES_ENV")?,))?;
    Ok(((settings, ok, text, frozen), env))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_PUBLISH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_start_settings, m)?)?;
    m.add_function(wrap_pyfunction!(launch_ground_square, m)?)?;
    m.add_function(wrap_pyfunction!(launch_experiments, m)?)?;
    m.add_function(wrap_pyfunction!(launch_ground_source, m)?)?;
    m.add_function(wrap_pyfunction!(launch_restart_marks, m)?)?;
    m.add_function(wrap_pyfunction!(launch_clear_marks, m)?)?;
    m.add_function(wrap_pyfunction!(launch_restart_extra, m)?)?;
    m.add_function(wrap_pyfunction!(launch_base_env, m)?)?;
    m.add_function(wrap_pyfunction!(launch_install_env, m)?)?;
    m.add_function(wrap_pyfunction!(launch_first_start, m)?)?;
    Ok(())
}
