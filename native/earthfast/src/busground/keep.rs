//! Keepout: how far inside the station's rings points are, and the way out of them.
use super::*;
use numpy::{IntoPyArray, PyArray2, PyArrayMethods, PyUntypedArrayMethods};

const NONE: f64 = -1e9;

/// A plain Keepout, not a subclass: its own methods are called here, a subclass' through Python.
fn plain(slf: &Obj<'_>) -> bool {
    let py = slf.py();
    slf.get_type()
        .getattr(intern!(py, "__base__"))
        .is_ok_and(|b| b.is(py.get_type::<PyAny>()))
}

/// [np.asarray(r, float) for r in rings if len(r) >= 3]
pub(super) fn kept<'py>(
    rings: impl Iterator<Item = PyResult<Obj<'py>>>,
) -> PyResult<Vec<Obj<'py>>> {
    let mut out = Vec::new();
    for r in rings {
        let r = r?;
        if r.len()? >= 3 {
            out.push(as_float(&r)?);
        }
    }
    Ok(out)
}

/// (r.min(0), r.max(0)); a corner on 0 is NumPy's choice between 0.0 and -0.0.
fn bounds<'py>(r: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = r.py();
    if let Some(p) = clean(r) {
        let (mut lo, mut hi) = (p[0], p[0]);
        for q in &p[1..] {
            lo = Point(lo.0.min(q.0), lo.1.min(q.1));
            hi = Point(hi.0.max(q.0), hi.1.max(q.1));
        }
        if [lo.0, lo.1, hi.0, hi.1].iter().all(|&v| v != 0.0) {
            return Ok((lo.arr(py).into_any(), hi.arr(py).into_any()));
        }
    }
    Ok((
        r.call_method1(intern!(py, "min"), (0,))?,
        r.call_method1(intern!(py, "max"), (0,))?,
    ))
}

#[pyfunction]
pub(super) fn bus_keep_init(slf: &Obj<'_>, rings: &Obj<'_>) -> PyResult<()> {
    let py = slf.py();
    let rings = kept(rings.try_iter()?)?;
    slf.setattr(intern!(py, "rings"), PyList::new(py, &rings)?)?;
    let boxes = rings.iter().map(bounds).collect::<PyResult<Vec<_>>>()?;
    slf.setattr(intern!(py, "boxes"), PyList::new(py, boxes)?)
}

#[pyfunction]
pub(super) fn bus_keep_bool(slf: &Obj<'_>) -> PyResult<bool> {
    slf.getattr(intern!(slf.py(), "rings"))?.is_truthy()
}

/// The rings and their boxes, a ring read when a point is first near it. None from any step: something here is not
/// clean float64, the general path answers.
struct Ground<'py> {
    rings: Vec<Obj<'py>>,
    boxes: Vec<(Point, Point)>,
    fields: Vec<Option<Sdf>>,
}
impl<'py> Ground<'py> {
    fn read(slf: &Obj<'py>) -> Option<Self> {
        let py = slf.py();
        let rings = slf.getattr(intern!(py, "rings")).ok()?;
        let boxes = slf.getattr(intern!(py, "boxes")).ok()?;
        let (rings, boxes) = (
            rings.cast_exact::<PyList>().ok()?,
            boxes.cast_exact::<PyList>().ok()?,
        );
        let boxes = boxes
            .iter()
            .map(|b| {
                let b = b.cast_exact::<PyTuple>().ok()?;
                if b.len() != 2 {
                    return None;
                }
                let (lo, hi) = (pair(&b.get_item(0).ok()?)?, pair(&b.get_item(1).ok()?)?);
                (tame2(lo) && tame2(hi)).then_some((lo, hi))
            })
            .collect::<Option<Vec<_>>>()?;
        let rings: Vec<_> = rings.iter().collect();
        let fields = rings.iter().map(|_| None).collect();
        Some(Self {
            rings,
            boxes,
            fields,
        })
    }
    /// How far inside the ground grown by margin p is (NONE: near no ring's box).
    fn depth(&mut self, p: Point, margin: f64) -> Option<f64> {
        let mut out = NONE;
        for (i, &(lo, hi)) in self.boxes.iter().enumerate().take(self.rings.len()) {
            if p.0 >= lo.0 - margin
                && p.0 <= hi.0 + margin
                && p.1 >= lo.1 - margin
                && p.1 <= hi.1 + margin
            {
                if self.fields[i].is_none() {
                    self.fields[i] =
                        Some(Sdf::new(&clean(&self.rings[i]).filter(|r| r.len() >= 3)?));
                }
                let d = self.fields[i].as_ref()?.at(p) + margin;
                if d > out {
                    out = d;
                }
            }
        }
        Some(out)
    }
}

/// A margin the kernels take: tame, and not -0.0 (the only one whose sum with a -0.0 distance keeps the sign).
fn margin_of(x: &Obj<'_>) -> Option<f64> {
    number(x).filter(|&m| tame(m) && !(m == 0.0 && m.is_sign_negative()))
}

fn depths(slf: &Obj<'_>, pts: &Obj<'_>, margin: &Obj<'_>) -> Option<Vec<f64>> {
    let margin = margin_of(margin)?;
    let pts = xy(pts).or_else(|| Some(vec![pair(pts)?]))?;
    let mut ground = Ground::read(slf)?;
    pts.into_iter().map(|p| ground.depth(p, margin)).collect()
}

fn depth<'py>(slf: &Obj<'py>, pts: &Obj<'py>, margin: &Obj<'py>) -> PyResult<Obj<'py>> {
    match depths(slf, pts, margin) {
        Some(d) => Ok(d.into_pyarray(slf.py()).into_any()),
        None => general::depth(slf, pts, margin),
    }
}

#[pyfunction]
pub(super) fn bus_keep_depth<'py>(
    slf: &Obj<'py>,
    pts: &Obj<'py>,
    margin: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    depth(slf, pts, margin)
}

#[pyfunction]
pub(super) fn bus_keep_contains<'py>(
    slf: &Obj<'py>,
    pts: &Obj<'py>,
    margin: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = slf.py();
    if !slf.getattr(intern!(py, "rings"))?.is_truthy()? {
        let n = match xy(pts) {
            Some(p) => p.len(),
            None => {
                let a = np(py)?.call_method1(intern!(py, "asarray"), (pts,))?;
                a.call_method1(intern!(py, "reshape"), (-1, 2))?.len()?
            }
        };
        return Ok(vec![false; n].into_pyarray(py).into_any());
    }
    let d = if !plain(slf) {
        slf.call_method1(intern!(py, "depth"), (pts, margin))?
    } else if let Some(d) = depths(slf, pts, margin) {
        return Ok(d
            .into_iter()
            .map(|v| v > 0.0)
            .collect::<Vec<_>>()
            .into_pyarray(py)
            .into_any());
    } else {
        general::depth(slf, pts, margin)?
    };
    d.rich_compare(0.0, pyo3::pyclass::CompareOp::Gt)
}

/// A ring's outline (opened), and whether it runs clockwise.
struct Outline {
    ring: Vec<Point>,
    clockwise: bool,
}
impl Outline {
    fn new(r: &[Point]) -> Option<Self> {
        let ring = open(r).to_vec();
        let n = ring.len();
        if n < 3 {
            return None;
        }
        let x: Vec<f64> = ring.iter().map(|p| p.0).collect();
        let y: Vec<f64> = ring.iter().map(|p| p.1).collect();
        let next = |v: &[f64]| -> Vec<f64> { (0..n).map(|i| v[(i + 1) % n]).collect() };
        let area = dot1(&x, &next(&y)) - dot1(&next(&x), &y);
        Some(Self {
            ring,
            clockwise: area < 0.0,
        })
    }
    /// (the nearest point of the outline to p, the unit vector from it into the ring, their distance)
    fn nearest(&self, p: Point) -> (Point, Point, f64) {
        let (mut best, mut q, mut ab) = (f64::INFINITY, Point::default(), Point::default());
        for (i, &a) in self.ring.iter().enumerate() {
            let e = self.ring[(i + 1) % self.ring.len()] - a;
            let (d, x, y) = crate::stationgeom::seg_foot(a.0, a.1, e.0, e.1, p.0, p.1);
            if d < best {
                (best, q, ab) = (d, Point(x, y), e);
            }
        }
        let edge = ab / ab.norm().max(1e-9);
        let normal = edge.left(); // (left of a counter-clockwise ring: inward)
        (q, if self.clockwise { -normal } else { normal }, best)
    }
}

#[pyfunction]
pub(super) fn bus_keep_nearest_edge<'py>(
    ring: &Obj<'py>,
    p: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    // (a column-major ring makes NumPy's answer a view of another stride)
    let rows = |r: &Obj<'py>| {
        let s = r.cast_exact::<PyArray2<f64>>().ok()?;
        let s = s.strides();
        (s[0].unsigned_abs() >= s[1].unsigned_abs()).then_some(())?;
        Outline::new(&clean(r)?)
    };
    if let (Some(at), Some(o)) = (pair(p).filter(|&p| tame2(p)), rows(ring)) {
        let (q, normal, _) = o.nearest(at);
        return Ok((
            q.arr(ring.py()).into_any(),
            normal.arr(ring.py()).into_any(),
        ));
    }
    general::nearest_edge(ring, p)
}

/// Where the points of pts on the ground move to: across the nearest ring edge whose far side is not another ring's
/// ground (the yard is many touching rectangles); no such edge: the point stays.
fn moves(slf: &Obj<'_>, pts: &Obj<'_>, margin: &Obj<'_>) -> Option<Vec<(usize, Point)>> {
    let mut ground = Ground::read(slf)?;
    let mut inside = Vec::new();
    for (i, p) in xy(pts)?.into_iter().enumerate() {
        if ground.depth(p, 0.0)? > 0.0 {
            inside.push((i, p));
        }
    }
    let mut out = Vec::new();
    if inside.is_empty() {
        return Some(out);
    }
    let margin = number(margin).filter(|&m| tame(m))?;
    let rings: Vec<_> = ground
        .rings
        .iter()
        .map(|r| Outline::new(&clean(r)?))
        .collect::<Option<_>>()?;
    for (i, p) in inside {
        let mut ways: Vec<_> = rings.iter().map(|r| r.nearest(p)).collect();
        ways.sort_by(|a, b| a.2.total_cmp(&b.2));
        'ways: for (q, inward, _) in ways {
            for grow in [margin, margin + 3.0, margin + 8.0] {
                let t = q - inward * grow;
                if !(ground.depth(t, 0.0)? > 0.0) {
                    out.push((i, t));
                    break 'ways;
                }
            }
        }
    }
    Some(out)
}

#[pyfunction]
pub(super) fn bus_keep_push_out<'py>(
    slf: &Obj<'py>,
    pts: &Obj<'py>,
    margin: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = slf.py();
    let pts = np(py)?
        .call_method1(intern!(py, "array"), (pts, py.get_type::<PyFloat>()))?
        .call_method1(intern!(py, "reshape"), (-1, 2))?;
    if !slf.getattr(intern!(py, "rings"))?.is_truthy()? {
        return Ok(pts);
    }
    if plain(slf) {
        if let Some(m) = moves(slf, &pts, margin) {
            if !m.is_empty() {
                let mut a = pts.cast_exact::<PyArray2<f64>>()?.try_readwrite()?;
                let mut a = a.as_array_mut();
                for (i, t) in m {
                    (a[[i, 0]], a[[i, 1]]) = (t.0, t.1);
                }
            }
            return Ok(pts);
        }
    }
    general::push_out(slf, &pts, margin)?;
    Ok(pts)
}

/// The same steps by NumPy's operations.
mod general {
    use super::*;
    use pyo3::pyclass::CompareOp::{Ge, Le};

    pub(super) fn depth<'py>(
        slf: &Obj<'py>,
        pts: &Obj<'py>,
        margin: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let py = slf.py();
        let (np, bm) = (np(py)?, bm(py)?);
        let pts = np
            .call_method1("asarray", (pts, py.get_type::<PyFloat>()))?
            .call_method1("reshape", (-1, 2))?;
        let out = np.call_method1("full", (pts.len()?, NONE))?;
        let both = (slf.getattr("rings")?, slf.getattr("boxes")?);
        for item in py
            .import("builtins")?
            .call_method1("zip", both)?
            .try_iter()?
        {
            let (r, corners) = two(&item?)?;
            let (lo, hi) = two(&corners)?;
            let low = |i: usize| column(&pts, i)?.rich_compare(lo.get_item(i)?.sub(margin)?, Ge);
            let high = |i: usize| column(&pts, i)?.rich_compare(hi.get_item(i)?.add(margin)?, Le);
            let near = low(0)?
                .bitand(high(0)?)?
                .bitand(low(1)?)?
                .bitand(high(1)?)?;
            let near = np.call_method1("flatnonzero", (near,))?;
            if near.len()? > 0 {
                let was = out.get_item(&near)?;
                let d = bm
                    .call_method1("_sd_ring", (r, pts.get_item(&near)?))?
                    .add(margin)?;
                out.set_item(&near, np.call_method1("maximum", (was, d))?)?;
            }
        }
        Ok(out)
    }

    pub(super) fn nearest_edge<'py>(
        ring: &Obj<'py>,
        p: &Obj<'py>,
    ) -> PyResult<(Obj<'py>, Obj<'py>)> {
        let py = ring.py();
        let (np, dnp) = (np(py)?, py.import("dnp")?);
        let float = py.get_type::<PyFloat>();
        let ring = bs(py)?.call_method1("_open", (np.call_method1("asarray", (ring, float))?,))?;
        let axis = PyDict::new(py);
        axis.set_item("axis", 0)?;
        let b = np.call_method("roll", (&ring, -1), Some(&axis))?;
        let ab = b.sub(&ring)?;
        let along = |i: usize| p.get_item(i)?.sub(column(&ring, i)?)?.mul(column(&ab, i)?);
        let up = along(0)?.add(along(1)?)?;
        let sq = ab.mul(&ab)?.call_method1("sum", (1,))?;
        let t = up.div(np.call_method1("maximum", (sq, 1e-9))?)?;
        let t = np.call_method1("clip", (t, 0.0, 1.0))?;
        let t = t.get_item((pyo3::types::PySlice::full(py), py.None()))?;
        let q = ring.add(ab.mul(t)?)?;
        let k = np.call_method1("argmin", (hypot(&q.sub(p)?.getattr("T")?)?,))?;
        let k: isize = py.get_type::<PyInt>().call1((k,))?.extract()?;
        let len = double(&hypot(&ab.get_item(k)?)?)?;
        let edge = ab.get_item(k)?.div(if 1e-9 > len { 1e-9 } else { len })?;
        let mut normal =
            np.call_method1("array", ([edge.get_item(1)?.neg()?, edge.get_item(0)?],))?;
        let (x, y) = (column(&ring, 0)?, column(&ring, 1)?);
        let left = dnp.call_method1("dot", (&x, np.call_method1("roll", (&y, -1))?))?;
        let right = dnp.call_method1("dot", (np.call_method1("roll", (&x, -1))?, &y))?;
        if double(&left.sub(right)?)? < 0.0 {
            normal = normal.neg()?;
        }
        Ok((q.get_item(k)?, normal))
    }

    /// Moves the points of pts, an array of its own, in place.
    pub(super) fn push_out<'py>(slf: &Obj<'py>, pts: &Obj<'py>, margin: &Obj<'py>) -> PyResult<()> {
        let py = slf.py();
        let np = np(py)?;
        let own = plain(slf);
        let contains = |p: &Obj<'py>| {
            let zero = PyFloat::new(py, 0.0).into_any();
            if own {
                bus_keep_contains(slf, p, &zero)
            } else {
                slf.call_method1("contains", (p, zero))
            }
        };
        for i in np
            .call_method1("flatnonzero", (contains(pts)?,))?
            .try_iter()?
        {
            let i = i?;
            let mut ways = Vec::new();
            let mut dists = Vec::new();
            for r in slf.getattr("rings")?.try_iter()? {
                let (q, inward) = bus_keep_nearest_edge(&r?, &pts.get_item(&i)?)?;
                dists.push(double(&hypot(&q.sub(pts.get_item(&i)?)?)?)?);
                ways.push((q, inward));
            }
            // (Python's own sort: its answer among NaNs)
            let key = PyDict::new(py);
            key.set_item("key", PyList::new(py, &dists)?.getattr("__getitem__")?)?;
            let order = PyList::new(py, 0..ways.len())?;
            order.call_method("sort", (), Some(&key))?;
            'ways: for k in order.iter() {
                let (q, inward) = &ways[k.extract::<usize>()?];
                for grow in [margin.clone(), margin.add(3.0)?, margin.add(8.0)?] {
                    let t = q.sub(inward.mul(grow)?)?;
                    if !contains(&t.get_item(py.None())?)?
                        .get_item(0)?
                        .is_truthy()?
                    {
                        pts.set_item(&i, t)?;
                        break 'ways;
                    }
                }
            }
        }
        Ok(())
    }
}
