//! _bridge_specs' "has a range of that kind" mask (roads._has_kind) in Rust, byte for byte the Python loop it replaced.
//! The level lists themselves (_level_lists' home copies and neighbour reads, _raw_all's memo: the mapdata hook's
//! orchestration) stay Python and are handed in.

use numpy::{IntoPyArray, PyArray1};
use pyo3::basic::CompareOp;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use super::countries::np_index;
use super::pyobj::{in_generator, unpack};

/// The mask _bridge_specs read (n bools): for each road i of elig, in order, has[i] = any(k == want for _, _, k in
/// lv[i]): lv[i] and its iterator asked first, outside the generator (a dict's KeyError, a list's IndexError or
/// negative index); in the generator each range unpacked (exactly three values) and its kind compared (`==`), a
/// StopIteration from either raised as the generator's RuntimeError; the comparison's truth taken by any(), outside
/// it, up to the first match; then has[i] stored (numpy's index rules: a negative i from the end, IndexError past
/// either end).
#[pyfunction]
pub fn level_kind_mask<'py>(py: Python<'py>, lv: Bound<'py, PyAny>, elig: Vec<i64>, want: Bound<'py, PyAny>,
                            n: usize) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let mut has = vec![false; n];
    for &i in &elig {
        let mut hit = false;
        for r in lv.get_item(i)?.try_iter()? {
            let r = r?;
            let eq = in_generator(py, unpack(&r, 3).and_then(|t| t[2].rich_compare(&want, CompareOp::Eq)))?;
            if eq.is_truthy()? {
                hit = true;
                break;
            }
        }
        has[np_index(n, i)?] = hit;
    }
    Ok(has.into_pyarray(py))
}

/// Independent shallow copies for _cell_ranges' published raw and level facts.
#[pyfunction]
pub fn range_snapshot<'py>(py: Python<'py>, rows: &Bound<'py, PyAny>, n: usize) -> PyResult<Bound<'py, PyList>> {
    let list = py.get_type::<PyList>();
    let mut result = Vec::with_capacity(n);
    for i in 0..n {
        let row = rows.get_item(i)?;
        let copy = if let Ok(r) = row.cast_exact::<PyList>() {
            r.get_slice(0, r.len()).into_any()
        } else {
            list.call1((row,))?
        };
        result.push(copy);
    }
    PyList::new(py, result)
}

/// Publish empty rows immediately. Only unresolved rows go to LevelLayer.rules.
/// A previously memoized row still counts as ruled, including an empty one.
#[pyfunction]
#[pyo3(signature = (raw, near, ids, answers, memo))]
pub fn range_todo<'py>(py: Python<'py>, raw: &Bound<'py, PyList>, near: Option<&Bound<'py, PyAny>>,
                       ids: Option<&Bound<'py, PyAny>>, answers: &Bound<'py, PyDict>, memo: &Bound<'py, PyDict>)
                       -> PyResult<(Vec<usize>, bool)> {
    let near = near.map(|a| a.call_method0("tolist")).transpose()?;
    let mut answered = std::collections::BTreeSet::new();
    if let Some(ids) = ids {
        let ids = if ids.hasattr("tolist")? { ids.call_method0("tolist")? } else { ids.clone() };
        for (i, id) in ids.try_iter()?.enumerate() {
            if let Some(v) = answers.get_item(id?.str()?)? {
                if v.is_truthy()? { answered.insert(i); }
            }
        }
    }
    let mut todo = Vec::new();
    let mut ruled = false;
    for (i, row) in raw.iter().enumerate() {
        if let Some(near) = &near {
            if !row.is_truthy()? && !near.get_item(i)?.is_truthy()? && !memo.contains(i)? && !answered.contains(&i) {
                memo.set_item(i, PyList::empty(py))?;
                continue;
            }
        }
        ruled = true;
        if !memo.contains(i)? { todo.push(i); }
    }
    Ok((todo, ruled))
}
