use super::coefficients::Model;
use numpy::{IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1};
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

fn arrays<'py, T: numpy::Element + Copy + Send>(
    py: Python<'py>,
    src: Model<'_>,
    dtype: &str,
    convert: impl Fn(f64) -> T + Send,
) -> PyResult<Output<'py>> {
    let cols = if src.correction { 10 } else { 8 };
    let len = src.c.len();
    // Use the same allocator as the caller. All outputs are independent
    // arrays with a fallible allocation and zeroed correction slots.
    let zeros = py.import("numpy")?.getattr("zeros")?;
    let coef = zeros
        .call1(((len, cols), dtype))?
        .cast_into::<PyArray2<T>>()?;
    let ra = zeros.call1((len,))?.cast_into::<PyArray1<f64>>()?;
    let rb = zeros.call1((len,))?.cast_into::<PyArray1<f64>>()?;
    let (zonal, log_sect, sect_next, check_every, off) = {
        let mut buffer = coef.try_readwrite()?;
        let mut first = ra.try_readwrite()?;
        let mut second = rb.try_readwrite()?;
        let out = buffer.as_slice_mut()?;
        let a = first.as_slice_mut()?;
        let b = second.as_slice_mut()?;
        if out.len() != len * cols || a.len() != len || b.len() != len {
            return Err(PyValueError::new_err("inconsistent gravity table dimensions"));
        }
        let data = py.detach(move || src.build_into(convert, out, a, b));
        debug_assert_eq!(data.coef.len(), len * cols);
        debug_assert_eq!(data.ra.len(), len);
        debug_assert_eq!(data.rb.len(), len);
        (
            data.zonal,
            data.log_sect,
            data.sect_next,
            data.check_every,
            data.off,
        )
    };
    Ok((
        zonal.into_pyarray(py),
        coef.into_any(),
        ra,
        rb,
        log_sect.into_pyarray(py),
        sect_next.into_pyarray(py),
        check_every,
        off.into_pyarray(py),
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
    if single {
        arrays(py, src, "float32", |x| x as f32)
    } else {
        arrays(py, src, "float64", |x| x)
    }
}
