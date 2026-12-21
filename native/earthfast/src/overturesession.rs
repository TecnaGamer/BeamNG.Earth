//! Release policy for the single Overture snapshot used by a game session.
//! The host owns transport, JSON and gzip codecs and the two worker threads.
mod core;
use pyo3::{
    exceptions::{PyException, PyRecursionError, PyTypeError, PyValueError},
    prelude::*,
    types::{PyByteArray, PyBytes, PyDict, PyString, PyTuple},
};
use std::{fs, path::PathBuf};

type Object<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn overture_switch_parse<'py>(
    body: &Object<'py>,
    limit: usize,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = body.py();
    if !(body.is_instance_of::<PyBytes>()
        || body.is_instance_of::<PyByteArray>()
        || body.is_instance_of::<PyString>())
        || body.len()? > limit
    {
        return Ok(None);
    }
    match py.import("json")?.call_method1("loads", (body,)) {
        Ok(doc) => Ok(doc.cast_into::<PyDict>().ok()),
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn overture_switch_read(
    py: Python<'_>,
    path: PathBuf,
    limit: usize,
) -> PyResult<Option<Bound<'_, PyDict>>> {
    let Some(bytes) = py.detach(|| core::bounded(&path, limit)) else {
        return Ok(None);
    };
    let body = PyBytes::new(py, &bytes);
    drop(bytes);
    overture_switch_parse(body.as_any(), limit)
}

#[pyfunction]
fn overture_publish(path: PathBuf, doc: &Object<'_>, limit: Option<usize>) -> PyResult<bool> {
    let py = doc.py();
    let text = match py.import("json")?.call_method1("dumps", (doc,)) {
        Ok(v) => v,
        Err(e)
            if limit.is_some()
                && (e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyRecursionError>(py)) =>
        {
            return Ok(false)
        }
        Err(e) => return Err(e),
    };
    // json.dumps defaults to ASCII escapes. Recheck the resulting wire size:
    // numbers and non-ASCII characters may grow during serialization.
    let bytes = text.extract::<&str>()?.as_bytes();
    if limit.is_some_and(|cap| bytes.len() > cap) {
        return Ok(false);
    }
    Ok(py.detach(|| core::publish(&path, bytes).is_ok()))
}

#[pyfunction]
fn overture_switch<'py>(
    api: &Object<'py>,
    get: &Object<'py>,
    path: &Object<'py>,
    now: f64,
    ttl: f64,
) -> PyResult<Object<'py>> {
    let py = api.py();
    if !path.is_none() {
        let local: PathBuf = path.extract()?;
        if py.detach(|| core::fresh(&local, now, ttl)) {
            let doc = api.call_method1("read_switch_file", (path,))?;
            if !doc.is_none() {
                return Ok(doc);
            }
        }
    }
    let fetch = || -> PyResult<_> {
        let doc = api.call_method1("get_switch", (get,))?;
        if !doc.is_none() && !path.is_none() {
            api.call_method1("keep_switch", (path, &doc))?;
        }
        Ok(doc)
    };
    match fetch() {
        Ok(doc) if !doc.is_none() => return Ok(doc),
        Err(e) if !e.is_instance_of::<PyException>(py) => return Err(e),
        _ => (),
    }
    if path.is_none() {
        Ok(py.None().into_bound(py))
    } else {
        api.call_method1("read_switch_file", (path,))
    }
}

#[pyfunction]
fn overture_check(
    release: &str,
    get: &Object<'_>,
    root: &str,
    schemas: Vec<String>,
) -> PyResult<(bool, String)> {
    let py = get.py();
    let loads = py.import("json")?.getattr("loads")?;
    let read = |url: &str| loads.call1((get.call1((url,))?,));
    let doc = read(&format!("{root}/catalog.json"))?;
    let absolute = format!("{root}/{release}/catalog.json");
    let relative = format!("./{release}/catalog.json");
    // No set of every link. Stop as soon as this release is listed.
    let relation = pyo3::intern!(py, "rel");
    let child = pyo3::intern!(py, "child");
    let href_key = pyo3::intern!(py, "href");
    let mut found = false;
    for entry in doc
        .call_method1("get", ("links", PyTuple::empty(py)))?
        .try_iter()?
    {
        let entry = entry?;
        let Ok(link) = entry.cast::<PyDict>() else {
            continue;
        };
        if let Some(rel) = link.get_item(relation)? {
            if !rel.eq(child)? {
                continue;
            }
        } else {
            continue;
        }
        if let Some(href) = link.get_item(href_key)? {
            if href
                .extract::<&str>()
                .is_ok_and(|url| core::listed(url, &absolute, &relative))
            {
                found = true;
                break;
            }
        }
    }
    if !found {
        return Ok((false, "not listed in Overture's STAC catalogue".into()));
    }
    let catalog = read(&absolute)?;
    if !catalog.is_instance_of::<PyDict>()
        || !catalog
            .call_method1("get", ("release:version",))?
            .eq(release)?
    {
        return Ok((false, "its STAC catalogue names another release".into()));
    }
    let schema = catalog
        .call_method1("get", ("schema:version",))?
        .str()?
        .extract::<String>()?;
    if !schemas.contains(&schema) {
        return Ok((
            false,
            format!("schema {schema} (this build reads {})", schemas.join(", ")),
        ));
    }
    Ok((true, schema))
}

#[pyfunction]
fn overture_online<'py>(
    api: &Object<'py>,
    doc: &Object<'py>,
    get: &Object<'py>,
    cache: &Object<'py>,
) -> PyResult<(Object<'py>, String)> {
    let own = api.getattr("RELEASE")?;
    let on = doc.call_method1("get", ("overture",))?;
    let release = on
        .cast::<PyDict>()
        .ok()
        .map(|d| d.get_item("release"))
        .transpose()?
        .flatten();
    let Some(release) = release.filter(|v| !v.is_none()) else {
        return Ok((own, "the switch names none".into()));
    };
    if !api.call_method1("valid", (&release,))?.is_truthy()? {
        return Ok((
            own,
            format!("the switch's {} is not a release id", release.repr()?),
        ));
    }
    if release.eq(&own)? {
        return Ok((own, "the switch names the build's own".into()));
    }
    let (ok, why): (bool, String) = api.call_method1("check_stac", (&release, get))?.extract()?;
    if !ok {
        api.call_method1("forget", (cache, &release))?;
        return Ok((own, format!("the switch's {release} not taken: {why}")));
    }
    Ok((release, format!("the switch's, schema {why}")))
}

#[pyfunction]
fn overture_reject(py: Python<'_>, path: PathBuf) {
    py.detach(|| core::reject(&path))
}

#[pyfunction]
fn overture_fallback<'py>(
    api: &Object<'py>,
    cache: &Object<'py>,
    last: Option<PathBuf>,
) -> PyResult<(Object<'py>, String)> {
    let py = api.py();
    let own = api.getattr("RELEASE")?;
    let default = "no answer in time; the build's own";
    let Some(path) = last else {
        return Ok((own, default.into()));
    };
    let previous = match py.detach(|| fs::read_to_string(&path)) {
        Ok(text) => match py.import("json")?.call_method1("loads", (text,)) {
            Ok(doc) => Some(doc),
            Err(e) if e.is_instance_of::<PyValueError>(py) => None,
            Err(e) => return Err(e),
        },
        Err(_) => None,
    };
    let Some(previous) = previous else {
        return Ok((
            own,
            "no answer in time and no earlier session's release; the build's own".into(),
        ));
    };
    let Ok(previous) = previous.cast::<PyDict>() else {
        return Ok((own, default.into()));
    };
    let release = previous.call_method1("get", ("release",))?;
    if !api.call_method1("valid", (&release,))?.is_truthy()?
        || release.eq(&own)?
        || api
            .call_method1("order", (&release,))?
            .lt(api.call_method1("order", (&own,))?)?
    {
        return Ok((own, default.into()));
    }
    let rejected: PathBuf = api
        .call_method1("_rejected_path", (cache, &release))?
        .extract()?;
    if py.detach(|| rejected.exists()) {
        return Ok((
            own,
            format!("no answer in time; the last session's {release} was said no to"),
        ));
    }
    let schema = previous.call_method1("get", ("schema",))?.str()?;
    if !api.getattr("SUPPORTED_SCHEMAS")?.contains(schema)? {
        return Ok((
            own,
            format!("no answer in time; the last session's {release} is of another schema"),
        ));
    }
    let bundle = api.call_method1("local_bundle_path", (cache, &release))?;
    if !api
        .call_method1("read_bundle", (bundle, &release))?
        .is_truthy()?
    {
        return Ok((
            own,
            format!("no answer in time; the last session's {release} has no STAC index here"),
        ));
    }
    Ok((
        release,
        "no answer in time; the last session's (its STAC index kept here)".into(),
    ))
}

#[pyfunction]
fn overture_ready<'py>(
    thread: &Object<'py>,
    out: &Object<'py>,
    clock: &Object<'py>,
    deadline: f64,
) -> PyResult<Option<Object<'py>>> {
    if !thread.is_none() {
        let remaining = core::wait(deadline, clock.call0()?.extract()?);
        thread.call_method1("join", (remaining,))?;
    }
    if out.is_truthy()? {
        let entry = out.get_item(0)?;
        let value = entry.get_item(0)?;
        if !value.is_none() && core::ready(entry.get_item(1)?.extract()?, deadline) {
            return Ok(Some(value));
        }
    }
    Ok(None)
}

#[pyfunction]
fn overture_select<'py>(
    pick: &Object<'py>,
    own: &Object<'py>,
    key: &str,
) -> PyResult<(Object<'py>, String)> {
    let given = pick.getattr("_given")?;
    if given.is_truthy()? {
        return Ok((given, format!("{key} set")));
    }
    let ready = |thread: &str, out: &str| {
        pick.call_method1("_ready", (pick.getattr(thread)?, pick.getattr(out)?))
    };
    let live = ready("_thread", "_online")?;
    if !live.is_none() {
        return live.extract();
    }
    let disk = ready("_disk_thread", "_disk")?;
    if !disk.is_none() {
        let (release, mut why): (Object<'py>, String) = disk.extract()?;
        let error = pick.getattr("_error")?;
        if error.is_truthy()? {
            why.push_str(&format!(" ({error})"));
        }
        return Ok((release, why));
    }
    Ok((own.clone(), "nothing ready in time; the build's own".into()))
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("OVERTURE_SESSION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(overture_switch_parse, m)?)?;
    m.add_function(wrap_pyfunction!(overture_switch_read, m)?)?;
    m.add_function(wrap_pyfunction!(overture_publish, m)?)?;
    m.add_function(wrap_pyfunction!(overture_switch, m)?)?;
    m.add_function(wrap_pyfunction!(overture_check, m)?)?;
    m.add_function(wrap_pyfunction!(overture_online, m)?)?;
    m.add_function(wrap_pyfunction!(overture_reject, m)?)?;
    m.add_function(wrap_pyfunction!(overture_fallback, m)?)?;
    m.add_function(wrap_pyfunction!(overture_ready, m)?)?;
    m.add_function(wrap_pyfunction!(overture_select, m)?)?;
    Ok(())
}
