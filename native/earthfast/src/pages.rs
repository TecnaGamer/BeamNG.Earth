//! Dataset host and deploy decisions for pagesdata's Python fetchers and session objects.
//! The requests are pagesdata.py's: a daemon thread waiting for the network with Rust frames
//! below it delays the interpreter's exit and can crash it (manifest.rs unwinds the same way).
mod core;
use pyo3::{
    exceptions::PyException,
    intern,
    prelude::*,
    types::{PyDict, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;

fn field<'py>(manifest: &Obj<'py>, key: &Bound<'py, PyString>) -> PyResult<Obj<'py>> {
    let py = manifest.py();
    if let Ok(dict) = manifest.cast_exact::<PyDict>() {
        return Ok(dict
            .get_item(key)?
            .unwrap_or_else(|| py.None().into_bound(py)));
    }
    if manifest.is_instance(&py.get_type::<PyDict>())? {
        return manifest.call_method1(intern!(py, "get"), (key,));
    }
    Ok(py.None().into_bound(py))
}

#[pyfunction]
fn pages_build_of<'py>(manifest: &Obj<'py>) -> PyResult<Obj<'py>> {
    field(manifest, intern!(manifest.py(), "built"))
}

#[pyfunction]
fn pages_data_url<'py>(manifest: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = manifest.py();
    let value = field(manifest, intern!(py, "data"))?;
    if let Ok(s) = value.cast_exact::<PyString>() {
        if let Ok(url) = s.to_str() {
            return Ok(match core::data_root(url) {
                Some(trimmed) if trimmed.len() == url.len() => value,
                Some(url) => PyString::new(py, url).into_any(),
                None => py.None().into_bound(py),
            });
        }
    }
    // String subclasses and unpaired surrogates retain Python's object protocol.
    if value.is_instance(&py.get_type::<PyString>())?
        && value
            .call_method1("startswith", ("https://",))?
            .is_truthy()?
        && value.len()? > 8
    {
        value.call_method1("rstrip", ("/",))
    } else {
        Ok(py.None().into_bound(py))
    }
}

/// May Pages be asked after this error of the data host? Not after a 404 (it answers for the build) or a
/// deferred request, nor after an exit or an interrupt.
#[pyfunction]
fn pages_may_retry(net: &Obj<'_>, error: &Obj<'_>) -> PyResult<bool> {
    for name in ["NotFound", "Deferred"] {
        if error.is_instance(&net.getattr(name)?)? {
            return Ok(false);
        }
    }
    Ok(error.is_instance_of::<PyException>())
}

/// Is Pages' manifest looked at again?
#[pyfunction]
fn pages_due(now: f64, at: f64, ttl: f64, force: bool) -> bool {
    force || core::refresh(now, at, ttl)
}

/// (the build Pages' manifest names, its Last-Modified) of the answer to manifest.json.
#[pyfunction]
fn pages_seen<'py>(
    manifest: &Obj<'py>,
    response: &Obj<'py>,
    json: &Obj<'py>,
    modified: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = manifest.py();
    let text = response
        .getattr(intern!(py, "body"))?
        .call_method1("decode", ("utf-8",))?;
    let doc = json.call_method1("loads", (text,))?;
    let key = if doc.is_instance(&py.get_type::<PyDict>())? {
        manifest.call_method1("key", (doc,))?
    } else {
        py.None().into_bound(py)
    };
    Ok((key, modified.call1((response,))?))
}

/// The OtherBuild that says why rel is not read from Pages, or None: Pages serves this run's build, and (with
/// `shard`, the file's Last-Modified, given) the file is of the same deploy as the manifest.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pages_refusal<'py>(
    manifest: &Obj<'py>,
    net: &Obj<'py>,
    other_build: &Obj<'py>,
    rel: &Obj<'py>,
    url: &Obj<'py>,
    build: &Obj<'py>,
    deploy: Option<(Option<f64>, Option<f64>, f64)>,
) -> PyResult<Option<Obj<'py>>> {
    let py = manifest.py();
    let built = manifest.getattr(intern!(py, "built"))?;
    let other = build.ne(&built)?;
    let fmt = match deploy {
        None if build.is_none() || other => {
            "{0}: Pages serves build {1!r}, this run reads {2!r}: {3} not read there"
        }
        Some((lm, shard, tolerance))
            if other || core::different_deploy(lm, shard, tolerance, true) =>
        {
            "{0}: {3} is of another Pages deploy than its manifest's ({1!r}, this run reads {2!r})"
        }
        _ => return Ok(None),
    };
    let msg = PyString::new(py, fmt)
        .call_method1("format", (manifest.getattr("name")?, build, built, rel))?;
    let host = net.call_method1("host_of", (url,))?;
    other_build.call1((msg, url, host)).map(Some)
}

/// Do the manifest's and the file's Last-Modified say two deploys (then the manifest is looked at again)?
#[pyfunction]
fn pages_skewed(manifest: Option<f64>, shard: Option<f64>, tolerance: f64) -> bool {
    core::different_deploy(manifest, shard, tolerance, false)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PAGES_ABI", 2)?;
    m.add_function(wrap_pyfunction!(pages_may_retry, m)?)?;
    m.add_function(wrap_pyfunction!(pages_due, m)?)?;
    m.add_function(wrap_pyfunction!(pages_seen, m)?)?;
    m.add_function(wrap_pyfunction!(pages_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(pages_skewed, m)?)?;
    m.add_function(wrap_pyfunction!(pages_build_of, m)?)?;
    m.add_function(wrap_pyfunction!(pages_data_url, m)?)?;
    Ok(())
}
