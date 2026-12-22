//! Cache selection for a launcher preference and earthd's parsed options.
//! Keep paths in their native Python representation for filesystem encodings,
//! Windows drive semantics and Python's expanduser behavior.
mod core;

use pyo3::{exceptions::PyOSError, prelude::*, types::PyString};

#[pyfunction]
fn launch_cache_preference<'py>(
    given: &Bound<'py, PyAny>,
    load: &Bound<'py, PyAny>,
    normalize: &Bound<'py, PyAny>,
    problem: &Bound<'py, PyAny>,
    prepare: &Bound<'py, PyAny>,
    save: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let trimmed = if given.is_none() {
        None
    } else {
        Some(given.call_method0("strip")?.cast_into::<PyString>()?)
    };
    // Only the ASCII reset keyword is compared. Never round-trip the path.
    let choice = core::Choice::parse(trimmed.as_ref().map(|s| s.to_string_lossy()).as_deref());
    let persist = !save.is_none();
    choice.resolve(
        persist,
        || {
            let saved = load.call0()?.call_method1("get", ("cacheDir",))?;
            Ok((saved.is_instance_of::<PyString>() && saved.is_truthy()?).then_some(saved))
        },
        || {
            if persist {
                let bad = problem.call1((given,))?;
                if bad.is_truthy()? {
                    return Err(PyOSError::new_err(bad.extract::<String>()?));
                }
            }
            let path = trimmed.as_ref().unwrap().call_method1("strip", ("\"",))?;
            normalize.call1((path,))
        },
        |path| prepare.call1((path,)).map(|_| ()),
        |path| save.call1((path,)).map(|_| ()),
    )
}

#[pyfunction]
fn launch_cache_options<'py>(
    parsed: &Bound<'py, PyAny>,
    default: &Bound<'py, PyAny>,
    normalize: &Bound<'py, PyAny>,
) -> PyResult<(Option<Bound<'py, PyAny>>, bool)> {
    let options = if parsed.getattr("refused")?.is_none() {
        let args = parsed.getattr("args")?;
        let path = args.getattr("cache_dir")?;
        Some((
            (!path.is_none()).then_some(path),
            args.getattr("offline")?.is_truthy()?,
        ))
    } else {
        None
    };
    let (path, offline) = core::server(options, default.is_truthy()?.then(|| default.clone()));
    Ok((path.map(|p| normalize.call1((p,))).transpose()?, offline))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_CACHE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_cache_preference, m)?)?;
    m.add_function(wrap_pyfunction!(launch_cache_options, m)?)?;
    Ok(())
}
