//! Compare the user folder reported in hello with the server's output folder.
//! Keep paths as host objects so Unicode, aliases and OS normalization use
//! the same filesystem semantics as the launcher's saved preferences.
use pyo3::{
    exceptions::{PyException, PyOSError},
    prelude::*,
    types::{PyDict, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;

const MISMATCH: &str = "the game's user folder is %s, but this server writes into %s: the game cannot find the world's files (GitHub #770)%s";
const SAVED: &str = "; the next start uses the game's folder";
const UNSAVED: &str = "; not kept (a network folder, no game log there, the app's folder, or a folder inside this one): start with --user-dir and that folder to use it";
const SAVE_FAILED: &str = "could not save the game's user folder: %s";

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
    // Never stat or persist a path known to be on a network share.
    let app = match app_modules
        .call0()
        .and_then(|pair| pair.extract::<(Obj<'py>, Obj<'py>)>())
    {
        Ok((app, _)) => Some(app),
        Err(e) if e.is_instance_of::<PyException>(py) => None,
        Err(e) => return Err(e),
    };
    let network = if let Some(app) = &app {
        match app
            .call_method1("on_a_drive", (&game,))
            .and_then(|v| v.is_truthy())
        {
            Ok(local) => !local,
            Err(e) if e.is_instance_of::<PyException>(py) => false,
            Err(e) => return Err(e),
        }
    } else {
        false
    };
    if !network && !path.call_method1("isdir", (&game,))?.is_truthy()? {
        return Ok(());
    }
    let local = app.as_ref().filter(|_| !network);
    let same = if let Some(app) = local {
        app.getattr("same_dir")?
            .call1((&game, server.getattr("user_dir")?))?
            .is_truthy()?
    } else {
        let reported = path.call_method1("normcase", (&game,))?;
        let ours = path.call_method1("normpath", (server.getattr("user_dir")?,))?;
        reported.eq(path.call_method1("normcase", (ours,))?)?
    };
    if same {
        return Ok(());
    }
    let mut keep = if let Some(app) = local {
        let data = app.call_method0("data_dir")?;
        let log_path = path.call_method1("join", (&game, "beamng.log"))?;
        path.call_method1("isfile", (log_path,))?.is_truthy()?
            && !app.call_method1("inside", (&game, &data))?.is_truthy()?
            && !app
                .call_method1("in_user_folder", (&data, &game))?
                .is_truthy()?
            && !app
                .getattr("other_user_folder")?
                .call1((&game, server.getattr("user_dir")?))?
                .is_truthy()?
    } else {
        false
    };
    log.call_method1(
        "error",
        (
            MISMATCH,
            &game,
            server.getattr("user_dir")?,
            if keep { SAVED } else { UNSAVED },
        ),
    )?;
    if let Some(app) = local.filter(|_| keep) {
        if let Err(e) = app.call_method1("set_user_dir", (&game,)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            keep = false;
            log.call_method1("warning", (SAVE_FAILED, e.value(py)))?;
        }
    }
    // A preference callback can change the active folder. Read it again
    // when composing the reply, preserving protocol field order.
    let reply = PyDict::new(py);
    reply.set_item("type", "user_dir_mismatch")?;
    reply.set_item("game", game)?;
    reply.set_item("server", server.getattr("user_dir")?)?;
    reply.set_item("kept", keep)?;
    conn.call_method1("send", (reply,))?;
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROFILE_MSG_ABI", 2)?;
    m.add_function(wrap_pyfunction!(profile_check_user_dir, m)?)
}
