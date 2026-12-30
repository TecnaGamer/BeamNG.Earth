//! Road clearance and river topology.
mod core;
use self::core::{Grid, Id, Way};
use numpy::{
    AllowTypeChange, IntoPyArray, PyArray1, PyArrayLike2, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PySlice, PyTuple},
};

type Array<'py> = PyReadonlyArray2<'py, f64>;
type Row<'py> = (Bound<'py, PyAny>, String, Bound<'py, PyAny>);
type Chain<'py> = (Bound<'py, PyTuple>, String, Bound<'py, PyAny>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid river geometry or road grid")
}

fn rows<'a, const N: usize>(a: &'a Array<'_>) -> PyResult<&'a [[f64; N]]> {
    if a.shape()[1] != N || !a.is_c_contiguous() {
        return Err(invalid());
    }
    Ok(a.as_slice()?.as_chunks::<N>().0)
}

#[pyclass(module = "earthfast", frozen)]
struct RiverRoadGrid(Grid);

#[pymethods]
impl RiverRoadGrid {
    #[new]
    fn new(py: Python<'_>, segs: Array<'_>, step: f64) -> PyResult<Self> {
        let s = rows(&segs)?;
        py.detach(|| Grid::build(s, step))
            .map(Self)
            .ok_or_else(invalid)
    }

    fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        // Recreate insertion order independently of the Rust hash seed.
        let mut rows: Vec<_> = self.0.snapshot().into_iter().collect();
        rows.sort_unstable_by_key(|(cell, ids)| (ids[0], *cell));
        let out = PyDict::new(py);
        for (k, v) in rows {
            out.set_item(k, v)?;
        }
        Ok(out)
    }

    fn distances<'py>(
        &self,
        py: Python<'py>,
        segs: Array<'py>,
        points: Array<'py>,
        radius: f64,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let (s, p) = (rows(&segs)?, rows(&points)?);
        let d = py
            .detach(|| self.0.distances(s, p, radius, libm::hypot))
            .ok_or_else(invalid)?;
        Ok(d.into_pyarray(py))
    }
}

#[pyfunction]
fn river_chains<'py>(
    py: Python<'py>,
    ways: Vec<Row<'py>>,
    concatenate: &Bound<'py, PyAny>,
) -> PyResult<Vec<Chain<'py>>> {
    let mut keys = Vec::with_capacity(ways.len());
    for (id, kind, line) in &ways {
        let id = if let Ok(s) = id.extract::<String>() {
            Id::Name(s)
        } else {
            Id::Number(id.extract()?)
        };
        let a = line.extract::<PyArrayLike2<'_, f64, AllowTypeChange>>()?;
        let p = a.as_array();
        if p.nrows() == 0 || p.ncols() < 2 {
            return Err(invalid());
        }
        let point = |i: usize| [p[[i, 0]], p[[i, 1]]];
        keys.push(Way {
            id,
            kind: kind.clone(),
            first: point(0),
            last: point(p.nrows() - 1),
        });
    }
    let plan = py.detach(|| core::chains(&keys));
    let tail = PySlice::new(py, 1, isize::MAX, 1);
    let mut out = Vec::with_capacity(plan.len());
    for (chain, original) in plan {
        let ids = PyTuple::new(py, chain.iter().map(|&i| &ways[i].0))?;
        let first = &ways[chain[0]];
        let coords = if original {
            first.2.clone()
        } else {
            // Use the caller's array dtype/promotion even on mixed lines.
            let mut pieces = Vec::with_capacity(chain.len());
            pieces.push(first.2.clone());
            for &i in chain.iter().skip(1) {
                pieces.push(ways[i].2.get_item(&tail)?);
            }
            concatenate.call1((pieces,))?
        };
        out.push((ids, first.1.clone(), coords));
    }
    Ok(out)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RIVER_INDEX_ABI", 1)?;
    m.add_class::<RiverRoadGrid>()?;
    m.add_function(wrap_pyfunction!(river_chains, m)?)
}
