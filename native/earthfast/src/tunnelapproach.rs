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

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

const MIN_RUN_M: f64 = 0.5;         // m of a line left the walk's way for the walk to take it
const MOUTH_FULL_M: f64 = 12.0;     // m out of a portal along its approach a plan's vertex is wholly "at the mouth" ...
const MOUTH_END_M: f64 = 36.0;      // ... and not at all from here (approach_apply's third answer)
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
    let mut out = Vec::with_capacity(portals.len());
    for pr in portals {
        let (p, step) = ([pr[0], pr[1]], pr[4]);
        let ol = (pr[2] * pr[2] + pr[3] * pr[3]).sqrt();
        if !(ol > 0.0) || !(step > 0.0) || !p[0].is_finite() || !p[1].is_finite() {
            out.push(Vec::new());
            continue;
        }
        let mut dir = [pr[2] / ol, pr[3] / ol];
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
            let before = dir;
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
        out.push(pts);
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

type RoadEnds = ([bool; 2], f64); // abutments and the carriageway half-width
type Runout = (Vec<[f64; 2]>, Vec<RoadEnds>);

/// At a short dry underpass the first junction can be closer than the normal hand-back
/// blend. Restoring the old junction level there undoes the solve (metres in one road
/// sample). Carry the cut along the actual arms instead, ending at their original grade.
/// An intersection in plan is not a link: only common ground ends at the same level join.
#[allow(clippy::too_many_arguments)]
fn carry_cut(xy: &[f64], old: &[f64], starts: &[usize], roads: &[RoadEnds],
             z: &mut [f64], moved: &mut [bool], origin: [f64; 2], next: [f64; 2],
             level: f64, next_z: f64, limits: [f64; 2]) {
    const JOIN: f64 = 0.5;
    let [class, kmh] = limits;
    let grade = roadsys::prof::grade_for_speed(class, kmh);
    let span = dist(origin, next);
    if grade <= 0. || span < 1e-6 { return; }
    let initial = ((next_z - level) / span).clamp(-grade, grade);
    let curve = roadsys::prof::comfort_curvature(kmh).min(0.008);
    let run = (grade - initial) / curve;
    let at = |i: usize| [xy[2 * i], xy[2 * i + 1]];
    let vertex = |p: usize, side: usize| if side == 0 { starts[p] } else { starts[p + 1] - 1 };
    let mut queue = std::collections::VecDeque::new();
    for p in 0..moved.len() {
        if starts[p + 1] < starts[p] + 2 { continue; }
        for side in 0..2 {
            let i = vertex(p, side);
            let a = at(i);
            if dist(a, origin) > JOIN || old[i] <= level { continue; }
            let b = at(if side == 0 { i + 1 } else { i - 1 });
            let dot = (b[0] - a[0]) * (next[0] - origin[0]) + (b[1] - a[1]) * (next[1] - origin[1]);
            if !roads[p].0[side] && dot > 0.85 * span * dist(a, b) { queue.push_back((p, side, 0., 0., false)); }
        }
    }
    if queue.is_empty() { return; }
    let mut visited = vec![[f64::INFINITY; 2]; moved.len()];
    let mut arms = Vec::new();
    while let Some((p, side, base, flat, crossed)) = queue.pop_front() {
        if base >= visited[p][side] { continue; }
        visited[p][side] = base;
        let mut i = vertex(p, side);
        let last = vertex(p, 1 - side);
        arms.clear();
        if !roads[p].0[1 - side] {
            for q in 0..moved.len() {
                if q == p || starts[q + 1] < starts[q] + 2 { continue; }
                for end in 0..2 {
                    let j = vertex(q, end);
                    if !roads[q].0[end] && (old[j] - old[last]).abs() <= 0.3 && dist(at(last), at(j)) <= JOIN {
                        arms.push((q, end));
                    }
                }
            }
        }
        // At the first fork the main road holds its height across its full width.
        // Climbing right to the node left half a metre to climb at the painted
        // edge. Give every arm the same short level table. A tile cut has just
        // one continuation and consumes none of the available run.
        let table = if !crossed && arms.len() > 1 {
            arms.iter().map(|&(q, _)| roads[q].1).fold(roads[p].1, f64::max)
        } else { 0. };
        let mut travelled = 0.;
        loop {
            if i == last && roads[p].0[1 - side] { break; }
            let remaining = if table > 0. { (table - dist(at(i), at(last))).max(0.) } else { 0. };
            let s = base + (travelled - flat - remaining).max(0.);
            let u = s.min(run);
            let cap = level + (initial + 0.5 * curve * u) * u + grade * (s - u);
            if s > 0. && cap >= old[i] { break; }
            if cap < z[i] { z[i] = cap; moved[p] = true; }
            if i == last {
                for &(q, end) in &arms {
                    if s < visited[q][end] {
                        queue.push_back((q, end, s, table.max(flat - travelled), crossed || table > 0.));
                    }
                }
                break;
            }
            let j = if side == 0 { i + 1 } else { i - 1 };
            travelled += dist(at(i), at(j));
            i = j;
        }
    }
}

/// The grading plans handed the solved approaches: each approach a line from its portal outward (axy flat [x0, y0,
/// ...], az its solved heights in the plans' datum, ad the solved height less the road's own there (the cut, <= 0),
/// astarts m + 1 offsets). A plan's vertex within join_m of an approach's line, the plan running within cos_par of it
/// there, takes the approach's height at its nearest point: wholly within join_m / 2 of the line and up to blend_m
/// short of the approach's outer end, eased back to the plan's own height over the last blend_m (where the solve was
/// already drawn to the road's own surface: profile_bounds' w_end). A plan that lies on the approach somewhere (a
/// vertex within join_m / 2 of it) and draws away from it (a slip road, the other branch of a fork at the portal) is
/// lowered beside it too: by the approach's cut at the nearest point, less and less out to wide_m from its line
/// (a branch climbed out of the cut within join_m of the line: a 0.85 m ledge 2 m out of the Burnley Tunnel's
/// west mouth). A vertex up to INSIDE_M inside the tube takes the floor's own line out of the portal. Of several
/// approaches the one that holds the vertex most (then the first). pxy / pz / pstarts: the plans likewise. Returns
/// the new heights, per plan whether it moved, and per vertex how near the mouth it lies on an approach's own line
/// (1 .. 0 over MOUTH_FULL_M .. MOUTH_END_M: the grading widens the plan's core there to the tunnel's floor).
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn approach_apply(pxy: &[f64], pz: &[f64], pstarts: &[usize], axy: &[f64], az: &[f64], ad: &[f64],
                      astarts: &[usize], join_m: f64, cos_par: f64, blend_m: f64, wide_m: f64,
                      runout: Option<&Runout>)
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
        for j in i0..i1 {
            let v = [pxy[2 * j], pxy[2 * j + 1]];
            if !v[0].is_finite() || !v[1].is_finite() || !pz[j].is_finite() { continue; }
            let (tx, ty, tl) = dir(j);
            if !(tl > 0.0) { continue; }
            let mut best: Option<(f64, f64, f64)> = None;   // (how much it holds the vertex, its height by it, mouth)
            for (ap, &mine) in aps.iter().zip(&on) {
                if !mine { continue; }
                let Some((d, za, cut, arc)) = at(ap, v, tx, ty, tl, wide) else { continue };
                let total = *ap.arc.last().unwrap();
                let bl = blend_m.min(total).max(1e-9);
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
    if let Some((limits, protected)) = runout {
        for (ap, &lim) in aps.iter().zip(limits) {
            if lim[0] > 0. && ap.l.len() >= 2 && ap.d[0] < 0. {
                carry_cut(pxy, pz, pstarts, protected, &mut out, &mut moved, ap.l[0], ap.l[1], ap.z[0], ap.z[1], lim);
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
#[pyo3(signature = (pxy, pz, pstarts, axy, az, ad, astarts, join_m, cos_par, blend_m, wide_m, runout=None))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_approach_apply<'py>(py: Python<'py>, pxy: PyReadonlyArray1<'py, f64>, pz: PyReadonlyArray1<'py, f64>,
                                  pstarts: PyReadonlyArray1<'py, i64>, axy: PyReadonlyArray1<'py, f64>,
                                  az: PyReadonlyArray1<'py, f64>, ad: PyReadonlyArray1<'py, f64>,
                                  astarts: PyReadonlyArray1<'py, i64>, join_m: f64, cos_par: f64, blend_m: f64,
                                  wide_m: f64, runout: Option<Runout>)
                                  -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<bool>>, Bound<'py, PyArray1<f64>>)> {
    let ps: Vec<usize> = pstarts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let as_: Vec<usize> = astarts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    if let Some((limits, protected)) = &runout {
        if limits.len() + 1 != as_.len() || protected.len() + 1 != ps.len() {
            return Err(pyo3::exceptions::PyValueError::new_err("one limit per approach and one pair of ends per road"));
        }
    }
    let (z, m, n) = approach_apply(pxy.as_slice().unwrap(), pz.as_slice().unwrap(), &ps, axy.as_slice().unwrap(),
                                   az.as_slice().unwrap(), ad.as_slice().unwrap(), &as_, join_m, cos_par, blend_m,
                                   wide_m, runout.as_ref());
    Ok((z.into_pyarray(py), m.into_pyarray(py), n.into_pyarray(py)))
}
