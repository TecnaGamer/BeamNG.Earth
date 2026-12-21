//! NumPy boundary for mapgeom.drop_huge and mapgeom.take.
mod core;
use self::core::Layout;
use crate::dm::Dm;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;

#[pyfunction]
fn building_spans(
    polygon: PyReadonlyArray1<'_, bool>,
    parts: PyReadonlyArray1<'_, i64>,
    rings: PyReadonlyArray1<'_, i64>,
    coords: PyReadonlyArray1<'_, i64>,
    ll: PyReadonlyArray2<'_, f64>,
    max_m2: f64,
) -> PyResult<Vec<(usize, usize)>> {
    if ll.shape()[1] != 2 || !ll.is_c_contiguous() {
        return Err(PyValueError::new_err(
            "expected contiguous longitude and latitude pairs",
        ));
    }
    let poly = polygon.as_slice()?;
    let layout = Layout::new(
        poly.len(),
        parts.as_slice()?,
        rings.as_slice()?,
        coords.as_slice()?,
        ll.shape()[0],
    )
    .map_err(PyValueError::new_err)?;
    layout
        .huge(
            poly,
            ll.as_slice()?,
            max_m2,
            Dm::dcos,
            crate::devctx::pairwise,
        )
        .map_err(PyValueError::new_err)
}

type Indices<'py> = Bound<'py, PyArray1<i64>>;
type Pairs<'py> = Bound<'py, PyArray2<f64>>;

/// Copy runs into the final NumPy buffers directly. A nonstandard EN
/// matrix keeps its exact dtype and shape via NumPy's row selection.
#[pyfunction]
fn feature_take<'py>(
    py: Python<'py>,
    keep: PyReadonlyArray1<'py, bool>,
    parts: PyReadonlyArray1<'py, i64>,
    rings: PyReadonlyArray1<'py, i64>,
    coords: PyReadonlyArray1<'py, i64>,
    ll: PyReadonlyArray2<'py, f64>,
    rules: bool,
    en: Option<&Bound<'py, PyAny>>,
) -> PyResult<(
    Indices<'py>,
    Indices<'py>,
    Indices<'py>,
    Indices<'py>,
    Pairs<'py>,
    Option<Bound<'py, PyAny>>,
    Indices<'py>,
)> {
    if ll.shape()[1] != 2 || !ll.is_c_contiguous() {
        return Err(PyValueError::new_err(
            "expected contiguous longitude and latitude pairs",
        ));
    }
    let keep = keep.as_slice()?;
    let layout = Layout::new(
        keep.len(),
        parts.as_slice()?,
        rings.as_slice()?,
        coords.as_slice()?,
        ll.shape()[0],
    )
    .map_err(PyValueError::new_err)?;
    let s = layout.take(keep, rules);
    let pairs = |data: &[f64]| {
        Array2::from_shape_vec((s.points, 2), s.pairs(data))
            .map(|a| a.into_pyarray(py))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    };
    let lonlat = pairs(ll.as_slice()?)?;
    let local = match en {
        None => None,
        Some(a) => {
            let matrix = a.extract::<PyReadonlyArray2<f64>>().ok();
            let data = matrix
                .as_ref()
                .filter(|m| m.shape() == ll.shape() && m.is_c_contiguous())
                .and_then(|m| m.as_slice().ok());
            Some(if let Some(values) = data {
                pairs(values)?.into_any()
            } else {
                let mut indices = Vec::with_capacity(s.points);
                for r in &s.runs {
                    indices.extend(r.start as i64..r.end as i64);
                }
                a.get_item(indices.into_pyarray(py))?
            })
        }
    };
    Ok((
        s.rows.into_pyarray(py),
        s.parts.into_pyarray(py),
        s.rings.into_pyarray(py),
        s.coords.into_pyarray(py),
        lonlat,
        local,
        s.index.into_pyarray(py),
    ))
}

#[pyfunction]
fn feature_rules<'py>(
    py: Python<'py>,
    index: PyReadonlyArray1<'py, i64>,
    features: PyReadonlyArray1<'py, i64>,
) -> PyResult<(Bound<'py, PyArray1<i32>>, Bound<'py, PyArray1<bool>>)> {
    let index = index.as_slice()?;
    let (rows, mask) = core::remap(index, features.as_slice()?).map_err(|i| {
        PyIndexError::new_err(format!(
            "index {i} is out of bounds for axis 0 with size {}",
            index.len()
        ))
    })?;
    Ok((rows.into_pyarray(py), mask.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BUILDING_FILTER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(building_spans, m)?)?;
    m.add_function(wrap_pyfunction!(feature_take, m)?)?;
    m.add_function(wrap_pyfunction!(feature_rules, m)?)
}
