//! Borrow the final attribute arrays for one draw, including split collision meshes.
mod core;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

type Encoded<'py> = (
    Bound<'py, PyBytes>,
    Bound<'py, PyArray1<f32>>,
    Bound<'py, PyArray1<f32>>,
    usize,
    Option<(usize, usize)>,
);

#[pyfunction]
#[pyo3(signature=(vertices,normals,uv,tangents,indices,materials,nmat,limit,uv2=None,colors=None))]
fn cdae_mesh_body<'py>(
    py: Python<'py>,
    vertices: PyReadonlyArray2<'py, f32>,
    normals: PyReadonlyArray2<'py, f32>,
    uv: PyReadonlyArray2<'py, f32>,
    tangents: PyReadonlyArray2<'py, f32>,
    indices: PyReadonlyArray2<'py, i64>,
    materials: PyReadonlyArray1<'py, i64>,
    nmat: usize,
    limit: usize,
    uv2: Option<PyReadonlyArray2<'py, f32>>,
    colors: Option<PyReadonlyArray2<'py, u8>>,
) -> PyResult<Encoded<'py>> {
    let n = vertices.shape()[0];
    let nt = materials.shape()[0];
    if vertices.shape() != [n, 3]
        || normals.shape() != [n, 3]
        || uv.shape() != [n, 2]
        || tangents.shape() != [n, 4]
        || indices.shape() != [nt, 3]
        || uv2.as_ref().is_some_and(|a| a.shape() != [n, 2])
        || colors.as_ref().is_some_and(|a| a.shape() != [n, 4])
    {
        return Err(PyValueError::new_err("inconsistent mesh vector shapes"));
    }
    if !vertices.is_c_contiguous()
        || !normals.is_c_contiguous()
        || !uv.is_c_contiguous()
        || !tangents.is_c_contiguous()
        || !indices.is_c_contiguous()
        || uv2.as_ref().is_some_and(|a| !a.is_c_contiguous())
        || colors.as_ref().is_some_and(|a| !a.is_c_contiguous())
    {
        return Err(PyValueError::new_err("expected row-major mesh vectors"));
    }
    let m = core::Mesh {
        vertices: vertices.as_slice()?,
        normals: normals.as_slice()?,
        uv: uv.as_slice()?,
        tangents: tangents.as_slice()?,
        indices: indices.as_slice()?,
        materials: materials.as_slice()?,
        uv2: uv2.as_ref().map(|a| a.as_slice()).transpose()?,
        colors: colors.as_ref().map(|a| a.as_slice()).transpose()?,
    };
    let b = py
        .detach(|| core::encode(m, nmat, limit))
        .map_err(PyValueError::new_err)?;
    Ok((
        PyBytes::new(py, &b.bytes),
        b.low.to_vec().into_pyarray(py),
        b.high.to_vec().into_pyarray(py),
        nt,
        b.uv2_span,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CDAE_BODY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cdae_mesh_body, m)?)
}
