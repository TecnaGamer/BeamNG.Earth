//! Junction arm paint. Keep stations and tangent lengths on the same deterministic
//! kernels as the road mesh, including the one-metre look-ahead for short arms.
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{IntoPyDict, PyDict, PyFloat, PyInt, PyList, PySet, PySlice, PyTuple},
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn unpack<'py, const N: usize>(row: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut it = match row.try_iter() {
        Ok(it) => it,
        Err(e)
            if e.is_instance_of::<PyTypeError>(row.py())
                && !row.hasattr("__iter__")?
                && !row.hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                row.get_type().name()?
            )))
        }
        Err(e) => return Err(e),
    };
    let mut fields = Vec::with_capacity(N);
    for i in 0..N {
        fields.push(it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })?);
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(fields.try_into().unwrap())
}

fn float<'py>(x: &Obj<'py>) -> PyResult<Obj<'py>> {
    x.py().get_type::<PyFloat>().call1((x,))
}
fn larger<'py>(a: Obj<'py>, b: Obj<'py>) -> PyResult<Obj<'py>> {
    Ok(if b.gt(&a)? { b } else { a })
}
fn smaller<'py>(a: Obj<'py>, b: Obj<'py>) -> PyResult<Obj<'py>> {
    Ok(if b.lt(&a)? { b } else { a })
}
fn half_width<'py>(spec: &Obj<'py>) -> PyResult<Obj<'py>> {
    spec.getattr(intern!(spec.py(), "width"))?.div(2)
}

struct Geometry<'py> {
    np: Obj<'py>,
    dnp: Obj<'py>,
    xy: Bound<'py, PySlice>,
    all: Bound<'py, PySlice>,
}
impl<'py> Geometry<'py> {
    fn new(cx: &Ctx<'py>) -> PyResult<Self> {
        let py = cx.py();
        Ok(Self {
            np: cx.getattr(intern!(py, "np"))?,
            dnp: cx.getattr(intern!(py, "dnp"))?,
            xy: PySlice::new(py, 0, 2, 1),
            all: PySlice::full(py),
        })
    }
    fn dnp_hypot(&self, coords: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = coords.py();
        let args = py.get_type::<PyTuple>().call1((coords,))?;
        self.dnp
            .getattr(intern!(py, "hypot"))?
            .call1(args.cast_into::<PyTuple>()?)
    }
    fn unit(&self, v: &Obj<'py>) -> PyResult<Obj<'py>> {
        let len = float(&self.dnp_hypot(v)?)?.extract::<f64>()?;
        v.div(if len < 1e-6 { 1e-6 } else { len })
    }
    fn interpolate(
        &self,
        x: &Obj<'py>,
        s: &Obj<'py>,
        line: &Obj<'py>,
        n: i32,
    ) -> PyResult<Bound<'py, PyList>> {
        let py = x.py();
        let values = PyList::empty(py);
        for k in 0..n {
            values.append(self.dnp.call_method1(
                intern!(py, "interp"),
                (x, s, line.get_item((&self.all, k))?),
            )?)?;
        }
        Ok(values)
    }
    fn sample(&self, cx: &Ctx<'py>, line: &Obj<'py>) -> PyResult<Option<Arm<'py>>> {
        let py = line.py();
        let axis = [("axis", 0)].into_py_dict(py)?;
        let delta = self.np.call_method(
            intern!(py, "diff"),
            (line.get_item((&self.all, &self.xy))?,),
            Some(&axis),
        )?;
        let lengths = self.dnp_hypot(&delta.getattr(intern!(py, "T"))?)?;
        let sums = self.np.call_method1(intern!(py, "cumsum"), (lengths,))?;
        let s = self.np.getattr(intern!(py, "r_"))?.get_item((0., sums))?;
        let end = s.get_item(-1)?;
        if end.lt(1.)? {
            return Ok(None);
        }
        let limit = smaller(end, cx.getattr(intern!(py, "M14_LOOK_M"))?)?;
        let st = self
            .np
            .call_method1(intern!(py, "arange"), (0., limit, 1.))?;
        let along = self.np.call_method1(
            intern!(py, "stack"),
            (self.interpolate(&st, &s, line, 3)?, 1),
        )?;
        Ok(Some(Arm { s, st, along }))
    }
    fn nearest(&self, along: &Obj<'py>, cw: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
        let py = along.py();
        let xy = along.get_item((&self.all, &self.xy))?;
        let a = cw.get_item(intern!(py, "a"))?.get_item(&self.xy)?;
        let b = cw.get_item(intern!(py, "b"))?.get_item(&self.xy)?;
        let mid = PyFloat::new(py, 0.5).as_any().mul(a.add(b)?)?;
        let delta = xy.sub(mid)?;
        let d = self.dnp_hypot(&delta.getattr(intern!(py, "T"))?)?;
        let index = self.np.call_method1(intern!(py, "argmin"), (&d,))?;
        Ok((d, py.get_type::<PyInt>().call1((index,))?))
    }
}

struct Arm<'py> {
    s: Obj<'py>,
    st: Obj<'py>,
    along: Obj<'py>,
}

#[pyfunction]
pub(super) fn mk_way_in<'py>(
    cx: &Ctx<'py>,
    line: &Obj<'py>,
    s: &Obj<'py>,
    at: &Obj<'py>,
    spec: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let g = Geometry::new(cx)?;
    let c =
        g.np.call_method1(intern!(py, "array"), (g.interpolate(at, s, line, 3)?,))?;
    let q = PyList::empty(py);
    for k in 0..2 {
        q.append(g.dnp.call_method1(
            intern!(py, "interp"),
            (at.add(1.)?, s, line.get_item((&g.all, k))?),
        )?)?;
    }
    let q = g.np.call_method1(intern!(py, "array"), (q,))?;
    let t = g.unit(&c.get_item(&g.xy)?.sub(q)?)?;
    let n =
        g.np.call_method1(
            intern!(py, "array"),
            ((t.get_item(1)?, t.get_item(0)?.neg()?),),
        )?
        .mul(if left_hand.is_truthy()? { -1. } else { 1. })?;
    let half = half_width(spec)?;
    let lo = if spec.getattr(intern!(py, "oneway"))?.is_truthy()? {
        PyFloat::new(py, 0.3).as_any().sub(&half)?
    } else {
        PyFloat::new(py, 0.2).into_any()
    };
    (c, t, n, (lo, half.sub(0.3)?)).into_bound_py_any(py)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn mk_past_crossing<'py>(
    cx: &Ctx<'py>,
    along: &Obj<'py>,
    st: &Obj<'py>,
    crosswalks: &Obj<'py>,
    spec: &Obj<'py>,
    at: &Obj<'py>,
    gap: &Obj<'py>,
    room: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let g = Geometry::new(cx)?;
    // Test every crossing against the initial position, not the last moved line.
    let mut result = at.clone();
    for cw in crosswalks.try_iter()? {
        let cw = cw?;
        if cw
            .call_method1(intern!(py, "get"), (intern!(py, "stop"),))?
            .is_truthy()?
        {
            continue;
        }
        let (d, i) = g.nearest(along, &cw)?;
        let half = || cw.get_item(intern!(py, "w"))?.div(2);
        if d.get_item(&i)?.lt(half_width(spec)?.add(1.)?)?
            && float(&st.get_item(&i)?)?.sub(half()?)?.sub(at)?.lt(room)?
        {
            result = larger(result, float(&st.get_item(i)?)?.add(half()?)?.add(gap)?)?;
        }
    }
    Ok(result)
}

impl<'py> Arm<'py> {
    fn mapped(
        &self,
        g: &Geometry<'py>,
        mapped: &Obj<'py>,
        spec: &Obj<'py>,
        wide: &Obj<'py>,
        furniture: &Ctx<'py>,
        at: Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = mapped.py();
        let offset = |k: i32| {
            self.along
                .get_item((&g.all, py.None(), k))?
                .sub(mapped.get_item((&g.all, k))?)
        };
        let d = g
            .dnp
            .call_method1(intern!(py, "hypot"), (offset(0)?, offset(1)?))?;
        let on = d
            .call_method1(intern!(py, "min"), (0,))?
            .rich_compare(half_width(spec)?, CompareOp::Lt)?;
        let near = if on.call_method0(intern!(py, "any"))?.is_truthy()? {
            self.st.get_item(
                d.get_item((&g.all, on))?
                    .call_method1(intern!(py, "argmin"), (0,))?,
            )?
        } else {
            self.st.get_item(PySlice::new(py, 0, 0, 1))?
        };
        // Ignore marks on the far half of this arm, at the other junction.
        let limit = smaller(
            self.s.get_item(-1)?.div(2)?,
            wide.add(furniture.getattr(intern!(py, "SIGNAL_NEAR_M"))?)?,
        )?;
        let near = near.get_item(near.rich_compare(limit, CompareOp::Le)?)?;
        if near.is_empty()? {
            Ok(at)
        } else {
            larger(at, float(&near.call_method0(intern!(py, "min"))?)?)
        }
    }
}

#[pyfunction]
pub(super) fn mk_stop_lines<'py>(
    cx: &Ctx<'py>,
    arms: &Obj<'py>,
    crosswalks: &Obj<'py>,
    mapped: &Obj<'py>,
    left_hand: &Obj<'py>,
    w: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let furniture = PyModule::import(py, intern!(py, "furniture"))?;
    let g = Geometry::new(cx)?;
    let out = PyList::empty(py);
    let cuts = PyDict::new(py);
    for arm in arms.try_iter()? {
        let [fid, spec, line, wide, what] = unpack(&arm?)?;
        let Some(a) = g.sample(cx, &line)? else {
            continue;
        };
        let mut at = wide.add(cx.getattr(intern!(py, "M14_KERB_M"))?)?;
        if !mapped.is_none() && !mapped.is_empty()? {
            at = a.mapped(&g, mapped, &spec, &wide, &furniture, at)?
        }
        let signal = what.eq(furniture.getattr(intern!(py, "G_SIGNAL"))?)?;
        let gap = cx.getattr(if signal {
            intern!(py, "M13_SIGNAL_CROSSWALK_M")
        } else {
            intern!(py, "M14_CROSSWALK_M")
        })?;
        let room = if signal {
            PyFloat::new(py, f64::INFINITY).into_any()
        } else {
            cx.getattr(intern!(py, "CAR_ROOM_M"))?
        };
        let at = cx.call_method1(
            intern!(py, "_past_crossing"),
            (&a.along, &a.st, crosswalks, &spec, at, gap, room),
        )?;
        if at.add(2.)?.gt(a.s.get_item(-1)?)? {
            continue;
        }
        let [c, _, n, limits] = unpack(
            &cx.call_method1(intern!(py, "_way_in"), (&line, &a.s, &at, &spec, left_hand))?,
        )?;
        let [lo, hi] = unpack(&limits)?;
        let end = |offset: Obj<'py>| {
            g.np.getattr(intern!(py, "r_"))?
                .get_item((c.get_item(&g.xy)?.add(n.mul(offset)?)?, c.get_item(2)?))
        };
        let ln = PyDict::new(py);
        ln.set_item(intern!(py, "a"), end(lo)?)?;
        ln.set_item(intern!(py, "b"), end(hi)?)?;
        ln.set_item(intern!(py, "w"), w)?;
        ln.set_item(intern!(py, "stop"), true)?;
        out.append(ln)?;
        let points = if a.along.len()? > 1 { &a.along } else { &line };
        let u = points
            .get_item((1, &g.xy))?
            .sub(points.get_item((0, &g.xy))?)?;
        let list = cuts.call_method1(intern!(py, "setdefault"), (fid, PyList::empty(py)))?;
        let origin = line
            .get_item((0, &g.xy))?
            .call_method0(intern!(py, "copy"))?;
        list.call_method1(intern!(py, "append"), ((origin, g.unit(&u)?, at),))?;
    }
    (out, cuts).into_bound_py_any(py)
}

// Fill ordinary, finite geometry directly. Subclasses and other precisions need
// NumPy's dispatch and promotion rules, including any raised warnings.
fn vector<const N: usize>(v: &Obj<'_>) -> Option<[f64; N]> {
    let array = v.cast_exact::<PyArray1<f64>>().ok()?;
    if !array.is_aligned() || !array.is_c_contiguous() {
        return None;
    }
    let read = array.try_readonly().ok()?;
    let data = read.as_slice().ok()?;
    if !data.iter().all(|x| x.abs() < 1.0e12) {
        return None;
    }
    data.try_into().ok()
}

fn polygon<'py, const N: usize>(
    py: Python<'py>,
    rows: [[f64; 3]; N],
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let dst = PyArray2::<f64>::zeros(py, [N, 3], false);
    {
        let mut buf = dst.try_readwrite()?;
        let mut points = buf.as_array_mut();
        for (r, row) in rows.iter().enumerate() {
            for (k, &value) in row.iter().enumerate() {
                points[[r, k]] = value;
            }
        }
    }
    Ok(dst)
}

fn dash(p: &Obj<'_>, h: [f64; 3]) -> Option<[[f64; 3]; 4]> {
    let arr = p.cast_exact::<PyArray2<f64>>().ok()?;
    if !arr.is_aligned() || !arr.is_c_contiguous() || arr.shape()[0] == 0 || arr.shape()[1] != 3 {
        return None;
    }
    let read = arr.try_readonly().ok()?;
    let data = read.as_slice().ok()?;
    let mut rows = [[0.; 3]; 4];
    for k in 0..3 {
        let (first, last) = (data[k], data[data.len() - 3 + k]);
        if !(first.abs() < 1.0e12 && last.abs() < 1.0e12) {
            return None;
        }
        rows[0][k] = first + h[k];
        rows[1][k] = last + h[k];
        rows[2][k] = last - h[k];
        rows[3][k] = first - h[k];
    }
    Some(rows)
}

#[pyfunction]
pub(super) fn mk_wait_lines<'py>(
    cx: &Ctx<'py>,
    arms: &Obj<'py>,
    crosswalks: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let furniture = PyModule::import(py, intern!(py, "furniture"))?;
    let stops = PyList::empty(py);
    for arm in arms.try_iter()? {
        let [fid, spec, line, wide] = unpack(&arm?)?;
        stops.append((
            fid,
            spec,
            line,
            wide,
            furniture.getattr(intern!(py, "G_STOP"))?,
        ))?;
    }
    let [lines, cuts] = unpack(&cx.call_method1(
        intern!(py, "stop_lines"),
        (
            stops,
            crosswalks,
            py.None(),
            left_hand,
            cx.getattr(intern!(py, "Z341_W"))?,
        ),
    )?)?;
    let pitch = cx
        .getattr(intern!(py, "Z341_DASH"))?
        .add(cx.getattr(intern!(py, "Z341_GAP"))?)?;
    let g = Geometry::new(cx)?;
    let out = PyList::empty(py);
    for ln in lines.try_iter()? {
        let ln = ln?;
        let as_point = |p: Obj<'py>| {
            g.np.call_method1(
                intern!(py, "asarray"),
                (p, g.np.getattr(intern!(py, "float64"))?),
            )
        };
        let a = as_point(ln.get_item(intern!(py, "a"))?)?;
        let b = as_point(ln.get_item(intern!(py, "b"))?)?;
        let d = b.sub(&a)?;
        let span = float(&g.dnp_hypot(&d.get_item(&g.xy)?)?)?;
        let count = py.get_type::<PyInt>().call1((span
            .add(cx.getattr(intern!(py, "Z341_GAP"))?)?
            .floor_div(&pitch)?,))?;
        if count.lt(1)? {
            continue;
        }
        let n = d.div(&span)?;
        let t =
            g.np.call_method1(
                intern!(py, "array"),
                ((n.get_item(1)?.neg()?, n.get_item(0)?, 0.),),
            )?
            .mul(cx.getattr(intern!(py, "Z341_W"))?)?
            .div(2)?;
        let spare = span
            .sub(
                count
                    .mul(&pitch)?
                    .sub(cx.getattr(intern!(py, "Z341_GAP"))?)?,
            )?
            .div(2)?;
        let line = g.np.call_method1(
            intern!(py, "stack"),
            ((a.add(n.mul(&spare)?)?, b.sub(n.mul(spare)?)?),),
        )?;
        let pattern = (
            cx.getattr(intern!(py, "Z341_DASH"))?,
            cx.getattr(intern!(py, "Z341_GAP"))?,
        );
        let side = vector::<3>(&t);
        for p in cx
            .call_method1(intern!(py, "dashes"), (line, pattern))?
            .try_iter()?
        {
            let p = p?;
            if let Some(rows) = side.and_then(|h| dash(&p, h)) {
                out.append(polygon(py, rows)?)?;
            } else {
                let quad = (
                    p.get_item(0)?.add(&t)?,
                    p.get_item(-1)?.add(&t)?,
                    p.get_item(-1)?.sub(&t)?,
                    p.get_item(0)?.sub(&t)?,
                );
                out.append(g.np.call_method1(intern!(py, "stack"), (quad,))?)?;
            }
        }
    }
    (out, cuts).into_bound_py_any(py)
}

fn tooth(
    c: [f64; 3],
    t: [f64; 2],
    n: [f64; 2],
    offset: f64,
    base: f64,
    height: f64,
) -> [[f64; 3]; 3] {
    let mut rows = [[0., 0., c[2]]; 3];
    for i in 0..2 {
        let mid = c[i] + n[i] * offset;
        let half = n[i] * base / 2.;
        rows[0][i] = mid + half;
        rows[1][i] = mid - half;
        rows[2][i] = mid - t[i] * height;
    }
    rows
}

fn ordinary(x: &Obj<'_>) -> Option<f64> {
    let v = x.cast_exact::<PyFloat>().ok()?.value();
    (v.abs() < 1.0e8).then_some(v)
}

#[pyfunction]
pub(super) fn mk_give_way_lines<'py>(
    cx: &Ctx<'py>,
    arms: &Obj<'py>,
    crosswalks: &Obj<'py>,
    left_hand: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let g = Geometry::new(cx)?;
    let teeth = PyList::empty(py);
    let gone = PySet::empty(py)?;
    let pitch = cx
        .getattr(intern!(py, "M14_BASE"))?
        .add(cx.getattr(intern!(py, "M14_GAP"))?)?;
    for arm in arms.try_iter()? {
        let [_, spec, line, wide] = unpack(&arm?)?;
        let Some(a) = g.sample(cx, &line)? else {
            continue;
        };
        let mut at = wide.add(cx.getattr(intern!(py, "M14_KERB_M"))?)?;
        for (j, cw) in crosswalks.try_iter()?.enumerate() {
            let cw = cw?;
            let (d, i) = g.nearest(&a.along, &cw)?;
            if cw
                .call_method1(intern!(py, "get"), (intern!(py, "stop"),))?
                .is_truthy()?
                && d.get_item(&i)?.lt(half_width(&spec)?.add(1.)?)?
            {
                gone.add(j)?;
                at = larger(at, float(&a.st.get_item(i)?)?)?;
            }
        }
        let at = cx.call_method1(
            intern!(py, "_past_crossing"),
            (
                &a.along,
                &a.st,
                crosswalks,
                &spec,
                at,
                cx.getattr(intern!(py, "M14_CROSSWALK_M"))?,
                cx.getattr(intern!(py, "CAR_ROOM_M"))?,
            ),
        )?;
        if at
            .add(cx.getattr(intern!(py, "M14_H"))?)?
            .add(2.)?
            .gt(a.s.get_item(-1)?)?
        {
            continue;
        }
        let [c, t, n, limits] =
            unpack(&cx.call_method1(intern!(py, "_way_in"), (&line, &a.s, at, &spec, left_hand))?)?;
        let [lo, hi] = unpack(&limits)?;
        let count = py
            .get_type::<PyInt>()
            .call1((hi
                .sub(&lo)?
                .add(cx.getattr(intern!(py, "M14_GAP"))?)?
                .floor_div(&pitch)?,))?
            .extract::<i64>()?;
        if count < 1 {
            continue;
        }
        let base = cx.getattr(intern!(py, "M14_BASE"))?;
        let height = cx.getattr(intern!(py, "M14_H"))?;
        let center = (count - 1) as f64 / 2.;
        if let (
            Some(c),
            Some(t),
            Some(n),
            Some(lo),
            Some(hi),
            Some(pitch),
            Some(base),
            Some(height),
        ) = (
            vector::<3>(&c),
            vector::<2>(&t),
            vector::<2>(&n),
            ordinary(&lo),
            ordinary(&hi),
            ordinary(&pitch),
            ordinary(&base),
            ordinary(&height),
        ) {
            for k in 0..count {
                let offset = (lo + hi) / 2. + (k as f64 - center) * pitch;
                teeth.append(polygon(py, tooth(c, t, n, offset, base, height))?)?;
            }
        } else {
            for k in 0..count {
                let offset = lo
                    .add(&hi)?
                    .div(2)?
                    .add(PyFloat::new(py, k as f64 - center).as_any().mul(&pitch)?)?;
                let mid = c.get_item(&g.xy)?.add(n.mul(offset)?)?;
                let tri = (
                    mid.add(n.mul(&base)?.div(2)?)?,
                    mid.sub(n.mul(&base)?.div(2)?)?,
                    mid.sub(t.mul(&height)?)?,
                );
                let points = g.np.call_method1(intern!(py, "array"), (tri,))?;
                let z =
                    g.np.call_method1(intern!(py, "full"), (3, c.get_item(2)?))?;
                teeth.append(g.np.getattr(intern!(py, "c_"))?.get_item((points, z))?)?;
            }
        }
    }
    (teeth, gone).into_bound_py_any(py)
}
