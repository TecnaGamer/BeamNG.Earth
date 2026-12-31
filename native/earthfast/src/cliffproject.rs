//! Temporary array adapter for distant cliff selection.
pub mod core;
use numpy::{
    Element, IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn invalid(e: core::Error) -> PyErr {
    match e {
        core::Error::Shape => {
            PyValueError::new_err("expected matching cliff arrays with contiguous triples")
        }
        core::Error::NegativeSample => {
            PyValueError::new_err("'list' argument must have no negative elements")
        }
        core::Error::Index(i, n) => PyIndexError::new_err(format!(
            "index {i} is out of bounds for axis 0 with size {n}"
        )),
    }
}
fn triples<'a, T: Element>(array: &'a PyReadonlyArray2<'_, T>) -> PyResult<&'a [[T; 3]]> {
    if array.shape()[1] != 3 || !array.is_c_contiguous() {
        return Err(invalid(core::Error::Shape));
    }
    Ok(array.as_slice()?.as_chunks::<3>().0)
}

type Array<'py, T> = Bound<'py, PyArray1<T>>;
type Selection<'py, T> = Option<(Array<'py, i64>, Array<'py, T>)>;

#[pyfunction]
fn cliff_project_kind(
    py: Python<'_>,
    up: PyReadonlyArray1<'_, f64>,
    step: f64,
) -> PyResult<Option<bool>> {
    let up = up.as_slice()?;
    Ok(py.detach(|| core::kind(up, step)))
}
#[derive(FromPyObject)]
enum Weights<'py> {
    Single(PyReadonlyArray1<'py, f32>),
    Double(PyReadonlyArray1<'py, f64>),
}
#[derive(FromPyObject)]
enum MutableWeights<'py> {
    Single(PyReadwriteArray1<'py, f32>),
    Double(PyReadwriteArray1<'py, f64>),
}

#[pyfunction]
fn cliff_project_sample<'py>(
    py: Python<'py>,
    tris: PyReadonlyArray2<'py, i64>,
    weight: Weights<'py>,
) -> PyResult<Selection<'py, i64>> {
    let t = triples(&tris)?;
    let plan = match weight {
        Weights::Single(a) => {
            let w = a.as_slice()?;
            py.detach(|| core::sample(t, w))
        }
        Weights::Double(a) => {
            let w = a.as_slice()?;
            py.detach(|| core::sample(t, w))
        }
    }
    .map_err(invalid)?;
    Ok(plan.map(|p| (p.faces.into_pyarray(py), p.vertices.into_pyarray(py))))
}
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn cliff_project_labels<'py>(
    py: Python<'py>,
    points: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>,
    faces: PyReadonlyArray1<'py, i64>,
    vertices: PyReadonlyArray1<'py, i64>,
    up: PyReadonlyArray1<'py, f64>,
    weight: MutableWeights<'py>,
    cover: PyReadonlyArray1<'py, f64>,
    broad: bool,
    allowed: [f64; 4],
) -> PyResult<Option<Array<'py, i8>>> {
    let mesh = core::Projection {
        points: triples(&points)?,
        tris: triples(&tris)?,
        faces: faces.as_slice()?,
        vertices: vertices.as_slice()?,
        up: up.as_slice()?,
    };
    let codes = cover.as_slice()?;
    let labels = match weight {
        MutableWeights::Single(mut a) => {
            let w = a.as_slice_mut()?;
            py.detach(|| mesh.labels(w, codes, broad, &allowed))
        }
        MutableWeights::Double(mut a) => {
            let w = a.as_slice_mut()?;
            py.detach(|| mesh.labels(w, codes, broad, &allowed))
        }
    }
    .map_err(invalid)?;
    Ok(labels.map(|a| a.into_pyarray(py)))
}
#[pyfunction]
fn cliff_project_split<'py>(
    py: Python<'py>,
    tris: PyReadonlyArray2<'py, i64>,
    labels: PyReadonlyArray1<'py, i8>,
    weight: MutableWeights<'py>,
    edges: PyReadonlyArray1<'py, i64>,
) -> PyResult<Selection<'py, bool>> {
    let t = triples(&tris)?;
    let labels = labels.as_slice()?;
    let edges = edges.as_slice()?;
    let split = match weight {
        MutableWeights::Single(mut a) => {
            let w = a.as_slice_mut()?;
            py.detach(|| core::split(t, labels, w, edges))
        }
        MutableWeights::Double(mut a) => {
            let w = a.as_slice_mut()?;
            py.detach(|| core::split(t, labels, w, edges))
        }
    }
    .map_err(invalid)?;
    Ok(split.map(|s| (s.faces.into_pyarray(py), s.ground.into_pyarray(py))))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CLIFF_PROJECT_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cliff_project_kind, m)?)?;
    m.add_function(wrap_pyfunction!(cliff_project_sample, m)?)?;
    m.add_function(wrap_pyfunction!(cliff_project_labels, m)?)?;
    m.add_function(wrap_pyfunction!(cliff_project_split, m)?)
}
