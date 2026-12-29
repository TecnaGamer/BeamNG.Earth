//! Publish changed files before pruning stale entries. The game may read the
//! live level throughout an update. Keep the host's path and filesystem semantics.
use pyo3::{
    exceptions::PyOSError,
    prelude::*,
    types::{PyDict, PyList, PySet, PySlice},
};

type Obj<'py> = Bound<'py, PyAny>;

fn ignore_io(result: PyResult<Obj<'_>>, py: Python<'_>) -> PyResult<()> {
    match result {
        Err(e) if !e.is_instance_of::<PyOSError>(py) => Err(e),
        _ => Ok(()),
    }
}

fn unchanged<'py>(
    os: &Obj<'py>,
    path: &Obj<'py>,
    cmp: &Obj<'py>,
    src: &Obj<'py>,
    dst: &Obj<'py>,
) -> PyResult<bool> {
    if !path.call_method1("isfile", (dst,))?.is_truthy()?
        || path.call_method1("islink", (dst,))?.is_truthy()?
    {
        return Ok(false);
    }
    let before = os.call_method1("stat", (dst,))?;
    let kw = PyDict::new(os.py());
    kw.set_item("shallow", false)?;
    if !cmp.call_method("cmp", (src, dst), Some(&kw))?.is_truthy()? {
        return Ok(false);
    }
    let after = os.call_method1("stat", (dst,))?;
    let times = |st: &Obj<'py>| -> PyResult<(i128, i128)> {
        Ok((
            st.getattr("st_atime_ns")?.extract()?,
            st.getattr("st_mtime_ns")?.extract()?,
        ))
    };
    let original = times(&before)?;
    if times(&after)? != original {
        let kw = PyDict::new(os.py());
        kw.set_item("ns", original)?;
        os.call_method("utime", (dst,), Some(&kw))?;
    }
    Ok(true)
}

#[pyfunction]
fn install_sync_tree<'py>(
    src: &Obj<'py>,
    dest: &Obj<'py>,
    keep: &Obj<'py>,
    os: &Obj<'py>,
    shutil: &Obj<'py>,
) -> PyResult<()> {
    let py = os.py();
    let cmp = py.import("filecmp")?.into_any();
    let path = os.getattr("path")?;
    let ignore = shutil.call_method1("ignore_patterns", ("__pycache__", "*.pyc", ".DS_Store"))?;
    let retained = py.get_type::<PySet>().call1((keep,))?;
    let files = PySet::empty(py)?;
    let dirs = PySet::empty(py)?;
    let kw = PyDict::new(py);
    kw.set_item("exist_ok", true)?;
    let relative = |dir: &Obj<'py>, name: &Obj<'py>| -> PyResult<Obj<'py>> {
        if dir.eq(".")? {
            Ok(name.clone())
        } else {
            path.call_method1("join", (dir, name))
        }
    };
    for row in os.call_method1("walk", (src,))?.try_iter()? {
        let (dir, children, names): (Obj<'_>, Obj<'_>, Obj<'_>) = row?.extract()?;
        let skip = ignore.call1((&dir, children.add(&names)?))?;
        let visit = PyList::empty(py);
        for name in children.try_iter()? {
            let name = name?;
            if !skip.contains(&name)? {
                visit.append(name)?;
            }
        }
        // os.walk observes in-place changes to the directory list.
        children.set_item(PySlice::full(py), visit)?;
        let folder = path.call_method1("relpath", (&dir, src))?;
        if !folder.eq(".")? {
            dirs.add(&folder)?;
            os.call_method(
                "makedirs",
                (path.call_method1("join", (dest, &folder))?,),
                Some(&kw),
            )?;
        }
        for name in names.try_iter()? {
            let name = name?;
            if skip.contains(&name)? {
                continue;
            }
            let rel = relative(&folder, &name)?;
            files.add(rel.call_method1("replace", (os.getattr("sep")?, "/"))?)?;
            let from = path.call_method1("join", (src, &rel))?;
            let to = path.call_method1("join", (dest, &rel))?;
            match unchanged(os, &path, &cmp, &from, &to) {
                Ok(true) => continue,
                Err(e) if !e.is_instance_of::<PyOSError>(py) => return Err(e),
                _ => {}
            }
            os.call_method(
                "makedirs",
                (path.call_method1("dirname", (&to,))?,),
                Some(&kw),
            )?;
            let tmp = to.add(".bnge-tmp")?;
            shutil.call_method1("copyfile", (&from, &tmp))?;
            os.call_method1("utime", (&tmp, py.None()))?;
            os.call_method1("replace", (&tmp, &to))?;
        }
    }
    let keep_all = files.call_method1("__or__", (retained,))?;
    let kw = PyDict::new(py);
    kw.set_item("topdown", false)?;
    for row in os.call_method("walk", (dest,), Some(&kw))?.try_iter()? {
        let (dir, children, names): (Obj<'_>, Obj<'_>, Obj<'_>) = row?.extract()?;
        let folder = path.call_method1("relpath", (&dir, dest))?;
        for name in names.try_iter()? {
            let name = name?;
            let full = path.call_method1("join", (&dir, &name))?;
            let rel =
                relative(&folder, &name)?.call_method1("replace", (os.getattr("sep")?, "/"))?;
            if !keep_all.contains(rel)? {
                ignore_io(os.call_method1("remove", (full,)), py)?;
            }
        }
        for name in children.try_iter()? {
            let full = path.call_method1("join", (&dir, name?))?;
            if path.call_method1("islink", (&full,))?.is_truthy()? {
                ignore_io(os.call_method1("remove", (full,)), py)?;
            }
        }
        if !folder.eq(".")? && !dirs.contains(&folder)? {
            ignore_io(os.call_method1("rmdir", (&dir,)), py)?;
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
    m.add("INSTALL_TREE_ABI", 2)?;
    m.add_function(wrap_pyfunction!(install_sync_tree, m)?)?;
    m.add_function(wrap_pyfunction!(install_stamp_times, m)?)?;
    Ok(())
}
