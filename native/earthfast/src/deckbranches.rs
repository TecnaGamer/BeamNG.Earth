//! Solve each connected group separately and pass node constraints from the
//! trunk to its branches. Keep the existing graph, ranking and profile adapters.
mod core;
use self::core::{Edge, Groups, Point, Solved, Step};
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyKeyError, PyValueError},
    prelude::*,
    types::{PyDict, PyList, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Hooks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn subset<'py>(values: &Obj<'py>, indices: &[usize]) -> PyResult<Obj<'py>> {
    if values.is_none() {
        return Ok(values.clone());
    }
    let rows = indices
        .iter()
        .map(|&i| values.get_item(i))
        .collect::<PyResult<Vec<_>>>()?;
    Ok(PyList::new(values.py(), rows)?.into_any())
}

/// Retain the actual Python objects in each crossing (notably RoadClear, a
/// subclass of float). Only the part index changes within a component.
fn partition<'py>(values: &Obj<'py>, groups: &Groups) -> PyResult<Vec<Obj<'py>>> {
    let py = values.py();
    let mut rows = vec![Vec::new(); groups.parts.len()];
    for row in values.try_iter()? {
        let row = row?;
        let k = row.get_item(0)?.extract::<i64>()?;
        let Some(&(i, local)) = groups.index.get(k as usize) else {
            continue;
        };
        let mut fields = Vec::with_capacity(row.len()?);
        fields.push(local.into_pyobject(py)?.into_any());
        for item in row.try_iter()?.skip(1) {
            fields.push(item?);
        }
        rows[i].push(PyTuple::new(py, fields)?);
    }
    rows.into_iter().map(|v| Ok(PyList::new(py, v)?.into_any())).collect()
}

fn needs<'py>(crossings: &Obj<'py>, spans: &Obj<'py>, clear: f64) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(crossings.py());
    let update = |k: Obj<'py>, height: f64| -> PyResult<()> {
        let old = out
            .get_item(&k)?
            .map(|v| v.extract::<f64>())
            .transpose()?
            .unwrap_or(f64::NEG_INFINITY);
        out.set_item(k, if height > old { height } else { old })
    };
    for row in crossings.try_iter()? {
        let row = row?;
        let c = if row.len()? > 3 {
            row.get_item(3)?.extract::<Option<f64>>()?.unwrap_or(clear)
        } else {
            clear
        };
        update(row.get_item(0)?, row.get_item(2)?.extract::<f64>()? + c)?;
    }
    for row in spans.try_iter()? {
        let row = row?;
        update(row.get_item(0)?, row.get_item(3)?.extract()?)?;
    }
    Ok(out)
}

fn matrix<'py>(line: &Obj<'py>) -> PyResult<PyReadonlyArray2<'py, f64>> {
    match line.extract::<PyReadonlyArray2<f64>>() {
        Ok(m) if m.is_aligned() && m.is_c_contiguous() => Ok(m),
        _ => line
            .py()
            .import("numpy")?
            .call_method1("require", (line, "float64", "CA"))?
            .extract(),
    }
}

fn direction(lines: &Obj<'_>, (k, rev): Step, start: bool) -> PyResult<Point> {
    let line = matrix(&lines.get_item(k)?)?;
    let (n, cols) = (line.shape()[0], line.shape()[1]);
    if n < 2 || cols < 2 {
        return Err(PyIndexError::new_err(format!(
            "index 1 is out of bounds for axis 0 with size {n}"
        )));
    }
    let (a, b) = match (start, rev) {
        (true, false) => (0, 1),
        (true, true) => (n - 1, n - 2),
        (false, false) => (n - 2, n - 1),
        (false, true) => (1, 0),
    };
    let v = line.as_slice()?;
    Ok(core::direction([
        v[b * cols] - v[a * cols],
        v[b * cols + 1] - v[a * cols + 1],
    ]))
}

struct Solver<'py> {
    ground: Obj<'py>,
    clear: f64,
    lift: f64,
    grade: Obj<'py>,
    pins: Obj<'py>,
    fast: bool,
    graph: Obj<'py>,
    simple: Obj<'py>,
    profile: Obj<'py>,
    rank: Obj<'py>,
    fallback: Obj<'py>,
    mode: Obj<'py>,
}

impl<'py> Solver<'py> {
    fn components(
        &self,
        lines: &Obj<'py>,
        crossings: &Obj<'py>,
        spans: &Obj<'py>,
        crest: &Obj<'py>,
        groups: Groups,
    ) -> PyResult<Obj<'py>> {
        let py = lines.py();
        let mut out: Vec<_> = (0..lines.len()?).map(|_| py.None().into_bound(py)).collect();
        let roads = partition(crossings, &groups)?;
        let spans = partition(spans, &groups)?;
        for (i, ks) in groups.parts.iter().enumerate() {
            let parts = subset(lines, ks)?;
            let radii = subset(crest, ks)?;
            let mut sub = self.solve(&parts, &roads[i], &spans[i], &radii)?;
            if sub.is_none() {
                let kw = PyDict::new(py);
                kw.set_item("pins", &self.pins)?;
                kw.set_item("crest", &radii)?;
                kw.set_item("fast", self.fast)?;
                sub = self.fallback.call(
                    (&parts, &self.ground, &roads[i], self.clear, py.None(), self.lift),
                    Some(&kw),
                )?;
                if self.mode.call0()?.eq("curve")? && !sub.is_none() {
                    for row in sub.try_iter()? {
                        if row?.is_none() {
                            return Ok(py.None().into_bound(py));
                        }
                    }
                }
            }
            for (&k, z) in ks.iter().zip(sub.try_iter()?) {
                out[k] = z?;
            }
        }
        Ok(PyList::new(py, out)?.into_any())
    }

    fn solve(&self, lines: &Obj<'py>, crossings: &Obj<'py>, spans: &Obj<'py>, crest: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = lines.py();
        let n = lines.len()?;
        if n == 0 {
            return Ok(py.None().into_bound(py));
        }
        let graph = self.graph.call1((lines, &self.pins))?;
        let simple = self.simple.call1((lines, &graph))?;
        let args = |order: Obj<'py>| {
            (
                lines,
                order,
                &self.ground,
                crossings,
                spans,
                self.clear,
                self.lift,
                &self.grade,
                crest,
            )
        };
        if !simple.is_none() {
            let got = self.profile.call1(args(simple))?;
            if got.is_none() {
                return Ok(got);
            }
            let rows = got.get_item(0)?;
            let out = (0..n).map(|k| rows.get_item(k)).collect::<PyResult<Vec<_>>>()?;
            return Ok(PyList::new(py, out)?.into_any());
        }
        let nodes = graph.get_item(0)?;
        let links = graph.get_item(1)?;
        let count = nodes.len()?;
        let mut edges: Vec<Edge> = Vec::with_capacity(n);
        for edge in links.try_iter()? {
            let edge = edge?;
            let a = edge.get_item(0)?.extract::<usize>()?;
            let b = edge.get_item(1)?.extract::<usize>()?;
            if a >= count || b >= count {
                return Err(PyValueError::new_err("invalid deck node"));
            }
            edges.push((a, b, edge.get_item(2)?.get_item(-1)?.extract()?));
        }
        if n != edges.len() {
            return Err(PyValueError::new_err("expected one edge per part"));
        }
        let groups = Groups::new(count, &edges);
        if groups.parts.len() > 1 {
            return self.components(lines, crossings, spans, crest, groups);
        }
        let paths = self
            .rank
            .call1((lines, nodes, links, needs(crossings, spans, self.clear)?, self.fast))?;
        if !paths.is_truthy()? {
            return Ok(py.None().into_bound(py));
        }
        let path_count = paths.len()?;
        let mut solved = Solved::new(count);
        let mut out: Vec<_> = (0..n).map(|_| py.None().into_bound(py)).collect();
        for (i, order) in paths.try_iter()?.enumerate() {
            let order = order?;
            let steps = order.extract::<Vec<Step>>()?;
            if steps.is_empty() || steps.iter().any(|&(k, _)| k >= n) {
                return Err(PyIndexError::new_err("invalid deck path"));
            }
            let ends = if i == 0 {
                (None, None)
            } else {
                let first = steps[0];
                let last = steps[steps.len() - 1];
                let (a, b, _) = edges[first.0];
                let (c, d, _) = edges[last.0];
                let start = if first.1 { b } else { a };
                let end = if last.1 { c } else { d };
                let e0 = solved
                    .end(start, direction(lines, first, true)?)
                    .ok_or_else(|| PyKeyError::new_err(start))?;
                let e1 = if solved.contains(end) {
                    solved.end(end, direction(lines, last, false)?)
                } else {
                    None
                };
                (Some(e0), e1)
            };
            let kw = PyDict::new(py);
            kw.set_item("ends", ends)?;
            let got = self.profile.call(args(order), Some(&kw))?;
            if got.is_none() {
                return Ok(got);
            }
            let rows = got.get_item(0)?;
            for &(k, _) in &steps {
                out[k] = rows.get_item(k)?;
            }
            // The final path cannot constrain any later endpoint.
            if i + 1 < path_count {
                let xy = matrix(&got.get_item(1)?)?;
                let s = got.get_item(2)?.extract::<PyReadonlyArray1<f64>>()?;
                let z = got.get_item(3)?.extract::<PyReadonlyArray1<f64>>()?;
                let (s, z) = (s.as_slice()?, z.as_slice()?);
                if s.len() < 2 || xy.shape() != [s.len(), 2] || z.len() != s.len() {
                    return Err(PyValueError::new_err("invalid deck profile grid"));
                }
                let xy = xy.as_slice()?;
                py.detach(|| solved.record(&edges, &steps, s, z, xy));
            }
        }
        Ok(PyList::new(py, out)?.into_any())
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_branches<'py>(
    lines: Obj<'py>,
    ground: Obj<'py>,
    crossings: Obj<'py>,
    spans: Obj<'py>,
    clear: f64,
    lift: f64,
    grade: Obj<'py>,
    pins: Obj<'py>,
    crest: Obj<'py>,
    fast: bool,
    hooks: Hooks<'py>,
) -> PyResult<Obj<'py>> {
    let (graph, simple, profile, rank, fallback, mode) = hooks;
    let solver = Solver {
        ground,
        clear,
        lift,
        grade,
        pins,
        fast,
        graph,
        simple,
        profile,
        rank,
        fallback,
        mode,
    };
    solver.solve(&lines, &crossings, &spans, &crest)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_BRANCHES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(deck_branches, m)?)?;
    Ok(())
}
