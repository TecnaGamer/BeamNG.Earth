//! Maintain the installed tree during an update. Directory traversal stays
//! with the host for native path types, link semantics and callback order.
use pyo3::{exceptions::PyOSError, prelude::*, types::PyDict};

type Obj<'py> = Bound<'py, PyAny>;

#[derive(Clone, Copy)]
enum Delete {
    Unlink,
    Rmdir,
}

// The caller visits levels bottom-up. Inspect directories only after removing
// this level's files. A directory link is unlinked even if its target is full.
fn clear_level<P, E, D: Iterator<Item = Result<P, E>>>(
    files: impl Iterator<Item = Result<P, E>>,
    directories: impl FnOnce() -> Result<D, E>,
    keep: impl Fn(&P) -> Result<bool, E>,
    link: impl Fn(&P) -> Result<bool, E>,
    empty: impl Fn(&P) -> Result<bool, E>,
    mut delete: impl FnMut(Delete, P) -> Result<(), E>,
) -> Result<(), E> {
    for path in files {
        let path = path?;
        if !keep(&path)? {
            delete(Delete::Unlink, path)?;
        }
    }
    for path in directories()? {
        let path = path?;
        if link(&path)? {
            delete(Delete::Unlink, path)?;
        } else if empty(&path)? {
            delete(Delete::Rmdir, path)?;
        }
    }
    Ok(())
}

// A failed timestamp lookup or write is best effort for filesystem errors.
// Directory iteration and path construction failures must still propagate.
fn stamp_level<P, T, E>(
    files: impl Iterator<Item = Result<P, E>>,
    previous: impl Fn(&P) -> Result<T, E>,
    write: impl Fn(&P, T) -> Result<(), E>,
    filesystem_error: impl Fn(&E) -> bool,
) -> Result<(), E> {
    for path in files {
        let path = path?;
        if let Err(e) = previous(&path).and_then(|time| write(&path, time)) {
            if !filesystem_error(&e) {
                return Err(e);
            }
        }
    }
    Ok(())
}

fn paths<'a, 'py>(
    names: &'a Obj<'py>,
    directory: &'a Obj<'py>,
    path: &'a Obj<'py>,
) -> PyResult<impl Iterator<Item = PyResult<Obj<'py>>> + 'a> {
    Ok(names
        .try_iter()?
        .map(move |name| path.call_method1("join", (directory, name?))))
}

#[pyfunction]
fn install_clear_tree<'py>(dest: &Obj<'py>, keep: &Obj<'py>, os: &Obj<'py>) -> PyResult<()> {
    let options = PyDict::new(os.py());
    options.set_item("topdown", false)?;
    let path = os.getattr("path")?;
    for row in os
        .call_method("walk", (dest,), Some(&options))?
        .try_iter()?
    {
        let (dir, subdirs, names): (Obj<'_>, Obj<'_>, Obj<'_>) = row?.extract()?;
        clear_level(
            paths(&names, &dir, &path)?,
            || paths(&subdirs, &dir, &path),
            |full| {
                let name = path
                    .call_method1("relpath", (full, dest))?
                    .call_method1("replace", (os.getattr("sep")?, "/"))?;
                keep.contains(name)
            },
            |full| path.call_method1("islink", (full,))?.is_truthy(),
            |full| Ok(!os.call_method1("listdir", (full,))?.is_truthy()?),
            |action, full| {
                let method = match action {
                    Delete::Unlink => "remove",
                    Delete::Rmdir => "rmdir",
                };
                os.call_method1(method, (full,)).map(|_| ())
            },
        )?;
    }
    Ok(())
}

#[pyfunction]
fn install_stamp_times<'py>(dest: &Obj<'py>, old_times: &Obj<'py>, os: &Obj<'py>) -> PyResult<()> {
    let path = os.getattr("path")?;
    for row in os.call_method1("walk", (dest,))?.try_iter()? {
        let (dir, _, names): (Obj<'_>, Obj<'_>, Obj<'_>) = row?.extract()?;
        stamp_level(
            paths(&names, &dir, &path)?,
            |full| {
                let lookup = old_times.getattr("get")?;
                lookup.call1((path.call_method1("relpath", (full, dest))?,))
            },
            |full, time| os.call_method1("utime", (full, time)).map(|_| ()),
            |err| err.is_instance_of::<PyOSError>(os.py()),
        )?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INSTALL_TREE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(install_clear_tree, m)?)?;
    m.add_function(wrap_pyfunction!(install_stamp_times, m)?)?;
    Ok(())
}
