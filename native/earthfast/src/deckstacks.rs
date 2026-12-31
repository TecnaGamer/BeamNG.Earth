//! Sample bridge parts once for both vertically stacked and side-by-side deck searches.
mod core;
use self::core::{Lines, Stack};
use crate::{deckmerge::Blocks, decks::beside_samples};
use numpy::{
    ndarray::{ArrayView1, ArrayView2},
    PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn read(lines: &Bound<'_, PyAny>) -> PyResult<Lines> {
    let mut xy = Vec::new();
    let mut off = vec![0i64];
    for line in lines.try_iter()? {
        let line = line?;
        let a = match line.extract::<PyReadonlyArray2<f64>>() {
            Ok(v) if v.is_aligned() => v,
            _ => line
                .py()
                .import("numpy")?
                .call_method1("require", (line, "float64", "CA"))?
                .extract()?,
        };
        if !a.is_aligned() || a.shape()[1] < 2 {
            return Err(PyValueError::new_err("expected XY deck coordinates"));
        }
        xy.extend(a.as_array().rows().into_iter().map(|r| [r[0], r[1]]));
        off.push(xy.len() as i64);
    }
    Ok(Lines { xy, off })
}

fn views(lines: &Lines) -> (ArrayView2<'_, f64>, ArrayView1<'_, i64>) {
    let xy = ArrayView2::from_shape((lines.xy.len(), 2), lines.xy.as_flattened()).expect("XY coordinates");
    (xy, ArrayView1::from(&lines.off))
}

fn widths(obj: &Bound<'_, PyAny>, n: usize) -> PyResult<Vec<f64>> {
    let v = obj.extract::<Vec<f64>>()?;
    if v.len() < n {
        return Err(PyIndexError::new_err("list index out of range"));
    }
    Ok(v)
}

fn ranks(obj: &Bound<'_, PyAny>, n: usize) -> PyResult<Vec<f64>> {
    if let Ok(levels) = obj.extract::<Vec<f64>>() {
        if levels.len() < n {
            return Err(PyIndexError::new_err("list index out of range"));
        }
        return Ok(levels);
    }
    // Preserve ordering and type errors for non-numeric, comparable level labels.
    let labels = (0..n).map(|i| obj.get_item(i)).collect::<PyResult<Vec<_>>>()?;
    let mut order = vec![0.; n];
    for (i, a) in labels.iter().enumerate() {
        for b in &labels {
            if !a.rich_compare(b, CompareOp::Le)?.is_truthy()? {
                order[i] += 1.;
            }
        }
    }
    Ok(order)
}

#[pyfunction]
fn deck_stacks(
    py: Python<'_>,
    lines: &Bound<'_, PyAny>,
    levels: &Bound<'_, PyAny>,
    width: &Bound<'_, PyAny>,
    step: f64,
    grade: f64,
    clear: f64,
) -> PyResult<Vec<Stack>> {
    if levels.is_none() || lines.len()? < 2 {
        return Ok(vec![]);
    }
    let lines = read(lines)?;
    if lines.parts().any(|p| p.is_empty()) {
        return Err(PyValueError::new_err(core::EMPTY));
    }
    let n = lines.off.len() - 1;
    let levels = ranks(levels, n)?;
    if levels[..n].iter().all(|&x| x == levels[0]) {
        return Ok(vec![]);
    }
    let widths = widths(width, n)?;
    py.detach(|| {
        let (xy, off) = views(&lines);
        let boxes = Blocks::of(&xy, &off);
        core::stacks(&lines, &levels, &widths, step, grade, clear, |j, p, hint| {
            boxes.nearest(&xy, j, p[0], p[1], hint)
        })
    })
    .map_err(PyValueError::new_err)
}

#[pyfunction]
fn deck_neighbors(
    py: Python<'_>,
    lines: &Bound<'_, PyAny>,
    width: &Bound<'_, PyAny>,
    step: f64,
    touch: f64,
) -> PyResult<Vec<(i64, i64)>> {
    let lines = read(lines)?;
    let widths = widths(width, lines.off.len() - 1)?;
    py.detach(|| {
        let samples = lines.samples(step)?;
        let (xy, off) = views(&lines);
        let (q, qoff) = views(&samples);
        let pairs = beside_samples(q, qoff, xy, off, ArrayView1::from(&widths), touch);
        Ok::<_, &'static str>(pairs.chunks_exact(2).map(|p| (p[0], p[1])).collect())
    })
    .map_err(PyValueError::new_err)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_STACKS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(deck_stacks, m)?)?;
    m.add_function(wrap_pyfunction!(deck_neighbors, m)?)?;
    Ok(())
}
