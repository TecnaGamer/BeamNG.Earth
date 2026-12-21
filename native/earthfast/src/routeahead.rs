//! Bridge the existing DEM, map cache and CellKey objects to Rust planning.
//! The caller owns network access, cancellation and progress reporting.
mod core;

use numpy::PyReadonlyArray1;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList, PyTuple},
};

fn zoom_ok(z: u32) -> PyResult<()> {
    if z > 30 {
        return Err(PyValueError::new_err("tile zoom beyond 30"));
    }
    Ok(())
}

#[pyfunction]
fn keys_around(
    lat: f64,
    lon: f64,
    radius_m: f64,
    zoom: u32,
    parent: Option<u32>,
) -> PyResult<Vec<(u32, i64, i64)>> {
    zoom_ok(zoom)?;
    if lat.is_nan() || lon.is_nan() || radius_m.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    if !lon.is_finite() || !radius_m.is_finite() {
        return Err(pyo3::exceptions::PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(core::dem_keys(lat, lon, radius_m, zoom, parent))
}

#[pyfunction]
fn cells_near_points(
    py: Python<'_>,
    lat: PyReadonlyArray1<'_, f64>,
    lon: PyReadonlyArray1<'_, f64>,
    dy: f64,
    dx: f64,
    z: u32,
) -> PyResult<Vec<(u32, i64, i64)>> {
    zoom_ok(z)?;
    let (la, lo) = (lat.as_slice()?, lon.as_slice()?);
    if la.len() != lo.len() {
        return Err(PyValueError::new_err("lat and lon differ in length"));
    }
    Ok(py.detach(|| core::cells(la.iter().copied().zip(lo.iter().copied()), dy, dx, z)))
}

pub fn samples(
    n: usize,
    point: impl Fn(usize) -> (f64, f64),
    max_m: f64,
    step: f64,
) -> Vec<(f64, f64)> {
    core::samples(n, point, max_m, step)
}

#[pyfunction]
#[pyo3(signature=(points,max_m,step_m=250.0))]
fn arc_length_points(points: Vec<[f64; 2]>, max_m: f64, step_m: f64) -> Vec<(f64, f64)> {
    core::samples(
        points.len(),
        |i| (points[i][0], points[i][1]),
        max_m,
        step_m,
    )
}

#[pyfunction]
#[allow(unused_variables)]
fn need<'py>(
    py: Python<'py>,
    dem: &Bound<'py, PyAny>,
    mapdata: &Bound<'py, PyAny>,
    pts: Vec<(f64, f64)>,
    reach_m: f64,
    zoom: u32,
    layers: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyList>)> {
    // Keep the DEM provider's own key identity and ordering. Custom providers
    // can return non-integer keys and may enqueue ground parents separately.
    let keys = PyDict::new(py);
    for &(lat, lon) in &pts {
        for key in dem
            .call_method1("keys_around", (lat, lon, reach_m, zoom))?
            .try_iter()?
        {
            keys.set_item(key?, py.None())?;
        }
    }
    let pairs = PyList::empty(py);
    if !pts.is_empty() && layers.is_truthy()? {
        let module = py.import("mapcells")?;
        let make = module.getattr("CellKey")?;
        let z = module.getattr("ZOOM")?.extract::<u32>()?;
        zoom_ok(z)?;
        let (dy, dx) = core::padding(pts[0].0, reach_m);
        for xyz in core::cells(pts.into_iter(), dy, dx, z) {
            let key = make.call1(xyz)?;
            for layer in layers.try_iter()? {
                pairs.append((&key, layer?))?;
            }
        }
    }
    Ok((keys.keys(), pairs))
}

#[pyfunction]
fn done_count(
    dem: &Bound<'_, PyAny>,
    mapdata: &Bound<'_, PyAny>,
    dem_keys: &Bound<'_, PyAny>,
    cell_layer_pairs: &Bound<'_, PyAny>,
) -> PyResult<usize> {
    let mut count = 0;
    for (store, items) in [(dem, dem_keys), (mapdata, cell_layer_pairs)] {
        for item in items.try_iter()? {
            count += usize::from(
                store
                    .call_method1("has", item?.cast_into::<PyTuple>()?)?
                    .is_truthy()?,
            );
        }
    }
    Ok(count)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let a = PyModule::new(m.py(), "routeahead")?;
    a.add_function(wrap_pyfunction!(arc_length_points, &a)?)?;
    a.add_function(wrap_pyfunction!(need, &a)?)?;
    a.add_function(wrap_pyfunction!(done_count, &a)?)?;
    a.add_function(wrap_pyfunction!(keys_around, &a)?)?;
    a.add_function(wrap_pyfunction!(cells_near_points, &a)?)?;
    m.add_submodule(&a)?;
    m.add("ROUTE_AHEAD_ABI", 1)
}
