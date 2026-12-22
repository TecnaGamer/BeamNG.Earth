//! Temporary bindings for pagesdata's Python fetchers and session objects.
mod core;
use self::core::{Failure, FetchError};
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

fn join<'py>(base: &Obj<'py>, rel: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let (Ok(left), Ok(right)) = (base.cast_exact::<PyString>(), rel.cast_exact::<PyString>()) {
        if let (Ok(left), Ok(right)) = (left.to_str(), right.to_str()) {
            return Ok(PyString::new(base.py(), &format!("{left}/{right}")).into_any());
        }
    }
    PyString::new(base.py(), "{}/{}").call_method1("format", (base, rel))
}

fn get<'py>(fetcher: &Obj<'py>, url: &Obj<'py>, kind: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = fetcher.py();
    let kw = PyDict::new(py);
    kw.set_item(intern!(py, "kind"), kind)?;
    fetcher.call_method(intern!(py, "get"), (url,), Some(&kw))
}

fn retrieve<'py>(
    net: &Obj<'py>,
    data: &Obj<'py>,
    rel: &Obj<'py>,
    kind: &Obj<'py>,
    fetcher: impl FnOnce() -> PyResult<Obj<'py>>,
    pages: impl FnOnce() -> PyResult<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = data.py();
    let primary = || {
        let try_host = || get(&fetcher()?, &join(data, rel)?, kind)?.getattr(intern!(py, "body"));
        try_host().map_err(|e| {
            for name in ["NotFound", "Deferred"] {
                match net.getattr(name) {
                    Ok(cls) if e.is_instance(py, &cls) => return Failure::Terminal(e),
                    Err(err) => return Failure::Terminal(err),
                    _ => {}
                }
            }
            classify(py, e)
        })
    };
    match core::fetch(data.is_truthy()?, primary, || {
        pages().map_err(|e| classify(py, e))
    }) {
        Ok(bytes) => Ok(bytes),
        Err(FetchError::Single(e)) => Err(e),
        Err(FetchError::Both { primary, pages }) => {
            // Equivalent of "raise first from None" in the Pages error handler.
            let first = primary.value(py);
            if !first.is(pages.value(py)) {
                first.setattr("__context__", pages.value(py))?;
            }
            first.setattr("__cause__", py.None())?;
            Err(primary)
        }
    }
}

fn classify(py: Python<'_>, e: PyErr) -> Failure<PyErr> {
    if e.is_instance_of::<PyException>(py) {
        Failure::Retry(e)
    } else {
        Failure::Terminal(e)
    }
}

#[pyfunction]
fn pages_fetch_data<'py>(
    net: &Obj<'py>,
    fetcher: &Obj<'py>,
    data: &Obj<'py>,
    pages: &Obj<'py>,
    rel: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = net.py();
    retrieve(
        net,
        data,
        rel,
        kind,
        || Ok(fetcher.clone()),
        || get(fetcher, &join(pages, rel)?, kind)?.getattr(intern!(py, "body")),
    )
}

#[pyfunction]
fn pages_fetch<'py>(
    net: &Obj<'py>,
    manifest: &Obj<'py>,
    rel: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = manifest.py();
    let data = manifest.getattr(intern!(py, "data"))?;
    retrieve(
        net,
        &data,
        rel,
        kind,
        || manifest.getattr(intern!(py, "fetcher")),
        || manifest.call_method1(intern!(py, "_from_pages"), (rel, kind)),
    )
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pages_look<'py>(
    manifest: &Obj<'py>,
    kind: &Obj<'py>,
    force: &Obj<'py>,
    time: &Obj<'py>,
    json: &Obj<'py>,
    log: &Obj<'py>,
    modified: &Obj<'py>,
    ttl: f64,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = manifest.py();
    let now = time.call_method0(intern!(py, "monotonic"))?;
    let (at, build, lm): (Obj<'_>, Obj<'_>, Obj<'_>) = manifest
        .call_method0(intern!(py, "_read_pages_seen"))?
        .extract()?;
    if !force.is_truthy()? && !core::refresh(now.extract()?, at.extract()?, ttl) {
        return Ok((build, lm));
    }
    // No session lock held over I/O or a caller's key function.
    let load = || -> PyResult<_> {
        let fetcher = manifest.getattr(intern!(py, "fetcher"))?;
        let url = join(
            &manifest.getattr(intern!(py, "base"))?,
            &PyString::new(py, "manifest.json").into_any(),
        )?;
        let response = get(&fetcher, &url, kind)?;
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
    };
    let (build, lm) = match load() {
        Ok(pair) => pair,
        Err(e) if e.is_instance_of::<PyException>(py) => {
            log.call_method1(
                "debug",
                (
                    "%s: Pages' manifest: %s: %s",
                    manifest.getattr("name")?,
                    e.get_type(py).name()?,
                    e.value(py),
                ),
            )?;
            (py.None().into_bound(py), py.None().into_bound(py))
        }
        Err(e) => return Err(e),
    };
    manifest.call_method1(intern!(py, "_save_pages_seen"), ((now, &build, &lm),))?;
    Ok((build, lm))
}

#[pyfunction]
fn pages_from_pages<'py>(
    manifest: &Obj<'py>,
    rel: &Obj<'py>,
    kind: &Obj<'py>,
    modified: &Obj<'py>,
    other_build: &Obj<'py>,
    net: &Obj<'py>,
    tolerance: f64,
) -> PyResult<Obj<'py>> {
    let py = manifest.py();
    let url = join(&manifest.getattr(intern!(py, "base"))?, rel)?;
    let fetch = || get(&manifest.getattr(intern!(py, "fetcher"))?, &url, kind);
    if manifest.getattr(intern!(py, "any_build"))?.is_truthy()? {
        return fetch()?.getattr(intern!(py, "body"));
    }
    let reject = |fmt: &str, build: &Obj<'py>| -> PyResult<Obj<'py>> {
        let msg = PyString::new(py, fmt).call_method1(
            "format",
            (
                manifest.getattr("name")?,
                build,
                manifest.getattr(intern!(py, "built"))?,
                rel,
            ),
        )?;
        let host = net.call_method1("host_of", (&url,))?;
        Err(PyErr::from_value(other_build.call1((msg, &url, host))?))
    };
    let (build, lm): (Obj<'_>, Option<f64>) = manifest
        .call_method1(intern!(py, "_pages_look"), (kind,))?
        .extract()?;
    if build.is_none() || build.ne(manifest.getattr(intern!(py, "built"))?)? {
        return reject(
            "{0}: Pages serves build {1!r}, this run reads {2!r}: {3} not read there",
            &build,
        );
    }
    let response = fetch()?;
    let shard = modified.call1((&response,))?.extract()?;
    if core::different_deploy(lm, shard, tolerance, false) {
        let kw = PyDict::new(py);
        kw.set_item("force", true)?;
        let (build, lm): (Obj<'_>, Option<f64>) = manifest
            .call_method(intern!(py, "_pages_look"), (kind,), Some(&kw))?
            .extract()?;
        if build.ne(manifest.getattr(intern!(py, "built"))?)?
            || core::different_deploy(lm, shard, tolerance, true)
        {
            return reject(
                "{0}: {3} is of another Pages deploy than its manifest's ({1!r}, this run reads {2!r})",
                &build,
            );
        }
    }
    response.getattr(intern!(py, "body"))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PAGES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(pages_fetch, m)?)?;
    m.add_function(wrap_pyfunction!(pages_look, m)?)?;
    m.add_function(wrap_pyfunction!(pages_from_pages, m)?)?;
    m.add_function(wrap_pyfunction!(pages_build_of, m)?)?;
    m.add_function(wrap_pyfunction!(pages_data_url, m)?)?;
    m.add_function(wrap_pyfunction!(pages_fetch_data, m)?)?;
    Ok(())
}
