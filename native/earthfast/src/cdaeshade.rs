//! Borrow source channels and return the engine-ordered draw arrays.
pub(crate) mod core;
use numpy::{
    ndarray::Array2, Element, IntoPyArray, PyArray2, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type F32<'py> = Bound<'py, PyArray2<f32>>;
type Draw<'py> = (
    F32<'py>,
    F32<'py>,
    F32<'py>,
    Option<F32<'py>>,
    F32<'py>,
    Option<Bound<'py, PyArray2<u8>>>,
    Bound<'py, PyArray2<i64>>,
);

fn array<T: Element>(py: Python<'_>, a: Vec<T>, width: usize) -> Bound<'_, PyArray2<T>> {
    Array2::from_shape_vec((a.len() / width, width), a)
        .unwrap()
        .into_pyarray(py)
}

fn rows<'a, T: Element>(a: &'a PyReadonlyArray2<'_, T>, width: usize) -> PyResult<&'a [T]> {
    if a.shape()[1] != width || !a.is_c_contiguous() {
        return Err(PyValueError::new_err("invalid mesh channel layout"));
    }
    Ok(a.as_slice()?)
}

#[pyfunction]
#[pyo3(signature=(positions,tris,normals=None,uv=None,uv2=None,tangent_uv=None,colors=None))]
fn cdae_shade<'py>(
    py: Python<'py>,
    positions: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>,
    normals: Option<PyReadonlyArray2<'py, f64>>,
    uv: Option<PyReadonlyArray2<'py, f64>>,
    uv2: Option<PyReadonlyArray2<'py, f64>>,
    tangent_uv: Option<PyReadonlyArray2<'py, f64>>,
    colors: Option<PyReadonlyArray2<'py, u8>>,
) -> PyResult<Draw<'py>> {
    let input = core::Source {
        positions: rows(&positions, 3)?,
        tris: rows(&tris, 3)?,
        normals: normals.as_ref().map(|a| rows(a, 3)).transpose()?,
        uv: uv.as_ref().map(|a| rows(a, 2)).transpose()?,
        uv2: uv2.as_ref().map(|a| rows(a, 2)).transpose()?,
        tangent_uv: tangent_uv.as_ref().map(|a| rows(a, 2)).transpose()?,
        colors: colors.as_ref().map(|a| rows(a, 4)).transpose()?,
    };
    let draw = py
        .detach(|| core::shade(input))
        .map_err(PyValueError::new_err)?;
    Ok((
        array(py, draw.positions, 3),
        array(py, draw.normals, 3),
        array(py, draw.uv, 2),
        draw.uv2.map(|v| array(py, v, 2)),
        array(py, draw.tangents, 4),
        draw.colors.map(|v| array(py, v, 4)),
        array(py, draw.indices, 3),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CDAE_SHADE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cdae_shade, m)?)
}
