//! Temporary array boundary for the launcher's indexed model decoder.
use earth_launcher::collada::{channels, Error, Faces, Source};
use numpy::{
    IntoPyArray, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
    types::PyInt,
};

fn error(e: Error) -> PyErr {
    match e {
        Error::Triangles => PyValueError::new_err("invalid triangle count"),
        Error::Polygons => PyValueError::new_err("invalid polygon counts"),
        Error::Layout => PyValueError::new_err("invalid face array layout"),
        Error::Index { value, axis, size } => PyIndexError::new_err(format!(
            "index {value} is out of bounds for axis {axis} with size {size}"
        )),
    }
}

#[pyclass(frozen, module = "earthfast")]
struct TrafficFaces(Faces);

#[pymethods]
impl TrafficFaces {
    #[pyo3(signature=(idx,width,source=None))]
    fn gather<'py>(
        &self,
        py: Python<'py>,
        idx: PyReadonlyArray2<'py, i32>,
        width: usize,
        source: Option<(i64, PyReadonlyArray2<'py, f64>)>,
    ) -> PyResult<Bound<'py, PyArray2<f64>>> {
        if !idx.is_c_contiguous() {
            return Err(error(Error::Layout));
        }
        let stride = idx.shape()[1];
        let table = idx.as_slice()?;
        let src = if let Some((offset, a)) = &source {
            if !a.is_c_contiguous() {
                return Err(error(Error::Layout));
            }
            Some(Source {
                offset: *offset,
                values: a.as_slice()?,
                stride: a.shape()[1],
            })
        } else {
            None
        };
        let (out, cols) = py
            .detach(|| self.0.gather(table, stride, width, src))
            .map_err(error)?;
        let rows = out.len() / cols;
        out.into_pyarray(py).reshape([rows, cols])
    }
}

#[pyfunction]
fn traffic_faces(
    count: &Bound<'_, PyInt>,
    rows: usize,
    fields: Vec<(Option<String>, bool)>,
    sizes: Option<PyReadonlyArray1<'_, i64>>,
) -> PyResult<(TrafficFaces, [Option<usize>; 3])> {
    let sizes = sizes.as_ref().map(|a| a.as_slice()).transpose()?;
    let n = count.extract::<usize>().map_err(|_| {
        error(if sizes.is_some() {
            Error::Polygons
        } else {
            Error::Triangles
        })
    })?;
    let faces = Faces::new(n, rows, sizes).map_err(error)?;
    Ok((TrafficFaces(faces), channels(&fields)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TRAFFIC_DAE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(traffic_faces, m)?)
}
