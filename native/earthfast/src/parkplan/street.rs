//! Keep the same road stations, clearance predicates and order as parking.py.
//! Row headings are in degrees and parking lots carry a fifth field.
use crate::dm::Dm;
use numpy::{PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyList, PySlice, PyTuple},
};
type Obj<'a> = Bound<'a, PyAny>;
type Ctx<'a> = Bound<'a, PyModule>;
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

fn optional<'a>(rows: &Obj<'a>) -> PyResult<Obj<'a>> {
    Ok(if rows.is_truthy()? {
        rows.clone()
    } else {
        PyTuple::empty(rows.py()).into_any()
    })
}

fn asarray<'a>(np: &Obj<'a>, v: &Obj<'a>) -> PyResult<Obj<'a>> {
    let py = np.py();
    np.call_method1(
        intern!(py, "asarray"),
        (v, np.getattr(intern!(py, "float64"))?),
    )
}

#[pyfunction]
pub(super) fn pk_owns<'a>(
    cx: &Ctx<'a>,
    bounds: &Obj<'a>,
    x: &Obj<'a>,
    y: &Obj<'a>,
) -> PyResult<Obj<'a>> {
    let py = cx.py();
    PyModule::import(py, intern!(py, "geotiles"))?
        .call_method1(intern!(py, "box_owns"), (bounds, x, y))
}

// The original predicate materialized two coordinate differences, a distance
// matrix and a boolean matrix. Stop as soon as one blocker excludes the spot.
fn clearance(cx: &Ctx<'_>, spots: &Obj<'_>, block: &Obj<'_>) -> PyResult<Vec<bool>> {
    let py = spots.py();
    let (Ok(s), Ok(b)) = (spots.cast::<PyArray2<f64>>(), block.cast::<PyArray2<f64>>()) else {
        // Nested coordinates and empty generators follow NumPy indexing and
        // broadcasting semantics, including errors on ambiguous truth values.
        let all = PySlice::full(py);
        let delta = |axis: usize| {
            spots
                .get_item((&all, py.None(), axis))?
                .sub(block.get_item((py.None(), &all, axis))?)
        };
        let d = cx
            .getattr("dnp")?
            .call_method1("hypot", (delta(0)?, delta(1)?))?;
        let keep = d
            .call_method1("__ge__", (block.get_item((py.None(), &all, 2))?,))?
            .call_method1("all", (1,))?;
        return keep.try_iter()?.map(|v| v?.is_truthy()).collect();
    };
    if s.shape()[1] < 2 {
        // Keep the input array's own out-of-bounds exception.
        spots.get_item((PySlice::full(py), py.None(), s.shape()[1]))?;
    }
    let sr = s.try_readonly()?;
    let br = b.try_readonly()?;
    let blockers = br.as_array();
    Ok(sr
        .as_array()
        .outer_iter()
        .map(|p| {
            blockers.outer_iter().all(|r| {
                let dx = p[0] - r[0];
                let dy = p[1] - r[1];
                // A single axis can rule out a blocker. Keep IEEE special
                // values on the same deterministic hypot path.
                (dx.is_finite() && dy.is_finite() && (dx.abs() >= r[2] || dy.abs() >= r[2]))
                    || dx.dhypot(dy) >= r[2]
            })
        })
        .collect())
}
#[pyfunction]
pub(super) fn pk_clear_of<'a>(
    cx: &Ctx<'a>,
    spots: &Obj<'a>,
    props: &Obj<'a>,
    drives: &Obj<'a>,
) -> PyResult<Obj<'a>> {
    let py = cx.py();
    if !spots.is_truthy()? {
        return Ok(spots.clone());
    }
    let block = PyList::empty(py);
    let fu = cx.getattr(intern!(py, "furniture"))?;
    for r in optional(props)?.try_iter()? {
        let r = r?;
        let group = r.get_item(0)?;
        if group.eq(fu.getattr(intern!(py, "G_HYDRANT"))?)?
            || group.eq(fu.getattr(intern!(py, "G_HYDRANT_NZ"))?)?
        {
            block.append((
                r.get_item(1)?,
                r.get_item(2)?,
                cx.getattr(intern!(py, "HYDRANT_CLEAR_M"))?,
            ))?;
        }
    }
    for d in optional(drives)?.try_iter()? {
        let d = d?;
        if d.call_method1(intern!(py, "get"), ("n",))?.is_truthy()? {
            block.append((
                d.get_item("n")?.get_item(-1)?.get_item(0)?,
                d.get_item("n")?.get_item(-1)?.get_item(1)?,
                cx.getattr(intern!(py, "DRIVE_CLEAR_M"))?,
            ))?;
        }
    }
    if block.is_empty() {
        return Ok(spots.clone());
    }
    let np = cx.getattr(intern!(py, "np"))?;
    let b = asarray(&np, &block)?;
    let xy = py.get_type::<PySlice>().call1((2,))?;
    let rows = PyList::empty(py);
    for r in spots.try_iter()? {
        rows.append(r?.get_item(&xy)?)?;
    }
    let s = asarray(&np, &rows)?;
    let keep = clearance(cx, &s, &b)?;
    let out = PyList::empty(py);
    for (r, allowed) in spots.try_iter()?.zip(keep) {
        let r = r?;
        if allowed {
            out.append(r)?;
        }
    }
    Ok(out.into_any())
}

fn bounds(points: &Obj<'_>) -> Option<[f64; 4]> {
    let arr = points.cast_exact::<PyArray2<f64>>().ok()?;
    if arr.shape()[1] != 2 || !arr.is_aligned() {
        return None;
    }
    let r = arr.try_readonly().ok()?;
    let mut limits = [
        f64::INFINITY,
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::NEG_INFINITY,
    ];
    for p in r.as_array().outer_iter() {
        if p[0].is_nan() || p[1].is_nan() {
            return None;
        }
        limits[0] = limits[0].min(p[0]);
        limits[1] = limits[1].min(p[1]);
        limits[2] = limits[2].max(p[0]);
        limits[3] = limits[3].max(p[1]);
    }
    Some(limits)
}

fn disjoint(pts: &Obj<'_>, ext: Option<[f64; 4]>, v: &Obj<'_>) -> PyResult<bool> {
    if let (Some(p), Some(b)) = (ext, bounds(v)) {
        return Ok(b[0] > p[2] || b[1] > p[3] || b[2] < p[0] || b[3] < p[1]);
    }
    let lo = pts.call_method1("min", (0,))?;
    let hi = pts.call_method1("max", (0,))?;
    let vlo = v.call_method1("min", (0,))?;
    let vhi = v.call_method1("max", (0,))?;
    Ok(vlo.get_item(0)?.gt(hi.get_item(0)?)?
        || vlo.get_item(1)?.gt(hi.get_item(1)?)?
        || vhi.get_item(0)?.lt(lo.get_item(0)?)?
        || vhi.get_item(1)?.lt(lo.get_item(1)?)?)
}

#[pyfunction]
pub(super) fn pk_hits<'a>(cx: &Ctx<'a>, paths: &Obj<'a>, pts: &Obj<'a>) -> PyResult<Obj<'a>> {
    let py = cx.py();
    let np = cx.getattr(intern!(py, "np"))?;
    let pts = asarray(&np, pts)?.call_method1(intern!(py, "reshape"), (-1, 2))?;
    let boolean = py.get_type::<pyo3::types::PyBool>();
    let out = np.call_method1(intern!(py, "zeros"), (pts.len()?, &boolean))?;
    if !paths.is_truthy()? || pts.len()? == 0 {
        return Ok(out);
    }
    let ext = bounds(&pts);
    for pa in paths.try_iter()? {
        let pa = pa?;
        let v = pa.getattr(intern!(py, "vertices"))?;
        if v.len()? == 0 || disjoint(&pts, ext, &v)? {
            continue;
        }
        let hit = pa.call_method1(intern!(py, "contains_points"), (&pts,))?;
        let mask = np
            .call_method1(intern!(py, "asarray"), (hit, &boolean))?
            .call_method1(intern!(py, "reshape"), (-1,))?;
        out.call_method1(intern!(py, "__ior__"), (mask,))?;
    }
    Ok(out)
}

fn append<'a>(
    out: &Bound<'a, PyList>,
    q: &Obj<'a>,
    p: &Obj<'a>,
    dx: f64,
    dy: f64,
    aisle: bool,
) -> PyResult<()> {
    let py = q.py();
    let round = |x: &Obj<'a>| {
        py.get_type::<PyFloat>()
            .call1((x,))?
            .call_method1(intern!(py, "__round__"), (2,))
    };
    let row = PyList::empty(py);
    row.append(round(&q.get_item(0)?)?)?;
    row.append(round(&q.get_item(1)?)?)?;
    row.append(round(&p.get_item(2)?)?)?;
    // Python takes a positive remainder even for a negative angle.
    let a = dy.datan2(dx).to_degrees() % 360.;
    let heading = if a < 0. {
        a + 360.
    } else if a == 0. {
        0.
    } else {
        a
    };
    row.append(PyFloat::new(py, heading).call_method1(intern!(py, "__round__"), (1,))?)?;
    if aisle {
        row.append(1)?;
    }
    out.append(row)
}

fn owns(cx: &Ctx<'_>, b: &Obj<'_>, q: &Obj<'_>) -> PyResult<bool> {
    cx.call_method1(
        intern!(cx.py(), "_owns"),
        (b, q.get_item(0)?, q.get_item(1)?),
    )?
    .is_truthy()
}

#[pyfunction]
pub(super) fn pk_curb_spots<'a>(
    cx: &Ctx<'a>,
    roads: &Obj<'a>,
    walks: &Obj<'a>,
    b: &Obj<'a>,
    left: &Obj<'a>,
    directions: &Obj<'a>,
) -> PyResult<Obj<'a>> {
    let py = cx.py();
    unpack::<4>(b)?;
    let by_id = PyDict::new(py);
    for row in roads.try_iter()? {
        let [fid, sp, pts, _] = unpack(&row?)?;
        by_id.set_item(fid, (sp, pts))?;
    }
    let out = PyList::empty(py);
    let np = cx.getattr(intern!(py, "np"))?;
    let fu = cx.getattr(intern!(py, "furniture"))?;
    let get = intern!(py, "get");
    let xy = py.get_type::<PySlice>().call1((2,))?;
    for wk in walks.try_iter()? {
        let wk = wk?;
        let fid = wk.call_method1(get, ("fid",))?;
        if fid.is_none() || !wk.contains("pts")? {
            continue;
        }
        let Some(entry) = by_id.get_item(&fid)? else {
            continue;
        };
        let sp = entry.get_item(0)?;
        let line = entry.get_item(1)?;
        if !sp.getattr("urban")?.is_truthy()?
            || sp.getattr("width")?.lt(cx.getattr("MIN_WIDTH_M")?)?
        {
            continue;
        }
        if !cx.getattr("PARK_CLASSES")?.contains(sp.getattr("cls")?)?
            && PyModule::import(py, "roads")?
                .call_method1("laned_parking", (&sp,))?
                .le(0.)?
        {
            continue;
        }
        let street = match sp.getattr("street") {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) => {
                py.None().into_bound(py)
            }
            Err(e) => return Err(e),
        };
        // (a median band is built with or without a street profile)
        if wk.call_method1(get, ("median",))?.is_truthy()?
            || wk.call_method1(get, ("detached",))?.is_truthy()?
            || (!street.is_none() && street.getattr("parking")?.lt(cx.getattr("SPOT_W_M")?)?)
        {
            continue;
        }
        if fu
            .call_method1("_h01", (&fid, "park"))?
            .ge(cx.getattr("STREET_SHARE")?)?
        {
            continue;
        }
        let side = wk.get_item("side")?;
        if sp.getattr("width")?.lt(cx.getattr("BOTH_SIDES_M")?)?
            && side.ne(if fu.call_method1("_h01", (&fid, "parkside"))?.lt(0.5)? {
                1
            } else {
                -1
            })?
        {
            continue;
        }
        let run = asarray(&np, &wk.get_item("pts")?)?;
        if run.len()? < 2 {
            continue;
        }
        let w = wk.call_method1(get, ("w", 2.5))?;
        let phase = fu
            .call_method1("_h01", (&fid, &side, "parkph"))?
            .mul(cx.getattr("SPOT_LEN_M")?)?;
        let stations = fu.call_method1(
            "_stations",
            (
                run,
                &line,
                cx.getattr("SPOT_LEN_M")?,
                phase,
                cx.getattr("CORNER_CLEAR_M")?,
                side,
            ),
        )?;
        for station in stations.try_iter()? {
            let [p, away, _] = unpack(&station?)?;
            let q = p
                .get_item(&xy)?
                .sub(away.mul(w.div(2)?.add(cx.getattr(intern!(py, "CURB_OFF_M"))?)?)?)?;
            if !owns(cx, b, &q)? {
                continue;
            }
            let (dx, dy) = if sp.getattr(intern!(py, "oneway"))?.is_truthy()? {
                let arc =
                    fu.call_method1(intern!(py, "_project"), (&line, q.get_item(py.None())?))?;
                let [_, d] = unpack(&fu.call_method1(intern!(py, "_at"), (&line, arc))?)?;
                let d = d.get_item(0)?;
                let backwards =
                    directions.is_truthy()? && directions.call_method1(get, (&fid, 1))?.lt(0)?;
                let h = d.mul(if backwards { -1. } else { 1. })?;
                (h.get_item(0)?.extract()?, h.get_item(1)?.extract()?)
            } else if left.is_truthy()? {
                (
                    away.get_item(1)?.extract()?,
                    -away.get_item(0)?.extract::<f64>()?,
                )
            } else {
                (
                    -away.get_item(1)?.extract::<f64>()?,
                    away.get_item(0)?.extract()?,
                )
            };
            append(&out, &q, &p, dx, dy, false)?;
        }
    }
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn pk_aisle_spots<'a>(
    cx: &Ctx<'a>,
    roads: &Obj<'a>,
    aisles: &Obj<'a>,
    b: &Obj<'a>,
    blockers: &Obj<'a>,
    lots: &Obj<'a>,
) -> PyResult<Obj<'a>> {
    let py = cx.py();
    unpack::<4>(b)?;
    let fast = PyModule::import(py, intern!(py, "fast"))?;
    let other = PyList::empty(py);
    for row in roads.try_iter()? {
        let [fid, sp, pts, _] = unpack(&row?)?;
        if !aisles.contains(&fid)? {
            other.append((fid, sp.getattr("width")?.div(2)?, pts))?;
        }
    }
    let other = fast.call_method1("Others", (other,))?;
    let np = cx.getattr(intern!(py, "np"))?;
    let fu = cx.getattr(intern!(py, "furniture"))?;
    let paths = PyList::empty(py);
    let list = py.get_type::<PyList>();
    let rings = list.call1((blockers,))?.add(list.call1((lots,))?)?;
    for ring in rings.try_iter()? {
        let ring = ring?;
        if ring.len()? >= 3 {
            paths.append(cx.call_method1("Path", (asarray(&np, &ring)?,))?)?;
        }
    }
    let out = PyList::empty(py);
    let all = PySlice::full(py);
    let xy = py.get_type::<PySlice>().call1((2,))?;
    for row in roads.try_iter()? {
        let [fid, sp, line, _] = unpack(&row?)?;
        if !aisles.contains(&fid)? || line.len()? < 2 {
            continue;
        }
        let length = fu.call_method1("_arclen", (&line,))?.get_item(-1)?;
        let end = cx.getattr("AISLE_END_M")?;
        let width = cx.getattr("LOT_SPOT_W_M")?;
        if length.lt(end.mul(2)?.add(&width)?)? {
            continue;
        }
        let phase = fu.call_method1("_h01", (&fid, "aisle"))?.mul(&width)?;
        let st = np.call_method1("arange", (end.add(phase)?, length.sub(&end)?, width))?;
        if st.len()? == 0 {
            continue;
        }
        let [points, dir] = unpack(&fu.call_method1("_at", (&line, st))?)?;
        for side in [1.0, -1.0] {
            let components = PyList::new(
                py,
                [dir.get_item((&all, 1))?.neg()?, dir.get_item((&all, 0))?],
            )?;
            let normal = np.call_method1("stack", (components, 1))?.mul(side)?;
            let offset = sp
                .getattr("width")?
                .div(2)?
                .add(cx.getattr("LOT_SPOT_D_M")?.div(2)?)?;
            let centers = points.get_item((&all, &xy))?.add(normal.mul(offset)?)?;
            let hit = cx.call_method1("_hits", (&paths, &centers))?;
            let rows = centers
                .try_iter()?
                .zip(normal.try_iter()?)
                .zip(points.try_iter()?)
                .zip(hit.try_iter()?);
            for (((q, n), p), h) in rows {
                let (q, n, p, h) = (q?, n?, p?, h?);
                if !owns(cx, b, &q)? {
                    continue;
                }
                let row = PyList::new(py, [q.get_item(0)?, q.get_item(1)?, p.get_item(2)?])?;
                let pos = np.call_method1(intern!(py, "array"), (row,))?;
                if !fu
                    .call_method1(intern!(py, "_clear"), (pos, &other, &fid))?
                    .is_truthy()?
                    || h.is_truthy()?
                {
                    continue;
                }
                append(
                    &out,
                    &q,
                    &p,
                    n.get_item(0)?.extract()?,
                    n.get_item(1)?.extract()?,
                    true,
                )?;
            }
        }
    }
    Ok(out.into_any())
}
