//! BridgeProfiles' connected decks: `BridgeChain` converts coordinates once and
//! lists its abutments in their original discovery order. Python asks the ground
//! there, which can wait for a download, and hands the heights back.
mod core;

use core::{Chain, Line, Spec, Tie, P};
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::exceptions::{PyIndexError, PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Obj<'py> = Bound<'py, PyAny>;

fn doubles<'py>(a: &Obj<'py>) -> PyResult<Obj<'py>> {
    if a.cast::<PyArray2<f64>>().is_ok() || a.cast::<PyArray1<f64>>().is_ok() {
        return Ok(a.clone());
    }
    a.py()
        .import("numpy")?
        .call_method1("asarray", (a, "float64"))
}

fn matrix<'py>(a: &Obj<'py>) -> PyResult<PyReadonlyArray2<'py, f64>> {
    let m = doubles(a)?;
    if m.cast::<PyArray2<f64>>()?.is_aligned() {
        m.extract()
    } else {
        m.call_method0("copy")?.extract()
    }
}

fn vector(a: &Obj<'_>) -> PyResult<Vec<f64>> {
    let v = doubles(a)?;
    let aligned = if v.cast::<PyArray1<f64>>()?.is_aligned() {
        v
    } else {
        v.call_method0("copy")?
    };
    Ok(aligned
        .extract::<PyReadonlyArray1<'_, f64>>()?
        .as_array()
        .iter()
        .copied()
        .collect())
}

fn lines(values: &Obj<'_>, chain: bool) -> PyResult<Vec<Line>> {
    let mut out = Vec::new();
    for row in values.try_iter()? {
        let row = row?;
        let single = chain && row.cast::<PyArray2<f32>>().is_ok();
        let arr = matrix(&row)?;
        let a = arr.as_array();
        if a.ncols() < 2 {
            return Err(PyValueError::new_err("a bridge line needs x and y"));
        }
        if chain {
            if a.nrows() == 0 {
                return Err(PyIndexError::new_err(
                    "index 0 is out of bounds for axis 0 with size 0",
                ));
            }
            for i in [0, a.nrows() - 1] {
                for x in [a[[i, 0]], a[[i, 1]]] {
                    if x.is_nan() {
                        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
                    }
                    if x.abs() >= (i64::MAX as f64) / 2. {
                        return Err(PyOverflowError::new_err(
                            "bridge endpoint outside join grid",
                        ));
                    }
                }
            }
        }
        out.push(Line::new(
            a.column(0).to_vec(),
            a.column(1).to_vec(),
            single,
        ));
    }
    Ok(out)
}

fn pin_xy(pins: &Obj<'_>) -> PyResult<Vec<P>> {
    if pins.is_none() || pins.is_empty()? {
        return Ok(Vec::new());
    }
    let p = matrix(&doubles(pins)?.call_method1("reshape", (-1, 2))?)?;
    Ok(p.as_array()
        .rows()
        .into_iter()
        .map(|v| [v[0], v[1]])
        .collect())
}

#[pyfunction]
fn bridge_pins<'py>(
    nodes: &Obj<'py>,
    deg: &Obj<'py>,
    pins: &Obj<'py>,
    radius: f64,
) -> PyResult<Obj<'py>> {
    if pins.is_none() || pins.is_empty()? {
        return Ok(deg.clone());
    }
    let pins = pin_xy(pins)?;
    let out = deg.call_method0("copy")?;
    for (i, node) in nodes.try_iter()?.enumerate() {
        let node = node?;
        if out.get_item(i)?.gt(1)?
            && core::pinned(
                [node.get_item(0)?.extract()?, node.get_item(1)?.extract()?],
                &pins,
                radius,
            )
        {
            out.set_item(i, 1)?;
        }
    }
    Ok(out)
}

#[pyfunction]
fn bridge_distances<'py>(
    py: Python<'py>,
    adj: Vec<Vec<(usize, f64)>>,
    seeds: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let seeds: Vec<(usize, f64)> = seeds
        .iter()
        .map(|(k, v)| Ok((k.extract()?, v.extract()?)))
        .collect::<PyResult<_>>()?;
    let n = adj.len();
    if seeds
        .iter()
        .chain(adj.iter().flatten())
        .any(|&(i, _)| i >= n)
    {
        return Err(PyIndexError::new_err("bridge chain node out of bounds"));
    }
    if adj.iter().flatten().any(|&(_, w)| w < 0.) {
        return Err(PyValueError::new_err("negative bridge segment length"));
    }
    let mut d = vec![f64::INFINITY; n];
    crate::underpass::dijkstra(&adj, &seeds, f64::INFINITY, &mut d, &mut Vec::new());
    Ok(PyArray1::from_slice(py, &d))
}

fn profiles<'py>(py: Python<'py>, zs: Vec<Vec<f64>>) -> PyResult<Bound<'py, PyList>> {
    PyList::new(py, zs.into_iter().map(|z| PyArray1::from_slice(py, &z)))
}

#[pyclass]
struct BridgeChain(Chain);

type Edge<'py> = (usize, usize, Obj<'py>);

#[pymethods]
impl BridgeChain {
    #[new]
    fn new(parts: &Obj<'_>, pins: &Obj<'_>, radius: f64) -> PyResult<Self> {
        Ok(Self(Chain::new(
            lines(parts, true)?,
            &pin_xy(pins)?,
            radius,
        )))
    }

    /// The abutments, (n, 2).
    fn ends<'py>(&self, py: Python<'py>) -> Bound<'py, PyArray2<f64>> {
        let Chain { nodes, ends, .. } = &self.0;
        numpy::ndarray::Array2::from_shape_fn((ends.len(), 2), |(i, j)| nodes[ends[i]][j])
            .into_pyarray(py)
    }

    /// Each part's heights from the ground's at the abutments.
    fn heights<'py>(&self, py: Python<'py>, ends: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
        let z = vector(ends)?;
        if z.len() < self.0.ends.len() {
            return Err(PyIndexError::new_err("missing bridge abutment heights"));
        }
        let levels = py.detach(|| self.0.heights(&z));
        profiles(py, levels)
    }

    /// Each part's (start node, end node, arcs), and per abutment the distance
    /// along the chain to every node.
    fn distances<'py>(&self, py: Python<'py>) -> PyResult<(Vec<Edge<'py>>, Bound<'py, PyList>)> {
        let dist = py.detach(|| self.0.distances());
        let edges = self
            .0
            .edges
            .iter()
            .map(|(a, b, line)| {
                let s = if line.single {
                    PyArray1::from_slice(py, &line.s.iter().map(|&v| v as f32).collect::<Vec<_>>())
                        .into_any()
                } else {
                    PyArray1::from_slice(py, &line.s).into_any()
                };
                (*a, *b, s)
            })
            .collect();
        Ok((edges, profiles(py, dist)?))
    }
}

#[pyfunction]
fn bridge_tie<'py>(
    py: Python<'py>,
    parts: &Obj<'py>,
    zs: &Obj<'py>,
    specs: &Obj<'py>,
    measured: &Obj<'py>,
    levelled: &Obj<'py>,
    params: (f64, f64, f64, f64),
    follow: (f64, f64, f64),
) -> PyResult<Bound<'py, PyList>> {
    let mut z = zs
        .try_iter()?
        .map(|row| vector(&row?))
        .collect::<PyResult<Vec<_>>>()?;
    let lines = lines(parts, false)?;
    let mut rules = Vec::with_capacity(lines.len());
    for (i, l) in lines.iter().enumerate() {
        if l.s.len() < 2 {
            rules.push(Spec {
                width: 0.,
                link: false,
                measured: false,
            });
            continue;
        }
        if z.get(i).is_none_or(|v| v.len() < l.s.len()) {
            return Err(PyIndexError::new_err("missing bridge profile heights"));
        }
        let spec = specs.get_item(i)?;
        rules.push(Spec {
            width: spec.getattr("width")?.extract()?,
            link: spec
                .getattr_opt("link")?
                .map(|v| v.is_truthy())
                .transpose()?
                .unwrap_or(false),
            measured: !measured.is_none() && measured.get_item(i)?.is_truthy()?,
        });
    }
    let locked = (0..lines.len())
        .map(|i| {
            if levelled.is_none() || lines[i].s.len() < 2 {
                Ok(false)
            } else {
                levelled.get_item(i)?.is_truthy()
            }
        })
        .collect::<PyResult<Vec<_>>>()?;
    let (join, min_span, grade, measured) = params;
    py.detach(|| {
        let before = z.clone();
        let held = core::tie_ends(
            &lines,
            &mut z,
            &rules,
            &locked,
            Tie {
                join,
                min_span,
                grade,
                measured,
            },
        );
        if held.iter().any(|&h| h) {
            let pts = lines.iter().map(core::Line::points).collect::<Vec<_>>();
            let (touch, meet, step) = follow;
            let next = crate::decks::follow_held(
                &pts,
                &z,
                &before,
                &held,
                [touch, meet, step, grade, min_span],
            );
            for ((row, next), fixed) in z.iter_mut().zip(next).zip(locked) {
                if !fixed {
                    *row = next;
                }
            }
        }
    });
    profiles(py, z)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BRIDGE_CHAIN_ABI", 3)?;
    m.add_function(wrap_pyfunction!(bridge_tie, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_pins, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_distances, m)?)?;
    m.add_class::<BridgeChain>()
}
