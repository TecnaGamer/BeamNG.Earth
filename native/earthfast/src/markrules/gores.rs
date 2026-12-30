//! Broken road lines and the ramp gores' projections (markings.gores). Keep station generation on
//! dnp.interp and use the same deterministic hypot for segment projection.
use crate::dm::Dm;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    intern,
    prelude::*,
    types::{PyFloat, PyList, PySlice, PyTuple},
    IntoPyObjectExt,
};
type Obj<'a> = Bound<'a, PyAny>;
type Ctx<'a> = Bound<'a, PyModule>;
fn array64<'a>(np: &Obj<'a>, v: &Obj<'a>) -> PyResult<Obj<'a>> {
    np.call_method1(
        intern!(np.py(), "asarray"),
        (v, np.getattr(intern!(np.py(), "float64"))?),
    )
}
fn prefix(py: Python<'_>, n: i32) -> PyResult<Obj<'_>> {
    py.get_type::<PySlice>().call1((n,))
}
fn number(v: &Obj<'_>) -> PyResult<f64> {
    v.py().get_type::<PyFloat>().call1((v,))?.extract()
}
fn hypot<'a>(cx: &Ctx<'a>, pairs: &Obj<'a>) -> PyResult<Obj<'a>> {
    let py = cx.py();
    let args = py.get_type::<PyTuple>().call1((pairs.getattr("T")?,))?;
    cx.getattr(intern!(py, "dnp"))?
        .getattr(intern!(py, "hypot"))?
        .call1(args.cast_into::<PyTuple>()?)
}

#[pyfunction]
pub(super) fn mk_dashes<'a>(
    cx: &Ctx<'a>,
    pts: &Obj<'a>,
    pattern: &Obj<'a>,
    phase: &Obj<'a>,
) -> PyResult<Obj<'a>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let wide = np.call_method1("shape", (pts,))?.get_item(1)?.ge(3)?;
    let line =
        array64(&np, pts)?.get_item((PySlice::full(py), prefix(py, if wide { 3 } else { 2 })?))?;
    let line = if wide {
        line
    } else {
        np.getattr("c_")?
            .get_item((line, np.call_method1("zeros", (pts.len()?,))?))?
    };
    let line = np.call_method1("ascontiguousarray", (line,))?;
    let out = PyList::empty(py);
    if line.len()? >= 2 {
        let fast = cx.getattr(intern!(py, "fast"))?;
        fast.call_method1("require", (93, "dash_pieces"))?;
        let data = fast.getattr("_ef")?.call_method1(
            "dash_pieces",
            (
                line,
                number(&pattern.get_item(0)?)?,
                number(&pattern.get_item(1)?)?,
                number(phase)?,
            ),
        )?;
        let points = data.get_item(0)?;
        let starts = data.get_item(1)?;
        let mut previous = None;
        for i in starts.try_iter()? {
            let b = i?.extract::<isize>()?;
            if let Some(a) = previous {
                if b - a >= 2 {
                    out.append(points.get_item(PySlice::new(py, a, b, 1))?)?;
                }
            }
            previous = Some(b);
        }
    }
    Ok(out.into_any())
}

// The ramp search projects hundreds of points against the same line. Avoid
// a set of temporary arrays proportional to road length for every point.
fn nearest_f64(poly: &Obj<'_>, pt: &Obj<'_>) -> Option<([f64; 2], f64)> {
    let line = poly.cast_exact::<PyArray2<f64>>().ok()?;
    let point = pt.cast_exact::<PyArray1<f64>>().ok()?;
    if !line.is_aligned()
        || !point.is_aligned()
        || line.shape()[1] < 2
        || line.shape()[0] < 2
        || point.len() < 2
    {
        return None;
    }
    let l = line.try_readonly().ok()?;
    let p = point.try_readonly().ok()?;
    let l = l.as_array();
    let p = p.as_array();
    let (x, y) = (p[0], p[1]);
    let mut hit = None;
    for i in 1..l.nrows() {
        let (a, b) = (l[[i - 1, 0]], l[[i - 1, 1]]);
        let (dx, dy) = (l[[i, 0]] - a, l[[i, 1]] - b);
        let len = dx * dx + dy * dy;
        if !len.is_finite() {
            return None;
        }
        let t = (((x - a) * dx + (y - b) * dy) / len.max(1e-12)).clamp(0., 1.);
        let q = [a + t * dx, b + t * dy];
        let distance = (q[0] - x).dhypot(q[1] - y);
        if !distance.is_finite() {
            return None;
        }
        if hit.is_none_or(|(_, best)| distance < best) {
            hit = Some((q, distance));
        }
    }
    hit
}

#[pyfunction]
pub(super) fn mk_nearest<'a>(cx: &Ctx<'a>, poly: &Obj<'a>, pt: &Obj<'a>) -> PyResult<Obj<'a>> {
    let py = cx.py();
    if let Some((q, d)) = nearest_f64(poly, pt) {
        return (PyArray1::from_slice(py, &q), d).into_bound_py_any(py);
    }
    // NumPy's promotion rules and exceptions apply to all other inputs.
    let np = cx.getattr(intern!(py, "np"))?;
    let xy = prefix(py, 2)?;
    let a = poly.get_item((prefix(py, -1)?, &xy))?;
    let b = poly.get_item((PySlice::new(py, 1, isize::MAX, 1), &xy))?;
    let ab = b.sub(&a)?;
    let len = np.call_method1("maximum", (ab.mul(&ab)?.call_method1("sum", (1,))?, 1e-12))?;
    let t = pt
        .get_item(&xy)?
        .sub(&a)?
        .mul(&ab)?
        .call_method1("sum", (1,))?
        .div(len)?;
    let t = np.call_method1("clip", (t, 0, 1))?;
    let q = a.add(t.get_item((PySlice::full(py), py.None()))?.mul(ab)?)?;
    let d = hypot(cx, &q.sub(pt.get_item(&xy)?)?)?;
    let k = np.call_method1("argmin", (&d,))?;
    (q.get_item(&k)?, number(&d.get_item(&k)?)?).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn mk_resample<'a>(cx: &Ctx<'a>, pts: &Obj<'a>, step: &Obj<'a>) -> PyResult<Obj<'a>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let all = PySlice::full(py);
    let diff = np.call_method1("diff", (pts.get_item((&all, prefix(py, 2)?))?, 1, 0))?;
    let seg = hypot(cx, &diff)?;
    let s = np
        .getattr("r_")?
        .get_item((0., np.call_method1("cumsum", (seg,))?))?;
    let end = s.get_item(-1)?;
    if end.lt(step)? {
        return (pts.call_method0("copy")?, s).into_bound_py_any(py);
    }
    let t = np.call_method1("arange", (0., end, step))?;
    let channels = PyList::empty(py);
    let dnp = cx.getattr(intern!(py, "dnp"))?;
    for c in 0..3 {
        channels.append(dnp.call_method1("interp", (&t, &s, pts.get_item((&all, c))?))?)?;
    }
    (np.call_method1("stack", (channels, 1))?, t).into_bound_py_any(py)
}
