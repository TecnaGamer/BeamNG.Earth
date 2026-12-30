//! Add-on declarations, player settings and release selection. Keep objects
//! such as compiled regexes, Unicode text and arbitrary precision integers
//! in their original representation while validating the JSON tree once.
mod archive;
mod core;
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList, PySet, PySlice, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn bad(msg: &'static str) -> PyErr {
    PyValueError::new_err(msg)
}
fn check(ok: bool, msg: &'static str) -> PyResult<()> {
    if ok {
        Ok(())
    } else {
        Err(bad(msg))
    }
}
fn get<'py>(d: &Dict<'py>, k: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
    Ok(d.get_item(k)?
        .unwrap_or_else(|| d.py().None().into_bound(d.py())))
}
fn empty<'py>(py: Python<'py>) -> Obj<'py> {
    PyString::new(py, "").into_any()
}
fn string_or<'py>(d: &Dict<'py>, k: impl IntoPyObject<'py>, fallback: &str) -> PyResult<Obj<'py>> {
    if let Some(v) = d.get_item(k)? {
        if v.is_truthy()? {
            return Ok(v);
        }
    }
    Ok(PyString::new(d.py(), fallback).into_any())
}
fn short(v: &Obj<'_>, max: usize) -> PyResult<bool> {
    Ok(v.is_instance_of::<PyString>() && v.len()? <= max)
}
fn clip<'py>(v: &Obj<'py>, n: isize) -> PyResult<Obj<'py>> {
    if v.len()? <= n as usize {
        return Ok(v.clone());
    }
    v.get_item(PySlice::new(v.py(), 0, n, 1))
}
// Only for nonempty ASCII grammar checks. A non-string, including a
// number, must never become a valid name by converting it with str().
fn ascii<'a>(v: &'a Obj<'_>) -> &'a str {
    v.extract::<&str>().unwrap_or_default()
}

fn each<'py>(
    d: &Dict<'py>,
    key: impl IntoPyObject<'py>,
    mut visit: impl FnMut(Obj<'py>) -> PyResult<()>,
) -> PyResult<()> {
    if let Some(items) = d.get_item(key)? {
        if items.is_truthy()? {
            for item in items.try_iter()? {
                visit(item?)?;
            }
        }
    }
    Ok(())
}

fn int(v: &Obj<'_>) -> bool {
    v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>()
}

// None represents a rejected player value. An out-of-range integer
// defaults on load and is a hard error on save.
fn value<'py>(o: &Dict<'py>, v: Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = v.py();
    let valid = match ascii(&get(o, intern!(py, "type"))?) {
        "int" => {
            if v.is_instance_of::<PyBool>() {
                return Ok(None);
            }
            let n = match py.get_type::<PyInt>().call1((&v,)) {
                Ok(n) => n,
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyTypeError>(py) =>
                {
                    return Ok(None)
                }
                Err(e) => return Err(e),
            };
            let ok = (!v.is_instance_of::<PyFloat>() || v.eq(&n)?)
                && get(o, intern!(py, "min"))?.le(&n)?
                && n.le(get(o, intern!(py, "max"))?)?;
            return Ok(ok.then_some(n));
        }
        "bool" => v.is_instance_of::<PyBool>(),
        "text" => {
            short(&v, core::MAX_TEXT)?
                && !v.contains("\0")?
                && !v.contains("\n")?
                && !v.contains("\r")?
                // Passed after its arg as a word of its own: one with a - in front would be read as another arg.
                && !(get(o, intern!(py, "arg"))?.is_truthy()?
                    && v.call_method1(intern!(py, "startswith"), ("-",))?.is_truthy()?)
        }
        _ => v.is_instance_of::<PyString>() && get(o, intern!(py, "choices"))?.contains(&v)?,
    };
    Ok(valid.then_some(v))
}

fn options<'py>(raw: &Obj<'py>) -> PyResult<List<'py>> {
    let py = raw.py();
    let out = PyList::empty(py);
    if raw.is_none() {
        return Ok(out);
    }
    let items = raw.cast::<PyList>().map_err(|_| bad("bad options"))?;
    check(items.len() <= core::MAX_OPTIONS, "bad options")?;
    let keys = PySet::empty(py)?;
    for item in items.iter() {
        let d = item.cast::<PyDict>().map_err(|_| bad("bad option key"))?;
        let key = get(d, intern!(py, "key"))?;
        check(core::key(ascii(&key)), "bad option key")?;
        check(!keys.contains(&key)?, "option key twice")?;
        keys.add(&key)?;
        let t = get(d, intern!(py, "type"))?;
        let kind = ascii(&t);
        check(
            matches!(kind, "int" | "bool" | "text" | "choice"),
            "bad option type",
        )?;
        let label = string_or(d, intern!(py, "label"), ascii(&key))?;
        let help = string_or(d, intern!(py, "help"), "")?;
        check(
            short(&label, 60)? && short(&help, 300)?,
            "bad option label / help",
        )?;
        let opt = PyDict::new(py);
        opt.set_item(intern!(py, "key"), key)?;
        opt.set_item(intern!(py, "label"), label)?;
        opt.set_item(intern!(py, "type"), &t)?;
        opt.set_item(intern!(py, "help"), help)?;
        let arg = get(d, intern!(py, "arg"))?;
        check(arg.is_none() || core::arg(ascii(&arg)), "bad option arg")?;
        opt.set_item(intern!(py, "arg"), arg)?;
        let env = get(d, intern!(py, "env"))?;
        check(
            env.is_none() || core::env(ascii(&env)),
            "bad option env (BNE_ names only)",
        )?;
        opt.set_item(intern!(py, "env"), env)?;
        let choices = get(d, intern!(py, "choices"))?;
        let mut default = match kind {
            "int" => {
                let lo = d
                    .get_item(intern!(py, "min"))?
                    .unwrap_or((-(1i64 << 31)).into_pyobject(py)?.into_any());
                let hi = d
                    .get_item(intern!(py, "max"))?
                    .unwrap_or((1i64 << 31).into_pyobject(py)?.into_any());
                check(int(&lo) && int(&hi) && lo.le(&hi)?, "bad option range")?;
                opt.set_item(intern!(py, "min"), &lo)?;
                opt.set_item(intern!(py, "max"), hi)?;
                lo
            }
            "bool" => PyBool::new(py, false).to_owned().into_any(),
            "text" => {
                opt.set_item(intern!(py, "maxLength"), core::MAX_TEXT)?;
                empty(py)
            }
            _ => {
                let ch = choices
                    .cast::<PyList>()
                    .map_err(|_| bad("bad option choices"))?;
                check((1..=20).contains(&ch.len()), "bad option choices")?;
                for c in ch.iter() {
                    check(short(&c, 60)? && c.len()? > 0, "bad option choices")?;
                }
                opt.set_item(intern!(py, "choices"), ch.get_slice(0, ch.len()))?;
                ch.get_item(0)?
            }
        };
        // The original defaults table reads choices[0] unconditionally.
        // Keep its error for a malformed extra field even on another type.
        if kind != "choice" && choices.is_truthy()? {
            choices.get_item(0)?;
        }
        if let Some(v) = d.get_item(intern!(py, "default"))? {
            default = v;
        }
        opt.set_item(
            intern!(py, "default"),
            value(&opt, default)?.ok_or_else(|| bad("bad option default"))?,
        )?;
        out.append(opt)?;
    }
    Ok(out)
}

fn run<'py>(item: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = item.py();
    let d = item.cast::<PyDict>().map_err(|_| bad("bad run"))?;
    let out = PyDict::new(py);
    let args = PyList::empty(py);
    let items = get(d, intern!(py, "args"))?;
    if items.is_truthy()? {
        let list = items.cast::<PyList>().map_err(|_| bad("bad run args"))?;
        check(list.len() <= 8, "bad run args")?;
        for v in list.iter() {
            check(core::arg(ascii(&v)), "bad run args")?;
            args.append(v)?;
        }
    }
    out.set_item(intern!(py, "args"), args)?;
    let page = string_or(d, intern!(py, "page"), "")?;
    check(
        page.eq("")? || core::page(ascii(&page), true),
        "bad run page",
    )?;
    out.set_item(intern!(py, "page"), page)?;
    let port = get(d, intern!(py, "port"))?;
    check(
        port.is_none() || (int(&port) && port.ge(1024)? && port.le(65535)?),
        "bad run port",
    )?;
    out.set_item(intern!(py, "port"), port)?;
    out.set_item(
        intern!(py, "lan"),
        get(d, intern!(py, "lan"))?.is(&PyBool::new(py, true)),
    )?;
    Ok(out)
}

fn entry<'py>(
    item: &Obj<'py>,
    local: bool,
    compile: &Obj<'py>,
    isabs: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = item.py();
    let d = item.cast::<PyDict>().map_err(|_| bad("not an object"))?;
    let out = PyDict::new(py);
    let id = get(d, intern!(py, "id"))?;
    check(core::id(ascii(&id)), "bad id")?;
    out.set_item(intern!(py, "id"), id)?;
    let repo = get(d, intern!(py, "repo"))?;
    check(core::repo(ascii(&repo)), "bad repo")?;
    out.set_item(intern!(py, "repo"), repo)?;
    let t = get(d, intern!(py, "kind"))?;
    let kind = ascii(&t);
    check(
        matches!(kind, "beamng-mod" | "companion" | "link"),
        "bad kind",
    )?;
    out.set_item(intern!(py, "kind"), &t)?;
    for (k, limit) in core::FIELDS {
        let v = d.get_item(k)?.unwrap_or_else(|| empty(py));
        if !short(&v, limit)? {
            return Err(PyValueError::new_err(format!("bad {k}")));
        }
        let text = v.call_method0(intern!(py, "strip"))?;
        if k != "note" && !text.is_truthy()? {
            return Err(PyValueError::new_err(format!("bad {k}")));
        }
        out.set_item(k, text)?;
    }
    let pat = d
        .get_item(intern!(py, "asset"))?
        .unwrap_or_else(|| empty(py));
    check(
        short(&pat, 200)? && (kind == "link" || pat.is_truthy()?),
        "bad asset pattern",
    )?;
    if pat.is_truthy()? {
        out.set_item(intern!(py, "asset"), compile.call1((pat,))?)?;
    } else {
        out.set_item(intern!(py, "asset"), py.None())?;
    }
    let links = PyList::empty(py);
    each(d, intern!(py, "links"), |ln| {
        let link = ln.cast::<PyDict>().map_err(|_| bad("bad link"))?;
        let label = get(link, intern!(py, "label"))?;
        let asset = get(link, intern!(py, "asset"))?;
        check(
            short(&label, 60)? && label.len()? > 0 && short(&asset, 200)?,
            "bad link",
        )?;
        let data = PyDict::new(py);
        data.set_item(intern!(py, "label"), label)?;
        data.set_item(intern!(py, "asset"), compile.call1((asset,))?)?;
        links.append(data)
    })?;
    out.set_item(intern!(py, "links"), links)?;
    let old = PyList::empty(py);
    let apps = PyList::empty(py);
    if kind == "beamng-mod" {
        let file = get(d, intern!(py, "modFile"))?;
        check(core::zip(ascii(&file)), "bad modFile")?;
        out.set_item(intern!(py, "modFile"), &file)?;
        each(d, intern!(py, "oldFiles"), |v| {
            check(
                core::zip(ascii(&v)) && !ascii(&v).eq_ignore_ascii_case(ascii(&file)),
                "bad oldFiles",
            )?;
            old.append(v)
        })?;
        each(d, intern!(py, "uiApps"), |v| {
            check(core::app(ascii(&v)), "bad uiApps")?;
            apps.append(v)
        })?;
    } else {
        out.set_item(intern!(py, "modFile"), py.None())?;
    }
    out.set_item(intern!(py, "oldFiles"), old)?;
    out.set_item(intern!(py, "uiApps"), apps)?;
    let trust = d
        .get_item(intern!(py, "trust"))?
        .unwrap_or_else(|| PyString::new(py, "latest").into_any());
    check(matches!(ascii(&trust), "latest" | "reviewed"), "bad trust")?;
    out.set_item(intern!(py, "trust"), trust)?;
    let reviewed = PyDict::new(py);
    each(d, intern!(py, "reviewed"), |record| {
        let r = record.cast::<PyDict>().map_err(|_| bad("bad reviewed"))?;
        let tag = get(r, intern!(py, "tag"))?;
        let hex = get(r, intern!(py, "sha256"))?;
        check(
            tag.is_instance_of::<PyString>() && core::sha(ascii(&hex)),
            "bad reviewed",
        )?;
        reviewed.set_item(hex, clip(&tag, 60)?)
    })?;
    out.set_item(intern!(py, "reviewed"), reviewed)?;
    let origins = PyList::empty(py);
    each(d, intern!(py, "feedOrigins"), |v| {
        check(core::origin(ascii(&v)), "bad feedOrigins")?;
        origins.append(v)
    })?;
    out.set_item(intern!(py, "feedOrigins"), origins)?;
    out.set_item(
        intern!(py, "options"),
        options(&get(d, intern!(py, "options"))?)?,
    )?;
    let min = string_or(d, intern!(py, "minEarth"), "")?;
    check(min.is_instance_of::<PyString>(), "bad minEarth")?;
    out.set_item(intern!(py, "minEarth"), min)?;
    let details = get(d, intern!(py, "run"))?;
    if kind == "companion" && !details.is_none() {
        out.set_item(intern!(py, "run"), run(&details)?)?;
    } else {
        out.set_item(intern!(py, "run"), py.None())?;
    }
    let added = get(d, intern!(py, "added"))?.is(&PyBool::new(py, true));
    check(!added || local, "added entries only in the local list")?;
    out.set_item(intern!(py, "added"), added)?;
    let lo = get(d, intern!(py, "local"))?;
    if lo.is_none() {
        out.set_item(intern!(py, "local"), py.None())?;
    } else {
        check(local, "local entries only in the local list")?;
        let data = lo.cast::<PyDict>().map_err(|_| bad("bad local file"))?;
        let file = get(data, intern!(py, "file"))?;
        check(
            file.is_instance_of::<PyString>() && isabs.call1((&file,))?.is_truthy()?,
            "bad local file",
        )?;
        let tag = string_or(data, intern!(py, "tag"), "local")?;
        check(short(&tag, 60)?, "bad local tag")?;
        let result = PyDict::new(py);
        result.set_item(intern!(py, "file"), file)?;
        result.set_item(intern!(py, "tag"), tag)?;
        out.set_item(intern!(py, "local"), result)?;
    }
    Ok(out)
}

fn asset<'py>(release: &Dict<'py>, pattern: &Obj<'py>, prefix: &str) -> PyResult<Obj<'py>> {
    let py = release.py();
    let items = get(release, intern!(py, "assets"))?;
    if items.is_truthy()? {
        for a in items.try_iter()? {
            let a = a?;
            let Ok(d) = a.cast::<PyDict>() else { continue };
            let name = string_or(d, intern!(py, "name"), "")?.str()?;
            let url = string_or(d, intern!(py, "browser_download_url"), "")?.str()?;
            let digest = string_or(d, intern!(py, "digest"), "")?.str()?;
            if name.contains("/")?
                || name.contains("\\")?
                || !pattern
                    .call_method1(intern!(py, "search"), (&name,))?
                    .is_truthy()?
                || !url.to_string_lossy().starts_with(prefix)
            {
                continue;
            }
            let Some(hex) = core::digest(ascii(digest.as_any())) else {
                continue;
            };
            let size = get(d, intern!(py, "size"))?;
            let out = PyDict::new(py);
            out.set_item(intern!(py, "name"), name)?;
            out.set_item(intern!(py, "url"), url)?;
            if size.is_instance_of::<PyInt>() && size.gt(0)? {
                out.set_item(intern!(py, "size"), py.get_type::<PyInt>().call1((size,))?)?;
            } else {
                out.set_item(intern!(py, "size"), 0)?;
            }
            out.set_item(intern!(py, "sha256"), hex)?;
            return Ok(out.into_any());
        }
    }
    Ok(py.None().into_bound(py))
}

#[pyclass(frozen, module = "earthfast")]
struct AddonRegistry;

#[pymethods]
impl AddonRegistry {
    #[staticmethod]
    fn parse<'py>(
        data: &Obj<'py>,
        local: bool,
        re: &Obj<'py>,
        isabs: &Obj<'py>,
        warn: &Obj<'py>,
    ) -> PyResult<List<'py>> {
        const BAD: &str = "not an add-on registry of format 1";
        let py = data.py();
        let d = data.cast::<PyDict>().map_err(|_| bad(BAD))?;
        check(get(d, intern!(py, "format"))?.eq(1)?, BAD)?;
        let raw = get(d, intern!(py, "addons"))?;
        let records = raw.cast::<PyList>().map_err(|_| bad(BAD))?;
        let out = PyList::empty(py);
        let seen = PySet::empty(py)?;
        let compile = re.getattr(intern!(py, "compile"))?;
        for r in records.iter() {
            match entry(&r, local, &compile, isabs) {
                Ok(e) => {
                    let id = get(&e, intern!(py, "id"))?;
                    if seen.contains(&id)? {
                        warn.call1(("add-ons: registry entry %r twice: the second left out", id))?;
                    } else {
                        seen.add(id)?;
                        out.append(e)?;
                    }
                }
                Err(e)
                    if e.is_instance_of::<PyTypeError>(py)
                        || e.is_instance_of::<PyValueError>(py)
                        || e.value(py)
                            .is_instance(&re.getattr(intern!(py, "error"))?)? =>
                {
                    let id = if let Ok(d) = r.cast::<PyDict>() {
                        get(d, intern!(py, "id"))?
                    } else {
                        r
                    };
                    warn.call1(("add-ons: registry entry %r left out: %s", id, e.value(py)))?;
                }
                Err(e) => return Err(e),
            }
        }
        Ok(out)
    }

    #[staticmethod]
    fn entry<'py>(
        raw: &Obj<'py>,
        local: bool,
        compile: &Obj<'py>,
        isabs: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        entry(raw, local, compile, isabs)
    }

    #[staticmethod]
    fn options<'py>(raw: &Obj<'py>) -> PyResult<List<'py>> {
        options(raw)
    }

    #[staticmethod]
    fn values<'py>(
        opts: &List<'py>,
        saved: &Dict<'py>,
        changes: Option<&Dict<'py>>,
    ) -> PyResult<Dict<'py>> {
        let py = opts.py();
        let out = PyDict::new(py);
        for item in opts.iter() {
            let o = item.cast::<PyDict>()?;
            let key = get(o, intern!(py, "key"))?;
            let val = match saved.get_item(&key)? {
                Some(v) => value(o, v)?,
                None => None,
            };
            out.set_item(
                &key,
                match val {
                    Some(v) => v,
                    None => get(o, intern!(py, "default"))?,
                },
            )?;
        }
        if let Some(changes) = changes {
            for item in opts.iter() {
                let o = item.cast::<PyDict>()?;
                let key = get(o, intern!(py, "key"))?;
                if let Some(v) = changes.get_item(&key)? {
                    let Some(x) = value(o, v)? else {
                        return Err(PyValueError::new_err(format!(
                            "{}: not a valid value",
                            get(o, intern!(py, "label"))?.str()?
                        )));
                    };
                    out.set_item(key, x)?;
                }
            }
        }
        Ok(out)
    }

    #[staticmethod]
    fn run_args<'py>(
        run: &Dict<'py>,
        opts: &List<'py>,
        vals: &Dict<'py>,
    ) -> PyResult<(List<'py>, Dict<'py>)> {
        let py = run.py();
        let args = PyList::empty(py);
        each(run, intern!(py, "args"), |arg| args.append(arg))?;
        let env = PyDict::new(py);
        for item in opts.iter() {
            let o = item.cast::<PyDict>()?;
            let v = vals.as_any().get_item(get(o, intern!(py, "key"))?)?;
            let is_bool = get(o, intern!(py, "type"))?.eq("bool")?;
            let arg = get(o, intern!(py, "arg"))?;
            if arg.is_truthy()? {
                if is_bool {
                    if v.is_truthy()? {
                        args.append(arg)?;
                    }
                } else if v.ne("")? {
                    args.append(arg)?;
                    args.append(v.str()?)?;
                }
            }
            let key = get(o, intern!(py, "env"))?;
            if key.is_truthy()? {
                if is_bool {
                    env.set_item(key, if v.is_truthy()? { "1" } else { "0" })?;
                } else {
                    env.set_item(key, v.str()?)?;
                }
            }
        }
        Ok((args, env))
    }

    #[staticmethod]
    fn page(page: &str, vals: &Dict<'_>) -> PyResult<String> {
        let mut out = page.to_owned();
        if let Some((_, s)) = page.split_once('{') {
            if let Some((name, _)) = s.split_once('}') {
                if core::key(name) {
                    if let Some(v) = vals.get_item(name)? {
                        out = page.replacen(&format!("{{{name}}}"), &v.str()?.to_string_lossy(), 1);
                    }
                }
            }
        }
        if !core::page(&out, false) {
            out.clear();
        }
        Ok(out)
    }

    #[staticmethod]
    fn releases<'py>(entry: &Dict<'py>, data: &Obj<'py>, limit: isize) -> PyResult<List<'py>> {
        let py = data.py();
        let out = PyList::empty(py);
        let Ok(items) = data.cast::<PyList>() else {
            return Ok(out);
        };
        let prefix = format!(
            "https://github.com/{}/releases/download/",
            get(entry, intern!(py, "repo"))?.str()?
        );
        let pattern = get(entry, intern!(py, "asset"))?;
        for item in items.iter() {
            let Ok(r) = item.cast::<PyDict>() else {
                continue;
            };
            if get(r, intern!(py, "draft"))?.is_truthy()? {
                continue;
            }
            let tag = clip(
                string_or(r, intern!(py, "tag_name"), "")?.str()?.as_any(),
                60,
            )?;
            if !tag.is_truthy()? {
                continue;
            }
            let file = if pattern.is_none() {
                py.None().into_bound(py)
            } else {
                asset(r, &pattern, &prefix)?
            };
            let links = PyList::empty(py);
            each(entry, intern!(py, "links"), |ln| {
                let a = asset(r, &ln.get_item(intern!(py, "asset"))?, &prefix)?;
                if !a.is_none() {
                    let link = PyDict::new(py);
                    link.set_item(intern!(py, "label"), ln.get_item(intern!(py, "label"))?)?;
                    for key in ["url", "size", "name"] {
                        link.set_item(key, a.get_item(key)?)?;
                    }
                    links.append(link)?;
                }
                Ok(())
            })?;
            let v = PyDict::new(py);
            v.set_item(intern!(py, "tag"), &tag)?;
            let name = get(r, intern!(py, "name"))?;
            let name = if name.is_truthy()? {
                name.str()?.into_any()
            } else {
                tag
            };
            v.set_item(intern!(py, "name"), clip(&name, 120)?)?;
            v.set_item(
                intern!(py, "date"),
                clip(
                    string_or(r, intern!(py, "published_at"), "")?
                        .str()?
                        .as_any(),
                    20,
                )?,
            )?;
            v.set_item(
                intern!(py, "prerelease"),
                get(r, intern!(py, "prerelease"))?.is_truthy()?,
            )?;
            v.set_item(
                intern!(py, "body"),
                clip(
                    string_or(r, intern!(py, "body"), "")?.str()?.as_any(),
                    limit,
                )?,
            )?;
            v.set_item(intern!(py, "asset"), file)?;
            v.set_item(intern!(py, "links"), links)?;
            out.append(v)?;
        }
        Ok(out)
    }

    #[staticmethod]
    fn offered<'py>(entry: &Obj<'py>, rels: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
        for r in rels.try_iter()? {
            let r = r?;
            if r.get_item("prerelease")?.is_truthy()? {
                continue;
            }
            let a = r.get_item("asset")?;
            if !a.is_truthy()? {
                continue;
            }
            if entry.get_item("trust")?.eq("reviewed")?
                && !entry
                    .get_item("reviewed")?
                    .contains(a.get_item("sha256")?)?
            {
                continue;
            }
            return Ok(Some(r));
        }
        Ok(None)
    }

    #[staticmethod]
    fn repo(text: &Obj<'_>) -> PyResult<Option<String>> {
        if !text.is_instance_of::<PyString>() {
            return Ok(None);
        }
        Ok(core::pasted(ascii(&text.call_method0("strip")?)).map(String::from))
    }

    #[staticmethod]
    fn valid_repo(text: &Obj<'_>) -> bool {
        core::repo(ascii(text))
    }

    #[staticmethod]
    fn repo_id(repo: &str, taken: &Obj<'_>) -> PyResult<String> {
        let Some((_, project)) = repo.split_once('/') else {
            return Err(bad("bad repo"));
        };
        let base = core::id_base(project);
        let mut id = base.clone();
        let mut n = 2;
        while taken.contains(&id)? {
            id = format!("{base}-{n}");
            n += 1;
        }
        Ok(id)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    archive::register(m)?;
    m.add("ADDON_REGISTRY_ABI", 1)?;
    m.add_class::<AddonRegistry>()?;
    companion::register(m)
}

mod companion;
