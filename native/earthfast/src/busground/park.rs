//! The bays a parked bus may stand at, and their rows in a tile.
use super::*;
use crate::roadnet::pyfloat::py_round;
use busstation::{array, distance, inside, rows as table};
use std::f64::consts::PI;

/// math.degrees(dmath.atan2(y, x)) % 360.0
fn bearing(py: Python<'_>, y: f64, x: f64) -> PyResult<f64> {
    if y.is_finite() && x.is_finite() {
        let r = (y.datan2(x) * (180.0 / PI)) % 360.0;
        return Ok(if r < 0.0 { r + 360.0 } else { r + 0.0 });
    }
    general::bearing(PyFloat::new(py, y).as_any(), PyFloat::new(py, x).as_any())
}

/// A direction: of plain floats, or an array of another kind.
enum Way<'py> {
    Plain(Point),
    Other(Obj<'py>),
}
/// (its distance, its direction beside the bay) of a lane.
type Beside<'py> = (f64, Option<Way<'py>>);

/// The lane's distance from the bay's centre and, when it is a one-way lane nearer than `best`, its direction there.
fn beside<'py>(lane: &Obj<'py>, bay: &Obj<'py>, best: Option<f64>) -> PyResult<Beside<'py>> {
    let py = lane.py();
    let nearer = |d: f64| d < 6.0 && best.is_none_or(|b| d < b);
    let path = lane.get_item(intern!(py, "xy"))?;
    let c = bay.getattr(intern!(py, "c"))?;
    let read = clean(&path)
        .filter(|p| p.len() >= 2)
        .zip(pair(&c).filter(|&p| tame2(p)));
    let Some((path, c)) = read else {
        return general::beside(lane, bay, nearer);
    };
    let d = distance(&path, c, false);
    if !nearer(d) {
        return Ok((d, None));
    }
    let (mut k, mut least) = (0, f64::INFINITY);
    for (i, s) in path.windows(2).enumerate() {
        let m = ((s[0] + s[1]) * 0.5 - c).norm();
        if m < least {
            (k, least) = (i, m);
        }
    }
    let along = path[k + 1] - path[k];
    let oneway = lane.get_item(intern!(py, "oneway"))?.is_truthy()?;
    let len = along.norm();
    Ok((d, (oneway && len > 1e-6).then(|| Way::Plain(along / len))))
}

fn heading(st: &Obj<'_>, bay: &Obj<'_>) -> PyResult<f64> {
    let py = st.py();
    let own = as_float(&bay.getattr(intern!(py, "t"))?)?;
    let mut best: Option<(f64, Way<'_>)> = None;
    for lane in st.getattr(intern!(py, "lanes"))?.try_iter()? {
        if let (d, Some(way)) = beside(&lane?, bay, best.as_ref().map(|b| b.0))? {
            best = Some((d, way));
        }
    }
    let way = best.map_or(Way::Other(own), |b| b.1);
    let t = match way {
        Way::Plain(t) => return bearing(py, t.1, t.0),
        Way::Other(t) => t,
    };
    match pair(&t) {
        Some(t) => bearing(py, t.1, t.0),
        None => general::bearing(&t.get_item(1)?, &t.get_item(0)?),
    }
}

#[pyfunction]
pub(super) fn bus_park_heading(st: &Obj<'_>, bay: &Obj<'_>) -> PyResult<f64> {
    heading(st, bay)
}

/// Is any point of the bus on the raised walking ground, or off the yard's asphalt?
fn on_pavement(st: &Obj<'_>, pts: &Obj<'_>, yard: &Obj<'_>) -> PyResult<bool> {
    let py = st.py();
    let walk = bm(py)?.call_method1(intern!(py, "_walk_ok"), (st, pts))?;
    if walk.call_method0(intern!(py, "any"))?.is_truthy()? {
        return Ok(true);
    }
    if !yard.is_truthy()? {
        return Ok(false);
    }
    let rings = yard
        .cast_exact::<PyList>()
        .ok()
        .and_then(|y| y.iter().map(|r| xy(&r)).collect::<Option<Vec<_>>>());
    match rings.zip(xy(pts)) {
        Some((rings, pts)) => Ok(pts.iter().any(|&q| !rings.iter().any(|r| inside(r, q)))),
        None => general::off_yard(pts, yard),
    }
}

#[pyfunction]
pub(super) fn bus_park_on_pavement(st: &Obj<'_>, pts: &Obj<'_>, yard: &Obj<'_>) -> PyResult<bool> {
    on_pavement(st, pts, yard)
}

/// Is any of the points in one of the station's buildings? halls: their rings, read once (None: not all plain).
fn in_building<'py>(
    st: &Obj<'py>,
    halls: &Option<Vec<Vec<Point>>>,
    pts: &[Obj<'py>],
) -> PyResult<bool> {
    let plain: Option<Vec<Point>> = pts.iter().map(pair).collect();
    match (halls, plain) {
        (Some(halls), Some(pts)) => Ok(halls.iter().any(|r| pts.iter().any(|&q| inside(r, q)))),
        _ => general::in_building(st, pts),
    }
}

fn halls(st: &Obj<'_>) -> Option<Vec<Vec<Point>>> {
    let py = st.py();
    let all = st.getattr(intern!(py, "buildings")).ok()?;
    let all = all.cast_exact::<PyList>().ok()?;
    all.iter()
        .map(|it| {
            xy(&it
                .cast_exact::<PyDict>()
                .ok()?
                .get_item(intern!(py, "xy"))
                .ok()??)
        })
        .collect()
}

/// The 15 points of a bus standing in the bay: five along it, three across.
fn footprint<'py>(c: &Obj<'py>, bay: &Obj<'py>, size: [&Obj<'py>; 2]) -> PyResult<Obj<'py>> {
    let py = bay.py();
    let (t, n) = (
        bay.getattr(intern!(py, "t"))?,
        bay.getattr(intern!(py, "n"))?,
    );
    let point = |x: &Obj<'py>| pair(x).filter(|&p| tame2(p));
    let size2 = number(size[0])
        .zip(number(size[1]))
        .filter(|&(l, w)| tame(l) && tame(w));
    let (Some(c0), Some(t0), Some(n0), Some((len, wid))) = (point(c), point(&t), point(&n), size2)
    else {
        return general::footprint(c, bay, size);
    };
    let mut out = Vec::with_capacity(15);
    for sx in [-1.0, -0.5, 0.0, 0.5, 1.0] {
        for sy in [-1.0, 0.0, 1.0] {
            out.push(c0 + t0 * sx * len / 2.0 + n0 * sy * wid / 2.0);
        }
    }
    Ok(array(py, &out).into_any())
}

/// The bay's place in the station's order: a hash of its centre (the same one in every tile and process).
fn draw(st: &Obj<'_>, c: &Obj<'_>) -> PyResult<u32> {
    let py = st.py();
    let key = (
        st.getattr(intern!(py, "fid"))?,
        c.get_item(0)?,
        c.get_item(1)?,
    );
    let text = intern!(py, "%s|%.1f|%.1f")
        .as_any()
        .rem(key)?
        .call_method0(intern!(py, "encode"))?;
    let sum = py
        .import(intern!(py, "hashlib"))?
        .call_method1(intern!(py, "sha1"), (text,))?;
    let sum: Vec<u8> = sum.call_method0(intern!(py, "digest"))?.extract()?;
    Ok(sum[..4].iter().fold(0, |h, &b| h << 8 | u32::from(b)))
}

/// Do the two bays' centres stand 14 m apart?
fn apart(a: &Obj<'_>, b: &Obj<'_>) -> PyResult<bool> {
    let c = intern!(a.py(), "c");
    let (a, b) = (a.getattr(c)?, b.getattr(c)?);
    match pair(&a).zip(pair(&b)) {
        Some((p, q)) if tame2(p) && tame2(q) => Ok((p - q).norm() >= 14.0),
        _ => general::apart(&a, &b),
    }
}

fn bays<'py>(st: &Obj<'py>, per_station: &Obj<'py>, size: [&Obj<'py>; 2]) -> PyResult<Obj<'py>> {
    let py = st.py();
    let memo = intern!(py, "_bus_bays");
    let got = st
        .getattr(intern!(py, "__dict__"))?
        .call_method1(intern!(py, "get"), (memo,))?;
    if !got.is_none() {
        return Ok(got);
    }
    let yard = py
        .import(intern!(py, "busyard"))?
        .call_method1(intern!(py, "yard_polys"), (st,))?;
    let (halls, mut cand) = (halls(st), Vec::new());
    let layout = py
        .import(intern!(py, "busbays"))?
        .call_method1(intern!(py, "layout_bays"), (st,))?;
    for b in layout.try_iter()? {
        let b = b?;
        if !b.getattr(intern!(py, "label"))?.is_truthy()?
            && !b.getattr(intern!(py, "synth"))?.is_truthy()?
        {
            continue;
        }
        let c = as_float(&b.getattr(intern!(py, "c"))?)?;
        if in_building(st, &halls, std::slice::from_ref(&c))? {
            continue;
        }
        let corners = b.call_method0(intern!(py, "corners"))?;
        let corners = corners
            .try_iter()?
            .map(|q| as_float(&q?))
            .collect::<PyResult<Vec<_>>>()?;
        if in_building(st, &halls, &corners)? {
            continue;
        }
        let pts = footprint(&c, &b, size)?;
        if st.getattr(intern!(py, "lanes"))?.is_truthy()?
            || st.getattr(intern!(py, "mouths"))?.is_truthy()?
        {
            let how = PyDict::new(py);
            how.set_item(intern!(py, "pad"), 0.3)?;
            how.set_item(intern!(py, "mouths"), true)?;
            let shut = bs(py)?.call_method(intern!(py, "lane_blocked"), (st, &pts), Some(&how))?;
            if shut.call_method0(intern!(py, "any"))?.is_truthy()? {
                continue; // (a bus here would close a lane)
            }
        }
        if on_pavement(st, &pts, &yard)? {
            continue; // (the user 2026-11-09: "on the pavement": a bus stands on the asphalt)
        }
        cand.push((draw(st, &c)?, b));
    }
    cand.sort_by_key(|x| x.0);
    let out = PyList::empty(py);
    let mut taken: Vec<Obj<'py>> = Vec::new();
    'next: for (_, b) in cand {
        if out.len().into_pyobject(py)?.ge(per_station)? {
            break;
        }
        for o in &taken {
            if !apart(&b, o)? {
                continue 'next;
            }
        }
        out.append((&b, heading(st, &b)?))?;
        taken.push(b);
    }
    st.setattr(memo, &out)?;
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn bus_park_bays<'py>(
    st: &Obj<'py>,
    per_station: &Obj<'py>,
    length: &Obj<'py>,
    width: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    bays(st, per_station, [length, width])
}

/// The bays' centres and the points a metre before them along their headings, both in the station's own frame.
fn noses<'py>(bays: &Obj<'py>) -> PyResult<[Obj<'py>; 2]> {
    let py = bays.py();
    let read = || -> Option<Vec<(Point, f64)>> {
        bays.cast_exact::<PyList>()
            .ok()?
            .iter()
            .map(|row| {
                let row = row.cast_exact::<PyTuple>().ok()?;
                if row.len() != 2 {
                    return None;
                }
                let c = pair(&row.get_item(0).ok()?.getattr(intern!(py, "c")).ok()?)?;
                let h = row.get_item(1).ok()?.cast_exact::<PyFloat>().ok()?.value();
                (tame2(c) && h.is_finite()).then_some((c, h))
            })
            .collect()
    };
    let Some(rows) = read() else {
        return general::noses(bays);
    };
    let c: Vec<Point> = rows.iter().map(|r| r.0).collect();
    let tip: Vec<Point> = rows
        .iter()
        .map(|&(c, h)| {
            let h = h * (PI / 180.0);
            c + Point(h.dcos(), h.dsin())
        })
        .collect();
    Ok([array(py, &c).into_any(), array(py, &tip).into_any()])
}

/// The points of an (n, 2) array as `for x, y in a.tolist()` gives them.
fn listed(a: &Obj<'_>) -> PyResult<Vec<Point>> {
    match xy(a) {
        Some(p) => Ok(p),
        None => a
            .call_method0("tolist")?
            .try_iter()?
            .map(|r| {
                let (x, y) = two(&r?)?;
                Ok(Point(double(&x)?, double(&y)?))
            })
            .collect(),
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn bus_park_rows<'py>(
    frame: &Obj<'py>,
    md: &Obj<'py>,
    bounds: &Obj<'py>,
    elev: &Obj<'py>,
    per_station: &Obj<'py>,
    length: &Obj<'py>,
    width: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = frame.py();
    let out = PyList::empty(py);
    if md.is_none() || !bs(py)?.getattr(intern!(py, "ON"))?.is_truthy()? {
        return Ok(out);
    }
    let bs = bs(py)?;
    let [x0, y0, x1, y1] = four(bounds)?;
    let mut pend = Vec::new();
    // (the stations as laid out once per group, the bays moved into frame: laid out again for each road tile they were
    // ~3 s of each in Lower Manhattan, 2026-11-11; and the bays a hash of their centre picks are the same in every tile)
    let shared = PyDict::new(py);
    shared.set_item(intern!(py, "shared"), true)?;
    let found = bs.call_method(
        intern!(py, "stations_near"),
        (md, frame, bounds),
        Some(&shared),
    )?;
    for st in found.try_iter()? {
        let st = st?;
        if !st.call_method0(intern!(py, "confident"))?.is_truthy()? {
            continue;
        }
        let bays = bays(&st, per_station, [length, width])?;
        if !bays.is_truthy()? {
            continue;
        }
        let from = frame_of(&st, frame)?;
        let [c, tip] = noses(&bays)?;
        let moved = |p: Obj<'py>| bs.call_method1(intern!(py, "to_frame"), (&from, frame, p));
        let (c, tip) = (moved(c)?, moved(tip)?);
        for (p, q) in listed(&c)?.into_iter().zip(listed(&tip)?) {
            if x0 <= p.0 && p.0 < x1 && y0 <= p.1 && p.1 < y1 {
                pend.push((p, bearing(py, q.1 - p.1, q.0 - p.0)?));
            }
        }
    }
    if pend.is_empty() {
        return Ok(out);
    }
    let at = table(py, pend.iter().map(|(p, _)| [p.0, p.1]).collect());
    let z = bm(py)?.call_method1(intern!(py, "ground"), (frame, elev, at))?;
    let z = match values(&z) {
        Some(z) => z,
        None => z
            .try_iter()?
            .take(pend.len())
            .map(|v| double(&v?))
            .collect::<PyResult<_>>()?,
    };
    for ((p, h), z) in pend.into_iter().zip(z) {
        let row = [
            py_round(p.0, 2),
            py_round(p.1, 2),
            py_round(z, 2),
            py_round(h, 1),
        ];
        let row = PyList::new(py, row)?;
        row.append(kind)?;
        out.append(row)?;
    }
    Ok(out)
}

/// The same steps by NumPy's and Python's operations.
mod general {
    use super::*;

    pub(super) fn bearing(y: &Obj<'_>, x: &Obj<'_>) -> PyResult<f64> {
        let py = y.py();
        let a = py.import("dmath")?.call_method1("atan2", (y, x))?;
        double(
            &py.import("math")?
                .call_method1("degrees", (a,))?
                .rem(360.0)?,
        )
    }

    pub(super) fn beside<'py>(
        lane: &Obj<'py>,
        bay: &Obj<'py>,
        nearer: impl Fn(f64) -> bool,
    ) -> PyResult<Beside<'py>> {
        let py = lane.py();
        let np = np(py)?;
        let c = bay.getattr("c")?;
        let d =
            bs(py)?.call_method1("path_dist", (lane.get_item("xy")?, c.get_item(py.None())?))?;
        let d = double(&d.get_item(0)?)?;
        if !nearer(d) {
            return Ok((d, None));
        }
        let path = as_float(&lane.get_item("xy")?)?;
        let axis = PyDict::new(py);
        axis.set_item("axis", 0)?;
        let seg = hypot(
            &np.call_method("diff", (&path,), Some(&axis))?
                .getattr("T")?,
        )?;
        let mut k = 0isize;
        if seg.len()? > 0 {
            let mid = cut(&path, None, Some(-1))?.add(cut(&path, Some(1), None)?)?;
            let off = PyFloat::new(py, 0.5).as_any().mul(mid)?.sub(&c)?;
            k = np
                .call_method1("argmin", (hypot(&off.getattr("T")?)?,))?
                .extract()?;
        }
        let along = path.get_item(k + 1)?.sub(path.get_item(k)?)?;
        if lane.get_item("oneway")?.is_truthy()? {
            let len = double(&hypot(&along)?)?;
            if len > 1e-6 {
                return Ok((d, Some(Way::Other(along.div(len)?))));
            }
        }
        Ok((d, None))
    }

    fn contains(ring: &Obj<'_>, q: &Obj<'_>) -> PyResult<bool> {
        bs(q.py())?.call_method1("contains", (ring, q))?.is_truthy()
    }

    pub(super) fn off_yard(pts: &Obj<'_>, yard: &Obj<'_>) -> PyResult<bool> {
        'point: for q in pts.try_iter()? {
            let q = q?;
            for r in yard.try_iter()? {
                if contains(&r?, &q)? {
                    continue 'point;
                }
            }
            return Ok(true);
        }
        Ok(false)
    }

    pub(super) fn in_building<'py>(st: &Obj<'py>, pts: &[Obj<'py>]) -> PyResult<bool> {
        for it in st.getattr("buildings")?.try_iter()? {
            let it = it?;
            for q in pts {
                if contains(&it.get_item("xy")?, q)? {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }

    pub(super) fn footprint<'py>(
        c: &Obj<'py>,
        bay: &Obj<'py>,
        size: [&Obj<'py>; 2],
    ) -> PyResult<Obj<'py>> {
        let py = bay.py();
        let side = |name: &str, s: f64, by: &Obj<'py>| {
            as_float(&bay.getattr(name)?)?.mul(s)?.mul(by)?.div(2.0)
        };
        let pts = PyList::empty(py);
        for sx in [-1.0, -0.5, 0.0, 0.5, 1.0] {
            for sy in [-1.0, 0.0, 1.0] {
                pts.append(
                    c.add(side("t", sx, size[0])?)?
                        .add(side("n", sy, size[1])?)?,
                )?;
            }
        }
        np(py)?.call_method1("array", (pts,))
    }

    pub(super) fn apart(a: &Obj<'_>, b: &Obj<'_>) -> PyResult<bool> {
        let np = np(a.py())?;
        let d = np
            .call_method1("asarray", (a,))?
            .sub(np.call_method1("asarray", (b,))?)?;
        Ok(double(&hypot(&d)?)? >= 14.0)
    }

    pub(super) fn noses<'py>(bays: &Obj<'py>) -> PyResult<[Obj<'py>; 2]> {
        let py = bays.py();
        let (np, dnp) = (np(py)?, py.import("dnp")?);
        let (c, h) = (PyList::empty(py), PyList::empty(py));
        for row in bays.try_iter()? {
            let (b, _) = two(&row?)?;
            c.append(cut(&as_float(&b.getattr("c")?)?, None, Some(2))?)?;
        }
        let c = np.call_method1("array", (c,))?;
        for row in bays.try_iter()? {
            h.append(two(&row?)?.1)?;
        }
        let h = np.call_method1("radians", (h,))?;
        let way = (
            dnp.call_method1("cos", (&h,))?,
            dnp.call_method1("sin", (&h,))?,
        );
        let tip = c.add(np.call_method1("column_stack", (way,))?)?;
        Ok([c, tip])
    }
}
