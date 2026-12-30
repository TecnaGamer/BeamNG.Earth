//! Companion installation and player actions. The host still provides
//! release metadata, permission prompts, network and process callbacks.
mod core;
use core::{Action, Removal};
use pyo3::{
    exceptions::{PyOSError, PyRuntimeError},
    prelude::*,
    types::{PyDict, PyString},
};

type Object<'py> = Bound<'py, PyAny>;

// Only used with threading.Lock/RLock, which never suppress exceptions.
// Pass the original error to the guard, including on an early return.
fn locked<T>(lock: Object<'_>, f: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    let py = lock.py();
    let exit = lock.getattr("__exit__")?;
    lock.call_method0("__enter__")?;
    let result = f();
    match &result {
        Ok(_) => exit.call1((py.None(), py.None(), py.None()))?,
        Err(e) => exit.call1((e.get_type(py), e.value(py), e.traceback(py)))?,
    };
    result
}

fn error(host: &Object<'_>, why: &str) -> PyErr {
    match host.call_method1("AddonError", (why,)) {
        Ok(err) => PyErr::from_value(err),
        Err(err) => err,
    }
}
fn caused(host: &Object<'_>, why: &str, source: PyErr) -> PyErr {
    let err = error(host, why);
    err.set_cause(host.py(), Some(source));
    err
}

fn launch(runner: &Object<'_>, id: &Object<'_>, args: &Object<'_>) -> PyResult<()> {
    runner.call_method1("start", (id, args.get_item(0)?, args.get_item(1)?))?;
    Ok(())
}

#[pyfunction]
fn companion_start_checked(
    app: &Object<'_>,
    entry: &Object<'_>,
    progress: &Object<'_>,
    host: &Object<'_>,
) -> PyResult<()> {
    let since = app.call_method1("_forgets", (entry,))?;
    let why = app.call_method1("_find_source", (entry,))?;
    if why.is_truthy()? {
        return Err(PyErr::from_value(host.call_method1("AddonError", (why,))?));
    }
    let runner = app.getattr("runner")?;
    let id = entry.get_item("id")?;
    let state = runner.call_method1("installed", (&id,))?;
    if state.is_truthy()?
        && app
            .call_method1("_blocked", (&id,))?
            .eq(host.getattr("NO_PERMISSION")?)?
    {
        app.call_method1("_ask", (entry, state.get_item("file")?, progress, since))?;
    }
    launch(&runner, &id, &app.call_method1("run_args", (entry,))?)
}

struct Companion<'py> {
    app: Object<'py>,
    runner: Object<'py>,
    host: Object<'py>,
    id: Object<'py>,
    entry: Object<'py>,
}

impl Removal for Companion<'_> {
    type Error = PyErr;
    fn cancel_installs(&self) -> PyResult<()> {
        self.runner.call_method1("end_installs", (&self.id,))?;
        Ok(())
    }
    fn stop(&self) -> PyResult<()> {
        self.runner.call_method1("stop", (&self.id,))?;
        Ok(())
    }
    fn revoke(&self) -> PyResult<()> {
        let py = self.app.py();
        match self.app.call_method1("_take_back",(&self.entry,)){
            Err(e) if e.is_instance_of::<PyOSError>(py)=>Err(caused(&self.host,&format!(
                "stopped, but not removed: its permission to run could not be taken back ({}). Press Remove again when the disk has space and can be written",e.value(py).str()?),e)),
            result=>result.map(|_|()),
        }
    }
    fn remove_files(&self) -> PyResult<()> {
        self.runner.call_method1("remove", (&self.id,))?;
        Ok(())
    }
}

impl<'py> Companion<'py> {
    fn apply(&self, op: &Object<'py>, progress: &Object<'py>) -> PyResult<()> {
        let action = core::action(
            op.cast::<PyString>()
                .ok()
                .and_then(|text| text.to_str().ok())
                .unwrap_or(""),
        )
        .map_err(|why| error(&self.host, why))?;
        match action {
            Action::Start => {
                self.app.call_method1("_start", (&self.entry, progress))?;
            }
            Action::Stop => self.stop()?,
            Action::Remove => {
                locked(self.runner.getattr("starting")?, || self.uninstall())?;
                self.host
                    .getattr("log")?
                    .call_method1("info", ("add-ons: %s removed", &self.id))?;
            }
            Action::Autostart(enabled) => {
                if !self
                    .runner
                    .call_method1("installed", (&self.id,))?
                    .is_truthy()?
                {
                    return Err(error(&self.host, "not installed"));
                }
                let fields = PyDict::new(self.app.py());
                fields.set_item("autostart", enabled)?;
                self.runner
                    .call_method("save_state", (&self.id,), Some(&fields))?;
            }
        }
        Ok(())
    }
}

#[pyfunction]
fn companion_action<'py>(
    app: Object<'py>,
    id: Object<'py>,
    op: &Object<'py>,
    progress: &Object<'py>,
    host: Object<'py>,
) -> PyResult<()> {
    let py = app.py();
    let entry = app.call_method1("entry", (&id,))?;
    if entry.get_item("kind")?.ne("companion")? {
        return Err(error(&host, "not a program beside the game"));
    }
    let runner = app.getattr("runner")?;
    let companion = Companion {
        app,
        runner,
        host,
        id,
        entry,
    };
    match companion.apply(op, progress) {
        Err(e)
            if e.is_instance_of::<PyRuntimeError>(py)
                && !e.is_instance(py, &companion.host.getattr("AddonError")?) =>
        {
            Err(caused(&companion.host, e.value(py).str()?.to_str()?, e))
        }
        result => result,
    }
}

struct Install<'py> {
    target: Companion<'py>,
    generation: Object<'py>,
    release: Object<'py>,
    asset: Object<'py>,
    previous: Object<'py>,
    folder: Object<'py>,
    part: Object<'py>,
}

impl Install<'_> {
    fn cancelled(&self) -> PyResult<bool> {
        let t = &self.target;
        t.runner
            .call_method1("removes", (&t.id,))?
            .ne(&self.generation)
    }

    fn removed(&self) -> PyResult<PyErr> {
        let host = &self.target.host;
        Ok(PyErr::from_value(
            host.call_method1("AddonError", (host.getattr("REMOVED")?,))?,
        ))
    }

    fn check(&self) -> PyResult<()> {
        if self.cancelled()? {
            return Err(self.removed()?);
        }
        Ok(())
    }

    // No network or permission prompt under the start lock.
    fn fetch_and_commit(&self, progress: &Object<'_>) -> PyResult<bool> {
        let t = &self.target;
        self.check()?;
        let os = t.host.getattr("os")?;
        let kwargs = PyDict::new(t.app.py());
        kwargs.set_item("exist_ok", true)?;
        os.call_method("makedirs", (&self.folder,), Some(&kwargs))?;
        t.app
            .call_method1("_fetch", (&self.asset, &self.part, progress))?;
        locked(t.runner.getattr("starting")?, || {
            self.check()?;
            let was = t.runner.call_method1("running", (&t.id,))?.is_truthy()?;
            t.stop()?;
            let name = self.asset.get_item("name")?;
            let path = os.getattr("path")?;
            if self.previous.is_truthy()? {
                let old = self.previous.get_item("file")?;
                if old.ne(&name)? {
                    t.host.call_method1(
                        "_remove",
                        (path.call_method1("join", (&self.folder, old))?,),
                    )?;
                }
            }
            os.call_method1(
                "replace",
                (
                    &self.part,
                    path.call_method1("join", (&self.folder, &name))?,
                ),
            )?;
            let fields = PyDict::new(t.app.py());
            let sha = self.asset.get_item("sha256")?;
            fields.set_item("file", name)?;
            fields.set_item("tag", self.release.get_item("tag")?)?;
            fields.set_item("sha256", &sha)?;
            fields.set_item(
                "local",
                self.release.call_method1("get", ("local",))?.is_truthy()?,
            )?;
            fields.set_item("source", t.app.call_method1("_record", (&t.entry, sha))?)?;
            t.runner
                .call_method("save_state", (&t.id,), Some(&fields))?;
            Ok(was)
        })
    }

    fn install(&self, progress: &Object<'_>) -> PyResult<()> {
        let t = &self.target;
        let py = t.app.py();
        let was = match self.fetch_and_commit(progress) {
            Ok(was) => was,
            Err(e)
                if (e.is_instance_of::<PyOSError>(py)
                    || e.is_instance(py, &t.host.getattr("AddonError")?))
                    && self.cancelled()? =>
            {
                // Remove may have raced the download. A nonempty data directory stays.
                t.host.call_method1("_remove", (&self.part,))?;
                if let Err(rmdir) = t.host.getattr("os")?.call_method1("rmdir", (&self.folder,)) {
                    if !rmdir.is_instance_of::<PyOSError>(py) {
                        return Err(rmdir);
                    }
                }
                let removed = self.removed()?;
                removed.set_cause(py, Some(e));
                return Err(removed);
            }
            Err(e) => return Err(e),
        };
        let op = if self.previous.is_truthy()? {
            "update"
        } else {
            "install"
        };
        let hash = self.asset.get_item("sha256")?;
        let prefix = hash.get_item(pyo3::types::PySlice::new(py, 0, 12, 1))?;
        t.host.getattr("log")?.call_method1(
            "info",
            (
                "add-ons: %s %s %s (%s, %d bytes, sha256 %s) in %s",
                op,
                &t.id,
                self.release.get_item("tag")?,
                self.asset.get_item("name")?,
                self.asset.get_item("size")?,
                prefix,
                &self.folder,
            ),
        )?;
        if was {
            let args = t.app.call_method1("run_args", (&t.entry,))?;
            locked(t.runner.getattr("starting")?, || {
                self.check()?;
                match launch(&t.runner, &t.id, &args) {
                    Err(e) if e.is_instance_of::<PyRuntimeError>(py) => Err(caused(
                        &t.host,
                        &format!("installed, but it did not start: {}", e.value(py).str()?),
                        e,
                    )),
                    result => result,
                }
            })?;
        }
        Ok(())
    }
}

impl<'py> Companion<'py> {
    fn prepare(
        self,
        progress: &Object<'py>,
        offer: &Object<'py>,
        safe_file: &Object<'py>,
    ) -> PyResult<()> {
        let py = self.app.py();
        let (entry, since, generation) = locked(self.runner.getattr("starting")?, || {
            let entry = self.app.call_method1("entry", (&self.id,))?;
            let since = self.app.call_method1("_forgets", (&entry,))?;
            let generation = self.runner.call_method1("removes", (&self.id,))?;
            Ok((entry, since, generation))
        })?;
        let fresh = PyDict::new(py);
        fresh.set_item("fresh", true)?;
        let releases = self.app.call_method("_releases", (&entry,), Some(&fresh))?;
        let release = self
            .host
            .call_method1("offered", (&entry, releases.get_item(0)?))?;
        if release.is_none() {
            return Err(error(
                &self.host,
                "no release with the add-on's file was found",
            ));
        }
        self.app.call_method1("_approved", (&release, offer))?;
        let asset = release.get_item("asset")?;
        let name = asset.get_item("name")?;
        if !safe_file.call1((&name,))?.is_truthy()? {
            return Err(error(
                &self.host,
                &format!("not a Python file: {}", name.str()?),
            ));
        }
        if asset.get_item("size")?.gt(self.host.getattr("DL_MAX")?)? {
            return Err(error(&self.host, "the file is too large"));
        }
        if self
            .app
            .call_method1("_game_folder_file", (&asset,))?
            .is_truthy()?
        {
            return Err(error(
                &self.host,
                "its file is in the game's user folder: move it elsewhere",
            ));
        }
        let previous = self.runner.call_method1("installed", (&self.id,))?;
        if previous.is_truthy()?
            && previous
                .call_method1("get", ("sha256",))?
                .eq(asset.get_item("sha256")?)?
            && self
                .app
                .call_method1("_own_source", (&entry, &previous))?
                .is_truthy()?
        {
            return Err(error(&self.host, "already up to date"));
        }
        if entry.get_item("added")?.is_truthy()? {
            self.app
                .call_method1("_ask", (&entry, name.clone(), progress, since))?;
        }
        let folder = self.runner.call_method1("dir", (&self.id,))?;
        let part = self
            .host
            .getattr("os")?
            .getattr("path")?
            .call_method1("join", (&folder, name.add(self.host.getattr("PART")?)?))?;
        let target = Companion { entry, ..self };
        Install {
            target,
            generation,
            release,
            asset,
            previous,
            folder,
            part,
        }
        .install(progress)
    }
}

#[pyfunction]
fn companion_install<'py>(
    app: &Object<'py>,
    id: &Object<'py>,
    consent: &Object<'py>,
    progress: &Object<'py>,
    offer: &Object<'py>,
    host: &Object<'py>,
    safe_file: &Object<'py>,
) -> PyResult<()> {
    let entry = app.call_method1("entry", (id,))?;
    let runnable = !entry.get_item("run")?.is_none();
    core::check_request(runnable, runnable && consent.is_truthy()?)
        .map_err(|why| error(host, why))?;
    locked(app.getattr("lock")?, || {
        let busy = app.getattr("_busy")?;
        if busy.contains(id)? {
            return Err(error(host, "already downloading"));
        }
        busy.call_method1("add", (id,))?;
        Ok(())
    })?;
    let result = app.getattr("runner").and_then(|runner| {
        Companion {
            app: app.clone(),
            id: id.clone(),
            entry,
            host: host.clone(),
            runner,
        }
        .prepare(progress, offer, safe_file)
    });
    locked(app.getattr("lock")?, || {
        app.getattr("_busy")?.call_method1("discard", (id,))?;
        Ok(())
    })?;
    result
}

#[pyfunction]
fn companion_autostart(app: &Object<'_>, host: &Object<'_>) -> PyResult<()> {
    let py = app.py();
    let ids = match host
        .getattr("os")?
        .call_method1("listdir", (app.getattr("data")?,))
    {
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(()),
        result => result?,
    };
    let enabled = |id: Object<'_>| -> PyResult<bool> {
        let state = app.getattr("runner")?.call_method1("state", (id,))?;
        Ok(state.is_truthy()?
            && state
                .call_method1("get", ("autostart",))?
                .is(&pyo3::types::PyBool::new(py, true)))
    };
    // Avoid fetching the online registry until an installation explicitly opts in.
    let mut any = false;
    for id in ids.try_iter()? {
        if enabled(id?)? {
            any = true;
            break;
        }
    }
    if !any {
        return Ok(());
    }
    app.call_method0("refresh_registry")?;
    let entries = app.call_method1("_merge", (app.getattr("bundled")?,))?;
    app.setattr("entries", &entries)?;
    let mut due = Vec::new();
    for entry in entries.try_iter()? {
        let entry = entry?;
        if entry.get_item("kind")?.eq("companion")? && enabled(entry.get_item("id")?)? {
            due.push((false, entry));
        }
    }
    for (prompt, entry) in &mut due {
        *prompt = entry.get_item("added")?.is_truthy()?
            && !app
                .call_method1("_allowed", (entry.get_item("repo")?,))?
                .is_truthy()?;
    }
    core::startup_order(&mut due);
    for (_, entry) in due {
        if let Err(e) = app.call_method1("_start", (&entry,)) {
            if !e.is_instance_of::<PyRuntimeError>(py) {
                return Err(e);
            }
            let id = entry.get_item("id")?;
            if e.value(py).hasattr("answer")? && e.value(py).getattr("answer")?.eq("no")? {
                let fields = PyDict::new(py);
                fields.set_item("autostart", false)?;
                app.getattr("runner")?
                    .call_method("save_state", (&id,), Some(&fields))?;
            }
            host.getattr("log")?.call_method1(
                "warning",
                ("add-ons: %s did not start: %s", id, e.value(py)),
            )?;
        }
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ADDON_ACTIONS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(companion_action, m)?)?;
    m.add_function(wrap_pyfunction!(companion_start_checked, m)?)?;
    m.add_function(wrap_pyfunction!(companion_install, m)?)?;
    m.add_function(wrap_pyfunction!(companion_autostart, m)?)
}
