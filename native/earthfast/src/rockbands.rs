//! Temporary NumPy boundary for geographic rock bands.
pub mod core;
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

#[derive(FromPyObject)]
enum Input<'py> {
    Double(PyReadonlyArray1<'py, f64>),
    Single(PyReadonlyArray1<'py, f32>),
}

impl Input<'_> {
    fn column(&self) -> PyResult<core::Column<'_>> {
        Ok(match self {
            Self::Single(a) => core::Column::Single(a.as_slice()?),
            Self::Double(a) => core::Column::Double(a.as_slice()?),
        })
    }
}
fn invalid() -> PyErr {
    PyValueError::new_err("expected matching rock vertex arrays")
}

type Triple<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>, Bound<'py, PyAny>);

#[pyfunction]
fn rock_mineral<'py>(
    py: Python<'py>,
    lat: Input<'py>,
    lon: Input<'py>,
    height: Input<'py>,
) -> PyResult<Triple<'py>> {
    let single = matches!(
        (&lat, &lon, &height),
        (Input::Single(_), Input::Single(_), Input::Single(_))
    );
    let field =
        core::Field::new(lat.column()?, lon.column()?, height.column()?).ok_or_else(invalid)?;
    let out = py.detach(|| field.bands());
    let array = |values: Vec<f64>| {
        if single {
            values
                .into_iter()
                .map(|x| x as f32)
                .collect::<Vec<_>>()
                .into_pyarray(py)
                .into_any()
        } else {
            values.into_pyarray(py).into_any()
        }
    };
    Ok((array(out.gain), array(out.patina), array(out.vein)))
}

type Paint<'py> = (Bound<'py, PyArray2<u8>>, Bound<'py, PyArray1<f64>>);

#[pyfunction]
fn rock_paint<'py>(
    py: Python<'py>,
    lat: Input<'py>,
    lon: Input<'py>,
    height: Input<'py>,
    tint: PyReadonlyArray2<'py, f64>,
    weight: PyReadonlyArray1<'py, f64>,
) -> PyResult<Paint<'py>> {
    if tint.shape()[1] != 3 {
        return Err(invalid());
    }
    let field =
        core::Field::new(lat.column()?, lon.column()?, height.column()?).ok_or_else(invalid)?;
    let rgb = tint.as_slice()?.as_chunks::<3>().0;
    let weight = weight.as_slice()?;
    let out = py.detach(|| field.paint(rgb, weight)).ok_or_else(invalid)?;
    let colors = out
        .colors
        .into_flattened()
        .into_pyarray(py)
        .reshape([weight.len(), 4])?;
    Ok((colors, out.opacity.into_pyarray(py)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROCK_BANDS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(rock_mineral, m)?)?;
    m.add_function(wrap_pyfunction!(rock_paint, m)?)?;
    Ok(())
}
