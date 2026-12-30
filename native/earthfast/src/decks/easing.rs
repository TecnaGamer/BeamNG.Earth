//! Bridge deck easing. A part's moving average and the lift over its ground are
//! two calls: Python asks the terrain between them (that can wait for a download).
pub(super) mod core;
use self::core::Settings;
use crate::dm::Dm;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
};

type Config = (f64, f64, f64, f64);
impl From<Config> for Settings {
    fn from((grade, ease, end_grade, clear): Config) -> Self {
        Self {
            grade,
            ease,
            end_grade,
            clear,
        }
    }
}

fn error(message: &'static str) -> PyErr {
    if message == "cannot convert float infinity to integer" {
        PyOverflowError::new_err(message)
    } else {
        PyValueError::new_err(message)
    }
}

fn vector(obj: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    if let Ok(a) = obj.extract::<PyReadonlyArray1<f64>>() {
        if a.is_aligned() {
            return Ok(a.as_array().iter().copied().collect());
        }
    }
    let a = obj
        .py()
        .import("numpy")?
        .call_method1("require", (obj, "float64", "CA"))?;
    if a.getattr("ndim")?.extract::<usize>()? != 1 {
        return Err(PyValueError::new_err("dnp.interp: xp and fp must be 1-D"));
    }
    Ok(a.extract::<PyReadonlyArray1<f64>>()?.as_slice()?.to_vec())
}

fn arcs(xy: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    let a = match xy.extract::<PyReadonlyArray2<f64>>()? {
        a if a.is_aligned() => a,
        _ => xy
            .py()
            .import("numpy")?
            .call_method1("require", (xy, "float64", "CA"))?
            .extract()?,
    };
    if a.shape()[1] != 2 || !a.is_aligned() {
        return Err(PyValueError::new_err("expected two deck coordinates"));
    }
    let v = a.as_array();
    let mut s = Vec::with_capacity(v.nrows());
    s.push(0.);
    for i in 1..v.nrows() {
        s.push(s[i - 1] + (v[[i, 0]] - v[[i - 1, 0]]).dhypot(v[[i, 1]] - v[[i - 1, 1]]));
    }
    Ok(s)
}

type Column<'py> = Bound<'py, PyArray1<f64>>;

/// A part's stations and eased heights, None for one too short to ease.
#[pyfunction]
fn deck_ease<'py>(
    py: Python<'py>,
    xy: &Bound<'py, PyAny>,
    z: &Bound<'py, PyAny>,
    span: usize,
) -> PyResult<Option<(Column<'py>, Column<'py>)>> {
    let (s, z) = (arcs(xy)?, vector(z)?);
    let eased = py.detach(|| core::ease(&s, &z, span)).map_err(error)?;
    Ok(eased.map(|y| (s.into_pyarray(py), y.into_pyarray(py))))
}

#[pyfunction]
fn deck_lift_smooth<'py>(
    py: Python<'py>,
    s: &Bound<'py, PyAny>,
    z: &Bound<'py, PyAny>,
    floor: &Bound<'py, PyAny>,
    iters: i64,
    cfg: Config,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (s, z, floor) = (vector(s)?, vector(z)?, vector(floor)?);
    if s.is_empty() && z.len() >= 3 {
        return Err(PyIndexError::new_err(
            "index -1 is out of bounds for axis 0 with size 0",
        ));
    }
    let y = py
        .detach(|| core::lift(&s, z, floor, iters.max(0) as usize, &cfg.into()))
        .map_err(error)?;
    Ok(PyArray1::from_slice(py, &y))
}

#[pyfunction]
fn deck_no_sag<'py>(
    py: Python<'py>,
    s: &Bound<'py, PyAny>,
    z: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let f32_x = s.cast::<PyArray1<f32>>().is_ok();
    let f32_y = z.cast::<PyArray1<f32>>().is_ok();
    let (s, z) = (vector(s)?, vector(z)?);
    let y = py.detach(|| core::no_sag(&s, &z, f32_x, f32_y)).map_err(error)?;
    Ok(PyArray1::from_slice(py, &y))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_EASING_ABI", 2)?;
    m.add_function(wrap_pyfunction!(deck_ease, m)?)?;
    m.add_function(wrap_pyfunction!(deck_lift_smooth, m)?)?;
    m.add_function(wrap_pyfunction!(deck_no_sag, m)?)?;
    Ok(())
}
