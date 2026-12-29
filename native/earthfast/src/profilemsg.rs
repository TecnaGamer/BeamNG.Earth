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
const SAVE_FAILED: &str = "could not save the game's user folder: %s";

/// The log line's end: what the launcher's next start does.
fn ending(keep: bool) -> &'static str {
    if keep {
        "; the next start uses the game's folder"
    } else {
        "; not kept (a network folder, no game log there, the app's folder, or a folder inside this one): start with --user-dir and that folder to use it"
    }
}

/// A folder is kept when the game has run in it (its log is there) and no
/// clash holds. Asked in order, and nothing after the first refusal.
fn kept<E>(
    has_log: impl FnOnce() -> Result<bool, E>,
    clashes: [&dyn Fn() -> Result<bool, E>; 3],
) -> Result<bool, E> {
    if !has_log()? {
        return Ok(false);
    }
    for clash in clashes {
        if clash()? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// The launcher's path module (None: a source server may lack it) and whether
/// the folder is on a network. A failure there says "not a network folder".
fn locate<'py>(game: &Obj<'py>, app_modules: &Obj<'py>) -> PyResult<(Option<Obj<'py>>, bool)> {
    let py = game.py();
    let mut app = None;
    let network = (|| -> PyResult<bool> {
        let (module, _): (Obj<'py>, Obj<'py>) = app_modules.call0()?.extract()?;
        let module = app.insert(module);
        Ok(!module.call_method1("on_a_drive", (game,))?.is_truthy()?)
    })();
    match network {
        Ok(network) => Ok((app, network)),
        Err(e) if e.is_instance_of::<PyException>(py) => Ok((app, false)),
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
    let (app, network) = locate(&game, app_modules)?;
    // A network path is compared as text, never looked up or kept. A path this
    // process cannot see (Proton's, a sandbox's home) is not ours to judge.
    if !network && !path.call_method1("isdir", (&game,))?.is_truthy()? {
        return Ok(());
    }
    let app = app.filter(|_| !network);
    let same = match &app {
        Some(app) => app
            .call_method1("same_dir", (&game, server.getattr("user_dir")?))?
            .is_truthy()?,
        None => {
            let reported = path.call_method1("normcase", (&game,))?;
            let ours = path.call_method1("normpath", (server.getattr("user_dir")?,))?;
            reported.eq(path.call_method1("normcase", (ours,))?)?
        }
    };
    if same {
        return Ok(());
    }
    let mut keep = match &app {
        Some(app) => {
            let data = app.call_method0("data_dir")?;
            kept(
                || {
                    let file = path.call_method1("join", (&game, "beamng.log"))?;
                    path.call_method1("isfile", (file,))?.is_truthy()
                },
                [
                    &|| app.call_method1("inside", (&game, &data))?.is_truthy(),
                    &|| {
                        app.call_method1("in_user_folder", (&data, &game))?
                            .is_truthy()
                    },
                    &|| {
                        let ours = server.getattr("user_dir")?;
                        app.call_method1("other_user_folder", (&game, ours))?
                            .is_truthy()
                    },
                ],
            )?
        }
        None => false,
    };
    let ours = server.getattr("user_dir")?;
    log.call_method1("error", (MISMATCH, &game, ours, ending(keep)))?;
    if let Some(app) = app.filter(|_| keep) {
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
    m.add("PROFILE_MSG_ABI", 1)?;
    m.add_function(wrap_pyfunction!(profile_check_user_dir, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kept_asks_in_order_and_stops_at_the_first_refusal() {
        let no = || Ok::<bool, ()>(false);
        let yes = || Ok::<bool, ()>(true);
        let unexpected = || -> Result<bool, ()> { panic!("unexpected folder query") };
        assert_eq!(kept(yes, [&no, &no, &no]), Ok(true));
        assert_eq!(kept(no, [&unexpected, &unexpected, &unexpected]), Ok(false));
        assert_eq!(kept(yes, [&yes, &unexpected, &unexpected]), Ok(false));
        assert_eq!(kept(yes, [&no, &yes, &unexpected]), Ok(false));
        assert_eq!(kept(yes, [&no, &no, &yes]), Ok(false));
        assert_eq!(kept(yes, [&no, &|| Err(()), &unexpected]), Err(()));
    }

    #[test]
    fn the_log_line_ends_with_what_the_next_start_does() {
        assert_eq!(ending(true), "; the next start uses the game's folder");
        assert!(ending(false).starts_with("; not kept (a network folder, "));
        assert!(ending(false).ends_with("start with --user-dir and that folder to use it"));
    }
}
