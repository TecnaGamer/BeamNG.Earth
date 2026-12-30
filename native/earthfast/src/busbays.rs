//! Deterministic bus bay geometry, placement and station memoization.
//! Keep station queries in source order, including early returns.
use numpy::{
    ndarray::arr2, IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    intern,
    prelude::*,
    types::{PyFloat, PyList, PyString, PyTuple},
};

mod arrays;
mod geo;
mod placement;
mod rows;
use geo::{add, div, dot, left, mul, neg, norm, reading, sub, Quad, P};
use placement::{place, usable};

type Obj<'py> = Bound<'py, PyAny>;
struct Ctx<'py> {
    py: Python<'py>,
    bs: Bound<'py, PyModule>,
    ctor: Obj<'py>,
}
impl<'py> Ctx<'py> {
    fn new(py: Python<'py>) -> PyResult<Self> {
        let bs = py.import(intern!(py, "busstations"))?;
        let ctor = py
            .import(intern!(py, "busbays"))?
            .getattr(intern!(py, "Bay"))?;
        Ok(Self { py, bs, ctor })
    }
}
#[derive(Clone)]
struct Ref<'py> {
    path: Obj<'py>,
    closed: bool,
    hw: f64,
    platform: bool,
}
type RefRow<'py> = (Obj<'py>, bool, f64, Bound<'py, PyString>);
/// The rows of a list of kerbs: (path, closed, half width) and, with N = 4, the kind.
fn ref_rows<'py, const N: usize>(rows: &Obj<'py>) -> PyResult<Vec<Ref<'py>>> {
    rows.try_iter()?
        .map(|row| {
            let row = row?.try_iter()?.collect::<PyResult<Vec<_>>>()?;
            if row.len() != N {
                return Err(PyValueError::new_err(format!(
                    "expected {N} values for a kerb, got {}",
                    row.len()
                )));
            }
            Ok(Ref {
                path: row[0].clone(),
                closed: row[1].is_truthy()?,
                hw: row[2].extract()?,
                platform: false,
            })
        })
        .collect()
}

fn count(x: f64) -> PyResult<usize> {
    if x.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    if x.is_infinite() {
        return Err(PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    if x >= usize::MAX as f64 {
        return Err(PyOverflowError::new_err(
            "Python int too large to convert to C ssize_t",
        ));
    }
    Ok((x as usize).max(1))
}

fn point(x: &Obj<'_>) -> PyResult<P> {
    if let Ok(a) = x.cast_exact::<PyArray1<f64>>() {
        if a.is_aligned() && a.len() == 2 {
            if let Ok(v) = a.try_readonly() {
                let v = v.as_array();
                return Ok([v[0], v[1]]);
            }
        }
    }
    Ok([x.get_item(0)?.extract()?, x.get_item(1)?.extract()?])
}
fn as_float<'py>(value: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = value.py();
    if value.is_exact_instance_of::<PyArray1<f64>>()
        || value.is_exact_instance_of::<PyArray2<f64>>()
    {
        return Ok(value.clone());
    }
    py.import("numpy")?
        .call_method1("asarray", (value, py.get_type::<PyFloat>()))
}
fn points(x: &Obj<'_>) -> PyResult<Vec<P>> {
    if let Ok(a) = x.cast_exact::<PyArray2<f64>>() {
        if a.is_aligned() && a.shape()[1] == 2 {
            if let Ok(v) = a.try_readonly() {
                return Ok(v
                    .as_array()
                    .rows()
                    .into_iter()
                    .map(|r| [r[0], r[1]])
                    .collect());
            }
        }
    }
    x.try_iter()?.map(|r| point(&r?)).collect()
}
fn array(py: Python<'_>, p: P) -> Obj<'_> {
    p.to_vec().into_pyarray(py).into_any()
}
fn label<'py>(py: Python<'py>, s: &str) -> Obj<'py> {
    PyString::new(py, s).into_any()
}
fn matrix<'py>(py: Python<'py>, pts: &[P]) -> Obj<'py> {
    arr2(pts).into_pyarray(py).into_any()
}
fn center(bay: &Obj<'_>) -> PyResult<P> {
    point(&bay.getattr(intern!(bay.py(), "c"))?)
}
fn new_bay<'py>(
    ctx: &Ctx<'py>,
    c: P,
    t: P,
    n: P,
    label: Obj<'py>,
    synth: bool,
) -> PyResult<Obj<'py>> {
    ctx.ctor.call1((
        array(ctx.py, c),
        array(ctx.py, t),
        array(ctx.py, n),
        label,
        synth,
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn bay_init<'py>(
    obj: &Obj<'py>,
    c: &Obj<'py>,
    t: &Obj<'py>,
    n: &Obj<'py>,
    label: &Obj<'py>,
    synth: &Obj<'py>,
    length: &Obj<'py>,
    width: &Obj<'py>,
) -> PyResult<()> {
    let py = obj.py();
    // Evaluate all conversions before mutating an existing Bay.
    let (c, t, n) = (as_float(c)?, as_float(t)?, as_float(n)?);
    obj.setattr(intern!(py, "c"), c)?;
    obj.setattr(intern!(py, "t"), t)?;
    obj.setattr(intern!(py, "n"), n)?;
    obj.setattr(intern!(py, "label"), label)?;
    obj.setattr(intern!(py, "synth"), synth)?;
    obj.setattr(intern!(py, "length"), length)?;
    obj.setattr(intern!(py, "width"), width)
}

struct Body {
    c: P,
    t: P,
    n: P,
    length: f64,
    width: f64,
}
impl Body {
    fn read(bay: &Obj<'_>) -> PyResult<Self> {
        let py = bay.py();
        Ok(Self {
            c: center(bay)?,
            t: point(&bay.getattr(intern!(py, "t"))?)?,
            n: point(&bay.getattr(intern!(py, "n"))?)?,
            length: bay.getattr(intern!(py, "length"))?.extract()?,
            width: bay.getattr(intern!(py, "width"))?.extract()?,
        })
    }
    fn finite(&self) -> bool {
        [self.c, self.t, self.n].into_iter().all(arrays::finite)
            && self.length.is_finite()
            && self.width.is_finite()
    }
    fn corners(&self, py: Python<'_>) -> PyResult<Quad> {
        if !self.finite() {
            return arrays::corners(py, self);
        }
        Ok(geo::corners(
            self.c,
            self.t,
            self.n,
            self.length,
            self.width,
        ))
    }
    fn rect(&self, py: Python<'_>) -> PyResult<Quad> {
        let [a, b, c, d] = self.corners(py)?;
        Ok([a, b, d, c])
    }
    fn samples(&self, py: Python<'_>) -> PyResult<[P; 12]> {
        if !self.finite() {
            return arrays::samples(py, self);
        }
        Ok(geo::samples(
            self.c,
            self.t,
            self.n,
            self.length,
            self.width,
        ))
    }
}
#[pyfunction]
fn bay_corners<'py>(bay: &Obj<'py>) -> PyResult<Bound<'py, PyTuple>> {
    let py = bay.py();
    PyTuple::new(py, Body::read(bay)?.corners(py)?.map(|p| array(py, p)))
}
fn direction<'py>(v: &Obj<'py>, orient: bool) -> PyResult<Obj<'py>> {
    let x = as_float(v)?;
    if x.cast_exact::<PyArray1<f64>>().is_ok_and(|a| a.len() == 2) {
        let p = point(&x)?;
        if arrays::finite(p) {
            let t = if orient { reading(p) } else { geo::unit(p) };
            return Ok(array(v.py(), t));
        }
    }
    if orient {
        arrays::reading(&x)
    } else {
        arrays::unit(&x)
    }
}
#[pyfunction]
fn bay_unit<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    direction(v, false)
}
#[pyfunction]
fn bay_reading<'py>(v: &Obj<'py>) -> PyResult<Obj<'py>> {
    direction(v, true)
}
#[pyfunction]
fn bay_rect<'py>(bay: &Obj<'py>) -> PyResult<Obj<'py>> {
    Ok(matrix(bay.py(), &Body::read(bay)?.rect(bay.py())?))
}
#[pyfunction]
fn bay_samples<'py>(bay: &Obj<'py>) -> PyResult<Obj<'py>> {
    Ok(matrix(bay.py(), &Body::read(bay)?.samples(bay.py())?))
}
#[pyfunction]
fn bay_sat_overlap<'py>(r1: &Obj<'py>, r2: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = r1.py();
    let (Some(a), Some(b)) = (arrays::clean(r1), arrays::clean(r2)) else {
        return arrays::sat(r1, r2);
    };
    let d = geo::sat(&a, &b);
    if d == 0.0 || d == 1e9 {
        return Ok(PyFloat::new(py, d).into_any());
    }
    py.import("numpy")?.call_method1("float64", (d,))
}

fn open<'py>(ctx: &Ctx<'py>, path: &Obj<'py>) -> PyResult<Obj<'py>> {
    ctx.bs.call_method1(intern!(ctx.py, "_open"), (path,))
}
type Hit<'py> = (f64, Obj<'py>, Obj<'py>);
fn project<'py>(
    ctx: &Ctx<'py>,
    path: &Obj<'py>,
    closed: bool,
    p: P,
) -> PyResult<Result<(f64, P, P), Hit<'py>>> {
    let path = as_float(path)?;
    let (rows, head) = if closed {
        (open(ctx, &path)?, Some(open(ctx, &path)?))
    } else {
        (path, None)
    };
    // A column-major path gives column-major steps, whose rows are strided views.
    let by_rows = |a: &Bound<'py, PyArray2<f64>>| {
        let (row, column) = (a.strides()[0], a.strides()[1]);
        row != 0 && row.unsigned_abs() >= column.unsigned_abs()
    };
    if arrays::finite(p) && rows.cast_exact::<PyArray2<f64>>().is_ok_and(by_rows) {
        if let Some(mut pts) = arrays::clean(&rows) {
            if closed {
                pts.push(pts[0]);
            }
            if let Some(hit) = geo::nearest(&pts, p) {
                return Ok(Ok(hit));
            }
        }
    }
    let pts = match head {
        Some(head) => arrays::closed(&rows, &head)?,
        None => rows,
    };
    arrays::nearest(&pts, p).map(Err)
}
fn nearest<'py>(ctx: &Ctx<'py>, path: &Obj<'py>, closed: bool, p: P) -> PyResult<(f64, P, P)> {
    match project(ctx, path, closed, p)? {
        Ok(hit) => Ok(hit),
        Err((d, q, t)) => Ok((d, point(&q)?, point(&t)?)),
    }
}
#[pyfunction]
fn bay_nearest<'py>(path: &Obj<'py>, closed: &Obj<'py>, p: &Obj<'py>) -> PyResult<Hit<'py>> {
    let py = path.py();
    Ok(
        match project(&Ctx::new(py)?, path, closed.is_truthy()?, point(p)?)? {
            Ok((d, q, t)) => (d, array(py, q), array(py, t)),
            Err(hit) => hit,
        },
    )
}

fn refs<'py>(ctx: &Ctx<'py>, st: &Obj<'py>) -> PyResult<Vec<Ref<'py>>> {
    let py = ctx.py;
    let mut out = Vec::new();
    for it in st.getattr(intern!(py, "platforms"))?.try_iter()? {
        let it = it?;
        let kind = it.get_item(intern!(py, "kind"))?;
        if kind.eq(intern!(py, "line"))? {
            let width = it
                .get_item(intern!(py, "tags"))?
                .call_method1(intern!(py, "get"), (intern!(py, "width"), intern!(py, "")))?;
            let hw = match py.get_type::<PyFloat>().call1((width,)) {
                Ok(x) => (x.extract::<f64>()? / 2.0).clamp(1.0, 4.0),
                Err(err) if err.is_instance_of::<PyValueError>(py) => 1.6,
                Err(err) => return Err(err),
            };
            out.push(Ref {
                path: as_float(&it.get_item(intern!(py, "xy"))?)?,
                closed: false,
                hw,
                platform: true,
            });
        } else if kind.eq(intern!(py, "polygon"))? {
            out.push(Ref {
                path: open(ctx, &it.get_item(intern!(py, "xy"))?)?,
                closed: true,
                hw: 0.,
                platform: true,
            });
        }
    }
    for it in st.getattr(intern!(py, "canopies"))?.try_iter()? {
        out.push(Ref {
            path: it?.get_item(intern!(py, "ring"))?,
            closed: true,
            hw: 0.,
            platform: false,
        });
    }
    Ok(out)
}
#[pyfunction]
fn bay_refs<'py>(st: &Obj<'py>) -> PyResult<Vec<RefRow<'py>>> {
    let py = st.py();
    Ok(refs(&Ctx::new(py)?, st)?
        .into_iter()
        .map(|r| {
            let kind = if r.platform {
                intern!(py, "platform")
            } else {
                intern!(py, "roof")
            };
            (r.path, r.closed, r.hw, kind.clone())
        })
        .collect())
}

fn side<'py>(ctx: &Ctx<'py>, st: &Obj<'py>, q: P, t: P, p: Option<P>) -> PyResult<P> {
    let n = left(t);
    let mut best: Option<(f64, P)> = None;
    for road in st.getattr(intern!(ctx.py, "roads"))?.try_iter()? {
        let (d, r, _) = nearest(ctx, &road?.get_item(intern!(ctx.py, "xy"))?, false, q)?;
        if best.is_none_or(|(old, _)| d < old) {
            best = Some((d, r));
        }
    }
    for target in [best.filter(|(d, _)| *d < 80.0).map(|(_, v)| v), p]
        .into_iter()
        .flatten()
    {
        let s = arrays::dot(ctx.py, arrays::minus(ctx.py, target, q)?, n)?;
        if s.abs() > 0.5 {
            return Ok(if s > 0. { n } else { neg(n) });
        }
    }
    Ok(n)
}
#[pyfunction]
fn bay_side<'py>(
    st: &Obj<'py>,
    q: &Obj<'py>,
    t: &Obj<'py>,
    p: Option<&Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = st.py();
    Ok(array(
        py,
        side(
            &Ctx::new(py)?,
            st,
            point(q)?,
            point(t)?,
            p.map(point).transpose()?,
        )?,
    ))
}

fn overlap(py: Python<'_>, a: &Quad, b: &Quad) -> PyResult<f64> {
    if a.iter().chain(b).all(|&p| arrays::finite(p)) {
        return Ok(geo::sat(a, b));
    }
    arrays::sat(&matrix(py, a), &matrix(py, b))?.extract()
}
/// The distance between two bays' centres.
fn apart(py: Python<'_>, a: P, b: P) -> PyResult<f64> {
    Ok(norm(arrays::minus(py, a, b)?))
}

fn clear(bay: &Obj<'_>, others: &[Obj<'_>]) -> PyResult<bool> {
    if others.is_empty() {
        return Ok(true);
    }
    let py = bay.py();
    let rect = Body::read(bay)?.rect(py)?;
    for other in others {
        if overlap(py, &rect, &Body::read(other)?.rect(py)?)? >= 0.5 {
            return Ok(false);
        }
    }
    Ok(true)
}

fn drop_overlaps(bays: Vec<Obj<'_>>) -> PyResult<Vec<Obj<'_>>> {
    let mut kept = Vec::new();
    let mut before: Vec<Body> = Vec::new();
    'next: for b in bays {
        let body = Body::read(&b)?;
        let py = b.py();
        for other in &before {
            if !(apart(py, body.c, other.c)? > 3.0
                && overlap(py, &body.rect(py)?, &other.rect(py)?)? < 0.5)
            {
                continue 'next;
            }
        }
        before.push(body);
        kept.push(b);
    }
    Ok(kept)
}

#[pyfunction]
fn bay_drop_overlaps<'py>(bays: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    drop_overlaps(bays.try_iter()?.collect::<PyResult<_>>()?)
}

/// str(k)
fn numeral(py: Python<'_>, k: usize) -> PyResult<Obj<'_>> {
    Ok(k.into_pyobject(py)?.str()?.into_any())
}

#[pyfunction]
fn bay_number(bays: &Obj<'_>) -> PyResult<()> {
    let py = bays.py();
    let (synth, label) = (intern!(py, "synth"), intern!(py, "label"));
    let taken = pyo3::types::PySet::empty(py)?;
    for b in bays.try_iter()? {
        let b = b?;
        if !b.getattr(synth)?.is_truthy()? {
            let old = b.getattr(label)?;
            if old.is_truthy()? {
                taken.add(old)?
            }
        }
    }
    let mut k = 0usize;
    for b in bays.try_iter()? {
        let b = b?;
        if !b.getattr(synth)?.is_truthy()? {
            continue;
        }
        loop {
            k += 1;
            let name = numeral(py, k)?;
            if !taken.contains(&name)? {
                b.setattr(label, name)?;
                break;
            }
        }
    }
    Ok(())
}

fn mapped_bay<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    stop: &Obj<'py>,
    refs: &[Ref<'py>],
) -> PyResult<Option<Obj<'py>>> {
    let mut best = None;
    for r in refs {
        let (d, q, t) = nearest(
            ctx,
            &r.path,
            r.closed,
            point(&stop.get_item(intern!(ctx.py, "xy"))?)?,
        )?;
        let offset = d - r.hw;
        if offset <= rows::REF && best.is_none_or(|(old, _, _, _)| offset < old) {
            best = Some((offset, q, t, r.hw))
        }
    }
    let bay = if let Some((_, q, t, hw)) = best {
        let n = side(
            ctx,
            st,
            q,
            t,
            Some(point(&stop.get_item(intern!(ctx.py, "xy"))?)?),
        )?;
        let c = add(q, mul(n, rows::offset(hw)));
        new_bay(
            ctx,
            c,
            reading(t),
            n,
            stop.get_item(intern!(ctx.py, "label"))?,
            false,
        )?
    } else {
        let Some(bay) = rows::road_bay(ctx, st, stop)? else {
            return Ok(None);
        };
        bay
    };
    place(ctx, st, &bay, true)
}

#[pyfunction]
fn bay_layout_bays<'py>(st: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = st.py();
    let key = intern!(py, "_bays");
    if let Some(cache) = st.getattr_opt(key)?.filter(|b| !b.is_none()) {
        return Ok(cache);
    }
    let ctx = Ctx::new(py)?;
    let refs = refs(&ctx, st)?;
    let mut bays = Vec::new();
    for stop in st.getattr(intern!(py, "bays"))?.try_iter()? {
        if let Some(bay) = mapped_bay(&ctx, st, &stop?, &refs)? {
            bays.push(bay)
        }
    }
    let mut bays = drop_overlaps(bays)?;
    let mapped = bays.len();
    let mut served = Vec::new();
    for r in &refs {
        for b in &bays {
            if nearest(&ctx, &r.path, r.closed, center(b)?)?.0 - r.hw <= rows::REF {
                if r.platform {
                    served.push(r.clone())
                }
                break;
            }
        }
    }
    bays.extend(rows::fill_edges(
        &ctx,
        st,
        &served,
        &bays,
        rows::SERVED_EDGE_MIN,
    )?);
    if mapped < rows::SYNTH_BELOW {
        // Repeat the reference queries in station order for the free kerbs.
        let mut free = Vec::new();
        'kerb: for r in &refs {
            for b in &bays[..mapped] {
                let d = nearest(&ctx, &r.path, r.closed, center(b)?)?.0 - r.hw;
                if d <= rows::REF || d.is_nan() {
                    continue 'kerb;
                }
            }
            free.push(r.clone())
        }
        for b in rows::synth_row(&ctx, st, &free)? {
            if let Some(b) = place(&ctx, st, &b, true)? {
                if bays.len() < rows::MAX_BAYS && clear(&b, &bays)? {
                    bays.push(b)
                }
            }
        }
    }
    if bays.len() < rows::SYNTH_BELOW && refs.is_empty() {
        // Each road candidate is tested against the same pre-row list.
        let previous = bays.len();
        for b in rows::road_row(&ctx, st)? {
            if clear(&b, &bays[..previous])? {
                bays.push(b)
            }
        }
    }
    let result = PyList::new(py, bays)?.into_any();
    bay_number(&result)?;
    st.setattr(key, &result)?;
    Ok(result)
}

#[pyfunction]
fn bay_lane_hit<'py>(st: &Obj<'py>, bay: &Obj<'py>) -> PyResult<bool> {
    placement::lane_hit(&Ctx::new(st.py())?, st, bay)
}
#[pyfunction]
fn bay_parallel_to_lanes<'py>(st: &Obj<'py>, bay: &Obj<'py>) -> PyResult<bool> {
    placement::parallel(&Ctx::new(st.py())?, st, bay)
}
#[pyfunction]
fn bay_shifted<'py>(_st: &Obj<'py>, bay: &Obj<'py>, along: f64) -> PyResult<Obj<'py>> {
    placement::shifted(&Ctx::new(bay.py())?, bay, along)
}
#[pyfunction]
fn bay_place<'py>(
    st: &Obj<'py>,
    bay: &Obj<'py>,
    parallel_ok: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    place(&Ctx::new(st.py())?, st, bay, parallel_ok.is_truthy()?)
}
#[pyfunction]
fn bay_usable<'py>(st: &Obj<'py>, bay: &Obj<'py>, lanes: &Obj<'py>) -> PyResult<bool> {
    usable(&Ctx::new(st.py())?, st, bay, lanes.is_truthy()?)
}
#[pyfunction]
fn bay_road_bay<'py>(st: &Obj<'py>, stop: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    rows::road_bay(&Ctx::new(st.py())?, st, stop)
}
#[pyfunction]
fn bay_road_row<'py>(st: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    rows::road_row(&Ctx::new(st.py())?, st)
}
#[pyfunction]
fn bay_fill_edges<'py>(
    st: &Obj<'py>,
    refs: &Obj<'py>,
    bays: Vec<Obj<'py>>,
    min_edge: f64,
) -> PyResult<Vec<Obj<'py>>> {
    rows::fill_edges(
        &Ctx::new(st.py())?,
        st,
        &ref_rows::<4>(refs)?,
        &bays,
        min_edge,
    )
}
#[pyfunction]
fn bay_synth_row<'py>(st: &Obj<'py>, refs: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    rows::synth_row(&Ctx::new(st.py())?, st, &ref_rows::<3>(refs)?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BUS_BAYS_ABI", 1)?;
    m.add("BUS_BAYS_KERB_GAP_M", rows::KERB_GAP)?;
    m.add_function(wrap_pyfunction!(bay_init, m)?)?;
    m.add_function(wrap_pyfunction!(bay_corners, m)?)?;
    m.add_function(wrap_pyfunction!(bay_unit, m)?)?;
    m.add_function(wrap_pyfunction!(bay_reading, m)?)?;
    m.add_function(wrap_pyfunction!(bay_nearest, m)?)?;
    m.add_function(wrap_pyfunction!(bay_refs, m)?)?;
    m.add_function(wrap_pyfunction!(bay_side, m)?)?;
    m.add_function(wrap_pyfunction!(bay_rect, m)?)?;
    m.add_function(wrap_pyfunction!(bay_sat_overlap, m)?)?;
    m.add_function(wrap_pyfunction!(bay_samples, m)?)?;
    m.add_function(wrap_pyfunction!(bay_lane_hit, m)?)?;
    m.add_function(wrap_pyfunction!(bay_parallel_to_lanes, m)?)?;
    m.add_function(wrap_pyfunction!(bay_shifted, m)?)?;
    m.add_function(wrap_pyfunction!(bay_place, m)?)?;
    m.add_function(wrap_pyfunction!(bay_usable, m)?)?;
    m.add_function(wrap_pyfunction!(bay_layout_bays, m)?)?;
    m.add_function(wrap_pyfunction!(bay_road_bay, m)?)?;
    m.add_function(wrap_pyfunction!(bay_road_row, m)?)?;
    m.add_function(wrap_pyfunction!(bay_number, m)?)?;
    m.add_function(wrap_pyfunction!(bay_fill_edges, m)?)?;
    m.add_function(wrap_pyfunction!(bay_drop_overlaps, m)?)?;
    m.add_function(wrap_pyfunction!(bay_synth_row, m)?)?;
    Ok(())
}
