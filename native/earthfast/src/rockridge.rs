//! Temporary NumPy boundary for wall shading and ridge clearance.
pub mod core;
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type Fields<'py, T> = (Bound<'py, PyArray1<f64>>, Bound<'py, T>);
fn invalid() -> PyErr {
    PyValueError::new_err("invalid wall grid, zoom or vertex data")
}

#[pyfunction]
fn rock_normals<'py>(
    py: Python<'py>,
    ids: PyReadonlyArray1<'py, i64>,
    lat: PyReadonlyArray1<'py, f64>,
    halo: &Bound<'py, PyAny>,
    width: usize,
    zoom: u32,
) -> PyResult<Fields<'py, PyArray2<f64>>> {
    let (ids, lat) = (ids.as_slice()?, lat.as_slice()?);
    macro_rules! shade {
        ($a:ident) => {{
            if width.checked_add(4) != Some($a.shape()[1]) {
                return Err(invalid());
            }
            let h = core::Halo::new($a.as_slice()?, width).ok_or_else(invalid)?;
            py.detach(|| h.shading(ids, lat, zoom))
        }};
    }
    let a = if let Ok(a) = halo.extract::<PyReadonlyArray2<'_, f32>>() {
        shade!(a)
    } else {
        let a = halo.extract::<PyReadonlyArray2<'_, f64>>()?;
        shade!(a)
    }
    .ok_or_else(invalid)?;
    Ok((
        a.steps.into_pyarray(py),
        a.normals
            .into_flattened()
            .into_pyarray(py)
            .reshape([ids.len(), 3])?,
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn rock_clearance<'py>(
    py: Python<'py>,
    ids: PyReadonlyArray1<'py, i64>,
    halo: &Bound<'py, PyAny>,
    z: &Bound<'py, PyAny>,
    rise: PyReadonlyArray2<'py, f64>,
    steps: PyReadonlyArray1<'py, f64>,
    normals: PyReadonlyArray2<'py, f64>,
    rules: (f64, f64, f64),
) -> PyResult<Fields<'py, PyAny>> {
    if normals.shape()[1] != 3 {
        return Err(invalid());
    }
    let width = rise.shape()[1].checked_sub(1).ok_or_else(invalid)?;
    let (ids, rise, steps) = (ids.as_slice()?, rise.as_slice()?, steps.as_slice()?);
    let normals = normals.as_slice()?.as_chunks::<3>().0;
    macro_rules! resolve {
        ($a:ident,$t:ty) => {{
            if width.checked_add(4) != Some($a.shape()[1]) {
                return Err(invalid());
            }
            let h = core::Halo::new($a.as_slice()?, width).ok_or_else(invalid)?;
            let heights = z.extract::<PyReadonlyArray1<'_, $t>>()?;
            let z = heights.as_slice()?;
            let (clearance, sag) = py
                .detach(|| h.clearance(ids, z, rise, steps, normals, rules))
                .ok_or_else(invalid)?;
            Ok((clearance.into_pyarray(py), sag.into_pyarray(py).into_any()))
        }};
    }
    if let Ok(a) = halo.extract::<PyReadonlyArray2<'_, f32>>() {
        resolve!(a, f32)
    } else {
        let a = halo.extract::<PyReadonlyArray2<'_, f64>>()?;
        resolve!(a, f64)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROCK_RIDGE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(rock_normals, m)?)?;
    m.add_function(wrap_pyfunction!(rock_clearance, m)?)?;
    Ok(())
}
