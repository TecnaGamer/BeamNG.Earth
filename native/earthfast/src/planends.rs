//! grading's bridge-end queries, a cell's plan ends at a time (grading._Planner._ends_near and the bridge-chain
//! helpers). Every road end planned in a cell asked, one at a time in Python: the cells round it, their bridge ends
//! concatenated, rounded to the millimetre and sorted unique (numpy), then the ones at a distance band from it. A cold
//! Fells Point planning spent ~4 % of all its samples there (_junction_lift, 2026-11-10), most ends with none near.
//! The same numbers here: numpy's round (x * 1000, rint, / 1000), its row order (x, then y) and the C library's hypot
//! (numpy's np.hypot), each query's own cells (the caller gives each point's cell box, as cells_for_points makes it).
use crate::dm::Dm;

use std::collections::HashMap;

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// np.round(x, 3): x * 10**3, rint, / 10**3 (numpy's PyArray_Round for a float array).
#[inline]
fn round3(x: f64) -> f64 {
    (x * 1000.0).round_ties_even() / 1000.0
}

/// Per query point (qxy (n, 2)) the bridge ends of its cells (columns ix0..=ix1 (mod nmod), rows iy0..=iy1; the cells'
/// ends: cell (cx[c], cy[c]) holds ends[off[c]..off[c + 1]], ok[c] false: that cell could not be read) at
/// rmin < d <= rmax from it, rounded to the mm first when round (as np.round(.., 3)) and each once in (x, y) order
/// (np.unique(.., axis=0)), leaving out those within rother of the query's other point (oxy (n, 2); a NaN row: none).
/// Returns (status (n,): 1 read, 0 a cell of its own failed; offsets (n + 1,); candidates (k, 2)).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn plan_ends_near<'py>(py: Python<'py>, qxy: PyReadonlyArray2<'py, f64>, ix0: PyReadonlyArray1<'py, i64>,
                           ix1: PyReadonlyArray1<'py, i64>, iy0: PyReadonlyArray1<'py, i64>,
                           iy1: PyReadonlyArray1<'py, i64>, oxy: PyReadonlyArray2<'py, f64>,
                           cx: PyReadonlyArray1<'py, i64>, cy: PyReadonlyArray1<'py, i64>,
                           ok: PyReadonlyArray1<'py, bool>, off: PyReadonlyArray1<'py, i64>,
                           ends: PyReadonlyArray2<'py, f64>, nmod: i64, rmin: f64, rmax: f64, rother: f64,
                           round: bool)
                           -> PyResult<(Bound<'py, PyArray1<u8>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<f64>>)> {
    let (q, x0, x1, y0, y1, o) = (qxy.as_array(), ix0.as_array(), ix1.as_array(), iy0.as_array(), iy1.as_array(),
                                  oxy.as_array());
    let (cx, cy, ok, off, e) = (cx.as_array(), cy.as_array(), ok.as_array(), off.as_array(), ends.as_array());
    let n = q.nrows();
    if x0.len() != n || x1.len() != n || y0.len() != n || y1.len() != n || (o.nrows() != 0 && o.nrows() != n)
        || cy.len() != cx.len() || ok.len() != cx.len() || off.len() != cx.len() + 1 || nmod <= 0 {
        return Err(pyo3::exceptions::PyValueError::new_err("plan_ends_near: mismatched arrays"));
    }
    let mut cell: HashMap<(i64, i64), usize> = HashMap::with_capacity(cx.len());
    for c in 0..cx.len() {
        cell.insert((cx[c], cy[c]), c);
    }
    let ce: Vec<[f64; 2]> = (0..e.nrows()).map(|i| {
        let (a, b) = (e[[i, 0]], e[[i, 1]]);
        if round { [round3(a), round3(b)] } else { [a, b] }
    }).collect();
    let has_o = o.nrows() == n;
    let mut status = vec![1u8; n];
    let mut outoff = Vec::with_capacity(n + 1);
    outoff.push(0i64);
    let mut out: Vec<[f64; 2]> = Vec::new();
    let mut got: Vec<[f64; 2]> = Vec::new();
    for i in 0..n {
        let (px, py_) = (q[[i, 0]], q[[i, 1]]);
        got.clear();
        let mut bad = false;
        'cells: for iy in y0[i]..=y1[i] {
            for ix in x0[i]..=x1[i] {
                let k = (ix.rem_euclid(nmod), iy);
                let c = match cell.get(&k) {
                    Some(&c) => c,
                    None => { bad = true; break 'cells; }
                };
                if !ok[c] {
                    bad = true;
                    break 'cells;
                }
                for p in &ce[off[c] as usize..off[c + 1] as usize] {
                    let d = (p[0] - px).dhypot(p[1] - py_);
                    if !(d > rmin && d <= rmax) {
                        continue;
                    }
                    if has_o {
                        let (ox, oy) = (o[[i, 0]], o[[i, 1]]);
                        if !ox.is_nan() && (ox - p[0]).dhypot(oy - p[1]) <= rother {
                            continue;
                        }
                    }
                    got.push(*p);
                }
            }
        }
        if bad {
            status[i] = 0;
        } else {
            // (np.unique(axis=0): the rows sorted field by field, equal rows once)
            got.sort_by(|a, b| a[0].partial_cmp(&b[0]).unwrap_or(std::cmp::Ordering::Equal)
                .then(a[1].partial_cmp(&b[1]).unwrap_or(std::cmp::Ordering::Equal)));
            got.dedup_by(|a, b| a[0] == b[0] && a[1] == b[1]);
            out.extend_from_slice(&got);
        }
        outoff.push(out.len() as i64);
    }
    let flat: Vec<f64> = out.iter().flat_map(|p| [p[0], p[1]]).collect();
    let arr = numpy::ndarray::Array2::from_shape_vec((out.len(), 2), flat)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok((status.into_pyarray(py), outoff.into_pyarray(py), arr.into_pyarray(py)))
}

/// A line's first two columns as points.
fn pts2(a: &numpy::ndarray::ArrayView2<f64>) -> Vec<[f64; 2]> {
    (0..a.nrows()).map(|i| [a[[i, 0]], a[[i, 1]]]).collect()
}

/// m: two map cells' copies of one line lie this near each other, point for point (each cell keeps its points to its own
/// rounding, some 0.04 mm apart). Compared exactly, a bridge on two cells took its own copy for another bridge that goes
/// on from both its ends: no abutment, its approaches never raised (GitHub #2156, two of three new bridges over I-94).
const COPY_M: f64 = 0.005;

/// Are two lines one: the same number of points, each within COPY_M of the other's in every column (the first two:
/// cols2, or all, the shapes equal)?
fn same(a: &numpy::ndarray::ArrayView2<f64>, b: &numpy::ndarray::ArrayView2<f64>, cols2: bool) -> bool {
    let near = |x: f64, y: f64| (x - y).abs() <= COPY_M;
    if a.nrows() != b.nrows() {
        return false;
    }
    if cols2 {
        if a.ncols() < 2 || b.ncols() < 2 {
            return a.ncols().min(2) == b.ncols().min(2) && a.iter().zip(b.iter()).all(|(x, y)| near(*x, *y));
        }
        (0..a.nrows()).all(|i| near(a[[i, 0]], b[[i, 0]]) && near(a[[i, 1]], b[[i, 1]]))
    } else {
        a.ncols() == b.ncols() && a.iter().zip(b.iter()).all(|(x, y)| near(*x, *y))
    }
}

/// grading.bridge_lifts' joined_at / bridge_chain_ends_free, every asked point at once: per end point (ends (q, 2)),
/// whether another bridge part (bridges, each (k, 2+); one equal to own, its first two columns (cols2) or the whole
/// array, is own itself) has its first or last point within tol (min of the two hypots < tol).
#[pyfunction]
pub fn plan_bridges_joined<'py>(bridges: Vec<PyReadonlyArray2<'py, f64>>, own: PyReadonlyArray2<'py, f64>,
                                ends: PyReadonlyArray2<'py, f64>, tol: f64, cols2: bool) -> Vec<bool> {
    let own = own.as_array();
    let e = ends.as_array();
    let tips: Vec<Option<([f64; 2], [f64; 2])>> = bridges.iter().map(|b| {
        let b = b.as_array();
        if b.nrows() == 0 || b.ncols() < 2 || same(&b, &own, cols2) {
            None
        } else {
            let l = b.nrows() - 1;
            Some(([b[[0, 0]], b[[0, 1]]], [b[[l, 0]], b[[l, 1]]]))
        }
    }).collect();
    (0..e.nrows()).map(|i| {
        let (x, y) = (e[[i, 0]], e[[i, 1]]);
        tips.iter().flatten().any(|(f, l)| (f[0] - x).dhypot(f[1] - y).min((l[0] - x).dhypot(l[1] - y)) < tol)
    }).collect()
}

/// grading.bridge_chain: the indices (in bridges) of the parts joined to line through their ends (within tol), line
/// itself (a part equal to it in its first two columns) left out, in the order the frontier search finds them.
#[pyfunction]
pub fn plan_bridge_chain<'py>(bridges: Vec<PyReadonlyArray2<'py, f64>>, line: PyReadonlyArray2<'py, f64>, tol: f64)
                              -> Vec<usize> {
    let line = line.as_array();
    let mut idx = Vec::new();
    let mut first = Vec::new();
    let mut last = Vec::new();
    for (j, b) in bridges.iter().enumerate() {
        let b = b.as_array();
        if same(&b, &line, true) {
            continue;
        }
        let p = pts2(&b);
        if p.is_empty() {
            continue;
        }
        idx.push(j);
        first.push(p[0]);
        last.push(p[p.len() - 1]);
    }
    let mut out = Vec::new();
    if idx.is_empty() || line.nrows() == 0 {
        return out;
    }
    let l = line.nrows() - 1;
    let mut frontier = vec![[line[[0, 0]], line[[0, 1]]], [line[[l, 0]], line[[l, 1]]]];
    let mut used = vec![false; idx.len()];
    while let Some(e) = frontier.pop() {
        for k in 0..idx.len() {
            // (np.minimum of the two hypots: a NaN either way is NaN, never < tol)
            let a = (first[k][0] - e[0]).dhypot(first[k][1] - e[1]);
            let b = (last[k][0] - e[0]).dhypot(last[k][1] - e[1]);
            let d = if a.is_nan() || b.is_nan() { f64::NAN } else { a.min(b) };
            if d < tol && !used[k] {
                used[k] = true;
                out.push(idx[k]);
                frontier.push(first[k]);
                frontier.push(last[k]);
            }
        }
    }
    out
}

fn length(l: &[[f64; 2]]) -> f64 {
    l.windows(2).map(|s| (s[1][0] - s[0][0]).dhypot(s[1][1] - s[0][1])).sum()
}

/// The ends of the lines at least `stub` m long: (point, its line).
fn ends_of(lines: &[Vec<[f64; 2]>], stub: f64) -> Vec<([f64; 2], usize)> {
    lines.iter().enumerate().filter(|(_, l)| l.len() >= 2 && length(l) >= stub)
        .flat_map(|(i, l)| [(l[0], i), (l[l.len() - 1], i)]).collect()
}

fn near(p: [f64; 2], q: [f64; 2], tol: f64) -> bool {
    (p[0] - q[0]).dhypot(p[1] - q[1]) < tol
}

/// Whether three or more ends of these lines (their first and last points) meet within tol of one of them: a bridge that
/// forks between its abutments. Not lines under `stub` m: the short ends of a deck that stops on its road's own fork.
pub fn forks(lines: &[Vec<[f64; 2]>], tol: f64, stub: f64) -> bool {
    let ends = ends_of(lines, stub);
    ends.iter().any(|(p, _)| ends.iter().filter(|(q, _)| near(*p, *q, tol)).count() >= 3)
}

/// Whether a single span stands within `beside` m of the bridge of lines `parts`: another bridge of `lines` (those joined
/// end to end, within tol) at most `most` m long that does not fork, with one of its lines `major` (a motorway's or
/// trunk's own: the road under is dug out for it).
pub fn span_beside(parts: &[Vec<[f64; 2]>], lines: &[Vec<[f64; 2]>], major: &[bool], tol: f64, stub: f64, most: f64,
                   beside: f64) -> bool {
    let ends = ends_of(lines, 0.0);
    let own = ends_of(parts, 0.0);
    let mut group: Vec<usize> = (0..lines.len()).collect();
    fn root(g: &[usize], mut i: usize) -> usize {
        while g[i] != i { i = g[i]; }
        i
    }
    for (k, (p, i)) in ends.iter().enumerate() {
        for (q, j) in &ends[k + 1..] {
            if near(*p, *q, tol) {
                let (a, b) = (root(&group, *i), root(&group, *j));
                group[a.max(b)] = a.min(b);
            }
        }
    }
    (0..lines.len()).filter(|&g| root(&group, g) == g).any(|g| {
        let of: Vec<usize> = (0..lines.len()).filter(|&i| root(&group, i) == g && lines[i].len() >= 2).collect();
        let bridge: Vec<Vec<[f64; 2]>> = of.iter().map(|&i| lines[i].clone()).collect();
        let total: f64 = bridge.iter().map(|l| length(l)).sum();
        if !of.iter().any(|&i| major[i]) || total < stub || total > most || forks(&bridge, tol, stub)
            || ends_of(&bridge, 0.0).iter().any(|(p, _)| own.iter().any(|(q, _)| near(*p, *q, tol)))
        {
            return false;           // (none that is dug under, or the bridge itself)
        }
        bridge.iter().any(|l| l.windows(2).any(|s| parts.iter().any(|p| p.windows(2).any(|t| {
            crate::bridgepiers::seg_seg(s[0], s[1], t[0], t[1]).0 < beside
        }))))
    })
}

/// forks for Python (grading._forks).
#[pyfunction]
pub fn bridge_forks(bridges: Vec<PyReadonlyArray2<'_, f64>>, tol: f64, stub: f64) -> bool {
    forks(&bridges.iter().map(|b| pts2(&b.as_array())).collect::<Vec<_>>(), tol, stub)
}

/// span_beside for Python (grading._none_dips).
#[pyfunction]
pub fn bridge_span_beside(parts: Vec<PyReadonlyArray2<'_, f64>>, lines: Vec<PyReadonlyArray2<'_, f64>>,
                          major: Vec<bool>, tol: f64, stub: f64, most: f64, beside: f64) -> PyResult<bool> {
    if major.len() != lines.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("bridge_span_beside: mismatched lengths"));
    }
    let of = |v: &[PyReadonlyArray2<'_, f64>]| v.iter().map(|b| pts2(&b.as_array())).collect::<Vec<_>>();
    Ok(span_beside(&of(&parts), &of(&lines), &major, tol, stub, most, beside))
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::arr2;

    #[test]
    fn a_bridge_forks_where_three_of_its_parts_meet() {
        let (a, b) = (vec![[0.0, 0.0], [40.0, 0.0]], vec![[40.0, 0.3], [80.0, 0.0]]);
        let slip = vec![[80.0, 12.0], [60.0, 5.0], [40.0, 0.0]];
        assert!(forks(&[a.clone(), b.clone(), slip.clone()], 0.75, 12.0));
        // (two parts in a row, a part that passes the joint without ending there, one that ends a metre off)
        assert!(!forks(&[a.clone(), b.clone()], 0.75, 12.0));
        assert!(!forks(&[a.clone(), b.clone(), vec![[40.0, -20.0], [40.0, 0.0], [40.0, 20.0]]], 0.75, 12.0));
        assert!(!forks(&[a.clone(), b, vec![[41.0, 0.0], [80.0, 12.0]], vec![]], 0.75, 12.0));
        // (a deck that ends on its carriageways' fork, two stubs of 3.6 m: GitHub #960)
        let stubs = [vec![[40.0, 0.0], [43.0, 2.0]], vec![[40.0, 0.0], [43.0, -2.0]]];
        assert!(!forks(&[a, stubs[0].clone(), stubs[1].clone()], 0.75, 12.0));
    }

    #[test]
    fn the_other_carriageway_is_a_single_span() {
        let row = |y: f64, x: [f64; 2]| vec![[x[0], y], [x[1], y]];
        let own = vec![row(0.0, [0.0, 40.0]), row(0.0, [40.0, 80.0]), vec![[40.0, 0.0], [70.0, 12.0]]];
        let beside = |more: &[Vec<[f64; 2]>], major: bool| {
            let lines: Vec<_> = own.iter().chain(more).cloned().collect();
            let flags: Vec<bool> = (0..lines.len()).map(|i| i < 2 || major).collect();
            span_beside(&own, &lines, &flags, 0.75, 12.0, 120.0, 40.0)
        };
        assert!(!beside(&[], true), "the bridge itself is none");
        assert!(beside(&[row(-18.0, [0.0, 80.0])], true));
        assert!(beside(&[row(-18.0, [0.0, 40.0]), row(-18.0, [40.0, 80.0])], true), "in two parts, the same");
        assert!(!beside(&[row(-18.0, [0.0, 80.0])], false), "a street's or a slip road's");
        assert!(!beside(&[row(-60.0, [0.0, 80.0])], true), "far off");
        assert!(!beside(&[row(-18.0, [0.0, 200.0])], true), "a viaduct: no road dips under it");
        let fork = [row(-18.0, [0.0, 40.0]), row(-18.0, [40.0, 80.0]), vec![[40.0, -18.0], [70.0, -30.0]]];
        assert!(!beside(&fork, true), "it forks too");
    }

    /// (GitHub #2156: 44.94881, -92.95299)
    #[test]
    fn two_cells_copies_of_a_line_are_one() {
        let a = arr2(&[[2727.2, -1889.6, 310.0], [2789.8, -1744.1, 312.6]]);
        let mut b = a.clone();
        b[[1, 0]] += 4e-5;
        b[[0, 1]] -= 4e-5;
        assert!(same(&a.view(), &b.view(), true) && same(&a.view(), &b.view(), false));
        // (a twin carriageway, a line with another point, one that ends 0.5 m on: others)
        b[[1, 0]] += 0.5;
        assert!(!same(&a.view(), &b.view(), true) && !same(&a.view(), &b.view(), false));
        assert!(!same(&a.view(), &arr2(&[[2727.2, -1889.6, 310.0]]).view(), true));
        // (another height: another line only where the heights are asked)
        let mut c = a.clone();
        c[[0, 2]] += 5.0;
        assert!(same(&a.view(), &c.view(), true) && !same(&a.view(), &c.view(), false));
    }
}
