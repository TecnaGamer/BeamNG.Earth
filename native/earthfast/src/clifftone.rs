//! Temporary numeric array adapter for rock tint and projected cliff paint.
pub mod core;
use numpy::{
    Element, IntoPyArray, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

#[derive(FromPyObject)]
enum Rgb<'py> {
    Double(PyReadonlyArray2<'py, f64>),
    Single(PyReadonlyArray2<'py, f32>),
    Byte(PyReadonlyArray2<'py, u8>),
}

fn rows<'a, T: Element>(a: &'a PyReadonlyArray2<'_, T>) -> PyResult<&'a [[T; 3]]> {
    if a.shape()[1] != 3 || !a.is_c_contiguous() {
        return Err(PyValueError::new_err("expected contiguous RGB triples"));
    }
    Ok(a.as_slice()?.as_chunks::<3>().0)
}

type Matrix<'py> = Bound<'py, PyArray2<f64>>;

fn matrix<T: Element, const N: usize>(
    py: Python<'_>,
    data: Vec<[T; N]>,
) -> PyResult<Bound<'_, PyArray2<T>>> {
    let n = data.len();
    data.into_flattened().into_pyarray(py).reshape([n, N])
}

#[pyfunction]
fn cliff_balance<'py>(
    py: Python<'py>,
    rgb: Rgb<'py>,
    limit: f64,
    neutral: Option<f64>,
) -> PyResult<Bound<'py, PyAny>> {
    Ok(match &rgb {
        Rgb::Double(a) => {
            let data = rows(a)?;
            matrix(py, py.detach(|| core::balance(data, limit, neutral)))?.into_any()
        }
        Rgb::Single(a) => {
            let data = rows(a)?;
            matrix(py, py.detach(|| core::balance(data, limit, neutral)))?.into_any()
        }
        Rgb::Byte(a) => {
            let data = rows(a)?;
            matrix(py, py.detach(|| core::balance_bytes(data, limit, neutral)))?.into_any()
        }
    })
}

#[pyfunction(signature=(photo,target,weight,values,factor,single_weight=false,single_up=false))]
#[allow(clippy::too_many_arguments)]
fn cliff_tone<'py>(
    py: Python<'py>,
    photo: PyReadonlyArray2<'py, f64>,
    target: PyReadonlyArray2<'py, f64>,
    weight: PyReadonlyArray1<'py, f64>,
    values: PyReadonlyArray1<'py, f64>,
    factor: Option<f64>,
    single_weight: bool,
    single_up: bool,
) -> PyResult<(Matrix<'py>, Matrix<'py>)> {
    let photo = rows(&photo)?;
    let target = rows(&target)?;
    let weight = weight.as_slice()?;
    let values = values.as_slice()?;
    let layer = match factor {
        Some(factor) => core::Layer::Wall {
            bands: values,
            factor,
        },
        None => core::Layer::Cut { up: values },
    };
    let paint = py
        .detach(|| core::project_typed(photo, target, weight, layer, single_weight, single_up))
        .ok_or_else(|| PyValueError::new_err("expected matching cliff colour inputs"))?;
    Ok((matrix(py, paint.colors)?, matrix(py, paint.fade)?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CLIFF_TONE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cliff_balance, m)?)?;
    m.add_function(wrap_pyfunction!(cliff_tone, m)?)
}
