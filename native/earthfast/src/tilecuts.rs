//! roads.build_tile's per-road cut lists and retaining_walls' deck test, packed once per tile:
//! * road_cut_boxes / inside_road_cuts: every road of the tile as a blocker once (roads._RoadCuts); one road's cut
//!   list is a mask of them with its own half widths. Built per road as Python lists of every other road (8 lists a
//!   road, a numpy view each) and packed again per list (_blocker_segments), they were O(roads^2) a tile, ~3 % of a
//!   16-tile I-83 Baltimore probe's CPU, 2026-11-12. The test is inside_blockers' (the same box, the same distances).
//! * road_ends_beside / inside_open_cuts: a street that ends on another one cuts nothing past that end (the far
//!   sidewalk of a T junction), where inside_road_cuts gives every street a round end.
//! * deck_floor: roads._deck_floor, its numpy round per deck chunk (~1.5 % of the same probe), the same numbers
//!   (operation order, numpy's first minimum).
use crate::dm::Dm;

use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// Each blocker's box (B, 4) x0 y0 x1 y1 of its segments (segs (m, 4) ax ay bx by, starts (B + 1,)): inside_blockers'
/// own min / max fold (+inf / -inf for a blocker without a segment).
#[pyfunction]
pub fn road_cut_boxes<'py>(py: Python<'py>, segs: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>)
                           -> PyResult<Bound<'py, PyArray2<f64>>> {
    let sg = segs.as_array();
    let st = starts.as_array();
    if sg.ncols() < 4 || st.is_empty() {
        return Err(pyo3::exceptions::PyValueError::new_err("road_cut_boxes: segs (m, 4), starts (B + 1,)"));
    }
    let nb = st.len() - 1;
    let mut out = Array2::<f64>::zeros((nb, 4));
    for b in 0..nb {
        let (s0, s1) = (st[b] as usize, st[b + 1] as usize);
        if s1 > sg.nrows() || s0 > s1 {
            return Err(pyo3::exceptions::PyValueError::new_err("road_cut_boxes: starts out of range"));
        }
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for k in s0..s1 {
            x0 = x0.min(sg[[k, 0]]).min(sg[[k, 2]]);
            x1 = x1.max(sg[[k, 0]]).max(sg[[k, 2]]);
            y0 = y0.min(sg[[k, 1]]).min(sg[[k, 3]]);
            y1 = y1.max(sg[[k, 1]]).max(sg[[k, 3]]);
        }
        out[[b, 0]] = x0;
        out[[b, 1]] = y0;
        out[[b, 2]] = x1;
        out[[b, 3]] = y1;
    }
    Ok(out.into_pyarray(py))
}

/// inside_blockers over the blockers b with keep[b] only, half width hw[b], their boxes (road_cut_boxes) given:
/// which points (n, 2) lie within hw[b] of a segment of a kept blocker.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn inside_road_cuts<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                             starts: PyReadonlyArray1<'py, i64>, boxes: PyReadonlyArray2<'py, f64>,
                             keep: PyReadonlyArray1<'py, bool>, hw: PyReadonlyArray1<'py, f64>)
                             -> PyResult<Bound<'py, PyArray1<bool>>> {
    let p = pts.as_array();
    let sg = segs.as_array();
    let st = starts.as_array();
    let bx = boxes.as_array();
    let kp = keep.as_array();
    let h = hw.as_array();
    let nb = h.len();
    if kp.len() != nb || st.len() != nb + 1 || bx.nrows() != nb || bx.ncols() < 4 || p.ncols() < 2
        || (nb > 0 && st[nb] as usize > sg.nrows()) {
        return Err(pyo3::exceptions::PyValueError::new_err("inside_road_cuts: mismatched arrays"));
    }
    let kept: Vec<(usize, f64, f64, f64, f64)> = (0..nb).filter(|&b| kp[b])
        .map(|b| (b, bx[[b, 0]] - h[b], bx[[b, 1]] - h[b], bx[[b, 2]] + h[b], bx[[b, 3]] + h[b])).collect();
    let n = p.nrows();
    let mut out = vec![false; n];
    for i in 0..n {
        let (x, y) = (p[[i, 0]], p[[i, 1]]);
        'blk: for &(b, bx0, by0, bx1, by1) in &kept {
            if x < bx0 || x > bx1 || y < by0 || y > by1 {
                continue;
            }
            for k in (st[b] as usize)..(st[b + 1] as usize) {
                let (ax, ay) = (sg[[k, 0]], sg[[k, 1]]);
                let (dx, dy) = (sg[[k, 2]] - ax, sg[[k, 3]] - ay);
                let l2 = (dx * dx + dy * dy).max(1e-12);
                let t = (((x - ax) * dx + (y - ay) * dy) / l2).clamp(0.0, 1.0);
                if (x - (ax + t * dx)).dhypot(y - (ay + t * dy)) < h[b] {
                    out[i] = true;
                    break 'blk;
                }
            }
        }
    }
    Ok(out.into_pyarray(py))
}

/// Which ends of the blockers (segs, starts: road_cut_boxes') lie on `line` (k, 2), within `reach` m of it, without
/// being the street going on from its end: (B, 2) bool, a blocker's first and last end. A street that goes on turns by
/// less than acos(turn_cos) from the line's own end; its sidewalk and the line's are joined across the cut between them.
#[pyfunction]
pub fn road_ends_beside<'py>(py: Python<'py>, line: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                             starts: PyReadonlyArray1<'py, i64>, reach: f64, turn_cos: f64)
                             -> PyResult<Bound<'py, PyArray2<bool>>> {
    let (ln, sg, st) = (line.as_array(), segs.as_array(), starts.as_array());
    if ln.ncols() < 2 || sg.ncols() < 4 || st.is_empty() || st[st.len() - 1] as usize > sg.nrows() {
        return Err(pyo3::exceptions::PyValueError::new_err("road_ends_beside: mismatched arrays"));
    }
    let own: Vec<[f64; 2]> = ln.rows().into_iter().map(|r| [r[0], r[1]]).collect();
    let mut out = Array2::from_elem((st.len() - 1, 2), false);
    for b in 0..st.len() - 1 {
        let (s0, s1) = (st[b] as usize, st[b + 1] as usize);
        if s1 <= s0 {
            continue;
        }
        let row = |k: usize| [sg[[k, 0]], sg[[k, 1]], sg[[k, 2]], sg[[k, 3]]];
        let (f, l) = (row(s0), row(s1 - 1));
        out[[b, 0]] = ends_beside(&own, [f[0], f[1]], [f[2], f[3]], reach, turn_cos);
        out[[b, 1]] = ends_beside(&own, [l[2], l[3]], [l[0], l[1]], reach, turn_cos);
    }
    Ok(out.into_pyarray(py))
}

/// Whether a street's end (its next point `next`) lies on `own` and the street is not the one going on from own's end.
fn ends_beside(own: &[[f64; 2]], end: [f64; 2], next: [f64; 2], reach: f64, turn_cos: f64) -> bool {
    let n = own.len();
    if n < 2 {
        return false;
    }
    for (e, before) in [(own[0], own[1]), (own[n - 1], own[n - 2])] {
        if (end[0] - e[0]).dhypot(end[1] - e[1]) <= reach {
            let (a, b) = ([e[0] - before[0], e[1] - before[1]], [next[0] - end[0], next[1] - end[1]]);
            let m = a[0].dhypot(a[1]) * b[0].dhypot(b[1]);
            return !(m > 1e-12 && (a[0] * b[0] + a[1] * b[1]) / m > turn_cos);
        }
    }
    own.windows(2).any(|w| {
        let (dx, dy) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
        let t = (((end[0] - w[0][0]) * dx + (end[1] - w[0][1]) * dy) / (dx * dx + dy * dy).max(1e-12)).clamp(0.0, 1.0);
        (end[0] - w[0][0] - t * dx).dhypot(end[1] - w[0][1] - t * dy) <= reach
    })
}

/// inside_road_cuts with open ends (B, 2) (road_ends_beside): a point whose nearest point of a street is an open end it
/// lies past is not in that street.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn inside_open_cuts<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                             starts: PyReadonlyArray1<'py, i64>, boxes: PyReadonlyArray2<'py, f64>,
                             keep: PyReadonlyArray1<'py, bool>, hw: PyReadonlyArray1<'py, f64>,
                             open: PyReadonlyArray2<'py, bool>) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (p, sg, st, bx) = (pts.as_array(), segs.as_array(), starts.as_array(), boxes.as_array());
    let (kp, h, op) = (keep.as_array(), hw.as_array(), open.as_array());
    let nb = h.len();
    if kp.len() != nb || st.len() != nb + 1 || bx.nrows() != nb || bx.ncols() < 4 || p.ncols() < 2 || op.nrows() != nb
        || op.ncols() < 2 || (nb > 0 && st[nb] as usize > sg.nrows()) {
        return Err(pyo3::exceptions::PyValueError::new_err("inside_open_cuts: mismatched arrays"));
    }
    let inside = |x: f64, y: f64| (0..nb).any(|b| {
        if !kp[b] || x < bx[[b, 0]] - h[b] || x > bx[[b, 2]] + h[b] || y < bx[[b, 1]] - h[b] || y > bx[[b, 3]] + h[b] {
            return false;
        }
        let (s0, s1) = (st[b] as usize, st[b + 1] as usize);
        let (mut best, mut past) = (f64::INFINITY, false);
        for k in s0..s1 {
            let (ax, ay) = (sg[[k, 0]], sg[[k, 1]]);
            let (dx, dy) = (sg[[k, 2]] - ax, sg[[k, 3]] - ay);
            let u = ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy).max(1e-12);
            let t = u.clamp(0.0, 1.0);
            let d = (x - (ax + t * dx)).dhypot(y - (ay + t * dy));
            if d < best {
                best = d;
                past = (u < 0.0 && k == s0 && op[[b, 0]]) || (u > 1.0 && k + 1 == s1 && op[[b, 1]]);
            }
        }
        best < h[b] && !past
    });
    let out: Vec<bool> = p.rows().into_iter().map(|q| inside(q[0], q[1])).collect();
    Ok(out.into_pyarray(py))
}

#[cfg(test)]
mod open_end_tests {
    use super::ends_beside;

    #[test]
    fn a_side_street_ends_beside_and_the_street_going_on_does_not() {
        let own = [[0.0, 0.0], [20.0, 0.0], [40.0, 0.0]];
        let t = |end, next| ends_beside(&own, end, next, 1.0, 0.342);
        assert!(t([20.0, 0.3], [20.0, 30.0]));          // a T junction on its line
        assert!(t([40.0, 0.0], [40.0, -11.0]));         // ... at its end, square to it
        assert!(!t([40.0, 0.0], [60.0, 5.0]));          // the street going on
        assert!(!t([0.0, 0.0], [-20.0, 5.0]));
        assert!(!t([20.0, 8.0], [20.0, 30.0]));         // one that ends short of it
    }
}

/// numpy's clip(v, 0, 1): NaN stays NaN.
fn clip01(v: f64) -> f64 {
    if v.is_nan() { v } else { v.max(0.0).min(1.0) }
}

/// roads._deck_floor: per point xy (k, 2) at road heights z (k,), the underside (deck height at its nearest segment
/// less under) of the lowest deck chunk over it: within reach[c] (half its width + WALL_DECK_REACH_M) of that segment
/// and over or more above z; +inf where none. Chunks: points (N, 3) one after another, starts (C + 1,).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn deck_floor<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                       pts: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                       reach: PyReadonlyArray1<'py, f64>, over: f64, under: f64)
                       -> PyResult<Bound<'py, PyArray1<f64>>> {
    let q = xy.as_array();
    let zz = z.as_array();
    let n = pts.as_array();
    let st = starts.as_array();
    let r = reach.as_array();
    let nc = r.len();
    let k = q.nrows();
    if zz.len() != k || st.len() != nc + 1 || q.ncols() < 2 || n.ncols() < 3
        || (nc > 0 && st[nc] as usize > n.nrows()) {
        return Err(pyo3::exceptions::PyValueError::new_err("deck_floor: mismatched arrays"));
    }
    let mut floor = vec![f64::INFINITY; k];
    for c in 0..nc {
        let (s0, s1) = (st[c] as usize, st[c + 1] as usize);
        if s1 < s0 + 2 || k == 0 {
            continue;
        }
        // (a, ab and L2 per segment, as numpy's n[:-1], n[1:] - n[:-1], maximum((ab[:, :2] ** 2).sum(1), 1e-12))
        let segs: Vec<[f64; 6]> = (s0..s1 - 1).map(|j| {
            let (ax, ay, az) = (n[[j, 0]], n[[j, 1]], n[[j, 2]]);
            let (dx, dy) = (n[[j + 1, 0]] - ax, n[[j + 1, 1]] - ay);
            let l2 = dx * dx + dy * dy;
            [ax, ay, az, dx, dy, if l2.is_nan() { l2 } else { l2.max(1e-12) }]
        }).collect();
        let dzs: Vec<f64> = (s0..s1 - 1).map(|j| n[[j + 1, 2]] - n[[j, 2]]).collect();
        for i in 0..k {
            let (x, y) = (q[[i, 0]], q[[i, 1]]);
            let (mut best, mut bd, mut bt) = (usize::MAX, f64::INFINITY, 0.0);
            for (j, s) in segs.iter().enumerate() {
                let t = clip01(((x - s[0]) * s[3] + (y - s[1]) * s[4]) / s[5]);
                let d = (s[0] + t * s[3] - x).dhypot(s[1] + t * s[4] - y);
                if d.is_nan() {             // (numpy's argmin: the first NaN)
                    best = j;
                    bd = d;
                    bt = t;
                    break;
                }
                if best == usize::MAX || d < bd {
                    best = j;
                    bd = d;
                    bt = t;
                }
            }
            let zd = segs[best][2] + bt * dzs[best];
            if bd <= r[c] && zd - zz[i] >= over {
                let v = zd - under;
                floor[i] = if v.is_nan() || floor[i].is_nan() { f64::NAN } else { floor[i].min(v) };
            }
        }
    }
    Ok(floor.into_pyarray(py))
}

/// roads.offset_polyline: the polyline pts (k >= 2, D >= 2) moved d m (d (1,): every point; (k,): d[i] at point i) to
/// its left in xy (the other columns kept), with mitred joints (the miter's cos(half angle) clipped to [0.5, 1]: at most
/// 2x), numpy's arithmetic in its order (a numpy round per call: ~1 % of a road tile set's CPU, I-83 2026-11-12).
#[pyfunction]
pub fn offset_polyline<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, d: PyReadonlyArray1<'py, f64>)
                            -> PyResult<Bound<'py, PyArray2<f64>>> {
    let p = pts.as_array();
    let dd = d.as_array();
    let k = p.nrows();
    if p.ncols() < 2 || k < 2 || !(dd.len() == 1 || dd.len() == k) {
        return Err(pyo3::exceptions::PyValueError::new_err("offset_polyline: pts (k >= 2, >= 2), d (1,) or (k,)"));
    }
    let mut xy: Vec<[f64; 2]> = (0..k).map(|i| [p[[i, 0]], p[[i, 1]]]).collect();
    let dv: Vec<f64> = dd.iter().copied().collect();
    offset_xy(&mut xy, &dv);
    let mut out = p.to_owned();
    for i in 0..k {
        out[[i, 0]] = xy[i][0];
        out[[i, 1]] = xy[i][1];
    }
    Ok(out.into_pyarray(py))
}

/// offset_polyline's maths on xy points in place (k >= 2; d: one offset for all or one per point).
pub(crate) fn offset_xy(xy: &mut [[f64; 2]], dd: &[f64]) {
    let k = xy.len();
    if k < 2 {
        return;
    }
    // (the unit left normal of each segment: t / max(|t|, 1e-9) turned left)
    let nrm: Vec<(f64, f64)> = (0..k - 1).map(|i| {
        let (tx, ty) = (xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1]);
        let mut l = tx.dhypot(ty);
        if l < 1e-9 {
            l = 1e-9;
        }
        let (tx, ty) = (tx / l, ty / l);
        (-ty, tx)
    }).collect();
    for i in 0..k {
        let (vx, vy) = if i == 0 {
            nrm[0]
        } else if i == k - 1 {
            nrm[k - 2]
        } else {
            let (a, b) = (nrm[i - 1], nrm[i]);
            let (mut mx, mut my) = (a.0 + b.0, a.1 + b.1);
            let mut ml = mx.dhypot(my);
            if ml < 1e-9 {
                ml = 1e-9;
            }
            mx /= ml;
            my /= ml;
            let c = clip(mx * b.0 + my * b.1, 0.5, 1.0);
            (mx / c, my / c)
        };
        let di = if dd.len() == 1 { dd[0] } else { dd[i] };
        xy[i][0] += vx * di;
        xy[i][1] += vy * di;
    }
}

/// railways' ground memo (point_ground / grade_plans): heights by point key (x, y in cm, int64 pairs), the dict
/// {(x, y): z} it was without a Python tuple and dict lookup per point (~1.6 % of a 16-tile Fells Point probe's CPU,
/// 2026-11-12). Shared by threads: a lock round each call.
#[pyclass(module = "earthfast")]
pub struct PointMemo {
    map: std::sync::Mutex<std::collections::HashMap<(i64, i64), f64>>,
}

#[pymethods]
impl PointMemo {
    #[new]
    fn new() -> Self {
        PointMemo { map: std::sync::Mutex::new(std::collections::HashMap::new()) }
    }

    /// (n,) the heights of keys (n, 2), NaN for a key not kept.
    fn get<'py>(&self, py: Python<'py>, keys: PyReadonlyArray2<'py, i64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let k = keys.as_array();
        if k.ncols() < 2 {
            return Err(pyo3::exceptions::PyValueError::new_err("PointMemo.get: keys (n, 2)"));
        }
        let m = self.map.lock().unwrap_or_else(|e| e.into_inner());
        let out: Vec<f64> = (0..k.nrows()).map(|i| *m.get(&(k[[i, 0]], k[[i, 1]])).unwrap_or(&f64::NAN)).collect();
        Ok(out.into_pyarray(py))
    }

    /// keys (n, 2) given heights z (n,), in order (a later one of the same key wins, as a dict's assignments).
    fn put(&self, keys: PyReadonlyArray2<'_, i64>, z: PyReadonlyArray1<'_, f64>) -> PyResult<()> {
        let (k, z) = (keys.as_array(), z.as_array());
        if k.ncols() < 2 || k.nrows() != z.len() {
            return Err(pyo3::exceptions::PyValueError::new_err("PointMemo.put: keys (n, 2), z (n,)"));
        }
        let mut m = self.map.lock().unwrap_or_else(|e| e.into_inner());
        for i in 0..k.nrows() {
            m.insert((k[[i, 0]], k[[i, 1]]), z[i]);
        }
        Ok(())
    }

    fn clear(&self) {
        self.map.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    fn __len__(&self) -> usize {
        self.map.lock().unwrap_or_else(|e| e.into_inner()).len()
    }
}

/// buildings.doors' walls against the road segments: for each point p (n, 2) (a wall's middle), its nearest segment
/// k (numpy's argmin of hypot(Q - p): the first minimum, the first NaN), that distance and the nearest point Q on it,
/// with Q = a + clip(((p - a) * d).sum() / l2, 0, 1) * d per segment a (S, 2), d (S, 2), l2 (S,) (the numpy's
/// numbers; its (walls, segments) arrays per building were ~1.5 % of a road tile set's CPU, Fells Point 2026-11-12).
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn nearest_segments<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, a: PyReadonlyArray2<'py, f64>,
                             d: PyReadonlyArray2<'py, f64>, l2: PyReadonlyArray1<'py, f64>)
                             -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray2<f64>>)> {
    let (p, a, d, l2) = (pts.as_array(), a.as_array(), d.as_array(), l2.as_array());
    let s = l2.len();
    if p.ncols() < 2 || a.ncols() < 2 || d.ncols() < 2 || a.nrows() != s || d.nrows() != s || s == 0 {
        return Err(pyo3::exceptions::PyValueError::new_err("nearest_segments: pts (n, 2), a, d (S >= 1, 2), l2 (S,)"));
    }
    let n = p.nrows();
    let mut kk = vec![0i64; n];
    let mut dd = vec![0.0f64; n];
    let mut q = Array2::<f64>::zeros((n, 2));
    for i in 0..n {
        let segments = (0..s).map(|j| Segment {
            x: a[[j, 0]], y: a[[j, 1]], dx: d[[j, 0]], dy: d[[j, 1]], l2: l2[j],
        });
        let best = nearest(p[[i, 0]], p[[i, 1]], segments);
        kk[i] = best.k as i64;
        dd[i] = best.distance;
        q[[i, 0]] = best.foot[0];
        q[[i, 1]] = best.foot[1];
    }
    Ok((kk.into_pyarray(py), dd.into_pyarray(py), q.into_pyarray(py)))
}

/// A segment's origin, direction and squared length. Callers choose their own floor for l2.
#[derive(Clone, Copy)]
struct Segment {
    x: f64,
    y: f64,
    dx: f64,
    dy: f64,
    l2: f64,
}

struct Projection {
    k: usize,
    distance: f64,
    foot: [f64; 2],
    t: f64,
}

/// Match numpy argmin(hypot(foot - p)): first tie, first NaN. Comparing squared distances
/// instead can resolve a rounded tie to a different segment and change the interpolated height.
/// The product starts at 0., as numpy's sum(): never -0.
fn nearest(x: f64, y: f64, segments: impl Iterator<Item = Segment>) -> Projection {
    let mut best = Projection { k: 0, distance: f64::INFINITY, foot: [0.0; 2], t: 0.0 };
    for (k, s) in segments.enumerate() {
        let t = clip((0.0 + (x - s.x) * s.dx + (y - s.y) * s.dy) / s.l2, 0.0, 1.0);
        let foot = [s.x + t * s.dx, s.y + t * s.dy];
        let distance = (foot[0] - x).dhypot(foot[1] - y);
        if k == 0 || distance < best.distance || distance.is_nan() {
            best = Projection { k, distance, foot, t };
            if distance.is_nan() {
                break;
            }
        }
    }
    best
}

/// Fence panels against one road or bridge. Keep the winning fraction as well as the foot:
/// projecting the rounded foot back onto the segment would not reproduce the same height.
/// Storage is linear in the two input lengths, including for the three wall clearance probes.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn fence_projection<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, line: PyReadonlyArray2<'py, f64>)
    -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<f64>>)> {
    let (p, line) = (pts.as_array(), line.as_array());
    if p.ncols() != 2 || line.ncols() < 2 || line.nrows() < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("fence_projection: expected XY points and at least two line vertices"));
    }
    let segments: Vec<_> = (0..line.nrows() - 1).map(|i| {
        let (x, y) = (line[[i, 0]], line[[i, 1]]);
        let (dx, dy) = (line[[i + 1, 0]] - x, line[[i + 1, 1]] - y);
        let sq = dx * dx + dy * dy;
        Segment { x, y, dx, dy, l2: if sq < 1e-12 { 1e-12 } else { sq } }
    }).collect();
    let n = p.nrows();
    let mut indices = Vec::with_capacity(n);
    let mut distances = Vec::with_capacity(n);
    let mut feet = Array2::<f64>::zeros((n, 2));
    let mut fractions = Vec::with_capacity(n);
    for i in 0..n {
        let best = nearest(p[[i, 0]], p[[i, 1]], segments.iter().copied());
        indices.push(best.k as i64);
        distances.push(best.distance);
        feet[[i, 0]] = best.foot[0];
        feet[[i, 1]] = best.foot[1];
        fractions.push(best.t);
    }
    Ok((indices.into_pyarray(py), distances.into_pyarray(py), feet.into_pyarray(py), fractions.into_pyarray(py)))
}

#[cfg(test)]
mod projection_tests {
    use super::*;

    #[test]
    fn earliest_foot_and_clamped_fraction() {
        let a = Segment { x: 0., y: 0., dx: 4., dy: 0., l2: 16. };
        let b = Segment { x: 4., y: 0., dx: 0., dy: 4., l2: 16. };
        let hit = nearest(3., 1., [a, b].into_iter());
        assert_eq!((hit.k, hit.foot, hit.distance, hit.t), (0, [3., 0.], 1., 0.75));
        assert_eq!(nearest(-2., 0., [a].into_iter()).t, 0.);
        assert_eq!(nearest(8., 0., [a].into_iter()).t, 1.);
    }

    #[test]
    fn degenerate_and_first_nan() {
        let a = Segment { x: 1., y: 2., dx: 0., dy: 0., l2: 1e-12 };
        let b = Segment { x: f64::NAN, ..a };
        let hit = nearest(1., 2., [a].into_iter());
        assert_eq!((hit.foot, hit.t), ([1., 2.], 0.));
        let hit = nearest(1., 2., [a, b, b].into_iter());
        assert_eq!(hit.k, 1);
        assert!(hit.distance.is_nan());
    }
}

/// numpy's clip(v, lo, hi): NaN stays NaN.
fn clip(v: f64, lo: f64, hi: f64) -> f64 {
    if v.is_nan() { v } else { v.max(lo).min(hi) }
}
