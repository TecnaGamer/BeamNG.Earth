//! Convert provider responses to the game's ordered turn and lane records.
mod core;
use pyo3::exceptions::{PyIndexError, PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

fn number(d: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<f64>> {
    let Some(v) = d.get_item(key)? else {
        return Ok(None);
    };
    if !v.is_exact_instance_of::<PyFloat>() && !v.is_exact_instance_of::<PyInt>() {
        return Ok(None);
    }
    let x = v.extract::<f64>()?;
    Ok((x.is_finite() && x >= 0.).then_some(x))
}

fn list<'py>(d: &Bound<'py, PyDict>, key: &str) -> PyResult<Option<Bound<'py, PyList>>> {
    Ok(d.get_item(key)?.and_then(|v| v.cast_into().ok()))
}

fn pair(p: &Bound<'_, PyAny>, geojson: bool) -> PyResult<Option<(f64, f64)>> {
    let py = p.py();
    let read = || -> PyResult<_> {
        let get = |i: usize| -> PyResult<f64> {
            let v = p.get_item(i)?;
            if v.is_exact_instance_of::<PyFloat>() {
                v.extract()
            } else {
                py.get_type::<PyFloat>().call1((v,))?.extract()
            }
        };
        let (a, b) = (get(0)?, get(1)?);
        Ok(if geojson {
            core::coordinate(b, a)
        } else {
            core::coordinate(a, b)
        })
    };
    match read() {
        Ok(v) => Ok(v),
        Err(e)
            if e.is_instance_of::<PyIndexError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

// CPython rounds the original binary value, including half-way cases and -0.
fn rounded(py: Python<'_>, x: f64, digits: u8) -> PyResult<Bound<'_, PyAny>> {
    PyFloat::new(py, x).call_method1("__round__", (digits,))
}

struct Turn<'py> {
    name: Option<Bound<'py, PyAny>>,
    distance: f64,
    duration: f64,
    leg: usize,
    offset: f64,
    position: (f64, f64),
}
impl<'py> Turn<'py> {
    fn record(self, py: Python<'py>, kind: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyDict>> {
        let step = PyDict::new(py);
        step.set_item("type", kind)?;
        if let Some(name) = self.name.filter(|s| s.is_instance_of::<PyString>()) {
            step.set_item("name", name)?;
        } else {
            step.set_item("name", "")?;
        }
        step.set_item("distance", self.distance)?;
        step.set_item("duration", self.duration)?;
        step.set_item("leg", self.leg)?;
        step.set_item("offset", rounded(py, self.offset, 1)?)?;
        let location = PyDict::new(py);
        location.set_item("lat", rounded(py, self.position.0, 6)?)?;
        location.set_item("lon", rounded(py, self.position.1, 6)?)?;
        step.set_item("location", location)?;
        Ok(step)
    }
}

// The first texts of a Valhalla sign's elements ("exit_number_elements":
// [{"text": "12"}, ...]). Python joins them: a JSON text may hold a lone
// surrogate, which has no UTF-8 form.
fn sign_text<'py>(
    sign: Option<&Bound<'py, PyDict>>,
    key: &str,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Some(rows) = sign.map(|s| list(s, key)).transpose()?.flatten() else {
        return Ok(None);
    };
    let texts = PyList::empty(rows.py());
    for v in rows.iter() {
        if texts.len() == 3 {
            break;
        }
        let Ok(e) = v.cast::<PyDict>() else { continue };
        if let Some(text) = e
            .get_item("text")?
            .filter(|x| x.is_instance_of::<PyString>())
        {
            if text.is_truthy()? {
                texts.append(text)?;
            }
        }
    }
    if texts.is_empty() {
        return Ok(None);
    }
    PyString::new(rows.py(), ", ")
        .call_method1("join", (texts,))
        .map(Some)
}

// The signs as OSRM's steps have them: the exit's number, "road: places".
fn signs(step: &Bound<'_, PyDict>, m: &Bound<'_, PyDict>) -> PyResult<()> {
    let sign = m
        .get_item("sign")?
        .and_then(|x| x.cast_into::<PyDict>().ok());
    let sign = sign.as_ref();
    if let Some(exits) = sign_text(sign, "exit_number_elements")? {
        step.set_item("exits", exits)?;
    }
    let roads = sign_text(sign, "exit_branch_elements")?;
    let places = sign_text(sign, "exit_toward_elements")?;
    let to = match (roads, places) {
        (Some(roads), Some(places)) => roads.add(": ")?.add(places)?,
        (Some(one), None) | (None, Some(one)) => one,
        (None, None) => return Ok(()),
    };
    step.set_item("destinations", to)
}

fn bearings(step: &Bound<'_, PyDict>, m: &Bound<'_, PyDict>) -> PyResult<()> {
    for (src, dst) in [
        ("bearing_before", "bearingBefore"),
        ("bearing_after", "bearingAfter"),
    ] {
        if let Some(x) = number(m, src)?.filter(|&x| x < 360.) {
            step.set_item(dst, x)?;
        }
    }
    Ok(())
}

fn exit_number(step: &Bound<'_, PyDict>, m: &Bound<'_, PyDict>, key: &str) -> PyResult<()> {
    if let Some(x) = m
        .get_item(key)?
        .filter(|x| x.is_exact_instance_of::<PyInt>())
    {
        if x.gt(0)? {
            step.set_item("exit", x)?;
        }
    }
    Ok(())
}

// Later intersections are on the road after this turn, never its guidance.
fn lanes(step: &Bound<'_, PyDict>, s: &Bound<'_, PyDict>) -> PyResult<()> {
    let Some(intersections) = list(s, "intersections")?.filter(|l| !l.is_empty()) else {
        return Ok(());
    };
    let Ok(first) = intersections.get_item(0)?.cast_into::<PyDict>() else {
        return Ok(());
    };
    let Some(raw) = list(&first, "lanes")? else {
        return Ok(());
    };
    let py = step.py();
    let out = PyList::empty(py);
    for v in raw.iter() {
        let Ok(lane) = v.cast::<PyDict>() else {
            continue;
        };
        let Some(valid) = lane
            .get_item("valid")?
            .filter(|x| x.is_exact_instance_of::<PyBool>())
        else {
            continue;
        };
        let Some(values) = list(lane, "indications")? else {
            continue;
        };
        let entry = PyDict::new(py);
        entry.set_item("valid", valid)?;
        let indications = PyList::empty(py);
        for value in values.iter().filter(|x| x.is_instance_of::<PyString>()) {
            indications.append(value)?;
        }
        entry.set_item("indications", indications)?;
        out.append(entry)?;
    }
    step.set_item("lanes", out)
}

#[pyfunction]
fn route_steps<'py>(legs: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyList>>> {
    let py = legs.py();
    let out = PyList::empty(py);
    let mut progress = core::Progress::default();
    let mut available = false;
    for (idx, v) in legs.try_iter()?.enumerate() {
        let Ok(leg) = v?.cast_into::<PyDict>() else {
            continue;
        };
        let raw = list(&leg, "steps")?;
        available |= raw.is_some();
        for item in raw.iter().flat_map(|l| l.iter()) {
            let Ok(s) = item.cast::<PyDict>() else {
                continue;
            };
            let distance = number(s, "distance")?.unwrap_or_default();
            let offset = progress.advance(distance);
            let Some(m) = s
                .get_item("maneuver")?
                .and_then(|x| x.cast_into::<PyDict>().ok())
            else {
                continue;
            };
            let Some(kind) = m
                .get_item("type")?
                .and_then(|x| x.cast_into::<PyString>().ok())
            else {
                continue;
            };
            let Some(loc) = m
                .get_item("location")?
                .filter(|x| !x.is_instance_of::<PyDict>())
            else {
                continue;
            };
            let Some(position) = pair(&loc, true)? else {
                continue;
            };
            let step = Turn {
                name: s.get_item("name")?,
                distance,
                duration: number(s, "duration")?.unwrap_or_default(),
                leg: idx + 1,
                offset,
                position,
            }
            .record(py, &kind)?;
            if let Some(modifier) = m
                .get_item("modifier")?
                .filter(|x| x.is_instance_of::<PyString>())
            {
                step.set_item("modifier", modifier)?;
            }
            exit_number(&step, &m, "exit")?;
            for key in [
                "ref",
                "destinations",
                "exits",
                "rotary_name",
                "driving_side",
            ] {
                if let Some(v) = s.get_item(key)?.filter(|x| x.is_instance_of::<PyString>()) {
                    if v.is_truthy()? {
                        step.set_item(key, v)?;
                    }
                }
            }
            // (no ferry sails in the game: the GPS says so)
            if let Some(mode) = s.get_item("mode")? {
                if mode.eq("ferry")? {
                    step.set_item("mode", "ferry")?;
                }
            }
            bearings(&step, &m)?;
            lanes(&step, s)?;
            out.append(step)?;
        }
        progress.finish_leg(number(&leg, "distance")?);
    }
    Ok(available.then_some(out))
}

#[pyfunction]
fn route_valhalla_steps<'py>(
    maneuvers: &Bound<'py, PyAny>,
    pts: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let Ok(raw) = maneuvers.cast::<PyList>() else {
        return Ok(None);
    };
    let py = pts.py();
    let out = PyList::empty(py);
    let mut progress = core::Progress::default();
    for v in raw.iter() {
        let Ok(m) = v.cast::<PyDict>() else { continue };
        let distance = number(m, "length")?.unwrap_or_default() * 1000.;
        let offset = progress.advance(distance);
        let id = if let Some(t) = m.get_item("type")? {
            t.hash()?;
            t.extract::<f64>()
                .ok()
                .filter(|x| x.fract() == 0.)
                .unwrap_or_default() as i64
        } else {
            0
        };
        let (kind, modifier) = core::kind(id);
        let Some(idx) = m
            .get_item("begin_shape_index")?
            .filter(|x| x.is_exact_instance_of::<PyInt>())
            .and_then(|x| x.extract::<usize>().ok())
        else {
            continue;
        };
        if idx >= pts.len()? {
            continue;
        }
        let p = pts.get_item(idx)?;
        let position = (p.get_item(0)?.extract()?, p.get_item(1)?.extract()?);
        let name = list(m, "street_names")?
            .filter(|l| !l.is_empty())
            .map(|l| l.get_item(0))
            .transpose()?;
        let step = Turn {
            name,
            distance: rounded(py, distance, 1)?.extract()?,
            duration: number(m, "time")?.unwrap_or_default(),
            leg: 1,
            offset,
            position,
        }
        .record(py, &PyString::new(py, kind))?;
        if let Some(x) = modifier {
            step.set_item("modifier", x)?;
        }
        if kind == "roundabout" {
            exit_number(&step, m, "roundabout_exit_count")?;
        }
        if id == 28 {
            step.set_item("mode", "ferry")?;
        }
        bearings(&step, m)?;
        signs(&step, m)?;
        out.append(step)?;
    }
    Ok(Some(out))
}

#[pyfunction]
fn route_via(raw: &Bound<'_, PyAny>, limit: usize) -> PyResult<Vec<(f64, f64)>> {
    let mut out = Vec::new();
    if raw.is_instance_of::<PyList>() || raw.is_instance_of::<PyTuple>() {
        for item in raw.try_iter()? {
            if out.len() == limit {
                break;
            }
            if let Some(p) = pair(&item?, false)? {
                out.push(p);
            }
        }
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DIRECTIONS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(route_steps, m)?)?;
    m.add_function(wrap_pyfunction!(route_valhalla_steps, m)?)?;
    m.add_function(wrap_pyfunction!(route_via, m)?)?;
    Ok(())
}
