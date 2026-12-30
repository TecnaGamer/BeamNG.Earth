//! Synchronous adapter for deckspans. The route query and tracker stay in the host.
use super::bridgelane::{self, Key, Limits, Pose, Route, Step, Tile};
use numpy::{ndarray::ArrayView2, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn columns(a: &ArrayView2<'_, f64>, n: usize) -> PyResult<()> {
    let width = a.ncols();
    if width < n {
        return Err(PyIndexError::new_err(format!(
            "index {width} is out of bounds for axis 1 with size {width}"
        )));
    }
    Ok(())
}

fn route(a: ArrayView2<'_, f64>) -> PyResult<Route> {
    columns(&a, 3)?;
    Ok(Route::new(a.rows().into_iter().map(|r| [r[0], r[1], r[2]])))
}

fn steps(a: ArrayView2<'_, f64>) -> impl Iterator<Item = Step> + '_ {
    (0..a.nrows()).map(move |i| [a[[i, 0]], a[[i, 1]], a[[i, 2]], a[[i, 3]]])
}

#[pyfunction]
fn bridge_on_path(
    segs: PyReadonlyArray2<'_, f64>,
    path: PyReadonlyArray2<'_, f64>,
    metres: f64,
    alignment: f64,
    seconds: f64,
) -> PyResult<bool> {
    let route = route(path.as_array())?;
    if !route.has_legs() {
        return Ok(false);
    }
    let a = segs.as_array();
    if a.nrows() == 0 {
        return Err(PyValueError::new_err(
            "zero-size array to reduction operation minimum which has no identity",
        ));
    }
    columns(&a, 4)?;
    Ok(route.on_path(
        &steps(a).collect::<Vec<_>>(),
        &Limits {
            metres,
            alignment,
            seconds,
            tests: 1,
            slots: 1,
        },
    ))
}

type Row<'py> = (Key, f64, bool, f64, PyReadonlyArray2<'py, f64>);
type Choice = (Option<Key>, Vec<Key>);

#[pyfunction]
fn bridge_lane_pick(
    path: PyReadonlyArray2<'_, f64>,
    rows: Vec<Row<'_>>,
    pose: (f64, f64, f64, f64, f64),
    limits: (f64, f64, f64, usize, usize),
    now: f64,
    inflight: usize,
) -> PyResult<Choice> {
    let (x, y, vx, vy, speed) = pose;
    let (metres, alignment, seconds, tests, slots) = limits;
    let route = route(path.as_array())?;
    let mut tiles = Vec::with_capacity(rows.len());
    for &(key, distance, building, retry_at, ref segs) in &rows {
        let a = segs.as_array();
        columns(&a, 4)?;
        tiles.push(Tile {
            key,
            distance,
            building,
            retry_at,
            steps: steps(a),
        });
    }
    Ok(bridgelane::pick(
        &route,
        Pose {
            x,
            y,
            vx,
            vy,
            speed,
        },
        tiles,
        Limits {
            metres,
            alignment,
            seconds,
            tests,
            slots,
        },
        now,
        inflight,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BRIDGE_LANE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(bridge_on_path, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_lane_pick, m)?)
}
