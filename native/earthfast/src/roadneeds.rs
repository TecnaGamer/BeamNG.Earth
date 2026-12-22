//! Project the four road tile corners in place. Leave clipping, the
//! coverage budget and its exception to the shared map cell query.
mod core;
use super::{e2g_one, frame_of};
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::BTreeMap;

#[pyfunction]
fn road_tile_bounds(
    origin: PyReadonlyArray1<'_, f64>,
    rotation: PyReadonlyArray2<'_, f64>,
    bounds: (f64, f64, f64, f64),
    margin: f64,
    world: Option<(f64, f64)>,
) -> PyResult<(f64, f64, f64, f64)> {
    let (o, r) = frame_of(&origin, &rotation)?;
    let (x0, y0, x1, y1) = bounds;
    // A GeoBox uses the inverse of the ellipsoid's world placement.
    // The anchor plane inverse can lose an entire cell at an exact edge.
    let frame = world.map(|(lat, lon)| super::geotiles::Frame::new(lat, lon));
    let project = |x, y| match &frame {
        Some(frame) => frame.world_to_latlon(x, y),
        None => {
            let (lat, lon, _) = e2g_one(x, y, 0., &o, &r);
            (lat, lon)
        }
    };
    let (mut south, mut west) = project(x0 - margin, y0 - margin);
    let (mut north, mut east) = (south, west);
    for (x, y) in [
        (x1 + margin, y0 - margin),
        (x0 - margin, y1 + margin),
        (x1 + margin, y1 + margin),
    ] {
        let (lat, lon) = project(x, y);
        south = south.min(lat);
        west = west.min(lon);
        north = north.max(lat);
        east = east.max(lon);
    }
    Ok((south, west, north, east))
}

#[pyfunction]
fn road_tile_layers<'py>(
    cells: Vec<core::Cell>,
    buildings: bool,
    widths: bool,
    grade: bool,
    water: i64,
    constructor: &Bound<'py, PyAny>,
) -> PyResult<Vec<(Bound<'py, PyAny>, &'static str)>> {
    let plan = core::plan(cells, buildings, widths, grade, water).map_err(PyValueError::new_err)?;
    let mut keys = BTreeMap::new();
    let mut out = Vec::with_capacity(plan.len());
    for (cell, layer) in plan {
        let key = match keys.entry(cell) {
            std::collections::btree_map::Entry::Vacant(entry) => {
                entry.insert(constructor.call1(cell)?)
            }
            std::collections::btree_map::Entry::Occupied(entry) => entry.into_mut(),
        };
        out.push((key.clone(), layer));
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_NEEDS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_tile_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(road_tile_layers, m)?)?;
    Ok(())
}
