use earth_launcher::app_paths::permission::{self, Grant};
use pyo3::{
    exceptions::PyOSError,
    prelude::*,
    types::{PyDict, PyString},
};

#[pyfunction]
fn app_addon_key(repo: &Bound<'_, PyAny>) -> Option<String> {
    // Lone surrogates from a filesystem argument cannot match the ASCII grammar.
    permission::addon_key(repo.cast::<PyString>().ok()?.to_str().ok()?)
}

#[pyfunction]
fn app_answer_text<'py>(
    answer: &Bound<'py, PyAny>,
    option: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = answer.py();
    let text = if let Ok(value) = answer.cast_exact::<PyString>() {
        PyString::new(
            py,
            permission::answer_template(value.to_str().unwrap_or_default()),
        )
        .into_any()
    } else {
        // Preserve dictionary lookup for non-strings, including unhashable keys.
        let messages = PyDict::new(py);
        for &(key, value) in permission::ANSWERS {
            messages.set_item(key, value)?;
        }
        messages
            .get_item(answer)?
            .unwrap_or_else(|| PyString::new(py, permission::REFUSED).into_any())
    };
    let kw = PyDict::new(py);
    kw.set_item("option", option)?;
    text.call_method("format", (), Some(&kw))
}

#[pyfunction]
fn app_allow_addon(
    name: &Bound<'_, PyAny>,
    dd: &Bound<'_, PyAny>,
    data_dir: &Bound<'_, PyAny>,
    approvals: &Bound<'_, PyAny>,
    getpid: &Bound<'_, PyAny>,
    say: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = name.py();
    let trimmed = name.call_method0("strip")?;
    let repo = trimmed
        .cast::<PyString>()
        .ok()
        .and_then(|s| s.to_str().ok())
        .unwrap_or_default();
    let outcome = permission::allow_addon(repo, |key| -> PyResult<()> {
        let folder = if dd.is_truthy()? {
            dd.clone()
        } else {
            data_dir.call0()?
        };
        let kw = PyDict::new(py);
        kw.set_item("run", getpid.call0()?)?;
        approvals
            .call((folder,), Some(&kw))?
            .call_method1("allow", (key,))?;
        Ok(())
    });
    let line = match outcome {
        Grant::Invalid => PyString::new(
            py,
            "  --allow-addon: {!r} is not a GitHub repository (OWNER/NAME)",
        )
        .call_method1("format", (name,))?,
        Grant::Failed(e) if e.is_instance_of::<PyOSError>(py) => {
            PyString::new(py, "  --allow-addon: could not be saved ({})")
                .call_method1("format", (e.value(py),))?
        }
        Grant::Failed(e) => return Err(e),
        Grant::Saved => PyString::new(
            py,
            "  Add-on program from github.com/{}: allowed to run (kept for the next starts)",
        )
        .call_method1("format", (name.call_method0("strip")?,))?,
    };
    say.call1((line,))?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("APP_PERMISSION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(app_addon_key, m)?)?;
    m.add_function(wrap_pyfunction!(app_answer_text, m)?)?;
    m.add_function(wrap_pyfunction!(app_allow_addon, m)?)?;
    Ok(())
}
