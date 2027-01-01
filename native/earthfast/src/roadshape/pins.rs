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
use std::cell::RefCell;
use std::collections::BTreeMap;

pub const PIN_PARAMS: usize = 3;
const FLAT_EDGE_M: f64 = 2.0;       // m past the road's edge its raised ground is back to the slope under it
const HOLD_EDGE_M: f64 = 1.5;       // m past a dug road's edge the ground of the road leading onto a deck over it is whole again
const HOLD_SIDE_M: f64 = 4.0;       // m past that road's own edge its ground is held no longer
const GIVE_MAX_M: f64 = 2.0;         // m a raised road's edge gives way at most to a road beside it whose own width reaches over it:
const GIVE_SHARE: f64 = 0.4;         // its shoulder, and no more than this share of its half width
const TWO_LINES_M: [f64; 2] = [6.0, 8.0];    // m between two lines side by side from where on they are not / are two roads with lanes of their own
const SEAT_M: f64 = 1.5;            // m along the road either side of its deck's end its abutment's top reaches
const SEAT_CLEAR_M: f64 = 0.5;      // m past a lower road's edge that top keeps off
const BESIDE_COS: f64 = 0.9;        // a road runs beside a raised one: their directions within ~25 degrees
const JOIN_UP_M: f64 = 0.3;         // m: ... and does not leave it where that one is raised by more than this: their lines closer
const JOIN_NEAR_M: [f64; 2] = [20.0, 30.0];    // than its half width within this of the point (a road that joins it comes up with it) ...
const BARELY: f64 = 0.25;           // of a raised road's say: one with less than this keeps some of its ground beside another all the same (a
                                    // motorway whose own rise begins there took the bank of the street beside it, 0.75 m, GitHub #1457)
const JOIN_HALF_M: f64 = 4.0;        // m that half width counts at most: where a ramp leaves, a road's width holds the ramp's lane too, and the
                                    // motorway past that, 9 m from its line, joined it (GitHub #1457)
const JOIN_FADE_M: f64 = 2.0;       // ... m past that half width it no longer does
const UNCHANGED_M: f64 = 0.02;      // m: a line's change from here on is one ...
const CHANGE_REACH_M: f64 = 20.0;   // ... and counts as far as this along it (pins_near reads each line that much farther than a point reaches)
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
    pub hold: Vec<f64>,     // (per knot, or empty: 0) 1 where the road runs onto its own deck: no other road's dig there (a line
                            // of weight 0); on a line with a weight of its own: it has its say there however little it changes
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

const MEET_M: [f64; 2] = [1.5, 3.0];     // m between two roads' lines where they meet in full / not
const BETWEEN_M: f64 = 0.1;          // m added to how far each of two dug roads is (between)
const LARGE_M: [f64; 2] = [0.5, 1.5];   // m of another road's change that run out over a road that changes nothing / that stop at it
const ALONG_COS: [f64; 2] = [0.87, 0.97];   // the cosine between two roads from which on one runs along the other: not at 30 degrees, in full at 14
const BOX_SEGS: usize = 8;           // segments of a line under one box (Lines)
const BOX_EPS_M: f64 = 1e-6;        // m a box must lie farther than the nearest segment so far to be passed over

/// What every point asks of the same lines, kept for one call: the boxes of each line's segments, BOX_SEGS at a time (a
/// box that cannot hold the nearest one is passed over, the segments' order as it was), how far a line runs from a
/// raised one's knots (joined), and the ground at the deck ends (abutment). At an interchange with a thousand lines
/// each point went through all of it again: 16 s of a Chicago tile. Nothing here changes a result.
struct Lines<'a> {
    pins: &'a [Pin],
    boxes: Vec<Vec<[f64; 4]>>,
    holds: Vec<usize>,
    changes: Vec<Vec<f64>>,     // per line and knot: 1 at a change of its own, 0 from CHANGE_REACH_M along it on
    apart: RefCell<BTreeMap<(usize, usize), Vec<f64>>>,     // (line, raised one) -> per knot of that one, NaN: not asked yet
    ends: RefCell<BTreeMap<(usize, usize), f64>>,           // (line, its knot at the end) -> its ground there
}

impl<'a> Lines<'a> {
    fn new(pins: &'a [Pin]) -> Self {
        let boxes = pins.iter().map(|q| {
            let n = q.xy.len().saturating_sub(1);
            (0..n).step_by(BOX_SEGS).map(|j| {
                let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
                for v in &q.xy[j..=(j + BOX_SEGS).min(n)] {
                    b = [b[0].min(v[0]), b[1].min(v[1]), b[2].max(v[0]), b[3].max(v[1])];
                }
                b
            }).collect()
        }).collect();
        let holds = (0..pins.len()).filter(|&i| !pins[i].hold.is_empty() && !pins[i].w.iter().any(|&w| w > 0.0)).collect();
        let changes = pins.iter().map(changing).collect();
        Lines { pins, boxes, holds, changes, apart: RefCell::default(), ends: RefCell::default() }
    }

    /// Whether every segment of line i's box c lies farther than m from p.
    fn past(&self, i: usize, c: usize, p: &[f64; 2], m: f64) -> bool {
        let b = &self.boxes[i][c];
        let dx = (b[0] - p[0]).max(p[0] - b[2]).max(0.0);
        let dy = (b[1] - p[1]).max(p[1] - b[3]).max(0.0);
        let m = m + BOX_EPS_M;
        dx * dx + dy * dy > m * m
    }

    /// m from knot j of the raised line to the line's nearest segment.
    fn off_knot(&self, line: usize, raised: usize, j: usize) -> f64 {
        let mut kept = self.apart.borrow_mut();
        let row = kept.entry((line, raised)).or_insert_with(|| vec![f64::NAN; self.pins[raised].xy.len()]);
        if row[j].is_nan() {
            let v = &self.pins[raised].xy[j];
            let mut best = f64::INFINITY;
            for w in self.pins[line].xy.windows(2) {
                let (ex, ey) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
                let l2 = ex * ex + ey * ey;
                let t = if l2 > 1e-12 { (((v[0] - w[0][0]) * ex + (v[1] - w[0][1]) * ey) / l2).max(0.0).min(1.0) } else { 0.0 };
                let (fx, fy) = (w[0][0] + t * ex - v[0], w[0][1] + t * ey - v[1]);
                best = best.min((fx * fx + fy * fy).sqrt());
            }
            row[j] = best;
        }
        row[j]
    }
}

/// Per knot how far (0 - 1) the line changes its ground near it: its change there or the nearest one along it (not by its
/// fade, which counts by itself).
fn changing(q: &Pin) -> Vec<f64> {
    let mut c: Vec<f64> = q.dz.iter().map(|d| (d.abs() / UNCHANGED_M).min(1.0)).collect();
    let step = |a: usize, b: usize| {
        let (dx, dy) = (q.xy[b][0] - q.xy[a][0], q.xy[b][1] - q.xy[a][1]);
        (dx * dx + dy * dy).sqrt() / CHANGE_REACH_M
    };
    for j in 1..c.len() { c[j] = c[j].max(c[j - 1] - step(j - 1, j)); }
    for j in (1..c.len()).rev() { c[j - 1] = c[j - 1].max(c[j] - step(j - 1, j)); }
    c
}

fn smooth(f: f64) -> f64 {
    let f = f.max(0.0).min(1.0);
    f * f * (3.0 - 2.0 * f)
}

/// How far (0 - 1) the ground at p is that of a road running onto its own deck (hold lines: dz their profile against
/// their ground). Beside the line only: past its end is the opening under the deck.
fn held(p: &[f64; 2], lines: &Lines) -> f64 {
    let mut keep = 0.0f64;
    for &i in &lines.holds {
        let q = &lines.pins[i];
        let reach = q.half + HOLD_SIDE_M;
        if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
            continue;
        }
        let last = q.xy.len().saturating_sub(2);
        let (mut best, mut k) = (f64::INFINITY, 0.0f64);
        for j in 0..q.xy.len().saturating_sub(1) {
            if lines.past(i, j / BOX_SEGS, p, best.min(reach)) { continue; }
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
fn abutment(p: &[f64; 2], z: f64, lines: &Lines, prm: &[f64]) -> Option<f64> {
    let pins = lines.pins;
    let (gate0, datum) = (prm[1], prm.get(3).copied().unwrap_or(0.0));
    let mut top: Option<f64> = None;
    for &i in &lines.holds {
        let q = &pins[i];
        let m = q.xy.len();
        if m < 2 { continue; }
        for (a, b) in [(0, 1), (m - 1, m - 2)] {
            if !(q.hold[a] > 0.5) { continue; }
            let (d0, d1) = (p[0] - q.xy[a][0], p[1] - q.xy[a][1]);
            let (ex, ey) = (q.xy[a][0] - q.xy[b][0], q.xy[a][1] - q.xy[b][1]);
            let l = (ex * ex + ey * ey).sqrt();
            if !(l > 1e-6) || !((d0 * ex + d1 * ey).abs() / l <= SEAT_M) || !((d0 * ey - d1 * ex).abs() / l <= q.half) { continue; }
            // (its ground at the end itself, with the change the pins make there)
            let kept = lines.ends.borrow().get(&(i, a)).copied();
            let h = kept.unwrap_or_else(|| q.h[a] + pin_changes(&[q.xy[a]], &[q.h[a] - datum], lines, prm)[0]);
            if kept.is_none() { lines.ends.borrow_mut().insert((i, a), h); }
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
/// the lines, and that along it), its fade, its foot there and the direction; full: its change before the ground's own form there is taken off; chg: how near a change of its own is along it (changing); flat: how far its ground is made to its road; up: how far it raises its ground to its road; the distance
/// from it (d) and to its side (side: past its end from where it would go on), its road's half width; pin: which line.
struct Near { pin: usize, full: f64, chg: f64, flat: f64, dz: f64, w: f64, share: f64, along: f64, fade: f64, say: f64, foot: [f64; 2], dir: [f64; 2], up: f64, d: f64, side: f64, half: f64 }

/// How far (0 - 1) line i has its say because it runs onto its own deck here (hold), however little it changes: a target 1 cm
/// under its ground instead of 2 cm took its say away, and the street dug beside it had its slope 0.8 m deep across the end
/// of its deck. Not where it meets a raised road at an angle and joins it, as in stands: that cut a notch into the ramp.
fn onto_deck(i: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let n = &near[i];
    if !(n.say > 0.0) { return 0.0; }
    let mut up = 0.0f64;
    for (k, m) in near.iter().enumerate() {
        if k != i { up = up.max(m.up * (4.0 * m.w).min(1.0) * (1.0 - runs_along(n, m))); }
    }
    if up > 0.0 { n.say * (1.0 - up * (1.0 - apart(i, near, p, lines))) } else { n.say }
}

/// How far (0 - 1) two lines run in one direction at the point (ALONG_COS).
fn runs_along(a: &Near, b: &Near) -> f64 {
    smooth(((a.dir[0] * b.dir[0] + a.dir[1] * b.dir[1]).abs() - ALONG_COS[0]) / (ALONG_COS[1] - ALONG_COS[0]))
}

/// How far (0 - 1) two lines meet near p: a knot of the one lies on the other (MEET_M). The ground of a road that crosses on
/// a deck ends at its abutment and does not.
fn meets(p: &[f64; 2], a: usize, b: usize, lines: &Lines) -> f64 {
    let mut out = 0.0f64;
    for (of, to) in [(a, b), (b, a)] {
        for (j, v) in lines.pins[of].xy.iter().enumerate() {
            let (dx, dy) = (v[0] - p[0], v[1] - p[1]);
            let far = (dx * dx + dy * dy).sqrt();
            if !(far < JOIN_NEAR_M[1]) { continue; }
            let near = smooth((JOIN_NEAR_M[1] - far) / (JOIN_NEAR_M[1] - JOIN_NEAR_M[0]));
            if near > out { out = out.max(near * smooth((MEET_M[1] - lines.off_knot(to, of, j)) / (MEET_M[1] - MEET_M[0]))); }
        }
    }
    out
}

/// How far (0 - 1) line i meets line m near p, itself or by the piece of its road before it: the map splits a road at each
/// junction, and the piece past one 14 m from a dug road meets that nowhere (GitHub #511).
fn led(i: usize, m: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let mut out = meets(p, near[i].pin, near[m].pin, lines);
    for (k, r) in near.iter().enumerate() {
        if out >= 1.0 { break; }
        if k == i || k == m || r.up > 0.0 { continue; }
        let on = runs_along(&near[i], r);
        if !(on > out) { continue; }
        let on = on * meets(p, r.pin, near[m].pin, lines);
        if on > out { out = out.max(on * meets(p, near[i].pin, r.pin, lines)); }
    }
    out
}

/// How far (0 - 1) line i, which changes nothing nearby, has its say all the same: where another road's change is one of
/// metres (LARGE_M) its slope is no road to run out over, an embankment 5 m high spread up to the street beside it and a dig
/// 3 m deep took a motorway down (GitHub #866, #511). Not on the dug road itself, nor where line i meets the raised one at an
/// angle and joins it (one that runs along it keeps its lanes, GitHub #896).
fn stands(i: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let n = &near[i];
    if n.chg >= 1.0 || n.flat >= 1.0 || !(n.fade > 0.0) { return 0.0; }
    let (mut large, mut on, mut up, mut runs) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
    for (k, m) in near.iter().enumerate() {
        if k == i { continue; }
        let there = m.chg * (4.0 * m.w * m.fade).min(1.0);
        // (one that meets a dug road runs down to it, whatever else is dug beside: kept, it ended in a wall there, 2.3 m
        // high at GitHub #1127)
        if m.full < 0.0 && there > 0.0 && runs < 1.0 { runs = runs.max(m.chg * led(i, k, near, p, lines)); }
        large = large.max(there * smooth((m.full.abs() - LARGE_M[0]) / (LARGE_M[1] - LARGE_M[0])));
        if m.full < 0.0 { on = on.max(there * smooth(1.0 - (m.d - m.half) / HOLD_EDGE_M)); }
        up = up.max(m.up * (4.0 * m.w).min(1.0) * (1.0 - runs_along(n, m)));
    }
    // (nor on a nearer road that runs down to the dug one: there this one took over in one step, GitHub #511)
    if large > 0.0 && runs < 1.0 {
        for (k, r) in near.iter().enumerate() {
            if k == i || !(r.d < n.d) || !(r.d < r.half + HOLD_EDGE_M) || r.up > 0.0 { continue; }
            let there = smooth(1.0 - (r.d - r.half) / HOLD_EDGE_M) * smooth((n.d - r.d) / HOLD_EDGE_M);
            for (j, m) in near.iter().enumerate() {
                if j == k || j == i || !(m.full < 0.0) || !(m.chg > 0.0) { continue; }
                let on = there * m.chg * (4.0 * m.w * m.fade).min(1.0);
                if on > runs { runs = runs.max(on * led(k, j, near, p, lines)); }
            }
        }
    }
    let keep = large * (1.0 - on) * (1.0 - runs);
    if keep > 0.0 && up > 0.0 { keep * (1.0 - up * (1.0 - apart(i, near, p, lines))) } else { keep }
}

/// Line i's change where it meets a dug road: down to that one at least, by as much as its slope still has there, and how
/// far (0 - 1) that is so. A side street with a change of its own, a few centimetres, had its full say from the dug road's
/// edge on: a wall 2 m high (GitHub #1127). Not one dug nearly as deep, and not where a road is raised: there two
/// carriageways, each changed by a few centimetres, took the raised ramp between them away (GitHub #896).
fn runs_down(i: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> (f64, f64) {
    let n = &near[i];
    let (mut dz, mut by) = (n.dz, 0.0f64);
    if n.up > 0.0 || !(n.chg > 0.0) { return (dz, by); }
    let raised = near.iter().fold(0.0f64, |a, m| a.max(m.up * (4.0 * m.w).min(1.0)));
    if !(raised < 1.0) { return (dz, by); }
    for (k, m) in near.iter().enumerate() {
        if k == i || !(m.full < 0.0) { continue; }
        let slope = m.dz * m.w * m.fade;
        if !(slope < n.dz) { continue; }
        let on = led(i, k, near, p, lines) * smooth((n.full - m.full) / LARGE_M[0]) * (1.0 - smooth(n.full / LARGE_M[0])) * (1.0 - raised);
        dz = dz.min(n.dz + (slope - n.dz) * on);
        by = by.max(on);
    }
    (dz, by)
}

/// On a street that changes nothing itself and meets two or more dug roads: the change between theirs, each by its nearness,
/// and how far (0 - 1) that holds. By the nearer road's alone a street 13 m long had a step of 0.8 m halfway (GitHub #511).
fn between(near: &[Near], p: &[f64; 2], lines: &Lines) -> (f64, f64) {
    let none = (0.0, 0.0);
    let Some(i) = (0..near.len()).filter(|&i| near[i].full.abs() < UNCHANGED_M && near[i].up <= 0.0 && near[i].d < near[i].half)
        .min_by(|&a, &b| near[a].d.total_cmp(&near[b].d)) else { return none };
    let n = &near[i];
    // (not where a road that changes otherwise lies: raised, or made to its height)
    if near.iter().any(|m| m.up > 0.0 || m.flat > 0.0) { return none; }
    let dug = |m: &&Near| m.full < 0.0 && m.chg > 0.0 && m.w * m.fade > 0.0;
    if near.iter().filter(dug).count() < 2 { return none; }
    let (mut sum, mut all, mut first, mut second) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
    for (o, m) in near.iter().enumerate().filter(|(_, m)| dug(m)) {
        let k = m.chg * (4.0 * m.w * m.fade).min(1.0) * led(i, o, near, p, lines);
        let g = k / ((m.d - m.half).max(0.0) + BETWEEN_M);
        sum += g * m.dz;
        all += g;
        if k > first { second = first; first = k; } else if k > second { second = k; }
    }
    if !(second > 0.0) { return none; }
    (sum / all, second * smooth((n.half - n.d) / HOLD_EDGE_M))
}

/// How far (0 - 1) line k's change stops at a road that runs along it, changes nothing there and is the nearer of the two:
/// that one's lanes stay as they are. (A raised road's slope is kept_beside's. Only line k's own change: that of a third
/// road across the two goes on, GitHub #1127.)
fn alongside(k: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let m = &near[k];
    let mut out = 0.0f64;
    for (i, n) in near.iter().enumerate() {
        if i == k { continue; }
        let stop = (1.0 - n.chg) * (1.0 - n.flat) * n.fade * n.w * runs_along(n, m) * smooth((m.d - n.d) / HOLD_EDGE_M);
        // (a slip road that meets it at a flat angle runs down to it)
        if stop > out { out = out.max(stop * (1.0 - meets(p, n.pin, m.pin, lines))); }
    }
    out * (1.0 - m.up)
}

/// How far (0 - 1) a line's road running along a raised one keeps its ground beside it. A line's fade is the end of its
/// own change, not of its road: faded out beside a ramp's embankment, that one's side slope (12 m) ran on over the
/// motorway's lanes, 1.3 m high (GitHub #1785). Up to the raised road's edge it is that road's ground. Past
/// the raised road's end (under its deck) a road that runs on beside its line keeps its ground there too; the raised
/// road's own next piece does not, the slope down from the end is on it. Nor does a line that lies on a raised road,
/// whichever it is: one road between two bridges has a line of each, and the one that does not raise it, kept beside the
/// next carriageway, took 3 m off the approach the other one raises (GitHub #514).
fn kept_beside(i: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let mut keep = 0.0f64;
    for (k, r) in near.iter().enumerate() {
        if k != i && r.up > 0.0 { keep = keep.max(r.up * past_edge(&near[i], r)); }
    }
    // (on another raised road's own part it is that one's ground, whichever raised road it is kept beside)
    for (k, r) in near.iter().enumerate() {
        if k != i && r.up > 0.0 && r.d < r.half { keep *= 1.0 - r.up * (1.0 - past_edge(&near[i], r)); }
    }
    if keep > 0.0 { keep * apart(i, near, p, lines) } else { 0.0 }
}

/// How far (0 - 1) a point is past the edge of raised road r, for the road n beside it.
fn past_edge(n: &Near, r: &Near) -> f64 {
    if (r.dir[0] * n.dir[0] + r.dir[1] * n.dir[1]).abs() < BESIDE_COS {
        return 0.0;
    }
    let off = ((n.foot[0] - r.foot[0]) * r.dir[1] - (n.foot[1] - r.foot[1]) * r.dir[0]).abs();
    // (the two roads' widths may lie over each other in the map, shoulder on lane: each gives way by half of that)
    let edge = r.half - ((r.half + n.half - off) * 0.5).max(0.0).min(GIVE_MAX_M).min(GIVE_SHARE * r.half);
    // (and never past where the two widths share the metres between their lines: a width is the same to both sides, and the
    // carriageway widened to 13 m on its far side by a merge had its own ground, 0.6 m lower, on the centre line of the
    // other one 9.6 m off, GitHub #1125)
    let shared = off * r.half / (r.half + n.half).max(1.0);
    let edge = edge + (shared.min(edge) - edge) * smooth((off - TWO_LINES_M[0]) / (TWO_LINES_M[1] - TWO_LINES_M[0]));
    smooth((r.side - edge) / HOLD_EDGE_M).max(smooth((r.d - edge) / HOLD_EDGE_M) * smooth(off / r.half.max(1.0)))
}

/// The most of its share along it (along) that line i has at a point on a raised road that is not on its own.
fn outside(i: usize, near: &[Near], along: f64) -> f64 {
    let mut out = along;
    let past = smooth((near[i].d - near[i].half) / HOLD_EDGE_M);
    for (k, r) in near.iter().enumerate() {
        if k == i || !(r.up > 0.0) || !(r.along < along) { continue; }
        // (or its line runs outside that road's surface: a motorway passing a bridge's end 8 m off, widened there to 10 m to a
        // side by a merge, had its approach 2 m down on its centre line, GitHub #896)
        let off = past.max(smooth((near[i].d - r.d - r.half) / HOLD_EDGE_M));
        if !(off > 0.0) { continue; }
        // (its change, not its weight: where that runs out along it, it is still on its own surface)
        let on = off * (4.0 * r.up * r.w).min(1.0) * smooth(r.full / LARGE_M[0]) * smooth((r.half - r.d) / HOLD_EDGE_M);
        out = out.min(along + (r.along - along) * on);
    }
    out
}

/// How far (0 - 1) line i joins none of the raised ones.
fn apart(i: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let mut out = 1.0;
    for r in near.iter().enumerate().filter(|(k, r)| *k != i && r.up > 0.0).map(|(_, r)| r) {
        if !(out > 0.0) {
            break;
        }
        out *= 1.0 - joined(p, near[i].pin, r.pin, lines);
    }
    out
}

/// How much (0 - 1) of raised road r there is at p: none on the road beside it that keeps its ground, past r's edge.
/// Shared by the distance from their lines, a wide motorway's outer lane was the narrow ramp's ground, that line being
/// the nearer (GitHub #1785).
fn part_left(r: usize, near: &[Near], p: &[f64; 2], lines: &Lines) -> f64 {
    let mut own = 0.0f64;
    for (i, n) in near.iter().enumerate() {
        if i == r || n.up >= BARELY { continue; }
        let k = past_edge(n, &near[r]) * smooth((n.half - n.d) / HOLD_EDGE_M) * (1.0 - n.up / BARELY);
        if k > own { own = own.max(k * apart(i, near, p, lines)); }
    }
    1.0 - own
}

/// How far (0 - 1) a line joins a raised one near p: it lies on that one's road where that is raised already.
fn joined(p: &[f64; 2], line: usize, raised_line: usize, lines: &Lines) -> f64 {
    let raised = &lines.pins[raised_line];
    let mut out = 0.0f64;
    for (j, v) in raised.xy.iter().enumerate() {
        let (dx, dy) = (v[0] - p[0], v[1] - p[1]);
        let far = (dx * dx + dy * dy).sqrt();
        if !(far < JOIN_NEAR_M[1]) || !(raised.dz[j] > JOIN_UP_M) || raised.flat.get(j).map_or(true, |&f| !(f > 0.0)) {
            continue;
        }
        let best = lines.off_knot(line, raised_line, j);
        out = out.max(smooth(1.0 - (best - raised.half.min(JOIN_HALF_M)) / JOIN_FADE_M) * smooth((JOIN_NEAR_M[1] - far) / (JOIN_NEAR_M[1] - JOIN_NEAR_M[0])));
    }
    out
}

/// The change per point (xy, its first-stage graded height z) from the pins. prm: taper (m), gate0, gate1 (m).
pub fn field_core(pts: &[[f64; 2]], z: &[f64], pins: &[Pin], prm: &[f64]) -> Vec<f64> {
    let lines = Lines::new(pins);
    let mut out = pin_changes(pts, z, &lines, prm);
    let datum = prm.get(3).copied().unwrap_or(0.0);
    for (v, p) in pts.iter().enumerate() {
        if let Some(h) = abutment(p, z[v] + datum + out[v], &lines, prm) { out[v] = h - z[v] - datum; }
    }
    out
}

fn pin_changes(pts: &[[f64; 2]], z: &[f64], lines: &Lines, prm: &[f64]) -> Vec<f64> {
    let (taper, gate0, gate1) = (prm[0], prm[1], prm[2]);
    let mut out = vec![0.0f64; pts.len()];
    let mut near: Vec<Near> = Vec::new();
    for (v, p) in pts.iter().enumerate() {
        near.clear();
        let (mut sw2, mut swdz, mut wmax) = (0.0f64, 0.0f64, 0.0f64);
        let mut edge = f64::INFINITY;       // (m past the nearest dug road's edge)
        for (pin, q) in lines.pins.iter().enumerate() {
            let reach = q.half + taper;
            if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
                continue;
            }
            let m = q.xy.len();
            let (mut best, mut bdz, mut bh, mut bw, mut bs, mut bf) = (f64::INFINITY, 0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            let (mut bc, mut say) = (0.0f64, 0.0f64);
            let (mut foot, mut dir, mut side) = ([0.0f64; 2], [0.0f64; 2], f64::INFINITY);
            for j in 0..m.saturating_sub(1) {
                if lines.past(pin, j / BOX_SEGS, p, best.min(reach)) { continue; }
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
                    // (between two knots at least by the change there: one that runs out along the road is all its own)
                    bc = (lines.changes[pin][j] + t * (lines.changes[pin][j + 1] - lines.changes[pin][j])).max((bdz.abs() / UNCHANGED_M).min(1.0));
                    if !q.flat.is_empty() { bf = q.flat[j] + t * (q.flat[j + 1] - q.flat[j]); }
                    if !q.hold.is_empty() { say = q.hold[j] + t * (q.hold[j + 1] - q.hold[j]); }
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
            near.push(Near { pin, full: dug, chg: bc, flat: flat.max(0.0).min(1.0), dz: bdz, w: wl * wg, share: smooth(1.0 - best / reach) * wg, along: bs.max(0.0).min(1.0),
                             fade: bw.max(0.0).min(1.0), say: say.max(0.0).min(1.0), foot, dir, up, d: best, side, half: q.half });
        }
        let raised = near.iter().any(|n| n.up > 0.0);
        // (a road that does not change nearby along it has no say but by kept_beside: another road's change runs out over
        // it. With its say the change ended in a step where the two meet, a street across a ramp left a wall in the ramp's
        // side, and a road over a dug one filled that one's lanes. Not one whose ground is made to its road (flat): its
        // knots need no change, its lanes do. One that runs along the changed road keeps its lanes as they are, where it is
        // the nearer of the two (alongside). Judged at the point, not by whether the road changes somewhere in the
        // query: that gave one spot two heights, 0.7 m apart, GitHub #1785)
        let stops: Vec<f64> = (0..near.len()).map(|k| alongside(k, &near, p, lines)).collect();
        for (n, k) in near.iter_mut().zip(stops) { n.dz *= 1.0 - k; }
        // (and in its lanes that is the ground, not the dug road's full change by its larger share)
        let down: Vec<(f64, f64)> = (0..near.len()).map(|i| runs_down(i, &near, p, lines)).collect();
        for (n, d) in near.iter_mut().zip(down) { n.dz = d.0; n.along += (1.0 - n.along) * d.1; }
        let keeps: Vec<f64> = (0..near.len()).map(|i| stands(i, &near, p, lines)).collect();
        let says: Vec<f64> = (0..near.len()).map(|i| onto_deck(i, &near, p, lines)).collect();
        for ((n, k), s) in near.iter_mut().zip(keeps).zip(says).filter(|((n, _), _)| !(n.up > 0.0)) {
            n.fade *= n.flat.max(n.chg).max(k).max(s);
            n.along += (1.0 - n.along) * k;
        }
        for (i, n) in near.iter().enumerate() {
            // (kept beside a raised road: in full, with the change its fade leaves it)
            let k = if raised && n.up < BARELY { kept_beside(i, &near, p, lines) * (1.0 - n.up / BARELY) } else { 0.0 };
            let left = if n.up > 0.0 { part_left(i, &near, p, lines) } else { 1.0 };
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
            // (and no more than a raised road's whose surface the point is on, where this one's is not: a road 10 m off with
            // the larger share along it had the say on that one's centre line, 4 m lower, GitHub #1457)
            let wa = n.share * fade * along.min(outside(i, &near, along)) * left;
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
            let (dz, k) = between(&near, p, lines);
            if k > 0.0 { out[v] += (dz * wmax - out[v]) * k; }
            // (a dug road's side slope, 12 m of it, ran on into the road over it past the ends of that road's bridge: a
            // gap up to 5 m deep between the bridge and its approach, GitHub #1700. That road's ground stands up to the
            // dug road's edge, as an abutment does)
            if out[v] < 0.0 && edge > 0.0 {
                out[v] *= 1.0 - held(p, lines) * smooth(edge / HOLD_EDGE_M);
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

    /// A road onto its own deck that lies under other decks too has a target of its own there, a centimetre or two off its
    /// ground: its surface stays whole beside a street dug next to it, whichever side of UNCHANGED_M that target falls.
    #[test]
    fn a_road_onto_its_deck_keeps_its_say_whatever_its_own_centimetre() {
        let line = |a: [f64; 2], b: [f64; 2], dz: f64, half: f64| pin(vec![a, b], vec![dz; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], half);
        let at = |x: f64, y: f64, dz: f64, hold: f64| {
            let road = Pin { hold: vec![hold; 2], ..line([5.0, 0.0], [60.0, 0.0], dz, 5.2) };
            field_core(&[[x, y]], &[10.0], &[line([0.0, -50.0], [0.0, 50.0], -0.8, 3.6), road], &PRM)[0]
        };
        for (x, y) in [(6.0, 0.0), (6.5, 2.0), (7.0, -2.0), (9.0, 0.0)] {
            let whole = at(x, y, -0.02, 0.0);
            assert!(at(x, y, -0.005, 0.0) < whole - 0.1, "{x} {y}: without it the street's slope");
            for dz in [0.0, -0.005, -0.01, -0.019] { let v = at(x, y, dz, 1.0); assert!((v - whole).abs() < 0.03, "{x} {y} {dz}: {v} {whole}"); }
            // (past that limit, and far from the street, it is the same line as without)
            assert_eq!(at(x, y, -0.03, 1.0), at(x, y, -0.03, 0.0));
        }
        assert!((at(0.0, 0.0, -0.01, 1.0) + 0.8).abs() < 0.05, "the street itself");
    }

    /// The same road where it joins a raised ramp at an angle: no say of its own there, or it cut a notch into the ramp.
    #[test]
    fn a_road_onto_its_deck_cuts_no_notch_into_a_ramp_it_joins() {
        let at = |x: f64, hold: f64| {
            let ramp = Pin { flat: vec![1.0; 3], ..pin(vec![[0.0, -50.0], [0.0, 0.0], [0.0, 50.0]], vec![2.0; 3], vec![10.0; 3], vec![1.0; 3], vec![1.0; 3], 4.0) };
            let side = Pin { hold: vec![hold; 2], ..pin(vec![[0.0, 0.0], [60.0, 0.0]], vec![0.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.0) };
            field_core(&[[x, 0.0]], &[10.0], &[ramp, side], &PRM)[0]
        };
        assert!(at(8.0, 0.0) > 1.0 && at(3.9, 0.0) > 1.9);
        for x in [0.0, 2.0, 3.9, 5.0, 8.0] { assert!((at(x, 1.0) - at(x, 0.0)).abs() < 1e-6, "{x}: {} {}", at(x, 1.0), at(x, 0.0)); }
    }

    #[test]
    fn two_carriageways_share_the_ground_between_their_lines() {
        // (GitHub #1125: a carriageway raised 0.5 m, 13 m to a side where a merge widens its far side; the other one 9.6 m off, its
        // ground 1 m higher and staying)
        let line = |y: f64, dz: f64, h: f64, up: f64, half: f64| Pin { flat: vec![up; 2],
            ..pin(vec![[-50.0, y], [50.0, y]], vec![dz; 2], vec![h; 2], vec![1.0; 2], vec![1.0; 2], half) };
        let at = |y: f64, z: f64, pins: &[Pin]| field_core(&[[0.0, y]], &[z], pins, &[12.0, 1.0, 3.0, 0.0])[0];
        let (wide, own) = (|| line(0.0, 0.5, 10.0, 1.0, 13.3), || line(9.6, 0.0, 11.0, 0.0, 6.7));
        assert!(at(9.6, 11.0, &[wide()]) < -0.3);                                   // (the wide one alone: down to it)
        assert!(at(9.6, 11.0, &[wide(), own()]).abs() < 0.01);                      // (the other's centre line is its own)
        assert!((at(0.0, 10.0, &[wide(), own()]) - 0.5).abs() < 1e-9);              // (the raised one as before)
        assert!((at(5.0, 10.0, &[wide(), own()]) - 0.5).abs() < 0.02);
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
    fn a_change_runs_out_over_a_road_that_does_not_change() {
        // (GitHub #1599, #1785: a road along y dug 0.4 m, half 4 m; a street along x across it that changes nothing there,
        // or only from 60 m on. Whether a query sees that far change is no matter to the ground here)
        let dug = || pin(vec![[0.0, -100.0], [0.0, 100.0]], vec![-0.4; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.0);
        let street = |far: f64| pin(vec![[-80.0, 0.0], [40.0, 0.0], [60.0, 0.0], [80.0, 0.0]], vec![0.0, 0.0, far, far], vec![10.0; 4],
                                    vec![1.0; 4], vec![1.0; 4], 4.0);
        let at = |x: f64, pins: &[Pin]| field_core(&[[x, 0.0]], &[10.0], pins, &PRM)[0];
        for k in 0..32 {
            let x = 0.5 * k as f64;
            assert_eq!(at(x, &[dug(), street(0.0)]), at(x, &[dug()]), "{x}");
            assert_eq!(at(x, &[dug(), street(-1.0)]), at(x, &[dug()]), "{x}");
        }
        // (one that runs along the dug road, 11 m off: its lanes stay from 1.5 m nearer to it on, a twin on the dug road's
        // own line fills nothing, GitHub #1762, #1371)
        let side = |x: f64| pin(vec![[x, -100.0], [x, 100.0]], vec![0.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.0);
        assert!(at(11.0, &[dug(), side(11.0)]).abs() < 1e-9 && at(8.0, &[dug(), side(11.0)]).abs() < 0.01);
        let less = Pin { sh: vec![0.1; 2], ..side(11.0) };                      // (whatever its share along it, GitHub #1127)
        for k in 0..40 { let x = 0.5 * k as f64; assert!(at(x, &[dug(), less.clone()]).abs() <= at(x, &[dug()]).abs(), "{x}"); }
        assert_eq!(at(4.0, &[dug(), side(11.0)]), at(4.0, &[dug()]));
        assert_eq!(at(3.0, &[dug(), side(0.0)]), -0.4);
        // (a third one along x, dug as well: its dig goes on past the road at the side)
        let across = || pin(vec![[-100.0, 0.0], [100.0, 0.0]], vec![-2.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.0);
        assert!((at(11.0, &[dug(), side(11.0), across()]) + 2.0).abs() < 0.05);
        // (a change of metres stops at a road that keeps its height: a ramp raised 4 m, its bank wide, that a carriageway
        // runs into at 11 degrees within its bank, GitHub #896; a street under the raised road's end, #866)
        let bank = || Pin { flat: vec![1.0; 2], ..pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![4.0; 2], vec![10.0; 2], vec![1.0; 2], vec![0.4; 2], 14.0) };
        let lane = pin(vec![[0.0, 25.0], [120.0, 1.0]], vec![0.0; 2], vec![10.0; 2], vec![0.6; 2], vec![0.9; 2], 6.0);
        assert!(field_core(&[[70.0, 11.0]], &[10.0], &[bank(), lane], &PRM)[0].abs() < 0.2);
        // (#866: half 12 m, the ground 14 m past the ramp's end and 5.6 m short of the street)
        let under = pin(vec![[-19.6, -80.0], [-19.6, 80.0]], vec![0.0; 2], vec![10.0; 2], vec![0.7; 2], vec![0.9; 2], 3.0);
        let end = || Pin { half: 12.0, ..bank() };
        assert!(at(-14.0, &[end()]) > 1.0, "{}", at(-14.0, &[end()]));
        assert!(at(-14.0, &[end(), under.clone()]).abs() < 0.1, "{}", at(-14.0, &[end(), under]));
        // (a street that joins a road dug 2 m runs down to it, also with a third road dug beside; one that crosses on a deck,
        // its ground ending 14 m off, keeps its height, GitHub #1127, #511)
        let deep = |x: f64| pin(vec![[x, -100.0], [x, 100.0]], vec![-2.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.0);
        let from = |x: f64, y: f64| pin(vec![[x, 0.0], [x + 20.0, 0.5 * y], [80.0, y]], vec![0.0; 3], vec![10.0; 3], vec![1.0; 3], vec![1.0; 3], 3.0);
        for (roads, most) in [(vec![deep(0.0), from(0.0, 0.0)], 0.15), (vec![deep(0.0), deep(-6.0), from(0.0, 0.0)], 0.15), (vec![deep(0.0), from(0.0, 12.0)], 0.15)] {
            for k in 0..40 {
                let x = 0.5 * k as f64;
                assert!((at(x + 0.5, &roads) - at(x, &roads)).abs() < most, "{x}: {} {}", at(x, &roads), at(x + 0.5, &roads));
            }
        }
        assert!(at(8.0, &[deep(0.0)]) < -1.0 && at(14.5, &[deep(0.0), from(14.0, 0.0)]).abs() < 1e-9);
        assert!(at(9.0, &[deep(0.0), from(14.0, 0.0)]).abs() < 0.1);
        // (where it changes itself, and up to CHANGE_REACH_M along it, it has its say)
        assert!((at(70.0, &[dug(), street(-1.0)]) + 1.0).abs() < 1e-9);
        let c = changing(&street(-1.0));
        assert_eq!(c, vec![0.0, 0.0, 1.0, 1.0]);
        assert!((at(50.0, &[street(-1.0)]) + 0.5).abs() < 1e-9);                // (between the two: all of it)
        assert_eq!(changing(&pin(vec![[0.0, 0.0], [5.0, 0.0], [15.0, 0.0]], vec![-1.0, 0.0, 0.0], vec![10.0; 3], vec![1.0; 3], vec![1.0; 3], 4.0)),
                   vec![1.0, 0.75, 0.25]);
    }

    /// The largest step within 0.5 m along x from 0 to b.
    fn step_to(b: f64, roads: &[Pin]) -> f64 {
        let at = |x: f64| field_core(&[[x, 0.0]], &[10.0], roads, &PRM)[0];
        (0..(2.0 * b) as usize).map(|k| (at(0.5 * k as f64 + 0.5) - at(0.5 * k as f64)).abs()).fold(0.0, f64::max)
    }

    fn dug_at(x: f64, dz: f64) -> Pin {
        pin(vec![[x, -100.0], [x, 100.0]], vec![dz; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 4.0)
    }

    fn street(x0: f64, x1: f64, dz: f64) -> Pin {
        pin(vec![[x0, 0.0], [x1, 0.0]], vec![dz; 2], vec![10.0; 2], vec![1.0; 2], vec![0.1; 2], 3.0)
    }

    #[test]
    fn a_raised_road_has_the_say_on_its_own_surface() {
        // (GitHub #1457: raised 5 m, its share along it 0.1; a second one 12 m off, raised 2 m, with all of its share)
        let up = |y: f64, dz: f64, sh: f64| Pin { flat: vec![1.0; 2], ..pin(vec![[-80.0, y], [80.0, y]], vec![dz; 2], vec![10.0; 2], vec![1.0; 2], vec![sh; 2], 4.0) };
        let at = |y: f64, sh: f64| field_core(&[[0.0, y]], &[10.0], &[up(0.0, 5.0, sh), up(12.0, 2.0, 1.0)], &PRM)[0];
        assert!((at(0.0, 0.1) - 5.0).abs() < 0.05 && (at(2.0, 0.1) - 5.0).abs() < 0.05, "{} {}", at(0.0, 0.1), at(2.0, 0.1));
        assert!((at(12.0, 0.1) - 2.0).abs() < 0.05, "{}", at(12.0, 0.1));
        let less = Pin { w: vec![0.7; 2], ..up(0.0, 5.0, 0.1) };                // (its weight running out along it)
        let v = field_core(&[[0.0, 0.0]], &[10.0], &[less, up(12.0, 2.0, 1.0)], &PRM)[0];
        assert!((v - 3.5).abs() < 0.05, "{v}");
        // (one line over the other: by their shares, as before)
        let two = field_core(&[[0.0, 0.0]], &[10.0], &[up(0.0, 5.0, 0.1), up(0.0, 2.0, 1.0)], &PRM)[0];
        assert!((two - 2.0).abs() < 0.01, "{two}");
    }

    #[test]
    fn a_wide_motorway_past_a_raised_road_has_no_say_on_its_middle() {
        // (GitHub #896: the approach raised 4.5 m, its share along it 0.1; a motorway 8 m off, counted 9.7 m to a side, stays)
        let ramp = Pin { flat: vec![1.0; 2], ..pin(vec![[-80.0, 0.0], [80.0, 0.0]], vec![4.5; 2], vec![10.0; 2], vec![1.0; 2], vec![0.1; 2], 6.7) };
        let road = Pin { flat: vec![0.0; 2], ..pin(vec![[-80.0, 8.5], [80.0, 8.5]], vec![0.0; 2], vec![10.0; 2], vec![0.6; 2], vec![0.9; 2], 9.7) };
        let at = field_core(&[[0.0, 0.0]], &[10.0], &[ramp, road], &PRM)[0];
        assert!((at - 4.5).abs() < 0.1, "{at}");
    }

    #[test]
    fn a_motorway_beside_a_wide_raised_street_joins_it_not() {
        // (GitHub #1457: the street's width, 8 m to a side, holds the lane of the ramp that leaves it; the motorway lane 9 m
        // from its line keeps its ground)
        let street = Pin { flat: vec![1.0; 2], ..pin(vec![[-80.0, 0.0], [80.0, 0.0]], vec![3.0; 2], vec![10.0; 2], vec![1.0; 2], vec![1.0; 2], 6.0) };
        let lane = Pin { flat: vec![0.0; 2], ..pin(vec![[-80.0, -9.5], [80.0, -9.5]], vec![0.0; 2], vec![10.0; 2], vec![0.1; 2], vec![0.4; 2], 2.9) };
        let at = field_core(&[[0.0, -9.5]], &[10.0], &[Pin { half: 8.3, ..street }, lane], &PRM)[0];
        assert!(at.abs() < 0.1, "{at}");
        // (also where its own rise, 0.7 m, just begins: 5 % of it)
        let begins = Pin { flat: vec![0.7; 2], ..pin(vec![[-80.0, -9.5], [80.0, -9.5]], vec![0.7; 2], vec![10.0; 2], vec![0.07; 2], vec![1.0; 2], 2.9) };
        let street = Pin { flat: vec![1.0; 2], ..pin(vec![[-80.0, 0.0], [80.0, 0.0]], vec![5.0; 2], vec![10.0; 2], vec![1.0; 2], vec![0.1; 2], 4.0) };
        let at = field_core(&[[0.0, -9.5]], &[10.0], &[street, begins], &PRM)[0];
        assert!(at < 0.3, "{at}");
    }

    #[test]
    fn a_side_streets_own_small_change_makes_no_wall() {
        // (GitHub #1127: it had its full say from the dug road's edge on)
        let s = step_to(30.0, &[dug_at(0.0, -2.0), street(0.0, 80.0, -0.09)]);
        assert!(s < 0.2, "{s}");
        // (its own change where the other's has run out)
        assert!((field_core(&[[40.0, 0.0]], &[10.0], &[dug_at(0.0, -2.0), street(0.0, 80.0, -0.09)], &PRM)[0] + 0.09).abs() < 1e-9);
    }

    #[test]
    fn two_small_changes_take_no_raised_ramp_away() {
        // (GitHub #896: two pieces of a carriageway, 28 and 24 cm down, over a ramp raised 1.4 m that crosses them)
        let ramp = Pin { flat: vec![1.0; 2], ..pin(vec![[0.0, -60.0], [0.0, 60.0]], vec![1.4; 2], vec![10.0; 2], vec![1.0; 2], vec![0.4; 2], 4.0) };
        let two = [ramp.clone(), Pin { half: 14.0, ..street(-80.0, 2.0, -0.28) }, Pin { half: 12.0, ..street(2.0, 80.0, -0.24) }];
        for x in [-1.0, 0.0, 1.0] {
            let at = field_core(&[[x, 1.5]], &[10.0], &two, &PRM)[0];
            assert!(at > 1.0, "{x}: {at}");
        }
    }

    #[test]
    fn a_raised_road_does_not_run_down_to_a_dug_one() {
        // (GitHub #896: raised 1.4 m, its ground not made to its road's height over its width; it keeps its height past
        // the dug road's edge)
        let at = field_core(&[[9.0, 0.0]], &[10.0], &[dug_at(0.0, -2.0), Pin { sh: vec![1.0; 2], ..street(0.0, 80.0, 1.4) }], &PRM)[0];
        assert!((at - 1.4).abs() < 0.05, "{at}");
    }

    #[test]
    fn a_side_streets_next_piece_makes_no_wall() {
        // (GitHub #511: past a junction 14 m from the dug road, that piece meets it nowhere)
        let s = step_to(30.0, &[dug_at(0.0, -2.0), street(0.0, 14.0, 0.0), street(14.0, 80.0, 0.0)]);
        assert!(s < 0.2, "{s}");
    }

    #[test]
    fn a_street_between_two_dug_roads_goes_from_one_to_the_other() {
        // (GitHub #511: 13 m between their edges, each road's height up to halfway)
        let roads = [dug_at(0.0, -0.8), dug_at(16.0, -2.0), street(0.0, 16.0, 0.0)];
        let s = step_to(16.0, &roads);
        assert!(s < 0.25, "{s}");
        let at = |x: f64| field_core(&[[x, 0.0]], &[10.0], &roads, &PRM)[0];
        assert!((at(0.0) + 0.8).abs() < 0.05 && (at(16.0) + 2.0).abs() < 0.05, "{} {}", at(0.0), at(16.0));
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
