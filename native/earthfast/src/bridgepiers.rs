//! Where a road bridge's piers may stand (roads.pier_sites): for each nominal site, evenly spaced along the deck, the
//! arcs within reach of it whose pier clears every road, track and lower deck under the bridge, the nearest first. The
//! whole foot is tested (a wall from end to end, each column of a bent), against each road's own half width: 7 m from
//! the centre line, whatever the road, left piers in a motorway's outer lanes (GitHub #1744), and a stack's piers went
//! through the decks below. And how deep a deck truss may hang under its bridge (bridgetypes.truss_members): a span's
//! eighth whatever lay under it put its lower chord on the motorway below, eight metres down (GitHub #1744).

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

use crate::dm::Dm;

type P2 = [f64; 2];

/// What a pier keeps off: segment a-b, no part of the foot nearer than `clear`. `z` (at a, b): a deck's top, an obstacle
/// only where it lies more than `Deck::over` under the bridge's own; None: on the ground.
pub struct Obstacle {
    pub a: P2,
    pub b: P2,
    pub clear: f64,
    pub z: Option<P2>,
}

/// The bridge's deck: arcs s, points xy, tops z.
pub struct Deck<'a> {
    pub s: &'a [f64],
    pub xy: &'a [P2],
    pub z: &'a [f64],
    pub over: f64,
}

/// Its piers' foot across the deck: one wall of half length `wall`, or columns at `columns` (offsets from the line).
pub enum Foot<'a> {
    Wall(f64),
    Columns(&'a [f64]),
}

impl Deck<'_> {
    /// The point, unit along and top at arc x (inside the deck).
    fn at(&self, x: f64) -> (P2, P2, f64) {
        let n = self.s.len();
        let k = self.s.partition_point(|&a| a <= x).clamp(1, n - 1);
        // (doubled points: the last segment with a length)
        let k = (1..=k).rev().find(|&k| self.s[k] > self.s[k - 1]).unwrap_or(k);
        let (p, q, l) = (self.xy[k - 1], self.xy[k], (self.s[k] - self.s[k - 1]).max(1e-9));
        let t = ((x - self.s[k - 1]) / l).clamp(0.0, 1.0);
        let d = [q[0] - p[0], q[1] - p[1]];
        ([p[0] + t * d[0], p[1] + t * d[1]], [d[0] / l, d[1] / l], self.z[k - 1] + t * (self.z[k] - self.z[k - 1]))
    }
}

/// (distance, share along a-b) of the point p from segment a-b.
fn point_seg(p: P2, a: P2, b: P2) -> (f64, f64) {
    let d = [b[0] - a[0], b[1] - a[1]];
    let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
    let t = (((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / l2).clamp(0.0, 1.0);
    ((p[0] - (a[0] + t * d[0])).dhypot(p[1] - (a[1] + t * d[1])), t)
}

/// (distance, share along a-b of its nearest point) of segment p-q from segment a-b.
pub(crate) fn seg_seg(p: P2, q: P2, a: P2, b: P2) -> (f64, f64) {
    let (r, d) = ([q[0] - p[0], q[1] - p[1]], [b[0] - a[0], b[1] - a[1]]);
    let w = [a[0] - p[0], a[1] - p[1]];
    let den = r[0] * d[1] - r[1] * d[0];
    if den.abs() > 1e-12 {
        let u = (w[0] * d[1] - w[1] * d[0]) / den;
        let t = (w[0] * r[1] - w[1] * r[0]) / den;
        if (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&t) {
            return (0.0, t);
        }
    }
    let ends = [point_seg(p, a, b), point_seg(q, a, b), (point_seg(a, p, q).0, 0.0), (point_seg(b, p, q).0, 1.0)];
    ends.into_iter().fold((f64::INFINITY, 0.0), |m, e| if e.0 < m.0 { e } else { m })
}

fn clear_at(deck: &Deck, foot: &Foot, near: &[&Obstacle], x: f64) -> bool {
    let (p, u, top) = deck.at(x);
    let off = |o: f64| [p[0] - u[1] * o, p[1] + u[0] * o];
    near.iter().all(|o| {
        let hit = |(d, t): (f64, f64)| {
            d < o.clear && o.z.is_none_or(|z| z[0] + t * (z[1] - z[0]) < top - deck.over)
        };
        match foot {
            Foot::Wall(h) => !hit(seg_seg(off(-h), off(*h), o.a, o.b)),
            Foot::Columns(c) => !c.iter().any(|&c| hit(point_seg(off(c), o.a, o.b))),
        }
    })
}

/// The clear arcs of each of the n - 1 nominal sites of a deck of n spans, at most `reach` from the site and at least
/// `end` from the deck's ends, `step` apart, the nearest first (at equal distance the one further along).
pub fn clear_sites(deck: &Deck, foot: &Foot, obstacles: &[Obstacle], n: usize, reach: f64, end: f64, step: f64)
    -> Vec<Vec<f64>> {
    let m = deck.s.len();
    if m < 2 || n < 2 || !(step > 0.0) {
        return Vec::new();
    }
    let len = deck.s[m - 1];
    let half = match foot {
        Foot::Wall(h) => *h,
        Foot::Columns(c) => c.iter().fold(0.0, |a: f64, c| a.max(c.abs())),
    };
    let steps = (reach / step).floor() as usize;
    (1..n).map(|i| {
        let at = len * i as f64 / n as f64;
        // (only what can come near this site: within the reach along the deck and the foot across it)
        let c = deck.at(at).0;
        let near: Vec<&Obstacle> = obstacles.iter()
            .filter(|o| point_seg(c, o.a, o.b).0 < o.clear + half + reach + step).collect();
        let mut out = Vec::new();
        for k in 0..=steps {
            let d = k as f64 * step;
            for x in [at + d, at - d].into_iter().take(if k == 0 { 1 } else { 2 }) {
                if x >= end && x <= len - end && clear_at(deck, foot, &near, x) {
                    out.push(x);
                }
            }
        }
        out
    }).collect()
}

/// Where slender columns may stand under a deck `width` wide in place of a wall or a bent.
pub struct Columns {
    pub width: f64,
    /// m a column's middle keeps inside the deck's edge.
    pub inside: f64,
    /// A lone column stands at most this share of the width off the deck's line ...
    pub lone: f64,
    /// ... else there are two, on both sides of it, at least this far apart.
    pub apart: f64,
    /// m of moving along the deck that a metre off its line is worth.
    pub skew: f64,
}

/// A place for columns: the arc, their offsets across the deck (one or two), the top of the highest lower deck that
/// their crossbeam, as wide as the bridge, would lie over (-inf: none).
#[derive(Debug, PartialEq)]
pub struct Stand {
    pub arc: f64,
    pub off: Vec<f64>,
    pub under: f64,
}

/// The places for columns near each arc of `at`, at most `reach` from it and at least `end` from the deck's ends, the
/// best first: near the arc and the deck's line. One column in a median or a gore needs a tenth of a wall's room:
/// interchanges had decks of 100 to 200 m with nothing under them (GitHub #1551, #1743, #1751).
pub fn column_stands(deck: &Deck, how: &Columns, obstacles: &[Obstacle], at: &[f64], reach: f64, end: f64, step: f64)
    -> Vec<Vec<Stand>> {
    let m = deck.s.len();
    let most = how.width / 2.0 - how.inside;
    if m < 2 || !(step > 0.0) || !(most >= 0.0) {
        return at.iter().map(|_| Vec::new()).collect();
    }
    let len = deck.s[m - 1];
    let side = (most / step).floor() as i64;
    let steps = (reach / step).floor() as i64;
    at.iter().map(|&mid| {
        let c = deck.at(mid.clamp(0.0, len)).0;
        let near: Vec<&Obstacle> = obstacles.iter()
            .filter(|o| point_seg(c, o.a, o.b).0 < o.clear + how.width / 2.0 + reach + step).collect();
        let mut out: Vec<(f64, Stand)> = Vec::new();
        for k in -steps..=steps {
            let x = mid + k as f64 * step;
            if x < end || x > len - end {
                continue;
            }
            let free: Vec<f64> = (-side..=side).map(|j| j as f64 * step)
                .filter(|&o| clear_at(deck, &Foot::Columns(&[o]), &near, x)).collect();
            let least = free.iter().copied().fold(f64::INFINITY, |a: f64, o| if o.abs() < a.abs() { o } else { a });
            let off = if least.abs() <= how.lone * how.width {
                vec![least]
            } else {
                match (free.first(), free.last()) {
                    (Some(&a), Some(&b)) if a < 0.0 && b > 0.0 && b - a >= how.apart => vec![a, b],
                    _ => continue,
                }
            };
            let lean = off.iter().sum::<f64>().abs() / off.len() as f64;
            let cost = (k as f64 * step).abs() + how.skew * lean;
            out.push((cost, Stand { arc: x, under: beam_over(deck, how.width / 2.0, &near, x), off }));
        }
        out.sort_by(|p, q| p.0.total_cmp(&q.0).then(q.1.arc.total_cmp(&p.1.arc)));
        out.into_iter().map(|p| p.1).collect()
    }).collect()
}

/// The highest top of the lower decks across the deck's half width `half` at arc x (-inf: none).
fn beam_over(deck: &Deck, half: f64, near: &[&Obstacle], x: f64) -> f64 {
    let (p, u, top) = deck.at(x);
    let off = |o: f64| [p[0] - u[1] * o, p[1] + u[0] * o];
    near.iter().fold(f64::NEG_INFINITY, |m, o| {
        let Some(z) = o.z else { return m };
        let (d, t) = seg_seg(off(-half), off(half), o.a, o.b);
        let h = z[0] + t * (z[1] - z[0]);
        if d < o.clear && h < top - deck.over { m.max(h) } else { m }
    })
}

/// Where a road the map has in a tunnel lies open to the sky: the runs (first, last point) of its line pts whose ground z
/// (NaN: not asked) is less than `roof` over the road, no room for a tunnel's roof. The road's height: straight between
/// the ground at its two mouths; from one mouth (the other NaN) that height, at most `near` m from it. I-395 under E
/// Street in Washington: a mapped tunnel in an open cut, two bridge piers in its lanes.
pub fn open_runs(pts: &[P2], z: &[f64], mouths: P2, roof: f64, near: f64) -> Vec<(usize, usize)> {
    let mut s = vec![0.0; pts.len()];
    for i in 1..pts.len() {
        s[i] = s[i - 1] + (pts[i][0] - pts[i - 1][0]).dhypot(pts[i][1] - pts[i - 1][1]);
    }
    let len = s.last().copied().unwrap_or(0.0);
    let open = |i: usize| {
        let road = match (mouths[0].is_finite(), mouths[1].is_finite()) {
            (true, true) if len > 0.0 => mouths[0] + s[i] / len * (mouths[1] - mouths[0]),
            (true, _) if s[i] <= near => mouths[0],
            (_, true) if len - s[i] <= near => mouths[1],
            _ => return false,
        };
        z[i] < road + roof
    };
    let (mut out, mut from) = (vec![], None);
    for i in 0..=pts.len() {
        match (i < pts.len() && open(i), from) {
            (true, None) => from = Some(i),
            (false, Some(a)) => {
                if i - 1 > a {
                    out.push((a, i - 1));
                }
                from = None;
            }
            _ => {}
        }
    }
    out
}

/// open_runs for Python: a line's points with the ground over them, the ground at its mouths (NaN: none).
#[pyfunction]
pub fn open_road(pts: PyReadonlyArray2<'_, f64>, z: PyReadonlyArray1<'_, f64>, mouth0: f64, mouth1: f64, roof: f64,
                 near: f64) -> PyResult<Vec<(usize, usize)>> {
    let (p, z) = (rows(&pts)?, col(&z));
    if p.len() != z.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("open_road: mismatched lengths"));
    }
    Ok(open_runs(&p, &z, [mouth0, mouth1], roof, near))
}

/// A deck truss's stations: across it from l to r, its top chord at `top`, the ground under it at `ground`.
pub struct Station {
    pub l: P2,
    pub r: P2,
    pub top: f64,
    pub ground: f64,
}

/// What a deck truss keeps over: a road or a deck `headroom`, the ground `over_ground`; its depth changes by at most
/// `slope` a station; shallower than `least`, there is none.
pub struct Room {
    pub headroom: f64,
    pub over_ground: f64,
    pub along: f64,
    pub slope: f64,
    pub least: f64,
}

/// The depth (m) of a deck truss at each station, at most `depth`, 0 where it has no room. Under it: segments a-b of
/// roads and decks (clear: their half width; z: their surface), each counted for the stations it passes within
/// `along` of (half a panel: what lies between two stations is under the chord that joins them).
pub fn truss_depths(st: &[Station], under: &[Obstacle], depth: f64, room: &Room) -> Vec<f64> {
    let mut d: Vec<f64> = st.iter().map(|s| {
        let floor = under.iter().fold(s.ground + room.over_ground, |f, o| {
            let (dist, t) = seg_seg(s.l, s.r, o.a, o.b);
            let z = o.z.map_or(s.ground, |z| z[0] + t * (z[1] - z[0]));
            if dist < o.clear + room.along && z < s.top { f.max(z + room.headroom) } else { f }
        });
        let free = (s.top - floor).min(depth);
        if free < room.least { 0.0 } else { free }
    }).collect();
    // (haunched: shallower toward the station with the least room, on both sides of it; a gap is an end, not a haunch)
    let n = d.len();
    for i in 1..n {
        if d[i] > 0.0 && d[i - 1] > 0.0 { d[i] = d[i].min(d[i - 1] + room.slope); }
    }
    for i in (1..n).rev() {
        if d[i] > 0.0 && d[i - 1] > 0.0 { d[i - 1] = d[i - 1].min(d[i] + room.slope); }
    }
    d
}

/// truss_depths for Python: stations (left, right, top, ground), what is under them (a-b, half, za, zb).
#[pyfunction]
#[pyo3(signature = (left, right, top, ground, a, b, half, za, zb, depth, headroom, over_ground, along, slope, least))]
#[allow(clippy::too_many_arguments)]
pub fn deck_truss_depths<'py>(left: PyReadonlyArray2<'py, f64>, right: PyReadonlyArray2<'py, f64>,
                              top: PyReadonlyArray1<'py, f64>, ground: PyReadonlyArray1<'py, f64>,
                              a: PyReadonlyArray2<'py, f64>, b: PyReadonlyArray2<'py, f64>,
                              half: PyReadonlyArray1<'py, f64>, za: PyReadonlyArray1<'py, f64>,
                              zb: PyReadonlyArray1<'py, f64>, depth: f64, headroom: f64, over_ground: f64,
                              along: f64, slope: f64, least: f64) -> PyResult<Vec<f64>> {
    let (l, r, tv, gv) = (rows(&left)?, rows(&right)?, col(&top), col(&ground));
    if [r.len(), tv.len(), gv.len()] != [l.len(); 3] {
        return Err(pyo3::exceptions::PyValueError::new_err("deck_truss_depths: mismatched lengths"));
    }
    let under = obstacles(&a, &b, &half, &za, &zb)?;
    let st: Vec<Station> = (0..l.len()).map(|i| Station { l: l[i], r: r[i], top: tv[i], ground: gv[i] }).collect();
    Ok(truss_depths(&st, &under, depth, &Room { headroom, over_ground, along, slope, least }))
}

/// bridgetypes.SUPPORTS_ABI: lines_near_box, clear_of_lines, pier_obstacles and (2) bridge_pier_columns as the server
/// calls them.
pub const SUPPORTS_ABI: u32 = 2;

/// The segments of the lines (points xy, line k's from off[k] to off[k + 1]) whose boxes meet the box lo-hi: (the index
/// of each one's first point, its line), in order.
pub fn segments_in_box(xy: &[P2], off: &[usize], lo: P2, hi: P2) -> (Vec<usize>, Vec<usize>) {
    let (mut first, mut line) = (Vec::new(), Vec::new());
    for (k, w) in off.windows(2).enumerate() {
        for i in w[0]..w[1].saturating_sub(1) {
            let (a, b) = (xy[i], xy[i + 1]);
            if (0..2).all(|c| !(a[c].max(b[c]) < lo[c] || a[c].min(b[c]) > hi[c])) {
                first.push(i);
                line.push(k);
            }
        }
    }
    (first, line)
}

/// segments_in_box for Python: (first points, lines, the points any of them has, once each, in order).
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn lines_near_box<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, off: Vec<usize>, lo: P2, hi: P2)
    -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>)> {
    let xyv = rows(&xy)?;
    if off.last().is_none_or(|&n| n != xyv.len()) || off.windows(2).any(|w| w[0] > w[1]) {
        return Err(pyo3::exceptions::PyValueError::new_err("lines_near_box: offsets do not match the points"));
    }
    let (first, line) = segments_in_box(&xyv, &off, lo, hi);
    let mut used: Vec<i64> = first.iter().flat_map(|&i| [i as i64, i as i64 + 1]).collect();
    used.dedup();           // (the segments come in the points' order)
    let ints = |v: Vec<usize>| v.into_iter().map(|i| i as i64).collect::<Vec<i64>>();
    Ok((ints(first).into_pyarray(py), ints(line).into_pyarray(py), used.into_pyarray(py)))
}

/// bridge_pier_arcs' obstacles (a, b, clear, za, zb) of the lines (points (k, 2 or more), clear distance, tops (k,) or
/// None: on the ground) under a deck: their segments, in order, that come within `reach` and their clear distance of
/// the deck's box lo-hi. What lies farther changes no site.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn pier_obstacles<'py>(py: Python<'py>,
                           lines: Vec<(PyReadonlyArray2<'py, f64>, f64, Option<PyReadonlyArray1<'py, f64>>)>,
                           lo: P2, hi: P2, reach: f64)
    -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<f64>>,
                 Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let bad = |what: &str| pyo3::exceptions::PyValueError::new_err(format!("pier_obstacles: {what}"));
    let (mut a, mut b): (Vec<P2>, Vec<P2>) = (Vec::new(), Vec::new());
    let (mut clear, mut za, mut zb) = (Vec::new(), Vec::new(), Vec::new());
    for (xy, c, z) in &lines {
        let v = xy.as_array();
        if v.nrows() < 2 { continue; }
        if v.ncols() < 2 { return Err(bad("points need two columns")); }
        let z = z.as_ref().map(col);
        if z.as_ref().is_some_and(|z| z.len() != v.nrows()) { return Err(bad("a top for every point")); }
        let pad = reach + c;
        let at = |i: usize| [v[[i, 0]], v[[i, 1]]];
        for i in 0..v.nrows() - 1 {
            let (p, q) = (at(i), at(i + 1));
            if (0..2).any(|k| p[k].max(q[k]) < lo[k] - pad || p[k].min(q[k]) > hi[k] + pad) { continue; }
            a.push(p);
            b.push(q);
            clear.push(*c);
            za.push(z.as_ref().map_or(f64::NAN, |z| z[i]));
            zb.push(z.as_ref().map_or(f64::NAN, |z| z[i + 1]));
        }
    }
    let points = |v: Vec<P2>| numpy::ndarray::Array2::from_shape_fn((v.len(), 2), |(i, k)| v[i][k]).into_pyarray(py);
    Ok((points(a), points(b), clear.into_pyarray(py), za.into_pyarray(py), zb.into_pyarray(py)))
}

/// Whether no line comes within gap of any of the points foot: each line's own half width added.
#[pyfunction]
pub fn clear_of_lines<'py>(foot: PyReadonlyArray2<'py, f64>, lines: Vec<(PyReadonlyArray2<'py, f64>, f64)>, gap: f64)
    -> PyResult<bool> {
    let foot = rows(&foot)?;
    for (ln, half) in &lines {
        let ln = rows(ln)?;
        if ln.windows(2).any(|w| foot.iter().any(|&q| foot_dist(q, w[0], w[1]) < gap + half)) {
            return Ok(false);
        }
    }
    Ok(true)
}

/// The distance of q from segment a-b, as bridgetypes._seg_dist has it (its least length and its order of operations:
/// the same bits).
fn foot_dist(q: P2, a: P2, b: P2) -> f64 {
    let d = [b[0] - a[0], b[1] - a[1]];
    let t = (((q[0] - a[0]) * d[0] + (q[1] - a[1]) * d[1]) / (d[0] * d[0] + d[1] * d[1]).max(1e-9)).clamp(0.0, 1.0);
    (a[0] + t * d[0] - q[0]).dhypot(a[1] + t * d[1] - q[1])
}

fn rows(v: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P2>> {
    let v = v.as_array();
    if v.nrows() > 0 && v.ncols() != 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("bridgepiers: points need two columns"));
    }
    Ok(v.rows().into_iter().map(|r| [r[0], r[1]]).collect())
}

fn col(v: &PyReadonlyArray1<'_, f64>) -> Vec<f64> {
    v.as_array().to_vec()
}

fn obstacles(a: &PyReadonlyArray2<'_, f64>, b: &PyReadonlyArray2<'_, f64>, clear: &PyReadonlyArray1<'_, f64>,
             za: &PyReadonlyArray1<'_, f64>, zb: &PyReadonlyArray1<'_, f64>) -> PyResult<Vec<Obstacle>> {
    let (av, bv, cv, zav, zbv) = (rows(a)?, rows(b)?, col(clear), col(za), col(zb));
    if [bv.len(), cv.len(), zav.len(), zbv.len()] != [av.len(); 4] {
        return Err(pyo3::exceptions::PyValueError::new_err("bridgepiers: mismatched lengths"));
    }
    Ok((0..av.len()).map(|i| Obstacle {
        a: av[i],
        b: bv[i],
        clear: cv[i],
        z: if zav[i].is_nan() || zbv[i].is_nan() { None } else { Some([zav[i], zbv[i]]) },
    }).collect())
}

/// clear_sites for Python: the deck (s, xy, z), its foot (columns empty: a wall of half length wall), the obstacles
/// a-b with their clear distance and tops (za, zb; NaN: on the ground).
#[pyfunction]
#[pyo3(signature = (s, xy, z, wall, columns, a, b, clear, za, zb, n, reach, end, step, over))]
#[allow(clippy::too_many_arguments)]
pub fn bridge_pier_arcs<'py>(s: PyReadonlyArray1<'py, f64>, xy: PyReadonlyArray2<'py, f64>,
                             z: PyReadonlyArray1<'py, f64>, wall: f64, columns: Vec<f64>,
                             a: PyReadonlyArray2<'py, f64>, b: PyReadonlyArray2<'py, f64>,
                             clear: PyReadonlyArray1<'py, f64>, za: PyReadonlyArray1<'py, f64>,
                             zb: PyReadonlyArray1<'py, f64>, n: usize, reach: f64, end: f64, step: f64, over: f64)
    -> PyResult<Vec<Vec<f64>>> {
    let (sv, xyv, zv) = (col(&s), rows(&xy)?, col(&z));
    if xyv.len() != sv.len() || zv.len() != sv.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("bridge_pier_arcs: mismatched lengths"));
    }
    let obstacles = obstacles(&a, &b, &clear, &za, &zb)?;
    let deck = Deck { s: &sv, xy: &xyv, z: &zv, over };
    let foot = if columns.is_empty() { Foot::Wall(wall) } else { Foot::Columns(&columns) };
    Ok(clear_sites(&deck, &foot, &obstacles, n, reach, end, step))
}

/// column_stands for Python: the deck and the obstacles as bridge_pier_arcs has them; per arc of `at` its places [(arc,
/// offsets, top of the highest deck under the crossbeam)].
#[pyfunction]
#[pyo3(signature = (s, xy, z, how, a, b, clear, za, zb, at, reach, end, step, over))]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn bridge_pier_columns<'py>(s: PyReadonlyArray1<'py, f64>, xy: PyReadonlyArray2<'py, f64>,
                                z: PyReadonlyArray1<'py, f64>, how: (f64, f64, f64, f64, f64),
                                a: PyReadonlyArray2<'py, f64>, b: PyReadonlyArray2<'py, f64>,
                                clear: PyReadonlyArray1<'py, f64>, za: PyReadonlyArray1<'py, f64>,
                                zb: PyReadonlyArray1<'py, f64>, at: Vec<f64>, reach: f64, end: f64, step: f64,
                                over: f64) -> PyResult<Vec<Vec<(f64, Vec<f64>, f64)>>> {
    let (sv, xyv, zv) = (col(&s), rows(&xy)?, col(&z));
    if xyv.len() != sv.len() || zv.len() != sv.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("bridge_pier_columns: mismatched lengths"));
    }
    let obstacles = obstacles(&a, &b, &clear, &za, &zb)?;
    let deck = Deck { s: &sv, xy: &xyv, z: &zv, over };
    let how = Columns { width: how.0, inside: how.1, lone: how.2, apart: how.3, skew: how.4 };
    Ok(column_stands(&deck, &how, &obstacles, &at, reach, end, step).into_iter()
        .map(|v| v.into_iter().map(|c| (c.arc, c.off, c.under)).collect()).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    const S: [f64; 3] = [0.0, 50.0, 100.0];
    const XY: [P2; 3] = [[0.0, 0.0], [50.0, 0.0], [100.0, 0.0]];
    const Z: [f64; 3] = [12.0; 3];

    fn first(foot: &Foot, o: &[Obstacle]) -> Option<f64> {
        let deck = Deck { s: &S, xy: &XY, z: &Z, over: 2.0 };
        let got = clear_sites(&deck, foot, o, 2, 20.0, 10.0, 1.0);
        assert_eq!(got.len(), 1);
        got[0].first().copied()
    }

    fn road(x: f64, clear: f64, z: Option<P2>) -> Obstacle {
        Obstacle { a: [x, -60.0], b: [x, 60.0], clear, z }
    }

    #[test]
    fn nothing_under_it_stands_in_the_middle() {
        assert_eq!(first(&Foot::Wall(4.0), &[]), Some(50.0));
    }

    #[test]
    fn moved_by_the_roads_own_width() {
        assert_eq!(first(&Foot::Wall(4.0), &[road(52.0, 5.0, None)]), Some(47.0));
        assert_eq!(first(&Foot::Wall(4.0), &[road(52.0, 12.0, None)]), Some(40.0));
        assert_eq!(first(&Foot::Wall(4.0), &[road(50.0, 40.0, None)]), None, "no room: left out");
    }

    #[test]
    fn the_walls_far_end_counts() {
        // a road along the deck, 6 m beside its line: clear of the line, not of the wall's end
        let o = [Obstacle { a: [0.0, 6.0], b: [100.0, 6.0], clear: 3.0, z: None }];
        assert_eq!(first(&Foot::Wall(2.0), &o), Some(50.0));
        assert_eq!(first(&Foot::Wall(4.0), &o), None);
    }

    const HOW: Columns = Columns { width: 12.0, inside: 1.5, lone: 0.25, apart: 5.0, skew: 2.0 };

    fn stands(o: &[Obstacle], width: f64) -> Vec<Stand> {
        let (s, xy, z) = ([0.0, 200.0], [[0.0, 0.0], [200.0, 0.0]], [20.0, 20.0]);
        let deck = Deck { s: &s, xy: &xy, z: &z, over: 3.0 };
        column_stands(&deck, &Columns { width, ..HOW }, o, &[100.0], 14.0, 16.0, 1.0).remove(0)
    }

    fn along(y: f64, clear: f64, z: Option<P2>) -> Obstacle {
        Obstacle { a: [-50.0, y], b: [250.0, y], clear, z }
    }

    #[test]
    fn a_lone_column_in_a_median_too_narrow_for_a_wall() {
        // (carriageways along the deck, their clear distances ending 2 m either side of a line 1 m off the deck's)
        let v = stands(&[along(11.0, 8.0, None), along(-9.0, 8.0, None)], 12.0);
        assert_eq!((v[0].arc, v[0].off.clone()), (100.0, vec![0.0]));
        assert!(v.iter().all(|c| c.off.len() == 1 && c.off[0] >= -1.0 && c.off[0] <= 3.0));
        assert_eq!(v[0].under, f64::NEG_INFINITY);
    }

    #[test]
    fn two_columns_astride_a_road_along_the_deck() {
        let v = stands(&[along(0.0, 6.0, None)], 20.0);
        assert_eq!((v[0].arc, v[0].off.clone()), (100.0, vec![-8.0, 8.0]));
        // (no room at one side: a deck does not stand on a column at its edge)
        assert!(stands(&[along(-2.0, 8.0, None)], 20.0).is_empty());
        assert!(stands(&[along(0.0, 60.0, None)], 20.0).is_empty());
    }

    #[test]
    fn a_crossbeam_knows_the_deck_under_it() {
        let v = stands(&[along(9.0, 7.0, Some([12.0, 12.0]))], 12.0);
        assert_eq!((v[0].off.clone(), v[0].under), (vec![0.0], 12.0));
        // (a deck at the bridge's own height is not under it)
        assert_eq!(stands(&[along(9.0, 7.0, Some([19.0, 19.0]))], 12.0)[0].under, f64::NEG_INFINITY);
    }

    #[test]
    fn a_road_between_two_columns() {
        let o = [Obstacle { a: [0.0, 0.0], b: [100.0, 0.0], clear: 6.0, z: None }];
        assert_eq!(first(&Foot::Columns(&[-8.0, 8.0]), &o), Some(50.0));
        assert_eq!(first(&Foot::Columns(&[-8.0, 0.0, 8.0]), &o), None);
    }

    #[test]
    fn only_a_lower_deck_is_in_the_way() {
        assert_eq!(first(&Foot::Wall(4.0), &[road(50.0, 5.0, Some([5.0, 5.0]))]), Some(55.0));
        assert_eq!(first(&Foot::Wall(4.0), &[road(50.0, 5.0, Some([12.0, 12.0]))]), Some(50.0), "the bridge itself");
        assert_eq!(first(&Foot::Wall(4.0), &[road(50.0, 5.0, Some([20.0, 20.0]))]), Some(50.0), "the one above");
    }

    fn truss(roads: &[Obstacle]) -> Vec<f64> {
        let st: Vec<Station> = (0..7).map(|i| {
            let x = 14.0 * i as f64;
            Station { l: [x, 6.0], r: [x, -6.0], top: 20.0, ground: 0.0 }
        }).collect();
        truss_depths(&st, roads, 12.0, &Room { headroom: 5.0, over_ground: 1.0, along: 7.0, slope: 3.5, least: 2.0 })
    }

    #[test]
    fn a_truss_over_open_ground_is_as_deep_as_its_span_asks() {
        assert_eq!(truss(&[]), vec![12.0; 7]);
    }

    #[test]
    fn a_truss_keeps_the_road_under_its_headroom() {
        // a road's surface 9 m under the top chord at the fourth station: 4 m of truss there, deeper away from it
        assert_eq!(truss(&[road(42.0, 4.0, Some([11.0, 11.0]))]), vec![12.0, 11.0, 7.5, 4.0, 7.5, 11.0, 12.0]);
        // ... 6 m under it: no room for one, and the rest keeps its depth
        assert_eq!(truss(&[road(42.0, 4.0, Some([14.0, 14.0]))]), vec![12.0, 12.0, 12.0, 0.0, 12.0, 12.0, 12.0]);
        // ... between two stations: under both
        assert_eq!(truss(&[road(49.0, 4.0, Some([14.0, 14.0]))])[3..5], [0.0, 0.0]);
        // a deck over the truss is not under it
        assert_eq!(truss(&[road(42.0, 4.0, Some([25.0, 25.0]))]), vec![12.0; 7]);
    }

    #[test]
    fn a_mapped_tunnel_is_open_where_its_road_has_no_room_for_a_roof() {
        let pts: Vec<P2> = (0..=20).map(|i| [0.0, 10.0 * i as f64]).collect();
        // the road falls from 5 to 1 m; the ground over it lies on it up to 60 m, then 8 m over it
        let z: Vec<f64> = (0..=20).map(|i| 5.0 - 0.2 * i as f64 + if i <= 6 { -0.5 } else { 8.0 }).collect();
        assert_eq!(open_runs(&pts, &z, [5.0, 1.0], 3.0, 100.0), [(0, 6)]);
        // one mouth: only near it; none: nothing known, nothing open; ground not asked: not open
        let low = vec![1.0; 21];
        assert_eq!(open_runs(&pts, &low, [5.0, f64::NAN], 3.0, 100.0), [(0, 10)]);
        assert_eq!(open_runs(&pts, &low, [f64::NAN, 5.0], 3.0, 100.0), [(10, 20)]);
        assert!(open_runs(&pts, &low, [f64::NAN; 2], 3.0, 100.0).is_empty());
        assert!(open_runs(&pts, &[f64::NAN; 21], [5.0, 1.0], 3.0, 100.0).is_empty());
        assert!(open_runs(&[], &[], [5.0, 1.0], 3.0, 100.0).is_empty());
    }
}
