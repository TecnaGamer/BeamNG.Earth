//! Provider reply adapters. Valhalla positions already have the game's
//! coordinate order. Keep them for maneuver indexing instead of allocating
//! and then reversing a full synthetic GeoJSON route.
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PyString},
};

fn number(v: &Bound<'_, PyAny>) -> PyResult<f64> {
    if v.is_exact_instance_of::<PyFloat>() {
        v.extract()
    } else {
        v.py().get_type::<PyFloat>().call1((v,))?.extract()
    }
}

fn metric(record: &Bound<'_, PyAny>, key: &str) -> PyResult<f64> {
    let v = record.call_method1("get", (key,))?;
    if v.is_truthy()? {
        number(&v)
    } else {
        Ok(0.)
    }
}

fn rounded(py: Python<'_>, x: f64, digits: u8) -> PyResult<Bound<'_, PyAny>> {
    PyFloat::new(py, x).call_method1("__round__", (digits,))
}

fn overview<'py>(
    api: &Bound<'py, PyAny>,
    pts: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyDict>, Option<f64>)> {
    let py = api.py();
    let mut pts = api.call_method1("simplify", (pts,))?;
    let max = api.getattr("MAX_POINTS")?.extract::<usize>()?;
    let mut tol = api.getattr("SIMPLIFY_M")?.extract::<f64>()?;
    let fine = pts.clone();
    let initial = tol;
    while pts.len()? > max {
        tol *= 2.;
        pts = api.call_method1("simplify", (&fine, tol))?;
    }
    let points = PyList::empty(py);
    for v in pts.try_iter()? {
        let p = v?;
        let lat = rounded(py, p.get_item(0)?.extract()?, 6)?;
        let lon = rounded(py, p.get_item(1)?.extract()?, 6)?;
        points.append(PyList::new(py, [lat, lon])?)?;
    }
    let route = PyDict::new(py);
    route.set_item("points", points)?;
    Ok((route, (tol > initial).then_some(tol)))
}

#[pyfunction]
fn route_parse_osrm<'py>(
    api: &Bound<'py, PyAny>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = api.py();
    let Ok(answer) = data.cast::<PyDict>() else {
        return Err(PyValueError::new_err("no route (bad answer)"));
    };
    let code = answer.call_method1("get", ("code",))?;
    let routes = answer.call_method1("get", ("routes",))?;
    if !code.eq("Ok")? || !routes.is_truthy()? {
        return Err(PyValueError::new_err(format!("no route ({})", code.str()?)));
    }
    let r = routes.get_item(0)?;
    let coords = r.get_item("geometry")?.get_item("coordinates")?;
    let pts = PyList::empty(py);
    for raw in coords.try_iter()? {
        let c = raw?;
        pts.append((number(&c.get_item(1)?)?, number(&c.get_item(0)?)?))?;
    }
    let (out, slack) = overview(api, pts.as_any())?;
    out.set_item("dist", metric(&r, "distance")?)?;
    out.set_item("dur", metric(&r, "duration")?)?;
    if let Some(tol) = slack {
        out.set_item("slack", tol)?;
    }
    let mut legs = r.call_method1("get", ("legs",))?;
    if !legs.is_truthy()? {
        legs = PyList::empty(py).into_any();
    }
    let steps = api.call_method1("_steps", (&legs,))?;
    if !steps.is_none() {
        out.set_item("steps", steps)?;
    }
    if legs.len()? > 1 {
        let spans = PyList::empty(py);
        for item in legs.try_iter()? {
            let leg = item?;
            let d = rounded(py, metric(&leg, "distance")?, 1)?;
            let t = rounded(py, metric(&leg, "duration")?, 1)?;
            spans.append(PyList::new(py, [d, t])?)?;
        }
        out.set_item("legs", spans)?;
    }
    Ok(out)
}

#[pyfunction]
fn route_parse_valhalla<'py>(
    api: &Bound<'py, PyAny>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let unavailable = |reason: &str| -> PyErr {
        match api.call_method1("ValhallaUnavailable", (reason,)) {
            Ok(exc) => PyErr::from_value(exc),
            Err(e) => e,
        }
    };
    let no_route = || PyValueError::new_err("no route (valhalla)");
    let Ok(answer) = data.cast::<PyDict>() else {
        return Err(unavailable("no trip in the answer"));
    };
    let trip = answer.call_method1("get", ("trip",))?;
    if trip.is_none() && (answer.contains("error_code")? || answer.contains("error")?) {
        return Err(no_route());
    }
    let trip = trip
        .cast::<PyDict>()
        .map_err(|_| unavailable("no trip in the answer"))?;
    let legs = trip.call_method1("get", ("legs",))?;
    if !trip.call_method1("get", ("status", 0))?.eq(0)? || !legs.is_truthy()? {
        return Err(no_route());
    }
    let bad = || unavailable("malformed trip");
    let summary = trip
        .call_method1("get", ("summary",))?
        .cast_into::<PyDict>()
        .map_err(|_| bad())?;
    let leg = legs
        .cast::<PyList>()
        .map_err(|_| bad())?
        .get_item(0)?
        .cast_into::<PyDict>()
        .map_err(|_| bad())?;
    let shape = leg
        .call_method1("get", ("shape",))?
        .cast_into::<PyString>()
        .map_err(|_| bad())?;
    let length = summary.call_method1("get", ("length", 0))?;
    if !(length.is_instance_of::<PyInt>() || length.is_instance_of::<PyFloat>()) {
        return Err(bad());
    }
    let pts = match api.call_method1("decode_polyline", (shape,)) {
        Err(e) if e.is_instance_of::<PyValueError>(api.py()) => {
            return Err(unavailable(&e.value(api.py()).str()?.to_string()))
        }
        other => other?,
    };
    if pts.len()? < 2 {
        return Err(unavailable("shape of under two points"));
    }
    let distance = metric(&summary, "length")? * 1000.;
    let (out, slack) = overview(api, &pts)?;
    out.set_item("dist", distance)?;
    out.set_item("dur", metric(&summary, "time")?)?;
    if let Some(tol) = slack {
        out.set_item("slack", tol)?;
    }
    let steps = api.call_method1(
        "valhalla_steps",
        (leg.call_method1("get", ("maneuvers",))?, pts),
    )?;
    if !steps.is_none() {
        out.set_item("steps", steps)?;
    }
    Ok(out)
}

fn nonnegative(data: &Bound<'_, PyDict>, key: &str) -> PyResult<f64> {
    let Some(v) = data.get_item(key)? else {
        return Ok(0.);
    };
    if !v.is_exact_instance_of::<PyInt>() && !v.is_exact_instance_of::<PyFloat>() {
        return Ok(0.);
    }
    let x = v.extract::<f64>()?;
    Ok(if x.is_finite() && x >= 0. { x } else { 0. })
}

#[pyfunction]
fn route_parse_trip<'py>(
    api: &Bound<'py, PyAny>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = api.py();
    let unavailable = |reason: &str| match api.call_method1("ValhallaUnavailable", (reason,)) {
        Ok(exc) => PyErr::from_value(exc),
        Err(e) => e,
    };
    let bad = || unavailable("malformed trip");
    let no_route = || PyValueError::new_err("no route (valhalla)");
    let answer = data
        .cast::<PyDict>()
        .map_err(|_| unavailable("no trip in the answer"))?;
    let trip = answer.call_method1("get", ("trip",))?;
    if trip.is_none() && (answer.contains("error_code")? || answer.contains("error")?) {
        return Err(no_route());
    }
    let trip = trip
        .cast::<PyDict>()
        .map_err(|_| unavailable("no trip in the answer"))?;
    let legs = trip
        .call_method1("get", ("legs",))?
        .cast_into::<PyList>()
        .map_err(|_| no_route())?;
    if !trip.call_method1("get", ("status", 0))?.eq(0)? || legs.is_empty() {
        return Err(no_route());
    }
    let points = PyList::empty(py);
    let times = PyList::empty(py);
    let spans = PyList::empty(py);
    let steps = PyList::empty(py);
    let mut offset = 0.;
    for (idx, item) in legs.iter().enumerate() {
        let leg = item.cast::<PyDict>().map_err(|_| bad())?;
        let sm = leg
            .call_method1("get", ("summary",))?
            .cast_into::<PyDict>()
            .map_err(|_| bad())?;
        let code = leg
            .call_method1("get", ("shape",))?
            .cast_into::<PyString>()
            .map_err(|_| bad())?;
        let shape = match api.call_method1("decode_polyline", (code,)) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return Err(unavailable(&e.value(py).str()?.to_string()))
            }
            other => other?,
        };
        let length = nonnegative(&sm, "length")? * 1000.;
        let time = rounded(py, nonnegative(&sm, "time")?, 1)?;
        times.append(&time)?;
        spans.append(PyList::new(py, [rounded(py, length, 1)?, time])?)?;
        for (i, point) in shape.try_iter()?.enumerate() {
            let point = point?;
            if i == 0 && !points.is_empty() && point.eq(points.get_item(points.len() - 1)?)? {
                continue;
            }
            points.append(point)?;
        }
        let turns = api.call_method1(
            "valhalla_steps",
            (leg.call_method1("get", ("maneuvers",))?, shape),
        )?;
        if turns.is_truthy()? {
            for turn in turns.try_iter()? {
                let st = turn?;
                st.set_item("leg", idx + 1)?;
                st.set_item(
                    "offset",
                    rounded(py, st.get_item("offset")?.extract::<f64>()? + offset, 1)?,
                )?;
                steps.append(st)?;
            }
        }
        offset += length;
    }
    if points.len() < 2 {
        return Err(unavailable("shape of under two points"));
    }
    let (out, slack) = overview(api, points.as_any())?;
    out.set_item("dist", offset)?;
    out.set_item("dur", py.import("builtins")?.call_method1("sum", (times,))?)?;
    if let Some(tol) = slack {
        out.set_item("slack", tol)?;
    }
    if !steps.is_empty() {
        out.set_item("steps", steps)?;
    }
    if spans.len() > 1 {
        out.set_item("legs", spans)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROUTE_RESPONSE_ABI", 2)?;
    m.add_function(wrap_pyfunction!(route_parse_trip, m)?)?;
    m.add_function(wrap_pyfunction!(route_parse_osrm, m)?)?;
    m.add_function(wrap_pyfunction!(route_parse_valhalla, m)?)?;
    Ok(())
}
