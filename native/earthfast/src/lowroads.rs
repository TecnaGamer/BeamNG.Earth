//! Bulk road projection and lazy land/sea callbacks for seatiles.py.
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

fn probe<'py, T: numpy::Element + Copy + for<'a> FromPyObject<'a, 'py> + 'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    provider: &Bound<'py, PyAny>,
    pts: &[Point],
    shift: Option<Point>,
    broadcast: bool,
) -> PyResult<Vec<T>> {
    let axis = |i: usize| {
        pts.iter()
            .map(|p| match shift {
                Some(d) => p[i] + d[i],
                None => p[i],
            })
            .collect::<Vec<_>>()
            .into_pyarray(py)
    };
    let ll = frame.call_method1(
        "enu_to_geodetic",
        (axis(0), axis(1), vec![0.; pts.len()].into_pyarray(py)),
    )?;
    // Custom frames can return column vectors or float32. Normalize them
    // before handing them to a provider, as in the public Python API.
    let coordinate = |i: usize| -> PyResult<_> {
        let obj = ll.get_item(i)?;
        if obj.extract::<PyReadonlyArray1<f64>>().is_ok() {
            Ok(obj)
        } else {
            Ok(values::<f64>(&obj, pts.len())?.into_pyarray(py).into_any())
        }
    };
    let (lat, lon) = (coordinate(0)?, coordinate(1)?);
    let result = provider.call1((lat, lon))?;
    if broadcast {
        let z = result.extract::<PyArrayLikeDyn<'_, T, AllowTypeChange>>()?;
        if z.len() == 1 {
            return Ok(z.as_array().iter().copied().collect());
        }
    }
    values(&result, pts.len())
}

/// The per-cell raw DEM is cached only when complete. Missing terrain
/// remains eligible for a retry on the next plan.
#[pyfunction]
fn low_road_raw<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    pts: PyReadonlyArray2<'py, f64>,
    provider: &Bound<'py, PyAny>,
    require_finite: bool,
) -> PyResult<Option<Bound<'py, PyArray1<f64>>>> {
    if pts.shape()[1] != 2 || !pts.is_c_contiguous() {
        return Err(invalid());
    }
    let (points, _) = pts.as_slice()?.as_chunks::<2>();
    let z = probe::<f64>(py, frame, provider, points, None, !require_finite)?;
    Ok((!require_finite || z.iter().all(|v| v.is_finite())).then(|| z.into_pyarray(py)))
}

#[pyfunction]
fn low_road_filter<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    cells: Vec<Cell<'py>>,
    player: Point,
    config: (f64, f64, f64, f64),
    ground_at: &Bound<'py, PyAny>,
    sea_at: &Bound<'py, PyAny>,
) -> PyResult<Array<'py>> {
    let (radius, max_raw, max_grade, shore) = config;
    let filter = Filter {
        player,
        radius,
        max_raw,
        max_grade,
        shore,
    };
    let chunks = cells
        .iter()
        .map(|(pts, raw)| {
            if pts.shape()[1] != 2 || !pts.is_c_contiguous() {
                return Err(invalid());
            }
            let heights = raw.as_ref().map(|r| r.as_slice()).transpose()?;
            Ok((pts.as_slice()?, heights))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let mut points = py
        .detach(|| {
            let mut out = Vec::new();
            for &(pts, raw) in &chunks {
                filter.append(&mut out, pts, raw, libm::hypot)?;
            }
            Some(out)
        })
        .ok_or_else(invalid)?;
    filter.probe(
        &mut points,
        |p| probe(py, frame, ground_at, p, None, false),
        |p, d| probe(py, frame, sea_at, p, Some(d), false),
    )?;
    array(py, points)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LOW_ROADS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(low_road_samples, m)?)?;
    m.add_function(wrap_pyfunction!(low_road_raw, m)?)?;
    m.add_function(wrap_pyfunction!(low_road_filter, m)?)
}
