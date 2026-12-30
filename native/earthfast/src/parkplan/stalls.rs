//! Shared geometry for parking stalls and the lines painted around them.
//! Keep corner order, half-open bounds and binary64 operations in lockstep.
use numpy::{PyArray1, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyFloat, PyInt, PyList, PySet, PySlice},
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;
type List<'py> = Bound<'py, PyList>;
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
fn float<'p>(x: &Obj<'p>) -> PyResult<Obj<'p>> {
    x.py().get_type::<PyFloat>().call1((x,))
}
fn dim(cx: &Ctx<'_>, key: &str) -> PyResult<f64> {
    cx.getattr(key)?.extract()
}
fn binary64(cx: &Ctx<'_>, v: &Obj<'_>) -> bool {
    v.is_exact_instance_of::<PyFloat>()
        || cx
            .getattr(intern!(cx.py(), "np"))
            .and_then(|np| np.getattr(intern!(cx.py(), "float64")))
            .is_ok_and(|t| v.get_type().is(t))
}
fn round<'p>(v: &Obj<'p>, n: i32) -> PyResult<Obj<'p>> {
    v.call_method1(intern!(v.py(), "__round__"), (n,))
}

#[pyfunction]
pub(super) fn pk_lot_rows<'p>(cx: &Ctx<'p>, hw: &Obj<'p>) -> PyResult<List<'p>> {
    let py = cx.py();
    let margin = dim(cx, "LOT_MARGIN_M")?;
    let depth = dim(cx, "LOT_SPOT_D_M")?;
    let mut off = margin + depth / 2.;
    // Keep the half-width scalar's dtype for comparisons on aisle thresholds.
    let width = 2i32.into_bound_py_any(py)?.mul(hw)?.sub(margin)?;
    let rows = PyList::empty(py);
    let value = if binary64(cx, &width) {
        Some(width.extract::<f64>()?)
    } else {
        None
    };
    let fits = |x: f64| -> PyResult<bool> {
        match value {
            Some(w) => Ok(x <= w),
            None => PyFloat::new(py, x).as_any().le(&width),
        }
    };
    // The initial test is intentionally a strict comparison (NaN is unordered).
    if match value {
        Some(w) => off + depth / 2. > w,
        None => PyFloat::new(py, off + depth / 2.).as_any().gt(&width)?,
    } {
        return Ok(rows);
    }
    rows.append((off, -1))?;
    let aisle = dim(cx, "LOT_AISLE_M")?;
    off += depth / 2. + aisle + depth / 2.;
    while fits(off + depth / 2.)? {
        rows.append((off, 1))?;
        if fits(off + depth * 1.5)? {
            rows.append((off + depth, -1))?;
        }
        off += 2. * depth + aisle;
    }
    Ok(rows)
}

type Point = (f64, f64, f64);
type Edge = (Point, Point);

fn xy(x: &Obj<'_>) -> Option<[f64; 2]> {
    let a = x.cast_exact::<PyArray1<f64>>().ok()?;
    if !a.is_aligned() || a.len() != 2 {
        return None;
    }
    let r = a.try_readonly().ok()?;
    let s = r.as_slice().ok()?;
    Some([s[0], s[1]])
}
struct Axes {
    c: [f64; 2],
    u: [f64; 2],
    v: [f64; 2],
    normal: [f64; 2],
    delta: f64,
}
impl Axes {
    fn edge(&self, x: f64, depth: f64) -> Edge {
        let base = |k: usize| self.c[k] + x * self.u[k] + self.delta * self.v[k];
        let (a, b) = (base(0), base(1));
        let (dx, dy) = (self.normal[0] * depth, self.normal[1] * depth);
        ((a - dx, b - dy, 0.), (a + dx, b + dy, 0.))
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn pk_row_segs<'p>(
    cx: &Ctx<'p>,
    c: &Obj<'p>,
    u: &Obj<'p>,
    v: &Obj<'p>,
    along: &Obj<'p>,
    off: &Obj<'p>,
    hw: &Obj<'p>,
    nose: &Obj<'p>,
    ok: &Obj<'p>,
    back: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = cx.py();
    let normal = nose.mul(v)?;
    let depth = dim(cx, "LOT_SPOT_D_M")? / 2.;
    let side = dim(cx, "LOT_SPOT_W_M")? / 2.;
    let out = PyList::empty(py);
    let groups = cx.call_method1(intern!(py, "_groups"), (ok,))?;
    // The real lot layout is binary64. For other input dtypes keep NumPy's
    // scalar promotion and indexing so short and invalid rows fail in order.
    let axes = (|| {
        along.cast_exact::<PyArray1<f64>>().ok()?;
        if !off.is_exact_instance_of::<PyFloat>() || !binary64(cx, hw) {
            return None;
        }
        Some(Axes {
            c: xy(c)?,
            u: xy(u)?,
            v: xy(v)?,
            normal: xy(&normal)?,
            delta: off.extract::<f64>().ok()? - hw.extract::<f64>().ok()?,
        })
    })();
    let edge = |i: isize, sign: f64| -> PyResult<Edge> {
        let t = along.get_item(i)?;
        if let Some(a) = &axes {
            return Ok(a.edge(t.extract::<f64>()? + sign * side, depth));
        }
        let base = c
            .add(t.add(sign * side)?.mul(u)?)?
            .add(off.sub(hw)?.mul(v)?)?;
        let p0 = base.sub(normal.mul(depth)?)?;
        let p1 = base.add(normal.mul(depth)?)?;
        let point = |p: &Obj<'p>| -> PyResult<Point> {
            Ok((
                float(&p.get_item(0)?)?.extract()?,
                float(&p.get_item(1)?)?.extract()?,
                0.,
            ))
        };
        Ok((point(&p0)?, point(&p1)?))
    };
    for row in groups.try_iter()? {
        let [a, b] = unpack(&row?)?;
        let (a, b) = (a.extract::<isize>()?, b.extract::<isize>()?);
        let first = edge(a, -1.)?;
        out.append(first)?;
        let mut tail = None;
        for i in a..=b {
            let next = edge(i, 1.)?;
            out.append(next)?;
            tail = Some(next.1);
        }
        if back.is_truthy()? {
            if let Some(last) = tail {
                out.append((first.1, last))?
            }
        }
    }
    Ok(out)
}

struct Layout<'p> {
    np: Obj<'p>,
    buildings: Ctx<'p>,
    f64type: Obj<'p>,
    bounds: [Obj<'p>; 4],
}
struct Lot<'p> {
    c: Obj<'p>,
    u: Obj<'p>,
    v: Obj<'p>,
    hw: Obj<'p>,
    along: Obj<'p>,
    path: Obj<'p>,
    rows: Obj<'p>,
}
impl<'p> Layout<'p> {
    fn new(cx: &Ctx<'p>, bounds: &Obj<'p>) -> PyResult<Self> {
        let py = cx.py();
        let buildings = PyModule::import(py, intern!(py, "buildings"))?;
        let bounds = unpack(bounds)?;
        let np = cx.getattr(intern!(py, "np"))?;
        let f64type = np.getattr(intern!(py, "float64"))?;
        Ok(Self {
            np,
            buildings,
            f64type,
            bounds,
        })
    }
    fn asarray(&self, x: &Obj<'p>) -> PyResult<Obj<'p>> {
        self.np
            .call_method1(intern!(x.py(), "asarray"), (x, &self.f64type))
    }
    fn lot(&self, cx: &Ctx<'p>, ring: &Obj<'p>) -> PyResult<Option<Lot<'p>>> {
        let py = cx.py();
        let ring = self.asarray(ring)?;
        if ring.len()? < 3 {
            return Ok(None);
        }
        let [x0, y0, x1, y1] = &self.bounds;
        let all = PySlice::full(py);
        let x = ring.get_item((&all, 0))?;
        if x.call_method0("max")?.lt(x0)? || x.call_method0("min")?.ge(x1)? {
            return Ok(None);
        }
        let y = ring.get_item((&all, 1))?;
        if y.call_method0("max")?.lt(y0)? || y.call_method0("min")?.ge(y1)? {
            return Ok(None);
        }
        let [c, u, hl, hw] = unpack(&self.buildings.call_method1("oriented_box", (&ring,))?)?;
        let width = dim(cx, "LOT_SPOT_W_M")?;
        if hw.lt(dim(cx, "LOT_SPOT_D_M")? / 2.)? || hl.lt(width)? {
            return Ok(None);
        }
        let v = self
            .np
            .call_method1("array", ((u.get_item(1)?.neg()?, u.get_item(0)?),))?;
        let path = cx.getattr(intern!(py, "Path"))?.call1((ring,))?;
        let n = py.get_type::<PyInt>().call1((2i32
            .into_bound_py_any(py)?
            .mul(hl)?
            .sub(2. * dim(cx, "LOT_MARGIN_M")?)?
            .floor_div(width)?,))?;
        if n.lt(1)? {
            return Ok(None);
        }
        let along = self
            .np
            .call_method1("arange", (&n,))?
            .sub(n.sub(1)?.div(2)?)?
            .mul(width)?;
        let rows = cx.call_method1(intern!(py, "_lot_rows"), (&hw,))?;
        Ok(Some(Lot {
            c,
            u,
            v,
            hw,
            along,
            path,
            rows,
        }))
    }
}
impl<'p> Lot<'p> {
    fn row(
        &self,
        cx: &Ctx<'p>,
        layout: &Layout<'p>,
        off: &Obj<'p>,
    ) -> PyResult<(Obj<'p>, Obj<'p>)> {
        let py = cx.py();
        let centres = self
            .c
            .get_item(py.None())?
            .add(
                self.along
                    .get_item((PySlice::full(py), py.None()))?
                    .mul(self.u.get_item(py.None())?)?,
            )?
            .add(off.sub(&self.hw)?.mul(self.v.get_item(py.None())?)?)?;
        let hx = self.u.mul(dim(cx, "LOT_SPOT_W_M")? / 2. - 0.1)?;
        let hy = self.v.mul(dim(cx, "LOT_SPOT_D_M")? / 2. - 0.1)?;
        let ok = layout
            .np
            .call_method1("ones", (centres.len()?, py.get_type::<PyBool>()))?;
        for (sx, sy) in [(-1, -1), (1, -1), (1, 1), (-1, 1)] {
            let sample = centres
                .add(sx.into_bound_py_any(py)?.mul(&hx)?)?
                .add(sy.into_bound_py_any(py)?.mul(&hy)?)?;
            let hit = self
                .path
                .call_method1(intern!(py, "contains_points"), (sample,))?;
            ok.call_method1(intern!(py, "__iand__"), (hit,))?;
        }
        Ok((centres, ok))
    }
}

fn exclude<'p>(mask: &Obj<'p>, path: &Obj<'p>, points: &Obj<'p>) -> PyResult<()> {
    let py = mask.py();
    let hit = path.call_method1(intern!(py, "contains_points"), (points,))?;
    mask.call_method1(intern!(py, "__iand__"), (hit.call_method0("__invert__")?,))?;
    Ok(())
}
fn exclude_roads<'p>(
    cx: &Ctx<'p>,
    layout: &Layout<'p>,
    points: &Obj<'p>,
    keep: &Obj<'p>,
    roads: &Obj<'p>,
) -> PyResult<()> {
    let py = cx.py();
    let np = &layout.np;
    let start = PyList::empty(py);
    let end = PyList::empty(py);
    let all = PySlice::full(py);
    let xy = PySlice::new(py, 0, 2, 1);
    for line in roads.try_iter()? {
        let line = line?;
        if line.len()? >= 2 {
            let line = layout.asarray(&line)?.get_item((&all, &xy))?;
            start.append(line.get_item(PySlice::new(py, 0, -1, 1))?)?;
            end.append(line.get_item(PySlice::new(py, 1, isize::MAX, 1))?)?;
        }
    }
    if start.is_empty() || !keep.call_method0("any")?.is_truthy()? {
        return Ok(());
    }
    let fast = PyModule::import(py, intern!(py, "fast"))?;
    fast.call_method1("require", (0, "points_near_segments"))?;
    let a = np.call_method1("concatenate", (start,))?;
    let b = np.call_method1("concatenate", (end,))?;
    let idx = np.call_method1("flatnonzero", (keep,))?;
    let near = fast.getattr("_ef")?.call_method1(
        "points_near_segments",
        (
            np.call_method1(
                "ascontiguousarray",
                (points.get_item(&idx)?, &layout.f64type),
            )?,
            np.call_method1("ascontiguousarray", (&a,))?,
            np.call_method1("ascontiguousarray", (b,))?,
            np.call_method1("full", (a.len()?, cx.getattr("LOT_ROAD_CLEAR_M")?))?,
        ),
    )?;
    let near = np.call_method1("asarray", (near, py.get_type::<PyBool>()))?;
    keep.set_item(idx.get_item(near)?, false)
}

type Column<'p> = Bound<'p, PyArray1<f64>>;

/// The stalls of parking.lot_spots without their heights: (x, y, headings), or None without one. The caller asks for
/// the ground (it can be a download) and pk_lot_rows_at writes the rows.
#[pyfunction]
pub(super) fn pk_lot_stalls<'p>(
    cx: &Ctx<'p>,
    rings: &Obj<'p>,
    bounds: &Obj<'p>,
    blockers: &Obj<'p>,
    roads_xy: &Obj<'p>,
) -> PyResult<Option<(Column<'p>, Column<'p>, List<'p>)>> {
    let py = cx.py();
    let layout = Layout::new(cx, bounds)?;
    let np = &layout.np;
    let mut candidates = Vec::new();
    let mut positions = Vec::<f64>::new();
    for ring in rings.try_iter()? {
        let Some(lot) = layout.lot(cx, &ring?)? else {
            continue;
        };
        for pair in lot.rows.try_iter()? {
            let [off, nose] = unpack(&pair?)?;
            let (centres, ok) = lot.row(cx, &layout, &off)?;
            let angle = cx.getattr(intern!(py, "dmath"))?.call_method1(
                "atan2",
                (nose.mul(lot.v.get_item(1)?)?, nose.mul(lot.v.get_item(0)?)?),
            )?;
            let heading = cx
                .getattr(intern!(py, "math"))?
                .call_method1("degrees", (angle,))?
                .call_method1("__mod__", (360.,))?;
            for q in centres.get_item(ok)?.try_iter()? {
                let q = q?;
                let x = q.get_item(0)?;
                let y = q.get_item(1)?;
                if cx
                    .call_method1(intern!(py, "_owns"), (bounds, &x, &y))?
                    .is_truthy()?
                {
                    let x = x.extract::<f64>()?;
                    let y = y.extract::<f64>()?;
                    positions.extend([x, y]);
                    candidates.push((x, y, heading.clone()));
                }
            }
        }
    }
    if candidates.is_empty() {
        return Ok(None);
    }
    // A contiguous coordinate buffer lets the polygon and road kernels read
    // every stall without a Python tuple and then an ndarray copy per row.
    let points = PyArray1::from_vec(py, positions)
        .reshape([candidates.len(), 2])?
        .into_any();
    let keep = np.call_method1("ones", (candidates.len(), py.get_type::<PyBool>()))?;
    for b in blockers.try_iter()? {
        let b = layout.asarray(&b?)?;
        if b.len()? >= 3 {
            let path = cx.getattr("Path")?.call1((b,))?;
            exclude(&keep, &path, &points)?;
        }
    }
    exclude_roads(cx, &layout, &points, &keep, roads_xy)?;
    let mut accepted = Vec::new();
    for (row, flag) in candidates.into_iter().zip(keep.try_iter()?) {
        if flag?.is_truthy()? {
            accepted.push(row);
        }
    }
    let limit = cx.getattr("LOT_MAX_PER_TILE")?;
    let len = py
        .get_type::<PySlice>()
        .call1((limit,))?
        .call_method1("indices", (accepted.len(),))?
        .get_item(1)?
        .extract::<usize>()?;
    accepted.truncate(len);
    if accepted.is_empty() {
        return Ok(None);
    }
    let xs = PyArray1::from_iter(py, accepted.iter().map(|row| row.0));
    let ys = PyArray1::from_iter(py, accepted.iter().map(|row| row.1));
    let headings = PyList::new(py, accepted.iter().map(|row| &row.2))?;
    Ok(Some((xs, ys, headings)))
}

/// The rows [x, y, z, heading, 1] of pk_lot_stalls' stalls on the ground z.
#[pyfunction]
pub(super) fn pk_lot_rows_at<'p>(
    x: &Obj<'p>,
    y: &Obj<'p>,
    headings: &Obj<'p>,
    z: &Obj<'p>,
) -> PyResult<List<'p>> {
    let py = x.py();
    let out = PyList::empty(py);
    let rows = x.try_iter()?.zip(y.try_iter()?).zip(headings.try_iter()?);
    for (((x, y), h), z) in rows.zip(z.try_iter()?) {
        let spot = PyList::empty(py);
        spot.append(round(&float(&x?)?, 2)?)?;
        spot.append(round(&float(&y?)?, 2)?)?;
        spot.append(round(&float(&z?)?, 2)?)?;
        spot.append(round(&h?, 1)?)?;
        spot.append(1)?;
        out.append(spot)?;
    }
    Ok(out)
}

/// parking.lot_markings without the heights: (the line chunks, their end points (2 n, 2)), or None without one. The
/// caller asks for the ground and pk_lines_at fills it in.
#[pyfunction]
pub(super) fn pk_lot_lines<'p>(
    cx: &Ctx<'p>,
    rings: &Obj<'p>,
    bounds: &Obj<'p>,
    blockers: &Obj<'p>,
) -> PyResult<Option<(Obj<'p>, Obj<'p>)>> {
    let py = cx.py();
    let layout = Layout::new(cx, bounds)?;
    let np = &layout.np;
    let [x0, y0, x1, y1] = &layout.bounds;
    let pad = dim(cx, "LOT_SPOT_D_M")?;
    let expanded = [x0.sub(pad)?, y0.sub(pad)?, x1.add(pad)?, y1.add(pad)?];
    let segments = PyList::empty(py);
    let mut used = 0usize;
    let mut blocks = Vec::new();
    for b in blockers.try_iter()? {
        let b = b?;
        if np.call_method1("asarray", (&b,))?.len()? >= 3 {
            blocks.push(cx.getattr("Path")?.call1((layout.asarray(&b)?,))?);
        }
    }
    let all = PySlice::full(py);
    for ring in rings.try_iter()? {
        let ring = ring?;
        if cx.getattr("LOT_MAX_PER_TILE")?.le(used)? {
            break;
        }
        let Some(lot) = layout.lot(cx, &ring)? else {
            continue;
        };
        // A pair of rows shares just one line at their heads.
        let paired = PySet::empty(py)?;
        for pair in lot.rows.try_iter()? {
            let [off, nose] = unpack(&pair?)?;
            if nose.gt(0)? {
                paired.add(round(&off.add(cx.getattr("LOT_SPOT_D_M")?)?, 3)?)?;
            }
        }
        for pair in lot.rows.try_iter()? {
            let [off, nose] = unpack(&pair?)?;
            if cx.getattr("LOT_MAX_PER_TILE")?.le(used)? {
                break;
            }
            let (centres, ok) = lot.row(cx, &layout, &off)?;
            for (i, d) in expanded.iter().enumerate() {
                let col = centres.get_item((&all, i % 2))?;
                let inside = if i < 2 {
                    col.call_method1("__ge__", (d,))?
                } else {
                    col.call_method1("__lt__", (d,))?
                };
                ok.call_method1(intern!(py, "__iand__"), (inside,))?;
            }
            for pa in &blocks {
                exclude(&ok, pa, &centres)?;
            }
            let room = cx.getattr("LOT_MAX_PER_TILE")?.sub(used)?;
            if room.lt(ok.call_method0("sum")?)? {
                let idx = np.call_method1("flatnonzero", (&ok,))?;
                ok.set_item(&all, false)?;
                ok.set_item(
                    idx.get_item(py.get_type::<PySlice>().call1((room,))?)?,
                    true,
                )?;
            }
            used += ok.call_method0("sum")?.extract::<usize>()?;
            if !ok.call_method0("any")?.is_truthy()? {
                continue;
            }
            let back = !paired.contains(round(&off, 3)?)?;
            let row = cx.call_method1(
                intern!(py, "_row_segs"),
                (
                    &lot.c, &lot.u, &lot.v, &lot.along, off, &lot.hw, nose, ok, back,
                ),
            )?;
            segments.call_method1(intern!(py, "extend"), (row,))?;
        }
    }
    let chunks = cx.call_method1(intern!(py, "_boxed_chunks"), (segments, bounds))?;
    if !chunks.is_truthy()? {
        return Ok(None);
    }
    let xy = PyList::empty(py);
    for ch in chunks.try_iter()? {
        for n in ch?.get_item("n")?.try_iter()? {
            let n = n?;
            xy.append((n.get_item(0)?, n.get_item(1)?))?;
        }
    }
    let pts = np.call_method1("array", (xy, &layout.f64type))?;
    Ok(Some((chunks, pts)))
}

/// pk_lot_lines' chunks with the ground z (2 n,) at their end points.
#[pyfunction]
pub(super) fn pk_lines_at<'p>(chunks: &Obj<'p>, z: &Obj<'p>) -> PyResult<Obj<'p>> {
    let py = chunks.py();
    for (i, ch) in chunks.try_iter()?.enumerate() {
        let ch = ch?;
        for j in 0..2 {
            let h = round(&float(&z.get_item(2 * i + j)?)?, 3)?;
            ch.get_item(intern!(py, "n"))?.get_item(j)?.set_item(2, h)?;
        }
    }
    Ok(chunks.clone())
}
