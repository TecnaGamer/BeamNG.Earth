//! Translate roads' decoded lon/lat rings into owned columns before Python can
//! run any range iterator. Keep the kind objects and fallback list by identity.
mod core;

use super::{latitude_cosine, Ring};
use crate::dm::Dm;
use core::{Mapping, Metric, NoSegments, Range};
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyList;

impl From<NoSegments> for PyErr {
    fn from(_: NoSegments) -> Self {
        PyValueError::new_err("attempt to get argmin of an empty sequence")
    }
}

fn metric(a: &Bound<'_, PyAny>) -> PyResult<Metric> {
    let single = a.cast::<PyArray2<f32>>().is_ok();
    let array: PyReadonlyArray2<'_, f64> = if a.cast::<PyArray2<f64>>().is_ok() {
        a.extract()?
    } else {
        a.call_method1("astype", ("float64",))?.extract()?
    };
    if array.shape()[1] < 2 {
        return Err(PyIndexError::new_err(format!(
            "index 1 is out of bounds for axis 1 with size {}",
            array.shape()[1]
        )));
    }
    let ring = Ring::of(&array)?;
    let (mut lon, mut lat) = (Vec::new(), Vec::new());
    ring.col(0, &mut lon);
    ring.col(1, &mut lat);
    let c = if single {
        // NumPy's mean accumulates float32 in float32, unlike decoded cells.
        let mean: f64 = a
            .get_item((a.py().Ellipsis(), 1))?
            .call_method0("mean")?
            .extract()?;
        mean.to_radians().dcos()
    } else {
        latitude_cosine(&lat, ring.lat_buffered())
    };
    Ok(Metric::new(lon, lat, c, single))
}

/// One projection per road, shared across all bridge or tunnel endpoints.
#[pyclass(frozen, module = "earthfast")]
struct RoadMetric(Metric);

#[pymethods]
impl RoadMetric {
    #[getter]
    fn length(&self) -> PyResult<f64> {
        self.0
            .length()
            .map_err(|_| PyIndexError::new_err("index -1 is out of bounds for axis 0 with size 0"))
    }

    fn point<'py>(&self, py: Python<'py>, f: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let point = self
            .0
            .point(f)
            .map_err(|_| PyValueError::new_err("fp and xp are not of the same length."))?;
        Ok(point.to_vec().into_pyarray(py))
    }
}

#[pyfunction]
fn road_ring_metric(ring: &Bound<'_, PyAny>) -> PyResult<RoadMetric> {
    metric(ring).map(RoadMetric)
}

#[pyfunction]
fn road_ring_point<'py>(
    py: Python<'py>,
    ring: &Bound<'py, PyAny>,
    f: f64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    road_ring_metric(ring)?.point(py, f)
}

#[pyfunction]
fn road_ring_project(ring: &Bound<'_, PyAny>, pt: &Bound<'_, PyAny>) -> PyResult<(f64, f64)> {
    Ok(metric(ring)?.project([pt.get_item(0)?.extract()?, pt.get_item(1)?.extract()?])?)
}

// Identical copies are common. Compare all columns directly, without
// allocating the boolean mask used by NumPy's array_equal.
fn same(home: &Bound<'_, PyAny>, mine: &Bound<'_, PyAny>) -> PyResult<bool> {
    if let (Ok(h), Ok(m)) = (home.cast::<PyArray2<f64>>(), mine.cast::<PyArray2<f64>>()) {
        if h.shape() != m.shape() {
            return Ok(false);
        }
        if h.shape()[1] >= 2 {
            let a = home.extract::<PyReadonlyArray2<'_, f64>>()?;
            let b = mine.extract::<PyReadonlyArray2<'_, f64>>()?;
            let (a_ring, b_ring) = (Ring::of(&a)?, Ring::of(&b)?);
            return Ok(
                (0..a_ring.k).all(|i| (0..a_ring.d).all(|j| a_ring.at(i, j) == b_ring.at(i, j)))
            );
        }
    }
    Ok(home.getattr("shape")?.eq(mine.getattr("shape")?)?
        && home
            .py()
            .import("numpy")?
            .call_method1("array_equal", (home, mine))?
            .is_truthy()?)
}

#[pyfunction]
fn road_map_ranges<'py>(
    py: Python<'py>,
    home: &Bound<'py, PyAny>,
    mine: &Bound<'py, PyAny>,
    rngs: &Bound<'py, PyAny>,
    tol: f64,
) -> PyResult<Bound<'py, PyAny>> {
    if !rngs.is_truthy()? || home.is_none() || mine.is_none() || same(home, mine)? {
        return Ok(rngs.clone());
    }
    let home = metric(home)?;
    if mine.len()? == 0 {
        return Err(PyIndexError::new_err(
            "index 0 is out of bounds for axis 0 with size 0",
        ));
    }
    let mine = metric(mine)?;
    let Some(mapping) = Mapping::new(&home, &mine, tol)? else {
        return Ok(rngs.clone());
    };
    let out = PyList::empty(py);
    for row in rngs.try_iter()? {
        let mut fields = row?.try_iter()?;
        let mut next = |n| {
            fields.next().transpose()?.ok_or_else(|| {
                PyValueError::new_err(format!("not enough values to unpack (expected 3, got {n})"))
            })
        };
        let (a, b, kind) = (next(0)?, next(1)?, next(2)?);
        if fields.next().transpose()?.is_some() {
            return Err(PyValueError::new_err(
                "too many values to unpack (expected 3)",
            ));
        }
        match mapping.remap(a.extract()?, b.extract()?)? {
            Range::Drop => (),
            Range::Keep(a, b) => out.append((a, b, kind))?,
            Range::Original => return Ok(rngs.clone()),
        }
    }
    Ok(out.into_any())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_MAP_RANGES_ABI", 2)?;
    m.add_function(wrap_pyfunction!(road_ring_metric, m)?)?;
    m.add_function(wrap_pyfunction!(road_ring_point, m)?)?;
    m.add_function(wrap_pyfunction!(road_ring_project, m)?)?;
    m.add_function(wrap_pyfunction!(road_map_ranges, m)?)
}
