//! Measured turbine scale and urban filtering, with OSM lengths in metres or feet.
use pyo3::{
    exceptions::{PyException, PyUnicodeEncodeError},
    intern,
    prelude::*,
    types::{PyDict, PyInt, PyList, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

// The matched grammar permits an unsigned integer and an optional fraction.
// Do not let the float parser accept signs, exponents, or a trailing dot.
fn measurement(text: &str) -> Option<f64> {
    // Python's whitespace includes four additional ASCII separators.
    let space = |c: char| c.is_ascii_whitespace() || matches!(c, '\x0b' | '\x1c'..='\x1f');
    let s = text.trim_matches(space);
    let digits = |s: &str| s.bytes().take_while(u8::is_ascii_digit).count();
    let mut end = digits(s);
    if end == 0 {
        return None;
    }
    if s.as_bytes().get(end) == Some(&b'.') {
        let n = digits(&s[end + 1..]);
        if n == 0 {
            return None;
        }
        end += 1 + n;
    }
    let unit = s[end..].trim_start_matches(space);
    let feet = unit == "'" || unit.eq_ignore_ascii_case("ft") || unit.eq_ignore_ascii_case("feet");
    if !feet
        && !unit.is_empty()
        && !["m", "metre", "metres", "meter", "meters"]
            .iter()
            .any(|m| unit.eq_ignore_ascii_case(m))
    {
        return None;
    }
    let mut length = s[..end].parse::<f64>().ok()?;
    if feet {
        length *= 0.3048;
    }
    (length.is_finite() && length > 0.0).then_some(length)
}

// Match the host's Unicode version for decimal digits. All accepted unit
// letters are ASCII except long s, accepted by the case-insensitive suffix.
fn unicode_length(py: Python<'_>, s: &str) -> PyResult<Option<f64>> {
    let mut buf = String::with_capacity(s.len());
    for c in s.chars() {
        buf.push(match c {
            'ſ' => 's',
            c if c.is_ascii() => c,
            c if c.is_whitespace() => ' ',
            _ => {
                let x = PyString::new(py, c.encode_utf8(&mut [0; 4]));
                if !x.call_method0(intern!(py, "isdecimal"))?.is_truthy()? {
                    return Ok(None);
                }
                let n: u8 = py.get_type::<PyInt>().call1((x,))?.extract()?;
                char::from(b'0' + n)
            }
        });
    }
    Ok(measurement(&buf))
}

#[pyfunction]
pub(super) fn wt_length_m(cx: &Ctx<'_>, value: &Obj<'_>) -> PyResult<Option<f64>> {
    if value.is_none() {
        return Ok(None);
    }
    let text = value.str()?;
    match text.to_str() {
        Ok(s) if s.is_ascii() => Ok(measurement(s)),
        Ok(s) => unicode_length(cx.py(), s),
        // No surrogate can occur in a valid measurement.
        Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(cx.py()) => Ok(None),
        Err(e) => Err(e),
    }
}

fn read<'py>(cx: &Ctx<'py>, tags: &Obj<'py>, key: &Obj<'py>) -> PyResult<Option<f64>> {
    let py = cx.py();
    let f = cx.getattr(intern!(py, "length_m"))?;
    let raw = tags.call_method1(intern!(py, "get"), (key,))?;
    f.call1((raw,))?.extract()
}

#[pyfunction]
pub(super) fn wt_dimensions<'py>(cx: &Ctx<'py>, tags: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let hub: f64 = cx.getattr(intern!(py, "MODEL_HUB_M"))?.extract()?;
    let rotor: f64 = cx.getattr(intern!(py, "MODEL_ROTOR_M"))?.extract()?;
    let tip: f64 = cx.getattr(intern!(py, "MODEL_TIP_M"))?.extract()?;
    let mut scale = 1.0;
    let mut basis = "model_default";
    for (key, unit, source) in [
        (intern!(py, "height:hub"), hub, "osm:height:hub"),
        (intern!(py, "rotor:diameter"), rotor, "osm:rotor:diameter"),
        (intern!(py, "height"), tip, "osm:height"),
    ] {
        if let Some(length) = read(cx, tags, key)? {
            let ratio = length / unit;
            if cx.getattr(intern!(py, "MIN_SCALE"))?.extract::<f64>()? <= ratio
                && ratio <= cx.getattr(intern!(py, "MAX_SCALE"))?.extract::<f64>()?
            {
                scale = ratio;
                basis = source;
                break;
            }
        }
    }
    let out = PyDict::new(py);
    out.set_item(intern!(py, "basis"), basis)?;
    out.set_item(intern!(py, "hub_height_m"), hub * scale)?;
    out.set_item(intern!(py, "rotor_diameter_m"), rotor * scale)?;
    out.set_item(intern!(py, "tip_height_m"), tip * scale)?;
    out.set_item(intern!(py, "scale"), scale)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn wt_small<'py>(cx: &Ctx<'py>, tags: &Obj<'py>) -> PyResult<bool> {
    let py = cx.py();
    // Both lookups precede either comparison, even when the rotor is small.
    let rotor = read(cx, tags, intern!(py, "rotor:diameter"))?;
    let hub = read(cx, tags, intern!(py, "height:hub"))?;
    if let Some(m) = rotor {
        if m < cx.getattr(intern!(py, "SMALL_ROTOR_M"))?.extract::<f64>()? {
            return Ok(true);
        }
    }
    if let Some(m) = hub {
        return Ok(m < cx.getattr(intern!(py, "SMALL_HUB_M"))?.extract::<f64>()?);
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn wt_sized<'py>(cx: &Ctx<'py>, tags: &Obj<'py>) -> PyResult<bool> {
    for key in cx.getattr(intern!(cx.py(), "SIZE_KEYS"))?.try_iter()? {
        if read(cx, tags, &key?)?.is_some() {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn wt_keep<'py>(
    cx: &Ctx<'py>,
    features: &Obj<'py>,
    built_fn: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let out = PyList::empty(py);
    for item in features.try_iter()? {
        let t = item?;
        let check = |name: &Bound<'py, PyString>| -> PyResult<bool> {
            cx.getattr(name)?
                .call1((t.getattr(intern!(py, "tags"))?,))?
                .is_truthy()
        };
        if check(intern!(py, "small"))? {
            continue;
        }
        if !built_fn.is_none() && !check(intern!(py, "sized"))? {
            let built = || -> PyResult<bool> {
                let lat = t.getattr(intern!(py, "lat"))?;
                let lon = t.getattr(intern!(py, "lon"))?;
                built_fn.call1((lat, lon))?.is_truthy()
            };
            match built() {
                Ok(true) => continue,
                Ok(false) => (),
                Err(e) if e.is_instance_of::<PyException>(py) => {
                    // Unknown land cover keeps the turbine.
                    cx.getattr(intern!(py, "log"))?.call_method1(
                        intern!(py, "debug"),
                        (
                            "wind turbine land cover: %s: %s",
                            e.get_type(py).name()?,
                            e.value(py),
                        ),
                    )?;
                }
                Err(e) => return Err(e),
            }
        }
        out.append(t)?;
    }
    Ok(out)
}
