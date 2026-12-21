//! Launcher session ordering. OS calls, actual process management and
//! installation stay in their existing host adapters.
mod core;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Obj<'py> = Bound<'py, PyAny>;
type Options<'py> = (Obj<'py>, Bound<'py, PyList>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn launch_session_options<'py>(
    served: &Obj<'py>,
    extra: &Obj<'py>,
    args: &Obj<'py>,
    cache_dir: &Obj<'py>,
    busy: &Obj<'py>,
    problem: &Obj<'py>,
    exit: &Obj<'py>,
    row: &Obj<'py>,
    translate: &Obj<'py>,
) -> PyResult<Options<'py>> {
    let py = served.py();
    let port = served.getattr("port")?;
    let own = PyList::empty(py);
    own.call_method1("extend", (extra,))?;
    let mut options = extra.clone();
    let mut given = served.getattr("cache_dir")?;
    if given.is_none() {
        let folder = args.getattr("cache_dir")?;
        match cache_dir.call1((&folder,)) {
            Ok(path) if path.is_truthy()? => {
                let full = PyList::empty(py);
                full.append("--cache-dir")?;
                full.append(&path)?;
                full.call_method1("extend", (extra,))?;
                options = full.into_any();
                given = path;
                row.call1((translate.call1(("launcher.label.downloadCache",))?, &given))?;
            }
            Ok(_) => (),
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                let msg = PyString::new(py, "the download cache folder {} cannot be made ({}).")
                    .call_method1("format", (folder, e.value(py)))?;
                problem.call1((
                    msg,
                    "Pick another folder (--cache-dir PATH), or --cache-dir default.",
                ))?;
                exit.call1((1,))?;
            }
            Err(e) => return Err(e),
        }
    }
    if busy.call1((&port,))?.is_truthy()? {
        let msg=PyString::new(py,"another BeamNG.Earth world server is already running (port {} is in use), maybe left over from an earlier start.").call_method1("format",(&port,))?;
        problem.call1((
            msg,
            "Close its window (or end 'BeamNG.Earth' in the task manager), then start again.",
        ))?;
        exit.call1((1,))?;
    }
    Ok((port, own, options, given))
}

fn ready<'py>(
    server: &Obj<'py>,
    log: &Obj<'py>,
    port: &Obj<'py>,
    started: bool,
    wait: &Obj<'py>,
) -> PyResult<()> {
    let kw = PyDict::new(server.py());
    kw.set_item("game_started", started)?;
    wait.call((server, log, port), Some(&kw))?;
    Ok(())
}

#[pyclass(frozen, module = "earthfast")]
struct LaunchSequence {
    state: core::Session,
}

#[pymethods]
impl LaunchSequence {
    #[new]
    fn new() -> Self {
        Self {
            state: core::Session::default(),
        }
    }

    fn start<'py>(
        &self,
        pick: &Obj<'py>,
        user: &Obj<'py>,
        own: &Obj<'py>,
        extra: &Obj<'py>,
        log: &Obj<'py>,
        running: &Obj<'py>,
        limiter: &Obj<'py>,
        first_read: &Obj<'py>,
        refresh: &Obj<'py>,
        start: &Obj<'py>,
        row: &Obj<'py>,
        translate: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = user.py();
        let first = self.state.first_start();
        let release = if pick.is_none() {
            py.None().into_bound(py)
        } else {
            pick.call_method0("release")?
        };
        if first && release.is_truthy()? {
            let label = translate.call1(("launcher.label.mapData",))?;
            let note = PyString::new(py, "Overture {} ({})")
                .call_method1("format", (&release, pick.getattr("why")?))?;
            row.call1((label, note))?;
        }
        let options = if first {
            extra.clone()
        } else {
            refresh.call1((own, extra))?
        };
        let kw = PyDict::new(py);
        kw.set_item("game_running", !first || running.is_truthy()?)?;
        kw.set_item("restart_times", limiter.getattr("times")?)?;
        kw.set_item("overture_release", release)?;
        if first {
            kw.set_item("read", first_read)?;
        }
        start.call((user, options, log), Some(&kw))
    }

    fn begin<'py>(
        &self,
        server: &Obj<'py>,
        log: &Obj<'py>,
        port: &Obj<'py>,
        parsed: &Obj<'py>,
        game_first: bool,
        args: &Obj<'py>,
        running: &Obj<'py>,
        user: &Obj<'py>,
        build: &Obj<'py>,
        launch: &Obj<'py>,
        reports: &Obj<'py>,
        wait: &Obj<'py>,
        multiplayer: &Obj<'py>,
        row: &Obj<'py>,
        translate: &Obj<'py>,
    ) -> PyResult<(bool, Obj<'py>)> {
        let py = server.py();
        row.call1((
            translate.call1(("launcher.label.worldServer",))?,
            translate.call1(("launcher.server.starting",))?,
        ))?;
        row.call1((translate.call1(("launcher.label.serverLog",))?, log))?;
        row.call1((
            translate.call1(("launcher.label.telemetry",))?,
            core::telemetry(reports.call1((parsed,))?.is_truthy()?),
        ))?;
        let manual = args.getattr("no_game")?.is_truthy()?;
        let early = core::concurrent(game_first, manual, running.is_truthy()?);
        if !early {
            ready(server, log, port, false, wait)?;
        }
        // BeamMP must be started before the game reads its mods. Failure to
        // start this optional service does not prevent a single-player launch.
        let client = if manual {
            py.None().into_bound(py)
        } else {
            match multiplayer.call1((user, build, args, launch)) {
                Ok(client) => client,
                Err(e) if e.is_instance_of::<PyOSError>(py) => {
                    let label = translate.call1(("launcher.label.multiplayer",))?;
                    let msg=PyString::new(py,concat!(
                        "BeamMP not started ({}); if this repeats, delete the BeamMP-Launcher folder in ",
                        "%LOCALAPPDATA% (BeamNG.Earth downloads it again)"
                    )).call_method1("format",(e.value(py),))?;
                    row.call1((label, msg))?;
                    py.None().into_bound(py)
                }
                Err(e) => return Err(e),
            }
        };
        Ok((early, client))
    }

    fn follow<'py>(
        &self,
        server: &Obj<'py>,
        log: &Obj<'py>,
        port: &Obj<'py>,
        wait: &Obj<'py>,
    ) -> PyResult<()> {
        if self.state.first_follow() {
            ready(server, log, port, true, wait)?;
        }
        Ok(())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_SEQUENCE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_session_options, m)?)?;
    m.add_class::<LaunchSequence>()?;
    Ok(())
}
