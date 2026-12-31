//! NumPy adapter for the native terrain strip calculation.
pub mod core;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

type Writes<'py> = (
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray2<f64>>,
);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn skirt_uvs<'py>(
    py: Python<'py>,
    positions: PyReadonlyArray2<'py, f64>,
    triangles: PyReadonlyArray2<'py, i64>,
    planar: PyReadonlyArray2<'py, f64>,
    photo: PyReadonlyArray2<'py, f64>,
    detail: PyReadonlyArray2<'py, f64>,
    rows: usize,
    clipped: bool,
    depth: f64,
    size: f64,
    repeat: f64,
) -> PyResult<Option<Writes<'py>>> {
    if positions.shape()[1] != 3
        || triangles.shape()[1] != 3
        || [&planar, &photo, &detail].iter().any(|a| a.shape()[1] != 2)
    {
        return Err(PyValueError::new_err(
            "expected three coordinates and indices per face and two components per UV",
        ));
    }
    let mesh = core::Mesh {
        positions: positions.as_slice()?.as_chunks::<3>().0,
        triangles: triangles.as_slice()?.as_chunks::<3>().0,
        planar: planar.as_slice()?.as_chunks::<2>().0,
        photo: photo.as_slice()?.as_chunks::<2>().0,
        detail: detail.as_slice()?.as_chunks::<2>().0,
    };
    let n = mesh.positions.len();
    let w = core::fold(mesh, rows, clipped, depth, size, repeat).map_err(|e| match e {
        core::Error::Vertex(id) => PyIndexError::new_err(format!(
            "index {id} is out of bounds for axis 0 with size {n}"
        )),
        core::Error::Channels => PyValueError::new_err("expected one UV pair per vertex"),
    })?;
    if w.ids.is_empty() {
        return Ok(None);
    }
    let array = |pairs: Vec<[f64; 2]>| {
        Array2::from_shape_vec((pairs.len(), 2), pairs.into_flattened())
            .unwrap()
            .into_pyarray(py)
    };
    Ok(Some((
        w.ids.into_pyarray(py),
        array(w.photo),
        array(w.detail),
    )))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SKIRT_UV_ABI", 1)?;
    m.add_function(wrap_pyfunction!(skirt_uvs, m)?)
}
