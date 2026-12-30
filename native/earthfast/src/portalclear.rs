//! Portal extensions over the road-layer index. The layer memo owns the NumPy
//! arrays. Only nearby lines are copied into each portal's local frame. What reads
//! the map (specs, level parts) can wait for a cell: Python asks it (roads.py).
mod core;

use core::{Portal, Settings, P};
use numpy::ndarray::{Array2, ShapeBuilder};
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;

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

/// (min lon, max lon, min lat, max lat) of each line.
#[pyfunction]
fn portal_bounds<'py>(
    py: Python<'py>,
    parts: Vec<Obj<'py>>,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let rows = parts.iter().map(bounds).collect::<PyResult<Vec<_>>>()?;
    Ok(Array2::from_shape_fn((rows.len(), 4), |(i, j)| rows[i][j]).into_pyarray(py))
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

/// Metres along a tunnel part.
#[pyfunction]
fn portal_length(ring: &Obj<'_>) -> PyResult<f64> {
    let ring = points(&array(ring)?)?;
    if ring.is_empty() {
        return Err(PyIndexError::new_err(
            "index 0 is out of bounds for axis 0 with size 0",
        ));
    }
    Ok(core::length(&ring))
}

/// One end of a tunnel part, `half` the width of its portal's face.
#[pyclass]
struct PortalEnd {
    portal: Portal,
    ring: Vec<P>,
    start: bool,
    column_major: bool,
    cfg: Settings,
}

/// None for a part under a metre long.
#[pyfunction]
fn portal_end(
    ring: &Obj<'_>,
    start: bool,
    half: f64,
    params: (f64, f64, f64, f64),
) -> PyResult<Option<PortalEnd>> {
    let (join, clear, max_extension, grade) = params;
    if !max_extension.is_finite() {
        return Err(PyValueError::new_err("invalid portal extension limit"));
    }
    let cfg = Settings {
        join,
        clear,
        max_extension,
        grade,
    };
    let original = array(ring)?;
    let ring = points(&original)?;
    let strides = original.cast::<PyArray2<f64>>()?.strides();
    let column_major = strides[0].unsigned_abs() < strides[1].unsigned_abs();
    Ok(
        Portal::at(&ring, start, half, &cfg).map(|portal| PortalEnd {
            portal,
            ring,
            start,
            column_major,
            cfg,
        }),
    )
}

#[pymethods]
impl PortalEnd {
    /// The part carried on until this end is clear of the roads of `index`
    /// (roads._portal_roads), None where it stays. i: the part's own feature.
    fn clear<'py>(
        &mut self,
        py: Python<'py>,
        index: &Obj<'py>,
        i: i64,
        race_only: bool,
    ) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
        nearby(&mut self.portal, index, i, race_only, &self.cfg)?;
        let mut ring = self.ring.clone();
        if !self.portal.extend(&mut ring, self.start, &self.cfg) {
            return Ok(None);
        }
        // NumPy vstack keeps column-major order when only one point
        // is appended to a column-major ring. A longer addition is C-order.
        let column_major = self.column_major && ring.len() <= self.ring.len() + 1;
        let xy = Array2::from_shape_fn((ring.len(), 2).set_f(column_major), |(r, c)| ring[r][c]);
        Ok(Some(PyArray2::from_array(py, &xy)))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PORTAL_CLEAR_ABI", 3)?;
    m.add_class::<PortalEnd>()?;
    m.add_function(wrap_pyfunction!(portal_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(portal_length, m)?)?;
    m.add_function(wrap_pyfunction!(portal_crosses, m)?)?;
    m.add_function(wrap_pyfunction!(portal_end, m)?)
}
