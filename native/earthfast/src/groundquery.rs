//! Adapter for the asyncio worker. Copy request coordinates once, before yielding.
//! The standalone server calls the same ground-query crate without this adapter.
use earth_ground_query::{heights, validate, Error};
use numpy::{PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList},
};

#[pyclass(frozen)]
struct GroundQuery {
    points: Vec<(f64, f64)>,
}

fn coordinate(value: &Bound<'_, PyAny>) -> PyResult<f64> {
    if value.is_instance_of::<PyFloat>()
        || (value.is_instance_of::<PyInt>() && !value.is_instance_of::<PyBool>())
    {
        value.extract()
    } else {
        Ok(f64::NAN)
    }
}

#[pyfunction]
fn ground_request<'py>(
    pts: &Bound<'py, PyAny>,
    aid: &Bound<'py, PyAny>,
    server: &Bound<'py, PyAny>,
    reply: &Bound<'py, PyDict>,
) -> PyResult<Option<(Bound<'py, PyAny>, GroundQuery)>> {
    let list = pts.cast::<PyList>().ok();
    if let Err(reason) = validate(list.map(|p| p.len())) {
        reply.set_item("error", reason)?;
        return Ok(None);
    }
    // The legacy anchor lookup accepts bool (an int subclass), unlike coordinates.
    let anchor = if aid.is_instance_of::<PyInt>() {
        Some(server.getattr("anchors")?.call_method1("get", (aid,))?).filter(|a| !a.is_none())
    } else {
        None
    };
    let Some(anchor) = anchor else {
        reply.set_item("error", "no such anchor")?;
        return Ok(None);
    };
    if server.getattr("dem")?.is_none() {
        reply.set_item("error", "no elevation data")?;
        return Ok(None);
    }
    let list = list.expect("validated list");
    let mut points = Vec::with_capacity(list.len() / 2);
    for i in (0..list.len()).step_by(2) {
        points.push((
            coordinate(&list.get_item(i)?)?,
            coordinate(&list.get_item(i + 1)?)?,
        ));
    }
    Ok(Some((anchor, GroundQuery { points })))
}

#[pyfunction]
fn ground_heights<'py>(
    py: Python<'py>,
    anchor: &Bound<'py, PyAny>,
    query: &GroundQuery,
    dem: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let frame = anchor.getattr("frame")?;
    let origin = frame
        .getattr("origin")?
        .extract::<PyReadonlyArray1<'_, f64>>()?;
    let rot = frame
        .getattr("rot")?
        .extract::<PyReadonlyArray2<'_, f64>>()?;
    let (o, r) = super::frame_of(&origin, &rot)?;
    let cap = anchor.getattr("hm_zoom")?.extract::<u32>()?;
    let values = heights(
        &query.points,
        cap,
        |x, y| {
            let (lat, lon, _) = super::e2g_one(x, y, 0., &o, &r);
            (lat, lon)
        },
        |zoom, points| -> PyResult<Vec<f64>> {
            let lat = PyArray1::from_vec(py, points.iter().map(|p| p.lat).collect());
            let lon = PyArray1::from_vec(py, points.iter().map(|p| p.lon).collect());
            let values = dem.call_method1("sample", (lat, lon, zoom))?;
            if let Ok(array) = values.extract::<PyReadonlyArray1<'_, f64>>() {
                Ok(array.as_array().iter().copied().collect())
            } else if let Ok(seq) = values.extract::<Vec<f64>>() {
                Ok(seq)
            } else {
                Ok(vec![values.extract::<f64>()?])
            }
        },
        |lat, lon, h| super::g2e_one(lat, lon, h, &o, &r).2,
    )
    .map_err(|err| match err {
        Error::Provider(err) => err,
        Error::Count => PyValueError::new_err("unexpected elevation count"),
    })?;
    let out = PyList::empty(py);
    for value in values {
        match value {
            Some(z) => out.append(z)?,
            None => out.append(false)?,
        }
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GROUND_QUERY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(ground_request, m)?)?;
    m.add_function(wrap_pyfunction!(ground_heights, m)?)?;
    Ok(())
}
