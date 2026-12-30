//! Only transfer numeric paths and route identities. The host resolves
//! membership, state and feature rules between calls.
#[path = "../../world-server/src/route_stations.rs"]
mod core;
use core::{Edge, Point, Source};
use pyo3::prelude::*;

#[pyfunction]
fn route_chains(
    py: Python<'_>,
    arms: Vec<Vec<i128>>,
    edges: Vec<Edge>,
) -> Vec<(Vec<usize>, Vec<usize>)> {
    py.detach(|| core::chains(&arms, &edges))
}

#[pyfunction]
fn route_parts(
    py: Python<'_>,
    parts: Vec<(Option<String>, Vec<Point>)>,
) -> Vec<(usize, Vec<usize>)> {
    py.detach(|| core::streamed_parts(&parts))
}

type Row = (f64, usize, Point, Point, Vec<Point>);

#[pyfunction]
#[pyo3(signature = (path, junctions, spacing=None))]
fn route_sites(
    py: Python<'_>,
    path: Vec<Point>,
    junctions: Vec<usize>,
    spacing: Option<f64>,
) -> Vec<Row> {
    let source = spacing.map_or(Source::Streamed, |spacing| Source::Indexed { spacing });
    py.detach(|| {
        core::sites(&path, &junctions, source)
            .into_iter()
            .map(|s| (s.event, s.segment, s.point, s.axis, s.approach))
            .collect()
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROUTE_STATIONS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(route_chains, m)?)?;
    m.add_function(wrap_pyfunction!(route_parts, m)?)?;
    m.add_function(wrap_pyfunction!(route_sites, m)?)
}
