//! The same steps by NumPy's own operations, for arrays the f64 kernels do not take: an empty or
//! oddly shaped path, another dtype, a value that is not finite. NumPy's errors, warnings, result
//! types and NaN signs are what the station's callers see there.
use super::*;
use pyo3::types::PySlice;

pub(super) fn finite(p: P) -> bool {
    p[0].is_finite() && p[1].is_finite()
}

fn np<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyModule>> {
    py.import(intern!(py, "numpy"))
}

fn dnp<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyModule>> {
    py.import(intern!(py, "dnp"))
}

fn slice<'py>(x: &Obj<'py>, from: isize, to: isize) -> PyResult<Obj<'py>> {
    x.get_item(PySlice::new(x.py(), from, to, 1))
}

fn column<'py>(x: &Obj<'py>, i: usize) -> PyResult<Obj<'py>> {
    x.get_item((PySlice::full(x.py()), i))
}

/// float(x)
pub(super) fn double(x: &Obj<'_>) -> PyResult<f64> {
    match x.cast_exact::<PyFloat>() {
        Ok(v) => Ok(v.value()),
        Err(_) => x.py().get_type::<PyFloat>().call1((x,))?.extract(),
    }
}

/// The rows of a float64 (N, 2) array with N > 0 and only finite values, in any memory layout.
pub(super) fn clean(x: &Obj<'_>) -> Option<Vec<P>> {
    let a = x.cast_exact::<PyArray2<f64>>().ok()?;
    if !a.is_aligned() || a.shape()[1] != 2 || a.shape()[0] == 0 {
        return None;
    }
    let v = a.try_readonly().ok()?;
    let rows: Vec<P> = v
        .as_array()
        .rows()
        .into_iter()
        .map(|r| [r[0], r[1]])
        .collect();
    rows.iter().all(|&p| finite(p)).then_some(rows)
}

/// dnp.hypot(*v)
fn hypot<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = v.py();
    let args = v.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    dnp(py)?
        .getattr(intern!(py, "hypot"))?
        .call1(PyTuple::new(py, args)?)
}

pub(super) fn unit<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    let v = as_float(v)?;
    let length = double(&hypot(&v)?)?;
    if length > 1e-9 {
        v.div(length)
    } else {
        Ok(array(v.py(), [1.0, 0.0]))
    }
}

pub(super) fn reading<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    let t = unit(v)?;
    let x = t.get_item(0)?;
    if x.lt(-1e-9)? || (x.abs()?.le(1e-9)? && t.get_item(1)?.lt(0)?) {
        t.neg()
    } else {
        Ok(t)
    }
}

/// a - b
pub(super) fn minus(py: Python<'_>, a: P, b: P) -> PyResult<P> {
    if finite(a) && finite(b) {
        Ok(sub(a, b))
    } else {
        point(&array(py, a).sub(array(py, b))?)
    }
}

pub(super) fn dot(py: Python<'_>, a: P, b: P) -> PyResult<f64> {
    if finite(a) && finite(b) {
        Ok(geo::dot(a, b))
    } else {
        double(&dnp(py)?.call_method1("dot", (array(py, a), array(py, b)))?)
    }
}

/// c + t * a
pub(super) fn plus(py: Python<'_>, c: P, t: P, a: f64) -> PyResult<P> {
    if finite(c) && finite(t) && a.is_finite() {
        Ok(add(c, mul(t, a)))
    } else {
        point(&array(py, c).add(array(py, t).mul(a)?)?)
    }
}

type Four<'py> = [Obj<'py>; 4];
fn corner_arrays<'py>(py: Python<'py>, bay: &Body) -> PyResult<Four<'py>> {
    let (c, t, n) = (array(py, bay.c), array(py, bay.t), array(py, bay.n));
    let a = c.sub(t.mul(bay.length)?.div(2)?)?;
    let b = c.add(t.mul(bay.length)?.div(2)?)?;
    let h = n.mul(bay.width)?.div(2)?;
    Ok([a.sub(&h)?, b.sub(&h)?, a.add(&h)?, b.add(&h)?])
}

pub(super) fn corners(py: Python<'_>, bay: &Body) -> PyResult<Quad> {
    let [a, b, c, d] = corner_arrays(py, bay)?;
    Ok([point(&a)?, point(&b)?, point(&c)?, point(&d)?])
}

pub(super) fn samples(py: Python<'_>, bay: &Body) -> PyResult<[P; 12]> {
    let [a, b, c, d] = corner_arrays(py, bay)?;
    let half = |a: &Obj<'_>, b: &Obj<'_>| point(&a.add(b)?.div(2)?);
    let quarter = || array(py, bay.t).mul(bay.length)?.div(4);
    let centre = array(py, bay.c);
    Ok([
        point(&a)?,
        point(&b)?,
        point(&c)?,
        point(&d)?,
        half(&a, &b)?,
        half(&c, &d)?,
        half(&a, &c)?,
        half(&b, &d)?,
        bay.c,
        point(&a.add(&b)?.add(&c)?.add(&d)?.div(4)?)?,
        point(&centre.add(quarter()?)?)?,
        point(&centre.sub(quarter()?)?)?,
    ])
}

/// t * a + n * b
pub(super) fn combine(py: Python<'_>, t: P, a: f64, n: P, b: f64) -> PyResult<P> {
    if finite(t) && finite(n) && a.is_finite() && b.is_finite() {
        Ok(add(mul(t, a), mul(n, b)))
    } else {
        point(&array(py, t).mul(a)?.add(array(py, n).mul(b)?)?)
    }
}

/// The path with its first row again at the end.
pub(super) fn closed<'py>(rows: &Obj<'py>, head: &Obj<'py>) -> PyResult<Obj<'py>> {
    np(rows.py())?.call_method1("vstack", ((rows, slice(head, 0, 1)?),))
}

pub(super) fn nearest<'py>(pts: &Obj<'py>, p: P) -> PyResult<(f64, Obj<'py>, Obj<'py>)> {
    let py = pts.py();
    let np = np(py)?;
    let (a, b) = (slice(pts, 0, -1)?, slice(pts, 1, isize::MAX)?);
    let ab = b.sub(&a)?;
    let ab2 = np.call_method1("maximum", (ab.mul(&ab)?.call_method1("sum", (1,))?, 1e-9))?;
    let [x, y] = p.map(|v| PyFloat::new(py, v));
    let dx = x.sub(column(&a, 0)?)?.mul(column(&ab, 0)?)?;
    let dy = y.sub(column(&a, 1)?)?.mul(column(&ab, 1)?)?;
    let t = np.call_method1("clip", (dx.add(dy)?.div(ab2)?, 0.0, 1.0))?;
    let q = a.add(ab.mul(t.get_item((PySlice::full(py), py.None()))?)?)?;
    let gap = (column(&q, 0)?.sub(x)?, column(&q, 1)?.sub(y)?);
    let d = dnp(py)?.call_method1(intern!(py, "hypot"), gap)?;
    let k = np
        .call_method1("argmin", (&d,))?
        .call_method0("__int__")?
        .extract::<usize>()?;
    Ok((
        double(&d.get_item(k)?)?,
        q.get_item(k)?,
        unit(&ab.get_item(k)?)?,
    ))
}

/// Python's min and max of two values keep the first unless the second is truly past it.
fn lower<'py>(a: Obj<'py>, b: Obj<'py>) -> PyResult<Obj<'py>> {
    Ok(if b.lt(&a)? { b } else { a })
}
fn upper<'py>(a: Obj<'py>, b: Obj<'py>) -> PyResult<Obj<'py>> {
    Ok(if b.gt(&a)? { b } else { a })
}

fn normal<'py>(e: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = e.py();
    let items = PyList::new(py, [e.get_item(1)?.neg()?, e.get_item(0)?])?;
    np(py)?.call_method1("array", (items,))
}

pub(super) fn sat<'py>(r1: &Obj<'py>, r2: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = r1.py();
    let matmul = dnp(py)?.getattr(intern!(py, "matmul"))?;
    let divide = py.import("operator")?.getattr("itruediv")?;
    let mut depth = PyFloat::new(py, 1e9).into_any();
    for r in [r1, r2] {
        let count = r.len()?;
        for i in 0..count {
            let n = normal(&r.get_item((i + 1) % count)?.sub(r.get_item(i)?)?)?;
            let length = double(&hypot(&n)?)?;
            if length < 1e-9 {
                continue;
            }
            // In place, as the reference: an integer normal refuses it.
            let n = divide.call1((n, length))?;
            let (p1, p2) = (matmul.call1((r1, &n))?, matmul.call1((r2, &n))?);
            let hi = lower(p1.call_method0("max")?, p2.call_method0("max")?)?;
            let lo = upper(p1.call_method0("min")?, p2.call_method0("min")?)?;
            let overlap = hi.sub(lo)?;
            if overlap.le(0)? {
                return Ok(PyFloat::new(py, 0.0).into_any());
            }
            depth = lower(depth, overlap)?;
        }
    }
    Ok(depth)
}

/// The obstacles' bounding boxes [x0, y0, x1, y1], in the obstacles' own dtype.
pub(super) fn boxes<'py>(py: Python<'py>, rings: &[Obj<'py>]) -> PyResult<Obj<'py>> {
    let rows = PyList::empty(py);
    for o in rings {
        rows.append(PyList::new(
            py,
            [
                column(o, 0)?.call_method0("min")?,
                column(o, 1)?.call_method0("min")?,
                column(o, 0)?.call_method0("max")?,
                column(o, 1)?.call_method0("max")?,
            ],
        )?)?;
    }
    np(py)?
        .call_method1("array", (rows,))?
        .call_method1("reshape", (-1, 4))
}

/// The segment of `path` whose middle is nearest to c, as a vector.
pub(super) fn middle_segment<'py>(path: &Obj<'py>, c: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = path.py();
    let twice = as_float(&slice(path, 0, -1)?)?.add(as_float(&slice(path, 1, isize::MAX)?)?)?;
    let d = hypot(&twice.sub(c.mul(2)?)?.getattr("T")?)?;
    let k = np(py)?
        .call_method1("argmin", (d,))?
        .call_method0("__int__")?
        .extract::<usize>()?;
    as_float(&path.get_item(k + 1)?)?.sub(as_float(&path.get_item(k)?)?)
}

/// |cos| between the segment and the bay, None for a segment without a length.
pub(super) fn along(seg: &Obj<'_>, t: &Obj<'_>) -> PyResult<Option<f64>> {
    let length = double(&hypot(seg)?)?;
    if length < 1e-6 {
        return Ok(None);
    }
    let cos = dnp(seg.py())?.call_method1("dot", (seg.div(length)?, t))?;
    Ok(Some(double(&cos)?.abs()))
}

/// The segment lengths of a road and their sum.
pub(super) fn lengths(pts: &Obj<'_>) -> PyResult<(Vec<f64>, f64)> {
    let py = pts.py();
    let kw = pyo3::types::PyDict::new(py);
    kw.set_item("axis", 0)?;
    let step = np(py)?.call_method("diff", (pts,), Some(&kw))?;
    let seg = hypot(&step.getattr("T")?)?;
    let total = double(&seg.call_method0("sum")?)?;
    Ok((seg.extract()?, total))
}

/// One edge of a kerb with its rows as arrays.
pub(super) struct Edge<'py> {
    a: Obj<'py>,
    b: Obj<'py>,
    pub length: f64,
    pub t: P,
}

/// The edges at least `shortest` long, one at a time: a caller's error on one comes before the
/// next one's warnings.
pub(super) fn edges<'py>(
    pts: &Obj<'py>,
    ring: bool,
    shortest: f64,
) -> PyResult<impl Iterator<Item = PyResult<Edge<'py>>>> {
    let segs = if ring { closed(pts, pts)? } else { pts.clone() };
    let pairs = slice(&segs, 0, -1)?
        .try_iter()?
        .zip(slice(&segs, 1, isize::MAX)?.try_iter()?);
    Ok(pairs.filter_map(move |(a, b)| {
        let edge = || -> PyResult<Option<Edge<'py>>> {
            let (a, b) = (a?, b?);
            let ab = b.sub(&a)?;
            let length = double(&hypot(&ab)?)?;
            if length < shortest {
                return Ok(None);
            }
            let t = point(&ab.div(length)?)?;
            Ok(Some(Edge { a, b, length, t }))
        };
        edge().transpose()
    }))
}

impl Edge<'_> {
    pub(super) fn start(&self) -> PyResult<P> {
        point(&self.a)
    }

    /// Is the left side of the edge the one away from the ring's centre?
    pub(super) fn outward(&self, centre: &Obj<'_>) -> PyResult<bool> {
        let py = centre.py();
        let mid = self.a.add(&self.b)?.div(2.0)?;
        let side = dnp(py)?.call_method1("dot", (array(py, left(self.t)), mid.sub(centre)?))?;
        Ok(double(&side)? > 0.0)
    }
}

/// The least and greatest projection of the points on an axis, and their difference.
pub(super) fn extent(pts: &Obj<'_>, axis: P) -> PyResult<((f64, f64), f64)> {
    let py = pts.py();
    let on = dnp(py)?.call_method1("matmul", (pts, array(py, axis)))?;
    let (hi, lo) = (on.call_method0("max")?, on.call_method0("min")?);
    Ok(((double(&lo)?, double(&hi)?), double(&hi.sub(&lo)?)?))
}
