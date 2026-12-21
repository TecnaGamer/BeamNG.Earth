//! GPS requests use the existing netfetch transport, byte limits and JSON decoder.
mod core;
use core::{Avoided, Failure, Provider};
use pyo3::{
    exceptions::{
        PyAttributeError, PyIndexError, PyKeyError, PyOverflowError, PyTypeError, PyValueError,
    },
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyTuple},
};

fn angle(value: &Bound<'_, PyAny>) -> PyResult<Option<u16>> {
    if value.is_none() {
        return Ok(None);
    }
    let degrees = value.py().get_type::<PyInt>().call1((value,))?;
    degrees.call_method1("__mod__", (360,))?.extract().map(Some)
}

fn coord(v: &Bound<'_, PyAny>) -> PyResult<f64> {
    if v.is_exact_instance_of::<PyFloat>() {
        v.extract()
    } else {
        v.py().get_type::<PyFloat>().call1((v,))?.extract()
    }
}

#[pyfunction]
fn osrm_url(
    template: &str,
    ends: &Bound<'_, PyTuple>,
    bearing: &Bound<'_, PyAny>,
    via: &Bound<'_, PyAny>,
    limit: usize,
    range: u16,
) -> PyResult<String> {
    let mut points = Vec::new();
    points.push((coord(&ends.get_item(0)?)?, coord(&ends.get_item(1)?)?));
    for stop in via.try_iter()?.take(limit) {
        let stop = stop?;
        let pair = stop.try_iter()?.take(3).collect::<PyResult<Vec<_>>>()?;
        if pair.len() != 2 {
            return Err(PyValueError::new_err(if pair.len() > 2 {
                "too many values to unpack (expected 2)".to_string()
            } else {
                format!(
                    "not enough values to unpack (expected 2, got {})",
                    pair.len()
                )
            }));
        }
        points.push((coord(&pair[0])?, coord(&pair[1])?));
    }
    points.push((coord(&ends.get_item(2)?)?, coord(&ends.get_item(3)?)?));
    Ok(core::osrm(template, &points, angle(bearing)?, range))
}

#[pyfunction]
fn valhalla_url(
    base: &str,
    ends: &Bound<'_, PyTuple>,
    heading: &Bound<'_, PyAny>,
    dumps: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let heading = angle(heading)?;
    let encode = |i| dumps.call1((ends.get_item(i)?,))?.extract::<String>();
    Ok(core::valhalla(
        base,
        [&encode(0)?, &encode(1)?, &encode(2)?, &encode(3)?],
        heading,
    ))
}

fn malformed(e: &PyErr, py: Python<'_>) -> bool {
    e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyKeyError>(py)
        || e.is_instance_of::<PyIndexError>(py)
        || e.is_instance_of::<PyAttributeError>(py)
        || e.is_instance_of::<PyOverflowError>(py)
}

#[pyfunction]
fn route_plan<'py>(
    py: Python<'py>,
    net: &Bound<'py, PyAny>,
    routing: &Bound<'py, PyAny>,
    ends: &Bound<'py, PyTuple>,
    bearing: &Bound<'py, PyAny>,
    via: &Bound<'py, PyAny>,
    avoid: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let fetch = routing.getattr("netfetch")?;
    let loads = routing.getattr("json")?.getattr("loads")?;
    let empty = py.None().into_bound(py);
    let (route, note) = core::plan(
        avoid && !via.is_truthy()?,
        !bearing.is_none(),
        |provider, with_heading| {
            let val = provider == Provider::Valhalla;
            let mut decoding = false;
            let mut parsing = false;
            let mut request = || -> PyResult<_> {
                let b = if with_heading { bearing } else { &empty };
                let (a, c, d, e) = (
                    ends.get_item(0)?,
                    ends.get_item(1)?,
                    ends.get_item(2)?,
                    ends.get_item(3)?,
                );
                let kw = PyDict::new(py);
                kw.set_item("kind", "demand")?;
                let url = if val {
                    routing.call_method1("valhalla_url", (a, c, d, e, b))?
                } else {
                    kw.set_item("max_bytes", routing.getattr("OSRM_MAX_BYTES")?)?;
                    routing.call_method1("url", (a, c, d, e, b, via))?
                };
                let body = net.call_method("get", (url,), Some(&kw))?.getattr("body")?;
                decoding = true;
                let data = loads.call1((body.call_method1("decode", ("utf-8",))?,))?;
                decoding = false;
                parsing = true;
                routing.call_method1(if val { "parse_valhalla" } else { "parse" }, (data,))
            };
            request().map_err(|err| {
                let is = |module: &Bound<'py, PyAny>, kind: &str| {
                    module.getattr(kind).is_ok_and(|t| err.matches(py, &t).unwrap_or(false))
                };
                let failure = if val
                    && (is(routing, "ValhallaUnavailable")
                        || is(&fetch, "FetchError")
                        || (decoding && err.is_instance_of::<PyValueError>(py))
                        || (parsing && malformed(&err, py)))
                {
                    Failure::Unavailable
                } else if err.is_instance_of::<PyValueError>(py)
                    || (!val
                        && is(&fetch, "FetchFailed")
                        && !is(&fetch, "TooLarge")
                        && err
                            .value(py)
                            .getattr("status")
                            .is_ok_and(|s| s.eq(400).unwrap_or(false)))
                {
                    Failure::NoRoute
                } else {
                    Failure::Fatal
                };
                (failure, err)
            })
        },
    )?;
    match note {
        Avoided::Omit => (),
        Avoided::Unknown => route.set_item("avoided", py.None())?,
        Avoided::Answer(value) => route.set_item("avoided", value)?,
    }
    Ok(route)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROUTE_PROVIDER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(osrm_url, m)?)?;
    m.add_function(wrap_pyfunction!(valhalla_url, m)?)?;
    m.add_function(wrap_pyfunction!(route_plan, m)?)?;
    Ok(())
}
