//! Transitional array adapter for the terrain and cutbank mesh builders.
pub mod core;
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn error(e: core::Error) -> PyErr {
    match e {
        core::Error::Empty => {
            PyIndexError::new_err("index -1 is out of bounds for axis 0 with size 0")
        }
        core::Error::Negative => {
            PyValueError::new_err("'list' argument must have no negative elements")
        }
        core::Error::TooLarge => PyValueError::new_err("too many mesh corners for int32 indices"),
        core::Error::Dimensions => {
            PyValueError::new_err("inconsistent rock vertex or triangle data")
        }
    }
}

fn triples<'a, T: numpy::Element>(a: &'a PyReadonlyArray2<'_, T>) -> PyResult<&'a [[T; 3]]> {
    if !a.is_c_contiguous() || a.shape()[1] != 3 {
        return Err(error(core::Error::Dimensions));
    }
    Ok(a.as_slice()?.as_chunks::<3>().0)
}

type Ids<'py> = Bound<'py, PyArray1<i64>>;
type Inverse<'py> = Bound<'py, PyArray1<i32>>;
type Layout<'py> = (
    Ids<'py>,
    Bound<'py, PyArray2<i32>>,
    Bound<'py, PyArray2<f64>>,
);

#[pyfunction]
fn rock_compact<'py>(
    py: Python<'py>,
    ids: PyReadonlyArray1<'py, i64>,
) -> PyResult<(Ids<'py>, Inverse<'py>)> {
    let result = core::compact(ids.as_slice()?).map_err(error)?;
    Ok((
        result.used.into_pyarray(py),
        result.indices.into_pyarray(py),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (tris, axes, normals, lat, lon, height, offset, repeat, height_is_f32=false))]
fn rock_chart<'py>(
    py: Python<'py>,
    tris: PyReadonlyArray2<'py, i64>,
    axes: PyReadonlyArray1<'py, bool>,
    normals: &Bound<'py, PyAny>,
    lat: PyReadonlyArray1<'py, f64>,
    lon: PyReadonlyArray1<'py, f64>,
    height: PyReadonlyArray1<'py, f64>,
    offset: PyReadonlyArray2<'py, f64>,
    repeat: f64,
    height_is_f32: bool,
) -> PyResult<Layout<'py>> {
    let surface = core::Surface {
        lat: lat.as_slice()?,
        lon: lon.as_slice()?,
        height: height.as_slice()?,
        offset: triples(&offset)?,
        repeat,
        height_is_f32,
    };
    let tris = triples(&tris)?;
    let axes = axes.as_slice()?;
    let out = if let Ok(a) = normals.extract::<PyReadonlyArray2<'_, f32>>() {
        surface.chart(tris, axes, triples(&a)?)
    } else {
        let a = normals.extract::<PyReadonlyArray2<'_, f64>>()?;
        surface.chart(tris, axes, triples(&a)?)
    }
    .map_err(error)?;
    let n = out.vertices.len();
    Ok((
        out.vertices.into_pyarray(py),
        out.faces.into_pyarray(py).reshape([tris.len(), 3])?,
        out.uv.into_flattened().into_pyarray(py).reshape([n, 2])?,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROCK_UV_ABI", 2)?;
    m.add_function(wrap_pyfunction!(rock_compact, m)?)?;
    m.add_function(wrap_pyfunction!(rock_chart, m)?)?;
    Ok(())
}
