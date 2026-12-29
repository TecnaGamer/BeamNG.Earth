//! Join OSM ways by rounded geographic coordinates before stationing.
mod core;
use blake2::{digest::consts::U8, Blake2b, Digest};
use core::{Bounds, Panel, Site};
use pyo3::{
    prelude::*,
    types::{PyDict, PyFloat, PyList, PyTuple},
};
use std::collections::HashSet;
type Indexed = (i64, f64, f64, Vec<Panel>);

#[pyfunction]
fn route_posts<'py>(
    py: Python<'py>,
    ways: &Bound<'py, PyAny>,
    relations: &Bound<'py, PyAny>,
    index: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let rows = PyList::empty(py);
    let coords = PyDict::new(py);
    for way in ways.try_iter()? {
        let way = way?;
        let ids = PyList::empty(py);
        for point in way.get_item(1)?.try_iter()? {
            let key = PyTuple::new(
                py,
                point?
                    .try_iter()?
                    .map(|v| PyFloat::new(py, v?.extract::<f64>()?).call_method1("__round__", (7,)))
                    .collect::<PyResult<Vec<_>>>()?,
            )?;
            // The index hashes Python's tuple representation, including -0.0.
            let digest = Blake2b::<U8>::digest(key.repr()?.to_str()?.as_bytes());
            let id = u64::from_le_bytes(digest.into());
            coords.set_item(id, key)?;
            ids.append(id)?;
        }
        rows.append((way.get_item(0)?, ids, way.get_item(2)?))?;
    }
    let result = index.call1((rows, coords, relations))?;
    for row in result.try_iter()? {
        let row = row?;
        row.set_item("roadside", row.call_method1("pop", ("ways",))?.get_item(0)?)?;
    }
    Ok(result)
}

#[pyfunction]
fn posted_direction(
    tags: &Bound<'_, PyDict>,
    relations: &Bound<'_, PyAny>,
    direction: i64,
    route: &Bound<'_, PyAny>,
    axis: [f64; 2],
    cardinal: &Bound<'_, PyAny>,
    network: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let role = if direction > 0 { "forward" } else { "backward" };
    let field = format!("destination:direction:{role}");
    let value = tags.call_method1(
        "get",
        (
            field,
            tags.call_method1(
                "get",
                (
                    "destination:direction",
                    tags.call_method1("get", ("direction",))?,
                ),
            )?,
        ),
    )?;
    let posted = cardinal.call1((value,))?.extract::<String>()?;
    let mut choices = HashSet::new();
    for member in relations.try_iter()? {
        let member = member?;
        let net = member.call_method1("get", ("network",))?;
        if net.is_truthy()? && !network.call1((net,))?.eq(route.get_item(0)?)? {
            continue;
        }
        let side = member.call_method1("get", ("role",))?;
        if (side.eq("forward")? || side.eq("backward")?) && !side.eq(role)? {
            continue;
        }
        let mut label = cardinal
            .call1((member.call_method1("get", ("direction",))?,))?
            .extract::<String>()?;
        if label.is_empty() {
            label = cardinal.call1((side,))?.extract()?;
        }
        if !label.is_empty() {
            choices.insert(label);
        }
    }
    if !posted.is_empty() {
        return Ok(posted);
    }
    if choices.len() == 1 {
        return Ok(choices.into_iter().next().unwrap());
    }
    let mut ns = axis[1].abs() >= axis[0].abs();
    if route.is_truthy()? && (route.get_item(0)?.eq("US:I")? || route.get_item(0)?.eq("US:US")?) {
        let number = route.get_item(1)?;
        let raw = number.extract::<&str>()?;
        let digits = raw
            .strip_suffix(|ch: char| ch.is_ascii_uppercase())
            .unwrap_or(raw);
        // Match Python decimal digits, including non-ASCII route numbers.
        if !digits.is_empty() && digits.chars().all(|ch| ch.is_ascii_digit()) {
            ns = digits.as_bytes()[digits.len() - 1] % 2 == 1;
        } else if !digits.is_ascii()
            && route
                .py()
                .import("builtins")?
                .getattr("str")?
                .call_method1("isdecimal", (digits,))?
                .is_truthy()?
        {
            ns = route
                .py()
                .get_type::<pyo3::types::PyInt>()
                .call1((digits,))?
                .call_method1("__mod__", (2,))?
                .is_truthy()?;
        }
    }
    Ok(match (ns, axis[1] >= 0., axis[0] >= 0.) {
        (true, true, _) => "NORTH",
        (true, _, _) => "SOUTH",
        (_, _, true) => "EAST",
        _ => "WEST",
    }
    .into())
}

fn sites(input: Vec<Indexed>) -> Vec<Site> {
    input
        .into_iter()
        .map(|(id, lon, lat, routes)| Site {
            id,
            point: [lon, lat],
            routes,
        })
        .collect()
}

#[pyfunction]
fn route_post_select(
    py: Python<'_>,
    objects: Vec<Indexed>,
    bounds: Option<Bounds>,
    existing: Option<Vec<Indexed>>,
) -> Vec<usize> {
    py.detach(|| {
        let current = sites(objects);
        let others = existing.map(sites);
        core::select(
            &current.iter().collect::<Vec<_>>(),
            bounds,
            others.as_deref(),
        )
    })
}

#[pyfunction]
fn route_post_distance(lon: f64, lat: f64, lon2: f64, lat2: f64) -> f64 {
    core::distance([lon, lat], [lon2, lat2])
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROUTE_POST_ABI", 2)?;
    m.add_function(wrap_pyfunction!(posted_direction, m)?)?;
    m.add("ROUTE_POST_SEPARATION", core::SEPARATION)?;
    m.add_function(wrap_pyfunction!(route_posts, m)?)?;
    m.add_function(wrap_pyfunction!(route_post_select, m)?)?;
    m.add_function(wrap_pyfunction!(route_post_distance, m)?)?;
    Ok(())
}
