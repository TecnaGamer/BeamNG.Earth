//! Shared road plan markers and privacy gates. Keep the host's platform
//! path operations and setting callbacks until those services move to Rust.
use pyo3::{
    exceptions::{PyOSError, PyRuntimeError, PyStopIteration, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;

fn path<'py>(m: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = m.py();
    m.getattr(intern!(py, "os"))?.getattr(intern!(py, "path"))
}

fn optional_io<T>(py: Python<'_>, result: PyResult<T>, missing: T) -> PyResult<T> {
    match result {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            Ok(missing)
        }
        other => other,
    }
}

#[pyfunction]
fn mp_out_dir<'py>(m: &Obj<'py>, cache: &Obj<'py>, ns: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = m.py();
    let epoch = if ns.is_truthy()? {
        let tuple = py.get_type::<PyTuple>().call1((ns,))?;
        match tuple.len()? {
            0 => None,
            2 if tuple.get_item(0)?.eq(intern!(py, "decseen"))? => Some(tuple.get_item(1)?),
            // Archive-on and unknown namespaces have no upload queue.
            _ => return Ok(None),
        }
    } else {
        None
    };
    let join = path(m)?.getattr(intern!(py, "join"))?;
    let subdir = m.getattr(intern!(py, "SUBDIR"))?;
    let queue = match epoch {
        Some(raw) => {
            let n = py.get_type::<PyInt>().call1((raw,))?;
            intern!(py, "out-decseen-{}").call_method1(intern!(py, "format"), (n,))?
        }
        None => intern!(py, "out").clone().into_any(),
    };
    join.call1((cache, subdir, queue)).map(Some)
}

#[pyfunction]
fn mp_shares_plans(m: &Obj<'_>) -> PyResult<bool> {
    let py = m.py();
    Ok(!py
        .import(intern!(py, "revisit"))?
        .call_method0(intern!(py, "endpoint_session"))?
        .is_truthy()?)
}

#[pyfunction]
fn mp_active<'py>(m: &Obj<'py>, cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = m.py();
    if !cache.is_truthy()? {
        return false.into_bound_py_any(py);
    }
    let allowed = m.call_method0(intern!(py, "shares_plans"))?;
    if !allowed.is_truthy()? {
        return Ok(allowed);
    }
    let paths = path(m)?;
    let exists = paths.getattr(intern!(py, "exists"))?;
    let flag = paths.call_method1(
        intern!(py, "join"),
        (
            cache,
            m.getattr(intern!(py, "SUBDIR"))?,
            intern!(py, "active"),
        ),
    )?;
    exists.call1((flag,))
}

// Convert no more than four values, exactly as the unpacking generator
// would. A bad fourth item raises its conversion error before "too many".
fn cell_parts<'py>(cell: &Obj<'py>) -> PyResult<[Obj<'py>; 3]> {
    let py = cell.py();
    let mut values = cell.try_iter()?;
    let int = py.get_type::<PyInt>();
    let mut next = || -> PyResult<Option<Obj<'py>>> {
        values
            .next()
            .map(|v| {
                let value = v?;
                if value.cast_exact::<PyInt>().is_ok() {
                    Ok(value)
                } else {
                    match int.call1((value,)) {
                        // The old generator expression translated StopIteration
                        // from __int__ instead of treating it as end-of-input.
                        Err(e) if e.is_instance_of::<PyStopIteration>(py) => {
                            let err = PyRuntimeError::new_err("generator raised StopIteration");
                            err.set_context(py, Some(e.clone_ref(py)));
                            err.set_cause(py, Some(e));
                            Err(err)
                        }
                        result => result,
                    }
                }
            })
            .transpose()
    };
    let mut required = |n| {
        next()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 3, got {n})"))
        })
    };
    let parts = [required(0)?, required(1)?, required(2)?];
    if next()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok(parts)
}

fn basename<'py>(sig: &Obj<'py>, [z, x, y]: [Obj<'py>; 3], upload: bool) -> PyResult<Obj<'py>> {
    let py = sig.py();
    // Delegate formatting only where user-supplied types or large values
    // require Python's __format__, decimal conversion or surrogate handling.
    if let (Ok(s), Ok(z), Ok(x), Ok(y)) = (
        sig.cast_exact::<PyString>(),
        z.extract::<i64>(),
        x.extract::<i64>(),
        y.extract::<i64>(),
    ) {
        if let Ok(s) = s.to_str() {
            let prefix = if upload { "plans_" } else { "" };
            return format!("{prefix}{s}_{z}_{x}_{y}").into_bound_py_any(py);
        }
    }
    let pattern = if upload {
        intern!(py, "plans_{}_{}_{}_{}")
    } else {
        intern!(py, "{}_{}_{}_{}")
    };
    pattern.call_method1(intern!(py, "format"), (sig, z, x, y))
}

fn mkdir(m: &Obj<'_>, folder: &Obj<'_>) -> PyResult<()> {
    let py = m.py();
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "exist_ok"), true)?;
    m.getattr(intern!(py, "os"))?
        .call_method(intern!(py, "makedirs"), (folder,), Some(&kw))?;
    Ok(())
}

fn open_fn<'py>(m: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = m.py();
    let open = intern!(py, "open");
    match m.cast::<PyModule>()?.dict().get_item(open)? {
        Some(f) => Ok(f),
        None => py.import(intern!(py, "builtins"))?.getattr(open),
    }
}

fn touch(opener: &Obj<'_>, file: &Obj<'_>) -> PyResult<()> {
    let py = opener.py();
    opener
        .call1((file, intern!(py, "w")))?
        .call_method0(intern!(py, "close"))?;
    Ok(())
}

#[pyfunction]
fn mp_note_built<'py>(
    m: &Obj<'py>,
    cache: &Obj<'py>,
    sig: &Obj<'py>,
    cell: &Obj<'py>,
    ns: &Obj<'py>,
) -> PyResult<()> {
    let py = m.py();
    if !m
        .call_method1(intern!(py, "active"), (cache,))?
        .is_truthy()?
    {
        return Ok(());
    }
    let write = || {
        let dir = m.call_method1(intern!(py, "out_dir"), (cache, ns))?;
        if dir.is_none() {
            return Ok(());
        }
        mkdir(m, &dir)?;
        let parts = cell_parts(cell)?;
        let opener = open_fn(m)?;
        let join = path(m)?.getattr(intern!(py, "join"))?;
        let name = basename(sig, parts, true)?;
        let file = join.call1((dir, name))?;
        touch(&opener, &file)
    };
    optional_io(py, write(), ())
}

#[pyfunction]
fn mp_coming_path<'py>(
    m: &Obj<'py>,
    cache: &Obj<'py>,
    sig: &Obj<'py>,
    cell: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = m.py();
    let parts = cell_parts(cell)?;
    let join = path(m)?.getattr(intern!(py, "join"))?;
    let subdir = m.getattr(intern!(py, "SUBDIR"))?;
    let name = basename(sig, parts, false)?;
    join.call1((cache, subdir, intern!(py, "coming"), name))
}

#[pyfunction]
fn mp_coming<'py>(
    m: &Obj<'py>,
    cache: &Obj<'py>,
    sig: &Obj<'py>,
    cell: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = m.py();
    let absent = false.into_bound_py_any(py)?;
    if !m
        .call_method1(intern!(py, "active"), (cache,))?
        .is_truthy()?
    {
        return Ok(absent);
    }
    let check = || {
        let now = m
            .getattr(intern!(py, "time"))?
            .call_method0(intern!(py, "time"))?;
        let getmtime = path(m)?.getattr(intern!(py, "getmtime"))?;
        let file = m.call_method1(intern!(py, "_coming_path"), (cache, sig, cell))?;
        let age = now.sub(getmtime.call1((file,))?)?;
        age.rich_compare(
            m.getattr(intern!(py, "COMING_MAX_AGE_S"))?,
            pyo3::basic::CompareOp::Lt,
        )
    };
    optional_io(py, check(), absent)
}

#[pyfunction]
fn mp_mark<'py>(
    m: &Obj<'py>,
    cache: &Obj<'py>,
    sig: &Obj<'py>,
    cell: &Obj<'py>,
    on: &Obj<'py>,
) -> PyResult<()> {
    let py = m.py();
    let update = || {
        let file = m.call_method1(intern!(py, "_coming_path"), (cache, sig, cell))?;
        if on.is_truthy()? {
            let dir = path(m)?.call_method1(intern!(py, "dirname"), (&file,))?;
            mkdir(m, &dir)?;
            touch(&open_fn(m)?, &file)
        } else {
            m.getattr(intern!(py, "os"))?
                .call_method1(intern!(py, "remove"), (file,))?;
            Ok(())
        }
    };
    optional_io(py, update(), ())
}

#[pyfunction]
fn mp_local_only<'py>(m: &Obj<'py>, cell: &Obj<'py>) -> PyResult<bool> {
    let py = m.py();
    let roadz = py.import(intern!(py, "roadz"))?;
    let hk = roadz.call_method1(intern!(py, "hk_cell"), (cell,))?;
    let tags = if hk.is_truthy()? {
        hk
    } else {
        roadz.call_method1(intern!(py, "tlm_tags"), (cell,))?
    };
    tags.is_truthy()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mp_out_dir, m)?)?;
    m.add_function(wrap_pyfunction!(mp_shares_plans, m)?)?;
    m.add_function(wrap_pyfunction!(mp_active, m)?)?;
    m.add_function(wrap_pyfunction!(mp_note_built, m)?)?;
    m.add_function(wrap_pyfunction!(mp_coming_path, m)?)?;
    m.add_function(wrap_pyfunction!(mp_coming, m)?)?;
    m.add_function(wrap_pyfunction!(mp_mark, m)?)?;
    m.add_function(wrap_pyfunction!(mp_local_only, m)?)?;
    Ok(())
}
