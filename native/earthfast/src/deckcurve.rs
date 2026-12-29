//! Typed boundary for bridge vertical-curve fitting. Preserve the original
//! Python callbacks for diagnostics and final terrain lifting.
mod core;
use self::core::{Ends, Settings, Trial};
use numpy::{PyArray1, PyReadonlyArray1};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
};

type Approach = (f64, f64, f64, f64);
type Config = (f64, f64, f64, f64, f64, f64, f64, f64, f64, Vec<f64>);
impl From<Approach> for Ends {
    fn from((z0, zl, g0, gl): Approach) -> Self {
        Self { z0, zl, g0, gl }
    }
}
impl From<Config> for Settings {
    fn from((shelf, tol, kink, design, min, k_min, k, over, grade, rungs): Config) -> Self {
        Self {
            shelf,
            tol,
            kink,
            design,
            min,
            k_min,
            k,
            over,
            grade,
            rungs,
        }
    }
}
fn error(msg: &'static str) -> PyErr {
    if msg == core::INFINITE {
        PyOverflowError::new_err(msg)
    } else {
        PyValueError::new_err(msg)
    }
}

fn values(obj: &Bound<'_, PyAny>, n: usize) -> PyResult<Vec<f64>> {
    let mut v = match obj.extract::<PyReadonlyArray1<f64>>() {
        Ok(a) if a.as_slice().is_ok() => a.as_slice()?.to_vec(),
        _ => obj
            .py()
            .import("numpy")?
            .call_method1("require", (obj, "float64", "CA"))?
            .call_method0("ravel")?
            .extract::<PyReadonlyArray1<f64>>()?
            .as_slice()?
            .to_vec(),
    };
    if v.len() == 1 {
        v.resize(n, v[0]);
    }
    if v.len() != n {
        return Err(PyValueError::new_err(format!(
            "operands could not be broadcast together with shapes ({n},) ({},) ",
            v.len()
        )));
    }
    Ok(v)
}
fn ceiling(obj: &Bound<'_, PyAny>, n: usize) -> PyResult<Option<Vec<f64>>> {
    if obj.is_none() {
        Ok(None)
    } else {
        values(obj, n).map(Some)
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_chord<'py>(
    py: Python<'py>,
    s: PyReadonlyArray1<'py, f64>,
    g: &Bound<'py, PyAny>,
    need: &Bound<'py, PyAny>,
    approach: Approach,
    grade: f64,
    cap: &Bound<'py, PyAny>,
    cfg: Config,
) -> PyResult<Option<Bound<'py, PyArray1<f64>>>> {
    let s = s.as_slice()?;
    let n = s.len();
    if n == 0 {
        return Err(PyIndexError::new_err(
            "index -1 is out of bounds for axis 0 with size 0",
        ));
    }
    let (g, need, cap) = (values(g, n)?, values(need, n)?, ceiling(cap, n)?);
    let y = py.detach(|| {
        core::chord(
            s,
            &g,
            &need,
            approach.into(),
            grade,
            cap.as_deref(),
            &cfg.into(),
        )
    });
    Ok(y.map(|v| PyArray1::from_slice(py, &v)))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_curve_trial<'py>(
    py: Python<'py>,
    s: PyReadonlyArray1<'py, f64>,
    want: &Bound<'py, PyAny>,
    cap: &Bound<'py, PyAny>,
    approach: Approach,
    step: f64,
    length: f64,
    k: f64,
    iters: i64,
    cfg: Config,
) -> PyResult<Bound<'py, PyAny>> {
    if iters <= 0 {
        return Ok(want.clone());
    }
    let s = s.as_slice()?;
    let n = s.len();
    if n == 0 {
        return Err(PyIndexError::new_err(
            "index 0 is out of bounds for axis 0 with size 0",
        ));
    }
    let (want, cap) = (values(want, n)?, values(cap, n)?);
    let trial = Trial {
        s,
        want: &want,
        cap: &cap,
        ends: approach.into(),
        step,
        length,
        settings: &cfg.into(),
    };
    let z = py
        .detach(|| trial.single(k, iters as usize))
        .map_err(error)?;
    Ok(PyArray1::from_slice(py, &z).into_any())
}

type Output<'py> = (
    Bound<'py, PyArray1<f64>>,
    Option<Bound<'py, PyArray1<f64>>>,
    Option<f64>,
);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_curve_profile<'py>(
    py: Python<'py>,
    s: PyReadonlyArray1<'py, f64>,
    g: &Bound<'py, PyAny>,
    req: &Bound<'py, PyAny>,
    approach: Approach,
    grade: f64,
    lift: f64,
    iters: i64,
    cap: &Bound<'py, PyAny>,
    cfg: Config,
    crest: Option<f64>,
) -> PyResult<Output<'py>> {
    let s = s.as_slice()?;
    let n = s.len();
    if n == 0 {
        return Err(PyIndexError::new_err(
            "index -1 is out of bounds for axis 0 with size 0",
        ));
    }
    let (g, req, cap) = (values(g, n)?, values(req, n)?, ceiling(cap, n)?);
    let p = py
        .detach(|| {
            core::profile(
                s,
                &g,
                req,
                approach.into(),
                grade,
                lift,
                iters.max(0) as usize,
                cap.as_deref(),
                crest,
                &cfg.into(),
            )
        })
        .map_err(error)?;
    Ok((
        PyArray1::from_slice(py, &p.z),
        p.floor.map(|f| PyArray1::from_slice(py, &f)),
        p.chosen,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_CURVE_ABI", 2)?;
    m.add_function(wrap_pyfunction!(deck_chord, m)?)?;
    m.add_function(wrap_pyfunction!(deck_curve_trial, m)?)?;
    m.add_function(wrap_pyfunction!(deck_curve_profile, m)?)?;
    Ok(())
}
