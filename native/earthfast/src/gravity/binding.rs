use super::coefficients::{Model, Tables};
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::{
    exceptions::{PyIndexError, PyValueError, PyZeroDivisionError},
    prelude::*,
};

type Array<'py> = Bound<'py, PyArray1<f64>>;
type Output<'py> = (
    Array<'py>,
    Bound<'py, PyAny>,
    Array<'py>,
    Array<'py>,
    Array<'py>,
    Array<'py>,
    usize,
    Bound<'py, PyArray1<i64>>,
);

fn arrays<'py, T: numpy::Element>(
    py: Python<'py>,
    data: Tables<T>,
    cols: usize,
) -> PyResult<Output<'py>> {
    let coef = numpy::ndarray::Array2::from_shape_vec((data.ra.len(), cols), data.coef)
        .map_err(|_| PyValueError::new_err("inconsistent coefficient table"))?;
    Ok((
        data.zonal.into_pyarray(py),
        coef.into_pyarray(py).into_any(),
        data.ra.into_pyarray(py),
        data.rb.into_pyarray(py),
        data.log_sect.into_pyarray(py),
        data.sect_next.into_pyarray(py),
        data.check_every,
        data.off.into_pyarray(py),
    ))
}

/// Construct the table arrays for the existing gravity_row_sums kernels.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn gravity_coefficients<'py>(
    py: Python<'py>,
    degree: usize,
    c: PyReadonlyArray1<'py, f64>,
    s: PyReadonlyArray1<'py, f64>,
    normal: PyReadonlyArray1<'py, f64>,
    gm: f64,
    radius: f64,
    correction: bool,
    single: bool,
) -> PyResult<Output<'py>> {
    let (c, s, normal) = (c.as_slice()?, s.as_slice()?, normal.as_slice()?);
    if degree
        .checked_add(2)
        .and_then(|x| x.checked_mul(x - 1))
        .map(|x| x / 2)
        != Some(c.len())
        || c.len() != s.len()
    {
        return Err(PyValueError::new_err("inconsistent gravity coefficients"));
    }
    if c.is_empty() {
        return Err(PyIndexError::new_err(
            "index 0 is out of bounds for axis 0 with size 0",
        ));
    }
    if gm == 0. || radius == 0. {
        return Err(PyZeroDivisionError::new_err("float division by zero"));
    }
    if degree == 0 {
        return Err(PyIndexError::new_err(
            "index 1 is out of bounds for axis 0 with size 1",
        ));
    }
    let src = Model {
        degree,
        c,
        s,
        normal,
        gm,
        radius,
        correction,
    };
    let cols = if correction { 10 } else { 8 };
    if single {
        arrays(py, py.detach(|| src.build(|x| x as f32)), cols)
    } else {
        arrays(py, py.detach(|| src.build(|x| x)), cols)
    }
}
