//! Temporary array interface for the detailed rock mesh.
pub mod core;
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Triangles<'py> = Bound<'py, PyArray2<i32>>;
type Grid<'py> = (Bound<'py, PyArray1<i64>>, Triangles<'py>);

fn triangles(py: Python<'_>, faces: Vec<[i32; 3]>) -> PyResult<Triangles<'_>> {
    let n = faces.len();
    faces.into_flattened().into_pyarray(py).reshape([n, 3])
}

#[pyfunction]
fn rock_grid<'py>(
    py: Python<'py>,
    height: &Bound<'py, PyAny>,
    keep: PyReadonlyArray2<'py, bool>,
) -> PyResult<Option<Grid<'py>>> {
    let dims = [keep.shape()[0] + 1, keep.shape()[1] + 1];
    let keep = keep.as_slice()?;
    let mesh = if let Ok(a) = height.extract::<PyReadonlyArray2<'_, f32>>() {
        if a.shape() != dims {
            return Err(PyValueError::new_err("inconsistent rock grid dimensions"));
        }
        let h = a.as_slice()?;
        py.detach(|| core::triangulate(h, dims[1], keep))
    } else {
        let a = height.extract::<PyReadonlyArray2<'_, f64>>()?;
        if a.shape() != dims {
            return Err(PyValueError::new_err("inconsistent rock grid dimensions"));
        }
        let h = a.as_slice()?;
        py.detach(|| core::triangulate(h, dims[1], keep))
    }
    .map_err(PyValueError::new_err)?;
    let Some(mesh) = mesh else {
        return Ok(None);
    };
    Ok(Some((
        mesh.vertices.into_pyarray(py),
        triangles(py, mesh.faces)?,
    )))
}

#[pyfunction]
fn rock_visible<'py>(
    py: Python<'py>,
    faces: PyReadonlyArray2<'py, i32>,
    weight: PyReadonlyArray1<'py, f64>,
    lift: PyReadonlyArray1<'py, f64>,
) -> PyResult<Triangles<'py>> {
    if faces.shape()[1] != 3 {
        return Err(PyValueError::new_err("expected triangle rows"));
    }
    let faces = faces.as_slice()?.as_chunks::<3>().0;
    let (weight, lift) = (weight.as_slice()?, lift.as_slice()?);
    let out = py
        .detach(|| core::visible(faces, weight, lift))
        .ok_or_else(|| PyValueError::new_err("invalid face or missing weight or lift"))?;
    triangles(py, out)
}

#[pyfunction]
fn rock_fade<'py>(
    py: Python<'py>,
    ids: PyReadonlyArray1<'py, i64>,
    weight: PyReadonlyArray1<'py, f64>,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (ids, weight) = (ids.as_slice()?, weight.as_slice()?);
    let out = py
        .detach(|| core::fade(ids, weight))
        .ok_or_else(|| PyValueError::new_err("one weight per vertex required"))?;
    out.into_flattened()
        .into_pyarray(py)
        .reshape([ids.len(), 2])
}

#[pyfunction]
fn rock_edge_mask(
    py: Python<'_>,
    uv: PyReadonlyArray2<'_, f32>,
    cells: i32,
    band: i32,
) -> PyResult<u8> {
    if uv.shape()[1] != 2 {
        return Err(PyValueError::new_err("expected UV pairs"));
    }
    let uv = uv.as_slice()?.as_chunks::<2>().0;
    py.detach(|| core::edge_mask(uv, cells, band))
        .ok_or_else(|| PyValueError::new_err("invalid wall grid or band"))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROCK_GRID_ABI", 1)?;
    m.add_function(wrap_pyfunction!(rock_grid, m)?)?;
    m.add_function(wrap_pyfunction!(rock_visible, m)?)?;
    m.add_function(wrap_pyfunction!(rock_fade, m)?)?;
    m.add_function(wrap_pyfunction!(rock_edge_mask, m)?)?;
    Ok(())
}
