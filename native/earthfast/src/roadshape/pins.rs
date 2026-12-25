//! Road revamp v2 phase P3b (earthfast 521, BNE_ROADSHAPE=profile): the joint profile's approach ground into the graded
//! ground (server/grading.py's second stage, grading.PROFILE_PINS, _Planner.apply).
//!
//! profile_pin_field: per point, the change the joint solve made to the approach ground it lies on (roadshape._built's
//! pins: an approach member's knots, the solve's change dz there, its fade w along it (1 near its abutment, 0 at its
//! reach), its height today h, its road's half width), added to the first stage's graded height there:
//! - each member weighs a point by its distance d to the member's line (the foot clamped to the line: past its first
//!   knot, under the deck end, the distance grows from that knot): 1 within the half width, a smoothstep to 0 at
//!   half + taper (the plans' transition back to the ground, grading.T_MAX), times a height gate: 1 while the point's
//!   graded height is within gate0 of the member's height today at the foot, a smoothstep to 0 at gate1 (a road at
//!   another level beside or over the approach, a ramp's embankment, keeps its own ground), times its fade at the foot
//!   (another chain's approach faded out at this abutment gives way to this one's);
//! - the change at a point: (sum a^32 dz / sum a^32) x max w over the members, a a member's share: w with its distance
//!   weight a smoothstep from 1 on its line to 0 at half + taper (one member: w dz; twins side by side: their mean
//!   midway; on a member's line another whose half width covers it gives way; times its share along it, 1 at its
//!   abutment and less away from it: a ground road between two chains is each one's near its own abutment; 523),
//!   dz linear between the member's knots at the foot; nearest segment per member
//!   (ties: the lower segment). On the member's line, away from other members, the graded height today plus dz: the
//!   solve's height exactly.
//! Pure, basic IEEE operations and sqrt only (no FMA, no libm), fixed loop order: the same on every platform.
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub const PIN_PARAMS: usize = 3;
const FLAT_EDGE_M: f64 = 2.0;       // m past the road's edge its raised ground is back to the slope under it
const HOLD_EDGE_M: f64 = 1.5;       // m past a dug road's edge the ground of the road leading onto a deck over it is whole again
const HOLD_SIDE_M: f64 = 4.0;       // m past that road's own edge its ground is held no longer
const GIVE_MAX_M: f64 = 2.0;         // m a raised road's edge gives way at most to a road beside it whose own width reaches over it:
const GIVE_SHARE: f64 = 0.4;         // its shoulder, and no more than this share of its half width
const SEAT_M: f64 = 1.5;            // m along the road either side of its deck's end its abutment's top reaches
const SEAT_CLEAR_M: f64 = 0.5;      // m past a lower road's edge that top keeps off
const BESIDE_COS: f64 = 0.9;        // a road runs beside a raised one: their directions within ~25 degrees
const JOIN_UP_M: f64 = 0.3;         // m: ... and does not leave it where that one is raised by more than this: their lines closer
const JOIN_NEAR_M: [f64; 2] = [20.0, 30.0];    // than its half width within this of the point (a road that joins it comes up with it) ...
const JOIN_FADE_M: f64 = 2.0;       // ... m past that half width it no longer does
const HOLD_LOW_M: [f64; 2] = [0.5, 1.5];    // m its own profile may lie under its ground: held in full / not (one that joins the dug road goes down with it)

#[derive(Clone)]
pub struct Pin {
    pub xy: Vec<[f64; 2]>,
    pub dz: Vec<f64>,
    pub h: Vec<f64>,
    pub w: Vec<f64>,
    pub sh: Vec<f64>,       // (its share along it: 1 at its abutment, less away from it, 523)
    pub half: f64,
    pub flat: Vec<f64>,     // (per knot, or empty: 0) 1 where the ground takes the road's height over its whole width
    pub hold: Vec<f64>,     // (per knot, or empty: 0) 1 where the road runs onto its own deck: no other road's dig there
    pub lo: [f64; 2],
    pub hi: [f64; 2],
}

pub fn pin(xy: Vec<[f64; 2]>, dz: Vec<f64>, h: Vec<f64>, w: Vec<f64>, sh: Vec<f64>, half: f64) -> Pin {
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    for p in &xy {
        for d in 0..2 {
            if p[d] < lo[d] {
                lo[d] = p[d];
            }
            if p[d] > hi[d] {
                hi[d] = p[d];
            }
        }
    }
    Pin { xy, dz, h, w, sh, half, flat: Vec::new(), hold: Vec::new(), lo, hi }
}

fn smooth(f: f64) -> f64 {
    let f = f.max(0.0).min(1.0);
    f * f * (3.0 - 2.0 * f)
}

/// How far (0 - 1) the ground at p is that of a road running onto its own deck (hold lines: dz their profile against
/// their ground). Beside the line only: past its end is the opening under the deck.
fn held(p: &[f64; 2], pins: &[Pin]) -> f64 {
    let mut keep = 0.0f64;
    for q in pins.iter().filter(|q| !q.hold.is_empty()) {
        let reach = q.half + HOLD_SIDE_M;
        if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
            continue;
        }
        let last = q.xy.len().saturating_sub(2);
        let (mut best, mut k) = (f64::INFINITY, 0.0f64);
        for j in 0..q.xy.len().saturating_sub(1) {
            let (s0, s1) = (q.xy[j], q.xy[j + 1]);
            let (ex, ey) = (s1[0] - s0[0], s1[1] - s0[1]);
            let l2 = ex * ex + ey * ey;
            if !(l2 > 1e-12) {
                continue;
            }
            let t0 = ((p[0] - s0[0]) * ex + (p[1] - s0[1]) * ey) / l2;
            let t = t0.max(0.0).min(1.0);
            let (fx, fy) = (s0[0] + t * ex - p[0], s0[1] + t * ey - p[1]);
            let d = (fx * fx + fy * fy).sqrt();
            if d < best {
                best = d;
                let under = -(q.dz[j] + t * (q.dz[j + 1] - q.dz[j]));
                let out = (j == 0 && t0 < 0.0) || (j == last && t0 > 1.0);
                k = if out { 0.0 } else {
                    (q.hold[j] + t * (q.hold[j + 1] - q.hold[j])).max(0.0).min(1.0)
                        * smooth(1.0 - (under - HOLD_LOW_M[0]) / (HOLD_LOW_M[1] - HOLD_LOW_M[0]))
                };
            }
        }
        if best < reach {
            keep = keep.max(k * smooth(1.0 - (best - q.half) / HOLD_SIDE_M));
        }
    }
    keep
}

/// The ground's height at a deck's end for p where p lies within SEAT_M of the end of a line running onto its own deck (hold > 0 there), on
/// the road or under the deck's first metre, over the ground z there by more than the pins take for a slope (gate0): the
/// top of its abutment. The ground's lattice squares the end line cuts have corners under the deck; with those left on
/// the slope down to the street below, the ground fell away before the deck began, a slot 1.5 m deep and 0.5 m wide
/// across the lanes (Pittsburgh, GitHub #1457). Not on another, lower road's own surface.
fn abutment(p: &[f64; 2], z: f64, pins: &[Pin], prm: &[f64]) -> Option<f64> {
    let (gate0, datum) = (prm[1], prm.get(3).copied().unwrap_or(0.0));
    let mut top: Option<f64> = None;
    for q in pins.iter().filter(|q| !q.hold.is_empty() && q.xy.len() > 1) {
        let m = q.xy.len();
        for (a, b) in [(0, 1), (m - 1, m - 2)] {
            if !(q.hold[a] > 0.5) { continue; }
            let (d0, d1) = (p[0] - q.xy[a][0], p[1] - q.xy[a][1]);
            let (ex, ey) = (q.xy[a][0] - q.xy[b][0], q.xy[a][1] - q.xy[b][1]);
            let l = (ex * ex + ey * ey).sqrt();
            if !(l > 1e-6) || !((d0 * ex + d1 * ey).abs() / l <= SEAT_M) || !((d0 * ey - d1 * ex).abs() / l <= q.half) { continue; }
            // (its ground at the end itself, with the change the pins make there)
            let h = q.h[a] + pin_changes(&[q.xy[a]], &[q.h[a] - datum], pins, prm)[0];
            if h - z > gate0 && top.map_or(true, |t| h > t) { top = Some(h); }
        }
    }
    let h = top?;
    let on = |q: &Pin| -> bool {
        let reach = q.half + SEAT_CLEAR_M;
        q.xy.windows(2).enumerate().any(|(j, w)| {
            let (ex, ey) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
            let l2 = ex * ex + ey * ey;
            let t = if l2 > 1e-12 { (((p[0] - w[0][0]) * ex + (p[1] - w[0][1]) * ey) / l2).max(0.0).min(1.0) } else { 0.0 };
            let (fx, fy) = (w[0][0] + t * ex - p[0], w[0][1] + t * ey - p[1]);
            fx * fx + fy * fy < reach * reach && q.h[j] + t * (q.h[j + 1] - q.h[j]) < h - gate0
        })
    };
    if pins.iter().any(on) { None } else { Some(h) }
}

/// One line's part in a point's change, before its fade: its own change dz, its weights (w over its road, share between
/// the lines, and that along it), its fade, its foot there and the direction; up: how far it raises its ground to its road; the distance
/// from it (d) and to its side (side: past its end from where it would go on), its road's half width; pin: which line.
struct Near { pin: usize, dz: f64, w: f64, share: f64, along: f64, fade: f64, foot: [f64; 2], dir: [f64; 2], up: f64, d: f64, side: f64, half: f64 }

/// How far (0 - 1) a line's road running along a raised one keeps its ground beside it. A line's fade is the end of its
/// own change, not of its road: faded out beside a ramp's embankment, that one's side slope (12 m) ran on over the
/// motorway's lanes, 1.3 m high (GitHub #1785). Up to the raised road's edge it is that road's ground. Past
/// the raised road's end (under its deck) a road that runs on beside its line keeps its ground there too; the raised
/// road's own next piece does not, the slope down from the end is on it. Nor does a line that lies on a raised road,
/// whichever it is: one road between two bridges has a line of each, and the one that does not raise it, kept beside the
/// next carriageway, took 3 m off the approach the other one raises (GitHub #514).
fn kept_beside(i: usize, near: &[Near], p: &[f64; 2], pins: &[Pin]) -> f64 {
    let mut keep = 0.0f64;
    for (k, r) in near.iter().enumerate() {
        if k != i && r.up > 0.0 { keep = keep.max(r.up * past_edge(&near[i], r)); }
    }
    // (on another raised road's own part it is that one's ground, whichever raised road it is kept beside)
    for (k, r) in near.iter().enumerate() {
        if k != i && r.up > 0.0 && r.d < r.half { keep *= 1.0 - r.up * (1.0 - past_edge(&near[i], r)); }
    }
    if keep > 0.0 { keep * apart(i, near, p, pins) } else { 0.0 }
}

/// How far (0 - 1) a point is past the edge of raised road r, for the road n beside it.
fn past_edge(n: &Near, r: &Near) -> f64 {
    if (r.dir[0] * n.dir[0] + r.dir[1] * n.dir[1]).abs() < BESIDE_COS {
        return 0.0;
    }
    let off = ((n.foot[0] - r.foot[0]) * r.dir[1] - (n.foot[1] - r.foot[1]) * r.dir[0]).abs();
    // (the two roads' widths may lie over each other in the map, shoulder on lane: each gives way by half of that)
    let edge = r.half - ((r.half + n.half - off) * 0.5).max(0.0).min(GIVE_MAX_M).min(GIVE_SHARE * r.half);
    smooth((r.side - edge) / HOLD_EDGE_M).max(smooth((r.d - edge) / HOLD_EDGE_M) * smooth(off / r.half.max(1.0)))
}

/// How far (0 - 1) line i joins none of the raised ones.
fn apart(i: usize, near: &[Near], p: &[f64; 2], pins: &[Pin]) -> f64 {
    let mut out = 1.0;
    for r in near.iter().enumerate().filter(|(k, r)| *k != i && r.up > 0.0).map(|(_, r)| r) {
        if !(out > 0.0) {
            break;
        }
        out *= 1.0 - joined(p, &pins[near[i].pin], &pins[r.pin]);
    }
    out
}

/// How much (0 - 1) of raised road r there is at p: none on the road beside it that keeps its ground, past r's edge.
/// Shared by the distance from their lines, a wide motorway's outer lane was the narrow ramp's ground, that line being
/// the nearer (GitHub #1785).
fn part_left(r: usize, near: &[Near], p: &[f64; 2], pins: &[Pin]) -> f64 {
    let mut own = 0.0f64;
    for (i, n) in near.iter().enumerate() {
        if i == r || n.up > 0.0 { continue; }
        let k = past_edge(n, &near[r]) * smooth((n.half - n.d) / HOLD_EDGE_M);
        if k > own { own = own.max(k * apart(i, near, p, pins)); }
    }
    1.0 - own
}

/// How far (0 - 1) a line joins a raised one near p: it lies on that one's road where that is raised already.
fn joined(p: &[f64; 2], line: &Pin, raised: &Pin) -> f64 {
    let mut out = 0.0f64;
    for (j, v) in raised.xy.iter().enumerate() {
        let (dx, dy) = (v[0] - p[0], v[1] - p[1]);
        let far = (dx * dx + dy * dy).sqrt();
        if !(far < JOIN_NEAR_M[1]) || !(raised.dz[j] > JOIN_UP_M) || raised.flat.get(j).map_or(true, |&f| !(f > 0.0)) {
            continue;
        }
        let mut best = f64::INFINITY;
        for w in line.xy.windows(2) {
            let (ex, ey) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
            let l2 = ex * ex + ey * ey;
            let t = if l2 > 1e-12 { (((v[0] - w[0][0]) * ex + (v[1] - w[0][1]) * ey) / l2).max(0.0).min(1.0) } else { 0.0 };
            let (fx, fy) = (w[0][0] + t * ex - v[0], w[0][1] + t * ey - v[1]);
            best = best.min((fx * fx + fy * fy).sqrt());
        }
        out = out.max(smooth(1.0 - (best - raised.half) / JOIN_FADE_M) * smooth((JOIN_NEAR_M[1] - far) / (JOIN_NEAR_M[1] - JOIN_NEAR_M[0])));
    }
    out
}

/// The change per point (xy, its first-stage graded height z) from the pins. prm: taper (m), gate0, gate1 (m).
pub fn field_core(pts: &[[f64; 2]], z: &[f64], pins: &[Pin], prm: &[f64]) -> Vec<f64> {
    let mut out = pin_changes(pts, z, pins, prm);
    let datum = prm.get(3).copied().unwrap_or(0.0);
    for (v, p) in pts.iter().enumerate() {
        if let Some(h) = abutment(p, z[v] + datum + out[v], pins, prm) { out[v] = h - z[v] - datum; }
    }
    out
}

fn pin_changes(pts: &[[f64; 2]], z: &[f64], pins: &[Pin], prm: &[f64]) -> Vec<f64> {
    let (taper, gate0, gate1) = (prm[0], prm[1], prm[2]);
    let mut out = vec![0.0f64; pts.len()];
    let mut near: Vec<Near> = Vec::new();
    for (v, p) in pts.iter().enumerate() {
        near.clear();
        let (mut sw2, mut swdz, mut wmax) = (0.0f64, 0.0f64, 0.0f64);
        let mut edge = f64::INFINITY;       // (m past the nearest dug road's edge)
        for (pin, q) in pins.iter().enumerate() {
            let reach = q.half + taper;
            if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
                continue;
            }
            let m = q.xy.len();
            let (mut best, mut bdz, mut bh, mut bw, mut bs, mut bf) = (f64::INFINITY, 0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let (mut foot, mut dir, mut side) = ([0.0f64; 2], [0.0f64; 2], f64::INFINITY);
            for j in 0..m.saturating_sub(1) {
                let (s0, s1) = (q.xy[j], q.xy[j + 1]);
                let (ex, ey) = (s1[0] - s0[0], s1[1] - s0[1]);
                let l2 = ex * ex + ey * ey;
                let t = if l2 > 1e-12 { (((p[0] - s0[0]) * ex + (p[1] - s0[1]) * ey) / l2).max(0.0).min(1.0) } else { 0.0 };
                let (fx, fy) = (s0[0] + t * ex - p[0], s0[1] + t * ey - p[1]);
                let d = (fx * fx + fy * fy).sqrt();
                if d < best {
                    best = d;
                    foot = [s0[0] + t * ex, s0[1] + t * ey];
                    let l = l2.sqrt();
                    dir = if l > 1e-6 { [ex / l, ey / l] } else { [0.0; 2] };
                    // (past the line's end: how far to the side of where it would go on)
                    side = if (j == 0 && t <= 0.0) || (j + 2 == m && t >= 1.0) {
                        (fx * dir[1] - fy * dir[0]).abs()
                    } else { d };
                    bdz = q.dz[j] + t * (q.dz[j + 1] - q.dz[j]);
                    bh = q.h[j] + t * (q.h[j + 1] - q.h[j]);
                    bw = q.w[j] + t * (q.w[j + 1] - q.w[j]);
                    bs = q.sh[j] + t * (q.sh[j + 1] - q.sh[j]);
                    if !q.flat.is_empty() { bf = q.flat[j] + t * (q.flat[j + 1] - q.flat[j]); }
                }
            }
            if !(best < reach) {
                continue;
            }
            let wl = if best <= q.half { 1.0 } else { smooth(1.0 - (best - q.half) / taper) };
            // The robust solve publishes a target surface. The first-stage
            // terrain can have a step between two sampled pin heights. Keep
            // plausible crossfall away from the centre, and place the centre
            // at its target even between stations. Compare like lift datums.
            let residual = z[v] + prm.get(3).copied().unwrap_or(0.) - bh;
            // (only over the road itself: past its edge a neighbour's lanes have a crossfall of their own)
            let up = if bdz > 0.0 { bf.max(0.0).min(1.0) * bw.max(0.0).min(1.0) } else { 0.0 };
            let (flat, dug) = (bf, bdz);
            let bf = bf.max(0.0).min(1.0) * smooth(1.0 - (best - q.half) / FLAT_EDGE_M);
            if prm.len() == 4 {
                // (raised to the road on ground that is a slope of its own (GitHub #514): what that slope has across
                // the road is no crossfall. It left the raised ground 2 to 15 cm under the deck it leads onto)
                let crossfall = 0.08 * best * (1.0 - bf);
                bdz += residual.clamp(-crossfall, crossfall) - residual;
            } else if bf > 0.0 {
                bdz -= bf * residual;
            }
            // (lowered to its road (GitHub #1457: a bank the plans raised too high): no ground beside it goes under it)
            if flat > 0.0 && bdz < 0.0 {
                bdz = bdz.max((dug - residual).min(0.0));
            }
            let dh = residual.abs();
            let wg = if dh <= gate0 { 1.0 } else { smooth(1.0 - (dh - gate0) / (gate1 - gate0)) };
            if wl * wg * bw.max(0.0).min(1.0) > 0.0 && bdz < 0.0 {
                edge = edge.min(best - q.half);
            }
            near.push(Near { pin, dz: bdz, w: wl * wg, share: smooth(1.0 - best / reach) * wg, along: bs.max(0.0).min(1.0),
                             fade: bw.max(0.0).min(1.0), foot, dir, up, d: best, side, half: q.half });
        }
        let raised = near.iter().any(|n| n.up > 0.0);
        for (i, n) in near.iter().enumerate() {
            // (kept beside a raised road: in full, with the change its fade leaves it)
            let k = if raised && n.up <= 0.0 { kept_beside(i, &near, p, pins) } else { 0.0 };
            let left = if n.up > 0.0 { part_left(i, &near, p, pins) } else { 1.0 };
            let (fade, along, dz) = if k > 0.0 {
                let f = n.fade + (1.0 - n.fade) * k;
                (f, n.along + (1.0 - n.along) * k, n.dz * (n.fade / f))
            } else {
                (n.fade, n.along, n.dz)
            };
            let w = n.w * fade * left;
            if !(w > 0.0) {
                continue;
            }
            // (w^8: the nearer road all but alone, a ramp 10 m off with its own change no longer pulls this
            // one's (Ottawa t4: 0.4 m); twins side by side, equal, still their mean. The share by the distance
            // from the line itself, not flat over the half width (P3c, earthfast 523): on its own line a member
            // all but alone though another's wide deck covers it (Nordschleife A: a 14 m and an 8 m deck 7 m
            // apart, each line given the mean of both changes, 0.2 m off))
            // (and by its share along it: one ground road between two chains' abutments, an approach of each,
            // is each one's near its own abutment: Ottawa t4, the mean of both pulled 0.3 m off at 25 m)
            let wa = n.share * fade * along * left;
            let w2 = wa * wa;
            let w8 = (w2 * w2) * (w2 * w2);
            // (a^32: a wide deck's approach 5 m off, a = 0.87, gave way too little at the I-95: 1.5 m)
            let w8 = (w8 * w8) * (w8 * w8);
            sw2 += w8;
            swdz += w8 * dz;
            if w > wmax {
                wmax = w;
            }
        }
        if sw2 > 0.0 {
            out[v] = swdz / sw2 * wmax;
            // (a dug road's side slope, 12 m of it, ran on into the road over it past the ends of that road's bridge: a
            // gap up to 5 m deep between the bridge and its approach, GitHub #1700. That road's ground stands up to the
            // dug road's edge, as an abutment does)
            if out[v] < 0.0 && edge > 0.0 {
                out[v] *= 1.0 - held(p, pins) * smooth(edge / HOLD_EDGE_M);
            }
        }
    }
    out
}

fn check_off(off: &[i64], n: usize) -> bool {
    !off.is_empty() && off[0] == 0 && off[off.len() - 1] as usize == n && off.windows(2).all(|w| w[0] <= w[1])
}

/// profile_pin_field(points (n, 2), their graded heights (n,), pin knots (m, 2), pin offsets, pin dz (m,), pin heights
/// today (m,), pin fades (m,), pin shares (m,), pin half widths, params, flat (m,) or None, hold (m,)
/// or None) -> the change per point (n,):
/// see the module's notes.
#[pyfunction]
#[pyo3(signature = (pxy, pz, qxy, qoff, qdz, qh, qw, qs, qhalf, params, qflat = None, qhold = None))]
pub fn profile_pin_field<'py>(py: Python<'py>, pxy: PyReadonlyArray2<'py, f64>, pz: PyReadonlyArray1<'py, f64>,
                              qxy: PyReadonlyArray2<'py, f64>, qoff: Vec<i64>, qdz: PyReadonlyArray1<'py, f64>,
                              qh: PyReadonlyArray1<'py, f64>, qw: PyReadonlyArray1<'py, f64>, qs: PyReadonlyArray1<'py, f64>,
                              qhalf: Vec<f64>,
                              params: Vec<f64>, qflat: Option<PyReadonlyArray1<'py, f64>>,
                              qhold: Option<PyReadonlyArray1<'py, f64>>)
                              -> PyResult<Vec<f64>> {
    let (pxy, pz, qxy, qdz, qh, qw, qs) = (pxy.as_array(), pz.as_array(), qxy.as_array(), qdz.as_array(),
                                           qh.as_array(), qw.as_array(), qs.as_array());
    if pxy.ncols() != 2 || qxy.ncols() != 2 || pz.len() != pxy.nrows() || !check_off(&qoff, qxy.nrows())
        || qhalf.len() + 1 != qoff.len() || qdz.len() != qxy.nrows() || qh.len() != qxy.nrows() || qw.len() != qxy.nrows()
        || qs.len() != qxy.nrows() || qflat.iter().chain(&qhold).any(|f| f.as_array().len() != qxy.nrows())
        || !(PIN_PARAMS..=PIN_PARAMS + 2).contains(&params.len()) || !(params[0] > 0.0) || !(params[2] > params[1]) {
        return Err(PyValueError::new_err("profile_pin_field: bad shapes"));
    }
    let pts: Vec<[f64; 2]> = (0..pxy.nrows()).map(|k| [pxy[[k, 0]], pxy[[k, 1]]]).collect();
    let z: Vec<f64> = pz.iter().copied().collect();
    let pins: Vec<Pin> = (0..qhalf.len()).map(|i| {
        let r = qoff[i] as usize..qoff[i + 1] as usize;
        // (params: a fourth, the points' datum against the pins', asks for the robust solve's crossfall; a fifth: only that)
        let flat = qflat.as_ref().map(|f| r.clone().map(|k| f.as_array()[k]).collect()).unwrap_or_default();
        // (a line that holds nothing anywhere is no hold line)
        let hold: Vec<f64> = qhold.as_ref().map(|f| r.clone().map(|k| f.as_array()[k]).collect()).unwrap_or_default();
        let hold = if hold.iter().any(|&h| h > 0.0) { hold } else { Vec::new() };
        Pin { flat, hold, ..pin(r.clone().map(|k| [qxy[[k, 0]], qxy[[k, 1]]]).collect(), r.clone().map(|k| qdz[k]).collect(),
            r.clone().map(|k| qh[k]).collect(), r.clone().map(|k| qw[k]).collect(), r.map(|k| qs[k]).collect(), qhalf[i]) }
    }).collect();
    Ok(py.detach(|| field_core(&pts, &z, &pins, &params)))
}

#[cfg(test)]
mod tests {
    use super::*;

    const PRM: [f64; 3] = [12.0, 1.0, 3.0];

    #[test]
    fn on_line_exact_tapered_beside_gated_above() {
        let q = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![2.0, 2.0], vec![10.0, 10.0], vec![1.0, 0.0], vec![1.0, 1.0], 5.0);
        let pts = [[50.0, 0.0], [50.0, 11.0], [50.0, 30.0], [50.0, 2.0], [-6.0, 0.0]];
        let z = [10.0, 10.0, 10.0, 17.0, 10.0];
        let got = field_core(&pts, &z, &[q], &PRM);
        assert!((got[0] - 1.0).abs() < 1e-12);         // (on the line: its dz)
        assert!(got[1] > 0.0 && got[1] < 1.0);         // (in the taper)
        assert_eq!(got[2], 0.0);                       // (past it)
        assert_eq!(got[3], 0.0);                       // (a road 7 m over the approach: its own)
        assert!(got[4] > 0.0 && got[4] < 2.0);         // (behind the first knot, under the deck end: tapered)
    }

    #[test]
    fn a_raised_approach_is_level_across() {
        // (the ground under it falls 7 % across: the road's height kept as crossfall, or, raised, level)
        let mut q = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![5.0, 5.0], vec![10.0, 10.0], vec![1.0, 1.0], vec![1.0, 1.0], 8.0);
        let (pts, z) = ([[50.0, 6.0], [50.0, -6.0]], [9.58, 10.42]);
        let got = field_core(&pts, &z, &[pin(q.xy.clone(), q.dz.clone(), q.h.clone(), q.w.clone(), q.sh.clone(), 8.0)], &[12.0, 1.0, 3.0, 0.0]);
        assert!((z[0] + got[0] - 14.58).abs() < 1e-9 && (z[1] + got[1] - 15.42).abs() < 1e-9);
        q.flat = vec![1.0, 1.0];
        let got = field_core(&pts, &z, &[q], &[12.0, 1.0, 3.0, 0.0]);
        assert!((z[0] + got[0] - 15.0).abs() < 1e-9 && (z[1] + got[1] - 15.0).abs() < 1e-9);
        // (a road beside it, 2 m and more past its edge, is moved as without it)
        let mut b = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![5.0, 5.0], vec![10.0, 10.0], vec![1.0, 1.0], vec![1.0, 1.0], 8.0);
        let far = |b: &[Pin]| field_core(&[[50.0, 10.5]], &[9.3], b, &[12.0, 1.0, 3.0, 0.0, 0.0])[0];
        let plain = far(std::slice::from_ref(&b));
        b.flat = vec![1.0, 1.0];
        assert_eq!(far(&[b]), plain);
    }

    #[test]
    fn a_dig_stops_at_the_road_onto_the_deck_over_it() {
        // (a road along y dug 5 m, half 5 m; another at x = 0 crosses it on a deck from y = -5 to 5, its ground runs end there)
        let two = |a: [f64; 2], b: [f64; 2], dz: f64, w: f64, half: f64| pin(vec![a, b], vec![dz; 2], vec![10.0; 2], vec![w; 2], vec![1.0; 2], half);
        let low = || two([0.0, -50.0], [0.0, 50.0], -5.0, 1.0, 5.0);
        let over = |dz: f64| Pin { hold: vec![1.0, 1.0], ..two([5.0, 0.0], [60.0, 0.0], dz, 0.0, 6.0) };
        let at = |x: f64, y: f64, pins: &[Pin]| field_core(&[[x, y]], &[10.0], pins, &PRM)[0];
        assert!(at(8.0, 0.0, &[low()]) < -3.0);                                 // (the dug road's slope alone)
        assert_eq!(at(8.0, 0.0, &[low(), over(0.0)]), 0.0);                     // (whole again on the road above)
        assert_eq!(at(7.0, 5.0, &[low(), over(0.0)]), 0.0);                     // (over its whole width)
        assert_eq!(at(4.0, 0.0, &[low(), over(0.0)]), -5.0);                    // (under the deck: dug)
        assert_eq!(at(8.0, 12.0, &[low(), over(0.0)]), at(8.0, 12.0, &[low()]));   // (beside that road: the slope)
        assert_eq!(at(8.0, 0.0, &[low(), over(-5.0)]), at(8.0, 0.0, &[low()]));    // (one that goes down with it)
        assert_eq!(at(20.0, 0.0, &[over(0.0)]), 0.0);                           // (alone it changes nothing)
        // (a raise is no dig: left)
        let up = two([0.0, -50.0], [0.0, 50.0], 2.0, 1.0, 5.0);
        assert!(at(8.0, 0.0, &[up, over(0.0)]) > 1.0);
    }

    #[test]
    fn a_raised_ramp_ends_at_the_road_beside_it() {
        // (GitHub #1785: a ramp raised 3 m along x; a motorway beside it, 11 m off, half 4 m, whose own change has faded out)
        let line = |y: f64, x: [f64; 2], dz: f64, w: f64, up: f64| Pin { flat: vec![up; 2],
            ..pin(vec![[x[0], y], [x[1], y]], vec![dz; 2], vec![10.0; 2], vec![w; 2], vec![1.0; 2], 4.0) };
        let ramp = || line(0.0, [0.0, 100.0], 3.0, 1.0, 1.0);
        let at = |x: f64, y: f64, pins: &[Pin]| field_core(&[[x, y]], &[10.0], pins, &PRM)[0];
        let (full, gone) = (line(11.0, [-50.0, 150.0], -0.2, 1.0, 0.0), line(11.0, [-50.0, 150.0], -0.2, 0.0, 0.0));
        assert!(at(50.0, 8.0, &[ramp()]) > 1.0);                                    // (the slope alone)
        for x in [50.0, -3.0] {                                                     // (beside it, and past the ramp's end)
            assert!((at(x, 11.0, &[ramp(), full.clone()]) + 0.2).abs() < 0.01);
            assert!(at(x, 11.0, &[ramp(), gone.clone()]).abs() < 0.01);             // (its own ground, whatever its fade)
            assert!(at(x, 8.0, &[ramp(), gone.clone()]).abs() < 0.1);               // (up to its edge)
        }
        // (past the ramp's end, under its deck, over the motorway's near lane: its ground, as with its own change)
        assert!((at(-8.0, 4.0, &[ramp(), full.clone()]) - at(-8.0, 4.0, &[ramp(), gone.clone()])).abs() < 0.25);
        assert!(at(-8.0, 4.0, &[ramp()]) > at(-8.0, 4.0, &[ramp(), gone.clone()]) + 0.2);
        assert_eq!(at(50.0, 0.0, &[ramp(), gone.clone()]), 3.0);                    // (the ramp: raised)
        assert_eq!(at(50.0, 4.0, &[ramp(), gone.clone()]), 3.0);                    // (over its whole width)
        assert_eq!(at(50.0, 11.0, &[gone]), 0.0);                                   // (alone it changes nothing)
        // (the ramp's own road going on past its end, faded: the slope down to it stays)
        let on = line(0.0, [-50.0, 0.0], 0.0, 0.0, 0.0);
        assert_eq!(at(-3.0, 0.0, &[ramp(), on]), at(-3.0, 0.0, &[ramp()]));
        // (a street that meets the ramp from the side: as before)
        let street = pin(vec![[50.0, 4.0], [50.0, 60.0]], vec![0.0; 2], vec![10.0; 2], vec![0.0; 2], vec![1.0; 2], 4.0);
        assert_eq!(at(50.0, 8.0, &[ramp(), street]), at(50.0, 8.0, &[ramp()]));
        // (a street that leaves the ramp where it is raised: as before, no step across it, GitHub #1744)
        let leaves = Pin { ..pin(vec![[40.0, 0.0], [100.0, 24.0]], vec![0.0; 2], vec![10.0; 2], vec![0.0; 2], vec![0.1; 2], 4.0) };
        let fine = || Pin { flat: vec![1.0; 51], ..pin((0..51).map(|k| [2.0 * k as f64, 0.0]).collect(), vec![3.0; 51],
                                                       vec![10.0; 51], vec![1.0; 51], vec![1.0; 51], 4.0) };
        for x in 0..10 {
            let (x, y) = (50.0 + x as f64, 4.0 + 0.4 * x as f64);
            assert_eq!(at(x, y, &[fine(), leaves.clone()]), at(x, y, &[fine()]));
        }
        // (two raised carriageways side by side, one with a second line that leaves it as it is: raised all the same, #514)
        let twin = || Pin { flat: vec![1.0; 51], ..pin((0..51).map(|k| [2.0 * k as f64, 11.0]).collect(), vec![3.0; 51],
                                                       vec![10.0; 51], vec![1.0; 51], vec![1.0; 51], 4.0) };
        let second = line(11.0, [0.0, 100.0], 0.0, 0.0, 0.0);
        assert_eq!(at(50.0, 11.0, &[fine(), twin(), second.clone()]), at(50.0, 11.0, &[fine(), twin()]));
        assert!(at(50.0, 11.0, &[fine(), second]).abs() < 0.01);
        // (one that takes little share along it keeps its ground all the same)
        let small = Pin { sh: vec![0.1; 2], ..full.clone() };
        assert!((at(50.0, 11.0, &[ramp(), small]) + 0.2).abs() < 0.01);
        // (a dig beside it is no raise: as before)
        let dug = || line(0.0, [0.0, 100.0], -3.0, 1.0, 1.0);
        let gone = line(11.0, [-50.0, 150.0], -0.2, 0.0, 0.0);
        assert_eq!(at(50.0, 8.0, &[dug(), gone]), at(50.0, 8.0, &[dug()]));
    }

    #[test]
    fn the_ground_reaches_under_the_decks_end() {
        // (GitHub #1457: a road along x onto its deck, whose end line is skew to the lattice; the ground falls 6 m within
        // a metre of the end to a street 9.6 m on, half 7.6 m)
        let road = || Pin { hold: vec![0.0, 1.0], ..pin(vec![[-60.0, 0.0], [0.0, 0.0]], vec![0.0; 2], vec![10.0; 2], vec![0.0; 2], vec![0.0; 2], 6.0) };
        let street = |x: f64| pin(vec![[x, -80.0], [x, 80.0]], vec![0.0; 2], vec![4.0; 2], vec![0.0; 2], vec![0.0; 2], 7.6);
        let at = |x: f64, y: f64, z: f64, pins: &[Pin]| z + field_core(&[[x, y]], &[z], pins, &PRM)[0];
        for y in [-5.0, 0.0, 5.0] { for x in [-0.4, 0.4, 1.3] { assert!((at(x, y, 5.0, &[road(), street(9.6)]) - 10.0).abs() < 1e-9, "{x} {y}"); } }
        assert_eq!(at(2.0, 0.0, 4.0, &[road(), street(9.6)]), 4.0, "under the deck");
        assert_eq!(at(0.4, 7.0, 4.0, &[road(), street(9.6)]), 4.0, "beside it");
        assert_eq!(at(1.3, 0.0, 4.0, &[road(), street(8.0)]), 4.0, "the street's own");
        assert_eq!(at(0.4, 0.0, 9.5, &[road(), street(9.6)]), 9.5, "a slope the pins leave");
        // (no line of a road onto a deck: the ground as it lies)
        let plain = pin(vec![[-60.0, 0.0], [0.0, 0.0]], vec![0.0; 2], vec![10.0; 2], vec![0.0; 2], vec![0.0; 2], 6.0);
        assert_eq!(at(0.4, 0.0, 5.0, &[plain, street(9.6)]), 5.0);
    }

    #[test]
    fn a_bank_raised_too_high_comes_down_to_its_road() {
        // (GitHub #1457: the plans raised a ramp's approach to 14.0, its road is at 10; the ground beside the bank is at 9)
        let ramp = || Pin { flat: vec![1.0; 2], ..pin(vec![[0.0, 0.0], [60.0, 0.0]], vec![-4.0; 2], vec![14.0; 2], vec![1.0; 2], vec![1.0; 2], 3.0) };
        let at = |y: f64, z: f64| z + field_core(&[[30.0, y]], &[z], &[ramp()], &PRM)[0];
        assert!((at(0.0, 14.0) - 10.0).abs() < 1e-9 && (at(2.5, 13.5) - 10.0).abs() < 1e-9);
        for (y, z) in [(3.5, 11.5), (4.5, 11.2), (7.0, 11.5)] { let v = at(y, z); assert!(v <= z && v >= 10.0 - 1e-9, "{y} {v}"); }
        for y in [3.5, 6.0, 10.0] { assert_eq!(at(y, 9.0), 9.0, "{y}"); }       // (no pit beside it)
    }

    #[test]
    fn a_ramps_shoulder_gives_way_to_the_lane_it_lies_on() {
        // (GitHub #1785: a ramp, half 4.15 m, raised 3 m; the motorway's line 13.6 m off, half 13 m: their widths lie
        // 3.55 m over each other, the ramp's bank in the motorway's outer lane, which reaches 10 m from its line)
        let ramp = || Pin { flat: vec![1.0; 2], ..pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![3.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.15) };
        let motorway = |half: f64| pin(vec![[-50.0, 13.6], [150.0, 13.6]], vec![0.0; 2], vec![10.0; 2], vec![0.0; 2], vec![1.0; 2], half);
        let at = |y: f64, pins: &[Pin]| field_core(&[[50.0, y]], &[10.0], pins, &PRM)[0];
        for y in [4.1, 5.0, 6.0, 8.0] { assert!(at(y, &[ramp(), motorway(13.0)]).abs() < 0.05, "{y}"); }     // (the outer lane)
        for y in [-4.0, 0.0, 2.4] { assert!((at(y, &[ramp(), motorway(13.0)]) - 3.0).abs() < 1e-9, "{y}"); }              // (the ramp's own)
        // (widths that do not meet: the ramp's whole, and its slope down to the other's edge)
        assert!((at(4.1, &[ramp(), motorway(8.0)]) - 3.0).abs() < 1e-9);
        // (a third road raised beside the ramp, itself in the motorway's width: none of its ground is lost to the pair)
        let second = || Pin { flat: vec![1.0; 2], ..pin(vec![[0.0, 7.0], [100.0, 7.0]], vec![3.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.15) };
        for y in [5.5, 7.0, 9.0] { assert!((at(y, &[ramp(), second(), motorway(13.0)]) - 3.0).abs() < 0.01, "{y}"); }
    }

    #[test]
    fn twins_mean() {
        let a = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![1.0, 1.0], vec![0.0, 0.0], vec![1.0, 1.0], vec![1.0, 1.0], 5.0);
        let b = pin(vec![[0.0, 4.0], [100.0, 4.0]], vec![3.0, 3.0], vec![0.0, 0.0], vec![1.0, 1.0], vec![1.0, 1.0], 5.0);
        let got = field_core(&[[50.0, 2.0]], &[0.0], &[a, b], &PRM);
        assert!((got[0] - 2.0).abs() < 1e-12);
    }

    #[test]
    fn faded_member_gives_way() {
        // (another chain's approach ending at this abutment, faded out there: this one's change in full)
        let a = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![1.0, 1.0], vec![0.0, 0.0], vec![1.0, 1.0], vec![1.0, 1.0], 5.0);
        let b = pin(vec![[-100.0, 0.0], [0.0, 0.0]], vec![0.4, 0.4], vec![0.0, 0.0], vec![1.0, 0.0], vec![1.0, 1.0], 5.0);
        let got = field_core(&[[0.0, 0.0]], &[0.0], &[a, b], &PRM);
        assert!((got[0] - 1.0).abs() < 1e-12);
    }
}
