//! Road-layer index and portal extensions. The layer memo owns the NumPy
//! arrays. Only nearby lines are copied into each portal's local frame.
mod core;

use core::{Portal, Settings, P};
use numpy::ndarray::ShapeBuilder;
use numpy::{PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Obj<'py> = Bound<'py, PyAny>;
const BOUNDS: [&str; 4] = ["minx", "maxx", "miny", "maxy"];

fn array<'py>(a: &Obj<'py>) -> PyResult<Obj<'py>> {
    if a.is_exact_instance_of::<PyArray2<f64>>() {
        Ok(a.clone())
    } else {
        a.py()
            .import("numpy")?
            .call_method1("asarray", (a, "float64"))
    }
}

fn matrix<'py>(v: &Obj<'py>) -> PyResult<PyReadonlyArray2<'py, f64>> {
    let a = v.cast::<PyArray2<f64>>()?;
    if a.shape()[1] != 2 {
        return Err(PyValueError::new_err("portal line needs lon and lat"));
    }
    if a.is_aligned() {
        v.extract()
    } else {
        v.call_method0("copy")?.extract()
    }
}

fn points(v: &Obj<'_>) -> PyResult<Vec<P>> {
    let m = matrix(v)?;
    Ok(m.as_array()
        .rows()
        .into_iter()
        .map(|r| [r[0], r[1]])
        .collect())
}

fn bounds(v: &Obj<'_>) -> PyResult<[f64; 4]> {
    let m = matrix(v)?;
    if m.shape()[0] == 0 {
        return Err(PyValueError::new_err(
            "zero-size array to reduction operation minimum which has no identity",
        ));
    }
    let mut b = [
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::INFINITY,
        f64::NEG_INFINITY,
    ];
    for p in m.as_array().rows() {
        for i in 0..2 {
            if p[i] <= b[2 * i] || p[i].is_nan() {
                b[2 * i] = p[i];
            }
            if p[i] >= b[2 * i + 1] || p[i].is_nan() {
                b[2 * i + 1] = p[i];
            }
        }
    }
    Ok(b)
}

#[pyfunction]
fn portal_roads<'py>(
    py: Python<'py>,
    feats: &Obj<'py>,
    specs: &Obj<'py>,
    ground: &Obj<'py>,
    classes: &Obj<'py>,
    race_on: bool,
    margin: f64,
) -> PyResult<Bound<'py, PyDict>> {
    let parts = PyList::empty(py);
    let (mut ids, mut widths, mut race, mut bb) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    for j in 0..feats.len()? {
        let spec = specs.get_item(j)?;
        if spec.is_none() {
            continue;
        }
        let cls = spec.getattr("cls")?;
        let track = race_on && cls.eq("raceway")?;
        if !classes.contains(&cls)? && !track {
            continue;
        }
        for part in ground.call1((feats, j, "ground"))?.try_iter()? {
            let a = array(&part?)?;
            ids.push(j as i64);
            widths.push(
                spec.getattr("width")?.extract::<f64>()? / 2. + if track { margin } else { 0. },
            );
            race.push(track);
            parts.append(&a)?;
            bb.extend(bounds(&a)?);
        }
    }
    let index = PyDict::new(py);
    index.set_item("j", PyArray1::from_slice(py, &ids))?;
    index.set_item("parts", parts)?;
    let data = PyArray1::from_slice(py, &bb).call_method1("reshape", (-1, 4))?;
    for (j, name) in BOUNDS.iter().enumerate() {
        index.set_item(name, data.get_item((py.Ellipsis(), j))?)?;
    }
    index.set_item("hw", widths)?;
    index.set_item("race", race)?;
    Ok(index)
}

fn nearby(
    portal: &mut Portal,
    index: &Obj<'_>,
    i: i64,
    race_only: bool,
    cfg: &Settings,
) -> PyResult<()> {
    let ids = index
        .get_item("j")?
        .extract::<PyReadonlyArray1<'_, i64>>()?;
    if ids.is_empty() {
        return Ok(());
    }
    let columns = BOUNDS
        .iter()
        .map(|name| index.get_item(name)?.extract::<PyReadonlyArray1<'_, f64>>())
        .collect::<PyResult<Vec<_>>>()?;
    if !ids.is_aligned()
        || columns
            .iter()
            .any(|v| v.len() != ids.len() || !v.is_aligned())
    {
        return Err(PyValueError::new_err("invalid portal index"));
    }
    let views = columns.iter().map(|v| v.as_array()).collect::<Vec<_>>();
    let parts = index.get_item("parts")?;
    let widths = index.get_item("hw")?;
    let race = index.get_item("race")?;
    for (n, &j) in ids.as_array().iter().enumerate() {
        if i == j
            || !portal.near(std::array::from_fn(|c| views[c][n]))
            || (race_only && !race.get_item(n)?.is_truthy()?)
        {
            continue;
        }
        let road = points(&parts.get_item(n)?)?;
        if road.len() < 2 {
            return Err(PyValueError::new_err(
                "zero-size array to reduction operation minimum which has no identity",
            ));
        }
        portal.consider(road, widths.get_item(n)?.extract()?, cfg);
    }
    Ok(())
}

#[pyfunction]
fn portal_crosses(py: Python<'_>, a: &Obj<'_>, b: &Obj<'_>) -> PyResult<bool> {
    if a.len()? < 2 || b.len()? < 2 {
        return Ok(false);
    }
    let (a, b) = (points(&array(a)?)?, points(&array(b)?)?);
    Ok(py.detach(|| core::crosses(&a, &b)))
}

#[pyfunction(signature=(feats,i,parts,tunnel_specs,index,params,continues,end=None))]
fn portal_clear<'py>(
    feats: &Obj<'py>,
    i: i64,
    parts: &Obj<'py>,
    tunnel_specs: &Obj<'py>,
    index: &Obj<'py>,
    params: (f64, f64, f64, bool, f64, f64, f64, f64, f64),
    continues: &Obj<'py>,
    end: Option<(bool, f64, bool)>,
) -> PyResult<Obj<'py>> {
    let py = feats.py();
    if !parts.is_truthy()? {
        return Ok(parts.clone());
    }
    let (shoulder, frame, underpass, race_on, race_max, join, clear, max_extension, grade) = params;
    let cfg = Settings {
        join,
        clear,
        max_extension,
        grade,
    };
    if !max_extension.is_finite() {
        return Err(PyValueError::new_err("invalid portal extension limit"));
    }
    let half = if let Some((_, half, _)) = end {
        half
    } else {
        let spec = tunnel_specs.call1((feats,))?.get_item(i)?;
        if spec.is_none() {
            return Ok(parts.clone());
        }
        spec.getattr("width")?.extract::<f64>()? / 2. + shoulder + frame
    };
    let out = PyList::empty(py);
    for part in parts.try_iter()? {
        let original = array(&part?)?;
        let mut ring = points(&original)?;
        if ring.is_empty() {
            return Err(PyIndexError::new_err(
                "index 0 is out of bounds for axis 0 with size 0",
            ));
        }
        let race_only = if let Some((_, _, race)) = end {
            race
        } else {
            let distance = core::length(&ring);
            if distance <= underpass {
                false
            } else if race_on && distance <= race_max {
                true
            } else {
                out.append(original)?;
                continue;
            }
        };
        // NumPy vstack keeps column-major order when only one point
        // is appended to a column-major ring. A longer addition is C-order.
        let strides = original.cast::<PyArray2<f64>>()?.strides();
        let mut column_major = strides[0].unsigned_abs() < strides[1].unsigned_abs();
        let mut changed = false;
        for start in [true, false] {
            if end.is_some_and(|(first, _, _)| first != start) {
                continue;
            }
            // Consult the current ring, including an extension at the opposite end.
            if ring.len() < 2 {
                return Err(PyIndexError::new_err("tunnel part has no second point"));
            }
            let (tip, back) = if start {
                (0, 1)
            } else {
                (ring.len() - 1, ring.len() - 2)
            };
            if continues
                .call1((
                    feats,
                    PyArray1::from_slice(py, &ring[tip]),
                    PyArray1::from_slice(py, &ring[back]),
                ))?
                .is_truthy()?
            {
                continue;
            }
            let Some(mut portal) = Portal::at(&ring, start, half, &cfg) else {
                continue;
            };
            // The layer memo replays short reads. Ask separately for each
            // eligible end and only after passing the one-metre cutoff.
            nearby(&mut portal, &index.call1((feats,))?, i, race_only, &cfg)?;
            let previous = ring.len();
            changed |= portal.extend(&mut ring, start, &cfg);
            column_major &= ring.len() <= previous + 1;
        }
        if changed {
            let xy = numpy::ndarray::Array2::from_shape_fn(
                (ring.len(), 2).set_f(column_major),
                |(r, c)| ring[r][c],
            );
            out.append(PyArray2::from_array(py, &xy))?;
        } else {
            out.append(original)?;
        }
    }
    Ok(out.into_any())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PORTAL_CLEAR_ABI", 2)?;
    m.add_function(wrap_pyfunction!(portal_roads, m)?)?;
    m.add_function(wrap_pyfunction!(portal_crosses, m)?)?;
    m.add_function(wrap_pyfunction!(portal_clear, m)?)
}
