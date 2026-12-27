//! Feature tag cache, billboard rows, tower scale and pedestrian lamp selection.
use super::shape::unpack;
use numpy::{PyArray1, PyArrayMethods};
use pyo3::{
    exceptions::{PyException, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyString},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn wp_tags_of<'py>(cx: &Ctx<'py>, feats: &Obj<'py>, i: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let empty = || PyDict::new(py).into_any();
    let column = feats
        .getattr(intern!(py, "attrs"))?
        .call_method1(intern!(py, "get"), (intern!(py, "tags"),))?;
    if column.is_none() || i.ge(column.len()?)? {
        return Ok(empty());
    }
    let val = column.get_item(i)?;
    if val.is_instance_of::<PyDict>() {
        return Ok(val);
    }
    if val.is_none()
        || (val.is_instance_of::<PyFloat>()
            && !cx
                .getattr(intern!(py, "np"))?
                .call_method1(intern!(py, "isfinite"), (&val,))?
                .is_truthy()?)
    {
        return Ok(empty());
    }

    // Keep the parsed object on the feature layer. A caller can hold a reference
    // to it across tiles, including when a malformed tag produced an empty dict.
    let attrs = feats.getattr(intern!(py, "__dict__"))?;
    let key = intern!(py, "_wp_tags");
    let memo = if let Ok(dict) = attrs.cast_exact::<PyDict>() {
        match dict.get_item(key)? {
            Some(v) => v,
            None => attrs.call_method1(intern!(py, "setdefault"), (key, empty()))?,
        }
    } else {
        attrs.call_method1(intern!(py, "setdefault"), (key, empty()))?
    };
    let cached = memo.call_method1(intern!(py, "get"), (i,))?;
    if !cached.is_none() {
        return Ok(cached);
    }

    let text = val.str()?.call_method0(intern!(py, "strip"))?;
    let tags = if text.is_truthy()? && text.ne(intern!(py, "nan"))? {
        // Use the host JSON decoder for arbitrary-size integers, NaN and
        // escaped surrogates. Only decode failures are recoverable.
        match cx
            .getattr(intern!(py, "json"))
            .and_then(|j| j.call_method1(intern!(py, "loads"), (text,)))
        {
            Ok(v) if v.is_instance_of::<PyDict>() => v,
            Ok(_) => empty(),
            Err(e) if e.is_instance_of::<PyException>(py) => empty(),
            Err(e) => return Err(e),
        }
    } else {
        empty()
    };
    memo.set_item(i, &tags)?;
    Ok(tags)
}

fn space(c: char) -> bool {
    c.is_ascii_whitespace() || matches!(c, '\x0b' | '\x1c'..='\x1f')
}

fn matches_tag(value: &Obj<'_>, expected: &str) -> PyResult<bool> {
    let py = value.py();
    let text = value.str()?;
    if let Ok(s) = text.to_str() {
        if s.is_ascii() {
            return Ok(s.trim_matches(space).eq_ignore_ascii_case(expected));
        }
    }
    text.call_method0(intern!(py, "strip"))?
        .call_method0(intern!(py, "lower"))?
        .eq(expected)
}

#[pyfunction]
pub(super) fn wp_advertising(cx: &Ctx<'_>, tags: &Obj<'_>) -> PyResult<bool> {
    if let Ok(d) = tags.cast_exact::<PyDict>() {
        // Avoid allocating a Python pair for each ordinary string key. Stop
        // before invoking a custom __str__ that might mutate the dictionary.
        let mut dynamic = false;
        for (k, v) in d.iter() {
            if !k.is_exact_instance_of::<PyString>() {
                dynamic = true;
                break;
            }
            if !matches_tag(&k, "advertising")? {
                continue;
            }
            if !v.is_exact_instance_of::<PyString>() {
                dynamic = true;
                break;
            }
            if matches_tag(&v, "billboard")? {
                return Ok(true);
            }
        }
        if !dynamic {
            return Ok(false);
        }
    }
    for pair in tags.call_method0(intern!(cx.py(), "items"))?.try_iter()? {
        let [k, v] = unpack(&pair?)?;
        if matches_tag(&k, "advertising")? && matches_tag(&v, "billboard")? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn wp_board_rows<'py>(cx: &Ctx<'py>, feats: &Obj<'py>) -> PyResult<Vec<usize>> {
    let py = cx.py();
    let count = feats.getattr(intern!(py, "kind"))?.len()?;
    let map = cx.getattr(intern!(py, "mapgeom"))?;
    let point = map.getattr(intern!(py, "POINT"))?;
    let polygon = map.getattr(intern!(py, "POLYGON"))?;
    let int = py.get_type::<PyInt>();
    let mut rows = Vec::new();
    let codes = point.extract::<u8>().ok().zip(polygon.extract::<u8>().ok());
    for i in 0..count {
        // Read one byte directly from mapgeom.Features. Do not keep a
        // slice borrowed while callbacks can change the layer.
        let kind = feats.getattr(intern!(py, "kind"))?;
        if let Some((k, (pt, poly))) = kind
            .cast_exact::<PyArray1<u8>>()
            .ok()
            .and_then(|a| a.get_owned(i))
            .zip(codes)
        {
            if k != pt && k != poly {
                continue;
            }
        } else {
            let k = int.call1((kind.get_item(i)?,))?;
            if !(point.eq(&k)? || polygon.eq(&k)?) {
                continue;
            }
        }
        let predicate = cx.getattr(intern!(py, "_advertising"))?;
        let tags = cx.call_method1(intern!(py, "_tags_of"), (feats, i))?;
        if predicate.call1((tags,))?.is_truthy()? {
            rows.push(i);
        }
    }
    Ok(rows)
}

// Keep Python's numeric grammar for tagged heights. The source removes
// every lowercase m (including interior letters) before stripping spaces.
fn height(tags: &Obj<'_>) -> PyResult<f64> {
    let py = tags.py();
    let parse = || -> PyResult<f64> {
        let raw =
            tags.call_method1(intern!(py, "get"), (intern!(py, "height"), intern!(py, "")))?;
        let text = raw.str()?;
        if let Ok(s) = text.to_str() {
            if s.is_ascii() {
                let n = s
                    .trim_matches(space)
                    .trim_end_matches('m')
                    .trim_end_matches(space);
                if n.is_empty() {
                    return Ok(f64::NAN);
                }
                if n.bytes()
                    .all(|b| b.is_ascii_digit() || matches!(b, b'.' | b'+' | b'-' | b'e' | b'E'))
                {
                    return Ok(n.parse().unwrap_or(f64::NAN));
                }
            }
        }
        let cleaned = text
            .call_method1(intern!(py, "replace"), ("m", ""))?
            .call_method0(intern!(py, "strip"))?;
        py.get_type::<PyFloat>().call1((cleaned,))?.extract()
    };
    match parse() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(f64::NAN),
        r => r,
    }
}

#[pyfunction]
pub(super) fn wp_water_scale<'py>(cx: &Ctx<'py>, feats: &Obj<'py>, i: &Obj<'py>) -> PyResult<f64> {
    let py = cx.py();
    let hs = feats
        .getattr(intern!(py, "attrs"))?
        .call_method1(intern!(py, "get"), (intern!(py, "height"),))?;
    let mut h = f64::NAN;
    if !hs.is_none() && i.lt(hs.len()?)? {
        let read = || {
            py.get_type::<PyFloat>()
                .call1((hs.get_item(i)?,))?
                .extract::<f64>()
        };
        match read() {
            Err(e)
                if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) =>
            {
                ()
            }
            other => h = other?,
        }
    }
    if h.is_nan() {
        h = match cx.call_method1(intern!(py, "_tags_of"), (feats, i)) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => f64::NAN,
            result => height(&result?)?,
        };
    }
    if h.is_nan() || h <= 0.0 {
        return Ok(1.0);
    }
    let base: f64 = cx.getattr(intern!(py, "WATER_H"))?.extract()?;
    let bounds = cx.getattr(intern!(py, "WATER_SCALE"))?;
    Ok((h / base)
        .max(bounds.get_item(0)?.extract()?)
        .min(bounds.get_item(1)?.extract()?))
}

#[pyfunction]
pub(super) fn wp_pedestrian_lamp<'py>(
    cx: &Ctx<'py>,
    tags: &Obj<'py>,
    squares: &Obj<'py>,
    x: &Obj<'py>,
    y: &Obj<'py>,
    group: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let mount = tags
        .call_method1(
            intern!(py, "get"),
            (intern!(py, "lamp_mount"), intern!(py, "")),
        )?
        .str()?
        .call_method0(intern!(py, "strip"))?
        .call_method0(intern!(py, "lower"))?;
    if !cx.getattr(intern!(py, "PED_MOUNTS"))?.contains(mount)?
        && group.ne(intern!(py, "streetlight"))?
    {
        return false.into_bound_py_any(py);
    }
    let h = height(tags)?;
    if h.is_finite() {
        let max: f64 = cx.getattr(intern!(py, "PED_LAMP_MAX_H"))?.extract()?;
        if h > 0.0 && h <= max {
            return true.into_bound_py_any(py);
        }
        if h > max {
            return false.into_bound_py_any(py);
        }
    }
    let areas = if squares.is_callable() {
        squares.call0()?
    } else {
        squares.clone()
    };
    if !areas.is_truthy()? {
        return false.into_bound_py_any(py);
    }
    cx.call_method1(intern!(py, "_in_square"), (areas, x, y))
}
