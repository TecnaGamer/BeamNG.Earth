//! Temporary NumPy boundary for the native launcher's traffic geometry.
use earth_launcher::ambient;
use numpy::{
    Element, IntoPyArray, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyTuple};

fn rows<'a, const N: usize>(a: &'a PyReadonlyArray2<'_, f64>) -> PyResult<&'a [[f64; N]]> {
    if !a.is_c_contiguous() || a.shape()[1] != N {
        return Err(PyValueError::new_err("invalid stock mesh layout"));
    }
    Ok(a.as_slice()?.as_chunks::<N>().0)
}

fn matrix<T: Element, const N: usize>(
    py: Python<'_>,
    data: Vec<[T; N]>,
) -> PyResult<Bound<'_, PyArray2<T>>> {
    let n = data.len();
    data.into_flattened().into_pyarray(py).reshape([n, N])
}

#[pyfunction]
fn ambient_simplify<'py>(
    py: Python<'py>,
    xyz: PyReadonlyArray2<'py, f64>,
    single: bool,
    cell: Option<f64>,
) -> PyResult<Bound<'py, PyTuple>> {
    let x = rows::<3>(&xyz)?;
    let Some(c) = cell else {
        return PyTuple::new(
            py,
            [
                py.None().into_bound(py),
                vec![true; x.len() / 3].into_pyarray(py).into_any(),
            ],
        );
    };
    let r = py
        .detach(|| ambient::simplify(x, c, single))
        .map_err(PyValueError::new_err)?;
    PyTuple::new(
        py,
        [
            matrix(py, r.points)?.into_any(),
            r.keep.into_pyarray(py).into_any(),
        ],
    )
}

#[pyfunction]
fn ambient_detail<'py>(
    py: Python<'py>,
    xyz: PyReadonlyArray2<'py, f64>,
    normals: PyReadonlyArray2<'py, f64>,
    uv: PyReadonlyArray2<'py, f64>,
    materials: PyReadonlyArray1<'py, i32>,
    single: bool,
    cell: Option<f64>,
) -> PyResult<Bound<'py, PyTuple>> {
    let (x, n, u, m) = (
        rows(&xyz)?,
        rows(&normals)?,
        rows(&uv)?,
        materials.as_slice()?,
    );
    let d = py
        .detach(|| ambient::detail(x, n, u, m, cell, single))
        .map_err(PyValueError::new_err)?;
    PyTuple::new(
        py,
        [
            matrix(py, d.corners)?.into_any(),
            matrix(py, d.triangles)?.into_any(),
            d.materials.into_pyarray(py).into_any(),
        ],
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("AMBIENT_MESH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(ambient_simplify, m)?)?;
    m.add_function(wrap_pyfunction!(ambient_detail, m)?)?;
    Ok(())
}
