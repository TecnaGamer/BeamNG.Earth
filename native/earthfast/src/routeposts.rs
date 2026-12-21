//! Adapter to the full-way route sign planner. The road and state readers
//! remain shared with the weekly sign index.
mod core;

use core::{Bounds, Panel, Site, Way};
use numpy::PyReadonlyArray2;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};

type Input<'py> = (
    i64,
    PyReadonlyArray2<'py, f64>,
    i8,
    (String, String),
    Vec<(String, String, bool)>,
);
type Indexed = (i64, f64, f64, Vec<Panel>);

#[pyfunction]
fn route_posts<'py>(
    py: Python<'py>,
    ways: Vec<Input<'py>>,
    bounds: Option<Bounds>,
) -> PyResult<Bound<'py, PyList>> {
    let mut input = Vec::with_capacity(ways.len());
    for (id, line, one, posted, routes) in ways {
        let line = line.as_array();
        if line.ncols() != 2 {
            return Err(PyValueError::new_err("expected lon/lat pairs"));
        }
        input.push(Way {
            id,
            points: line
                .rows()
                .into_iter()
                .map(|row| [row[0], row[1]])
                .collect(),
            one,
            posted,
            routes,
        });
    }
    let posts = py
        .detach(|| core::posts(input, bounds))
        .map_err(PyValueError::new_err)?;
    let result = PyList::empty(py);
    for post in posts {
        let p = post.site.point;
        let obj = PyDict::new(py);
        obj.set_item("id", post.site.id)?;
        obj.set_item("lon", p[0])?;
        obj.set_item("lat", p[1])?;
        obj.set_item("tags", PyDict::new(py))?;
        obj.set_item("kind", "roadside")?;
        let extra = PyDict::new(py);
        extra.set_item("type", "shield")?;
        let routes = PyList::empty(py);
        for (kind, number, direction) in post.site.routes {
            let route = PyDict::new(py);
            route.set_item("kind", kind)?;
            route.set_item("number", number)?;
            route.set_item("direction", direction)?;
            routes.append(route)?;
        }
        extra.set_item("routes", routes)?;
        extra.set_item("main_id", post.way)?;
        extra.set_item("point", PyList::new(py, p)?)?;
        let approach = PyList::empty(py);
        for point in post.approach {
            approach.append(PyList::new(py, point)?)?;
        }
        extra.set_item("approach", approach)?;
        extra.set_item("axis", PyList::new(py, post.axis)?)?;
        obj.set_item("roadside", extra)?;
        result.append(obj)?;
    }
    Ok(result)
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
    m.add("ROUTE_POST_ABI", 1)?;
    m.add("ROUTE_POST_STEP", core::STEP)?;
    m.add("ROUTE_POST_SEPARATION", core::SEPARATION)?;
    m.add_function(wrap_pyfunction!(route_posts, m)?)?;
    m.add_function(wrap_pyfunction!(route_post_select, m)?)?;
    m.add_function(wrap_pyfunction!(route_post_distance, m)?)?;
    Ok(())
}
