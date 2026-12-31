//! Bulk road projection and the shortlist of nearby low points for seatiles.py,
//! which asks the ground and the sea there: both can wait for a download.
mod core;
use self::core::{Filter, Point};
use numpy::{
    ndarray::Array2, AllowTypeChange, IntoPyArray, PyArray1, PyArray2, PyArrayLikeDyn,
    PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Cell<'py> = (
    PyReadonlyArray2<'py, f64>,
    Option<PyReadonlyArray1<'py, f64>>,
    Option<PyReadonlyArray1<'py, bool>>,
);
type Array<'py> = Bound<'py, PyArray2<f64>>;

fn invalid() -> PyErr {
    PyValueError::new_err("invalid road point shape, step or probe count")
}

fn array(py: Python<'_>, points: Vec<Point>) -> PyResult<Array<'_>> {
    Ok(
        Array2::from_shape_vec((points.len(), 2), points.into_flattened())
            .map_err(|_| invalid())?
            .into_pyarray(py),
    )
}

fn values<'py, T: numpy::Element + Copy + for<'a> FromPyObject<'a, 'py> + 'py>(
    obj: &Bound<'py, PyAny>,
    count: usize,
) -> PyResult<Vec<T>> {
    let a = obj.extract::<PyArrayLikeDyn<'_, T, AllowTypeChange>>()?;
    let v = a.as_array();
    if v.len() != count {
        return Err(invalid());
    }
    Ok(v.iter().copied().collect())
}

#[pyfunction]
fn low_road_samples<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    lines: &Bound<'py, PyAny>,
    step: f64,
) -> PyResult<Array<'py>> {
    let mut lengths = Vec::new();
    let mut columns = None;
    let (mut lat, mut lon) = (Vec::new(), Vec::new());
    for line in lines.try_iter()? {
        let line = line?;
        let coords = line.extract::<PyArrayLikeDyn<'_, f64, AllowTypeChange>>()?;
        let shape = coords.shape();
        if shape.len() != 2 || shape[0] < 2 {
            continue;
        }
        if shape[1] < 2 || columns.is_some_and(|n| n != shape[1]) {
            return Err(invalid());
        }
        columns = Some(shape[1]);
        lengths.push(shape[0]);
        let a = coords.as_array();
        lon.extend(a.index_axis(numpy::ndarray::Axis(1), 0).iter().copied());
        lat.extend(a.index_axis(numpy::ndarray::Axis(1), 1).iter().copied());
    }
    let count = lat.len();
    if count == 0 {
        return array(py, Vec::new());
    }
    let enu = frame.call_method1(
        "geodetic_to_enu",
        (
            lat.into_pyarray(py),
            lon.into_pyarray(py),
            vec![0.; count].into_pyarray(py),
        ),
    )?;
    let east = values::<f64>(&enu.get_item(0)?, count)?;
    let north = values::<f64>(&enu.get_item(1)?, count)?;
    let points = py
        .detach(|| {
            core::sample(
                &east,
                &north,
                &lengths,
                step,
                libm::hypot,
                crate::dm::interp,
            )
        })
        .ok_or_else(invalid)?;
    array(py, points)
}

/// The points of the cells within the radius and under max_raw (a tunnel's under
/// max_tunnel), in their order, and which of them are taken as a tunnel's.
#[pyfunction]
fn low_road_shortlist<'py>(
    py: Python<'py>,
    cells: Vec<Cell<'py>>,
    player: Point,
    config: (f64, f64, f64),
) -> PyResult<(Array<'py>, Bound<'py, PyArray1<bool>>)> {
    let (radius, max_raw, max_tunnel) = config;
    let filter = Filter {
        player,
        radius,
        max_raw,
        max_tunnel,
    };
    let chunks = cells
        .iter()
        .map(|(pts, raw, tunnel)| {
            if pts.shape()[1] != 2 || !pts.is_c_contiguous() {
                return Err(invalid());
            }
            let heights = raw.as_ref().map(|r| r.as_slice()).transpose()?;
            Ok((
                pts.as_slice()?,
                heights,
                tunnel.as_ref().map(|v| v.as_slice()).transpose()?,
            ))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let (points, under) = py
        .detach(|| {
            let mut out = Vec::new();
            let mut under = Vec::new();
            for &(pts, raw, tunnel) in &chunks {
                filter.append(&mut out, &mut under, pts, raw, tunnel, libm::hypot)?;
            }
            Some((out, under))
        })
        .ok_or_else(invalid)?;
    Ok((array(py, points)?, under.into_pyarray(py)))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LOW_ROADS_ABI", 3)?;
    m.add_function(wrap_pyfunction!(low_road_samples, m)?)?;
    m.add_function(wrap_pyfunction!(low_road_shortlist, m)?)
}
