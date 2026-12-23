//! Geometry of Web Mercator map cells. Keep the Python operation order and use
//! the same deterministic libm as mapcells::cell_xy for the inverse projection.
use pyo3::{exceptions::PyValueError, intern, prelude::*, types::*, IntoPyObjectExt};

type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

#[inline]
fn latitude(y: f64, n: f64) -> f64 {
    let p = std::f64::consts::PI * (1.0 - 2.0 * y / n);
    libm::atan(libm::sinh(p)).to_degrees()
}

#[inline]
fn longitude(x: f64, n: f64) -> f64 {
    x / n * 360.0 - 180.0
}

// Limit integer conversion to values for which a half step is exact.
// Keep large integers and overloaded operators on the host numeric protocol.
fn small_int(v: &Obj<'_>) -> Option<i64> {
    if !v.is_exact_instance_of::<PyInt>() {
        return None;
    }
    let i = v.extract::<i64>().ok()?;
    (i.unsigned_abs() < 1 << 52).then_some(i)
}

fn coordinate(v: &Obj<'_>) -> Option<f64> {
    if let Ok(f) = v.cast_exact::<PyFloat>() {
        Some(f.value())
    } else {
        small_int(v).map(|i| i as f64)
    }
}

#[pyfunction]
pub(super) fn cg_lat_of<'py>(cx: &Module<'py>, yf: &Obj<'py>, n: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let (Some(y), Some(d)) = (coordinate(yf), coordinate(n)) {
        if d != 0.0 {
            return latitude(y, d).into_bound_py_any(py);
        }
    }
    let math = cx.getattr(intern!(py, "math"))?;
    let degrees = math.getattr(intern!(py, "degrees"))?;
    let dm = cx.getattr(intern!(py, "dmath"))?;
    let atan = dm.getattr(intern!(py, "atan"))?;
    let sinh = dm.getattr(intern!(py, "sinh"))?;
    let pi = math.getattr(intern!(py, "pi"))?;
    let t = PyFloat::new(py, 2.0).as_any().mul(yf)?.div(n)?;
    let p = pi.mul(PyFloat::new(py, 1.0).as_any().sub(t)?)?;
    degrees.call1((atan.call1((sinh.call1((p,))?,))?,))
}

#[pyfunction]
pub(super) fn cg_lon_of<'py>(cx: &Module<'py>, x: &Obj<'py>, n: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let (Some(x), Some(d)) = (coordinate(x), coordinate(n)) {
        if d != 0.0 {
            return longitude(x, d).into_bound_py_any(cx.py());
        }
    }
    x.div(n)?.mul(360.0)?.sub(180.0)
}

#[pyfunction]
pub(super) fn cg_n<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    1i32.into_bound_py_any(py)?
        .lshift(key.getattr(intern!(py, "z"))?)
}

// A plain CellKey is a tuple of (zoom, column, row). Subclasses can
// override n or center, so their attributes must be read in call order.
fn tile(cx: &Module<'_>, key: &Obj<'_>) -> PyResult<Option<(f64, f64, f64)>> {
    let py = cx.py();
    if !key.get_type().is(&cx.getattr(intern!(py, "CellKey"))?) {
        return Ok(None);
    }
    let Ok(t) = key.cast::<PyTuple>() else {
        return Ok(None);
    };
    if t.len() != 3 {
        return Ok(None);
    }
    let z = small_int(&t.get_item(0)?);
    let x = small_int(&t.get_item(1)?);
    let y = small_int(&t.get_item(2)?);
    Ok(match (z, x, y) {
        (Some(z @ 0..=30), Some(x), Some(y)) => Some(((1u32 << z) as f64, x as f64, y as f64)),
        _ => None,
    })
}

#[pyfunction]
pub(super) fn cg_bounds<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let Some((n, x, y)) = tile(cx, key)? {
        return (
            longitude(x, n),
            latitude(y + 1.0, n),
            longitude(x + 1.0, n),
            latitude(y, n),
        )
            .into_bound_py_any(py);
    }
    let n = key.getattr(intern!(py, "n"))?;
    let x = intern!(py, "x");
    let y = intern!(py, "y");
    let lat = intern!(py, "_lat_of");
    let west = key.getattr(x)?.div(&n)?.mul(360.0)?.sub(180.0)?;
    let south = cx.getattr(lat)?.call1((key.getattr(y)?.add(1)?, &n))?;
    let east = key.getattr(x)?.add(1)?.div(&n)?.mul(360.0)?.sub(180.0)?;
    let north = cx.getattr(lat)?.call1((key.getattr(y)?, n))?;
    (west, south, east, north).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn cg_center<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if let Some((n, x, y)) = tile(cx, key)? {
        return (latitude(y + 0.5, n), longitude(x + 0.5, n)).into_bound_py_any(py);
    }
    let n = key.getattr(intern!(py, "n"))?;
    let lat = cx
        .getattr(intern!(py, "_lat_of"))?
        .call1((key.getattr(intern!(py, "y"))?.add(0.5)?, &n))?;
    let lon = key
        .getattr(intern!(py, "x"))?
        .add(0.5)?
        .div(n)?
        .mul(360.0)?
        .sub(180.0)?;
    (lat, lon).into_bound_py_any(py)
}

fn center_lat<'py>(point: &Obj<'py>) -> PyResult<Obj<'py>> {
    let mut it = point.try_iter()?;
    let missing =
        |n| PyValueError::new_err(format!("not enough values to unpack (expected 2, got {n})"));
    let lat = it.next().transpose()?.ok_or_else(|| missing(0))?;
    let _lon = it.next().transpose()?.ok_or_else(|| missing(1))?;
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok(lat)
}

#[pyfunction]
pub(super) fn cg_size_m<'py>(cx: &Module<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let circ = intern!(py, "EARTH_CIRC");
    if let Some((n, _, y)) = tile(cx, key)? {
        let lat = latitude(y + 0.5, n);
        let earth = cx.getattr(circ)?;
        if let Ok(f) = earth.cast_exact::<PyFloat>() {
            let edge = PyFloat::new(py, f.value() / n * libm::cos(lat.to_radians()));
            return (&edge, &edge).into_bound_py_any(py);
        }
    }
    let lat = center_lat(&key.call_method0(intern!(py, "center"))?)?;
    let size = cx.getattr(circ)?.div(key.getattr(intern!(py, "n"))?)?;
    let cos = cx
        .getattr(intern!(py, "dmath"))?
        .getattr(intern!(py, "cos"))?;
    let rad = cx
        .getattr(intern!(py, "math"))?
        .call_method1(intern!(py, "radians"), (lat,))?;
    let edge = size.mul(cos.call1((rad,))?)?;
    (&edge, &edge).into_bound_py_any(py)
}
