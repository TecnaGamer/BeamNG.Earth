//! Install the one-shot Lua files before requesting a reload in the running game.
//! The host provides platform paths, file handles and the command transport.
use super::profileprefs::{mkdir, with_file};
use pyo3::{
    exceptions::PyOSError,
    prelude::*,
    types::{PyDict, PyList, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;

// Preserve partial writes and never send the command until every file is closed.
// Roll back only a refused command. An exception can mean the game received it.
fn publish<P, T, E>(
    paths: impl Iterator<Item = Result<P, E>>,
    mut scripts: impl Iterator<Item = Result<T, E>>,
    mut write: impl FnMut(P, T) -> Result<(), E>,
    send: impl FnOnce() -> Result<bool, E>,
    clear: impl FnOnce() -> Result<(), E>,
) -> Result<bool, E> {
    for path in paths {
        let path = path?;
        let Some(text) = scripts.next() else { break };
        write(path, text?)?;
    }
    let accepted = send()?;
    if !accepted {
        clear()?;
    }
    Ok(accepted)
}

#[pyfunction]
fn reload_paths<'py>(
    user: &Obj<'py>,
    scripts: &Obj<'py>,
    path: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = user.py();
    let files = PyList::empty(py);
    for rel in scripts.try_iter()? {
        let join = path.getattr("join")?;
        let parts = rel?.call_method1("split", ("/",))?;
        let mut args = vec![user.clone()];
        for part in parts.try_iter()? {
            args.push(part?);
        }
        files.append(join.call1(PyTuple::new(py, args)?)?)?;
    }
    Ok(files)
}

fn best_effort(py: Python<'_>, result: PyResult<Obj<'_>>) -> PyResult<()> {
    match result {
        Err(e) if !e.is_instance_of::<PyOSError>(py) => Err(e),
        _ => Ok(()),
    }
}

#[pyfunction]
fn reload_clear(user: &Obj<'_>, paths: &Obj<'_>, os: &Obj<'_>) -> PyResult<()> {
    let py = user.py();
    for path in paths.call1((user,))?.try_iter()? {
        best_effort(py, os.call_method1("remove", (path?,)))?;
    }
    // Only the modScript directory belongs to us. The extensions directory
    // may be shared with other mods. Keep path lookup in the OSError scope.
    let remove_dir = || {
        let rmdir = os.getattr("rmdir")?;
        let dirname = os.getattr("path")?.getattr("dirname")?;
        let first = paths.call1((user,))?.get_item(0)?;
        rmdir.call1((dirname.call1((first,))?,))
    };
    best_effort(py, remove_dir())
}

#[pyfunction]
fn reload_stage<'py>(
    user: &Obj<'py>,
    paths: &Obj<'py>,
    scripts: &Obj<'py>,
    send: &Obj<'py>,
    command: &Obj<'py>,
    clear: &Obj<'py>,
    io: (Obj<'py>, Obj<'py>),
) -> PyResult<bool> {
    let (os, open) = io;
    let paths = paths.call1((user,))?;
    let scripts = scripts.call_method0("values")?;
    let kw = PyDict::new(user.py());
    kw.set_item("encoding", "utf-8")?;
    kw.set_item("newline", "\n")?;
    publish(
        paths.try_iter()?,
        scripts.try_iter()?,
        |path, text| {
            let dir = os.getattr("path")?.call_method1("dirname", (&path,))?;
            mkdir(&os, &dir)?;
            let file = open.call((path, "w"), Some(&kw))?;
            with_file(file, |stream| stream.call_method1("write", (text,)))?;
            Ok(())
        },
        || send.call1((command,))?.is_truthy(),
        || clear.call1((user,)).map(|_| ()),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RELOAD_FILES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(reload_paths, m)?)?;
    m.add_function(wrap_pyfunction!(reload_clear, m)?)?;
    m.add_function(wrap_pyfunction!(reload_stage, m)?)?;
    Ok(())
}
