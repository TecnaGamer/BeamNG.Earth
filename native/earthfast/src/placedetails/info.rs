//! Validate place requests and project decoded Overture tags to ordered place cards.
//! Runtime adapters keep Python's exact JSON, pattern and rounding semantics.
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

fn get<'py>(obj: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    let py = obj.py();
    if let Ok(dict) = obj.cast_exact::<PyDict>() {
        return Ok(dict
            .get_item(key)?
            .unwrap_or_else(|| py.None().into_bound(py)));
    }
    obj.call_method1(intern!(py, "get"), (key,))
}

#[pyfunction]
fn pd_request_id<'py>(msg: &Obj<'py>) -> PyResult<Obj<'py>> {
    let id = get(msg, "id")?;
    if id.is_instance_of::<PyInt>() && !id.is_instance_of::<PyBool>() {
        Ok(id)
    } else {
        Ok(msg.py().None().into_bound(msg.py()))
    }
}

fn number(obj: &Obj<'_>) -> PyResult<f64> {
    if let Ok(v) = obj.cast_exact::<PyFloat>() {
        Ok(v.value())
    } else {
        obj.py().get_type::<PyFloat>().call1((obj,))?.extract()
    }
}

#[pyfunction]
fn pd_request<'py>(
    msg: &Obj<'py>,
    details_max: usize,
    id_max: usize,
    max_lat: f64,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = msg.py();
    let reject = |reason: &str| (py.None(), reason).into_pyobject(py);
    let rows = get(msg, "places")?;
    if !rows.is_instance_of::<PyList>() || !rows.is_truthy()? {
        return reject("no places asked");
    }
    if rows.len()? > details_max {
        return reject(&format!("at most {details_max} places at once"));
    }
    let out = PyList::empty(py);
    let seen = PySet::empty(py)?;
    for row in rows.try_iter()? {
        let row = row?;
        if !row.is_instance_of::<PyDict>() {
            return reject("a place must be {id, lat, lon}");
        }
        let id = get(&row, "id")?;
        let coords = || -> PyResult<(f64, f64)> {
            Ok((number(&get(&row, "lat")?)?, number(&get(&row, "lon")?)?))
        };
        let (lat, lon) = match coords() {
            Ok(v) => v,
            Err(e)
                if e.is_instance_of::<PyTypeError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyOverflowError>(py) =>
            {
                return reject("bad coordinates")
            }
            Err(e) => return Err(e),
        };
        if !id.is_instance_of::<PyString>() || !id.is_truthy()? || id.len()? > id_max {
            return reject("bad place id");
        }
        if !lat.is_finite() || !lon.is_finite() || lat.abs() > max_lat || lon.abs() > 180.0 {
            return reject("bad coordinates");
        }
        if !seen.contains(&id)? {
            seen.add(&id)?;
            out.append((id, lat, lon))?;
        }
    }
    (out, py.None()).into_pyobject(py)
}

// Preserve the omitted start and step of [:stop] for subclass callbacks.
fn prefix<'py>(v: &Obj<'py>, stop: isize) -> PyResult<Obj<'py>> {
    let py = v.py();
    if v.is_exact_instance_of::<PyString>() || v.is_exact_instance_of::<PyList>() {
        v.get_item(PySlice::new(py, 0, stop, 1))
    } else {
        v.get_item(py.get_type::<PySlice>().call1((stop,))?)
    }
}

#[pyfunction]
fn pd_json<'py>(v: &Obj<'py>, json: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = v.py();
    if v.is_instance_of::<PyDict>() || v.is_instance_of::<PyList>() {
        return Ok(v.clone());
    }
    if v.is_instance_of::<PyString>() {
        let start = prefix(v, 1)?;
        if intern!(py, "[{").contains(start)? {
            match json.call_method1(intern!(py, "loads"), (v,)) {
                Err(err) if err.is_instance_of::<PyValueError>(py) => (),
                result => return result,
            }
        }
    }
    Ok(py.None().into_bound(py))
}

#[pyfunction]
fn pd_text<'py>(v: &Obj<'py>, ctrl: &Obj<'py>, text_max: isize) -> PyResult<Obj<'py>> {
    let py = v.py();
    if !v.is_instance_of::<PyString>() {
        return Ok(PyString::new(py, "").into_any());
    }
    // Most fields are already clean. ASCII byte lengths are character counts.
    if v.is_exact_instance_of::<PyString>() {
        if let Ok(s) = v.extract::<&str>() {
            if s.is_ascii() && text_max >= 0 && !s.bytes().any(|b| b.is_ascii_control()) {
                let clean = s.trim();
                if clean.len() == s.len() && clean.len() <= text_max as usize {
                    return Ok(v.clone());
                }
                return Ok(
                    PyString::new(py, &clean[..clean.len().min(text_max as usize)]).into_any(),
                );
            }
        }
    }
    // Slice by Python code point, also for JSON containing lone surrogates.
    ctrl.call_method1(intern!(py, "sub"), (" ", v))?
        .call_method0(intern!(py, "strip"))?
        .get_item(PySlice::new(py, 0, text_max, 1))
}

#[pyfunction]
fn pd_strings<'py>(
    v: &Obj<'py>,
    ok: &Obj<'py>,
    json: &Obj<'py>,
    ctrl: &Obj<'py>,
    text_max: isize,
    list_max: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = v.py();
    let out = PyList::empty(py);
    let values = pd_json(v, json)?;
    if values.is_instance_of::<PyList>() {
        for item in values.try_iter()? {
            let value = pd_text(&item?, ctrl, text_max)?;
            // Filters run even for later duplicates.
            if value.is_truthy()?
                && (ok.is_none()
                    || ok
                        .call_method1(intern!(py, "match"), (&value,))?
                        .is_truthy()?)
                && !out.contains(&value)?
            {
                out.append(value)?;
            }
            if out.len() >= list_max {
                break;
            }
        }
    }
    Ok(out)
}

fn confidence<'py>(tags: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = tags.py();
    let fetch = || -> PyResult<_> {
        let raw = get(tags, "confidence")?;
        if raw.is_none() {
            return Ok(py.None().into_bound(py));
        }
        let conf = number(&raw)?;
        if conf.is_finite() {
            py.import("builtins")?
                .call_method1(intern!(py, "round"), (conf, 3))
        } else {
            Ok(py.None().into_bound(py))
        }
    };
    match fetch() {
        Err(err)
            if err.is_instance_of::<PyTypeError>(py) || err.is_instance_of::<PyValueError>(py) =>
        {
            Ok(py.None().into_bound(py))
        }
        result => result,
    }
}

#[pyfunction]
fn pd_details<'py>(
    tags: &Obj<'py>,
    json: &Obj<'py>,
    ctrl: &Obj<'py>,
    url: &Obj<'py>,
    email: &Obj<'py>,
    text_max: isize,
    list_max: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let py = tags.py();
    let empty = PyDict::new(py).into_any();
    let column = |name| pd_json(&get(tags, name)?, json);
    let object = |name| -> PyResult<_> {
        let v = column(name)?;
        Ok(if v.is_truthy()? { v } else { empty.clone() })
    };
    let text = |v: Obj<'py>| pd_text(&v, ctrl, text_max);
    let field = |obj: &Obj<'py>, key| text(get(obj, key)?);
    let names = object("names")?;
    let tax = object("taxonomy")?;
    let brand = object("brand")?;
    let bnames = if get(&brand, "names")?.is_instance_of::<PyDict>() {
        get(&brand, "names")?
    } else {
        empty.clone()
    };
    let addresses = column("addresses")?;
    let address = if addresses.is_instance_of::<PyList>()
        && addresses.is_truthy()?
        && addresses.get_item(0)?.is_instance_of::<PyDict>()
    {
        addresses.get_item(0)?
    } else {
        empty.clone()
    };
    let srcs = column("sources")?;
    let sources = PyList::empty(py);
    if srcs.is_instance_of::<PyList>() {
        for src in srcs.try_iter()? {
            let src = src?;
            if !src.is_instance_of::<PyDict>() {
                continue;
            }
            let mut dataset = get(&src, "dataset")?;
            if !dataset.is_truthy()? {
                dataset = get(&src, "resource")?;
            }
            let dataset = text(dataset)?;
            let entry = PyDict::new(py);
            entry.set_item("dataset", &dataset)?;
            entry.set_item("license", field(&src, "license")?)?;
            if dataset.is_truthy()? && !sources.contains(&entry)? {
                sources.append(entry)?;
            }
            if sources.len() >= list_max {
                break;
            }
        }
    }
    let conf = confidence(tags)?;
    let hier = if tax.is_instance_of::<PyDict>() {
        get(&tax, "hierarchy")?
    } else {
        py.None().into_bound(py)
    };
    let out = PyDict::new(py);
    out.set_item("id", field(tags, "id")?)?;
    let primary = |d: &Obj<'py>| -> PyResult<_> {
        if d.is_instance_of::<PyDict>() {
            field(d, "primary")
        } else {
            Ok(PyString::new(py, "").into_any())
        }
    };
    let name = primary(&names)?;
    out.set_item(
        "name",
        if name.is_truthy()? {
            name
        } else {
            field(tags, "@name")?
        },
    )?;
    out.set_item("category", field(tags, "basic_category")?)?;
    out.set_item("taxonomy", primary(&tax)?)?;
    let hierarchy = PyList::empty(py);
    if hier.is_instance_of::<PyList>() {
        for h in prefix(&hier, 6)?.try_iter()? {
            let v = text(h?)?;
            if v.is_truthy()? {
                hierarchy.append(v)?;
            }
        }
    }
    out.set_item("hierarchy", hierarchy)?;
    let brand_out = PyDict::new(py);
    brand_out.set_item("name", field(&bnames, "primary")?)?;
    brand_out.set_item("wikidata", field(&brand, "wikidata")?)?;
    out.set_item("brand", brand_out)?;
    let addr = PyDict::new(py);
    for k in ["freeform", "locality", "postcode", "region", "country"] {
        addr.set_item(k, field(&address, k)?)?;
    }
    out.set_item("address", addr)?;
    let none = py.None().into_bound(py);
    for (key, matcher) in [
        ("phones", &none),
        ("websites", url),
        ("socials", url),
        ("emails", email),
    ] {
        out.set_item(
            key,
            pd_strings(&get(tags, key)?, matcher, json, ctrl, text_max, list_max)?,
        )?;
    }
    out.set_item("open", field(tags, "operating_status")?)?;
    out.set_item("confidence", conf)?;
    out.set_item("sources", sources)?;
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pd_request_id, m)?)?;
    m.add_function(wrap_pyfunction!(pd_request, m)?)?;
    m.add_function(wrap_pyfunction!(pd_json, m)?)?;
    m.add_function(wrap_pyfunction!(pd_text, m)?)?;
    m.add_function(wrap_pyfunction!(pd_strings, m)?)?;
    m.add_function(wrap_pyfunction!(pd_details, m)?)?;
    Ok(())
}
