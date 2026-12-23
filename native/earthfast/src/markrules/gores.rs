//! Broken road lines and ramp channelization. Keep station generation on
//! dnp.interp and use the same deterministic hypot for segment projection.
use crate::dm::Dm;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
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

fn flag(o: &Obj<'_>, k: &str) -> PyResult<bool> {
    match o.getattr(k) {
        Ok(v) => v.is_truthy(),
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(o.py()) => Ok(false),
        Err(e) => Err(e),
    }
}
fn road<'a>(row: &Obj<'a>) -> PyResult<[Obj<'a>; 3]> {
    let mut it = row.try_iter().map_err(|e| {
        if e.is_instance_of::<PyTypeError>(row.py()) {
            PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                row.get_type()
                    .name()
                    .map_or_else(|_| "unknown".into(), |n| n.to_string())
            ))
        } else {
            e
        }
    })?;
    let mut next = |n| {
        it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 4, got {n})"))
        })
    };
    let a = [next(0)?, next(1)?, next(2)?];
    next(3)?;
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 4)",
        ));
    }
    Ok(a)
}
fn project<'a>(cx: &Ctx<'a>, line: &Obj<'a>, p: &Obj<'a>) -> PyResult<Obj<'a>> {
    cx.call_method1(intern!(cx.py(), "_nearest"), (line, p))
}
fn point(p: &Obj<'_>) -> PyResult<[f64; 2]> {
    Ok([p.get_item(0)?.extract()?, p.get_item(1)?.extract()?])
}
fn height_gap<'a>(cx: &Ctx<'a>, np: &Obj<'a>, line: &Obj<'a>, e: &Obj<'a>) -> PyResult<f64> {
    let py = cx.py();
    let xy = prefix(py, 2)?;
    let v = line
        .get_item((PySlice::full(py), &xy))?
        .sub(e.get_item(&xy)?)?;
    let args = pyo3::types::PyDict::new(py);
    args.set_item("axis", 1)?;
    let dist = cx
        .getattr(intern!(py, "dnp"))?
        .call_method("norm", (v,), Some(&args))?;
    let j = np.call_method1("argmin", (dist,))?;
    Ok(number(&line.get_item((j, 2))?.sub(e.get_item(2)?)?)?.abs())
}

#[pyfunction]
pub(super) fn mk_gores<'a>(cx: &Ctx<'a>, rows: &Obj<'a>) -> PyResult<Obj<'a>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let mut majors = Vec::new();
    for row in rows.try_iter()? {
        let [id, s, p] = road(&row?)?;
        if cx.getattr("GORE_MAJOR")?.contains(s.getattr("cls")?)?
            && s.getattr("oneway")?.is_truthy()?
            && !flag(&s, "link")?
            && p.len()? >= 2
        {
            majors.push((id, s, array64(&np, &p)?));
        }
    }
    let out = PyList::empty(py);
    if majors.is_empty() {
        return Ok(out.into_any());
    }
    for row in rows.try_iter()? {
        let [fid, sp, p] = road(&row?)?;
        if !flag(&sp, "link")? || !sp.getattr("oneway")?.is_truthy()? || p.len()? < 2 {
            continue;
        }
        let p = array64(&np, &p)?;
        for end in [0, -1] {
            let e = p.get_item(end)?;
            let resample = || {
                let ramp = if end == 0 {
                    p.clone()
                } else {
                    p.get_item(py.get_type::<PySlice>().call1((py.None(), py.None(), -1))?)?
                };
                cx.call_method1(intern!(py, "_resample"), (ramp, 1.))
            };
            let sample = resample()?.get_item(0)?;
            let look = sample.get_item(30.min(sample.len()? as isize - 1))?;
            let mut hit = None;
            for (id, ms, mp) in &majors {
                if id.eq(&fid)? {
                    continue;
                }
                let d = project(cx, mp, &e)?.get_item(1)?.extract::<f64>()?;
                let dz = height_gap(cx, &np, mp, &e)?;
                let score = d + project(cx, mp, &look)?.get_item(1)?.extract::<f64>()?;
                if d <= ms.getattr("width")?.extract::<f64>()? / 2. + 1.5
                    && dz < 2.
                    && hit.is_none_or(|(_, _, best)| score < best)
                {
                    hit = Some((ms, mp, score));
                }
            }
            let Some((ms, mp, _)) = hit else { continue };
            let roads = PyModule::import(py, intern!(py, "roads"))?;
            let width = |s: &Obj<'_>| {
                roads
                    .call_method1("lane_layout", (s,))?
                    .get_item(0)?
                    .extract::<f64>()
            };
            let mw = width(ms)?;
            let rw = width(&sp)?;
            let sample = resample()?;
            let mask = sample
                .get_item(1)?
                .call_method1("__le__", (cx.getattr("GORE_REACH_M")?,))?;
            let q = sample.get_item(0)?.get_item(mask)?;
            emit_wedge(cx, &out, &sp, &q, mp, mw, rw, end == 0)?;
        }
    }
    Ok(out.into_any())
}

struct Station {
    xyz: [f64; 3],
    side: [f64; 2],
    gap: f64,
}
impl Station {
    fn edge(&self, w: f64) -> [f64; 3] {
        [
            self.xyz[0] - self.side[0] * w / 2.,
            self.xyz[1] - self.side[1] * w / 2.,
            self.xyz[2],
        ]
    }
    fn middle(&self, w: f64) -> [f64; 3] {
        let offset = w / 2. + self.gap / 2.;
        [
            self.xyz[0] - self.side[0] * offset,
            self.xyz[1] - self.side[1] * offset,
            self.xyz[2],
        ]
    }
}
fn matrix<'a>(
    py: Python<'a>,
    rows: impl Iterator<Item = [f64; 3]>,
) -> PyResult<Bound<'a, PyArray2<f64>>> {
    let buf: Vec<f64> = rows.flatten().collect();
    let n = buf.len() / 3;
    PyArray1::from_vec(py, buf).reshape([n, 3])
}
#[allow(clippy::too_many_arguments)]
fn emit_wedge<'a>(
    cx: &Ctx<'a>,
    out: &Bound<'a, PyList>,
    sp: &Obj<'a>,
    q: &Obj<'a>,
    mp: &Obj<'a>,
    mw: f64,
    rw: f64,
    first: bool,
) -> PyResult<()> {
    let py = cx.py();
    let mut stations = Vec::with_capacity(q.len()?);
    for row in q.try_iter()? {
        let x = row?;
        let near = project(cx, mp, &x)?;
        let m = point(&near.get_item(0)?)?;
        let d = near.get_item(1)?.extract::<f64>()?;
        let gap = d - mw / 2. - rw / 2.;
        let [a, b] = point(&x)?;
        let length = if d < 1e-9 { 1e-9 } else { d };
        let side = [(a - m[0]) / length, (b - m[1]) / length];
        stations.push(Station {
            xyz: [a, b, x.get_item(2)?.extract()?],
            side,
            gap,
        });
    }
    let min = cx.getattr("GORE_MIN_M")?.extract::<f64>()?;
    let max = cx.getattr("GORE_MAX_M")?.extract::<f64>()?;
    let inside = |s: &Station| min <= s.gap && s.gap <= max;
    let mut ids = stations.iter().enumerate().filter(|(_, s)| inside(s));
    let Some((start, _)) = ids.next() else {
        return Ok(());
    };
    if ids.nth(1).is_none() {
        return Ok(());
    }
    let stop = start + stations[start..].iter().take_while(|s| inside(s)).count();
    out.append((
        "channel",
        cx.getattr("GORE_CHANNEL_W")?,
        matrix(py, stations[start..stop].iter().map(|s| s.edge(rw)))?,
    ))?;
    let fill = &stations[start.saturating_sub(3)..stop];
    let widths = PyArray1::from_vec(py, fill.iter().map(|s| s.gap / 2. + 0.5).collect());
    out.append((
        "fill",
        widths,
        matrix(py, fill.iter().map(|s| s.middle(rw)))?,
    ))?;
    let forward = match sp.getattr("dir") {
        Ok(v) => v.ge(0)?,
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) => true,
        Err(e) => return Err(e),
    };
    let up = if first == forward { -1. } else { 1. };
    let stride = py
        .get_type::<pyo3::types::PyInt>()
        .call1((cx.getattr("GORE_STEP_M")?,))?
        .extract::<isize>()?;
    if stride == 0 {
        return Err(PyValueError::new_err("range() arg 3 must not be zero"));
    }
    if stride < 0 {
        return Ok(());
    }
    for k in (start..stop).step_by(stride as usize) {
        let s = &stations[k];
        let a = s.edge(rw);
        let m = point(&project(cx, mp, &q.get_item(k)?)?.get_item(0)?)?;
        let b = [
            m[0] + s.side[0] * mw / 2.,
            m[1] + s.side[1] * mw / 2.,
            s.xyz[2],
        ];
        let j = (k + 1).min(stations.len() - 1);
        let dx = stations[j].xyz[0] - stations[j - 1].xyz[0];
        let dy = stations[j].xyz[1] - stations[j - 1].xyz[1];
        let length = dx.dhypot(dy).max(1e-9);
        let cross = (a[0] - b[0]).dhypot(a[1] - b[1]);
        let apex = [
            0.5 * (a[0] + b[0]) + up * (dx / length) * cross / 2.,
            0.5 * (a[1] + b[1]) + up * (dy / length) * cross / 2.,
            0.5 * (a[2] + b[2]),
        ];
        for pair in [[a, apex], [apex, b]] {
            out.append((
                "stripe",
                cx.getattr("GORE_W")?,
                matrix(py, pair.into_iter())?,
            ))?;
        }
    }
    Ok(())
}
