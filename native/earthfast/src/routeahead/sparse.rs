//! Preserve the map-cell query's host protocols when a scalar f64 scan
//! cannot represent the supplied zoom, padding, shape or floating errors.
use super::core;
use numpy::{PyArray1, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{basic::CompareOp, intern, prelude::*, types::*};

type Obj<'py> = Bound<'py, PyAny>;

fn scalar(value: &Obj<'_>) -> Option<f64> {
    if value.is_exact_instance_of::<PyFloat>() || value.is_exact_instance_of::<PyInt>() {
        value.extract().ok()
    } else {
        None
    }
}

fn ordinary(x: f64) -> bool {
    // Leave non-finite conversions, tiny underflows and very large tile
    // indices to NumPy so seterr and its integer cast behaviour are observed.
    x == 0. || (1e-270..=1e6).contains(&x.abs())
}

fn regular(
    lat: &Obj<'_>,
    lon: &Obj<'_>,
    dy: &Obj<'_>,
    dx: &Obj<'_>,
    z: &Obj<'_>,
) -> Option<Vec<(u32, i64, i64)>> {
    let zoom = z.cast_exact::<PyInt>().ok()?.extract::<u32>().ok()?;
    let dy = scalar(dy)?;
    let dx = scalar(dx)?;
    if zoom > 30 || !ordinary(dy) || !ordinary(dx) {
        return None;
    }
    let la = lat.cast_exact::<PyArray1<f64>>().ok()?;
    let lo = lon.cast_exact::<PyArray1<f64>>().ok()?;
    if !la.is_aligned() || !lo.is_aligned() {
        return None;
    }
    let la = la.try_readonly().ok()?;
    let lo = lo.try_readonly().ok()?;
    let a = la.as_slice().ok()?;
    let b = lo.as_slice().ok()?;
    if a.len() != b.len() {
        return None;
    }
    lat.py().detach(|| {
        if a.iter().chain(b).copied().all(ordinary) {
            Some(core::cells(
                a.iter().copied().zip(b.iter().copied()),
                dy,
                dx,
                zoom,
            ))
        } else {
            None
        }
    })
}

fn steps<'py>(last: &Obj<'py>, first: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = last.py();
    let count = last.sub(first)?.call_method0(intern!(py, "max"))?;
    let stop = py.get_type::<PyInt>().call1((count,))?.add(1)?;
    py.get_type::<PyRange>().call1((stop,))
}

#[pyfunction]
pub(super) fn cells_near_points<'py>(
    py: Python<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    dy: &Obj<'py>,
    dx: &Obj<'py>,
    z: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    // Python evaluates the shift before looking at either coordinate array,
    // including for an empty input. Keep the original zoom object in each key.
    let n = 1i32.into_pyobject(py)?.lshift(z)?;
    let grid = py.import("mapcells")?;
    let np = grid.getattr(intern!(py, "np"))?;
    let flatten = |v: &Obj<'py>| {
        np.call_method1(
            intern!(py, "asarray"),
            (v, np.getattr(intern!(py, "float64"))?),
        )?
        .call_method0(intern!(py, "ravel"))
    };
    let lat = flatten(lat)?;
    let lon = flatten(lon)?;
    if !lat.getattr(intern!(py, "size"))?.is_truthy()? {
        return Ok(PyList::empty(py));
    }
    if let Some(keys) = regular(&lat, &lon, dy, dx, z) {
        return PyList::new(py, keys);
    }

    // Unusual pads can broadcast and provide custom arithmetic. Use the
    // actual array operations in their original order, including mask errors.
    let tile = || grid.getattr(intern!(py, "tile_xy"));
    let south = tile()?.call1((lat.sub(dy)?, lon.sub(dx)?, z))?;
    let north = tile()?.call1((lat.add(dy)?, lon.add(dx)?, z))?;
    let floor = |values: Obj<'py>| {
        np.call_method1(intern!(py, "floor"), (values,))?
            .call_method1(intern!(py, "astype"), (np.getattr(intern!(py, "int64"))?,))
    };
    let row =
        |values: Obj<'py>| np.call_method1(intern!(py, "clip"), (floor(values)?, 0, n.sub(1)?));
    let x0 = floor(south.get_item(0)?)?;
    let x1 = floor(north.get_item(0)?)?;
    let y0 = row(north.get_item(1)?)?;
    let y1 = row(south.get_item(1)?)?;
    let keys = PySet::empty(py)?;
    for col in steps(&x1, &x0)?.try_iter()? {
        let col = col?;
        for row in steps(&y1, &y0)?.try_iter()? {
            let row = row?;
            let in_x = x0.add(&col)?.rich_compare(&x1, CompareOp::Le)?;
            let in_y = y0.add(&row)?.rich_compare(&y1, CompareOp::Le)?;
            let mask = in_x.bitand(in_y)?;
            let xs = x0
                .get_item(&mask)?
                .add(&col)?
                .rem(&n)?
                .call_method0(intern!(py, "tolist"))?;
            let ys = y0
                .get_item(&mask)?
                .add(&row)?
                .call_method0(intern!(py, "tolist"))?;
            for (x, y) in xs.try_iter()?.zip(ys.try_iter()?) {
                keys.add((y?, x?))?;
            }
        }
    }
    let ordered = PyList::new(py, keys.iter())?;
    ordered.sort()?;
    let result = PyList::empty(py);
    for key in ordered.iter() {
        result.append((z, key.get_item(1)?, key.get_item(0)?))?;
    }
    Ok(result)
}
