//! Compare the user folder reported in hello with the server's output folder.
//! Keep paths as host objects so Unicode, aliases and OS normalization use
//! the same filesystem semantics as the launcher's saved preferences.
use pyo3::{
    exceptions::{PyException, PyOSError},
    prelude::*,
    types::{PyDict, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;

const MISMATCH: &str = "the game's user folder is %s, but this server writes into %s: the game cannot find the world's files (GitHub #770); the next start uses the game's folder";
const SAVE_FAILED: &str = "could not save the game's user folder: %s";

/// A source server may lack the launcher modules. If either loading or
/// comparison fails, compare normalized names and leave preferences alone.
fn compare_dirs<'py>(
    server: &Obj<'py>,
    game: &Obj<'py>,
    path: &Obj<'py>,
    app_modules: &Obj<'py>,
) -> PyResult<(bool, Option<Obj<'py>>)> {
    let compare = || -> PyResult<(Obj<'py>, Obj<'py>)> {
        let (app, _): (Obj<'py>, Obj<'py>) = app_modules.call0()?.extract()?;
        let same = app
            .getattr("same_dir")?
            .call1((game, server.getattr("user_dir")?))?;
        Ok((same, app))
    };
    match compare() {
        Ok((same, app)) => Ok((same.is_truthy()?, Some(app))),
        Err(e) if e.is_instance_of::<PyException>(server.py()) => {
            let reported = path.call_method1("normcase", (game,))?;
            let ours = path.call_method1("normpath", (server.getattr("user_dir")?,))?;
            Ok((reported.eq(path.call_method1("normcase", (ours,))?)?, None))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn profile_check_user_dir<'py>(
    server: &Obj<'py>,
    conn: &Obj<'py>,
    game_path: &Obj<'py>,
    path: &Obj<'py>,
    app_modules: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<()> {
    let py = server.py();
    if !game_path.is_instance(py.get_type::<PyString>().as_any())? {
        return Ok(());
    }
    let stripped = game_path.call_method0("strip")?;
    if !stripped.is_truthy()? {
        return Ok(());
    }
    // A str subclass can override strip. Preserve the second call for it.
    let name = if game_path.is_exact_instance_of::<PyString>() {
        stripped
    } else {
        game_path.call_method0("strip")?
    };
    let game = path.call_method1("normpath", (name,))?;
    // A Proton or sandbox path can be invisible to this process.
    if !path.call_method1("isdir", (&game,))?.is_truthy()? {
        return Ok(());
    }
    let (same, app) = compare_dirs(server, &game, path, app_modules)?;
    if same {
        return Ok(());
    }
    log.call_method1("error", (MISMATCH, &game, server.getattr("user_dir")?))?;
    if let Some(app) = app {
        if let Err(e) = app.call_method1("set_user_dir", (&game,)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            log.call_method1("warning", (SAVE_FAILED, e.value(py)))?;
        }
    }
    // A preference callback can change the active folder. Read it again
    // when composing the reply, preserving protocol field order.
    let reply = PyDict::new(py);
    reply.set_item("type", "user_dir_mismatch")?;
    reply.set_item("game", game)?;
    reply.set_item("server", server.getattr("user_dir")?)?;
    conn.call_method1("send", (reply,))?;
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROFILE_MSG_ABI", 1)?;
    m.add_function(wrap_pyfunction!(profile_check_user_dir, m)?)
}
