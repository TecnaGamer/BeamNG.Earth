//! Sports pitches: a mapped pitch's tags read, its rectangle found, its sport's lines laid in it, and the lines cut to a
//! road tile as road mesh line chunks (server/pitches.py). After Robitnik's pitches.py (PR #1156).
//!
//! A pitch is laid out in a frame of its own, from its longitudes and latitudes alone: road tiles have frames of their
//! own, and a line that crosses two tiles must be the same line in both. No sport, several sports, a hall, a shape that
//! is not a rectangle or a size that does not fit the sport: no lines (wrong markings are worse than none).
use crate::dm::Dm;
use crate::roadnet::pyfloat::py_round;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use serde_json::Value;

type P2 = [f64; 2];
/// A straight marking: both ends (m, x along the pitch, y across it, from its centre) and its width (m).
type Seg = (P2, P2, f64);

const FILL_MIN: f64 = 0.80; // the polygon's area / its rectangle's: less is not a pitch's rectangle
const WIDE: f64 = 0.12; // m: football's lines (the laws' most)
const FINE: f64 = 0.08; // m: the courts' (5 cm on a real one, which shimmers in the game)
const EDGE_M: f64 = 1e-3; // the tile box is half-open: a line on the far edge is the next tile's (parking.MARK_EDGE_M)
const MIN_M: f64 = 0.02; // a shorter piece at a tile's edge is left out

const SOCCER: u8 = 1;
const TENNIS: u8 = 2;
const BASKETBALL: u8 = 3;
const VOLLEYBALL: u8 = 4;
const BEACH: u8 = 5;

const TURF: u8 = 1; // mown grass or artificial turf
const HARD: u8 = 2; // a paved court

fn sport_id(name: &str) -> Option<u8> {
    Some(match name {
        "soccer" | "football" => SOCCER,
        "tennis" => TENNIS,
        "basketball" => BASKETBALL,
        "volleyball" => VOLLEYBALL,
        "beachvolleyball" => BEACH,
        _ => return None,
    })
}

/// (sport, ground) of a pitch from its OSM tags (a JSON object) and Overture's surface. Sport 0: none mapped, several,
/// one without a layout here, or a pitch that is not on the open ground.
fn read_tags(tags: &str, surface: &str) -> (u8, u8) {
    let doc: Value = serde_json::from_str(tags).unwrap_or(Value::Null);
    let tag = |k: &str| doc.get(k).and_then(Value::as_str).unwrap_or("").trim().to_lowercase();
    let mut names: Vec<String> =
        tag("sport").split(';').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect();
    names.sort();
    names.dedup();
    let ids: Vec<Option<u8>> = names.iter().map(|n| sport_id(n)).collect();
    let mut sport = match ids.first() {
        Some(&Some(first)) if ids.iter().all(|&i| i == Some(first)) => first,
        _ => 0,
    };
    let known_sport = sport;
    let yes = |k: &str| !matches!(tag(k).as_str(), "" | "no");
    if yes("indoor") || yes("covered") || yes("tunnel")
        || matches!(tag("location").as_str(), "underground" | "indoor" | "roof" | "rooftop") {
        sport = 0;
    }
    let ov = surface.trim().to_lowercase();
    let mapped = tag("surface");
    if sport == VOLLEYBALL && (mapped == "sand" || mapped.is_empty() && ov == "recreation_sand") {
        sport = BEACH;
    }
    let ground = match mapped.as_str() {
        "grass" | "artificial_turf" | "artificial_grass" | "turf" => TURF,
        "asphalt" | "concrete" | "acrylic" | "paved" | "tartan" | "rubber" => HARD,
        "" => match ov.as_str() {
            "recreation_grass" | "grass" => TURF,
            "paved" | "recreation_paved" => HARD,
            "" | "nan" | "none" => match known_sport {
                SOCCER => TURF,
                TENNIS | BASKETBALL | VOLLEYBALL => HARD,
                _ => 0,
            },
            _ => 0,
        },
        _ => 0,
    };
    (sport, ground)
}

// --- the rectangle ---------------------------------------------------------------------------------------------------

struct Rect {
    centre: P2,
    u: P2, // the long side's direction
    length: f64,
    width: f64,
    fill: f64,
}

fn ring_area(r: &[P2]) -> f64 {
    let mut s = 0.0;
    for i in 0..r.len() {
        let (a, b) = (r[i], r[(i + 1) % r.len()]);
        s += a[0] * b[1] - b[0] * a[1];
    }
    s.abs() / 2.0
}

fn hull(rings: &[Vec<P2>]) -> Vec<P2> {
    let snap = |v: f64| (v * 1e4).round() / 1e4; // (0.1 mm: a corner two map cells share is one corner)
    let mut p: Vec<P2> = rings.iter().flatten().map(|q| [snap(q[0]), snap(q[1])]).collect();
    p.sort_by(|a, b| a[0].total_cmp(&b[0]).then(a[1].total_cmp(&b[1])));
    p.dedup();
    if p.len() < 3 {
        return p;
    }
    fn half<'a>(points: impl Iterator<Item = &'a P2>) -> Vec<P2> {
        let mut out: Vec<P2> = Vec::new();
        for q in points {
            while out.len() >= 2 {
                let (a, b) = (out[out.len() - 2], out[out.len() - 1]);
                if (b[0] - a[0]) * (q[1] - a[1]) - (b[1] - a[1]) * (q[0] - a[0]) > 0.0 {
                    break;
                }
                out.pop();
            }
            out.push(*q);
        }
        out.pop();
        out
    }
    let mut lo = half(p.iter());
    lo.extend(half(p.iter().rev()));
    lo
}

/// The smallest rectangle round the rings (a pitch, or its pieces from several map cells).
fn fit(rings: &[Vec<P2>]) -> Option<Rect> {
    let h = hull(rings);
    if h.len() < 3 {
        return None;
    }
    let mut best: Option<(f64, P2, [f64; 4])> = None;
    for i in 0..h.len() {
        let (a, b) = (h[i], h[(i + 1) % h.len()]);
        let d = [b[0] - a[0], b[1] - a[1]];
        let n = d[0].dhypot(d[1]);
        if n < 1e-6 {
            continue;
        }
        let u = [d[0] / n, d[1] / n];
        let mut e = [f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY];
        for p in &h {
            let (s, t) = (p[0] * u[0] + p[1] * u[1], p[1] * u[0] - p[0] * u[1]);
            e = [e[0].min(s), e[1].max(s), e[2].min(t), e[3].max(t)];
        }
        let area = (e[1] - e[0]) * (e[3] - e[2]);
        if best.as_ref().is_none_or(|b| area < b.0) {
            best = Some((area, u, e));
        }
    }
    let (area, u, e) = best?;
    if area < 1.0 {
        return None;
    }
    let (s, t) = ((e[0] + e[1]) / 2.0, (e[2] + e[3]) / 2.0);
    let centre = [u[0] * s - u[1] * t, u[1] * s + u[0] * t];
    let (l, w) = (e[1] - e[0], e[3] - e[2]);
    let fill = (rings.iter().map(|r| ring_area(r)).sum::<f64>() / area).min(1.0);
    Some(if w > l {
        Rect { centre, u: [-u[1], u[0]], length: w, width: l, fill }
    } else {
        Rect { centre, u, length: l, width: w, fill }
    })
}

// --- the layouts -----------------------------------------------------------------------------------------------------

struct Pen {
    w: f64,
    out: Vec<Seg>,
}

impl Pen {
    fn line(&mut self, a: P2, b: P2) {
        self.out.push((a, b, self.w));
    }

    /// Straight lines through the points; at each corner both reach half a width on, so that it is square.
    fn path(&mut self, p: &[P2], closed: bool) {
        for i in 0..p.len() - 1 {
            let (mut a, mut b) = (p[i], p[i + 1]);
            let n = (b[0] - a[0]).dhypot(b[1] - a[1]);
            if n < 1e-9 {
                continue;
            }
            let d = [(b[0] - a[0]) / n * self.w / 2.0, (b[1] - a[1]) / n * self.w / 2.0];
            if closed || i > 0 {
                a = [a[0] - d[0], a[1] - d[1]];
            }
            if closed || i + 2 < p.len() {
                b = [b[0] + d[0], b[1] + d[1]];
            }
            self.line(a, b);
        }
    }

    /// The outline of |x| <= hx, |y - cy| <= hy, its lines inside it (they belong to the area they bound).
    fn outline(&mut self, hx: f64, hy: f64, cy: f64) {
        let (x, y) = (hx - self.w / 2.0, hy - self.w / 2.0);
        self.path(&[[-x, cy - y], [x, cy - y], [x, cy + y], [-x, cy + y], [-x, cy - y]], true);
    }

    /// An arc of radius r round (cx, cy) from a0 to a1 degrees, scaled by k about the pitch's centre.
    fn arc(&mut self, c: P2, r: f64, a0: f64, a1: f64, k: P2) {
        let step = if r < 3.0 { 15.0 } else { 10.0 };
        let n = ((a1 - a0).abs() / step).ceil().max(1.0) as usize;
        let at = |i: usize| {
            let (s, co) = (a0 + (a1 - a0) * i as f64 / n as f64).to_radians().dsin_cos();
            [(c[0] + r * co) * k[0], (c[1] + r * s) * k[1]]
        };
        for i in 0..n {
            self.line(at(i), at(i + 1));
        }
    }
}

/// Outline, halfway line and centre circle; penalty and goal areas, spots and arcs from 40 m on. A pitch as large
/// as the laws ask (90 x 45 m) has the areas at their one real size, a smaller one in proportion to 105 x 68 m.
fn soccer(l: f64, w: f64) -> Vec<Seg> {
    let k = if l >= 90.0 && w >= 45.0 { 1.0 } else { (l / 105.0).min(w / 68.0) };
    let (hl, hw) = (l / 2.0, w / 2.0);
    let mut p = Pen { w: WIDE, out: Vec::new() };
    let spot = |p: &mut Pen, x: f64| p.line([x - WIDE, 0.0], [x + WIDE, 0.0]);
    p.outline(hl, hw, 0.0);
    p.line([0.0, -hw], [0.0, hw]);
    p.arc([0.0, 0.0], 9.15 * k, 0.0, 360.0, [1.0, 1.0]);
    if l >= 40.0 {
        // (the penalty arc: what of the 9.15 m round the spot lies outside the area, 5.5 m past it)
        let half = (5.5f64 / 9.15).dacos().to_degrees();
        for s in [-1.0, 1.0] {
            for (depth, across) in [(16.5, 20.16), (5.5, 9.16)] {
                let (x, y) = (s * (hl - depth * k), across * k);
                p.path(&[[s * hl, y], [x, y], [x, -y], [s * hl, -y]], false);
            }
            let x = s * (hl - 11.0 * k);
            spot(&mut p, x);
            let mid = if s > 0.0 { 180.0 } else { 0.0 };
            p.arc([x, 0.0], 9.15 * k, mid - half, mid + half, [1.0, 1.0]);
        }
    }
    p.out
}

/// Doubles courts at their real size (23.77 x 10.97 m), as many as the polygon's width holds (18.3 m each with its
/// run-off); a polygon a little shorter than a court gets it scaled into it.
fn tennis(l: f64, w: f64) -> Vec<Seg> {
    let n = if w >= 29.0 { (w / 18.3).round().max(1.0) as usize } else { 1 };
    let k = (l / 23.77).min(w / n as f64 / 10.97).min(1.0);
    let (hl, hw, sw, sv) = (23.77 / 2.0 * k, 10.97 / 2.0 * k, 8.23 / 2.0 * k, 6.40 * k);
    let mut p = Pen { w: FINE, out: Vec::new() };
    for i in 0..n {
        let cy = (i as f64 - (n as f64 - 1.0) / 2.0) * (w / n as f64);
        p.outline(hl, hw, cy);
        for s in [-1.0, 1.0] {
            p.line([-hl, cy + s * sw], [hl, cy + s * sw]);
            p.line([s * sv, cy - sw], [s * sv, cy + sw]);
        }
        p.line([-sv, cy], [sv, cy]);
    }
    p.out
}

/// 28 x 15 m scaled to the rectangle: outline, centre line and circle, the keys, free-throw and three-point arcs.
fn basketball(l: f64, w: f64) -> Vec<Seg> {
    let k = [l / 28.0, w / 15.0];
    let mut p = Pen { w: FINE, out: Vec::new() };
    p.outline(l / 2.0, w / 2.0, 0.0);
    p.line([0.0, -w / 2.0], [0.0, w / 2.0]);
    p.arc([0.0, 0.0], 1.8, 0.0, 360.0, k);
    // (the three-point arc meets its straight part 0.9 m inside the sideline)
    let half = (6.6f64 / 6.75).dasin().to_degrees();
    let straight = 6.75 * half.to_radians().dcos();
    for s in [-1.0, 1.0] {
        let (x0, x1) = (s * 14.0 * k[0], s * (14.0 - 5.8) * k[0]);
        p.path(&[[x0, 2.45 * k[1]], [x1, 2.45 * k[1]], [x1, -2.45 * k[1]], [x0, -2.45 * k[1]]], false);
        let mid = if s > 0.0 { 180.0 } else { 0.0 };
        p.arc([s * (14.0 - 5.8), 0.0], 1.8, mid - 90.0, mid + 90.0, k);
        let basket = s * (14.0 - 1.575);
        p.arc([basket, 0.0], 6.75, mid - half, mid + half, k);
        for t in [-1.0, 1.0] {
            p.line([x0, t * 6.6 * k[1]], [(basket - s * straight) * k[0], t * 6.6 * k[1]]);
        }
    }
    p.out
}

/// 18 x 9 m: the centre line and the attack lines 3 m from it. On sand 16 x 8 m, the outline alone. A polygon about that
/// size is the court; a larger one has its run-off too, and the court at its real size in its middle.
fn volleyball(l: f64, w: f64, sand: bool) -> Vec<Seg> {
    let (cl, cw) = if sand { (16.0, 8.0) } else { (18.0, 9.0) };
    let (l, w) = if l <= cl + 2.0 && w <= cw + 1.5 { (l, w) } else { (cl.min(l), cw.min(w)) };
    let mut p = Pen { w: FINE, out: Vec::new() };
    p.outline(l / 2.0, w / 2.0, 0.0);
    if !sand {
        for x in [0.0, -3.0 * l / 18.0, 3.0 * l / 18.0] {
            p.line([x, -w / 2.0], [x, w / 2.0]);
        }
    }
    p.out
}

/// The sport's lines in a rectangle, or None where its size, its proportions or its fill do not fit the sport.
fn layout(sport: u8, r: &Rect) -> Option<Vec<Seg>> {
    let (l, w) = (r.length, r.width);
    let ((l0, l1), (w0, w1), (r0, r1)) = match sport {
        SOCCER => ((20.0, 130.0), (12.0, 90.0), (1.15, 2.2)),
        // (nearly square, which way the courts lie cannot be told)
        TENNIS => ((22.0, 40.0), (10.5, 40.0), (if w >= 29.0 { 1.06 } else { 1.2 }, 4.0)),
        BASKETBALL => ((22.0, 34.0), (12.0, 20.0), (1.4, 2.2)),
        VOLLEYBALL => ((16.0, 30.0), (8.0, 19.0), (1.2, 2.4)),
        BEACH => ((14.0, 28.0), (7.0, 18.0), (1.2, 2.4)),
        _ => return None,
    };
    let q = l / w.max(0.1);
    if !(r.fill >= FILL_MIN && l >= l0 && l <= l1 && w >= w0 && w <= w1 && q >= r0 && q <= r1) {
        return None;
    }
    Some(match sport {
        SOCCER => soccer(l, w),
        TENNIS => tennis(l, w),
        BASKETBALL => basketball(l, w),
        VOLLEYBALL => volleyball(l, w, false),
        _ => volleyball(l, w, true),
    })
}

/// Metres per degree of longitude and latitude at a latitude (WGS84).
fn metres_per_degree(lat: f64) -> P2 {
    const A: f64 = 6378137.0;
    const E2: f64 = 6.694_379_990_141_316e-3;
    let (s, c) = lat.to_radians().dsin_cos();
    let q = 1.0 - E2 * s * s;
    let n = A / q.sqrt();
    [(n * c).to_radians(), (n * (1.0 - E2) / q).to_radians()]
}

/// The lines of one pitch: ([lon, lat] rows, two a line; the lines' widths; the centre [lon, lat]).
fn lay(sport: u8, rings: &[Vec<P2>]) -> Option<(Vec<P2>, Vec<f64>, P2)> {
    let o = *rings.iter().flatten().min_by(|a, b| a[0].total_cmp(&b[0]).then(a[1].total_cmp(&b[1])))?;
    if !rings.iter().flatten().all(|p| p[0].is_finite() && p[1].is_finite()) || o[1].abs() > 89.0 {
        return None;
    }
    let m = metres_per_degree(o[1]);
    let local: Vec<Vec<P2>> =
        rings.iter().map(|r| r.iter().map(|p| [(p[0] - o[0]) * m[0], (p[1] - o[1]) * m[1]]).collect()).collect();
    let r = fit(&local)?;
    let world = |p: P2| {
        let x = r.centre[0] + p[0] * r.u[0] - p[1] * r.u[1];
        let y = r.centre[1] + p[0] * r.u[1] + p[1] * r.u[0];
        [o[0] + x / m[0], o[1] + y / m[1]]
    };
    let segs = layout(sport, &r)?;
    let pts = segs.iter().flat_map(|s| [world(s.0), world(s.1)]).collect();
    Some((pts, segs.iter().map(|s| s.2).collect(), world([0.0, 0.0])))
}

/// The part of a..b inside the box (x0, y0, x1, y1), or None (Liang-Barsky).
fn clip(a: P2, b: P2, bx: [f64; 4]) -> Option<(P2, P2)> {
    let d = [b[0] - a[0], b[1] - a[1]];
    let (mut t0, mut t1) = (0.0f64, 1.0f64);
    for k in 0..2 {
        if d[k] == 0.0 {
            if a[k] < bx[k] || a[k] > bx[k + 2] {
                return None;
            }
            continue;
        }
        let (p, q) = ((bx[k] - a[k]) / d[k], (bx[k + 2] - a[k]) / d[k]);
        t0 = t0.max(p.min(q));
        t1 = t1.min(p.max(q));
    }
    if t0 >= t1 {
        return None;
    }
    let at = |t: f64| [a[0] + d[0] * t, a[1] + d[1] * t];
    Some((if t0 > 0.0 { at(t0) } else { a }, if t1 < 1.0 { at(t1) } else { b }))
}

fn inside(p: P2, ring: &[P2]) -> bool {
    let mut odd = false;
    for i in 0..ring.len() {
        let (a, b) = (ring[i], ring[(i + 1) % ring.len()]);
        if (a[1] > p[1]) != (b[1] > p[1]) && p[0] < a[0] + (p[1] - a[1]) / (b[1] - a[1]) * (b[0] - a[0]) {
            odd = !odd;
        }
    }
    odd
}

fn points(a: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P2>> {
    let a = a.as_array();
    if a.shape()[1] < 2 {
        return Err(PyValueError::new_err("pitches: points need two columns"));
    }
    Ok(a.rows().into_iter().map(|r| [r[0], r[1]]).collect())
}

/// (sport, ground) of a pitch: sport 0 none marked, 1 football, 2 tennis, 3 basketball, 4 volleyball, 5 beach
/// volleyball; ground 1 turf, 2 a hard court, 0 neither or unknown. tags: its OSM tags (JSON), surface: Overture's.
#[pyfunction]
fn pitch_tags(tags: &str, surface: &str) -> (u8, u8) {
    read_tags(tags, surface)
}

/// The lines of a pitch of this sport whose outer rings (lon, lat; several where map cells cut it) are given: ((2 n, 2)
/// lon, lat, two rows a line; (n,) widths m; the centre's (lon, lat)), or None where they do not fit it.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn pitch_lines<'py>(py: Python<'py>, sport: u8, rings: Vec<PyReadonlyArray2<'py, f64>>)
                    -> PyResult<Option<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<f64>>, (f64, f64))>> {
    let rings = rings.iter().map(points).collect::<PyResult<Vec<_>>>()?;
    let Some((pts, widths, c)) = lay(sport, &rings) else { return Ok(None) };
    let flat = PyArray1::from_vec(py, pts.concat()).reshape([pts.len(), 2])?;
    Ok(Some((flat, PyArray1::from_vec(py, widths), (c[0], c[1]))))
}

/// Whether the point lies in one of the rings (a pitch's centre in a hall, or in another pitch).
#[pyfunction]
fn pitch_within(point: (f64, f64), rings: Vec<PyReadonlyArray2<'_, f64>>) -> PyResult<bool> {
    for r in &rings {
        if inside([point.0, point.1], &points(r)?) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// The lines (xy: two rows a line, m in the tile's frame; widths) cut to the half-open tile box, as road mesh line chunks
/// like parking._line_chunk's.
#[pyfunction]
fn pitch_chunks<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, widths: PyReadonlyArray1<'py, f64>,
                     tile: (f64, f64, f64, f64)) -> PyResult<Vec<Bound<'py, PyDict>>> {
    let (p, w) = (points(&xy)?, widths.as_array());
    if p.len() != 2 * w.len() {
        return Err(PyValueError::new_err("pitch_chunks: two points a line"));
    }
    let bx = [tile.0, tile.1, tile.2 - EDGE_M, tile.3 - EDGE_M];
    let mut out = Vec::new();
    for (q, &w) in p.as_chunks::<2>().0.iter().zip(w.iter()) {
        let Some((a, b)) = clip(q[0], q[1], bx) else { continue };
        if (b[0] - a[0]).dhypot(b[1] - a[1]) < MIN_M {
            continue;
        }
        let d = PyDict::new(py);
        d.set_item("m", "line_white")?;
        d.set_item("w", w)?;
        d.set_item("tl", 6.4)?;
        d.set_item("p", 2)?;
        d.set_item("n", [a, b].map(|e| [py_round(e[0], 3), py_round(e[1], 3), 0.0]))?;
        out.push(d);
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pitch_tags, m)?)?;
    m.add_function(wrap_pyfunction!(pitch_lines, m)?)?;
    m.add_function(wrap_pyfunction!(pitch_within, m)?)?;
    m.add_function(wrap_pyfunction!(pitch_chunks, m)?)
}
