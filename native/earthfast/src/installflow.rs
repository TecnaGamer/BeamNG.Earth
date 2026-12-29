//! Mod publication. The launcher and source installer share this flow.
//! The temporary host callbacks retain the platform paths, texture codec,
//! copy semantics, and existing prompt and diagnostic sinks.
//! install_begin, then the host's texture plan, then install_apply: the plan
//! may download, so it never runs under a frame of this module.
mod core;
use self::core::Action;
use super::profileprefs::mkdir;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PySet, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Sources<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

// Ask the host formatter for the same Unicode path representation and
// decimal rounding as the installed command-line interface.
fn message<'py, A: pyo3::call::PyCallArgs<'py>>(
    py: Python<'py>,
    template: &str,
    args: A,
) -> PyResult<Obj<'py>> {
    PyString::new(py, template).call_method1("format", args)
}

fn texture_result<'py>(
    textures: &Obj<'py>,
    fail: &Obj<'py>,
    template: &str,
    result: PyResult<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = textures.py();
    match result {
        Err(e) if e.matches(py, textures.getattr("TexturesError")?)? => {
            let text = message(py, template, (e.value(py),))?;
            if let Err(fatal) = fail.call1((text,)) {
                if !fatal.value(py).is(e.value(py)) {
                    fatal.set_context(py, Some(e));
                }
                return Err(fatal);
            }
            Err(e)
        }
        other => other,
    }
}

fn counts<'py>(result: &Obj<'py>) -> PyResult<Three<'py>> {
    let mut values = result.try_iter()?;
    let mut next = |i| {
        values.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 3, got {i})"))
        })
    };
    let triple = (next(0)?, next(1)?, next(2)?);
    if values.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok(triple)
}

/// Before the texture plan: the source and zipped copy checks, and the mod
/// turned back on. -> had it been turned off in the game's mod list
#[pyfunction]
#[pyo3(signature=(user, dry, running, sources, activation, say, fail))]
fn install_begin<'py>(
    user: &Obj<'py>,
    dry: &Obj<'py>,
    running: &Obj<'py>,
    sources: Three<'py>,
    activation: Three<'py>,
    say: &Obj<'py>,
    fail: &Obj<'py>,
) -> PyResult<bool> {
    let py = user.py();
    let (src, name, os) = sources;
    let (start, disable, activate) = activation;
    let path = os.getattr("path")?;
    if !path.call_method1("isdir", (&src,))?.is_truthy()? {
        let missing = concat!(
            "the mod folder is missing: {}\n",
            "  Run install.py from the unzipped BeamNG.Earth folder."
        );
        fail.call1((message(py, missing, (&src,))?,))?;
    }
    let packed = path.call_method1("join", (user, "mods", name.add(".zip")?))?;
    if path.call_method1("isfile", (&packed,))?.is_truthy()? {
        let duplicate = concat!(
            "Note: there is also a zipped copy at {}",
            "; remove it so the game does not load two versions."
        );
        say.call1((message(py, duplicate, (packed,))?,))?;
    }
    start
        .call1((user, dry, running, disable, activate, say))?
        .is_truthy()
}

/// todo: the host's texture plan, made after install_begin.
#[pyfunction]
#[pyo3(signature=(user, flags, enabled, todo, sources, files, ui))]
fn install_apply<'py>(
    user: &Obj<'py>,
    flags: Three<'py>,
    enabled: bool,
    todo: Obj<'py>,
    sources: Sources<'py>,
    files: Three<'py>,
    ui: Three<'py>,
) -> PyResult<Option<&'static str>> {
    let py = user.py();
    let (yes, dry, quiet) = flags;
    let (src, name, os, shutil, textures) = sources;
    let (hash, sync, generated) = files;
    let (say, fail, ask) = ui;
    let path = os.getattr("path")?;
    let note = |text: Obj<'py>| -> PyResult<()> {
        if !quiet.is_truthy()? {
            say.call1((text,))?;
        }
        Ok(())
    };
    let dest = path.call_method1("join", (user, "mods", "unpacked", &name))?;
    let made = textures.call_method1("generated", (&todo,))?;
    let current = || -> PyResult<bool> {
        let installed = hash.call1((&dest, &made))?;
        let source = hash.call1((&src, &made))?;
        Ok(installed.eq(source)?
            && textures
                .call_method1("current", (&dest, &todo))?
                .is_truthy()?)
    };
    let confirm = || -> PyResult<bool> {
        if yes.is_truthy()? && quiet.is_truthy()? {
            return Ok(true);
        }
        let q = message(
            py,
            "Mod: an older copy is installed in {}. Replace it?",
            (&dest,),
        )?;
        ask.call1((q, &yes))?.is_truthy()
    };
    let exists = path.call_method1("isdir", (&dest,))?.is_truthy()?;
    let replace = match core::choose(exists, enabled, current, confirm, || dry.is_truthy())? {
        Action::Current { enabled } => {
            note(message(py, "Mod: already up to date in {}", (&dest,))?)?;
            return Ok(Some(if enabled { "enabled" } else { "current" }));
        }
        Action::Kept => {
            let kept = "Mod: kept the installed copy (it may not match this server version).";
            note(PyString::new(py, kept).into_any())?;
            return Ok(Some("kept"));
        }
        Action::Preview { replace } => {
            let text = if replace {
                "(dry run) would replace {}"
            } else {
                "(dry run) would copy the mod to {}"
            };
            say.call1((message(py, text, (&dest,))?,))?;
            return Ok(None);
        }
        Action::Copy { replace } => replace,
    };
    let keep = if replace {
        // An update rewrites the installed copy in place: a running game watches these folders, and an unchanged
        // file keeps its times (sync). The textures that would be made the same again stay, and so do the files
        // made at install time (generated).
        let keep = textures.call_method1("reusable", (&dest, &todo))?;
        let spared = py.get_type::<PySet>().call1((generated,))?;
        sync.call1((src, &dest, keep.bitor(spared)?))?;
        keep
    } else {
        mkdir(&os, &path.call_method1("dirname", (&dest,))?)?;
        let copy = PyDict::new(py);
        copy.set_item(
            "ignore",
            shutil.call_method1("ignore_patterns", ("__pycache__", "*.pyc", ".DS_Store"))?,
        )?;
        copy.set_item("dirs_exist_ok", true)?;
        shutil.call_method("copytree", (src, &dest), Some(&copy))?;
        PySet::empty(py)?.into_any()
    };
    if keep.len()? < todo.len()? {
        let pending = todo.len()? as i128 - keep.len()? as i128;
        say.call1((format!(
            "Mod: making its textures ({pending} of {}; once per update) ...",
            todo.len()?
        ),))?;
    }
    let build = textures.call_method1("build", (&dest, todo, keep));
    let built = texture_result(
        &textures,
        &fail,
        "the mod's textures could not be made: {}",
        build,
    )?;
    let (encoded, reused, seconds) = counts(&built)?;
    if encoded.is_truthy()? {
        note(message(
            py,
            "Mod: {} textures made in {:.1f} s ({} kept)",
            (encoded, seconds, reused),
        )?)?;
    }
    note(message(py, "Mod: installed to {}", (dest,))?)?;
    Ok(Some(if replace { "updated" } else { "installed" }))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INSTALL_FLOW_ABI", 1)?;
    m.add_function(wrap_pyfunction!(install_begin, m)?)?;
    m.add_function(wrap_pyfunction!(install_apply, m)?)?;
    Ok(())
}
