//! Mapped stops without a kerb and additional bays along roads and platforms.
use super::*;
use geo::*;

// Metres. BAY_LEN and BAY_WID are also busbays.BAY_LEN_M / BAY_WID_M (the defaults of Bay).
const BAY_LEN: f64 = 12.; // along the kerb (a 12 m bus)
const BAY_WID: f64 = 3.4; // from the kerb out
const GAP: f64 = 0.6; // between the bays of an added row

// The painted outline's near side is this far from the platform's edge. Also
// busbays.KERB_GAP_M: benches, shelters and signs measure from the same kerb.
pub(super) const KERB_GAP: f64 = 0.3;
const ROAD_HALF: f64 = 2.8; // half a service road
const ROAD_STOP: f64 = 25.; // a stop this near a service road is on it
const ROAD_ROW: f64 = 45.; // a row along a service road reaches this far round the hub
const SPACING: f64 = 15.; // along a kerb: one bay every this (a 12 m bus and a gap)
const EDGE_MIN: f64 = 10.; // a kerb edge shorter than this takes no bay
const EXCLUDE: f64 = 7.; // an added bay's centre keeps this far from a mapped one
pub(super) const REF: f64 = 14.; // a stop this near a platform or a roof edge is its bay
pub(super) const SERVED_EDGE_MIN: f64 = 20.; // a platform with a mapped stop is filled along edges of this length
pub(super) const SYNTH_BELOW: usize = 3; // fewer mapped bays than this: a numbered row is added
pub(super) const MAX_BAYS: usize = 60;
const MAX_SYNTH: f64 = 10.;

// The reference uses float //, which removes the floating remainder before
// rounding the quotient. For example, 37.8 // 12.6 gives 2, unlike 37.8 / 12.6
// rounded down. All divisors here are positive.
fn floor_div(value: f64, pitch: f64) -> f64 {
    let rem = value % pitch;
    let mut q = (value - rem) / pitch;
    if rem < 0.0 {
        q -= 1.0;
    }
    let n = q.floor();
    if q - n > 0.5 {
        n + 1.0
    } else {
        n
    }
}

/// From a kerb line of half width hw to the centre of its bays.
pub(super) fn offset(hw: f64) -> f64 {
    hw + KERB_GAP + BAY_WID / 2.
}

pub(super) fn road_bay<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    stop: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = ctx.py;
    let mut best: Option<(f64, P, P, P)> = None;
    for road in st.getattr(intern!(py, "roads"))?.try_iter()? {
        let path = road?.get_item(intern!(py, "xy"))?;
        let p = point(&stop.get_item(intern!(py, "xy"))?)?;
        let (d, q, t) = super::nearest(ctx, &path, false, p)?;
        if d <= ROAD_STOP && best.as_ref().is_none_or(|old| d < old.0) {
            best = Some((d, q, t, p));
        }
    }
    let Some((d, q, t, p)) = best else {
        return Ok(None);
    };
    let normal = left(t);
    let side = if dot(sub(q, p), normal) >= 0. {
        1.
    } else {
        -1.
    };
    let n = if d > 0.5 { mul(normal, side) } else { normal };
    let c = add(p, mul(n, offset(0.)));
    Ok(Some(new_bay(
        ctx,
        c,
        reading(t),
        n,
        stop.get_item(intern!(py, "label"))?,
        false,
    )?))
}

struct Road<'py> {
    /// The path itself where it is not a plain one.
    path: Option<Obj<'py>>,
    pts: Vec<P>,
    seg: Vec<f64>,
    total: f64,
}
impl<'py> Road<'py> {
    fn read(path: &Obj<'py>) -> PyResult<Self> {
        let path = as_float(path)?;
        if let Some(pts) = arrays::clean(&path) {
            let seg: Vec<_> = pts.windows(2).map(|ab| norm(sub(ab[1], ab[0]))).collect();
            let total = sum(&seg);
            return Ok(Self {
                path: None,
                pts,
                seg,
                total,
            });
        }
        let (seg, total) = arrays::lengths(&path)?;
        Ok(Self {
            pts: points(&path)?,
            path: Some(path),
            seg,
            total,
        })
    }
}

pub(super) fn road_row<'py>(ctx: &Ctx<'py>, st: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    let py = ctx.py;
    let mut nearby = Vec::new();
    for road in st.getattr(intern!(py, "roads"))?.try_iter()? {
        let path = road?.get_item(intern!(py, "xy"))?;
        let hub = st.getattr(intern!(py, "hub"))?;
        let distance = ctx
            .bs
            .call_method1(intern!(py, "dist_to_path"), (&path, hub))?
            .extract::<f64>()?;
        if distance <= ROAD_ROW {
            nearby.push(path);
        }
    }

    let mut roads = nearby
        .iter()
        .map(Road::read)
        .collect::<PyResult<Vec<_>>>()?;
    if roads.iter().any(|r| r.total.is_nan()) {
        // Python's sort of unordered keys.
        let keys = PyList::new(py, roads.iter().map(|r| -r.total))?;
        let kw = pyo3::types::PyDict::new(py);
        kw.set_item("key", keys.getattr("__getitem__")?)?;
        let order: Vec<usize> = py
            .import("builtins")?
            .call_method("sorted", (PyList::new(py, 0..roads.len())?,), Some(&kw))?
            .extract()?;
        let mut slots: Vec<_> = roads.into_iter().map(Some).collect();
        roads = order.into_iter().filter_map(|i| slots[i].take()).collect();
    } else {
        // Stable: earlier roads win ties.
        roads.sort_by(|a, b| b.total.total_cmp(&a.total));
    }
    roads.truncate(2);
    let mut out = Vec::new();
    for Road {
        path,
        pts,
        seg,
        total,
    } in roads
    {
        if let Some(path) = path {
            arrays::lengths(&path)?; // measured again, with its warnings
        }
        if total < EDGE_MIN {
            continue;
        }
        let k = count(floor_div(total, SPACING))?;
        let hub = point(&st.getattr(intern!(py, "hub"))?)?;
        // The query distances increase. Advance the prefix sum once, using
        // searchsorted(side="right") at vertices and zero-length segments.
        let mut j = 0;
        let mut start = 0.;
        for i in 0..k {
            let at = total * (i as f64 + 0.5) / k as f64;
            while j + 1 < seg.len() && start + seg[j] <= at {
                start += seg[j];
                j += 1;
            }
            let t = div(sub(pts[j + 1], pts[j]), seg[j].max(1e-9));
            let q = add(pts[j], mul(t, at - start));
            if apart(py, q, hub)? > ROAD_ROW {
                continue;
            }
            let normal = left(t);
            for n in [normal, neg(normal)] {
                if out.len() >= 8 {
                    break;
                }
                let c = add(q, mul(n, offset(ROAD_HALF)));
                let bay = new_bay(ctx, c, reading(t), n, label(py, ""), true)?;
                if usable(ctx, st, &bay, true)? && clear(&bay, &out)? {
                    out.push(bay);
                }
            }
            if out.len() >= 8 {
                break;
            }
        }
    }
    Ok(out)
}

fn kerb<'py>(ctx: &Ctx<'py>, r: &Ref<'py>) -> PyResult<Obj<'py>> {
    if r.closed {
        as_float(&open(ctx, &r.path)?)
    } else {
        as_float(&r.path)
    }
}

// Close the sequence for edge enumeration only. Do not count the first
// point twice when measuring the centre or projecting a polygon.
fn edges(pts: &[P], closed: bool) -> impl Iterator<Item = (P, P)> + '_ {
    let last = pts
        .last()
        .zip(pts.first())
        .filter(|_| closed)
        .map(|(&a, &b)| (a, b));
    pts.windows(2).map(|ab| (ab[0], ab[1])).chain(last)
}

fn near_mapped(bay: &Obj<'_>, bays: &[Obj<'_>]) -> PyResult<bool> {
    let c = center(bay)?;
    for old in bays {
        if apart(old.py(), c, center(old)?)? < EXCLUDE
            && !old.getattr(intern!(old.py(), "synth"))?.is_truthy()?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

pub(super) fn fill_edges<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    refs: &[Ref<'py>],
    bays: &[Obj<'py>],
    min_edge: f64,
) -> PyResult<Vec<Obj<'py>>> {
    let mut out = Vec::new();
    for r in refs {
        let path = kerb(ctx, r)?;
        if let Some(pts) = arrays::clean(&path) {
            let centre = mean(&pts);
            for (a, b) in edges(&pts, r.closed) {
                let ab = sub(b, a);
                let length = norm(ab);
                if length < min_edge {
                    continue;
                }
                let t = div(ab, length);
                let outward = r.closed && dot(left(t), sub(div(add(a, b), 2.), centre)) > 0.;
                fill_edge(ctx, st, r, (a, t, length, outward), bays, &mut out)?;
            }
        } else {
            if r.closed {
                arrays::closed(&path, &path)?;
            }
            let centre = path.call_method1("mean", (0,))?;
            for edge in arrays::edges(&path, r.closed, min_edge)? {
                let edge = edge?;
                let outward = r.closed && edge.outward(&centre)?;
                let start = edge.start()?;
                fill_edge(
                    ctx,
                    st,
                    r,
                    (start, edge.t, edge.length, outward),
                    bays,
                    &mut out,
                )?;
            }
        }
    }
    Ok(out)
}

/// The bays of one edge: its start, direction, length and whether its left is a ring's outside.
fn fill_edge<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    r: &Ref<'py>,
    (a, t, length, outward): (P, P, f64, bool),
    bays: &[Obj<'py>],
    out: &mut Vec<Obj<'py>>,
) -> PyResult<()> {
    let py = ctx.py;
    let available = MAX_BAYS.saturating_sub(bays.len());
    let normal = left(t);
    let k = count(floor_div(length, SPACING))?;
    if available == out.len() {
        return Ok(());
    }
    // The same side vector is shared by all bays along its edge.
    let normals = [normal, neg(normal)];
    let sides = if !r.closed {
        &normals[..]
    } else if outward {
        &normals[..1]
    } else {
        &normals[1..]
    };
    let mut shared = [None, None];
    let kt = reading(t);
    for i in 0..k {
        let q = add(a, mul(t, length * (i as f64 + 0.5) / k as f64));
        for (j, &n) in sides.iter().enumerate() {
            if available == out.len() {
                return Ok(());
            }
            let c = add(q, mul(n, offset(r.hw)));
            let side = shared[j].get_or_insert_with(|| array(py, n));
            let bay = ctx
                .ctor
                .call1((array(py, c), array(py, kt), &*side, label(py, ""), true))?;
            let Some(bay) = place(ctx, st, &bay, false)? else {
                continue;
            };
            if !near_mapped(&bay, bays)? && clear(&bay, bays)? && clear(&bay, out)? {
                out.push(bay);
            }
        }
    }
    Ok(())
}

struct Axis {
    extent: f64,
    t: P,
    along: (f64, f64),
    across: (f64, f64),
    hw: f64,
}

// contains stops at the first hit. Distances are still requested for every
// building, even with a hit, and min keeps the first on an unordered result.
fn room<'py>(ctx: &Ctx<'py>, st: &Obj<'py>, p: P) -> PyResult<f64> {
    let py = ctx.py;
    let probe = array(py, p);
    let mut inside = false;
    for building in st.getattr(intern!(py, "buildings"))?.try_iter()? {
        let path = building?.get_item(intern!(py, "xy"))?;
        if ctx
            .bs
            .call_method1(intern!(py, "contains"), (path, &probe))?
            .is_truthy()?
        {
            inside = true;
            break;
        }
    }
    let mut near = None;
    for building in st.getattr(intern!(py, "buildings"))?.try_iter()? {
        let path = building?.get_item(intern!(py, "xy"))?;
        let d = ctx
            .bs
            .call_method1(intern!(py, "dist_to_path"), (path, &probe, true))?
            .extract::<f64>()?;
        if near.is_none_or(|old| d < old) {
            near = Some(d);
        }
    }
    Ok(if inside { -1. } else { near.unwrap_or(1e9) })
}

pub(super) fn synth_row<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    refs: &[Ref<'py>],
) -> PyResult<Vec<Obj<'py>>> {
    let mut best: Option<Axis> = None;
    for r in refs {
        let path = kerb(ctx, r)?;
        let mut longest = |axis: Axis, length: f64| {
            // The incoming edge gets the length factor. The saved comparison
            // value stays the unweighted extent, as in the original layout.
            if best
                .as_ref()
                .is_none_or(|old| axis.extent * (1. + 0.001 * length) > old.extent)
            {
                best = Some(axis);
            }
        };
        if let Some(pts) = arrays::clean(&path) {
            for (a, b) in edges(&pts, r.closed) {
                let ab = sub(b, a);
                let length = norm(ab);
                if length < 3. {
                    continue;
                }
                let t = div(ab, length);
                let along = projection(&pts, t);
                let axis = Axis {
                    extent: along.1 - along.0,
                    t,
                    along,
                    across: projection(&pts, left(t)),
                    hw: r.hw,
                };
                longest(axis, length);
            }
        } else {
            for edge in arrays::edges(&path, r.closed, 3.)? {
                let arrays::Edge { t, length, .. } = edge?;
                let (along, extent) = arrays::extent(&path, t)?;
                let (across, _) = arrays::extent(&path, left(t))?;
                let axis = Axis {
                    extent,
                    t,
                    along,
                    across,
                    hw: r.hw,
                };
                longest(axis, length);
            }
        }
    }
    let Some(Axis {
        extent,
        t,
        along: (a0, a1),
        across: (l0, l1),
        hw,
    }) = best
    else {
        return Ok(Vec::new());
    };
    if extent < BAY_LEN * 0.9 {
        return Ok(Vec::new());
    }
    let mid = (a0 + a1) / 2.;
    let normal = left(t);
    let place = |along: f64, sign: f64, edge: f64| {
        arrays::combine(ctx.py, t, along, normal, edge + sign * offset(hw))
    };
    let room_plus = room(ctx, st, place(mid, 1., l1)?)?;
    let room_minus = room(ctx, st, place(mid, -1., l0)?)?;
    let (sign, edge) = if room_plus >= room_minus {
        (1., l1)
    } else {
        (-1., l0)
    };

    let k = floor_div(extent + GAP, BAY_LEN + GAP)
        .max(1.)
        .min(MAX_SYNTH) as usize;
    let used = k as f64 * BAY_LEN + (k - 1) as f64 * GAP;
    let kt = reading(t);
    let reverse = dot(kt, t) < 0.;
    let tangent = array(ctx.py, kt);
    let side = array(ctx.py, mul(normal, sign));
    let mut out = Vec::with_capacity(k);
    for i in 0..k {
        let x = mid - used / 2. + BAY_LEN / 2. + i as f64 * (BAY_LEN + GAP);
        let along = if reverse { 2. * mid - x } else { x };
        let c = place(along, sign, edge)?;
        out.push(ctx.ctor.call1((
            array(ctx.py, c),
            &tangent,
            &side,
            numeral(ctx.py, i + 1)?,
            true,
        ))?);
    }
    Ok(out)
}
