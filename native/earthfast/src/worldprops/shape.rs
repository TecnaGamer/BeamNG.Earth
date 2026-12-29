//! Geometry at the boundary between map feature rings and tile ownership.
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyTypeError, PyValueError},
    prelude::*,
    types::{PyFloat, PyInt, PyList, PySlice, PyTuple},
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

/// Does the type of v itself define __iter__? getattr would also find the one of its
/// metaclass, which an enum class has and its members do not.
fn has_iterator(v: &Obj<'_>) -> PyResult<bool> {
    for class in v.get_type().getattr("__mro__")?.try_iter()? {
        if class?.getattr("__dict__")?.contains("__iter__")? {
            return Ok(true);
        }
    }
    Ok(false)
}

// Boxes and coordinates usually arrive as tuples. A frame or feature provider
// can also return iterators, for which unpacking consumes at most N+1 values.
pub(super) fn unpack<'py, const N: usize>(v: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut out = std::array::from_fn(|_| v.clone());
    if let Ok(t) = v.cast_exact::<PyTuple>() {
        if t.len() == N {
            for (item, value) in out.iter_mut().zip(t.iter()) {
                *item = value;
            }
            return Ok(out);
        }
    }
    let mut it = match v.try_iter() {
        Ok(it) => it,
        // Python words this error itself when the type has no iterator slot. iter()
        // quotes the type's C name (numpy.float64), which the message repeats.
        Err(err) if err.is_instance_of::<PyTypeError>(v.py()) && !has_iterator(v)? => {
            let text = err.value(v.py()).str()?;
            let name = text
                .to_str()?
                .strip_prefix('\'')
                .and_then(|t| t.strip_suffix("' object is not iterable"));
            return Err(match name {
                Some(name) => {
                    PyTypeError::new_err(format!("cannot unpack non-iterable {name} object"))
                }
                None => err,
            });
        }
        Err(err) => return Err(err),
    };
    for (i, item) in out.iter_mut().enumerate() {
        *item = it.next().ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })??;
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(out)
}
fn as_float(v: Obj<'_>) -> PyResult<f64> {
    v.py().get_type::<PyFloat>().call1((v,))?.extract()
}

// Bounded finite coordinates keep NumPy's overflow and underflow handling on
// the general path. In particular, NaN comparisons go through np.allclose.
fn ordinary(x: f64) -> bool {
    x == 0. || (1e-140..=1e140).contains(&x.abs())
}

fn stack<'py>(
    np: &Obj<'py>,
    e: &Obj<'py>,
    n: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Option<bool>)>> {
    let (Ok(e), Ok(n)) = (
        e.cast_exact::<PyArray1<f64>>(),
        n.cast_exact::<PyArray1<f64>>(),
    ) else {
        return Ok(None);
    };
    let len = e.len();
    if len == 0 || len != n.len() || !e.is_aligned() || !n.is_aligned() {
        return Ok(None);
    }
    // Allocate through NumPy so that allocation failures propagate as MemoryError.
    let a = np
        .call_method1("zeros", ((len, 2),))?
        .cast_into_exact::<PyArray2<f64>>()?;
    if a.shape() != [len, 2] || e.len() != len || n.len() != len || !a.is_aligned() {
        return Ok(None);
    }
    let close = {
        let (Ok(e), Ok(n), Ok(mut out)) = (e.try_readonly(), n.try_readonly(), a.try_readwrite())
        else {
            return Ok(None);
        };
        let Ok(xy) = out.as_slice_mut() else {
            return Ok(None);
        };
        for ((p, &x), &y) in xy.chunks_exact_mut(2).zip(e.as_array()).zip(n.as_array()) {
            p.copy_from_slice(&[x, y]);
        }
        let first = &xy[..2];
        let last = &xy[xy.len() - 2..];
        if len == 1 {
            Some(false)
        } else if first.iter().chain(last).copied().all(ordinary) {
            // np.allclose compares to the magnitude of its second operand.
            Some(
                first
                    .iter()
                    .zip(last)
                    .all(|(&a, &b)| (a - b).abs() <= 1e-8 + 1e-5 * b.abs()),
            )
        } else {
            None
        }
    };
    Ok(Some((a.into_any(), close)))
}

#[pyfunction]
pub(super) fn wp_ring_xy<'py>(
    cx: &Module<'py>,
    feats: &Obj<'py>,
    i: &Obj<'py>,
    frame: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    let parts = feats
        .getattr("parts")?
        .call1((py.get_type::<PyInt>().call1((i,))?,))?;
    if !parts.is_truthy()?
        || !parts.get_item(0)?.is_truthy()?
        || parts.get_item(0)?.get_item(0)?.len()? == 0
    {
        return Ok(None);
    }
    let np = cx.getattr("np")?;
    let dtype = np.getattr("float64")?;
    let ring = np.call_method1("asarray", (parts.get_item(0)?.get_item(0)?, &dtype))?;
    let [e, n] = unpack(
        &cx.getattr("mapgeom")?
            .call_method1("enu_xy", (feats, frame, ring))?,
    )?;
    let (xy, closed) = if let Some(result) = stack(&np, &e, &n)? {
        result
    } else {
        let e = np.call_method1("asarray", (e, &dtype))?;
        let n = np.call_method1("asarray", (n, &dtype))?;
        (
            np.call_method1("column_stack", (PyList::new(py, [e, n])?,))?,
            None,
        )
    };
    let closed = match closed {
        Some(v) => v,
        None => {
            xy.len()? >= 2
                && np
                    .call_method1("allclose", (xy.get_item(0)?, xy.get_item(-1)?))?
                    .is_truthy()?
        }
    };
    let xy = if closed {
        xy.get_item(PySlice::new(py, 0, -1, 1))?
    } else {
        xy
    };
    Ok((xy.len()? > 0).then_some(xy))
}

// Use bounded stack storage for the same pairwise reductions as NumPy.
// Longer or unbounded inputs retain the array protocols.
// Borrow only exact native C-layout arrays. No borrow crosses a Python call.
fn short_ring<T>(xy: &Obj<'_>, limit: usize, reduce: impl FnOnce(&[[f64; 2]]) -> T) -> Option<T> {
    let a = xy.cast_exact::<PyArray2<f64>>().ok()?;
    if !a.is_aligned()
        || !a.is_c_contiguous()
        || a.shape()[1] != 2
        || !(1..=limit).contains(&a.shape()[0])
    {
        return None;
    }
    let ro = a.try_readonly().ok()?;
    let values = ro.as_slice().ok()?;
    if !values.iter().copied().all(ordinary) {
        return None;
    }
    Some(reduce(values.as_chunks::<2>().0))
}
fn column<'py>(xy: &Obj<'py>, axis: usize) -> PyResult<Obj<'py>> {
    xy.get_item((PySlice::full(xy.py()), axis))
}

#[pyfunction]
pub(super) fn wp_centre(_cx: &Module<'_>, xy: &Obj<'_>) -> PyResult<(f64, f64)> {
    if let Some(centre) = short_ring(xy, 128, |points| {
        let mut column = [0.0; 128];
        let mut mean = |axis: usize| {
            for (dst, p) in column.iter_mut().zip(points) {
                *dst = p[axis];
            }
            crate::junctionsnap::np_sum(&column[..points.len()]) / points.len() as f64
        };
        (mean(0), mean(1))
    }) {
        return Ok(centre);
    }
    let mean = |axis| as_float(column(xy, axis)?.call_method0("mean")?);
    Ok((mean(0)?, mean(1)?))
}

#[pyfunction]
pub(super) fn wp_centres<'py>(
    cx: &Module<'py>,
    frame: &Obj<'py>,
    feats: &Obj<'py>,
    rows: &Obj<'py>,
    least: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(cx.py());
    for i in rows.try_iter()? {
        let i = i?;
        let xy = cx.call_method1("_ring_xy", (feats, &i, frame))?;
        if xy.is_none() || xy.len()?.into_pyobject(cx.py())?.lt(least)? {
            continue;
        }
        let [x, y] = unpack(&cx.call_method1("_centre", (xy,))?)?;
        out.append((i, x, y))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn wp_area<'py>(cx: &Module<'py>, xy: &Obj<'py>) -> PyResult<f64> {
    // dnp.dot through length eight folds products from the first one,
    // left to right. Keep the two sums separate, then subtract once.
    if let Some(area) = short_ring(xy, 128, |p| {
        // Above eight, dnp.dot uses NumPy pairwise sums for these vectors.
        // Produce the rotated products directly instead of allocating rolls.
        if p.len() > 8 {
            let mut products = [0.0; 128];
            let mut dot = |axis: usize| {
                let next = p.iter().skip(1).chain(&p[..1]);
                for (dst, (a, b)) in products.iter_mut().zip(p.iter().zip(next)) {
                    *dst = a[axis] * b[1 - axis];
                }
                crate::junctionsnap::np_sum(&products[..p.len()])
            };
            return (dot(0) - dot(1)).abs() * 0.5;
        }
        let next = p.get(1).unwrap_or(&p[0]);
        let mut a = p[0][0] * next[1];
        let mut b = p[0][1] * next[0];
        for i in 1..p.len() {
            let j = (i + 1) % p.len();
            a += p[i][0] * p[j][1];
            b += p[i][1] * p[j][0];
        }
        (a - b).abs() * 0.5
    }) {
        return Ok(area);
    }
    let (x, y) = (column(xy, 0)?, column(xy, 1)?);
    let dnp = cx.getattr("dnp")?;
    let np = cx.getattr("np")?;
    let dot = |a: &Obj<'py>, b: &Obj<'py>| {
        dnp.call_method1("dot", (a, np.call_method1("roll", (b, -1))?))
    };
    Ok(as_float(dot(&x, &y)?.sub(dot(&y, &x)?)?)?.abs() * 0.5)
}

#[pyfunction]
pub(super) fn wp_inside<'py>(
    _cx: &Module<'py>,
    x: &Obj<'py>,
    y: &Obj<'py>,
    box_: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let [x0, y0, x1, y1] = unpack(box_)?;
    // Chained comparisons return the actual scalar, including numpy.bool.
    let lower = x0.rich_compare(x, CompareOp::Le)?;
    if !lower.is_truthy()? {
        return Ok(lower);
    }
    let upper = x.rich_compare(x1, CompareOp::Lt)?;
    if !upper.is_truthy()? {
        return Ok(upper);
    }
    let lower = y0.rich_compare(y, CompareOp::Le)?;
    if !lower.is_truthy()? {
        return Ok(lower);
    }
    y.rich_compare(y1, CompareOp::Lt)
}

// Python's float operators hand back the left operand's NaN, sign included.
// A bare Rust operator may swap its operands.
fn python_float(a: f64, b: f64, op: impl Fn(f64, f64) -> f64) -> f64 {
    if a.is_nan() {
        a
    } else if b.is_nan() {
        b
    } else {
        op(a, b)
    }
}

#[pyfunction]
pub(super) fn wp_local_offset<'py>(
    cx: &Module<'py>,
    yaw_deg: &Obj<'py>,
    ox: &Obj<'py>,
    oy: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let t = if let Ok(yaw) = yaw_deg.cast_exact::<PyFloat>() {
        yaw.value() * (std::f64::consts::PI / 180.)
    } else {
        cx.getattr("math")?
            .call_method1("radians", (yaw_deg,))?
            .extract()?
    };
    // dmath uses these two libm functions, separately.
    let (c, s) = (libm::cos(t), libm::sin(t));
    let mul = |a: &Obj<'py>, b: f64| match a.cast_exact::<PyFloat>() {
        Ok(a) => python_float(a.value(), b, |a, b| a * b).into_bound_py_any(cx.py()),
        Err(_) => a.mul(b),
    };
    let add =
        |a: Obj<'py>, b: Obj<'py>| match (a.cast_exact::<PyFloat>(), b.cast_exact::<PyFloat>()) {
            (Ok(a), Ok(b)) => {
                python_float(a.value(), b.value(), |a, b| a + b).into_bound_py_any(cx.py())
            }
            _ => a.add(b),
        };
    let x = add(mul(ox, c)?, mul(oy, -s)?)?;
    let y = add(mul(ox, s)?, mul(oy, c)?)?;
    (x, y).into_bound_py_any(cx.py())
}

#[pyfunction]
pub(super) fn wp_ll<'py>(
    cx: &Module<'py>,
    frame: &Obj<'py>,
    x: &Obj<'py>,
    y: &Obj<'py>,
) -> PyResult<(f64, f64)> {
    let py = cx.py();
    let np = cx.getattr("np")?;
    let point =
        |v: &Obj<'py>| np.call_method1("array", (PyList::new(py, [v])?, np.getattr("float64")?));
    let convert = frame.getattr("enu_to_geodetic")?;
    let [la, lo, _] =
        unpack(&convert.call1((point(x)?, point(y)?, np.call_method1("zeros", (1,))?))?)?;
    Ok((as_float(la.get_item(0)?)?, as_float(lo.get_item(0)?)?))
}
