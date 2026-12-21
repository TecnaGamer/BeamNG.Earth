//! Bridge deck easing. Keep the original array for unmodified parts and pass the
//! same two-column view to the terrain sampler, once per eligible part in order.
pub(super) mod core;
use self::core::Settings;
use crate::dm::Dm;
use numpy::{PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
    types::PyList,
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

#[pyfunction]
fn deck_ease<'py>(
    py: Python<'py>,
    lines: &Bound<'py, PyAny>,
    zs: &Bound<'py, PyAny>,
    ground_fn: &Bound<'py, PyAny>,
    lift: f64,
    span: usize,
    cfg: Config,
) -> PyResult<Bound<'py, PyList>> {
    let cfg = Settings::from(cfg);
    let array = py.import("numpy")?.getattr("asarray")?;
    let two = py.import("builtins")?.getattr("slice")?.call1((2,))?;
    let out = PyList::empty(py);
    for (line, z) in lines.try_iter()?.zip(zs.try_iter()?) {
        let line = line?;
        let source = array.call1((z?, "float64"))?;
        let heights = vector(&source)?;
        if heights.len() < 3 || heights.iter().any(|x| !x.is_finite()) {
            out.append(source)?;
            continue;
        }
        let xy = array.call1((line, "float64"))?.get_item((py.Ellipsis(), &two))?;
        let s = arcs(&xy)?;
        let Some(eased) = py.detach(|| core::ease(&s, &heights, span)).map_err(error)? else {
            out.append(source)?;
            continue;
        };
        // The callback can raise or inspect the input. Do not hold a borrowed view across it.
        let mut floor = vector(&ground_fn.call1((xy,))?)?;
        for y in &mut floor {
            *y += lift;
        }
        let y = py.detach(|| core::lift(&s, eased, floor, 8, &cfg)).map_err(error)?;
        out.append(PyArray1::from_slice(py, &y))?;
    }
    Ok(out)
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
    m.add("DECK_EASING_ABI", 1)?;
    m.add_function(wrap_pyfunction!(deck_ease, m)?)?;
    m.add_function(wrap_pyfunction!(deck_lift_smooth, m)?)?;
    m.add_function(wrap_pyfunction!(deck_no_sag, m)?)?;
    Ok(())
}
