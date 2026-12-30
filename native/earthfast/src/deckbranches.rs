//! A branched deck chain's groups and joints: the heights and grades its solved
//! paths leave at the nodes, for the paths solved after them. The paths' order
//! and their profiles, which ask the ground, stay in Python (roads.deck_curve).
mod core;
use self::core::{Edge, End, Point, Solved, Step};
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyKeyError, PyValueError},
    prelude::*,
};

type Obj<'py> = Bound<'py, PyAny>;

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

/// One chain: `edges` holds each part's end nodes and length.
#[pyclass]
struct DeckBranches {
    edges: Vec<Edge>,
    solved: Solved,
}

impl DeckBranches {
    fn check(&self, order: &[Step]) -> PyResult<()> {
        if order.is_empty() || order.iter().any(|&(k, _)| k >= self.edges.len()) {
            return Err(PyIndexError::new_err("invalid deck path"));
        }
        Ok(())
    }
}

#[pymethods]
impl DeckBranches {
    #[new]
    fn new(nodes: usize, edges: Vec<Edge>) -> PyResult<Self> {
        if edges.iter().any(|&(a, b, _)| a >= nodes || b >= nodes) {
            return Err(PyValueError::new_err("invalid deck node"));
        }
        Ok(Self {
            edges,
            solved: Solved::new(nodes),
        })
    }

    /// The parts of each group of joined parts, in their order.
    fn groups(&self) -> Vec<Vec<usize>> {
        core::groups(self.solved.len(), &self.edges)
    }

    /// Height and grade at the solved node a path leaves, and at the one it
    /// reaches (None: an abutment).
    fn ends(&self, lines: &Obj<'_>, order: Vec<Step>) -> PyResult<(End, Option<End>)> {
        self.check(&order)?;
        let (first, last) = (order[0], order[order.len() - 1]);
        let (a, b, _) = self.edges[first.0];
        let (c, d, _) = self.edges[last.0];
        let start = if first.1 { b } else { a };
        let end = if last.1 { c } else { d };
        let e0 = self
            .solved
            .end(start, direction(lines, first, true)?)
            .ok_or_else(|| PyKeyError::new_err(start))?;
        let e1 = if self.solved.contains(end) {
            self.solved.end(end, direction(lines, last, false)?)
        } else {
            None
        };
        Ok((e0, e1))
    }

    /// Keep what the solved path (heights z at the stations s of its line xy)
    /// leaves at its nodes.
    fn record(
        &mut self,
        py: Python<'_>,
        order: Vec<Step>,
        s: PyReadonlyArray1<'_, f64>,
        z: PyReadonlyArray1<'_, f64>,
        xy: PyReadonlyArray2<'_, f64>,
    ) -> PyResult<()> {
        self.check(&order)?;
        let (s, z) = (s.as_slice()?, z.as_slice()?);
        if s.len() < 2 || xy.shape() != [s.len(), 2] || z.len() != s.len() {
            return Err(PyValueError::new_err("invalid deck profile grid"));
        }
        let xy = xy.as_slice()?;
        let Self { edges, solved } = self;
        py.detach(|| solved.record(edges, &order, s, z, xy));
        Ok(())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_BRANCHES_ABI", 2)?;
    m.add_class::<DeckBranches>()
}
