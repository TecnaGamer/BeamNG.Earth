//! Source start policy. Keep earthd's authoritative CLI parser and the app's
//! environment, cliff preparation and limiter adapters on both launch paths.
mod core;
use pyo3::{
    exceptions::PyException,
    prelude::*,
    types::{PyDict, PyList, PySlice},
};

#[pyfunction]
fn source_flag(help: &str, flag: &str) -> bool {
    core::supported(help, flag)
}

type Object<'py> = Bound<'py, PyAny>;
type Command<'py> = (
    Bound<'py, PyList>,
    Object<'py>,
    Bound<'py, PyList>,
    Vec<String>,
    Option<(Object<'py>, Object<'py>)>,
);

#[pyfunction]
fn source_command<'py>(
    api: &Object<'py>,
    executable: &Object<'py>,
    user: &Object<'py>,
    args: &Object<'py>,
    help: &str,
    telemetry: bool,
) -> PyResult<Command<'py>> {
    let py = api.py();
    let extra = py
        .get_type::<PyList>()
        .call1((args,))?
        .cast_into::<PyList>()?;
    if args.is_instance_of::<PyList>() && !extra.is_empty() && extra.get_item(0)?.eq("--")? {
        extra.del_item(0)?;
    }
    let (options, skipped) = core::options(help, api.getattr("RECOMMENDED")?.extract()?);
    let options = PyList::new(py, options)?;
    options.call_method1("extend", (&extra,))?;
    let parse = py.import("launcher")?.getattr("server_profile")?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("root", api.getattr("ROOT")?)?;
    let mut parsed = parse.call((user, &options), Some(&kwargs))?;
    if parsed.getattr("refused")?.is_none() && telemetry && core::supported(help, "--telemetry") {
        let flags = parsed.getattr("args")?;
        if !flags.getattr("offline")?.is_truthy()? && flags.getattr("telemetry")?.is_none() {
            options.append("--telemetry")?;
            options.append("on")?;
            parsed = parse.call((user, &options), Some(&kwargs))?;
        }
    }
    let refusal = parsed.getattr("refused")?;
    let failure = if refusal.is_none() {
        None
    } else {
        Some((refusal, parsed.getattr("status")?))
    };
    let cmd = PyList::empty(py);
    cmd.append(executable)?;
    cmd.append(api.getattr("EARTHD")?)?;
    cmd.append("--user-dir")?;
    cmd.append(parsed.getattr("user_dir")?)?;
    cmd.call_method1("extend", (&options,))?;
    Ok((cmd, parsed.getattr("profile")?, extra, skipped, failure))
}

const CHOICES: &str = "BNGEARTH_CLIFF_CHOICES";
const OFFLINE: &str = "BNGEARTH_PREP_OFFLINE";
const RELEASE: &str = "BNGE_OVERTURE_RELEASE";

#[pyfunction]
fn source_offline(env: &Bound<PyAny>, options: &Bound<PyAny>) -> PyResult<()> {
    let py = env.py();
    let args = py.get_type::<PyList>().call1((options,))?;
    let parsed = py
        .import("launcher")?
        .call_method1("server_profile", ("", args))?;
    if parsed.getattr("refused")?.is_none()
        && parsed.getattr("args")?.getattr("offline")?.is_truthy()?
    {
        py.import("childenv")?
            .call_method1("put", (env, OFFLINE, "1"))?;
    }
    Ok(())
}

#[pyfunction]
fn source_install(
    env: &Bound<PyDict>,
    child: &Bound<PyAny>,
    options: &Bound<PyAny>,
) -> PyResult<()> {
    env.set_item(CHOICES, child.call_method1("get", (CHOICES, "{}"))?)?;
    source_offline(env, options)
}

// Catch the same recoverable exceptions as the host, never Ctrl+C or SystemExit.
fn optional<T>(py: Python<'_>, result: PyResult<T>) -> PyResult<Option<T>> {
    match result {
        Ok(t) => Ok(Some(t)),
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn source_experiments<'py>(
    user: &Object<'py>,
    env: &Object<'py>,
    settings: &Object<'py>,
) -> PyResult<Object<'py>> {
    let py = env.py();
    let apply = || {
        let kwargs = PyDict::new(py);
        kwargs.set_item("d", settings)?;
        py.import("experimental")?
            .call_method("apply", (env, user), Some(&kwargs))
    };
    if let Some(ids) = optional(py, apply())? {
        return Ok(ids);
    }
    let defaults = || -> PyResult<_> {
        let exp = py.import("experimental")?;
        exp.call_method1("apply_defaults", (env,))?;
        let ids = PyList::empty(py);
        for key in exp.call_method1("chosen", (PyDict::new(py),))?.try_iter()? {
            let key = key?;
            if exp
                .call_method1("env_effective", (env, &key))?
                .is_truthy()?
            {
                ids.append(key)?;
            }
        }
        Ok(ids)
    };
    Ok(optional(py, defaults())?
        .unwrap_or_else(|| PyList::empty(py))
        .into_any())
}

#[pyfunction]
fn source_env<'py>(
    api: &Object<'py>,
    user: &Object<'py>,
    base: &Object<'py>,
    times: &Object<'py>,
    release: &Object<'py>,
) -> PyResult<(Object<'py>, Object<'py>)> {
    let py = api.py();
    let child = py.import("childenv")?;
    let env = child.call_method1("canonical", (base,))?;
    if release.is_truthy()? {
        child.call_method1("put", (&env, RELEASE, release))?;
    }
    // A failed, malformed or oversized read freezes the defaults. None would
    // permit later stages to reopen a newer file in the same generation.
    let reader = optional(py, py.import("experimental"))?;
    let input = match &reader {
        Some(exp) => optional(py, exp.call_method1("read_settings", (user,)))?,
        None => None,
    };
    let input = input
        .and_then(|x| x.cast_into::<PyDict>().ok())
        .unwrap_or_else(|| PyDict::new(py));
    let snapshot = || -> PyResult<bool> {
        let cpu = py.import("cpupin")?;
        let parts = cpu.call_method1("snapshot_text", (&input,))?;
        let fits = parts.get_item(1)?.is_truthy()?;
        child.call_method1(
            "put",
            (&env, cpu.getattr("SNAPSHOT_ENV")?, parts.get_item(0)?),
        )?;
        Ok(fits)
    };
    let settings = match optional(py, snapshot())? {
        Some(true) => input,
        Some(false) => PyDict::new(py),
        None => {
            child.call_method1("put", (&env, "BNGEARTH_SETTINGS_SNAPSHOT", "{}"))?;
            PyDict::new(py)
        }
    };
    let ids = api.call_method1("experimental_env", (user, &env, &settings))?;
    let supervise = || -> PyResult<()> {
        let sr = api.call_method0("_srvrestart")?;
        sr.call_method1("apply_ground", (&env, &settings))?;
        sr.call_method1("apply_ground_source", (&env, &settings))?;
        let kwargs = PyDict::new(py);
        kwargs.set_item("base_env", child.call_method1("canonical", (base,))?)?;
        kwargs.set_item("times", times)?;
        sr.call_method("supervisor_env", (&env, &settings), Some(&kwargs))?;
        Ok(())
    };
    if reader.is_none() || optional(py, supervise())?.is_none() {
        for key in [
            "BNGEARTH_RESTARTABLE",
            "BNGEARTH_START_SETTINGS",
            "BNGEARTH_RESTART_TIMES",
        ] {
            env.call_method1("pop", (key, py.None()))?;
        }
    }
    let freeze = || {
        py.import("cliffsettings")?
            .call_method1("frozen_env", (&env, &settings))
    };
    if let Some(frozen) = optional(py, freeze())? {
        return Ok((frozen, ids));
    }
    child.call_method1("put", (&env, CHOICES, "{}"))?;
    Ok((env, ids))
}

struct Session<'a, 'py> {
    api: &'a Object<'py>,
    cmd: &'a Object<'py>,
    user: &'a Object<'py>,
    base: &'a Object<'py>,
    run: &'a Object<'py>,
    limiter: &'a Object<'py>,
    pick: &'a Object<'py>,
    mod_dir: &'a Object<'py>,
    first_env: &'a Object<'py>,
    sr: Object<'py>,
    say: Object<'py>,
    game: Object<'py>,
    stock: Bound<'py, PyModule>,
}

impl<'py> core::Session for Session<'_, 'py> {
    type Exit = Object<'py>;
    type Error = PyErr;
    fn attempt(&self, first: bool) -> PyResult<Self::Exit> {
        let py = self.api.py();
        let child = py.import("childenv")?;
        let pick = self.pick;
        let release = || {
            if pick.is_none() {
                Ok(py.None().into_bound(py))
            } else {
                pick.call_method0("release")
            }
        };
        let (env, ids) = if first && !self.first_env.is_none() {
            let env = py
                .get_type::<PyDict>()
                .call1((self.first_env.get_item(0)?,))?;
            let ids = self.first_env.get_item(1)?;
            if release()?.is_truthy()? {
                child.call_method1("put", (&env, RELEASE, release()?))?;
            }
            (env, ids)
        } else {
            self.api
                .call_method1(
                    "server_env",
                    (
                        self.user,
                        self.base,
                        self.limiter.getattr("times")?,
                        release()?,
                    ),
                )?
                .extract()?
        };
        if first && !pick.is_none() {
            self.say.call1((format!(
                "  Map data: Overture {} ({})",
                release()?.str()?,
                pick.getattr("why")?.str()?
            ),))?;
        }
        let flag = env.call_method1("get", ("BNE_CLIFFS", "off"))?;
        if core::cliffs(flag.extract()?) {
            let opts = self.cmd.get_item(PySlice::new(py, 4, isize::MAX, 1))?;
            let cache = py
                .import("launcher")?
                .call_method1("pick_cache_dir", (py.None(), &opts))?;
            child.call_method1("put", (&env, "BNGE_CACHE_DIR", cache))?;
            source_offline(&env, &opts)?;
        }
        let env = child.call_method1("canonical", (&env,))?;
        let kwargs = PyDict::new(py);
        kwargs.set_item("env", &env)?;
        kwargs.set_item("diagnostic", &self.say)?;
        self.stock
            .call_method("prepare_enabled", (&self.game, self.mod_dir), Some(&kwargs))?;
        env.call_method1("pop", (OFFLINE, py.None()))?;
        if !first && ids.is_truthy()? {
            let list = ids.extract::<Vec<String>>()?.join(", ");
            self.say.call1((format!(
                "  Experimental features on (the settings page): {list}"
            ),))?;
        }
        self.run
            .call1((self.cmd, self.api.call_method0("server_log_path")?, env))
    }

    fn requested(&self, exit: &Self::Exit) -> PyResult<bool> {
        self.sr.call_method1("wants_restart", (exit,))?.is_truthy()
    }
    fn allow(&self) -> PyResult<bool> {
        let now = self.api.py().import("time")?.call_method0("time")?;
        self.limiter.call_method1("allow", (now,))?.is_truthy()
    }
    fn limit_reached(&self) -> PyResult<()> {
        let count = self.sr.getattr("MAX_RESTARTS")?;
        let minutes = self
            .sr
            .getattr("WINDOW_S")?
            .div(60)?
            .call_method1("__format__", ("g",))?;
        self.say.call1((format!("The world server exited asking to restart more than {count} times in {minutes} minutes; it stays stopped. Start it again with this script."),))?;
        Ok(())
    }
    fn restarting(&self) -> PyResult<()> {
        self.say.call1(("",))?;
        self.say.call1(("Restarting the world server (asked from the game's settings page): the settings are read again",))?;
        Ok(())
    }
}

#[pyfunction]
fn source_run<'py>(
    api: &Object<'py>,
    cmd: &Object<'py>,
    user: &Object<'py>,
    base: &Object<'py>,
    run: &Object<'py>,
    limiter: &Object<'py>,
    pick: &Object<'py>,
    mod_dir: &Object<'py>,
    first_env: &Object<'py>,
) -> PyResult<Object<'py>> {
    let py = api.py();
    core::run(&Session {
        api,
        cmd,
        user,
        base,
        run,
        limiter,
        pick,
        mod_dir,
        first_env,
        sr: api.call_method0("_srvrestart")?,
        say: api.getattr("install")?.getattr("say")?,
        game: py.import("launcher")?.getattr("game_install_dir")?,
        stock: py.import("cliffstock")?,
    })
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("SOURCE_SUPERVISOR_ABI", 1)?;
    m.add_function(wrap_pyfunction!(source_flag, m)?)?;
    m.add_function(wrap_pyfunction!(source_command, m)?)?;
    m.add_function(wrap_pyfunction!(source_offline, m)?)?;
    m.add_function(wrap_pyfunction!(source_install, m)?)?;
    m.add_function(wrap_pyfunction!(source_experiments, m)?)?;
    m.add_function(wrap_pyfunction!(source_env, m)?)?;
    m.add_function(wrap_pyfunction!(source_run, m)?)?;
    Ok(())
}
