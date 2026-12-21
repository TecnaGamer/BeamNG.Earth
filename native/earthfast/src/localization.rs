//! Python adapter for the launcher. Keep JSON ordering, surrogate handling
//! and the host's number formatting and Unicode categories at the boundary.
mod core;
use pyo3::{
    prelude::*,
    types::{PyBytes, PyDict, PyFloat, PyInt, PyList, PyString},
};
use std::{borrow::Cow, collections::BTreeSet};

fn text<'a>(v: &'a Bound<'_, PyAny>) -> Option<Cow<'a, str>> {
    // A lone surrogate in a JSON string invalidates only that entry.
    v.cast::<PyString>().ok()?.to_cow().ok()
}

#[pyfunction]
fn locale_file_tag(raw: &Bound<'_, PyAny>) -> bool {
    text(raw).is_some_and(|s| core::file_tag(&s))
}

#[pyfunction]
fn locale_chain(
    language: &Bound<'_, PyAny>,
    manifest: &Bound<'_, PyDict>,
    files: &Bound<'_, PyDict>,
) -> PyResult<Vec<String>> {
    let mut tags = Vec::with_capacity(files.len());
    for (raw, _) in files.iter() {
        let mut aliases = Vec::new();
        if let Some(meta) = manifest
            .get_item(&raw)?
            .and_then(|m| m.cast_into::<PyDict>().ok())
        {
            if let Some(values) = meta
                .get_item("aliases")?
                .and_then(|a| a.cast_into::<PyList>().ok())
            {
                aliases.extend(values.iter().filter_map(|a| text(&a).map(Cow::into_owned)));
            }
        }
        tags.push((raw.extract()?, aliases));
    }
    Ok(core::chain(&text(language).unwrap_or_default(), &tags))
}

#[pyfunction]
fn locale_parameters(value: &Bound<'_, PyAny>, key: &Bound<'_, PyAny>) -> Option<Vec<String>> {
    Some(
        core::parameters(&text(key).unwrap_or_default(), &text(value)?)?
            .into_iter()
            .map(str::to_owned)
            .collect(),
    )
}

#[pyfunction]
fn locale_messages<'py>(
    py: Python<'py>,
    catalogs: Vec<Bound<'py, PyDict>>,
) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    let Some((english, regional)) = catalogs.split_last() else {
        return Ok(out);
    };
    for (k, v) in english.iter() {
        let Some(key) = text(&k).filter(|s| core::launcher_key(s)) else {
            continue;
        };
        let Some(base) = text(&v) else { continue };
        let values = regional
            .iter()
            .map(|catalog| catalog.get_item(&k))
            .collect::<PyResult<Vec<_>>>()?;
        let translations = values.iter().flatten().filter_map(text);
        let strings = translations.collect::<Vec<_>>();
        if let Some(chosen) = core::choose(&key, &base, strings.iter().map(|s| s.as_ref())) {
            out.set_item(k, chosen)?;
        }
    }
    Ok(out)
}

fn replacement(v: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    if v.is_exact_instance_of::<PyString>() {
        if let Some(s) = text(v) {
            return Ok(Some(s.into_owned()));
        }
        // Unlike a damaged template, a path or other argument is rendered
        // after replacing individual unencodable code points with '?'.
        let bytes = v.call_method1("encode", ("utf-8", "replace"))?;
        return Ok(Some(
            String::from_utf8_lossy(bytes.cast::<PyBytes>()?.as_bytes()).into_owned(),
        ));
    }
    if v.is_exact_instance_of::<PyInt>()
        || (v.is_exact_instance_of::<PyFloat>() && v.extract::<f64>()?.is_finite())
    {
        return Ok(Some(v.str()?.to_cow()?.into_owned()));
    }
    Ok(None)
}

fn render(template: &str, params: &Bound<'_, PyDict>) -> PyResult<String> {
    core::render(template, |name| match params.get_item(name)? {
        Some(v) => replacement(&v),
        None => Ok(None),
    })
}

#[pyfunction]
fn locale_render(template: &Bound<'_, PyAny>, params: &Bound<'_, PyDict>) -> PyResult<String> {
    let Some(template) = text(template) else {
        return Ok("—".to_owned());
    };
    render(&template, params)
}

fn category(py: Python<'_>, c: char, method: &str) -> bool {
    let mut buf = [0; 4];
    PyString::new(py, c.encode_utf8(&mut buf))
        .call_method0(method)
        .and_then(|v| v.is_truthy())
        .unwrap_or(false)
}

#[pyfunction]
fn locale_prompt(
    key: &str,
    template: &Bound<'_, PyAny>,
    required: &Bound<'_, PyAny>,
    params: &Bound<'_, PyDict>,
) -> PyResult<Option<String>> {
    let Some(template) = text(template) else {
        return Ok(None);
    };
    let py = params.py();
    let mut names = BTreeSet::new();
    for item in required.try_iter()? {
        let Some(name) = text(&item?).map(Cow::into_owned) else {
            return Ok(None);
        };
        names.insert(name);
    }
    if !core::question(key, &template, &names, |c| category(py, c, "isalpha")) {
        return Ok(None);
    }
    let alnum = |c| category(py, c, "isalnum");
    for name in names {
        let Some(v) = params.get_item(name)? else {
            return Ok(None);
        };
        let Ok(s) = v.cast::<PyString>() else {
            return Ok(None);
        };
        if !s.to_string_lossy().chars().any(alnum) {
            return Ok(None);
        }
    }
    let result = render(&template, params)?;
    Ok(core::readable(key, &result, alnum).then_some(result))
}

#[pyfunction]
fn locale_disclosure(
    key: &str,
    value: &Bound<'_, PyAny>,
    expected: &Bound<'_, PyAny>,
) -> Option<String> {
    let s = text(value)?;
    core::disclosure(&s, key, &text(expected)?).then(|| s.into_owned())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LOCALIZATION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(locale_file_tag, m)?)?;
    m.add_function(wrap_pyfunction!(locale_chain, m)?)?;
    m.add_function(wrap_pyfunction!(locale_messages, m)?)?;
    m.add_function(wrap_pyfunction!(locale_parameters, m)?)?;
    m.add_function(wrap_pyfunction!(locale_render, m)?)?;
    m.add_function(wrap_pyfunction!(locale_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(locale_disclosure, m)?)?;
    Ok(())
}
