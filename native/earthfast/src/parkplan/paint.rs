//! Aisle striping and shared half-open clipping for parking paint.
use numpy::{PyArray1, PyArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyList, PySlice},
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
#[pyfunction]
pub(super) fn pk_groups<'py>(cx: &Ctx<'py>, ok: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let idx = cx
        .getattr(intern!(py, "np"))?
        .call_method1(intern!(py, "flatnonzero"), (ok,))?;
    let groups = PyList::empty(py);
    let mut run = None;
    let mut add = |i: usize| -> PyResult<()> {
        if let Some((a, b)) = run {
            if i == b + 1 {
                run = Some((a, i));
                return Ok(());
            }
            groups.append((a, b))?;
        }
        run = Some((i, i));
        Ok(())
    };
    if let Ok(arr) = idx.cast_exact::<PyArray1<isize>>() {
        let indices = arr.try_readonly()?;
        for &i in indices.as_array() {
            add(i as usize)?;
        }
    } else {
        for i in idx.try_iter()? {
            add(i?.extract()?)?;
        }
    }
    if let Some(pair) = run {
        groups.append(pair)?;
    }
    Ok(groups)
}

// Intersections retain the clipped axis's original type, including integer
// tile coordinates and NumPy scalar boundaries. Only the heights are floats.
fn code(x: &Obj<'_>, y: &Obj<'_>, bounds: &[Obj<'_>; 4]) -> PyResult<u8> {
    let [x0, y0, x1, y1] = bounds;
    let a = if x.lt(x0)? {
        1
    } else if x.gt(x1)? {
        2
    } else {
        0
    };
    let b = if y.lt(y0)? {
        4
    } else if y.gt(y1)? {
        8
    } else {
        0
    };
    Ok(a | b)
}
fn intersection<'py>(
    a: &Obj<'py>,
    b: &Obj<'py>,
    c: &Obj<'py>,
    d: &Obj<'py>,
    edge: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let top = b.sub(a)?.mul(edge.sub(c)?)?;
    let bottom = d.sub(c)?;
    a.add(if bottom.is_truthy()? {
        top.div(bottom)?
    } else {
        top.div(1e-12)?
    })
}

#[pyfunction]
pub(super) fn pk_clip_seg<'py>(
    cx: &Ctx<'py>,
    a: &Obj<'py>,
    b: &Obj<'py>,
    bounds: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let bounds = unpack::<4>(bounds)?;
    let [x0, y0, x1, y1] = &bounds;
    let xy = |p: &Obj<'py>, i| float(&p.get_item(i)?);
    let mut ax = xy(a, 0)?;
    let mut ay = xy(a, 1)?;
    let mut bx = xy(b, 0)?;
    let mut by = xy(b, 1)?;
    let z = |p: &Obj<'py>| -> PyResult<f64> {
        if p.len()? > 2 {
            xy(p, 2)?.extract()
        } else {
            Ok(0.)
        }
    };
    let za = z(a)?;
    let zb = z(b)?;
    let ox = ax.clone();
    let oy = ay.clone();
    let dx = bx.extract::<f64>()? - ox.extract::<f64>()?;
    let dy = by.extract::<f64>()? - oy.extract::<f64>()?;
    let den = dx * dx + dy * dy;
    let mut ca = code(&ax, &ay, &bounds)?;
    let mut cb = code(&bx, &by, &bounds)?;
    for _ in 0..8 {
        if ca | cb == 0 {
            let height = |x: &Obj<'py>, y: &Obj<'py>, default: f64| -> PyResult<f64> {
                if den < 1e-12 {
                    return Ok(default);
                }
                let t = if x.cast_exact::<PyFloat>().is_ok() && y.cast_exact::<PyFloat>().is_ok() {
                    let u = x.extract::<f64>()? - ox.extract::<f64>()?;
                    let v = y.extract::<f64>()? - oy.extract::<f64>()?;
                    ((u * dx + v * dy) / den).clamp(0., 1.)
                } else {
                    let frac = x.sub(&ox)?.mul(dx)?.add(y.sub(&oy)?.mul(dy)?)?.div(den)?;
                    float(&cx.getattr("np")?.call_method1("clip", (frac, 0., 1.))?)?.extract()?
                };
                Ok(za + t * (zb - za))
            };
            let az = height(&ax, &ay, za)?;
            let bz = height(&bx, &by, zb)?;
            return ((ax, ay, az), (bx, by, bz)).into_bound_py_any(py);
        }
        if ca & cb != 0 {
            break;
        }
        let c = if ca != 0 { ca } else { cb };
        let (x, y) = if c & 12 != 0 {
            let edge = if c & 8 != 0 { y1 } else { y0 };
            (intersection(&ax, &bx, &ay, &by, edge)?, edge.clone())
        } else {
            let edge = if c & 2 != 0 { x1 } else { x0 };
            (edge.clone(), intersection(&ay, &by, &ax, &bx, edge)?)
        };
        let next = code(&x, &y, &bounds)?;
        if c == ca {
            (ax, ay, ca) = (x, y, next)
        } else {
            (bx, by, cb) = (x, y, next)
        }
    }
    Ok(py.None().into_bound(py))
}

#[pyfunction]
pub(super) fn pk_line_chunk<'py>(
    cx: &Ctx<'py>,
    a: &Obj<'py>,
    b: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let style = cx.getattr(intern!(py, "STALL_LINE"))?;
    let out = PyDict::new(py);
    let round = PyModule::import(py, intern!(py, "builtins"))?.getattr(intern!(py, "round"))?;
    out.set_item(intern!(py, "m"), style.get_item(intern!(py, "m"))?)?;
    out.set_item(
        intern!(py, "w"),
        round.call1((style.get_item(intern!(py, "w"))?, 2))?,
    )?;
    out.set_item(intern!(py, "tl"), style.get_item(intern!(py, "tl"))?)?;
    out.set_item(intern!(py, "p"), style.get_item(intern!(py, "p"))?)?;
    let coords = PyList::empty(py);
    for p in [a, b] {
        let point = PyList::empty(py);
        for i in 0..3 {
            point.append(round.call1((float(&p.get_item(i)?)?, 3))?)?;
        }
        coords.append(point)?;
    }
    out.set_item(intern!(py, "n"), coords)?;
    Ok(out)
}
#[pyfunction]
pub(super) fn pk_boxed_chunks<'py>(
    cx: &Ctx<'py>,
    segs: &Obj<'py>,
    bounds: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let [x0, y0, x1, y1] = unpack::<4>(bounds)?;
    let out = PyList::empty(py);
    let eps = cx.getattr(intern!(py, "MARK_EDGE_M"))?;
    if x1.sub(&x0)?.le(&eps)? || y1.sub(&y0)?.le(&eps)? {
        return Ok(out);
    }
    let closed = (x0, y0, x1.sub(&eps)?, y1.sub(&eps)?).into_bound_py_any(py)?;
    for row in segs.try_iter()? {
        let [a, b] = unpack::<2>(&row?)?;
        let got = cx.call_method1(intern!(py, "_clip_seg"), (a, b, &closed))?;
        if got.is_none() {
            continue;
        }
        let [p, q] = unpack::<2>(&got)?;
        let d = cx.getattr(intern!(py, "math"))?.call_method1(
            intern!(py, "hypot"),
            (
                q.get_item(0)?.sub(p.get_item(0)?)?,
                q.get_item(1)?.sub(p.get_item(1)?)?,
            ),
        )?;
        if !d.lt(cx.getattr(intern!(py, "MIN_MARK_M"))?)? {
            out.append(cx.call_method1(intern!(py, "_line_chunk"), (p, q))?)?;
        }
    }
    Ok(out)
}

fn add_paths<'py>(
    cx: &Ctx<'py>,
    np: &Obj<'py>,
    paths: &Bound<'py, PyList>,
    rings: &Obj<'py>,
) -> PyResult<()> {
    let py = cx.py();
    for row in rings.try_iter()? {
        let r = row?;
        if np.call_method1(intern!(py, "asarray"), (&r,))?.len()? >= 3 {
            let arr = np.call_method1(
                intern!(py, "asarray"),
                (r, np.getattr(intern!(py, "float64"))?),
            )?;
            paths.append(cx.getattr(intern!(py, "Path"))?.call1((arr,))?)?;
        }
    }
    Ok(())
}
#[pyfunction]
pub(super) fn pk_drop_covered<'py>(
    cx: &Ctx<'py>,
    chunks: &Obj<'py>,
    rings: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let paths = PyList::empty(py);
    add_paths(cx, &cx.getattr(intern!(py, "np"))?, &paths, rings)?;
    let out = PyList::empty(py);
    if !chunks.is_truthy()? {
        return Ok(out);
    }
    if paths.is_empty() {
        return py
            .get_type::<PyList>()
            .call1((chunks,))?
            .cast_into::<PyList>()
            .map_err(Into::into);
    }
    let mut cand = Vec::new();
    let mids = PyList::empty(py);
    for ch in chunks.try_iter()? {
        let ch = ch?;
        let n = ch.call_method1(intern!(py, "get"), (intern!(py, "n"),))?;
        if !n.is_truthy()? || n.len()? < 2 {
            continue;
        }
        let mid = |i| {
            n.get_item(0)?
                .get_item(i)?
                .add(n.get_item(1)?.get_item(i)?)?
                .div(2.)
        };
        mids.append((mid(0)?, mid(1)?))?;
        cand.push(ch);
    }
    if !cand.is_empty() {
        let hit = cx.call_method1(intern!(py, "_hits"), (paths, mids))?;
        for (ch, h) in cand.into_iter().zip(hit.try_iter()?) {
            if !h?.is_truthy()? {
                out.append(ch)?;
            }
        }
    }
    Ok(out)
}

fn normal<'py>(np: &Obj<'py>, d: &Obj<'py>, side: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = np.py();
    let all = PySlice::full(py);
    let x = d.get_item((&all, 1))?.neg()?;
    let y = d.get_item((&all, 0))?;
    np.call_method1(intern!(py, "stack"), ((x, y), 1))?
        .mul(side)
}
fn xy<'py>(points: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = points.py();
    points.get_item((PySlice::full(py), PySlice::new(py, 0, 2, 1)))
}
fn last_station<'py>(f: &Obj<'py>, line: &Obj<'py>) -> PyResult<Obj<'py>> {
    f.call_method1(intern!(f.py(), "_arclen"), (line,))?
        .get_item(-1)
}

#[pyfunction]
pub(super) fn pk_aisle_side_segs<'py>(
    cx: &Ctx<'py>,
    line: &Obj<'py>,
    spec: &Obj<'py>,
    st: &Obj<'py>,
    keep: &Obj<'py>,
    side: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let reach0 = spec.getattr(intern!(py, "width"))?.div(2)?;
    let reach1 = spec
        .getattr(intern!(py, "width"))?
        .div(2)?
        .add(cx.getattr("LOT_SPOT_D_M")?)?;
    let half = cx.getattr("LOT_SPOT_W_M")?.div(2)?;
    let segs = PyList::empty(py);
    let np = cx.getattr(intern!(py, "np"))?;
    let furniture = cx.getattr(intern!(py, "furniture"))?;
    for pair in cx
        .call_method1(intern!(py, "_groups"), (keep,))?
        .try_iter()?
    {
        let [a, b] = unpack::<2>(&pair?)?;
        let (a, b) = (a.extract::<isize>()?, b.extract::<isize>()?);
        let ends = PyList::empty(py);
        ends.append(st.get_item(a)?.sub(&half)?)?;
        for i in a..=b {
            ends.append(st.get_item(i)?.add(&half)?)?;
        }
        let ends = np.call_method1("array", (ends, np.getattr("float64")?))?;
        let ends = np.call_method1("clip", (ends, 0., last_station(&furniture, line)?))?;
        let [p, d] = unpack::<2>(&furniture.call_method1("_at", (line, &ends))?)?;
        let n = normal(&np, &d, side)?;
        let inner = xy(&p)?.add(n.mul(&reach0)?)?;
        let outer = xy(&p)?.add(n.mul(&reach1)?)?;
        let mut head = Vec::with_capacity(ends.len()?);
        for i in 0..ends.len()? {
            let z = float(&p.get_item((i, 2))?)?;
            let pos = |pts: &Obj<'py>| -> PyResult<Obj<'py>> {
                (
                    float(&pts.get_item((i, 0))?)?,
                    float(&pts.get_item((i, 1))?)?,
                    &z,
                )
                    .into_bound_py_any(py)
            };
            let a = pos(&inner)?;
            let b = pos(&outer)?;
            segs.append((a, &b))?;
            head.push(b);
        }
        for pair in head.windows(2) {
            segs.append((&pair[0], &pair[1]))?;
        }
    }
    Ok(segs)
}

#[pyfunction]
pub(super) fn pk_aisle_markings<'py>(
    cx: &Ctx<'py>,
    roads: &Obj<'py>,
    aisles: &Obj<'py>,
    bounds: &Obj<'py>,
    blockers: &Obj<'py>,
    lots: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let [x0, y0, x1, y1] = unpack::<4>(bounds)?;
    let fast = PyModule::import(py, intern!(py, "fast"))?;
    let rest = PyList::empty(py);
    for row in roads.try_iter()? {
        let [id, spec, pts, _] = unpack::<4>(&row?)?;
        if !aisles.contains(&id)? {
            rest.append((id, spec.getattr(intern!(py, "width"))?.div(2)?, pts))?;
        }
    }
    let others = fast.getattr(intern!(py, "Others"))?.call1((rest,))?;
    let np = cx.getattr(intern!(py, "np"))?;
    let furniture = cx.getattr(intern!(py, "furniture"))?;
    let paths = PyList::empty(py);
    let list = py.get_type::<PyList>();
    let rings = list.call1((blockers,))?.add(list.call1((lots,))?)?;
    add_paths(cx, &np, &paths, &rings)?;
    let pad = cx.getattr("LOT_SPOT_D_M")?;
    let (ex0, ey0, ex1, ey1) = (x0.sub(&pad)?, y0.sub(&pad)?, x1.add(&pad)?, y1.add(&pad)?);
    let mut count = 0i64;
    let segs = PyList::empty(py);
    let limit = || {
        cx.getattr(intern!(py, "LOT_MAX_PER_TILE"))?
            .extract::<i64>()
    };
    for row in roads.try_iter()? {
        let [fid, spec, line, _] = unpack::<4>(&row?)?;
        if count >= limit()? || !aisles.contains(&fid)? || line.len()? < 2 {
            continue;
        }
        let length = last_station(&furniture, &line)?;
        let end = cx.getattr("AISLE_END_M")?;
        let width = cx.getattr("LOT_SPOT_W_M")?;
        if length.lt(end.mul(2)?.add(&width)?)? {
            continue;
        }
        let phase = furniture
            .call_method1("_h01", (&fid, "aisle"))?
            .mul(&width)?;
        let st = np.call_method1("arange", (end.add(phase)?, length.sub(end)?, width))?;
        if st.len()? == 0 {
            continue;
        }
        let [p, d] = unpack::<2>(&furniture.call_method1("_at", (&line, &st))?)?;
        for side in [1., -1.] {
            if count >= limit()? {
                break;
            }
            let n = normal(&np, &d, &side.into_bound_py_any(py)?)?;
            let offset = spec
                .getattr(intern!(py, "width"))?
                .div(2)?
                .add(cx.getattr("LOT_SPOT_D_M")?.div(2)?)?;
            let points = xy(&p)?.add(n.mul(offset)?)?;
            let keep = np.call_method1("ones", (st.len()?, py.get_type::<PyBool>()))?;
            let hit = cx.call_method1(intern!(py, "_hits"), (&paths, &points))?;
            for (i, (q, station)) in points.try_iter()?.zip(p.try_iter()?).enumerate() {
                let q = q?;
                let station = station?;
                let x = q.get_item(0)?;
                let y = q.get_item(1)?;
                if !ex0.le(&x)? || !x.lt(&ex1)? || !ey0.le(&y)? || !y.lt(&ey1)? {
                    keep.set_item(i, false)?;
                    continue;
                }
                let check = np.call_method1(
                    intern!(py, "array"),
                    (PyList::new(py, [x, y, station.get_item(2)?])?,),
                )?;
                if !furniture
                    .call_method1(intern!(py, "_clear"), (check, &others, &fid))?
                    .is_truthy()?
                    || hit.get_item(i)?.is_truthy()?
                {
                    keep.set_item(i, false)?;
                }
            }
            let room = limit()? - count;
            let mut n_kept = keep.call_method0("sum")?.extract::<i64>()?;
            if n_kept > room {
                let idx = np.call_method1("flatnonzero", (&keep,))?;
                keep.set_item(PySlice::full(py), false)?;
                keep.set_item(idx.get_item(PySlice::new(py, 0, room as isize, 1))?, true)?;
                n_kept = keep.call_method0("sum")?.extract()?;
            }
            count += n_kept;
            if n_kept > 0 {
                let pieces = cx.call_method1(
                    intern!(py, "_aisle_side_segs"),
                    (&line, &spec, &st, keep, side),
                )?;
                segs.call_method1("extend", (pieces,))?;
            }
        }
    }
    cx.call_method1(intern!(py, "_boxed_chunks"), (segs, bounds))
}
