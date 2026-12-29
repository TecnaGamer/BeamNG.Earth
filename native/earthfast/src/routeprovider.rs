//! The GPS requests' addresses. routing.plan makes the requests: no Rust frame
//! may be on a thread that waits for the network (tests/test_exit_network.py).
mod core;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyFloat, PyInt, PyTuple},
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

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROUTE_PROVIDER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(osrm_url, m)?)?;
    m.add_function(wrap_pyfunction!(valhalla_url, m)?)?;
    Ok(())
}
