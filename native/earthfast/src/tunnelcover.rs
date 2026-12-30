//! roads.TunnelProfiles: a covered tunnel section (a low arch or a full tube) carried on along the tunnel until a ground
//! road crossing over it is covered, its carriageway and a clearance past it (GitHub #450, an underpass under the A-7 near
//! Málaga: on lidar each carriageway's embankment was its own short arch, the first 8 m long under a 13 m carriageway,
//! and its mouths and terrain holes stood in the motorway's lanes: cars fell through).

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;
use crate::dm::Dm;

/// Points of a line looked at together (hits), and m two boxes may lie apart and still be tested.
const HITS_RUN: usize = 32;
const HITS_PAD_M: f64 = 1.0;

/// (least x, least y, greatest x, greatest y) of a line.
fn bounds(l: &[[f64; 2]]) -> [f64; 4] {
    l.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                  |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])])
}

/// Arc positions along polyline a (with arc lengths sa) where it crosses polyline b, and the sine of the angle there.
fn hits(a: &[[f64; 2]], sa: &[f64], b: &[[f64; 2]]) -> Vec<(f64, f64)> {
    let mut out = Vec::new();
    // (the tunnel's line in runs: one whose box is clear of the road's has no crossing. A 24 km tunnel's 6,000 points
    // against every road round it were half a second)
    let bb = bounds(b);
    for i in (0..a.len().saturating_sub(1)).step_by(HITS_RUN).filter(|&i| {
        let ab = bounds(&a[i..=(i + HITS_RUN).min(a.len() - 1)]);
        ab[0] <= bb[2] + HITS_PAD_M && ab[2] >= bb[0] - HITS_PAD_M && ab[1] <= bb[3] + HITS_PAD_M && ab[3] >= bb[1] - HITS_PAD_M
    }).flat_map(|i| i..(i + HITS_RUN).min(a.len() - 1)) {
        let (p, r) = (a[i], [a[i + 1][0] - a[i][0], a[i + 1][1] - a[i][1]]);
        let rl = (r[0] * r[0] + r[1] * r[1]).sqrt().max(1e-12);
        for j in 0..b.len().saturating_sub(1) {
            let (q, t) = (b[j], [b[j + 1][0] - b[j][0], b[j + 1][1] - b[j][1]]);
            let den = r[0] * t[1] - r[1] * t[0];
            if den.abs() < 1e-12 {
                continue;
            }
            let u = ((q[0] - p[0]) * t[1] - (q[1] - p[1]) * t[0]) / den;
            let v = ((q[0] - p[0]) * r[1] - (q[1] - p[1]) * r[0]) / den;
            if (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v) {
                let tl = (t[0] * t[0] + t[1] * t[1]).sqrt().max(1e-12);
                let sin = (den / (rl * tl)).abs();
                out.push((sa[i] + u * (sa[i + 1] - sa[i]), sin));
            }
        }
    }
    out
}

/// Per sample of the line xy (arc lengths s) whether one of the roads (lines pts[starts[k]..starts[k + 1]], half
/// widths halves[k]) crosses over it there: 1 within (half width + clear) / max(sin of the crossing angle, min_sin) of
/// a crossing along the line (own, half the width of the line's own road: as long as it is over a part of that), and at
/// the samples either side of that, else 0. Not a road ending within end_m of the crossing (it joins the line); with across nor one crossing at less than min_sin (it runs along the line). Pure.
#[allow(clippy::too_many_arguments)]
fn street_marks(xy: &[[f64; 2]], s: &[f64], pts: &[[f64; 2]], starts: &[usize], halves: &[f64], clear: f64,
                min_sin: f64, end_m: f64, across: bool, own: f64) -> Vec<f64> {
    let n = xy.len();
    let mut out = vec![0.0; n];
    if n < 2 || s.len() != n {
        return out;
    }
    let bx = bounds(xy);
    for (k, &half) in halves.iter().enumerate() {
        let (a, b) = (starts[k], starts[k + 1].min(pts.len()));
        if b < a + 2 {
            continue;
        }
        let line = &pts[a..b];
        let lb = bounds(line);
        if lb[0] > bx[2] || lb[2] < bx[0] || lb[1] > bx[3] || lb[3] < bx[1] {
            continue;
        }
        for (at, sin) in hits(xy, s, line) {
            let q = s.partition_point(|&v| v < at).clamp(1, n - 1);
            let t = ((at - s[q - 1]) / (s[q] - s[q - 1]).max(1e-9)).clamp(0.0, 1.0);
            let c = [xy[q - 1][0] + t * (xy[q][0] - xy[q - 1][0]), xy[q - 1][1] + t * (xy[q][1] - xy[q - 1][1])];
            let near = |p: [f64; 2]| {
                let (dx, dy) = (p[0] - c[0], p[1] - c[1]);
                (dx * dx + dy * dy).sqrt() < end_m
            };
            if near(line[0]) || near(line[line.len() - 1]) || (across && sin < min_sin) {
                continue;
            }
            // (a street over any part of the lanes: at an angle it leaves the far one later)
            let far = own * (1.0 - sin * sin).max(0.0).sqrt();
            let w = (half + clear.max(far)) / sin.max(min_sin);
            let lo = s.partition_point(|&v| v < at - w).saturating_sub(1);
            let hi = s.partition_point(|&v| v <= at + w).min(n - 1);
            out[lo..=hi].fill(1.0);
        }
    }
    // (the line's own ends are its portals or its joints: they keep their heights whatever crosses there)
    out[0] = 0.0;
    out[n - 1] = 0.0;
    out
}

/// street_marks, xy (n, 2) and pts (m, 2): (n,) of 1 (a street over the line there) and 0.
#[pyfunction]
#[pyo3(signature = (xy, s, pts, starts, halves, clear, min_sin, end_m, across=false, own=0.0))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_street_marks<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    s: PyReadonlyArray1<'py, f64>,
    pts: PyReadonlyArray2<'py, f64>,
    starts: PyReadonlyArray1<'py, i64>,
    halves: PyReadonlyArray1<'py, f64>,
    clear: f64,
    min_sin: f64,
    end_m: f64,
    across: bool,
    own: f64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let rows = |a: &PyReadonlyArray2<'py, f64>| -> Vec<[f64; 2]> {
        a.as_array().rows().into_iter().map(|r| [r[0], r[1]]).collect()
    };
    let (line, p) = (rows(&xy), rows(&pts));
    let st: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    let (s, hw) = (s.as_array().to_vec(), halves.as_array().to_vec());
    if s.len() != line.len() || st.len() != hw.len() + 1 {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_street_marks: array sizes differ"));
    }
    Ok(street_marks(&line, &s, &p, &st, &hw, clear, min_sin, end_m, across, own).into_pyarray(py))
}

/// kinds (per sample of the tunnel line xy at arc lengths s: 0 open, 1 low arch, 2 full) with each covered run grown
/// to cover every ground road (lines pts[starts[k]..starts[k + 1]], half widths halves[k]) crossing the tunnel within
/// reach of the run: along the tunnel (half width + clear) / max(sin of the crossing angle, min_sin) either side of
/// the crossing. Then open gaps shorter than min_gap between covered runs take the lower kind beside them. Pure.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_cover_roads<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    s: PyReadonlyArray1<'py, f64>,
    kinds: PyReadonlyArray1<'py, i64>,
    pts: PyReadonlyArray2<'py, f64>,
    starts: PyReadonlyArray1<'py, i64>,
    halves: PyReadonlyArray1<'py, f64>,
    clear: f64,
    min_sin: f64,
    reach: f64,
    min_gap: f64,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let l = Lines::new(&xy, &s, &kinds, &pts, &starts, &halves)?;
    Ok(cover_roads_core(&l, None, 0.0, clear, min_sin, reach, min_gap, 0.0, None).into_pyarray(py))
}

/// How far along a tunnel (half width tube) a road of half width half reaches either side of where their centre lines
/// cross at an angle of sine sin (at least min_sin).
fn askew_reach(half: f64, tube: f64, sin: f64, min_sin: f64) -> f64 {
    let sin = sin.clamp(min_sin, 1.0);
    (half + tube * (1.0 - sin * sin).sqrt()) / sin
}

/// tunnel_cover_roads leaving out the roads crossing where the ground over the tunnel's floor (cover, per sample) is
/// under min_cover: a road there is at the tunnel road's own level (a street the ramp leaves at grade), not over a
/// tube; carried over it, the tube's top stood metres out of the street (I-395's ramps under Washington's streets).
/// tube: the tunnel's half width: a road crossing askew is covered over all of it, not only on its centre line (Perth's
/// Northbridge Tunnel: a 2.5 m wide piece of the street over the west entrance hung in the lanes beside the lid's end).
///
/// over: per sample the m a road crossing askew stands over the tunnel's floor beside it (tunnel_cover_askew; NaN: none):
/// the tube fits under it there too, whatever ground lies on the tunnel's own line.
#[pyfunction]
#[pyo3(signature = (xy, s, kinds, cover, min_cover, pts, starts, halves, clear, min_sin, reach, min_gap, tube=0.0, over=None))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_cover_roads_over<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    s: PyReadonlyArray1<'py, f64>,
    kinds: PyReadonlyArray1<'py, i64>,
    cover: PyReadonlyArray1<'py, f64>,
    min_cover: f64,
    pts: PyReadonlyArray2<'py, f64>,
    starts: PyReadonlyArray1<'py, i64>,
    halves: PyReadonlyArray1<'py, f64>,
    clear: f64,
    min_sin: f64,
    reach: f64,
    min_gap: f64,
    tube: f64,
    over: Option<PyReadonlyArray1<'py, f64>>,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let c: Vec<f64> = cover.as_array().to_vec();
    let o: Option<Vec<f64>> = over.map(|v| v.as_array().to_vec());
    let l = Lines::new(&xy, &s, &kinds, &pts, &starts, &halves)?;
    Ok(cover_roads_core(&l, Some(&c), min_cover, clear, min_sin, reach, min_gap, tube, o.as_deref()).into_pyarray(py))
}

/// Where tunnel_cover_roads_over leaves the tube of an askew crossing out for want of cover: (sample, x, y, along) with the point
/// of the road's middle line beside the edge of the tube there (the nearer edge, tube m from the tunnel's line; the first
/// road of equals), where the road's carriageway and clear past it reach over that edge. The caller reads the road's
/// height there: the elevation on the tunnel's line is the open cut's before a mouth, not the street's over its edge.
/// along: the road runs along the tunnel there, not across it (along_past): a low arch goes on under it.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_cover_askew<'py>(
    xy: PyReadonlyArray2<'py, f64>,
    s: PyReadonlyArray1<'py, f64>,
    kinds: PyReadonlyArray1<'py, i64>,
    cover: PyReadonlyArray1<'py, f64>,
    min_cover: f64,
    pts: PyReadonlyArray2<'py, f64>,
    starts: PyReadonlyArray1<'py, i64>,
    halves: PyReadonlyArray1<'py, f64>,
    clear: f64,
    min_sin: f64,
    reach: f64,
    tube: f64,
) -> PyResult<Vec<(usize, f64, f64, bool)>> {
    let c: Vec<f64> = cover.as_array().to_vec();
    let l = Lines::new(&xy, &s, &kinds, &pts, &starts, &halves)?;
    Ok(askew_points(&l, &c, min_cover, clear, min_sin, reach, tube))
}

/// A tunnel part's line a (arcs s, sections k) and the roads' lines p[st[r]..st[r + 1]], half widths hw[r].
struct Lines {
    a: Vec<[f64; 2]>,
    s: Vec<f64>,
    k: Vec<i64>,
    p: Vec<[f64; 2]>,
    st: Vec<usize>,
    hw: Vec<f64>,
}

impl Lines {
    fn new(xy: &PyReadonlyArray2<'_, f64>, s: &PyReadonlyArray1<'_, f64>, kinds: &PyReadonlyArray1<'_, i64>,
           pts: &PyReadonlyArray2<'_, f64>, starts: &PyReadonlyArray1<'_, i64>, halves: &PyReadonlyArray1<'_, f64>)
           -> PyResult<Lines> {
        let two = |v: &PyReadonlyArray2<'_, f64>| -> Vec<[f64; 2]> { v.as_array().outer_iter().map(|r| [r[0], r[1]]).collect() };
        let l = Lines {
            a: two(xy),
            s: s.as_array().to_vec(),
            k: kinds.as_array().to_vec(),
            p: two(pts),
            st: starts.as_array().iter().map(|&v| v.max(0) as usize).collect(),
            hw: halves.as_array().to_vec(),
        };
        if l.a.len() != l.k.len() || l.s.len() != l.k.len() || l.st.len() != l.hw.len() + 1 {
            return Err(pyo3::exceptions::PyValueError::new_err("tunnel_cover_roads: array sizes differ"));
        }
        Ok(l)
    }

    /// Road r's points (none: fewer than two).
    fn road(&self, r: usize) -> &[[f64; 2]] {
        let (b0, b1) = (self.st[r], self.st[r + 1].min(self.p.len()));
        if b1 < b0 + 2 { &[] } else { &self.p[b0..b1] }
    }
}

/// m: how far a covered section goes on under a road running along the tunnel over its mouth, at most ...
const ALONG_MAX_M: f64 = 60.0;
/// m: ... one whose carriageway reaches this far over the tube's edge ...
const ALONG_IN_M: f64 = 0.3;
/// m: ... and that has no end this near an end of the tunnel (its own road going on, a fork there)
const ALONG_END_M: f64 = 2.0;

/// The samples past the end of a covered section (run: its first and last sample; back: past its first) beside which a road runs
/// along the tunnel over its edge, not across it, outward without a gap: no crossing carries the lid on under it, and
/// its outer lane fell into the open cut (the trunk road beside a branch's mouth in a dense city). With each
/// the nearest road's point beside it.
fn along_past(l: &Lines, run: (usize, usize), back: bool, min_sin: f64, tube: f64) -> Vec<(usize, [f64; 2])> {
    let n = l.k.len();
    let mut out = Vec::new();
    if tube <= ALONG_IN_M || n < 2 {
        return out;
    }
    let ends = [l.a[0], l.a[n - 1]];
    // (a road that lies over the covered section itself and leaves it here, not one that comes up beside the tunnel: the
    // ramp next to another mouth got a roof with a 1.3 m edge)
    let over_section = |line: &[[f64; 2]]| (run.0..=run.1).any(|i| nearest(line, l.a[i]).0 < tube);
    let q = if back { run.0 } else { run.1 };
    let roads: Vec<usize> = (0..l.hw.len()).filter(|&r| {
        let line = l.road(r);
        !line.is_empty() && ![line[0], line[line.len() - 1]].iter().any(|p| {
            ends.iter().any(|e| ((p[0] - e[0]).sq() + (p[1] - e[1]).sq()).sqrt() < ALONG_END_M)
        }) && over_section(line)
    }).collect();
    let mut i = q;
    loop {
        if (back && i == 0) || (!back && i + 1 >= n) {
            break;
        }
        i = if back { i - 1 } else { i + 1 };
        if (l.s[i] - l.s[q]).abs() > ALONG_MAX_M {
            break;
        }
        let at = roads.iter().filter(|&&r| {
            alongside(&l.a, &l.s, l.s[i], l.road(r), &[0, l.road(r).len()], &[l.hw[r]], tube - ALONG_IN_M, min_sin)
        }).map(|&r| nearest(l.road(r), l.a[i])).min_by(|a, b| a.0.total_cmp(&b.0));
        let Some((_, p)) = at else { break };
        out.push((i, p));
    }
    out
}

/// m: the lanes of a tunnel beside another reach this far into that one's at least ...
const SHARE_M: f64 = 1.0;
/// ... at a level nearer to it than this (m; further: over or under it).
const SHARE_DZ_M: f64 = 3.0;

/// Per point of a tunnel's line a (x, y, floor), half its half width: does another tunnel (points p[st[r]..st[r + 1]], half
/// widths hw) lie open to the sky (open, per point) in its lanes there, at its level? A roof laid there for a street
/// along this one's mouth stood 6 m high in the lanes of that one. Not one whose line ends there: its own road going
/// on, or a fork. A height not known (NaN) counts as its level. Pure.
fn open_in_lanes(a: &[[f64; 3]], half: f64, p: &[[f64; 3]], st: &[usize], hw: &[f64], open: &[bool]) -> Vec<bool> {
    a.iter().map(|e| hw.iter().enumerate().any(|(r, &w)| {
        let (b0, b1) = (st[r].min(p.len()), st[r + 1].min(p.len()));
        let mut best = (half + w - SHARE_M, false);
        for k in b0..b1.saturating_sub(1) {
            let (u, v) = (p[k], p[k + 1]);
            let (ex, ey) = (v[0] - u[0], v[1] - u[1]);
            let l2 = ex * ex + ey * ey;
            if l2 < 1e-12 {
                continue;
            }
            let t = ((e[0] - u[0]) * ex + (e[1] - u[1]) * ey) / l2;
            let end = (t <= 0.0 && k == b0) || (t >= 1.0 && k + 2 == b1);
            let t = t.clamp(0.0, 1.0);
            let d = ((e[0] - u[0] - t * ex).sq() + (e[1] - u[1] - t * ey).sq()).sqrt();
            if d < best.0 {
                best = (d, !end && open[k] && open[k + 1] && !((u[2] + t * (v[2] - u[2]) - e[2]).abs() >= SHARE_DZ_M));
            }
        }
        best.1
    })).collect()
}

/// open_in_lanes: xy (n, 3), pts (m, 3), starts (k + 1), halves (k), open (m): (n,) bool.
#[pyfunction]
pub fn tunnel_open_in_lanes<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, half: f64, pts: PyReadonlyArray2<'py, f64>,
                                 starts: PyReadonlyArray1<'py, i64>, halves: PyReadonlyArray1<'py, f64>,
                                 open: PyReadonlyArray1<'py, bool>) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (hw, op) = (halves.as_array().to_vec(), open.as_array().to_vec());
    let st: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    let (x, q) = (xy.as_array(), pts.as_array());
    if x.ncols() != 3 || q.ncols() != 3 || op.len() != q.nrows() || st.len() != hw.len() + 1 {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_open_in_lanes: array sizes differ"));
    }
    let rows = |a: &numpy::ndarray::ArrayView2<'_, f64>| -> Vec<[f64; 3]> { a.outer_iter().map(|r| [r[0], r[1], r[2]]).collect() };
    Ok(open_in_lanes(&rows(&x), half, &rows(&q), &st, &hw, &op).into_pyarray(py))
}

/// (distance, point) of the polyline's point nearest to e.
fn nearest(line: &[[f64; 2]], e: [f64; 2]) -> (f64, [f64; 2]) {
    let mut best = (f64::INFINITY, e);
    for w in line.windows(2) {
        let (ex, ey) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
        let t = (((e[0] - w[0][0]) * ex + (e[1] - w[0][1]) * ey) / (ex * ex + ey * ey).max(1e-12)).clamp(0.0, 1.0);
        let at = [w[0][0] + t * ex, w[0][1] + t * ey];
        let d = ((e[0] - at[0]).sq() + (e[1] - at[1]).sq()).sqrt();
        if d < best.0 {
            best = (d, at);
        }
    }
    best
}

/// A covered run of samples: its kind, how far (m along) the roads over it reach on its own line, and over the whole tube.
struct Run {
    kind: i64,
    lo: f64,
    hi: f64,
    lo_all: f64,
    hi_all: f64,
}

/// (rounded outward to the samples: the mouth at or past the road, never short of it)
fn within(s: &[f64], q: usize, lo: f64, hi: f64) -> bool {
    let n = s.len();
    (s[q] >= lo || (q + 1 < n && s[q + 1] > lo)) && (s[q] <= hi || (q > 0 && s[q - 1] < hi))
}

/// The covered runs with the reach of the roads over them, and those roads' numbers.
fn runs_over(l: &Lines, cover: Option<&[f64]>, min_cover: f64, clear: f64, min_sin: f64, reach: f64, tube: f64)
             -> (Vec<Run>, Vec<usize>) {
    let (s, k, n) = (&l.s, &l.k, l.k.len());
    // covered runs (inclusive sample ranges) and their kinds
    let mut runs: Vec<(usize, usize, i64)> = Vec::new();
    let mut i = 0;
    while i < n {
        if k[i] == 0 {
            i += 1;
            continue;
        }
        let mut j = i;
        while j + 1 < n && k[j + 1] != 0 {
            j += 1;
        }
        let kind = (i..=j).map(|q| k[q]).min().unwrap_or(1);
        runs.push((i, j, kind));
        i = j + 1;
    }
    let mut crossings = Vec::new();
    let mut roads: Vec<usize> = Vec::new();
    for r in 0..l.hw.len() {
        let line = l.road(r);
        if line.is_empty() {
            continue;
        }
        for (sc, sin) in hits(&l.a, s, line) {
            if let Some(c) = cover {
                if c.len() == n {
                    let q = s.partition_point(|&v| v < sc).min(n - 1);
                    let cv = if q == 0 {
                        c[0]
                    } else {
                        let t = (sc - s[q - 1]) / (s[q] - s[q - 1]).max(1e-9);
                        c[q - 1] + t * (c[q] - c[q - 1])
                    };
                    if cv.is_finite() && cv < min_cover {
                        continue;
                    }
                }
            }
            crossings.push((sc, askew_reach(l.hw[r] + clear, 0.0, sin, min_sin), askew_reach(l.hw[r] + clear, tube, sin, min_sin)));
            if roads.last() != Some(&r) {
                roads.push(r);
            }
        }
    }
    let out = runs.iter().map(|&(i0, i1, kind)| {
        let mut v = Run { kind, lo: s[i0], hi: s[i1], lo_all: s[i0], hi_all: s[i1] };
        for &(sc, ext, all) in &crossings {
            if sc >= s[i0] - reach && sc <= s[i1] + reach {
                v.lo = v.lo.min(sc - ext);
                v.hi = v.hi.max(sc + ext);
                v.lo_all = v.lo_all.min(sc - all);
                v.hi_all = v.hi_all.max(sc + all);
            }
        }
        v
    }).collect();
    (out, roads)
}

/// The covered sections of k: (first, last) sample.
fn covered_runs(k: &[i64]) -> Vec<(usize, usize)> {
    let mut out: Vec<(usize, usize)> = Vec::new();
    for (q, _) in k.iter().enumerate().filter(|v| *v.1 != 0) {
        match out.last_mut() {
            Some(r) if r.1 + 1 == q => r.1 = q,
            _ => out.push((q, q)),
        }
    }
    out
}

/// tunnel_cover_askew, plain.
fn askew_points(l: &Lines, cover: &[f64], min_cover: f64, clear: f64, min_sin: f64, reach: f64, tube: f64) -> Vec<(usize, f64, f64, bool)> {
    let n = l.k.len();
    if n < 2 || !(tube > 0.0) {
        return Vec::new();
    }
    let (runs, roads) = runs_over(l, Some(cover), min_cover, clear, min_sin, reach, tube);
    let mut out = Vec::new();
    for q in 0..n {
        if l.k[q] != 0 || cover.get(q).is_none_or(|&v| v >= min_cover)
            || !runs.iter().any(|r| within(&l.s, q, r.lo_all, r.hi_all) && !within(&l.s, q, r.lo, r.hi)) {
            continue;
        }
        let (u, v) = (l.a[q.max(1) - 1], l.a[(q + 1).min(n - 1)]);
        let (dx, dy) = (v[0] - u[0], v[1] - u[1]);
        let len = (dx * dx + dy * dy).sqrt();
        if !(len > 1e-9) {
            continue;
        }
        let mut best: Option<(f64, [f64; 2])> = None;
        for side in [tube, -tube] {
            let e = [l.a[q][0] - side * dy / len, l.a[q][1] + side * dx / len];
            for &r in &roads {
                for w in l.road(r).windows(2) {
                    let (ex, ey) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
                    let t = (((e[0] - w[0][0]) * ex + (e[1] - w[0][1]) * ey) / (ex * ex + ey * ey).max(1e-12)).clamp(0.0, 1.0);
                    let at = [w[0][0] + t * ex, w[0][1] + t * ey];
                    let d = ((e[0] - at[0]) * (e[0] - at[0]) + (e[1] - at[1]) * (e[1] - at[1])).sqrt() - l.hw[r] - clear;
                    if d < 0.0 && best.is_none_or(|b| d < b.0) {
                        best = Some((d, at));
                    }
                }
            }
        }
        if let Some((_, at)) = best {
            out.push((q, at[0], at[1], false));
        }
    }
    // (and under a road running along the tunnel over its edge past a covered section's end: along_past)
    let covered = cover_roads_core(l, Some(cover), min_cover, clear, min_sin, reach, 0.0, tube, None);
    for run in covered_runs(&covered) {
        for (q, at) in along_past(l, run, true, min_sin, tube).into_iter().chain(along_past(l, run, false, min_sin, tube)) {
            if covered[q] == 0 && !out.iter().any(|v: &(usize, f64, f64, bool)| v.0 == q) {
                out.push((q, at[0], at[1], true));
            }
        }
    }
    out
}

#[allow(clippy::too_many_arguments)]
fn cover_roads_core(l: &Lines, cover: Option<&[f64]>, min_cover: f64, clear: f64, min_sin: f64, reach: f64, min_gap: f64,
                    tube: f64, over: Option<&[f64]>) -> Vec<i64> {
    let (s, n) = (&l.s, l.k.len());
    let mut k = l.k.clone();
    let (runs, _) = runs_over(l, cover, min_cover, clear, min_sin, reach, tube);
    // (for the edge of an askew road over the tube's own edge only where the tube fits under it: at Porte Maillot
    // (Paris) it covered the ramp down to its very end, a 0.4 m step into the street. Under the ground on the tunnel's
    // line, or under that road itself beside it: before the Harbor Tunnel's lid the elevation has I-895's open cut, the
    // lid ended there, and the street that crosses it at 25 degrees fell 7 m into the cut with its outer lane)
    let fits = |q: usize| cover.is_none_or(|c| c.get(q).is_none_or(|&v| v >= min_cover))
        || over.is_some_and(|o| o.get(q).is_some_and(|&v| v >= min_cover));
    for r in &runs {
        for q in 0..n {
            if k[q] == 0 && (within(s, q, r.lo, r.hi) || (within(s, q, r.lo_all, r.hi_all) && fits(q))) {
                k[q] = r.kind;
            }
        }
    }
    // (on under a road running along the tunnel over its edge, as far as the tube fits under it without a gap)
    if let Some(o) = over {
        let low = |q: usize| o.get(q).is_some_and(|v| v.is_finite());
        for run in covered_runs(&k) {
            for (at, back) in [(run.0, true), (run.1, false)] {
                for (q, _) in along_past(l, run, back, min_sin, tube) {
                    if k[q] != 0 || !low(q) {
                        break;
                    }
                    k[q] = k[at];
                }
            }
        }
    }
    // short open gaps between covered runs closed
    let mut q = 0;
    while q < n {
        if k[q] != 0 {
            q += 1;
            continue;
        }
        let mut e = q;
        while e + 1 < n && k[e + 1] == 0 {
            e += 1;
        }
        if q > 0 && e + 1 < n && s[e + 1] - s[q - 1] < min_gap {
            let kind = k[q - 1].min(k[e + 1]);
            for v in q..=e {
                k[v] = kind;
            }
        }
        q = e + 1;
    }
    k
}

/// roads.level_ranges: a road's tunnel ranges (lo, hi m along its line a, arc lengths s) grown at their portals over
/// the ground roads crossing the road there (lines p[st[k]..st[k + 1]], half widths hw[k]; a crossing within prm[4] m
/// of the other line's end is a junction, left out): a crossing whose carriageway and prm[0] m past it (along the
/// road: / max(sin, prm[1])) reaches over a portal, within prm[2] m outside it, moves that portal past it, prm[3] m at
/// most, never past the line's ends. OSM often ends an underpass's tunnel inside the carriageway over it: the
/// portal's approach cut ran through the A-7's lanes near Malaga, a 2.7 m dip (GitHub #450). tube: the road's own half width
/// (askew_reach). on: each range's ends that are no portal, for the road goes on in another tunnel there: they stay,
/// whatever runs over them. Pure (levelrules.rs).
#[allow(clippy::too_many_arguments)]
pub(crate) fn tunnel_reach_core(a: &[[f64; 2]], s: &[f64], ranges: &[[f64; 2]], p: &[[f64; 2]], st: &[usize],
                                hw: &[f64], prm: &[f64], tube: f64, on: &[[bool; 2]]) -> Vec<[f64; 2]> {
    let (clear, min_sin, reach, grow, end_m) = (prm[0], prm[1], prm[2], prm[3], prm[4]);
    let (shrink, min_len) = (prm[5], prm[6]);
    let total = s.last().copied().unwrap_or(0.0);
    let mut crossings = Vec::new();         // (arc on the road, half reach along it)
    for r in 0..hw.len() {
        let (b0, b1) = (st[r], st[r + 1].min(p.len()));
        if b1 < b0 + 2 {
            continue;
        }
        let (e0, e1) = (p[b0], p[b1 - 1]);
        for (sc, sin) in hits(&a, &s, &p[b0..b1]) {
            // (the crossing point, to tell a junction: the other line ends there)
            let at = point_at(&a, &s, sc);
            let d = |e: [f64; 2]| ((e[0] - at[0]).sq() + (e[1] - at[1]).sq()).sqrt();
            if d(e0) < end_m || d(e1) < end_m {
                continue;
            }
            crossings.push((sc, askew_reach(hw[r] + clear, tube, sin, min_sin)));
        }
    }
    let mut out = vec![[0.0f64; 2]; ranges.len()];
    for r in 0..ranges.len() {
        let (lo0, hi0) = (ranges[r][0], ranges[r][1]);
        let (mut lo, mut hi) = (lo0, hi0);
        for &(sc, ext) in &crossings {
            if sc >= lo0 - reach && sc - ext < lo0 {
                lo = lo.min(sc - ext);
            }
            if sc <= hi0 + reach && sc + ext > hi0 {
                hi = hi.max(sc + ext);
            }
        }
        let (mut lo, mut hi) = (lo.max(lo0 - grow).max(0.0), hi.min(hi0 + grow).min(total));
        // a portal inside the carriageway of a road running along the tunnel (not across it: the map's ground stretch
        // of a service tunnel laid in a motorway's lanes, its portal there; the Gotthard road tunnel's service gallery
        // at Goeschenen stood as an arch and a mound in the A2's lanes): moved into the tunnel until clear, at most
        // shrink m; less than min_len of tunnel left: none (lo = hi)
        let (lo_start, hi_start) = (lo, hi);
        let on = on.get(r).copied().unwrap_or([false; 2]);
        let trim = |on: [bool; 2]| -> [f64; 2] {
            let (mut lo, mut hi) = (lo_start, hi_start);
            while !on[0] && lo < hi - min_len && lo - lo_start < shrink && alongside(a, s, lo, p, st, hw, clear, min_sin) {
                lo += 1.0;
            }
            while !on[1] && hi > lo + min_len && hi_start - hi < shrink && alongside(a, s, hi, p, st, hw, clear, min_sin) {
                hi -= 1.0;
            }
            let none = hi - lo <= min_len
                && !(on[0] && on[1])
                && (!on[0] && alongside(a, s, lo, p, st, hw, clear, min_sin)
                    || !on[1] && alongside(a, s, hi, p, st, hw, clear, min_sin));
            [lo, if none { lo } else { hi }]
        };
        [lo, hi] = trim(on);
        // (a short piece with one portal, none without the tunnel it joins: none as well. It climbs from that tunnel's floor
        // to the ground in its few metres: with 41 m of one the whole network under a fjord had no solution)
        if on[0] != on[1] {
            let own = trim([false; 2]);
            if own[1] <= own[0] {
                hi = lo;
            }
        }
        out[r] = [lo, hi];
    }
    out
}

/// Does the point at arc t of polyline a lie inside the carriageway (half width + clear) of one of the lines p (starts
/// st, half widths hw) running along a there (the sine of the angle under min_sin)?
#[allow(clippy::too_many_arguments)]
fn alongside(a: &[[f64; 2]], s: &[f64], t: f64, p: &[[f64; 2]], st: &[usize], hw: &[f64], clear: f64, min_sin: f64) -> bool {
    let at = point_at(a, s, t);
    let (t0, t1) = (point_at(a, s, (t - 1.0).max(0.0)), point_at(a, s, t + 1.0));
    let (dx, dy) = (t1[0] - t0[0], t1[1] - t0[1]);
    let dl = (dx * dx + dy * dy).sqrt();
    if dl < 1e-9 {
        return false;
    }
    let (ux, uy) = (dx / dl, dy / dl);
    for r in 0..hw.len() {
        let (b0, b1) = (st[r], st[r + 1].min(p.len()));
        for j in b0..b1.saturating_sub(1) {
            let (q, w) = (p[j], p[j + 1]);
            let (ex, ey) = (w[0] - q[0], w[1] - q[1]);
            let el2 = ex * ex + ey * ey;
            if el2 < 1e-12 {
                continue;
            }
            let u = (((at[0] - q[0]) * ex + (at[1] - q[1]) * ey) / el2).clamp(0.0, 1.0);
            let d = ((q[0] + u * ex - at[0]).sq() + (q[1] + u * ey - at[1]).sq()).sqrt();
            if d < hw[r] + clear && (ux * ey - uy * ex).abs() / el2.sqrt() < min_sin {
                return true;
            }
        }
    }
    false
}

/// The point at arc length t along polyline a (arc lengths s).
fn point_at(a: &[[f64; 2]], s: &[f64], t: f64) -> [f64; 2] {
    for i in 0..a.len().saturating_sub(1) {
        if t <= s[i + 1] || i + 2 == a.len() {
            let f = ((t - s[i]) / (s[i + 1] - s[i]).max(1e-12)).clamp(0.0, 1.0);
            return [a[i][0] + f * (a[i + 1][0] - a[i][0]), a[i][1] + f * (a[i + 1][1] - a[i][1])];
        }
    }
    a.first().copied().unwrap_or([0.0, 0.0])
}

#[cfg(test)]
mod street_tests {
    use super::street_marks;

    #[test]
    fn a_street_over_the_line_marks_its_width_and_one_joining_it_does_not() {
        let xy: Vec<[f64; 2]> = (0..=25).map(|i| [i as f64 * 4.0, 0.0]).collect();
        let s: Vec<f64> = xy.iter().map(|p| p[0]).collect();
        // a street square across at 50 m (5 m half width), one ending on the line at 80 m, one that never reaches it
        let pts = [[50.0, -30.0], [50.0, 30.0], [80.0, 40.0], [80.0, -0.5], [20.0, 5.0], [20.0, 30.0]];
        let m = street_marks(&xy, &s, &pts, &[0, 2, 4, 6], &[5.0, 5.0, 5.0], 2.0, 0.35, 2.0, false, 0.0);
        for (at, v) in s.iter().zip(&m) {
            assert_eq!(*v > 0.5, (40.0..=60.0).contains(at), "{at}: {v}");
        }
    }

    #[test]
    fn a_street_at_an_angle_is_over_the_lines_road_for_longer() {
        let xy: Vec<[f64; 2]> = (0..=100).map(|i| [i as f64, 0.0]).collect();
        let s: Vec<f64> = xy.iter().map(|p| p[0]).collect();
        let pts = [[10.0, -40.0], [90.0, 40.0]];     // (45 degrees, over the line at 50 m)
        let to = |own| street_marks(&xy, &s, &pts, &[0, 2], &[5.0], 1.0, 0.4, 2.0, true, own).iter().rposition(|v| *v > 0.5);
        // ((5 + 1) times the root of 2; then to where its far edge leaves the lanes: 5 times that and the 6.5 m)
        assert_eq!((to(0.0), to(6.5)), (Some(59), Some(64)));
    }

    #[test]
    fn a_road_crossing_at_a_shallow_angle_is_no_street_across() {
        let xy: Vec<[f64; 2]> = (0..=25).map(|i| [i as f64 * 4.0, 0.0]).collect();
        let s: Vec<f64> = xy.iter().map(|p| p[0]).collect();
        let pts = [[20.0, -6.0], [80.0, 6.0]];     // (11 degrees)
        let m = |across| street_marks(&xy, &s, &pts, &[0, 2], &[5.0], 2.0, 0.4, 2.0, across, 0.0).iter().any(|v| *v > 0.5);
        assert!(m(false) && !m(true));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hits_by_runs_are_the_plain_ones() {
        // (a long crooked line, roads over it here and there: the same crossings in the same order)
        let a: Vec<[f64; 2]> = (0..300).map(|k| [4.0 * k as f64, 3.0 * ((k * 7) % 5) as f64]).collect();
        let sa: Vec<f64> = (0..300).map(|k| 5.0 * k as f64).collect();
        for n in [2usize, 32, 33, 34, 300] {
            for r in 0..60 {
                let x = (r * 53 % 1300) as f64 - 40.0;
                let b = [[x, -20.0], [x + 30.0, 4.0], [x - 9.0, 9.0], [x + 60.0, 40.0]];
                let plain: Vec<(f64, f64)> = (0..n - 1).flat_map(|i| {
                    hits(&a[i..i + 2], &sa[i..i + 2], &b)
                }).collect();
                assert_eq!(hits(&a[..n], &sa[..n], &b), plain);
            }
        }
    }
}

#[cfg(test)]
mod open_beside_tests {
    use super::open_in_lanes;

    #[test]
    fn another_tunnel_open_in_the_lanes_is_told_from_one_covered_or_clear_or_at_another_level() {
        let line = |y: f64, z: f64, a: i32, b: i32| -> Vec<[f64; 3]> { (a..=b).map(|i| [i as f64 * 5.0, y, z]).collect() };
        let own = line(0.0, 0.0, 0, 10);
        let see = |p: Vec<[f64; 3]>, open: Vec<bool>| open_in_lanes(&own, 8.0, &p, &[0, p.len()], &[7.0], &open);
        let half_open: Vec<bool> = (0..=14).map(|i| i <= 6).collect();         // (open up to x = 20)
        let got = see(line(10.0, 0.5, -2, 12), half_open.clone());
        assert_eq!(got, (0..=10).map(|i| i <= 4).collect::<Vec<_>>());
        assert!(!see(line(14.5, 0.5, -2, 12), vec![true; 15]).contains(&true));      // (clear of the lanes)
        assert!(!see(line(10.0, 6.0, -2, 12), vec![true; 15]).contains(&true));      // (a street's height over it)
        assert!(see(line(10.0, f64::NAN, -2, 12), vec![true; 15]).iter().all(|&v| v));       // (its height not known)
        assert!(!see(line(0.0, 0.0, 10, 14), vec![true; 5]).contains(&true));        // (its own road going on)
    }
}
