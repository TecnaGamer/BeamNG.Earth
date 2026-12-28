//! (659, BNE_ROADSYS=surface, t1j) One profile through an underwater tunnel's portal (the tunnel plan's 4.5: "one
//! profile through ground, portal and tunnel; the portal's height is a profile output").
//!
//! The floor was pinned at each portal to the ground there and the approach road planned apart on its own ground:
//! every round since (the ramp, the sunk portal, its guard) patched that seam (a level approach onto an 8 % floor at
//! the Harbor Tunnel's south mouths, a 3.5 g sag at the Holland Tunnel's New Jersey exit, a 14 % turn at Fort
//! McHenry's east portal). Here each bore's chain is carried on outward along its mapped approach road
//! (`approach_lines`), the samples out there bounded by the road's own surface above and a maximum cut below
//! (`profile_bounds`), the whole solved as one profile (subsea, the carriageway QP), and the solved approach handed to
//! the grading plans by arc length (`approach_apply`).
//!
//! Pure: comparisons, IEEE products, sums and sqrt only; every choice by a fixed order (distance in mm, the straighter
//! line, the lower index).

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadwriteArray1};
use pyo3::prelude::*;

const MIN_RUN_M: f64 = 0.5;         // m of a line left the walk's way for the walk to take it
const MOUTH_FULL_M: f64 = 12.0;     // m out of a portal along its approach a plan's vertex is wholly "at the mouth" ...
const MOUTH_END_M: f64 = 36.0;      // ... and not at all from here (approach_apply's third answer)
const HUMP_M: f64 = 0.1;            // m an approach's road may come down again on its way out, eased back over its whole length
const INSIDE_M: f64 = 4.0;          // m into the tube from a portal a plan's vertex still takes the floor's line (apply)

fn smooth(x: f64) -> f64 {
    let x = x.clamp(0.0, 1.0);
    x * x * (3.0 - 2.0 * x)
}

fn dist(a: [f64; 2], b: [f64; 2]) -> f64 {
    let (dx, dy) = (a[0] - b[0], a[1] - b[1]);
    (dx * dx + dy * dy).sqrt()
}

/// The nearest point of polyline `l` to p over its segments of some length: (distance, segment, fraction clamped,
/// fraction unclamped, the point). The first of equal distance.
fn nearest(l: &[[f64; 2]], p: [f64; 2]) -> Option<(f64, usize, f64, f64, [f64; 2])> {
    let mut best: Option<(f64, usize, f64, f64, [f64; 2])> = None;
    for k in 0..l.len().saturating_sub(1) {
        let (a, b) = (l[k], l[k + 1]);
        let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
        let l2 = dx * dx + dy * dy;
        if !(l2 > 0.0) { continue; }
        let t0 = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2;
        let t = t0.clamp(0.0, 1.0);
        let q = [a[0] + t * dx, a[1] + t * dy];
        let d = dist(q, p);
        if best.is_none_or(|b| d < b.0) {
            best = Some((d, k, t, t0, q));
        }
    }
    best
}

/// The line the walk goes on from point c heading dir (unit): among the lines not used yet, one passing within tol of
/// c and running within cos_par of dir there, with more than MIN_RUN_M of it left that way: the nearest (to the mm),
/// then the straightest, then the first. (line, segment, the point on it, does the walk follow its points' order)
fn pick(lines: &[Vec<[f64; 2]>], used: &[bool], c: [f64; 2], dir: [f64; 2], tol: f64, cos_par: f64)
        -> Option<(usize, usize, [f64; 2], bool)> {
    let mut best: Option<(i64, f64, usize, usize, [f64; 2], bool)> = None;
    for (li, l) in lines.iter().enumerate() {
        if used[li] || l.len() < 2 { continue; }
        let Some((d, k, t, _t0, q)) = nearest(l, c) else { continue };
        if d > tol { continue; }
        let (a, b) = (l[k], l[k + 1]);
        let sl = dist(a, b);
        let cs = ((b[0] - a[0]) * dir[0] + (b[1] - a[1]) * dir[1]) / sl;
        if cs.abs() < cos_par { continue; }
        let fwd = cs > 0.0;
        let mut left = if fwd { (1.0 - t) * sl } else { t * sl };
        if fwd {
            for j in k + 1..l.len() - 1 { left += dist(l[j], l[j + 1]); }
        } else {
            for j in 0..k { left += dist(l[j], l[j + 1]); }
        }
        if !(left > MIN_RUN_M) { continue; }
        let mm = (d * 1000.0).round() as i64;
        let better = match &best {
            None => true,
            Some(b) => mm < b.0 || (mm == b.0 && cs.abs() > b.1),
        };
        if better { best = Some((mm, cs.abs(), li, k, q, fwd)); }
    }
    best.map(|b| (b.2, b.3, b.4, b.5))
}

/// Each portal's way out along the mapped ground roads: from the portal (px, py) heading (ox, oy), the ground line
/// passing within join_m of it that way, followed to its end, then the line going on from there (within node_m, within
/// cos_par of straight on: the straightest at a fork), for `reach` m at most; sampled every `step` m of its length from
/// the portal (the portal itself is not among them). portals: [px, py, ox, oy, step] each. Lines of the map only: a
/// straight line out of a portal leaves the trench and reads its walls in the elevation.
pub fn approach_lines(portals: &[[f64; 5]], lines: &[Vec<[f64; 2]>], reach: f64, join_m: f64, node_m: f64,
                      cos_par: f64) -> Vec<Vec<[f64; 2]>> {
    approach_walks(portals, lines, reach, join_m, node_m, cos_par).into_iter().map(|w| w.0).collect()
}

/// A line an approach was read from: (its index, from this many m from the portal, to this many).
pub type Walked = (usize, f64, f64);

/// approach_lines, each with the lines it follows in their order: an approach's own road is told by these, not by how a
/// line lies to it (tunnelmouth's crossed).
pub fn approach_walks(portals: &[[f64; 5]], lines: &[Vec<[f64; 2]>], reach: f64, join_m: f64, node_m: f64,
                      cos_par: f64) -> Vec<(Vec<[f64; 2]>, Vec<Walked>)> {
    let mut out = Vec::with_capacity(portals.len());
    for pr in portals {
        let (p, step) = ([pr[0], pr[1]], pr[4]);
        let ol = (pr[2] * pr[2] + pr[3] * pr[3]).sqrt();
        if !(ol > 0.0) || !(step > 0.0) || !p[0].is_finite() || !p[1].is_finite() {
            out.push((Vec::new(), Vec::new()));
            continue;
        }
        let mut dir = [pr[2] / ol, pr[3] / ol];
        let mut walked: Vec<Walked> = Vec::new();
        let mut used = vec![false; lines.len()];
        let mut path: Vec<[f64; 2]> = vec![p];
        let mut total = 0.0f64;
        let mut tol = join_m;
        for _ in 0..64 {
            if total >= reach { break; }
            let c = *path.last().unwrap();
            let Some((li, k, q, fwd)) = pick(lines, &used, c, dir, tol, cos_par) else { break };
            used[li] = true;
            tol = node_m;
            let l = &lines[li];
            let mut push = |v: [f64; 2], path: &mut Vec<[f64; 2]>, total: &mut f64, dir: &mut [f64; 2]| {
                let last = *path.last().unwrap();
                let d = dist(last, v);
                if d > 1e-9 {
                    *dir = [(v[0] - last[0]) / d, (v[1] - last[1]) / d];
                    *total += d;
                    path.push(v);
                }
            };
            // (the walk's point on the line, then its vertices on that way; the first step's heading is the line's own
            // there, not the jog from the portal onto it)
            let (before, from) = (dir, total);
            push(q, &mut path, &mut total, &mut dir);
            dir = before;
            if fwd {
                for v in &l[k + 1..] {
                    push(*v, &mut path, &mut total, &mut dir);
                    if total >= reach { break; }
                }
            } else {
                for v in l[..=k].iter().rev() {
                    push(*v, &mut path, &mut total, &mut dir);
                    if total >= reach { break; }
                }
            }
            walked.push((li, from, total));
        }
        let total = total.min(reach);
        let n = (total / step + 1e-9).floor() as usize;
        let mut pts = Vec::with_capacity(n);
        let (mut seg, mut acc) = (0usize, 0.0f64);
        for i in 1..=n {
            let at = i as f64 * step;
            while seg + 2 < path.len() && acc + dist(path[seg], path[seg + 1]) < at {
                acc += dist(path[seg], path[seg + 1]);
                seg += 1;
            }
            let (a, b) = (path[seg], path[seg + 1]);
            let sl = dist(a, b);
            let t = if sl > 0.0 { ((at - acc) / sl).clamp(0.0, 1.0) } else { 0.0 };
            pts.push([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]);
        }
        out.push((pts, walked));
    }
    out
}

/// The bounds of one bore's chain carried on along its approaches, for the carriageway QP: samples 0..n0 its first
/// end's approach (the outermost first), then the tunnel's, then n1 of its last end's approach; s their arcs, g the
/// ground (the tunnel's raw ground; an approach's and its portal's the road's own surface there), wet the tunnel's
/// samples under water. pin: a portal held at a height (finite: a free end with no approach to carry it on), NaN
/// otherwise. prm: [cover, box_need, grade, max_cut, w_dry, w_ext, w_end, end_m, box, w_box].
/// The tunnel: under water its floor under the bed by `cover` (target and upper bound); dry, the ground its upper
/// bound, its target the line between its ends' grounds at w_dry; with `box`, the dry floor's target is box_need under
/// the ground (never over the line between its ends) at w_box: a weight, not a bound (a floor cannot leave a portal it
/// runs through on one curve at the grade at once, and the weight lets the solve share the dig between the approach's
/// cut and the first metres of the box). Not on a pinned portal's side of the chain: a portal with no approach to
/// carry it on keeps the floor it had without the box (a railway's bed at grade across the Harbor Tunnel's north
/// approaches: a box there stood as a mound round the track, worse than the open trench it replaced).
/// An approach: its ground the upper bound (an open cut needs no cover), the ground less max_cut the lower, the ground
/// its target at w_ext, at w_end over its outermost end_m (where the solved profile is handed back to the road's own).
/// The portal of an approach is no pin: its height is the solve's. Returns (target, weight, lower, upper, old): old
/// marks the tunnel's samples on a pinned portal's side.
#[allow(clippy::type_complexity)]
pub fn profile_bounds(s: &[f64], g: &[f64], wet: &[bool], n0: usize, n1: usize, pin: [f64; 2], prm: &[f64])
                      -> Option<(Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<bool>)> {
    let n = s.len();
    if g.len() != n || wet.len() != n || prm.len() < 10 || n0 + n1 + 2 > n { return None; }
    let (cover, box_need, grade, max_cut, w_dry, w_ext, w_end, end_m, boxed, w_box) =
        (prm[0], prm[1], prm[2], prm[3], prm[4], prm[5], prm[6], prm[7], prm[8] != 0.0, prm[9]);
    let _ = grade;
    // (a pinned portal's side: the tunnel's samples nearer it along the chain than its other end, when that end is
    // not pinned too: nothing of the box there, the floor and its sections as without it)
    let (a, b) = (n0, n - n1);
    let old: Vec<bool> = (0..n).map(|i| {
        if i < a || i >= b { return false; }
        let (d0, d1) = (s[i] - s[a], s[b - 1] - s[i]);
        match (pin[0].is_finite(), pin[1].is_finite()) {
            (true, true) => true,
            (true, false) => d0 <= d1,
            (false, true) => d1 < d0,
            (false, false) => false,
        }
    }).collect();
    let ends = [a, b - 1];
    let span = s[b - 1] - s[a];
    let p = [if pin[0].is_finite() { pin[0] } else { g[a] }, if pin[1].is_finite() { pin[1] } else { g[b - 1] }];
    let mut t = vec![0.0f64; n];
    let mut w = vec![0.0f64; n];
    let mut lo = vec![f64::NEG_INFINITY; n];
    let mut up = vec![0.0f64; n];
    for i in a..b {
        if wet[i] {
            t[i] = g[i] - cover;
            w[i] = 1.0;
            up[i] = g[i] - cover;
        } else {
            let f = if span > 0.0 { (s[i] - s[a]) / span } else { 0.0 };
            t[i] = p[0] + f * (p[1] - p[0]);
            w[i] = w_dry;
            up[i] = g[i];
            if boxed && !old[i] {
                t[i] = t[i].min(g[i] - box_need);
                w[i] = w_box;
            }
        }
    }
    for e in 0..2 {
        if pin[e].is_finite() {
            lo[ends[e]] = pin[e];
            up[ends[e]] = pin[e];
        } else if boxed && !wet[ends[e]] {
            // (a portal the profile runs through, or a joint: on the line between the ends, as before)
            t[ends[e]] = p[e];
            w[ends[e]] = if [n0, n1][e] > 0 { w_ext } else { w_dry };
        }
    }
    for e in 0..2 {
        let cnt = [n0, n1][e];
        if cnt == 0 { continue; }
        let at = ends[e];
        if !pin[e].is_finite() { lo[at] = g[at] - max_cut; }
        let outer = if e == 0 { 0 } else { n - 1 };
        let len = (s[outer] - s[at]).abs();
        let em = end_m.min(len).max(1e-9);
        let idx: Vec<usize> = if e == 0 { (0..a).collect() } else { (b..n).collect() };
        for i in idx {
            let d = (s[i] - s[at]).abs();
            t[i] = g[i];
            up[i] = g[i];
            lo[i] = g[i] - max_cut;
            w[i] = w_ext + (w_end - w_ext) * smooth((d - (len - em)) / em);
        }
    }
    Some((t, w, lo, up, old))
}

/// Per solved approach the metres before its outer end over which its road goes back to its own height (approach_apply's
/// blends): blend_m; one shorter than that, the whole of it, or only its last quarter: over the whole length the road came
/// back to the bank it was cut out of right at the mouth, 2 m up and down in 40 m at the Harbor Tunnel; but 2 m made up in
/// the last 6 m of an approach that ends at a cross street is a step. The last quarter where the road's own surface at the
/// end is no further over the solve than `grade` climbs in that quarter and the road eased over the whole would go over
/// such a bank (up and down again by more than HUMP_M, the solve's own falls apart); or where another tunnel begins there:
/// one of the lines tunnels with an end within join_m beside the approach's way on and up to step_m past its last sample
/// (it is sampled every step_m at most), leading away within cos_par of that way. axy, az, ad, astarts: approach_apply's.
#[allow(clippy::too_many_arguments)]
pub fn approach_blends(axy: &[f64], az: &[f64], ad: &[f64], astarts: &[usize], tunnels: &[Vec<[f64; 2]>], blend_m: f64,
                       grade: f64, step_m: f64, join_m: f64, cos_par: f64) -> Vec<f64> {
    let mut out = Vec::with_capacity(astarts.len().saturating_sub(1));
    for w in astarts.windows(2) {
        let l: Vec<[f64; 2]> = (w[0]..w[1]).map(|k| [axy[2 * k], axy[2 * k + 1]]).collect();
        let (z, d) = (&az[w[0]..w[1]], &ad[w[0]..w[1]]);
        let mut arc = vec![0.0f64; l.len()];
        for k in 1..l.len() { arc[k] = arc[k - 1] + dist(l[k - 1], l[k]); }
        let total = arc.last().copied().unwrap_or(0.0);
        if l.len() < 2 || total >= blend_m {
            out.push(blend_m);
            continue;
        }
        let quarter = 0.25 * total;
        let (a, b) = (l[l.len() - 2], l[l.len() - 1]);
        let len = dist(a, b);
        let goes_on = || len > 0.0 && tunnels.iter().filter(|t| t.len() >= 2).any(|t| {
            let n = t.len();
            [(t[0], t[1]), (t[n - 1], t[n - 2])].iter().any(|&(p, q)| {
                let (dx, dy) = ((b[0] - a[0]) / len, (b[1] - a[1]) / len);
                let (ex, ey) = (p[0] - b[0], p[1] - b[1]);
                let (on, beside) = (ex * dx + ey * dy, (ex * dy - ey * dx).abs());
                let tl = dist(p, q);
                on >= -join_m && on <= step_m + join_m && beside <= join_m && tl > 0.0
                    && ((q[0] - p[0]) * dx + (q[1] - p[1]) * dy) / tl >= cos_par
            })
        });
        // (how far it comes down again at most on its way out: the solve alone, and eased back over the whole of it)
        let falls = |eased: bool| {
            let (mut most, mut top) = (0.0f64, f64::NEG_INFINITY);
            for k in 0..l.len() {
                let r = if eased { z[k] - d[k] * smooth(arc[k] / total) } else { z[k] };
                top = top.max(r);
                most = most.max(top - r);
            }
            most
        };
        let late = -d[l.len() - 1] <= grade * quarter && total > 0.0 && falls(true) > falls(false) + HUMP_M;
        out.push(if late || goes_on() { quarter } else { total });
    }
    out
}

/// The grading plans handed the solved approaches: each approach a line from its portal outward (axy flat [x0, y0,
/// ...], az its solved heights in the plans' datum, ad the solved height less the road's own there (the cut, <= 0),
/// astarts m + 1 offsets). A plan's vertex within join_m of an approach's line, the plan running within cos_par of it
/// there, takes the approach's height at its nearest point: wholly within join_m / 2 of the line and up to blend_m
/// short of the approach's outer end, eased back to the plan's own height over the last blend_m (where the solve was
/// already drawn to the road's own surface: profile_bounds' w_end; an approach shorter than short_m, the open cut
/// between two dry tunnels, only over its last quarter: the road's own height there is the lids'; blends: per approach
/// those metres themselves, approach_blends', in place of both). A plan that lies on the approach somewhere (a
/// vertex within join_m / 2 of it) and draws away from it (a slip road, the other branch of a fork at the portal) is
/// lowered beside it too: by the approach's cut at the nearest point, less and less out to wide_m from its line
/// (a branch climbed out of the cut within join_m of the line: a 0.85 m ledge 2 m out of the Burnley Tunnel's
/// west mouth). A vertex up to INSIDE_M inside the tube takes the floor's own line out of the portal. Of several
/// approaches the one that holds the vertex most (then the first). room: per approach the metres from its line its
/// carriageway and a gap take (0: none, out to wide_m), and per plan half its carriageway: beside such an approach a plan
/// is lowered no further out than where the two have room beside each other. pxy / pz / pstarts: the plans likewise. Returns
/// the new heights, per plan whether it moved, and per vertex how near the mouth it lies on an approach's own line
/// (1 .. 0 over MOUTH_FULL_M .. MOUTH_END_M: the grading widens the plan's core there to the tunnel's floor).
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn approach_apply(pxy: &[f64], pz: &[f64], pstarts: &[usize], axy: &[f64], az: &[f64], ad: &[f64],
                      astarts: &[usize], join_m: f64, cos_par: f64, blend_m: f64, wide_m: f64, room: Option<(&[f64], &[f64])>,
                      short_m: f64, blends: Option<&[f64]>)
                      -> (Vec<f64>, Vec<bool>, Vec<f64>) {
    let np_ = pz.len();
    let nplan = pstarts.len().saturating_sub(1);
    let mut out = pz.to_vec();
    let mut moved = vec![false; nplan];
    let mut mouth = vec![0.0f64; np_];
    let na = astarts.len().saturating_sub(1);
    if pxy.len() != 2 * np_ || pstarts.last().copied() != Some(np_) || pstarts.windows(2).any(|w| w[1] < w[0])
        || axy.len() != 2 * az.len() || ad.len() != az.len() || astarts.last().copied() != Some(az.len())
        || astarts.windows(2).any(|w| w[1] < w[0]) || na == 0 || !(join_m > 0.0) {
        return (out, moved, mouth);
    }
    // each approach: its points, arcs and box
    struct Ap { l: Vec<[f64; 2]>, z: Vec<f64>, d: Vec<f64>, arc: Vec<f64>, bx: [f64; 4] }
    let mut aps: Vec<Ap> = Vec::with_capacity(na);
    for q in 0..na {
        let (i0, i1) = (astarts[q], astarts[q + 1]);
        let l: Vec<[f64; 2]> = (i0..i1).map(|k| [axy[2 * k], axy[2 * k + 1]]).collect();
        let mut arc = vec![0.0f64; l.len()];
        for k in 1..l.len() { arc[k] = arc[k - 1] + dist(l[k - 1], l[k]); }
        let mut bx = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        for v in &l {
            bx = [bx[0].min(v[0]), bx[1].min(v[1]), bx[2].max(v[0]), bx[3].max(v[1])];
        }
        aps.push(Ap { l, z: az[i0..i1].to_vec(), d: ad[i0..i1].to_vec(), arc, bx });
    }
    let half = join_m / 2.0;
    let wide = wide_m.max(join_m);
    let pad = wide + INSIDE_M;
    // a vertex against an approach: (lateral distance, the approach's height, its cut, arc) there, None: not beside it
    let at = |ap: &Ap, v: [f64; 2], tx: f64, ty: f64, tl: f64, reach: f64| -> Option<(f64, f64, f64, f64)> {
        if ap.l.len() < 2 || v[0] < ap.bx[0] - pad || v[0] > ap.bx[2] + pad || v[1] < ap.bx[1] - pad
            || v[1] > ap.bx[3] + pad { return None; }
        let (d, k, t, t0, _q) = nearest(&ap.l, v)?;
        if k == ap.l.len() - 2 && t0 > 1.0 { return None; }        // (past its outer end)
        let (a, b) = (ap.l[k], ap.l[k + 1]);
        let sl = dist(a, b);
        if (((b[0] - a[0]) * tx + (b[1] - a[1]) * ty) / (sl * tl)).abs() < cos_par { return None; }
        if k == 0 && t0 < 0.0 {
            // (inside the tube: beside the floor's line out of the portal, straight on)
            let din = -t0 * sl;
            if din > INSIDE_M { return None; }
            let lat = (d * d - din * din).max(0.0).sqrt();
            if lat > reach { return None; }
            return Some((lat, ap.z[0] + t0 * (ap.z[1] - ap.z[0]), ap.d[0], 0.0));
        }
        if d > reach { return None; }
        Some((d, ap.z[k] + t * (ap.z[k + 1] - ap.z[k]), ap.d[k] + t * (ap.d[k + 1] - ap.d[k]), ap.arc[k] + t * sl))
    };
    for (q, mv) in moved.iter_mut().enumerate() {
        let (i0, i1) = (pstarts[q], pstarts[q + 1]);
        if i1 < i0 + 2 { continue; }
        let dir = |j: usize| -> (f64, f64, f64) {
            let (u0, u1) = (if j > i0 { j - 1 } else { j }, if j + 1 < i1 { j + 1 } else { j });
            let (tx, ty) = (pxy[2 * u1] - pxy[2 * u0], pxy[2 * u1 + 1] - pxy[2 * u0 + 1]);
            (tx, ty, (tx * tx + ty * ty).sqrt())
        };
        // the approaches this plan lies on somewhere
        let on: Vec<bool> = aps.iter().map(|ap| (i0..i1).any(|j| {
            let v = [pxy[2 * j], pxy[2 * j + 1]];
            let (tx, ty, tl) = dir(j);
            v[0].is_finite() && v[1].is_finite() && tl > 0.0 && at(ap, v, tx, ty, tl, half).is_some()
        })).collect();
        if !on.iter().any(|&b| b) { continue; }
        // (beside an approach with a room of its own: only where the two carriageways have none beside each other)
        let wides: Vec<f64> = (0..na).map(|a| match room {
            Some((own, plan)) if own[a] > 0.0 => (own[a] + plan[q]).clamp(join_m, wide),
            _ => wide,
        }).collect();
        for j in i0..i1 {
            let v = [pxy[2 * j], pxy[2 * j + 1]];
            if !v[0].is_finite() || !v[1].is_finite() || !pz[j].is_finite() { continue; }
            let (tx, ty, tl) = dir(j);
            if !(tl > 0.0) { continue; }
            let mut best: Option<(f64, f64, f64)> = None;   // (how much it holds the vertex, its height by it, mouth)
            for (a, ((ap, &mine), &wide)) in aps.iter().zip(&on).zip(&wides).enumerate() {
                if !mine { continue; }
                let Some((d, za, cut, arc)) = at(ap, v, tx, ty, tl, wide) else { continue };
                let total = *ap.arc.last().unwrap();
                let bl = match blends {
                    Some(b) => b[a].min(total),
                    None => blend_m.min(if total < short_m { 0.25 * total } else { total }),
                }.max(1e-9);
                let wa = 1.0 - smooth((arc - (total - bl)) / bl);
                let wl = 1.0 - smooth((d - half) / half);                       // (on the line: its height)
                let ww = 1.0 - smooth((d - half) / (wide - half).max(1e-9));    // (beside it: its cut)
                let beside = pz[j] + ww * cut.min(0.0);
                let nz = pz[j] + wa * (wl * za + (1.0 - wl) * beside - pz[j]);
                let hold = wa * ww;
                // (how near the mouth on the approach's own line: 1 for MOUTH_FULL_M out of the portal, 0 from MOUTH_END_M)
                let nm = wl * (1.0 - smooth((arc - MOUTH_FULL_M) / (MOUTH_END_M - MOUTH_FULL_M)));
                if hold > 0.0 && best.is_none_or(|b| hold > b.0) { best = Some((hold, nz, nm)); }
            }
            if let Some((_, nz, nm)) = best {
                mouth[j] = nm;
                if (nz - pz[j]).abs() > 1e-6 {
                    out[j] = nz;
                    *mv = true;
                }
            }
        }
    }
    (out, moved, mouth)
}

/// A chain's free end that lies in another chain's carriageway, away from that chain's own ends: a lane joining a bore
/// inside the tunnel (a 61 m service slip merging into the Burnley Tunnel's westbound bore 60 m in from its portal: the
/// map splits neither there, so the slip's inner end read as a portal of its own, and its floor as a tunnel's of its
/// own on the ground over the bore's box). Per end (two per chain: its first sample's, its last's): [the other chain,
/// its sample nearest the end], or [-1, -1]. An end is joined when its point lies within half[b] + extra of chain b's
/// line, its nearest sample there at least `skip` samples from both of b's ends; of several chains the nearest (to the
/// mm), then the first. xy: flat [x0, y0, ...] of every chain's samples; starts: n + 1 offsets; free: per end.
pub fn mid_joins(xy: &[f64], starts: &[usize], half: &[f64], free: &[bool], extra: f64, skip: usize) -> Vec<[i64; 2]> {
    let nb = half.len();
    let mut out = vec![[-1i64, -1i64]; 2 * nb];
    if starts.len() != nb + 1 || free.len() != 2 * nb || starts.windows(2).any(|w| w[1] < w[0])
        || xy.len() != 2 * starts[nb] {
        return out;
    }
    let pt = |k: usize| [xy[2 * k], xy[2 * k + 1]];
    for a in 0..nb {
        if starts[a + 1] < starts[a] + 2 { continue; }
        for e in 0..2 {
            if !free[2 * a + e] { continue; }
            let p = pt(if e == 0 { starts[a] } else { starts[a + 1] - 1 });
            let mut best: Option<(i64, usize, usize)> = None;      // (mm, chain, sample)
            for b in 0..nb {
                let (i0, i1) = (starts[b], starts[b + 1]);
                if b == a || i1 < i0 + 2 * skip + 2 { continue; }
                let l: Vec<[f64; 2]> = (i0..i1).map(pt).collect();
                let Some((d, k, t, _t0, _q)) = nearest(&l, p) else { continue };
                if d > half[b] + extra { continue; }
                let at = if t >= 0.5 { k + 1 } else { k };
                if at < skip || at + skip >= l.len() { continue; }
                let mm = (d * 1000.0).round() as i64;
                if best.is_none_or(|x| mm < x.0) { best = Some((mm, b, at)); }
            }
            if let Some((_, b, at)) = best { out[2 * a + e] = [b as i64, at as i64]; }
        }
    }
    out
}

/// mid_joins for Python: flat [chain, sample] per end (-1, -1: none).
#[pyfunction]
pub fn tunnel_mid_joins<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                             half: PyReadonlyArray1<'py, f64>, free: PyReadonlyArray1<'py, bool>, extra: f64,
                             skip: usize) -> Bound<'py, PyArray1<i64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let got = mid_joins(xy.as_slice().unwrap(), &st, half.as_slice().unwrap(), free.as_slice().unwrap(), extra, skip);
    got.iter().flat_map(|v| v.iter().copied()).collect::<Vec<i64>>().into_pyarray(py)
}

fn lines_of(xy: &[f64], starts: &[i64]) -> Vec<Vec<[f64; 2]>> {
    let mut lines = Vec::with_capacity(starts.len().saturating_sub(1));
    for w in starts.windows(2) {
        let (i0, i1) = (w[0].max(0) as usize, w[1].max(0) as usize);
        let mut l = Vec::new();
        if i1 >= i0 && 2 * i1 <= xy.len() {
            for k in i0..i1 {
                let v = [xy[2 * k], xy[2 * k + 1]];
                if v[0].is_finite() && v[1].is_finite() { l.push(v); }
            }
        }
        lines.push(l);
    }
    lines
}

/// approach_lines for Python: portals flat [px, py, ox, oy, step] each; xy flat, starts n + 1 offsets (points) of the
/// ground lines. Returns (the approaches' samples flat, k + 1 offsets in samples).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_approach_lines<'py>(py: Python<'py>, portals: PyReadonlyArray1<'py, f64>, xy: PyReadonlyArray1<'py, f64>,
                                  starts: PyReadonlyArray1<'py, i64>, reach: f64, join_m: f64, node_m: f64,
                                  cos_par: f64) -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>) {
    let pr: Vec<[f64; 5]> = portals.as_slice().unwrap().chunks_exact(5).map(|c| [c[0], c[1], c[2], c[3], c[4]]).collect();
    let lines = lines_of(xy.as_slice().unwrap(), starts.as_slice().unwrap());
    let got = approach_lines(&pr, &lines, reach, join_m, node_m, cos_par);
    let mut flat = Vec::new();
    let mut offs = vec![0i64];
    for l in &got {
        for v in l { flat.extend_from_slice(v); }
        offs.push(offs.last().unwrap() + l.len() as i64);
    }
    (flat.into_pyarray(py), offs.into_pyarray(py))
}

/// tunnel_approach_lines with the lines each approach follows (approach_walks): (the approaches' samples flat, k + 1
/// offsets in samples, rows [approach, line, from this many m from its portal, to this many]).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn tunnel_approach_walks<'py>(py: Python<'py>, portals: PyReadonlyArray1<'py, f64>, xy: PyReadonlyArray1<'py, f64>,
                                  starts: PyReadonlyArray1<'py, i64>, reach: f64, join_m: f64, node_m: f64, cos_par: f64)
                                  -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<f64>>)> {
    let pr: Vec<[f64; 5]> = portals.as_slice()?.chunks_exact(5).map(|c| [c[0], c[1], c[2], c[3], c[4]]).collect();
    let lines = lines_of(xy.as_slice()?, starts.as_slice()?);
    let (mut flat, mut offs, mut rows) = (Vec::new(), vec![0i64], Vec::new());
    for (n, (l, walked)) in approach_walks(&pr, &lines, reach, join_m, node_m, cos_par).iter().enumerate() {
        flat.extend(l.iter().flatten().copied());
        offs.push(flat.len() as i64 / 2);
        rows.extend(walked.iter().flat_map(|&(k, a, b)| [n as f64, k as f64, a, b]));
    }
    let rows = numpy::ndarray::Array2::from_shape_vec((rows.len() / 4, 4), rows)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok((flat.into_pyarray(py), offs.into_pyarray(py), rows.into_pyarray(py)))
}

/// The other roads that leave a tunnel's portal: where the road forks right at its mouth, approach_lines follows one arm
/// (the straightest) and the other kept the hill's height at the portal they share, a step of metres across both.
/// portals: [px, py, ox, oy, _] each; ways: the approach found for each (approach_lines); lines: the ground roads. An
/// arm: a line with an end within join m of the portal that leads away within acos(cos) of the way out and, `apart` m
/// along, stands off the approach's line and every arm before it by more than `off`: the straightest first, whatever the
/// order of the lines (that is the order of the map cells a call read). Returns (portal, its direction there, a unit
/// vector). Pure.
pub fn portal_arms(portals: &[[f64; 5]], ways: &[Vec<[f64; 2]>], lines: &[Vec<[f64; 2]>], join: f64, cos: f64,
                   apart: f64, off: f64) -> Vec<(usize, [f64; 2])> {
    let mut out = Vec::new();
    for (n, (pr, way)) in portals.iter().zip(ways).enumerate() {
        let (p, ol) = ([pr[0], pr[1]], (pr[2] * pr[2] + pr[3] * pr[3]).sqrt());
        if !(ol > 0.0) || way.is_empty() { continue; }
        let mut main = vec![p];
        main.extend_from_slice(way);
        let (mut taken, mut found) = (vec![main], Vec::new());
        for l in lines.iter().filter(|l| l.len() >= 2) {
            for e in 0..2 {
                let at = |k: usize| if e == 0 { l[k] } else { l[l.len() - 1 - k] };
                if dist(at(0), p) > join { continue; }
                // (the point `apart` m along the line; a shorter one is no arm: its own road goes on from it)
                let (mut left, mut q) = (apart, None);
                for k in 1..l.len() {
                    let (a, b) = (at(k - 1), at(k));
                    let sl = dist(a, b);
                    if sl >= left && sl > 0.0 {
                        let t = left / sl;
                        q = Some([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]);
                        break;
                    }
                    left -= sl;
                }
                let Some(q) = q else { continue };
                let run = dist(q, at(0));
                if !(run > 0.0) { continue; }
                let d = [(q[0] - at(0)[0]) / run, (q[1] - at(0)[1]) / run];
                let ahead = d[0] * pr[2] + d[1] * pr[3];
                if ahead >= cos * ol { found.push((ahead, q, d)); }
            }
        }
        found.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1[0].total_cmp(&b.1[0])).then(a.1[1].total_cmp(&b.1[1])));
        for (_, q, d) in found {
            if taken.iter().any(|w| nearest(w, q).is_some_and(|b| b.0 <= off)) { continue; }
            out.push((n, d));
            taken.push(vec![p, q]);
        }
    }
    out
}

/// portal_arms for Python: portals flat [px, py, ox, oy, step] each, the approaches' and the lines' points flat with
/// their offsets; flat [portal, dx, dy] each.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_portal_arms<'py>(py: Python<'py>, portals: PyReadonlyArray1<'py, f64>, ways: PyReadonlyArray1<'py, f64>,
                               wstarts: PyReadonlyArray1<'py, i64>, xy: PyReadonlyArray1<'py, f64>,
                               starts: PyReadonlyArray1<'py, i64>, join: f64, cos: f64, apart: f64, off: f64)
                               -> PyResult<Bound<'py, PyArray1<f64>>> {
    let pr: Vec<[f64; 5]> = portals.as_slice()?.chunks_exact(5).map(|c| [c[0], c[1], c[2], c[3], c[4]]).collect();
    let (ways, lines) = (lines_of(ways.as_slice()?, wstarts.as_slice()?), lines_of(xy.as_slice()?, starts.as_slice()?));
    if ways.len() != pr.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_portal_arms: the approaches do not fit the portals"));
    }
    let got = portal_arms(&pr, &ways, &lines, join, cos, apart, off);
    Ok(got.iter().flat_map(|&(n, d)| [n as f64, d[0], d[1]]).collect::<Vec<f64>>().into_pyarray(py))
}

/// Heights z along an arm of a forked approach (arc d from the portal) from the portal's own height z0 on: no steeper
/// away from it than `grade`. Both arms start where the tunnel's road ends. Pure.
pub fn arm_heights(d: &[f64], z: &[f64], z0: f64, grade: f64) -> Vec<f64> {
    d.iter().zip(z).map(|(&d, &z)| z.clamp(z0 - grade * d, z0 + grade * d)).collect()
}

/// The line that goes on from a tunnel's end p along way (its way out, a unit vector): the one with an end within reach m
/// of p that leads away along it (cos at least; over its first reach m), the nearest: (line, 0 its first point or 1 its
/// last). None: none does. Pure.
pub fn deck_ahead(p: [f64; 2], way: [f64; 2], lines: &[Vec<[f64; 2]>], reach: f64, cos: f64) -> Option<(usize, usize)> {
    let dist = |a: [f64; 2], b: [f64; 2]| ((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1])).sqrt();
    let mut best: Option<(f64, usize, usize)> = None;
    for (i, l) in lines.iter().enumerate().filter(|(_, l)| l.len() >= 2) {
        for e in 0..2 {
            let at = |k: usize| if e == 0 { l[k] } else { l[l.len() - 1 - k] };
            let far = |k: usize| dist(at(k), at(0));
            let k = (1..l.len()).find(|&k| far(k) >= reach).unwrap_or(l.len() - 1);
            let (off, run) = (dist(at(0), p), far(k));
            let along = (at(k)[0] - at(0)[0]) * way[0] + (at(k)[1] - at(0)[1]) * way[1];
            if off <= reach && run > 0.0 && along >= cos * run && best.is_none_or(|b| off < b.0) {
                best = Some((off, i, e));
            }
        }
    }
    best.map(|b| (b.1, b.2))
}

/// The ground g along a tunnel (arc s) with the brow before a portal onto a bridge up at the bridge's road z: end 0 the
/// first point, 1 the last; from there in, up to reach m, to the first point where the ground is as high as z. The hill
/// ends short of the bridge there, and a floor held under that brow came out metres under the bridge. Pure.
pub fn brow_up(s: &[f64], g: &mut [f64], end: usize, z: f64, reach: f64) {
    let n = g.len();
    let at = |k: usize| if end == 0 { k } else { n - 1 - k };
    for k in 0..n {
        let i = at(k);
        if (s[i] - s[at(0)]).abs() > reach || k > 0 && g[i] >= z {
            break;
        }
        g[i] = z;
    }
}

/// brow_up for Python: g in place.
#[pyfunction]
pub fn tunnel_brow_up(s: PyReadonlyArray1<'_, f64>, mut g: PyReadwriteArray1<'_, f64>, end: usize, z: f64, reach: f64) -> PyResult<()> {
    let (s, g) = (s.as_slice()?, g.as_slice_mut()?);
    if s.len() != g.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_brow_up: arrays do not fit"));
    }
    brow_up(s, g, end, z, reach);
    Ok(())
}

/// deck_ahead for Python: xy flat, line i its points offs[i]..offs[i + 1]; (-1, 0) for none.
#[pyfunction]
pub fn tunnel_deck_ahead(p: [f64; 2], way: [f64; 2], xy: PyReadonlyArray1<'_, f64>, offs: PyReadonlyArray1<'_, i64>,
                         reach: f64, cos: f64) -> PyResult<(i64, i64)> {
    let (xy, offs) = (xy.as_slice()?, offs.as_slice()?);
    if offs.windows(2).any(|w| w[0] < 0 || w[1] < w[0]) || offs.last().is_some_and(|&n| n as usize * 2 != xy.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_deck_ahead: arrays do not fit"));
    }
    let lines: Vec<Vec<[f64; 2]>> = offs.windows(2)
        .map(|w| (w[0] as usize..w[1] as usize).map(|k| [xy[2 * k], xy[2 * k + 1]]).collect()).collect();
    Ok(deck_ahead(p, way, &lines, reach, cos).map_or((-1, 0), |(i, e)| (i as i64, e as i64)))
}

/// profile_bounds for Python: (target, weight, lower, upper, old); a ValueError on arrays that do not fit.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn tunnel_profile_bounds<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, g: PyReadonlyArray1<'py, f64>,
                                  wet: PyReadonlyArray1<'py, bool>, n0: usize, n1: usize, pin0: f64, pin1: f64,
                                  prm: PyReadonlyArray1<'py, f64>)
                                  -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>,
                                               Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>,
                                               Bound<'py, PyArray1<bool>>)> {
    let got = profile_bounds(s.as_slice()?, g.as_slice()?, wet.as_slice()?, n0, n1, [pin0, pin1], prm.as_slice()?)
        .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("tunnel_profile_bounds: arrays do not fit"))?;
    Ok((got.0.into_pyarray(py), got.1.into_pyarray(py), got.2.into_pyarray(py), got.3.into_pyarray(py),
        got.4.into_pyarray(py)))
}

/// approach_apply for Python: (the plans' new heights, per plan whether it moved, per vertex how near a mouth).
#[pyfunction]
#[pyo3(signature = (pxy, pz, pstarts, axy, az, ad, astarts, join_m, cos_par, blend_m, wide_m, room=None, short_m=0.0, blends=None))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_approach_apply<'py>(py: Python<'py>, pxy: PyReadonlyArray1<'py, f64>, pz: PyReadonlyArray1<'py, f64>,
                                  pstarts: PyReadonlyArray1<'py, i64>, axy: PyReadonlyArray1<'py, f64>,
                                  az: PyReadonlyArray1<'py, f64>, ad: PyReadonlyArray1<'py, f64>,
                                  astarts: PyReadonlyArray1<'py, i64>, join_m: f64, cos_par: f64, blend_m: f64,
                                  wide_m: f64, room: Option<(PyReadonlyArray1<'py, f64>, PyReadonlyArray1<'py, f64>)>,
                                  short_m: f64, blends: Option<PyReadonlyArray1<'py, f64>>)
                                  -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<bool>>, Bound<'py, PyArray1<f64>>)> {
    let ps: Vec<usize> = pstarts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let as_: Vec<usize> = astarts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let room = room.map(|(a, b)| (a.as_array().to_vec(), b.as_array().to_vec())).filter(|(a, b)| {
        a.len() + 1 == as_.len() && b.len() + 1 == ps.len()
    });
    let blends = blends.map(|b| b.as_array().to_vec());
    if blends.as_ref().is_some_and(|b| b.len() + 1 != as_.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_approach_apply: blends do not fit"));
    }
    let (z, m, n) = approach_apply(pxy.as_slice().unwrap(), pz.as_slice().unwrap(), &ps, axy.as_slice().unwrap(),
                                   az.as_slice().unwrap(), ad.as_slice().unwrap(), &as_, join_m, cos_par, blend_m,
                                   wide_m, room.as_ref().map(|(a, b)| (&a[..], &b[..])), short_m, blends.as_deref());
    Ok((z.into_pyarray(py), m.into_pyarray(py), n.into_pyarray(py)))
}

/// approach_blends for Python: tunnels flat [x0, y0, ...], line i its points tstarts[i]..tstarts[i + 1].
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_approach_blends<'py>(py: Python<'py>, axy: PyReadonlyArray1<'py, f64>, az: PyReadonlyArray1<'py, f64>,
                                   ad: PyReadonlyArray1<'py, f64>, astarts: PyReadonlyArray1<'py, i64>,
                                   tunnels: PyReadonlyArray1<'py, f64>, tstarts: PyReadonlyArray1<'py, i64>, blend_m: f64,
                                   grade: f64, step_m: f64, join_m: f64, cos_par: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (axy, az, ad, st) = (axy.as_slice()?, az.as_slice()?, ad.as_slice()?, astarts.as_slice()?);
    let (txy, ts) = (tunnels.as_slice()?, tstarts.as_slice()?);
    let fits = |s: &[i64], n: usize| s.first() == Some(&0) && s.windows(2).all(|w| w[1] >= w[0]) && s.last() == Some(&(n as i64));
    if axy.len() != 2 * ad.len() || az.len() != ad.len() || txy.len() % 2 != 0 || !fits(st, ad.len()) || !fits(ts, txy.len() / 2) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_approach_blends: arrays do not fit"));
    }
    let st: Vec<usize> = st.iter().map(|&v| v as usize).collect();
    Ok(approach_blends(axy, az, ad, &st, &lines_of(txy, ts), blend_m, grade, step_m, join_m, cos_par).into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_other_arm_of_a_fork_at_a_portal() {
        // (Prague: a slip road and the main road part right at its mouth)
        let straight = vec![[0.0, 0.0], [60.0, 0.0]];
        let arm = vec![[40.0, 30.0], [10.0, 7.5], [0.0, 0.0]];         // (mapped towards the portal)
        let back = vec![[0.0, 0.0], [-30.0, 5.0]];                     // (over the tunnel)
        let passing = vec![[0.0, -40.0], [0.0, 40.0]];
        let copy = vec![[0.0, 0.0], [30.0, 0.4]];
        let lines = vec![straight, arm, back, passing, copy];
        let pr = [[0.0, 0.0, 2.0, 0.0, 5.0]];
        let ways = approach_lines(&pr, &lines, 50.0, 2.0, 1.0, 0.866);
        let got = portal_arms(&pr, &ways, &lines, 2.0, 0.5, 10.0, 1.5);
        assert_eq!(got.len(), 1);
        assert_eq!(got[0].0, 0);
        assert!((got[0].1[0] - 0.8).abs() < 1e-9 && (got[0].1[1] - 0.6).abs() < 1e-9);
        assert!(portal_arms(&pr, &[Vec::new()], &lines, 2.0, 0.5, 10.0, 1.5).is_empty());
        // (a second copy of the arm, a little off it: the same one of the two in any order of the lines)
        let mut lines = lines;
        lines.push(vec![[0.0, 0.0], [40.0, 31.0]]);
        let one = portal_arms(&pr, &ways, &lines, 2.0, 0.5, 10.0, 1.5);
        lines.reverse();
        assert_eq!(one, portal_arms(&pr, &ways, &lines, 2.0, 0.5, 10.0, 1.5));
        assert_eq!(one, got);
    }

    #[test]
    fn an_arm_starts_at_the_portal() {
        let z = arm_heights(&[0.0, 5.0, 10.0, 50.0], &[208.0, 201.9, 200.0, 201.0], 201.0, 0.1);
        for (a, b) in z.iter().zip([201.0, 201.5, 200.0, 201.0]) { assert!((a - b).abs() < 1e-9); }
    }

    #[test]
    fn a_brow_before_a_bridge() {
        // (the Fort Pitt Tunnel's upper road: 242 m just before a bridge at 248)
        let (s, mut g) = ([0.0, 4.0, 8.0, 12.0, 16.0], [257.0, 252.0, 246.8, 242.2, 241.6]);
        let mut back = [241.6, 242.2, 246.8, 252.0, 257.0];
        brow_up(&s, &mut g, 1, 247.7, 20.0);
        brow_up(&s, &mut back, 0, 247.7, 5.0);
        assert_eq!(g, [257.0, 252.0, 247.7, 247.7, 247.7]);
        assert_eq!(back, [247.7, 247.7, 246.8, 252.0, 257.0]);
        // (a bridge under the ground there: that end alone)
        let mut low = [250.0; 5];
        brow_up(&s, &mut low, 0, 247.7, 20.0);
        assert_eq!(low, [247.7, 250.0, 250.0, 250.0, 250.0]);
    }

    #[test]
    fn the_bridge_a_tunnel_ends_at() {
        let out = [1.0, 0.0];
        let (on, back) = (vec![[4.0, 1.0], [30.0, 2.0], [90.0, 2.0]], vec![[60.0, -2.0], [3.0, -1.0]]);
        let (far, across) = (vec![[12.0, 0.0], [60.0, 0.0]], vec![[1.0, 0.0], [1.0, 40.0]]);
        let behind = vec![[1.0, 0.0], [-40.0, 0.0]];
        let run = |l: &[&Vec<[f64; 2]>]| deck_ahead([0.0, 0.0], out, &l.iter().map(|v| (*v).clone()).collect::<Vec<_>>(), 8.0, 0.9);
        assert_eq!(run(&[&far, &across, &behind, &on]), Some((3, 0)));
        assert_eq!(run(&[&on, &back]), Some((1, 1)));      // (the nearer, drawn towards the tunnel)
        assert_eq!(run(&[&far, &across, &behind]), None);
    }

    #[test]
    fn a_short_gap_between_two_tunnels_is_held_to_its_last_quarter() {
        // (a road 2 m over the open cut's line, by the lids' heights at its ends, 19 m long)
        let xy: Vec<f64> = (0..20).flat_map(|i| [i as f64, 0.0]).collect();
        let (road, line, cut) = (vec![2.0; 20], vec![0.0; 20], vec![-2.0; 20]);
        let run = |short: f64| approach_apply(&xy, &road, &[0, 20], &xy, &line, &cut, &[0, 20], 3.0, 0.866, 48.0, 14.0, None, short, None).0;
        let (was, now) = (run(0.0), run(40.0));
        assert!(was[10] > 0.9 && now[..14].iter().all(|z| z.abs() < 1e-9) && now[19] > 1.9, "{was:?} {now:?}");
        // (an approach of 40 m or more: as before)
        assert_eq!(run(19.0), was);
        // (or as many metres as it is told)
        let told = |m: f64| approach_apply(&xy, &road, &[0, 20], &xy, &line, &cut, &[0, 20], 3.0, 0.866, 48.0, 14.0, None, 0.0, Some(&[m])).0;
        assert_eq!((told(4.75), told(48.0)), (now, was));
    }

    #[test]
    fn a_short_approach_goes_back_late_only_near_its_road_or_at_a_tunnel() {
        let line = |n: usize| (0..n).flat_map(|i| [4.0 * i as f64, 0.0]).collect::<Vec<f64>>();
        // (a level cut out of a bank 6 m over it at the portal, the road falling to `end` over it at its other end)
        let run = |n: usize, end: f64, t: &[Vec<[f64; 2]>]| {
            let ad: Vec<f64> = (0..n).map(|i| -end - (6.0 - 1.5 * i as f64).max(0.0)).collect();
            approach_blends(&line(n), &vec![0.0; n], &ad, &[0, n], t, 48.0, 0.1, 4.0, 1.0, 0.866)[0]
        };
        assert_eq!((run(13, 3.0, &[]), run(31, 3.0, &[])), (48.0, 48.0));       // (48 m and longer)
        assert_eq!((run(11, 0.9, &[]), run(11, 1.1, &[])), (10.0, 40.0));       // (the grade over its last 10 m)
        assert_eq!(run(5, 0.9, &[]), 16.0);
        // (the same 0.9 m under a level road, no bank to come back to)
        assert_eq!(approach_blends(&line(11), &[0.0; 11], &[-0.9; 11], &[0, 11], &[], 48.0, 0.1, 4.0, 1.0, 0.866), [40.0]);
        // a tunnel that goes on from its end at 40 m, either way round; not one beside it, across it, further on, or its own
        let on = vec![[42.0, 0.5], [90.0, 0.5]];
        let back: Vec<[f64; 2]> = on.iter().rev().copied().collect();
        for t in [on, back] { assert_eq!(run(11, 3.0, &[t]), 10.0); }
        let others = [vec![[42.0, 3.0], [90.0, 3.0]], vec![[42.0, 0.0], [42.0, 50.0]], vec![[47.0, 0.0], [90.0, 0.0]],
                      vec![[0.0, 0.0], [-90.0, 0.0]], vec![[40.0, 0.0]]];
        assert_eq!(run(11, 3.0, &others), 40.0);
    }
}
