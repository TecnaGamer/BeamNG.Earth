//! Activation precedes texture planning. BeamNG owns settings while running.
//! Keep both operations distinct: a db write error must reach the installer,
//! whereas failure to clear the global switch is best effort.
use super::profileprefs::{dump_json, load_json};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict};

type Obj<'py> = Bound<'py, PyAny>;

#[derive(Clone, Copy)]
enum Action {
    ClearUpdate,
    Activate,
}

fn start<E>(
    dry_run: bool,
    running: bool,
    mut change: impl FnMut(Action) -> Result<bool, E>,
    mut announce: impl FnMut(&str) -> Result<(), E>,
) -> Result<bool, E> {
    if dry_run {
        return Ok(false);
    }
    if !running && change(Action::ClearUpdate)? {
        announce(concat!(
            "Mods: BeamNG.drive had turned all mods off after its update; ",
            "turned them back on (as its main menu's \"enable mods\" button does)."
        ))?;
    }
    let enabled = change(Action::Activate)?;
    if enabled {
        announce("Mod: it had been turned off in the game's mod list (a BeamMP server does that); turned it back on.")?;
    }
    Ok(enabled)
}

#[pyfunction]
fn profile_start(
    user: &Obj<'_>,
    dry_run: &Obj<'_>,
    running: &Obj<'_>,
    clear: &Obj<'_>,
    activate: &Obj<'_>,
    say: &Obj<'_>,
) -> PyResult<bool> {
    let dry = dry_run.is_truthy()?;
    start(
        dry,
        !dry && running.is_truthy()?,
        |action| match action {
            Action::ClearUpdate => clear.call1((user,))?.is_truthy(),
            Action::Activate => activate.call1((user,))?.is_truthy(),
        },
        |message| say.call1((message,)).map(|_| ()),
    )
}

#[pyfunction]
#[pyo3(signature = (user, mod_name, os, open, json))]
fn profile_enable<'py>(
    user: &Obj<'py>,
    mod_name: Option<&Obj<'py>>,
    os: &Obj<'py>,
    open: &Obj<'py>,
    json: &Obj<'py>,
) -> PyResult<bool> {
    let py = user.py();
    let (folder, file, key, desired) = if mod_name.is_some() {
        ("mods", "db.json", "active", true)
    } else {
        ("settings", "settings.json", "disableModsAfterUpdate", false)
    };
    let path = os
        .getattr("path")?
        .call_method1("join", (user, folder, file))?;
    let data = match load_json(&path, open, json) {
        Ok(data) => data,
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            return Ok(false);
        }
        Err(e) => return Err(e),
    };
    let Ok(dict) = data.cast::<PyDict>() else {
        return Ok(false);
    };
    let entry = if let Some(name) = mod_name {
        let Some(mods) = dict.get_item("mods")? else {
            return Ok(false);
        };
        // Preserve the malformed non-object 'mods' error from the game's DB.
        mods.call_method1("get", (name,))?
    } else {
        data.clone()
    };
    let Ok(entry) = entry.cast::<PyDict>() else {
        return Ok(false);
    };
    // JSON integers 0 and 1 compare equal to False and True but must not trigger writes.
    let Some(old) = entry.get_item(key)? else {
        return Ok(false);
    };
    if !old.is(PyBool::new(py, !desired)) {
        return Ok(false);
    }
    entry.set_item(key, desired)?;
    let tmp = path.add(".bnge-tmp")?;
    let result =
        dump_json(&tmp, &data, open, json).and_then(|()| os.call_method1("replace", (&tmp, &path)));
    match result {
        Ok(_) => Ok(true),
        Err(e) if !desired && e.is_instance_of::<PyOSError>(py) => {
            if let Err(cleanup) = os.call_method1("remove", (&tmp,)) {
                if !cleanup.is_instance_of::<PyOSError>(py) {
                    return Err(cleanup);
                }
            }
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PROFILE_ENABLE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(profile_enable, m)?)?;
    m.add_function(wrap_pyfunction!(profile_start, m)?)
}
