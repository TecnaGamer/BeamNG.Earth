//! Deck profile comparisons on borrowed deck geometry. The fit's rounds ask the
//! ground, which can wait for a download: they stay in Python (roads.py).
mod core;
use self::core::Line;
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

type Obj<'py> = Bound<'py, PyAny>;

fn matrix<'py>(line: &Obj<'py>) -> PyResult<PyReadonlyArray2<'py, f64>> {
    let m = match line.extract::<PyReadonlyArray2<f64>>() {
        Ok(m) if m.is_aligned() && m.is_c_contiguous() => m,
        _ => line
            .py()
            .import("numpy")?
            .call_method1("require", (line, "float64", "CA"))?
            .extract()?,
    };
    if m.shape()[1] < 2 {
        return Err(PyValueError::new_err("deck lines need two coordinates"));
    }
    Ok(m)
}

fn geometry<'a>(m: &'a PyReadonlyArray2<'_, f64>) -> PyResult<Line<'a>> {
    Ok(Line {
        data: m.as_slice()?,
        stride: m.shape()[1],
    })
}

fn heights<'py>(v: &Obj<'py>) -> PyResult<PyReadonlyArray1<'py, f64>> {
    match v.extract::<PyReadonlyArray1<f64>>() {
        Ok(m) if m.is_aligned() && m.is_c_contiguous() => Ok(m),
        _ => v
            .py()
            .import("numpy")?
            .call_method1("require", (v, "float64", "CA"))?
            .extract(),
    }
}

fn check_size(n: usize, z: &[f64]) -> PyResult<()> {
    if n != z.len() {
        return Err(PyValueError::new_err(
            "deck line and profile lengths differ",
        ));
    }
    Ok(())
}

#[pyfunction]
fn deck_no_worse(
    lines: Obj<'_>,
    base: Obj<'_>,
    new: Obj<'_>,
    over: f64,
    grade: f64,
) -> PyResult<bool> {
    if base.is_none() || new.is_none() || base.len()? != new.len()? {
        return Ok(false);
    }
    for ((line, a), b) in lines.try_iter()?.zip(base.try_iter()?).zip(new.try_iter()?) {
        let (a, b) = (heights(&a?)?, heights(&b?)?);
        let (a, b) = (a.as_slice()?, b.as_slice()?);
        if a.len() != b.len() {
            return Ok(false);
        }
        let line = matrix(&line?)?;
        let path = geometry(&line)?;
        if a.len() >= 2 {
            check_size(path.len(), a)?;
        }
        if !path.no_worse(a, b, over, grade) {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
fn deck_curve_grade(lines: Obj<'_>, zs: Obj<'_>) -> PyResult<f64> {
    let mut grade: f64 = 0.;
    for (line, z) in lines.try_iter()?.zip(zs.try_iter()?) {
        let line = line?;
        if line.len()? < 2 {
            continue;
        }
        let (m, z) = (matrix(&line)?, heights(&z?)?);
        let (path, z) = (geometry(&m)?, z.as_slice()?);
        check_size(path.len(), z)?;
        grade = grade.max(path.grade(z));
    }
    Ok(grade)
}

#[pyfunction]
fn deck_end_step(lines: Obj<'_>, zs: Obj<'_>, limit: f64) -> PyResult<f64> {
    let mut paths = Vec::new();
    let mut ends = Vec::new();
    for line in lines.try_iter()? {
        let m = matrix(&line?)?;
        let path = geometry(&m)?;
        if path.len() == 0 {
            return Err(PyIndexError::new_err(
                "index 0 is out of bounds for axis 0 with size 0",
            ));
        }
        ends.push(path.ends());
        paths.push(m);
    }
    let free = lines.py().detach(|| core::free_ends(&ends));
    let mut grade: f64 = 0.;
    for ((m, free), z) in paths.iter().zip(free).zip(zs.try_iter()?) {
        let path = geometry(m)?;
        if path.len() < 2 || free == [false, false] {
            continue;
        }
        let z = heights(&z?)?;
        let z = z.as_slice()?;
        check_size(path.len(), z)?;
        grade = grade.max(path.step(z, free, limit));
    }
    Ok(grade)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_FIT_ABI", 3)?;
    m.add_function(wrap_pyfunction!(deck_no_worse, m)?)?;
    m.add_function(wrap_pyfunction!(deck_curve_grade, m)?)?;
    m.add_function(wrap_pyfunction!(deck_end_step, m)?)?;
    Ok(())
}
