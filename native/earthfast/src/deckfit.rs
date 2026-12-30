//! Deck profile fitting. Call the solver with each round's constraints and
//! preserve the original level and RoadClear objects, pins and profile arrays.
mod core;
use self::core::{Line, Link};
use crate::dm::interp1;
use numpy::{PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
    types::{PyDict, PyList},
};

type Obj<'py> = Bound<'py, PyAny>;
type Hooks<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);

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

fn converged(new: &Obj<'_>, old: &Obj<'_>) -> PyResult<bool> {
    for (a, b) in new.try_iter()?.zip(old.try_iter()?) {
        let (a, b) = (a?, b?);
        if let (Ok(x), Ok(y)) = (
            a.extract::<PyReadonlyArray1<f64>>(),
            b.extract::<PyReadonlyArray1<f64>>(),
        ) {
            if x.is_aligned()
                && y.is_aligned()
                && x.is_c_contiguous()
                && y.is_c_contiguous()
                && x.len() == y.len()
            {
                if !core::converged(x.as_slice()?, y.as_slice()?) {
                    return Ok(false);
                }
                continue;
            }
        }
        // Preserve the caller's dtype and broadcasting for nonstandard profiles.
        let kwargs = PyDict::new(a.py());
        kwargs.set_item("atol", 0.02)?;
        kwargs.set_item("equal_nan", true)?;
        if !a
            .py()
            .import("numpy")?
            .call_method("allclose", (&a, &b), Some(&kwargs))?
            .is_truthy()?
        {
            return Ok(false);
        }
    }
    Ok(true)
}

fn links(over: &Obj<'_>, stacks: Vec<Link>, levels: &Obj<'_>) -> PyResult<Vec<Link>> {
    let mut out = Vec::with_capacity(over.len()? + stacks.len());
    for row in over.try_iter()? {
        let (i, j, si, sj) = row?.extract::<(usize, usize, f64, f64)>()?;
        let (a, b) = (levels.get_item(i)?, levels.get_item(j)?);
        if a.eq(&b)? {
            continue;
        }
        out.push(if a.rich_compare(&b, CompareOp::Gt)?.is_truthy()? {
            (i, si, j, sj)
        } else {
            (j, sj, i, si)
        });
    }
    out.extend(stacks);
    Ok(out)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_fit<'py>(
    lines: Obj<'py>,
    ground: Obj<'py>,
    crossings: Obj<'py>,
    clear: Obj<'py>,
    grade: Obj<'py>,
    lift: Obj<'py>,
    levels: Obj<'py>,
    widths: Obj<'py>,
    pins: Obj<'py>,
    crest: Obj<'py>,
    fast: Obj<'py>,
    level_clear: Obj<'py>,
    use_curve: Obj<'py>,
    hooks: Hooks<'py>,
) -> PyResult<Obj<'py>> {
    let py = lines.py();
    let (once, over, stacks, merge, ease, no_merge, mode) = hooks;
    let solve = |rows: &Obj<'py>, n_road: Option<usize>| {
        let kw = PyDict::new(py);
        if let Some(n) = n_road {
            kw.set_item("n_road", n)?;
            kw.set_item("levels", &levels)?;
        }
        kw.set_item("pins", &pins)?;
        kw.set_item("curve", &use_curve)?;
        kw.set_item("crest", &crest)?;
        kw.set_item("fast", &fast)?;
        once.call((&lines, &ground, rows, &clear, &grade, &lift), Some(&kw))
    };
    let mut zs = solve(&crossings, None)?;
    let n_road = crossings.len()?;
    if levels.is_none() || lines.len()? < 2 {
        return Ok(zs);
    }
    let over = over.call1((&lines,))?;
    let stacks: Vec<Link> = if widths.is_none() {
        Vec::new()
    } else {
        stacks.call1((&lines, &levels, &widths))?.extract()?
    };
    if over.is_truthy()? || !stacks.is_empty() {
        let curve = mode.call0()?.eq("curve")?;
        let links = links(&over, stacks, &levels)?;
        if !links.is_empty() {
            // Cache only the lower parts that have a crossing. One arc per
            // part for the whole fit, one height view per part per round.
            let mut arcs = vec![Vec::new(); lines.len()?];
            for &(_, _, lo, _) in &links {
                let arc = arcs
                    .get_mut(lo)
                    .ok_or_else(|| PyIndexError::new_err("list index out of range"))?;
                if arc.is_empty() {
                    let line = lines.get_item(lo)?;
                    let m = matrix(&line)?;
                    *arc = geometry(&m)?.arc(line.cast::<PyArray2<f32>>().is_ok());
                }
            }
            zs = core::refine(zs, curve, |prev| {
                let rows = PyList::empty(py);
                for row in crossings.try_iter()? {
                    rows.append(row?)?;
                }
                let mut profiles = (0..arcs.len()).map(|_| None).collect::<Vec<_>>();
                for &(hi, sh, lo, sl) in &links {
                    let arc = &arcs[lo];
                    let z = match &mut profiles[lo] {
                        Some(p) => p,
                        slot => slot.insert(heights(&prev.get_item(lo)?)?),
                    }
                    .as_slice()?;
                    check_size(arc.len(), z)?;
                    let c = if level_clear.is_none() {
                        level_clear.clone()
                    } else {
                        level_clear.get_item(lo)?
                    };
                    rows.append((hi, sh, interp1(sl, arc, z), c, levels.get_item(hi)?))?;
                }
                drop(profiles);
                let next = solve(rows.as_any(), Some(n_road))?;
                let done = converged(&next, prev)?;
                Ok::<_, PyErr>((next, done))
            })?;
        }
    }
    if !widths.is_none() && !no_merge.call0()?.is_truthy()? {
        let kw = PyDict::new(py);
        kw.set_item("pins", &pins)?;
        zs = merge.call((&lines, &zs, &widths, &levels), Some(&kw))?;
    }
    if mode.call0()?.eq("curve")? {
        ease.call1((lines, zs, ground, lift))
    } else {
        Ok(zs)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_FIT_ABI", 2)?;
    m.add_function(wrap_pyfunction!(deck_fit, m)?)?;
    m.add_function(wrap_pyfunction!(deck_no_worse, m)?)?;
    m.add_function(wrap_pyfunction!(deck_curve_grade, m)?)?;
    m.add_function(wrap_pyfunction!(deck_end_step, m)?)?;
    Ok(())
}
