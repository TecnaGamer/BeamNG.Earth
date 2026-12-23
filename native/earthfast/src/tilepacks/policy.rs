//! Select tile products from the cached CDN switch. Preserve the startup order:
//! workers inherit request settings and zoom limits through the environment.
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn get<'py>(doc: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    if let Ok(map) = doc.cast_exact::<PyDict>() {
        return Ok(map
            .get_item(key)?
            .unwrap_or_else(|| doc.py().None().into_bound(doc.py())));
    }
    doc.call_method1(intern!(doc.py(), "get"), (key,))
}

fn or_empty<'py>(value: Obj<'py>) -> PyResult<Obj<'py>> {
    if value.is_truthy()? {
        Ok(value)
    } else {
        Ok(PyDict::new(value.py()).into_any())
    }
}

fn enabled(on: &Obj<'_>) -> PyResult<bool> {
    Ok(on.is_instance_of::<PyDict>() && get(on, "enabled")?.is_truthy()?)
}

fn setting<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
    key: &str,
) -> PyResult<Obj<'py>> {
    get(
        &cx.call_method1(intern!(cx.py(), "switch"), (fetcher, cache_dir))?,
        key,
    )
}

fn environ<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    cx.getattr(intern!(cx.py(), "os"))?
        .getattr(intern!(cx.py(), "environ"))
}

fn env<'py>(cx: &Ctx<'py>, key: &str) -> PyResult<Obj<'py>> {
    environ(cx)?
        .call_method1(intern!(cx.py(), "get"), (key, ""))?
        .call_method0(intern!(cx.py(), "strip"))
}

#[pyfunction]
pub(super) fn tp_max_lat<'py>(
    cx: &Ctx<'py>,
    on: &Obj<'py>,
    max_zoom: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = cx.py();
    let v = get(on, "max_lat")?;
    let scalar = (v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>())
        && !v.is_instance_of::<PyBool>();
    if !scalar && !v.is_instance_of::<PyDict>() {
        return Ok(None);
    }
    let limits = PyDict::new(py);
    let add = |z: &Obj<'py>, x: &Obj<'py>| {
        let key = py.get_type::<PyInt>().call1((z,))?;
        let limit = py.get_type::<PyFloat>().call1((x,))?;
        limits.set_item(key, limit)
    };
    if scalar {
        add(max_zoom, &v)?;
    } else {
        // Bad per-zoom limits discard the entire mapping. Scalar errors and
        // arithmetic overflow still reach the caller.
        let fill = || -> PyResult<()> {
            for pair in v.call_method0(intern!(cx.py(), "items"))?.try_iter()? {
                let pair = pair?;
                add(&pair.get_item(0)?, &pair.get_item(1)?)?;
            }
            Ok(())
        };
        if let Err(err) = fill() {
            if err.is_instance_of::<PyTypeError>(py) || err.is_instance_of::<PyValueError>(py) {
                return Ok(None);
            }
            return Err(err);
        }
    }
    Ok(Some(limits))
}

#[pyfunction]
pub(super) fn tp_chain<'py>(
    cx: &Ctx<'py>,
    names: &Obj<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = cx.py();
    let s2 = cx
        .getattr(intern!(cx.py(), "S2"))?
        .getattr(intern!(cx.py(), "name"))?;
    let fine = cx.getattr(intern!(cx.py(), "S2_FINE"))?;
    let aer = cx.getattr(intern!(cx.py(), "AER"))?;
    let sources = PyList::empty(py);
    for name in names.try_iter()? {
        let name = name?;
        if !s2.eq(&name)? && !fine.eq(&name)? && !aer.eq(&name)? {
            sources.append(name)?;
        }
    }

    let imagery = or_empty(setting(cx, fetcher, cache_dir, "imagery")?)?;
    let aerial = or_empty(imagery.call_method1(intern!(cx.py(), "get"), (&aer,))?)?;
    let flag = env(cx, "BNGE_AERIAL")?.call_method0(intern!(cx.py(), "lower"))?;
    if flag.eq("on")? || (!flag.eq("off")? && enabled(&aerial)?) {
        let packs = cx.getattr(intern!(cx.py(), "aerialpacksmod"))?;
        let log = cx.getattr(intern!(cx.py(), "log"))?;
        if !packs
            .call_method0(intern!(cx.py(), "avif_ok"))?
            .is_truthy()?
        {
            log.call_method1(
                intern!(cx.py(), "info"),
                (
                    "cdn: %s left out (this build's Pillow does not decode AVIF)",
                    &aer,
                ),
            )?;
        } else {
            if aerial.is_instance_of::<PyDict>()
                && get(&aerial, "request")?.is(&PyBool::new(py, false))
            {
                environ(cx)?.set_item("BNGE_AERIAL_REQUEST_URL", "off")?;
                packs.setattr(intern!(cx.py(), "REQUEST_URL"), "off")?;
            }
            log.call_method1(
                intern!(cx.py(), "info"),
                (
                    "cdn: %s on (%s)",
                    &aer,
                    cx.getattr(intern!(cx.py(), "imagerymod"))?
                        .getattr(intern!(cx.py(), "AERIAL_BASE"))?,
                ),
            )?;
            sources.insert(0, aer)?;
        }
    }

    let on = or_empty(imagery.call_method1(intern!(cx.py(), "get"), (&s2,))?)?;
    if !enabled(&on)? {
        return Ok(sources.to_tuple());
    }
    let before = cx.getattr(intern!(cx.py(), "BEFORE"))?;
    if !sources.contains(&before)? {
        return Ok(sources.to_tuple());
    }
    let index = sources.index(&before)?;
    let im = cx.getattr(intern!(cx.py(), "imagerymod"))?;
    let src = if on.contains("max_zoom")? {
        let set = im.getattr(intern!(cx.py(), "set_s2_max_zoom"))?;
        let zoom = on.get_item(intern!(cx.py(), "max_zoom"))?;
        let limits = cx.call_method1(
            intern!(cx.py(), "_max_lat"),
            (&on, on.get_item(intern!(cx.py(), "max_zoom"))?),
        )?;
        set.call1((zoom, limits))?
    } else {
        im.getattr(intern!(cx.py(), "SOURCES"))?.get_item(&s2)?
    };
    let zoom = src.getattr(intern!(cx.py(), "max_zoom"))?;
    let format = PyString::new(py, ", z{} to {:g} deg");
    let parts = PyList::empty(py);
    for pair in src.getattr(intern!(cx.py(), "zoom_max_lat"))?.try_iter()? {
        let pair = pair?;
        parts.append(format.call_method1(
            intern!(cx.py(), "format"),
            (pair.get_item(0)?, pair.get_item(1)?),
        )?)?;
    }
    let summary = PyString::new(py, "").call_method1(intern!(cx.py(), "join"), (parts,))?;
    cx.getattr(intern!(cx.py(), "log"))?.call_method1(
        intern!(cx.py(), "info"),
        (
            "cdn: %s on (%s, to zoom %d%s)",
            &s2,
            cx.getattr(intern!(cx.py(), "CDN_BASE"))?,
            zoom,
            summary,
        ),
    )?;

    let flag = env(cx, "BNGE_S2_FINE")?;
    let use_fine = !flag.eq("0")?
        && (flag.eq("1")?
            || !on
                .call_method1(intern!(cx.py(), "get"), ("fine", true))?
                .is(&PyBool::new(py, false)));
    sources.insert(index, s2)?;
    if use_fine {
        sources.insert(index + 2, fine)?;
    }
    Ok(sources.to_tuple())
}

#[pyfunction]
pub(super) fn tp_dem_release<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let dem = or_empty(setting(cx, fetcher, cache_dir, "dem")?)?;
    let on = or_empty(get(&dem, "bngmt")?)?;
    if !enabled(&on)? {
        return Ok(None);
    }
    let mut rel = get(&on, "release")?;
    if rel.is_instance_of::<PyString>() {
        rel = rel.call_method0(intern!(cx.py(), "strip"))?;
    }
    if !cx
        .call_method1(intern!(cx.py(), "release_ok"), (&rel,))?
        .is_truthy()?
    {
        cx.getattr(intern!(cx.py(), "log"))?.call_method1(
            intern!(cx.py(), "warning"),
            ("cdn: invalid Mapterhorn release %r", rel),
        )?;
        return Ok(None);
    }
    cx.getattr(intern!(cx.py(), "log"))?.call_method1(
        intern!(cx.py(), "info"),
        (
            "cdn: Mapterhorn packs %s on (%s)",
            &rel,
            cx.getattr(intern!(cx.py(), "CDN_BASE"))?,
        ),
    )?;
    Ok(Some(rel))
}

#[pyfunction]
pub(super) fn tp_decisions_on<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<bool> {
    let on = or_empty(setting(cx, fetcher, cache_dir, "decisions")?)?;
    let active = enabled(&on)?;
    if active {
        cx.getattr(intern!(cx.py(), "log"))?.call_method1(
            intern!(cx.py(), "info"),
            ("cdn: shared decision archives on",),
        )?;
        let key = "BNGE_DECISIONS_REQUEST";
        if get(&on, "request")?.is(&PyBool::new(cx.py(), true)) && !environ(cx)?.contains(key)? {
            environ(cx)?.set_item(key, "on")?;
        }
    }
    Ok(active)
}

#[pyfunction]
pub(super) fn tp_lidarz_on<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<bool> {
    let active = enabled(&or_empty(setting(cx, fetcher, cache_dir, "lidarz")?)?)?;
    if active {
        cx.getattr(intern!(cx.py(), "log"))?
            .call_method1(intern!(cx.py(), "info"), ("cdn: lidar road heights on",))?;
    }
    Ok(active)
}

#[pyfunction]
pub(super) fn tp_snowpack_version<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let on = setting(cx, fetcher, cache_dir, "snowpack")?;
    // Only JSON true opts in. An invalid version is distinct from opting out.
    if !on.is_instance_of::<PyDict>() || !get(&on, "enabled")?.is(&PyBool::new(cx.py(), true)) {
        return Ok(None);
    }
    let version = get(&on, "version")?;
    Ok(Some(if version.is_instance_of::<PyString>() {
        version
    } else {
        PyString::new(cx.py(), "").into_any()
    }))
}

#[pyfunction]
pub(super) fn tp_word_ok(cx: &Ctx<'_>, v: &Obj<'_>) -> PyResult<bool> {
    Ok(v.is_instance_of::<PyString>()
        && v.is_truthy()?
        && !v.contains("/")?
        && !v.contains("..")?
        && v.eq(v.call_method0(intern!(cx.py(), "strip"))?)?)
}

#[pyfunction]
pub(super) fn tp_bnwt_base<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
    release: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let on = or_empty(setting(cx, fetcher, cache_dir, "bnwt")?)?;
    if !enabled(&on)? {
        return Ok(None);
    }
    let rel = get(&on, "release")?;
    if !cx
        .call_method1(intern!(cx.py(), "_word_ok"), (&rel,))?
        .is_truthy()?
        || rel.ne(release)?
    {
        cx.getattr(intern!(cx.py(), "log"))?.call_method1(
            intern!(cx.py(), "info"),
            (
                "cdn: BNWT archives of %r not used (this process reads Overture %s)",
                rel,
                release,
            ),
        )?;
        return Ok(None);
    }
    cx.getattr(intern!(cx.py(), "log"))?.call_method1(
        intern!(cx.py(), "info"),
        (
            "cdn: BNWT archives %s on (%s)",
            rel,
            cx.getattr(intern!(cx.py(), "CDN_BASE"))?,
        ),
    )?;
    Ok(Some(cx.getattr(intern!(cx.py(), "CDN_BASE"))?))
}

#[pyfunction]
pub(super) fn tp_cip_build<'py>(
    cx: &Ctx<'py>,
    fetcher: &Obj<'py>,
    cache_dir: &Obj<'py>,
    release: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let on = or_empty(setting(cx, fetcher, cache_dir, "cip")?)?;
    if !enabled(&on)? {
        return Ok(None);
    }
    let rel = get(&on, "release")?;
    let build = get(&on, "build")?;
    if !cx
        .call_method1(intern!(cx.py(), "_word_ok"), (&rel,))?
        .is_truthy()?
        || rel.ne(release)?
    {
        cx.getattr(intern!(cx.py(), "log"))?.call_method1(
            intern!(cx.py(), "info"),
            (
                "cdn: CIP cells of %r not used (this process reads Overture %s)",
                rel,
                release,
            ),
        )?;
        return Ok(None);
    }
    if !build.is_none()
        && !(cx
            .call_method1(intern!(cx.py(), "_word_ok"), (&build,))?
            .is_truthy()?
            && build
                .call_method0(intern!(cx.py(), "isalnum"))?
                .is_truthy()?)
    {
        cx.getattr(intern!(cx.py(), "log"))?.call_method1(
            intern!(cx.py(), "info"),
            ("cdn: CIP build %r not used", build),
        )?;
        return Ok(None);
    }
    let suffix = if build.is_truthy()? {
        PyString::new(cx.py(), ", build {}").call_method1(intern!(cx.py(), "format"), (&build,))?
    } else {
        PyString::new(cx.py(), "").into_any()
    };
    cx.getattr(intern!(cx.py(), "log"))?.call_method1(
        intern!(cx.py(), "info"),
        (
            "cdn: CIP cells %s on (%s%s)",
            rel,
            cx.getattr(intern!(cx.py(), "CDN_BASE"))?,
            suffix,
        ),
    )?;
    Ok(Some(
        (cx.getattr(intern!(cx.py(), "CDN_BASE"))?, build).into_bound_py_any(cx.py())?,
    ))
}
