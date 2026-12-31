//! Temporary array adapter for the shared distant cliff weights.
pub mod core;
use numpy::{
    IntoPyArray, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn invalid(e: core::Error) -> PyErr {
    match e {
        core::Error::Shape => {
            PyValueError::new_err("expected matching cliff vertices and square lattice")
        }
        core::Error::Index { index, axis, size } => PyIndexError::new_err(format!(
            "index {index} is out of bounds for axis {axis} with size {size}"
        )),
    }
}

fn mesh<'a>(
    xy: &'a PyReadonlyArray2<'_, f64>,
    up: &'a PyReadonlyArray1<'_, f64>,
) -> PyResult<core::Mesh<'a>> {
    if xy.shape()[1] != 2 {
        return Err(invalid(core::Error::Shape));
    }
    Ok(core::Mesh {
        planar: xy.as_slice()?.as_chunks::<2>().0,
        up: up.as_slice()?,
    })
}

fn side(shape: &[usize]) -> PyResult<usize> {
    if shape[0] != shape[1] {
        return Err(invalid(core::Error::Shape));
    }
    Ok(shape[0])
}

fn precision((planar, up): (bool, bool)) -> core::Precision {
    core::Precision { planar, up }
}

fn weights(py: Python<'_>, w: Vec<f64>, single: bool) -> Bound<'_, PyAny> {
    if single {
        w.into_iter()
            .map(|v| v as f32)
            .collect::<Vec<_>>()
            .into_pyarray(py)
            .into_any()
    } else {
        w.into_pyarray(py).into_any()
    }
}

#[pyfunction(signature=(xy,up,shape,step,single=(false,false)))]
fn cliff_apron<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    up: PyReadonlyArray1<'py, f64>,
    shape: (usize, usize),
    step: f64,
    single: (bool, bool),
) -> PyResult<(Bound<'py, PyArray2<bool>>, usize, f64)> {
    let mesh = mesh(&xy, &up)?;
    let n = side(&[shape.0, shape.1])?;
    let apron = py
        .detach(|| mesh.apron_typed(n, step, precision(single)))
        .map_err(invalid)?;
    Ok((
        apron.mask.into_pyarray(py).reshape([n, n])?,
        apron.radius,
        apron.sigma,
    ))
}

#[pyfunction(signature=(xy,up,size,field,single=(false,false)))]
fn cliff_wall_weights<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    up: PyReadonlyArray1<'py, f64>,
    size: f64,
    field: PyReadonlyArray2<'py, f32>,
    single: (bool, bool),
) -> PyResult<Bound<'py, PyAny>> {
    let mesh = mesh(&xy, &up)?;
    let n = side(field.shape())?;
    let data = field.as_slice()?;
    let w = py
        .detach(|| mesh.wall_typed(n, size, data, precision(single)))
        .map_err(invalid)?;
    Ok(weights(py, w, single.0 && single.1))
}

#[derive(FromPyObject)]
enum Grid<'py> {
    Single(PyReadonlyArray2<'py, f32>),
    Double(PyReadonlyArray2<'py, f64>),
}

#[pyfunction(signature=(xy,up,step,rise,single=(false,false)))]
fn cliff_ledge_weights<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    up: PyReadonlyArray1<'py, f64>,
    step: f64,
    rise: Grid<'py>,
    single: (bool, bool),
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let mesh = mesh(&xy, &up)?;
    let (m, values) = match &rise {
        Grid::Single(a) => (side(a.shape())?, core::Rises::Single(a.as_slice()?)),
        Grid::Double(a) => (side(a.shape())?, core::Rises::Double(a.as_slice()?)),
    };
    let out = py
        .detach(|| mesh.ledge_typed(m, step, values, precision(single)))
        .map_err(invalid)?;
    Ok(out.map(|v| weights(py, v, single.1 && matches!(rise, Grid::Single(_)))))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CLIFF_WEIGHT_ABI", 2)?;
    m.add_function(wrap_pyfunction!(cliff_apron, m)?)?;
    m.add_function(wrap_pyfunction!(cliff_wall_weights, m)?)?;
    m.add_function(wrap_pyfunction!(cliff_ledge_weights, m)?)
}
