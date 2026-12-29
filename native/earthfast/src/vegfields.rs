//! Map feature and item column adapters for planted rows.
mod core;
mod geometry;
use core::{Cell, Mask, Point, Rules};
use geometry::Field;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::HashSet;

type Column<'py, T> = Bound<'py, PyArray1<T>>;
type Rows<'py> = (
    Column<'py, f64>,
    Column<'py, f64>,
    Column<'py, f32>,
    Column<'py, f32>,
    Column<'py, f32>,
    Column<'py, f32>,
    Column<'py, f64>,
    Column<'py, bool>,
);

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_FIELDS_ABI", 2)?;
    m.add_function(wrap_pyfunction!(veg_fields, m)?)?;
    m.add_function(wrap_pyfunction!(veg_orchard_axis, m)?)?;
    m.add_function(wrap_pyfunction!(veg_field_key, m)?)
}

#[pyfunction]
fn veg_field_key(id: &str) -> u64 {
    core::field_key(id)
}

#[pyfunction]
fn veg_orchard_axis(points: PyReadonlyArray2<'_, f64>) -> PyResult<[f64; 2]> {
    Ok(core::axis(&vertices(&points)?, crate::py_hypot))
}

fn vertices(r: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<Point>> {
    if r.shape()[1] != 2 {
        return Err(PyValueError::new_err("expected a two-column field ring"));
    }
    Ok(r.as_array()
        .rows()
        .into_iter()
        .map(|row| [row[0], row[1]])
        .collect())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_fields<'py>(
    py: Python<'py>,
    indices: PyReadonlyArray1<'py, i64>,
    ids: Option<&Bound<'py, PyAny>>,
    rings: &Bound<'py, PyAny>,
    phase: Option<&Bound<'py, PyAny>>,
    spacing: (f64, f64, f64),
    limits: (f64, usize, usize),
    blocked: Option<PyReadonlyArray2<'py, bool>>,
    geo: Option<[f64; 4]>,
    bounds: Option<[f64; 4]>,
    olive: Option<&Bound<'py, PyAny>>,
) -> PyResult<Option<Rows<'py>>> {
    let (along, across, furrow) = spacing;
    let (min_area, poly_max, cell_max) = limits;
    if !(along > 0. && across > 0.) {
        return Err(PyValueError::new_err("expected positive field spacing"));
    }
    let rules = Rules {
        farm: phase.is_some(),
        along,
        across,
        furrow,
        min_area,
        poly_max,
    };
    let mask = match (blocked.as_ref(), geo) {
        (Some(m), Some(geo)) if m.is_c_contiguous() => Some(Mask {
            data: m.as_slice()?,
            width: m.shape()[1],
            geo,
        }),
        (None, None) => None,
        (Some(m), None) if !m.as_slice()?.contains(&true) => None,
        _ => {
            return Err(PyValueError::new_err(
                "expected a row-major mask and field grid",
            ))
        }
    };
    let mut seen = HashSet::new();
    let mut cell = Cell::new(cell_max);
    for &i in indices.as_slice()? {
        let fid = match ids {
            Some(a) => a.get_item(i)?,
            None => i.into_pyobject(py)?.into_any(),
        };
        let id = fid.str()?.to_string();
        let key = core::field_key(&id);
        if !seen.insert(id) {
            continue;
        }
        let parts = rings.call1((i,))?;
        let rings = parts.extract::<Vec<PyReadonlyArray2<'_, f64>>>()?;
        let Some((outer, rest)) = rings.split_first() else {
            continue;
        };
        if outer.shape()[0] < 3 {
            continue;
        }
        let outer = vertices(outer)?;
        let holes = if rules.farm {
            Vec::new()
        } else {
            rest.iter()
                .filter(|r| r.shape()[0] >= 3)
                .map(vertices)
                .collect::<PyResult<_>>()?
        };
        let Some(field) = Field::new(&outer, holes, rules) else {
            continue;
        };
        let offset = if let Some(cb) = phase {
            let xy = Array2::from_shape_fn((field.xy.len(), 2), |(j, k)| field.xy[j][k]);
            cb.call1((fid, xy.into_pyarray(py)))?.extract()?
        } else {
            0.
        };
        cell.olive = match olive {
            Some(flags) => flags.get_item(i)?.is_truthy()?,
            None => false,
        };
        py.detach(|| field.plant(rules, key, offset, mask.as_ref(), bounds, &mut cell));
    }
    let items = cell.finish();
    if items.is_empty() {
        return Ok(None);
    }
    macro_rules! column {
        ($($expr:tt)+) => {
            items.iter().map(|item|item.$($expr)+).collect::<Vec<_>>().into_pyarray(py)
        }
    }
    Ok(Some((
        column!(pos[0]),
        column!(pos[1]),
        column!(height),
        column!(radius),
        column!(rank),
        column!(yaw),
        column!(choice),
        column!(olive),
    )))
}
