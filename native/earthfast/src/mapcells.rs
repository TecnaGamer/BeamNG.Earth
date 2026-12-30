//! The map cells' tile arithmetic for arrays of points (server/mapcells.py cells_of / cell_of): each point's
//! Web-Mercator cell (x, y) at a zoom, with cell_of's exact edge rules (a point on an edge belongs to the cell east /
//! south of it, as CellKey.bounds() puts the edge; 180 E wraps to x = 0), as two integer arrays instead of a list of
//! Python CellKeys: the ground under the decks (roadsys.ground_cut) and the profile squares' regions (_regions_of)
//! grouped their points by cell one Python object a point (20,000 calls, 7.5 s of a 20-geotile profile, 2026-11-26).
//! The same numbers as the Python: tile_xy's formula with the deterministic libm (dnp / dmath), the edge rules' own
//! scalar arithmetic.

mod bindings;
mod coverage;
pub use bindings::register;

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

mod grid;
pub(crate) use grid::{tile_xy, MAX_LAT};
use grid::{cell_xy, exact_col, exact_row};

/// mapcells.cell_of(lat, lon, z) as (x, y): ValueError beyond MAX_LAT. wrap false: the column before it wraps
/// (mapcells.owner's: a point at 180 E has column 2^z there, the last column's).
#[pyfunction]
#[pyo3(signature = (lat, lon, z, wrap=true))]
pub fn mapcells_cell(lat: f64, lon: f64, z: u32, wrap: bool) -> PyResult<(i64, i64)> {
    if z > 30 {
        return Err(PyValueError::new_err("mapcells_cell: zoom beyond 30"));
    }
    if !(-MAX_LAT..=MAX_LAT).contains(&lat) {
        return Err(PyValueError::new_err(format!("latitude {lat} is beyond the Web-Mercator limit {MAX_LAT}")));
    }
    let n = 1i64 << z;
    let (x, y) = tile_xy(lat, lon, n as f64);
    let col = exact_col(x, lon, n);
    Ok((if wrap { col.rem_euclid(n) } else { col }, exact_row(y, lat, n)))
}

/// (x, y) int64 arrays of mapcells.cells_of(lat, lon, z) (lon finite): ValueError for a latitude beyond MAX_LAT (or NaN), as it.
#[pyfunction]
pub fn mapcells_xy<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>, z: u32)
    -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>)> {
    let la = lat.as_slice()?;
    let lo = lon.as_slice()?;
    if la.len() != lo.len() {
        return Err(PyValueError::new_err("mapcells_xy: lat and lon differ in length"));
    }
    if z > 30 {
        return Err(PyValueError::new_err("mapcells_xy: zoom beyond 30"));
    }
    if let Some(&bad) = la.iter().find(|&&v| !(-MAX_LAT..=MAX_LAT).contains(&v)) {
        return Err(PyValueError::new_err(format!("latitude {bad} is beyond the Web-Mercator limit {MAX_LAT}")));
    }
    let (xs, ys): (Vec<i64>, Vec<i64>) = py.detach(|| la.iter().zip(lo).map(|(&a, &b)| cell_xy(a, b, z)).unzip());
    Ok((xs.into_pyarray(py), ys.into_pyarray(py)))
}
