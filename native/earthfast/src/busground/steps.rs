//! Reading clean arrays, and the small Python steps both halves share.
use super::*;
use numpy::{PyArray1, PyArray2, PyArrayDyn, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    types::PySlice,
};

/// Below this a coordinate's products stay far from overflow (NumPy would warn there).
pub(super) fn tame(v: f64) -> bool {
    v.abs() < 1e150
}
pub(super) fn tame2(p: Point) -> bool {
    tame(p.0) && tame(p.1)
}

/// The rows of an exact float64 (n, 2) array, any values, any memory layout.
pub(super) fn xy(x: &Obj<'_>) -> Option<Vec<Point>> {
    let a = x.cast_exact::<PyArray2<f64>>().ok()?;
    if !a.is_aligned() || a.shape()[1] != 2 {
        return None;
    }
    let v = a.try_readonly().ok()?;
    Some(
        v.as_array()
            .rows()
            .into_iter()
            .map(|r| Point(r[0], r[1]))
            .collect(),
    )
}

/// xy, with at least one row and only tame values.
pub(super) fn clean(x: &Obj<'_>) -> Option<Vec<Point>> {
    xy(x).filter(|r| !r.is_empty() && r.iter().all(|&p| tame2(p)))
}

/// An exact float64 (2,) array.
pub(super) fn pair(x: &Obj<'_>) -> Option<Point> {
    let a = x.cast_exact::<PyArray1<f64>>().ok()?;
    if !a.is_aligned() || a.len() != 2 {
        return None;
    }
    let v = a.try_readonly().ok()?;
    let v = v.as_array();
    Some(Point(v[0], v[1]))
}

/// The values of an exact float64 (n,) array.
pub(super) fn values(x: &Obj<'_>) -> Option<Vec<f64>> {
    let a = x.cast_exact::<PyArray1<f64>>().ok()?;
    if !a.is_aligned() {
        return None;
    }
    let v = a.try_readonly().ok()?;
    Some(v.as_array().iter().copied().collect())
}

/// A Python float (np.float64 is one) or a plain int a float holds exactly.
pub(super) fn number(x: &Obj<'_>) -> Option<f64> {
    if let Ok(v) = x.cast::<PyFloat>() {
        return Some(v.value());
    }
    let v: i64 = x.cast_exact::<PyInt>().ok()?.extract().ok()?;
    (v.unsigned_abs() < 1 << 53).then_some(v as f64)
}

/// float(x)
pub(super) fn double(x: &Obj<'_>) -> PyResult<f64> {
    match x.cast_exact::<PyFloat>() {
        Ok(v) => Ok(v.value()),
        Err(_) => x.py().get_type::<PyFloat>().call1((x,))?.extract(),
    }
}

pub(super) fn np<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyModule>> {
    py.import(intern!(py, "numpy"))
}
pub(super) fn bs<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyModule>> {
    py.import(intern!(py, "busstations"))
}
pub(super) fn bm<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyModule>> {
    py.import(intern!(py, "busstationmesh"))
}

/// np.asarray(x, float): x itself when it is a float64 array already.
pub(super) fn as_float<'py>(x: &Obj<'py>) -> PyResult<Obj<'py>> {
    if x.cast_exact::<PyArrayDyn<f64>>().is_ok() {
        return Ok(x.clone());
    }
    let py = x.py();
    np(py)?.call_method1(intern!(py, "asarray"), (x, py.get_type::<PyFloat>()))
}

/// x[:, i]
pub(super) fn column<'py>(x: &Obj<'py>, i: usize) -> PyResult<Obj<'py>> {
    x.get_item((PySlice::full(x.py()), i))
}
/// x[from:to]
pub(super) fn cut<'py>(x: &Obj<'py>, from: Option<isize>, to: Option<isize>) -> PyResult<Obj<'py>> {
    let py = x.py();
    x.get_item(py.get_type::<PySlice>().call1((from, to))?)
}

/// dnp.hypot(*v)
pub(super) fn hypot<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = v.py();
    let args = v.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    py.import(intern!(py, "dnp"))?
        .getattr(intern!(py, "hypot"))?
        .call1(PyTuple::new(py, args)?)
}

/// `a, b = x`
pub(super) fn two<'py>(x: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if let Ok(t) = x.cast_exact::<PyTuple>() {
        if t.len() == 2 {
            return Ok((t.get_item(0)?, t.get_item(1)?));
        }
    }
    let mut it = match x.try_iter() {
        Ok(it) => it,
        Err(e)
            if e.is_instance_of::<PyTypeError>(x.py()) && !x.get_type().hasattr("__iter__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                type_name(x)?
            )));
        }
        Err(e) => return Err(e),
    };
    let mut next = |k: usize| {
        it.next().unwrap_or_else(|| {
            Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected 2, got {k})"
            )))
        })
    };
    let got = (next(0)?, next(1)?);
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok(got)
}

/// The type's name as CPython's messages give it: a C type's with its module (numpy.float64).
fn type_name(x: &Obj<'_>) -> PyResult<String> {
    let t = x.get_type();
    let (name, module) = (t.name()?.to_string(), t.module()?.to_string());
    let heap = t.getattr("__flags__")?.extract::<u64>()? & (1 << 9) != 0;
    Ok(if heap || module == "builtins" {
        name
    } else {
        format!("{module}.{name}")
    })
}

/// `x0, y0, x1, y1 = (float(v) for v in box)`
pub(super) fn four(x: &Obj<'_>) -> PyResult<[f64; 4]> {
    let mut it = x.try_iter()?;
    let mut out = [0.0; 4];
    for (k, v) in out.iter_mut().enumerate() {
        let Some(item) = it.next() else {
            return Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected 4, got {k})"
            )));
        };
        *v = double(&item?)?;
    }
    if let Some(item) = it.next() {
        double(&item?)?;
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 4)",
        ));
    }
    Ok(out)
}

/// getattr(st, "group_frame", None) or frame
pub(super) fn frame_of<'py>(st: &Obj<'py>, frame: &Obj<'py>) -> PyResult<Obj<'py>> {
    match st.getattr_opt(intern!(st.py(), "group_frame"))? {
        Some(f) if f.is_truthy()? => Ok(f),
        _ => Ok(frame.clone()),
    }
}
pub(super) use pyo3::intern;
