//! Map feature callbacks, road clearance and river topology.
mod core;
use self::core::{Grid, Id, Segment, Way};
use numpy::{
    ndarray::Array2, AllowTypeChange, IntoPyArray, PyArray1, PyArray2, PyArrayLike2,
    PyArrayLikeDyn, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PySlice, PyTuple},
};
use std::collections::HashMap;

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

#[derive(Default)]
struct Projection {
    lat: Vec<f64>,
    lon: Vec<f64>,
    parts: Vec<(usize, f64)>,
}

impl Projection {
    fn append(&mut self, line: &Bound<'_, PyAny>, half: f64) -> PyResult<()> {
        if line.len()? < 2 {
            return Ok(());
        }
        let a = line.extract::<PyArrayLike2<'_, f64, AllowTypeChange>>()?;
        let p = a.as_array();
        if p.ncols() < 2 {
            return Err(invalid());
        }
        self.parts.push((p.nrows(), half));
        self.lon.extend(p.column(0));
        self.lat.extend(p.column(1));
        Ok(())
    }

    fn flush(
        &mut self,
        py: Python<'_>,
        frame: &Bound<'_, PyAny>,
        out: &mut Vec<Segment>,
    ) -> PyResult<()> {
        if self.parts.is_empty() {
            return Ok(());
        }
        let lat = std::mem::take(&mut self.lat);
        let lon = std::mem::take(&mut self.lon);
        let up = vec![0.; lat.len()];
        let enu = frame.call_method1(
            "geodetic_to_enu",
            (
                lat.into_pyarray(py),
                lon.into_pyarray(py),
                up.into_pyarray(py),
            ),
        )?;
        let x = enu.get_item(0)?;
        let y = enu.get_item(1)?;
        let e = x.extract::<PyArrayLikeDyn<'_, f64, AllowTypeChange>>()?;
        let n = y.extract::<PyArrayLikeDyn<'_, f64, AllowTypeChange>>()?;
        let axis = |v: &PyArrayLikeDyn<'_, f64, AllowTypeChange>| {
            v.as_array().iter().copied().collect::<Vec<_>>()
        };
        if let (Ok(x), Ok(y)) = (e.as_slice(), n.as_slice()) {
            core::append_segments(out, &self.parts, x, y)
        } else {
            core::append_segments(out, &self.parts, &axis(&e), &axis(&n))
        }
        .ok_or_else(invalid)?;
        self.parts.clear();
        Ok(())
    }
}

#[pyfunction]
fn river_road_segments<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    features: &Bound<'py, PyAny>,
    ground: &Bound<'py, PyAny>,
    widths: HashMap<String, f64>,
    batch: bool,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let mut out = Vec::new();
    let mut project = Projection::default();
    for f in features.try_iter()? {
        let f = f?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let classes = f.getattr("attrs")?.call_method1("get", ("class",))?;
        if classes.is_none() {
            continue;
        }
        for i in 0..f.len()? {
            let class = classes.get_item(i)?.str()?;
            let Some(&hw) = widths.get(class.to_str()?) else {
                continue;
            };
            for part in ground.call1((&f, i))?.try_iter()? {
                project.append(&part?, hw)?;
                if !batch {
                    project.flush(py, frame, &mut out)?;
                }
            }
        }
        // Standard ENU frames can project every vertex in a map cell at
        // once. Preserve per-part callbacks for custom frames.
        project.flush(py, frame, &mut out)?;
    }
    Ok(Array2::from_shape_vec((out.len(), 5), out.into_flattened())
        .map_err(|_| invalid())?
        .into_pyarray(py))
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
    m.add_function(wrap_pyfunction!(river_road_segments, m)?)?;
    m.add_function(wrap_pyfunction!(river_chains, m)?)
}
