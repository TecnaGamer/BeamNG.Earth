//! Bridges in the elevation data (grading.DECK_GROUND_*). A surface model (Copernicus GLO-30, outside the lidar areas)
//! holds bridge decks, their pylons and cables as ground, and some lidar models fill a removed deck's gap at about its
//! height: under the Pont de Normandie's south approach the tiles hold a 60-150 m ridge exactly under the deck over
//! ~8 m of marsh (GitHub #1098), and the terrain copied it as a sheer wall under the deck. A deck spans OVER low
//! ground, so the real ground under one is never a ridge along it reaching toward it: where the elevation under a
//! mapped deck stands well above the ground on both sides of it, the ground under it is the line across between the
//! two sides.
//!
//! Per deck (a polyline and its half width), stations every `step` m along it, each with:
//!  - the elevation at the centre line;
//!  - a profile out to each side at `offs` m past the deck's edge; samples inside another deck's footprint (`mask`:
//!    a twin carriageway's deck, a ramp over it) are left out. Each side's ground is the profile's foot: the first
//!    sample past which it falls no more steeply than `slope` (the ridge's smeared flanks are part of the ridge);
//!  - the trigger: the centre's height over the higher of two side samples at `fix` m past the edge, along the
//!    normal and along lines turned `dirs` from it; the least of them. A road or railway embankment crossing under the
//!    deck lies along one of those lines, both its samples on it: no rise over it. A deck along a slope or a cutting's
//!    edge has its higher side at least as high as its centre: no rise either. Lines whose samples would lie past the
//!    deck's ends (on its approaches) are not used.
//!  The rise is median-filtered over three stations; its weight goes from 0 at `t0` m to 1 at `t1` m.
//! Apply: at a point within a corrected deck's corridor (from foot to foot, `blend` m of fade past the feet and `end`
//! m past the deck's ends), the ground is lowered toward the line between the feet (never raised), by that weight;
//! of several decks, the deepest lowering (order independent).
use crate::dm::Dm;

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// A deck's centre line, its arcs and half width.
pub struct Line {
    pub p: Vec<[f64; 2]>,
    pub arc: Vec<f64>,
    pub half: f64,
    boxes: Vec<[f64; 4]>,   // per BLOCK segments, their box (project, Mask::holds)
    whole: [f64; 4],        // the line's box
}

/// Segments per box of a line (Line::project).
const BLOCK: usize = 12;

impl Line {
    pub fn new(p: Vec<[f64; 2]>, half: f64) -> Line {
        let mut arc = Vec::with_capacity(p.len());
        let mut acc = 0.0;
        for i in 0..p.len() {
            if i > 0 {
                acc += ((p[i][0] - p[i - 1][0]).sq() + (p[i][1] - p[i - 1][1]).sq()).sqrt();
            }
            arc.push(acc);
        }
        let ns = p.len().saturating_sub(1);
        let boxes = (0..ns).step_by(BLOCK).map(|a| box_of(p[a..=(a + BLOCK).min(ns)].iter().copied())).collect();
        let whole = box_of(p.iter().copied());
        Line { p, arc, half, boxes, whole }
    }

    pub fn length(&self) -> f64 {
        *self.arc.last().unwrap_or(&0.0)
    }

    /// (point, unit tangent) at arc s (clamped to the line); a vertex's tangent the mean of its two segments'.
    pub fn at(&self, s: f64) -> ([f64; 2], [f64; 2]) {
        let n = self.p.len();
        let s = s.max(0.0).min(self.length());
        let mut j = 0;
        while j + 2 < n && self.arc[j + 1] <= s {
            j += 1;
        }
        // (a zero-length segment: the next one with a length)
        while j + 2 < n && self.arc[j + 1] - self.arc[j] < 1e-9 {
            j += 1;
        }
        let (a, b) = (self.p[j], self.p[j + 1]);
        let len = self.arc[j + 1] - self.arc[j];
        let t = if len > 1e-9 { ((s - self.arc[j]) / len).max(0.0).min(1.0) } else { 0.0 };
        let c = [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
        let mut u = unit([b[0] - a[0], b[1] - a[1]]);
        // (at an inner vertex: the mean of the segments either side)
        if t >= 1.0 - 1e-9 && j + 2 < n {
            let w = unit([self.p[j + 2][0] - b[0], self.p[j + 2][1] - b[1]]);
            u = unit([u[0] + w[0], u[1] + w[1]]);
        } else if t <= 1e-9 && j > 0 {
            let w = unit([a[0] - self.p[j - 1][0], a[1] - self.p[j - 1][1]]);
            u = unit([u[0] + w[0], u[1] + w[1]]);
        }
        (c, u)
    }

    /// (arc s, signed distance d: + left) of point q against the nearest segment; past the ends along the end
    /// segments' lines (s < 0, s > length).
    ///
    /// A long line's blocks of segments whose box is further off than some segment already measured are passed over (a
    /// viaduct's 600 segments were all measured at every point under it); the
    /// rest are measured in their order, so the first of equally near segments is still the one taken.
    pub fn project(&self, q: [f64; 2]) -> (f64, f64, f64) {
        let ns = self.p.len() - 1;
        let mut got = (f64::INFINITY, 0.0, 0.0);
        if ns <= 2 * BLOCK {
            self.nearest(q, 0, ns, &mut got);
        } else {
            let gap = |b: &[f64; 4]| {
                let (x, y) = ((b[0] - q[0]).max(q[0] - b[2]).max(0.0), (b[1] - q[1]).max(q[1] - b[3]).max(0.0));
                x * x + y * y
            };
            let (mut k0, mut g0) = (0, f64::INFINITY);
            for (k, b) in self.boxes.iter().enumerate() {
                let g = gap(b);
                if g < g0 {
                    (k0, g0) = (k, g);
                }
            }
            let mut first = got;
            self.nearest(q, k0 * BLOCK, ((k0 + 1) * BLOCK).min(ns), &mut first);
            let lim = first.0 * (1.0 + 1e-6) + 1e-6;    // (past any rounding of the two squares)
            for (k, b) in self.boxes.iter().enumerate() {
                if !(gap(b) > lim) {
                    self.nearest(q, k * BLOCK, ((k + 1) * BLOCK).min(ns), &mut got);
                }
            }
        }
        (got.1, got.2, got.0.sqrt())
    }

    /// project's measuring of segments from..to: got (distance squared, arc, signed distance) replaced by each nearer one.
    fn nearest(&self, q: [f64; 2], from: usize, to: usize, got: &mut (f64, f64, f64)) {
        let n = self.p.len();
        let (mut best, mut bs, mut bd) = *got;
        for j in from..to {
            let (a, b) = (self.p[j], self.p[j + 1]);
            let (vx, vy) = (b[0] - a[0], b[1] - a[1]);
            let l2 = vx * vx + vy * vy;
            if l2 < 1e-18 {
                continue;
            }
            let (wx, wy) = (q[0] - a[0], q[1] - a[1]);
            let tr = (wx * vx + wy * vy) / l2;
            let t = tr.max(0.0).min(1.0);
            let (cx, cy) = (a[0] + t * vx - q[0], a[1] + t * vy - q[1]);
            let dist2 = cx * cx + cy * cy;
            if dist2 < best {
                best = dist2;
                let l = l2.sqrt();
                let tt = if (j == 0 && tr < 0.0) || (j == n - 2 && tr > 1.0) { tr } else { t };
                bs = self.arc[j] + tt * l;
                bd = (vx * wy - vy * wx) / l;
            }
        }
        *got = (best, bs, bd);
    }

    fn bbox(&self) -> [f64; 4] {
        self.whole
    }
}

fn unit(v: [f64; 2]) -> [f64; 2] {
    let l = (v[0] * v[0] + v[1] * v[1]).sqrt();
    if l > 1e-12 { [v[0] / l, v[1] / l] } else { [1.0, 0.0] }
}

/// The probe settings (grading.DECK_GROUND_*).
pub struct Probe {
    pub step: f64,
    pub offs: Vec<f64>,     // m past the deck's edge, increasing
    pub fix: Vec<f64>,      // m past the edge: the trigger's samples (each side the first not inside another deck)
    pub dirs: Vec<f64>,     // radians from the normal (0 first)
    pub reach: f64,         // m from the centre line no sample goes past (the callers' cell reach)
}

impl Probe {
    /// Arcs of a line's stations (none on a line shorter than 1 cm).
    pub fn stations(&self, line: &Line) -> Vec<f64> {
        let l = line.length();
        if !(l > 0.01) || line.p.len() < 2 {
            return vec![];
        }
        let n = ((l / self.step).ceil() as usize).max(1) + 1;
        (0..n).map(|i| l * i as f64 / (n - 1) as f64).collect()
    }

    pub fn per_station(&self) -> usize {
        1 + 2 * self.offs.len() + 2 * self.dirs.len() * self.fix.len()
    }

    /// The sample points of one station, in order: centre; left offsets; right offsets; per direction its left and
    /// right point at each `fix`. (Offsets past `reach` are still listed: the fit leaves them out.)
    pub fn points(&self, line: &Line, s: f64, out: &mut Vec<[f64; 2]>) {
        let (c, t) = line.at(s);
        let nrm = [-t[1], t[0]];
        out.push(c);
        for sgn in [1.0, -1.0] {
            for &o in &self.offs {
                let r = sgn * (line.half + o);
                out.push([c[0] + r * nrm[0], c[1] + r * nrm[1]]);
            }
        }
        for &phi in &self.dirs {
            let (cs, sn) = (phi.dcos(), phi.dsin());
            let u = [cs * nrm[0] + sn * t[0], cs * nrm[1] + sn * t[1]];
            for &f in &self.fix {
                let r = (line.half + f) / cs.max(0.05);
                out.push([c[0] + r * u[0], c[1] + r * u[1]]);
                out.push([c[0] - r * u[0], c[1] - r * u[1]]);
            }
        }
    }
}

/// One deck's correction: per station its arc, the ground left and right (m), the feet's distances from the centre
/// line left and right (m) and its weight (0..1).
#[derive(Clone, Debug, Default)]
pub struct Patch {
    pub s: Vec<f64>,
    pub zl: Vec<f64>,
    pub zr: Vec<f64>,
    pub ol: Vec<f64>,
    pub or: Vec<f64>,
    pub w: Vec<f64>,
}

/// The fit settings.
pub struct Fit {
    pub slope: f64,
    pub t0: f64,
    pub t1: f64,
    pub mask_m: f64,
}

/// Another deck a sample may lie in: its line, how near counts (its half width and the margin) and its box out to that.
struct Mask<'a> {
    line: &'a Line,
    lim: f64,
    b: [f64; 4],
}

impl<'a> Mask<'a> {
    fn new(line: &'a Line, margin: f64) -> Mask<'a> {
        let (lim, b) = (line.half + margin, line.bbox());
        Mask { line, lim, b: [b[0] - lim, b[1] - lim, b[2] + lim, b[3] + lim] }
    }

    /// Whether q lies nearer than lim to one of the line's segments: Line::project's distance, without the segments
    /// whose box is further off than that (SLACK: past any rounding of the distance), whole blocks of them at a time.
    fn holds(&self, q: [f64; 2]) -> bool {
        const SLACK: f64 = 1e-3;
        let r = self.lim + SLACK;
        let ns = self.line.p.len().saturating_sub(1);
        let near = |k: usize| {
            let b = &self.line.boxes[k];
            !(q[0] < b[0] - r || q[0] > b[2] + r || q[1] < b[1] - r || q[1] > b[3] + r)
        };
        let blocks = (0..self.line.boxes.len()).filter(|&k| near(k));
        blocks.flat_map(|k| k * BLOCK..((k + 1) * BLOCK).min(ns)).any(|j| {
            let (a, b) = (self.line.p[j], self.line.p[j + 1]);
            if q[0] < a[0].min(b[0]) - r || q[0] > a[0].max(b[0]) + r || q[1] < a[1].min(b[1]) - r
                || q[1] > a[1].max(b[1]) + r {
                return false;
            }
            let (vx, vy) = (b[0] - a[0], b[1] - a[1]);
            let l2 = vx * vx + vy * vy;
            if l2 < 1e-18 {
                return false;
            }
            let t = (((q[0] - a[0]) * vx + (q[1] - a[1]) * vy) / l2).max(0.0).min(1.0);
            let (cx, cy) = (a[0] + t * vx - q[0], a[1] + t * vy - q[1]);
            (cx * cx + cy * cy).sqrt() < self.lim
        })
    }
}

/// The least and greatest coordinates of points (e, n): [min e, min n, max e, max n]; a NaN counts for nothing.
fn box_of(pts: impl Iterator<Item = [f64; 2]>) -> [f64; 4] {
    pts.fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
             |b, q| [b[0].min(q[0]), b[1].min(q[1]), b[2].max(q[0]), b[3].max(q[1])])
}

fn boxes_meet(a: &[f64; 4], b: &[f64; 4]) -> bool {
    !(a[2] < b[0] || a[0] > b[2] || a[3] < b[1] || a[1] > b[3])
}

/// Whether q lies inside one of the masks. (The boxes are made once per deck fitted, not at every sample.)
fn masked(q: [f64; 2], masks: &[&Mask]) -> bool {
    masks.iter().any(|m| !(q[0] < m.b[0] || q[0] > m.b[2] || q[1] < m.b[1] || q[1] > m.b[3]) && m.holds(q))
}

/// The correction of one deck from its stations' samples z (Probe::points' order, per station), the other decks
/// near it (masks: its own copy may be among them: a sample is never inside its own deck). None: nothing to correct.
pub fn fit_deck(line: &Line, probe: &Probe, fit: &Fit, z: &[f64], masks: &[&Line]) -> Option<Patch> {
    let st = probe.stations(line);
    let ns = st.len();
    let per = probe.per_station();
    if ns == 0 || z.len() != ns * per {
        return None;
    }
    let k = probe.offs.len();
    let nf = probe.fix.len();
    let l = line.length();
    let mut pts = Vec::with_capacity(per);
    let mut rise = vec![f64::NEG_INFINITY; ns];
    let mut foot = vec![[usize::MAX; 2]; ns];
    let mut valid: Vec<Vec<bool>> = Vec::with_capacity(ns);
    // (a mask's own copy of this deck: the same line; never counted, a sample past its edge is not inside it anyway)
    let others: Vec<Mask> = masks.iter().filter(|m| !(m.p == line.p)).map(|m| Mask::new(m, fit.mask_m)).collect();
    let mut near: Vec<&Mask> = Vec::new();
    for (i, &s) in st.iter().enumerate() {
        pts.clear();
        probe.points(line, s, &mut pts);
        let zs = &z[i * per..(i + 1) * per];
        // (the masks one of this station's points may lie in: the others asked about none of them)
        let sb = box_of(pts.iter().copied());
        near.clear();
        near.extend(others.iter().filter(|m| boxes_meet(&sb, &m.b)));
        let ok: Vec<bool> = (0..per).map(|j| {
            if j == 0 {
                return zs[0].is_finite();
            }
            if !zs[j].is_finite() {
                return false;
            }
            let o = if j <= 2 * k { probe.offs[(j - 1) % k] } else { probe.fix[(j - 1 - 2 * k) / 2 % nf] };
            if line.half + o > probe.reach {
                return false;
            }
            !masked(pts[j], &near)
        }).collect();
        let zc = zs[0];
        if ok[0] {
            // each side's foot: the first valid sample past which the profile falls no more steeply than slope
            for side in 0..2 {
                let idx: Vec<usize> = (0..k).filter(|&m| ok[1 + side * k + m]).collect();
                if idx.is_empty() {
                    continue;
                }
                let mut f = *idx.last().unwrap();
                for w in idx.windows(2) {
                    let (a, b) = (w[0], w[1]);
                    let (za, zb) = (zs[1 + side * k + a], zs[1 + side * k + b]);
                    if zb >= za - fit.slope * (probe.offs[b] - probe.offs[a]) {
                        f = a;
                        break;
                    }
                }
                foot[i][side] = f;
            }
            // the trigger: the least rise over the higher of the two samples of each line
            let mut least = f64::INFINITY;
            for (d, &phi) in probe.dirs.iter().enumerate() {
                // (each side's nearest sample not inside another deck, nor past the deck's ends on a turned line)
                let pick = |side: usize| (0..nf).map(|f| 1 + 2 * k + 2 * (d * nf + f) + side).find(|&j| {
                    ok[j] && (phi == 0.0 || {
                        let shift = (line.half + probe.fix[(j - 1 - 2 * k) / 2 % nf]) * phi.dtan().abs();
                        s - shift >= 0.0 && s + shift <= l
                    })
                });
                let (jl, jr) = match (pick(0), pick(1)) {
                    (Some(a), Some(b)) => (a, b),
                    _ => continue,
                };
                let r = zc - zs[jl].max(zs[jr]);
                if r < least {
                    least = r;
                }
            }
            if least.is_finite() {
                rise[i] = least;
            }
        }
        valid.push(ok);
    }
    // the rise median-filtered over three stations (two at an end: the lower)
    let mut w = vec![0.0; ns];
    for i in 0..ns {
        let lo = i.saturating_sub(1);
        let hi = (i + 1).min(ns - 1);
        let mut v: Vec<f64> = (lo..=hi).map(|j| rise[j]).collect();
        v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let m = if v.len() == 3 { v[1] } else { v[0] };
        let x = if fit.t1 > fit.t0 { (m - fit.t0) / (fit.t1 - fit.t0) } else if m >= fit.t0 { 1.0 } else { 0.0 };
        w[i] = if x.is_finite() { x.max(0.0).min(1.0) } else { 0.0 };
        if foot[i][0] == usize::MAX || foot[i][1] == usize::MAX {
            w[i] = 0.0;
        }
    }
    if !w.iter().any(|&v| v > 0.0) {
        return None;
    }
    // the feet widened to their neighbours' (a station's flank read at the next one's foot), where valid there
    let mut out = Patch::default();
    for i in 0..ns {
        let zs = &z[i * per..(i + 1) * per];
        let mut zz = [0.0f64; 2];
        let mut oo = [0.0f64; 2];
        for side in 0..2 {
            let own = foot[i][side];
            if own != usize::MAX {
                let lo = i.saturating_sub(1);
                let hi = (i + 1).min(ns - 1);
                let mut f = (lo..=hi).filter_map(|j| if foot[j][side] != usize::MAX { Some(foot[j][side]) } else { None })
                    .max().unwrap_or(own);
                while f > own && !valid[i][1 + side * k + f] {
                    f -= 1;
                }
                zz[side] = zs[1 + side * k + f];
                oo[side] = line.half + probe.offs[f];
            } else {
                zz[side] = zs[0];
                oo[side] = line.half;
            }
        }
        out.s.push(st[i]);
        out.zl.push(zz[0]);
        out.zr.push(zz[1]);
        out.ol.push(oo[0]);
        out.or.push(oo[1]);
        out.w.push(w[i]);
    }
    Some(out)
}

/// The deepest lowering of base at q by the patches' decks (0 where none reaches it).
pub fn lowering(q: [f64; 2], base: f64, lines: &[&Line], patches: &[&Patch], boxes: &[[f64; 4]], blend: f64,
                end: f64) -> f64 {
    let mut best = 0.0f64;
    for ((line, p), b) in lines.iter().zip(patches.iter()).zip(boxes.iter()) {
        if q[0] < b[0] || q[0] > b[2] || q[1] < b[1] || q[1] > b[3] || p.s.is_empty() {
            continue;
        }
        let (s, d, _dist) = line.project(q);
        let l = line.length();
        let wa = if s < 0.0 { 1.0 - (-s) / end } else if s > l { 1.0 - (s - l) / end } else { 1.0 };
        if !(wa > 0.0) {
            continue;
        }
        let sc = s.max(0.0).min(l);
        // (the station interval holding sc)
        let n = p.s.len();
        let (zl, zr, ol, or, w) = if n == 1 {
            (p.zl[0], p.zr[0], p.ol[0], p.or[0], p.w[0])
        } else {
            let mut i = match p.s.binary_search_by(|v| v.partial_cmp(&sc).unwrap_or(std::cmp::Ordering::Less)) {
                Ok(i) => i,
                Err(i) => i.saturating_sub(1),
            };
            if i >= n - 1 {
                i = n - 2;
            }
            let span = p.s[i + 1] - p.s[i];
            let f = if span > 1e-12 { ((sc - p.s[i]) / span).max(0.0).min(1.0) } else { 0.0 };
            let lerp = |a: &Vec<f64>| a[i] + (a[i + 1] - a[i]) * f;
            (lerp(&p.zl), lerp(&p.zr), lerp(&p.ol), lerp(&p.or), lerp(&p.w))
        };
        if !(w > 0.0) {
            continue;
        }
        let o = if d >= 0.0 { ol } else { or };
        let ad = d.abs();
        let wl = if ad <= o {
            1.0
        } else if ad >= o + blend {
            0.0
        } else {
            let x = (ad - o) / blend;
            1.0 - x * x * (3.0 - 2.0 * x)
        };
        if !(wl > 0.0) {
            continue;
        }
        let t = if d >= ol { zl } else if d <= -or { zr } else { zr + (zl - zr) * (d + or) / (ol + or) };
        let r = w * wa * wl * (base - t);
        if r > best {
            best = r;
        }
    }
    best
}

/// The box past which patch p of line changes nothing: the line's from the station before the first with a weight to the
/// one after the last (a viaduct corrected over one stretch was projected on at every point under all of it), out to the feet, the blend and the end. A point nearest to a bend of turn t lies up to
/// 1 / cos t times as far off as its signed distance (Line::project) says: the feet are taken that much further out, and a
/// line with a bend of 60 degrees or more keeps its whole box.
pub fn reach_box(line: &Line, p: &Patch, blend: f64, end: f64) -> [f64; 4] {
    let b = line.bbox();
    let o = p.ol.iter().chain(p.or.iter()).fold(0.0f64, |a, &v| a.max(v)) + blend;
    let whole = [b[0] - (o + end), b[1] - (o + end), b[2] + (o + end), b[3] + (o + end)];
    let (n, m) = (p.s.len(), line.p.len());
    if n < 2 || m < 2 {
        return whole;
    }
    let (first, last) = match (p.w.iter().position(|&w| w > 0.0), p.w.iter().rposition(|&w| w > 0.0)) {
        (Some(a), Some(b)) => (a, b),
        _ => return [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
    };
    let (mut c, mut before) = (1.0f64, None::<[f64; 2]>);
    for w in line.p.windows(2) {
        let v = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        if !(v[0] * v[0] + v[1] * v[1] > 1e-12) {
            return whole;       // (a repeated point: at an end, project takes no point as past that end)
        }
        let u = unit(v);
        if let Some(q) = before {
            c = c.min(q[0] * u[0] + q[1] * u[1]);
        }
        before = Some(u);
    }
    if !(c > 0.5) {
        return whole;
    }
    // (the first and last stations' own weights hold on to the line's ends)
    let s0 = if first > 0 { p.s[first - 1] - 0.01 } else { 0.0 };
    let s1 = if last + 1 < n { p.s[last + 1] + 0.01 } else { line.length() };
    let ends = [line.at(s0).0, line.at(s1).0];
    let inner = (0..m).filter(|&i| line.arc[i] >= s0 && line.arc[i] <= s1).map(|i| line.p[i]);
    let q = box_of(ends.into_iter().chain(inner));
    let r = o / c + end + 1e-3;
    [whole[0].max(q[0] - r), whole[1].max(q[1] - r), whole[2].min(q[2] + r), whole[3].min(q[3] + r)]
}

/// lowering at every point (e, n) of a finite base, set(point, lowering) where there is one. The points come in runs (a
/// road's line, a raster's row): the decks whose box a run of them meets are found once for the run, and only those are
/// asked about its points (every point asked every deck of a city's cell).
#[allow(clippy::too_many_arguments)]
pub fn lowerings(e: &[f64], n: &[f64], base: &[f64], lines: &[Line], patches: &[Patch], boxes: &[[f64; 4]], blend: f64,
                 end: f64, mut set: impl FnMut(usize, f64)) {
    const RUN: usize = 32;
    let (mut lr, mut pr, mut br): (Vec<&Line>, Vec<&Patch>, Vec<[f64; 4]>) = (vec![], vec![], vec![]);
    for a in (0..e.len()).step_by(RUN) {
        let b = (a + RUN).min(e.len());
        let rb = if (a..b).any(|i| e[i].is_nan() || n[i].is_nan()) {
            [f64::NEG_INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::INFINITY]    // (inside every box, as it was)
        } else {
            box_of((a..b).map(|i| [e[i], n[i]]))
        };
        lr.clear();
        pr.clear();
        br.clear();
        for ((l, p), bx) in lines.iter().zip(patches.iter()).zip(boxes.iter()) {
            if boxes_meet(&rb, bx) {
                lr.push(l);
                pr.push(p);
                br.push(*bx);
            }
        }
        if lr.is_empty() {
            continue;
        }
        for i in a..b {
            if base[i].is_finite() {
                let low = lowering([e[i], n[i]], base[i], &lr, &pr, &br, blend, end);
                if low > 0.0 {
                    set(i, low);
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------- Python glue

fn lines_of(off: &[i64], xy: &numpy::ndarray::ArrayView2<f64>, half: &[f64]) -> PyResult<Vec<Line>> {
    let n = half.len();
    if off.len() != n + 1 || off.iter().any(|&o| o < 0 || o as usize > xy.nrows()) || xy.ncols() < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("deck_ground: inconsistent lines"));
    }
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let (a, b) = (off[i] as usize, off[i + 1] as usize);
        if b < a {
            return Err(pyo3::exceptions::PyValueError::new_err("deck_ground: inconsistent lines"));
        }
        out.push(Line::new((a..b).map(|r| [xy[[r, 0]], xy[[r, 1]]]).collect(), half[i]));
    }
    Ok(out)
}

/// grading._Planner._deck_patches' sample points: per deck (rows off[i]..off[i + 1] of xy, half width half[i]), its
/// stations' points in order (deck_ground_fit reads the heights there in the same order). (m, 2). fix: (f,).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn deck_ground_probe<'py>(py: Python<'py>, off: PyReadonlyArray1<'py, i64>, xy: PyReadonlyArray2<'py, f64>,
                              half: PyReadonlyArray1<'py, f64>, step: f64, offs: PyReadonlyArray1<'py, f64>,
                              fix: PyReadonlyArray1<'py, f64>,
                              dirs: PyReadonlyArray1<'py, f64>, reach: f64) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let lines = lines_of(off.as_slice()?, &xy.as_array(), half.as_slice()?)?;
    let probe = Probe { step, offs: offs.as_slice()?.to_vec(), fix: fix.as_slice()?.to_vec(), dirs: dirs.as_slice()?.to_vec(), reach };
    let flat = py.detach(|| {
        let mut pts: Vec<[f64; 2]> = Vec::new();
        for line in &lines {
            for s in probe.stations(line) {
                probe.points(line, s, &mut pts);
            }
        }
        pts
    });
    let n = flat.len();
    let v: Vec<f64> = flat.into_iter().flat_map(|q| q.into_iter()).collect();
    Ok(numpy::ndarray::Array2::from_shape_vec((n, 2), v)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?.into_pyarray(py))
}

/// The decks' corrections from their samples z (deck_ground_probe's order): masks: the other decks (rows moff of
/// mxy, half widths mhalf), deck i's being mask_idx[mask_off[i]..mask_off[i + 1]]. (active (n,) bool; the active
/// decks' stations: off (n_active + 1,), rows (m, 6): arc, ground left, ground right, foot left, foot right, weight).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn deck_ground_fit<'py>(py: Python<'py>, off: PyReadonlyArray1<'py, i64>, xy: PyReadonlyArray2<'py, f64>,
                            half: PyReadonlyArray1<'py, f64>, step: f64, offs: PyReadonlyArray1<'py, f64>,
                              fix: PyReadonlyArray1<'py, f64>,
                            dirs: PyReadonlyArray1<'py, f64>, reach: f64, z: PyReadonlyArray1<'py, f64>,
                            moff: PyReadonlyArray1<'py, i64>, mxy: PyReadonlyArray2<'py, f64>,
                            mhalf: PyReadonlyArray1<'py, f64>, mask_off: PyReadonlyArray1<'py, i64>,
                            mask_idx: PyReadonlyArray1<'py, i64>, slope: f64, t0: f64, t1: f64, mask_m: f64)
                            -> PyResult<(Bound<'py, PyArray1<bool>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<f64>>)> {
    let lines = lines_of(off.as_slice()?, &xy.as_array(), half.as_slice()?)?;
    let masks = lines_of(moff.as_slice()?, &mxy.as_array(), mhalf.as_slice()?)?;
    let (mo, mi) = (mask_off.as_slice()?, mask_idx.as_slice()?);
    if mo.len() != lines.len() + 1 || mo.iter().any(|&v| v < 0 || v as usize > mi.len())
        || mi.iter().any(|&v| v < 0 || v as usize >= masks.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("deck_ground_fit: inconsistent masks"));
    }
    let probe = Probe { step, offs: offs.as_slice()?.to_vec(), fix: fix.as_slice()?.to_vec(), dirs: dirs.as_slice()?.to_vec(), reach };
    let fit = Fit { slope, t0, t1, mask_m };
    let z = z.as_slice()?;
    let per = probe.per_station();
    let counts: Vec<usize> = lines.iter().map(|l| probe.stations(l).len() * per).collect();
    if counts.iter().sum::<usize>() != z.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("deck_ground_fit: z does not match the probe"));
    }
    // (each deck on its own, side by side: a cell's decks were fitted one after another, 4 % of its planning)
    let mut starts = Vec::with_capacity(lines.len());
    let mut at = 0;
    for c in &counts {
        starts.push(at);
        at += c;
    }
    let (lines_, masks_, probe_, fit_, starts_, counts_) = (&lines, &masks, &probe, &fit, &starts, &counts);
    let got: Vec<Option<Patch>> = py.detach(|| {
        crate::roadwalls::par_map(lines_.len(), 4, |i| {
            let zs = &z[starts_[i]..starts_[i] + counts_[i]];
            let ms: Vec<&Line> = (mo[i] as usize..mo[i + 1] as usize).map(|j| &masks_[mi[j] as usize]).collect();
            fit_deck(&lines_[i], probe_, fit_, zs, &ms)
        })
    });
    let active: Vec<bool> = got.iter().map(|g| g.is_some()).collect();
    let mut po = vec![0i64];
    let mut rows: Vec<f64> = Vec::new();
    for p in got.iter().flatten() {
        for i in 0..p.s.len() {
            rows.extend_from_slice(&[p.s[i], p.zl[i], p.zr[i], p.ol[i], p.or[i], p.w[i]]);
        }
        po.push(po.last().unwrap() + p.s.len() as i64);
    }
    let nr = rows.len() / 6;
    Ok((active.into_pyarray(py), po.into_pyarray(py),
        numpy::ndarray::Array2::from_shape_vec((nr, 6), rows)
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?.into_pyarray(py)))
}

/// base (n,) at points (e, n) lowered under the corrected decks (lines off / xy / half; their stations soff / rows as
/// deck_ground_fit made them): None when nothing changes, else the new heights.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn deck_ground_apply<'py>(py: Python<'py>, e: PyReadonlyArray1<'py, f64>, n: PyReadonlyArray1<'py, f64>,
                              base: PyReadonlyArray1<'py, f64>, off: PyReadonlyArray1<'py, i64>,
                              xy: PyReadonlyArray2<'py, f64>, half: PyReadonlyArray1<'py, f64>,
                              soff: PyReadonlyArray1<'py, i64>, rows: PyReadonlyArray2<'py, f64>, blend: f64, end: f64)
                              -> PyResult<Option<Bound<'py, PyArray1<f64>>>> {
    let lines = lines_of(off.as_slice()?, &xy.as_array(), half.as_slice()?)?;
    let (e, nn, base) = (e.as_slice()?, n.as_slice()?, base.as_slice()?);
    let (so, r) = (soff.as_slice()?, rows.as_array());
    if e.len() != nn.len() || e.len() != base.len() || so.len() != lines.len() + 1 || r.ncols() != 6
        || so.iter().any(|&v| v < 0 || v as usize > r.nrows()) {
        return Err(pyo3::exceptions::PyValueError::new_err("deck_ground_apply: inconsistent arrays"));
    }
    let patches: Vec<Patch> = (0..lines.len()).map(|i| {
        let mut p = Patch::default();
        for k in so[i] as usize..so[i + 1] as usize {
            p.s.push(r[[k, 0]]);
            p.zl.push(r[[k, 1]]);
            p.zr.push(r[[k, 2]]);
            p.ol.push(r[[k, 3]]);
            p.or.push(r[[k, 4]]);
            p.w.push(r[[k, 5]]);
        }
        p
    }).collect();
    let out: Option<Vec<f64>> = py.detach(|| {
        let boxes: Vec<[f64; 4]> = lines.iter().zip(patches.iter()).map(|(l, p)| reach_box(l, p, blend, end)).collect();
        let mut out: Option<Vec<f64>> = None;
        lowerings(e, nn, base, &lines, &patches, &boxes, blend, end, |i, low| {
            out.get_or_insert_with(|| base.to_vec())[i] = base[i] - low;
        });
        out
    });
    Ok(out.map(|v| v.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn probe() -> Probe {
        Probe {
            step: 6.0,
            offs: vec![3.0, 6.0, 9.0, 12.0, 15.0, 19.0, 23.0, 28.0, 34.0, 41.0, 49.0, 58.0, 68.0, 80.0, 94.0, 110.0,
                       128.0, 148.0],
            fix: vec![15.0, 25.0, 36.0],
            dirs: vec![0.0, 35f64.to_radians(), -35f64.to_radians(), 60f64.to_radians(), -60f64.to_radians()],
            reach: 160.0,
        }
    }

    fn fit() -> Fit {
        Fit { slope: 0.15, t0: 2.0, t1: 4.0, mask_m: 1.5 }
    }

    /// The samples of line's stations from ground(x, y).
    fn sample(line: &Line, pr: &Probe, ground: &dyn Fn(f64, f64) -> f64) -> Vec<f64> {
        let mut pts = Vec::new();
        for s in pr.stations(line) {
            pr.points(line, s, &mut pts);
        }
        pts.iter().map(|q| ground(q[0], q[1])).collect()
    }

    /// masked as it was: every mask's box and every segment of it, at every sample.
    fn masked_all(q: [f64; 2], masks: &[&Line], margin: f64) -> bool {
        masks.iter().any(|m| {
            let (lim, b) = (m.half + margin, m.bbox());
            !(q[0] < b[0] - lim || q[0] > b[2] + lim || q[1] < b[1] - lim || q[1] > b[3] + lim) && m.project(q).2 < lim
        })
    }

    #[test]
    fn masks_near_a_sample_answer_as_all_of_them() {
        let mut seed = 7u64;
        let mut r = |a: f64, b: f64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            a + (b - a) * ((seed >> 33) as f64 / (1u64 << 31) as f64)
        };
        let lines: Vec<Line> = (0..30).map(|i| {
            let mut q = [r(0.0, 400.0), r(0.0, 400.0)];
            let p = (0..2 + i % 9).map(|k| {
                if k % 4 != 3 {     // (a repeated point: a segment without a length)
                    q = [q[0] + r(-30.0, 30.0), q[1] + r(-30.0, 30.0)];
                }
                q
            }).collect();
            Line::new(p, r(1.0, 9.0))
        }).collect();
        let refs: Vec<&Line> = lines.iter().collect();
        let mut inside = 0;
        for k in 0..6000 {
            let ms = &refs[k % 20..k % 20 + 1 + k % 10];
            let made: Vec<Mask> = ms.iter().map(|m| Mask::new(m, 1.5)).collect();
            let mut q = [r(-30.0, 430.0), r(-30.0, 430.0)];
            if k % 3 == 0 {         // (at the very edge of a segment's reach)
                let l = ms[0];
                q = [l.p[0][0] + (l.half + 1.5) * if k % 2 == 0 { 1.0 } else { -1.0 }, l.p[0][1]];
            }
            let near: Vec<&Mask> = made.iter().filter(|m| boxes_meet(&[q[0] - 9.0, q[1] - 2.0, q[0], q[1] + 40.0], &m.b))
                .collect();
            assert_eq!(masked(q, &near), masked_all(q, ms, 1.5), "{q:?}");
            inside += masked(q, &near) as usize;
        }
        assert!(inside > 100 && inside < 5900, "{inside}");
    }

    #[test]
    fn a_long_line_s_projection_is_every_segment_s() {
        let mut seed = 5u64;
        let mut r = |a: f64, b: f64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            a + (b - a) * ((seed >> 33) as f64 / (1u64 << 31) as f64)
        };
        for k in 0..40 {
            let (mut q, mut u) = ([r(-9e4, 9e4), r(-9e4, 9e4)], r(0.0, 6.0));
            let p: Vec<[f64; 2]> = (0..20 + k * 17).map(|i| {
                u += r(-0.3, 0.3);
                if i % 11 != 10 {           // (now and then a repeated point)
                    q = [q[0] + 4.0 * u.dcos(), q[1] + 4.0 * u.dsin()];
                }
                if k % 5 == 0 { [(i % 40) as f64 * 4.0, (i / 40) as f64 * 8.0] } else { q }    // (a grid: equal distances)
            }).collect();
            let l = Line::new(p, 5.0);
            for i in 0..400 {
                let c = l.p[(i * 7) % l.p.len()];
                let w = [2.0, 40.0, 900.0][i % 3];
                let at = if k % 5 == 0 { [c[0] + 2.0, c[1] + 4.0] } else { [c[0] + r(-w, w), c[1] + r(-w, w)] };
                let mut all = (f64::INFINITY, 0.0, 0.0);
                l.nearest(at, 0, l.p.len() - 1, &mut all);
                let g = l.project(at);
                assert_eq!((g.0.to_bits(), g.1.to_bits(), g.2.to_bits()),
                           (all.1.to_bits(), all.2.to_bits(), all.0.sqrt().to_bits()), "{k} {i}");
            }
        }
    }

    #[test]
    fn nothing_is_lowered_past_a_patch_s_reach() {
        let mut seed = 3u64;
        let mut r = |a: f64, b: f64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            a + (b - a) * ((seed >> 33) as f64 / (1u64 << 31) as f64)
        };
        let (mut some, mut spared) = (0, 0);
        for k in 0..300 {
            let (mut q, mut u) = ([r(-9e3, 9e3), r(-9e3, 9e3)], r(0.0, 6.0));
            let turn = [0.05, 0.6, 1.0, 2.5][k % 4];        // (the last two: bends that keep the whole box)
            let p: Vec<[f64; 2]> = (0..2 + k % 30).map(|i| {
                u += r(-turn, turn);
                if i % 7 != 6 || k % 3 != 0 {   // (now and then a repeated point: the whole box)
                    let l = r(1.0, 40.0);
                    q = [q[0] + l * u.dcos(), q[1] + l * u.dsin()];
                }
                q
            }).collect();
            let l = Line::new(p, 5.0);
            let n = 1 + k % 12;
            let (a, b) = (k % 5, k % 5 + 1 + k % 3);
            let pt = Patch {
                s: (0..n).map(|i| if n == 1 { 0.0 } else { l.length() * i as f64 / (n - 1) as f64 }).collect(),
                zl: vec![1.0; n], zr: vec![2.0; n], ol: (0..n).map(|_| r(5.0, 30.0)).collect(),
                or: (0..n).map(|_| r(5.0, 30.0)).collect(),
                w: (0..n).map(|i| if i >= a && i < b { r(0.1, 1.0) } else { 0.0 }).collect(),
            };
            let bx = l.bbox();
            let o = pt.ol.iter().chain(pt.or.iter()).fold(0.0f64, |a, &v| a.max(v)) + 7.0;
            let whole = [bx[0] - o, bx[1] - o, bx[2] + o, bx[3] + o];
            let reach = reach_box(&l, &pt, 4.0, 3.0);
            for _ in 0..400 {
                let at = [r(whole[0], whole[2]), r(whole[1], whole[3])];
                let was = lowering(at, 50.0, &[&l], &[&pt], &[whole], 4.0, 3.0);
                let now = lowering(at, 50.0, &[&l], &[&pt], &[reach], 4.0, 3.0);
                assert_eq!(was.to_bits(), now.to_bits(), "{k} {at:?}");
                some += (was > 0.0) as usize;
                spared += !boxes_meet(&[at[0], at[1], at[0], at[1]], &reach) as usize;
            }
        }
        assert!(some > 1000 && spared > 5000, "{some} {spared}");
    }

    #[test]
    fn runs_of_points_are_lowered_as_each_alone() {
        let mut seed = 11u64;
        let mut r = |a: f64, b: f64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            a + (b - a) * ((seed >> 33) as f64 / (1u64 << 31) as f64)
        };
        let lines: Vec<Line> = (0..60).map(|_| {
            let q = [r(0.0, 900.0), r(0.0, 900.0)];
            Line::new(vec![q, [q[0] + r(-90.0, 90.0), q[1] + r(-90.0, 90.0)], [q[0] + r(90.0, 150.0), q[1]]], 5.0)
        }).collect();
        let patches: Vec<Patch> = lines.iter().map(|l| Patch {
            s: vec![0.0, l.length() / 2.0, l.length()], zl: vec![r(0.0, 5.0), 3.0, 2.0], zr: vec![1.0, r(0.0, 5.0), 2.0],
            ol: vec![9.0, 14.0, r(6.0, 40.0)], or: vec![9.0, 20.0, 9.0], w: vec![1.0, 0.5, r(0.0, 1.0)],
        }).collect();
        let boxes: Vec<[f64; 4]> = lines.iter().zip(patches.iter()).map(|(l, p)| {
            let (b, o) = (l.bbox(), p.ol.iter().chain(p.or.iter()).fold(0.0f64, |a, &v| a.max(v)) + 7.0);
            [b[0] - o, b[1] - o, b[2] + o, b[3] + o]
        }).collect();
        let (mut e, mut n, mut base) = (vec![], vec![], vec![]);
        for i in 0..5000 {
            let k = i % 700;
            e.push(if k < 600 { k as f64 * 1.5 } else { r(-50.0, 950.0) });
            n.push(if k < 600 { (i / 700) as f64 * 120.0 } else { r(-50.0, 950.0) });
            base.push(if i % 97 == 0 { f64::NAN } else { r(0.0, 20.0) });
        }
        e[40] = f64::NAN;
        let mut got = vec![0.0; e.len()];
        lowerings(&e, &n, &base, &lines, &patches, &boxes, 4.0, 3.0, |i, low| got[i] = low);
        let (lr, pr): (Vec<&Line>, Vec<&Patch>) = (lines.iter().collect(), patches.iter().collect());
        let mut some = 0;
        for i in 0..e.len() {
            let want = if base[i].is_finite() { lowering([e[i], n[i]], base[i], &lr, &pr, &boxes, 4.0, 3.0) } else { 0.0 };
            assert_eq!(got[i].to_bits(), want.to_bits(), "{i}");
            some += (want > 0.0) as usize;
        }
        assert!(some > 300, "{some}");
    }

    fn deck() -> Line {
        // a 400 m deck west-east along y = 0, half width 5
        Line::new(vec![[-200.0, 0.0], [0.0, 0.0], [200.0, 0.0]], 5.0)
    }

    /// marsh at 8 m with the deck as a smeared ridge 100 m high along y = 0 (|y| < 25 m)
    fn ridge(_x: f64, y: f64) -> f64 {
        8.0 + 100.0 * (1.0 - (y.abs() / 25.0)).max(0.0)
    }

    #[test]
    fn ridge_under_a_deck_is_taken_out() {
        let (pr, ft, l) = (probe(), fit(), deck());
        let z = sample(&l, &pr, &ridge);
        let p = fit_deck(&l, &pr, &ft, &z, &[]).expect("a ridge");
        assert!(p.w.iter().all(|&w| w == 1.0));
        assert!(p.zl.iter().chain(p.zr.iter()).all(|&v| (v - 8.0).abs() < 0.01), "{:?}", p.zl);
        assert!(p.ol.iter().all(|&o| o >= 25.0 && o < 40.0), "{:?}", p.ol);
        let (lr, pp) = (vec![&l], vec![&p]);
        let bx = vec![[-400.0, -400.0, 400.0, 400.0]];
        for y in [-30.0, -20.0, -5.0, 0.0, 3.0, 12.0, 24.0] {
            let b = ridge(50.0, y);
            let low = lowering([50.0, y], b, &lr, &pp, &bx, 4.0, 3.0);
            assert!((b - low - 8.0).abs() < 0.01, "y {} -> {}", y, b - low);
        }
        // past the deck's end (its approach): left
        assert_eq!(lowering([210.0, 0.0], 108.0, &lr, &pp, &bx, 4.0, 3.0), 0.0);
        assert!(lowering([201.0, 0.0], 108.0, &lr, &pp, &bx, 4.0, 3.0) > 0.0);
    }

    #[test]
    fn valley_under_a_deck_stays() {
        // a V valley across the deck (along x): the ground under the deck is lower in the middle, flat across
        let (pr, ft, l) = (probe(), fit(), deck());
        let z = sample(&l, &pr, &|x: f64, _y: f64| 20.0 + 0.4 * x.abs());
        assert!(fit_deck(&l, &pr, &ft, &z, &[]).is_none());
        // a river channel along under the deck: lower, never raised
        let z = sample(&l, &pr, &|_x: f64, y: f64| if y.abs() < 20.0 { 2.0 } else { 8.0 });
        assert!(fit_deck(&l, &pr, &ft, &z, &[]).is_none());
    }

    #[test]
    fn embankment_crossing_under_stays() {
        // a road embankment 8 m high, 30 m wide at its toe, crossing the deck at 90, 60 and 40 degrees
        let (pr, ft, l) = (probe(), fit(), deck());
        for ang in [90f64, 60.0, 40.0] {
            let a = ang.to_radians();
            let (ux, uy) = (a.dcos(), a.dsin());
            let bank = move |x: f64, y: f64| {
                let d = (x * uy - y * ux).abs();      // distance from the embankment's axis through (0, 0)
                3.0 + 8.0 * ((15.0 - d) / 8.0).max(0.0).min(1.0)
            };
            let z = sample(&l, &pr, &bank);
            assert!(fit_deck(&l, &pr, &ft, &z, &[]).is_none(), "angle {}", ang);
        }
    }

    #[test]
    fn slope_and_cutting_edge_stay() {
        let (pr, ft, l) = (probe(), fit(), deck());
        // a deck along a hillside (the ground rising to the north)
        let z = sample(&l, &pr, &|_x: f64, y: f64| 50.0 + 0.5 * y);
        assert!(fit_deck(&l, &pr, &ft, &z, &[]).is_none());
        // a deck along a railway cutting's edge: a 10 m drop just south of it
        let z = sample(&l, &pr, &|_x: f64, y: f64| if y < -8.0 { 20.0 } else { 30.0 });
        assert!(fit_deck(&l, &pr, &ft, &z, &[]).is_none());
    }

    #[test]
    fn twin_deck_is_masked() {
        // two carriageways' decks 14 m apart over one ridge: each one's sides read past the other's footprint
        let (pr, ft) = (probe(), fit());
        let a = Line::new(vec![[-200.0, 0.0], [200.0, 0.0]], 5.0);
        let b = Line::new(vec![[-200.0, 14.0], [200.0, 14.0]], 5.0);
        let g = |_x: f64, y: f64| 8.0 + 100.0 * (1.0 - ((y - 7.0).abs() / 30.0)).max(0.0);
        let z = sample(&a, &pr, &g);
        let p = fit_deck(&a, &pr, &ft, &z, &[&a, &b]).expect("a ridge");
        assert!(p.ol.iter().all(|&o| o >= 37.0), "{:?}", p.ol);
        assert!(p.zl.iter().chain(p.zr.iter()).all(|&v| (v - 8.0).abs() < 0.01));
        let (lr, pp) = (vec![&a], vec![&p]);
        let bx = vec![[-400.0, -400.0, 400.0, 400.0]];
        let b7 = g(0.0, 7.0);
        assert!((b7 - lowering([0.0, 7.0], b7, &lr, &pp, &bx, 4.0, 3.0) - 8.0).abs() < 0.01);
    }

    #[test]
    fn small_bump_is_left() {
        let (pr, ft, l) = (probe(), fit(), deck());
        let z = sample(&l, &pr, &|_x: f64, y: f64| 8.0 + 1.5 * (1.0 - y.abs() / 10.0).max(0.0));
        assert!(fit_deck(&l, &pr, &ft, &z, &[]).is_none());
    }

    #[test]
    fn project_signs_and_ends() {
        let l = deck();
        let (s, d, _) = l.project([10.0, 3.0]);
        assert!((s - 210.0).abs() < 1e-9 && (d - 3.0).abs() < 1e-9);
        let (s, d, _) = l.project([-210.0, -2.0]);
        assert!((s + 10.0).abs() < 1e-9 && (d + 2.0).abs() < 1e-9);
    }
}
