//! M5 (BNE_ROADSYS=surface; bridgerewrite/DESIGN.md G5 / D5): the ground under a deck at most at its soffit less
//! CLEAR_UNDER_M. A pure function of the hand-over's ends (handover.rs `Ends`: its drop, its skewed end lines and its
//! ground roads) and the decks round a place as the bridge chains published them (each part's line in the frame, its
//! top's heights per vertex, its half width and its structure's drawn depth), so every evaluator of the physics ground
//! (the terrain blocks, the skins, the content's drawn ground, the hand-over's lattice) lowers a node by its own
//! position alone, whoever asks: `Ceil::ground` = min(the ground less the hand-over's drop, the ceiling there).
//!
//! The ceiling under a deck part at arc t: its top there less `need`, need = the depth + CLEAR_UNDER_M, eased in from a
//! free end (an end no other deck goes on from): none for the first D0_SQUARES lattice squares (the hand-over's own,
//! where the deck meets its ground on the terrain's nodes), then the hand-over's DROP_M up to FULL_M, then deeper by
//! RAMP per m (a 1:2 abutment slope) until the whole need. A node on another ground road's surface (a road under the
//! deck, a twin beside it) or on a railway keeps its ground, as the drop's does, and the lattice square round
//! it; farther the cut eases in at 1:2 (SIDE_RAMP). Low decks only: a deck high over its
//! ground has its ceiling far over it.
//!
//! IEEE + - * / and sqrt only, BTreeMap / sorted Vec, so the same bytes on every platform.
use crate::geom::*;
use crate::handover::{Ends, Part, SkewIn, CLEAR_M, D0_SQUARES, DROP_M, END_TOL_M, FULL_M, JOIN_M};
use std::collections::{BTreeMap, BTreeSet};

pub const CLEAR_UNDER_M: f64 = 0.3;  // m under the soffit the ground stays at least (G5)
pub const RAMP: f64 = 0.5;           // m of need per m along the deck past FULL_M from a free end (1:2)
pub const COVER_M: f64 = 0.5;        // a deck end within another deck's half width + this goes on onto it (not free)
pub const RAIL_HW_M: f64 = 4.0;      // a railway's bed (double track and its ballast shoulders): its line + this keeps its ground
pub const KEEP_PAST_M: f64 = 1.0;    // m past a ground road's surface (half width + CLEAR_M) + one lattice square its
                                     // ground is kept whole (its drawn surface wider than the plain width, the
                                     // lattice's squares round it flat: its mesh, draped node by node, is never under
                                     // the terrain's interpolation) ...
pub const SIDE_RAMP: f64 = 0.5;      // ... then cut at most this per m farther (a 1:2 slope down under the deck)
pub const CELL_M: f64 = 8.0;         // the segments' index square
pub const SEAT_TWIN_M: f64 = 4.0;    // (666) m: another hand-over end within the two half widths + this of a seat's
                                     // (a twin's): its approaches are no ground road the seat keeps off (seat_over)
pub const SEAT_ALONG: [f64; 2] = [1.0 / 3.0, 2.0 / 3.0];   // (666) seat_samples' distances past the end line (x D0)
pub const SEAT_LAT: [f64; 3] = [-0.5, 0.0, 0.5];             // ... and across (x the end's half width)
pub const SEAT_TWIN_LOW_M: f64 = 0.1;  // (666) another deck over a seat's point this far under its top: no seat there
pub const SEAT_TWIN_COS: f64 = 0.94; // ... its way in within 20 degrees of the seat's ...
pub const SEAT_DIR_M: f64 = 2.0;      // (666) an approach's way out of its end: over its first this many m
pub const SEAT_TWIN_DZ_M: f64 = 0.5;   // ... and its deck's top within this of the seat's deck's at their ends
pub const ALLOW_CAP_M: f64 = 8.3;    // (M5 r5) a ground road or railway limits a deck's cut only within the deck's own
                                     // need (its depth + CLEAR_UNDER_M, at most this: the deepest structure's, 8 m +
                                     // 0.3) of its keep (its distance past it * SIDE_RAMP), the reach the cell's deepest
                                     // deck's need gave before: so a node's value is its own decks' whatever other decks
                                     // a caller read

/// One deck part: its line in the frame, its top's height per vertex (the frame's own heights as the evaluators'
/// ground has them), its half width and its structure's drawn depth.
#[derive(Clone, Debug)]
pub struct Deck { pub pts: Vec<P2>, pub h: Vec<f64>, pub hw: f64, pub depth: f64 }

#[derive(Clone, Debug)]
struct DeckC {
    line: Line,
    h: Vec<f64>,
    hw: f64,
    depth: f64,
    free: [bool; 2],
    end_of: [Option<usize>; 2],     // the hand-over's end at each end (its skewed end line), when one lies there
    skip: BTreeSet<usize>,          // the ground parts that are its approaches (their surface goes on from its ends)
}

#[derive(Clone, Debug, Default)]
pub struct Ceil {
    pub ends: Ends,
    decks: Vec<DeckC>,
    rails: Vec<Vec<P2>>,
    seg_grid: BTreeMap<(i64, i64), Vec<(u32, u32)>>,       // (deck, segment) by index square
    gnd_grid: BTreeMap<(i64, i64), Vec<(u32, u32, u8)>>,   // (part, segment, 0 ground / 1 rail) by index square
    seat_grid: BTreeMap<(i64, i64), Vec<(u32, u32)>>,      // (666) (deck, hand-over end) of its free ends by index square
    seat_appr: BTreeMap<usize, Vec<(usize, Option<usize>)>>, // (666) per such end: the approaches carrying its own line
                                                             // and its twins' (with the twin's end) on
    seat_deck: BTreeMap<usize, usize>,                     // (666) per such end: its deck (the first in canonical order)
}

fn cell_of(v: f64) -> i64 { (v / CELL_M).floor() as i64 }

fn seg_box(a: P2, b: P2, grow: f64) -> [f64; 4] {
    [a[0].min(b[0]) - grow, a[1].min(b[1]) - grow, a[0].max(b[0]) + grow, a[1].max(b[1]) + grow]
}

fn put<T: Clone>(g: &mut BTreeMap<(i64, i64), Vec<T>>, bb: [f64; 4], v: T) {
    for j in cell_of(bb[1])..=cell_of(bb[3]) {
        for i in cell_of(bb[0])..=cell_of(bb[2]) { g.entry((i, j)).or_default().push(v.clone()); }
    }
}

/// (distance, clamped u, raw u) of q to segment ab.
fn seg_near(q: P2, a: P2, b: P2) -> (f64, f64, f64) {
    let ab = sub(b, a);
    let l2 = dot(ab, ab);
    let raw = if l2 > 0.0 { dot(sub(q, a), ab) / l2 } else { 0.0 };
    let u = clampf(raw, 0.0, 1.0);
    (norm(sub(q, lerp(a, b, u))), u, raw)
}

fn line_dist(q: P2, p: &[P2]) -> f64 {
    let mut best = f64::INFINITY;
    for w in p.windows(2) { best = best.min(seg_near(q, w[0], w[1]).0); }
    best
}

impl Ceil {
    /// The ceiling of the decks round a place, with its hand-over's ends (their drop, skewed end lines and ground
    /// roads) and the railways there. Each deck once (a part read from two cells), in a canonical order.
    pub fn new(ends: Ends, decks: &[Deck], rails: &[Vec<P2>]) -> Ceil {
        // (each part once, in its canonical direction (the smaller of its key and its reversed key), in that order)
        let mut canon: BTreeMap<(Vec<I2>, Vec<i64>), Deck> = BTreeMap::new();
        for d in decks {
            if d.pts.len() < 2 || d.h.len() != d.pts.len() || !(d.hw > 0.0) || !d.depth.is_finite() || d.depth < 0.0
                || d.pts.iter().any(|q| !q.iter().all(|v| v.is_finite())) || d.h.iter().any(|v| !v.is_finite()) { continue; }
            let key_of = |p: &[P2], h: &[f64]| -> (Vec<I2>, Vec<i64>) {
                (p.iter().map(|&q| mm2(q)).collect(), h.iter().map(|&v| mm(v)).chain([mm(d.hw), mm(d.depth)]).collect())
            };
            let k = key_of(&d.pts, &d.h);
            let mut r = d.clone();
            r.pts.reverse();
            r.h.reverse();
            let rk = key_of(&r.pts, &r.h);
            if rk < k { canon.entry(rk).or_insert(r); } else { canon.entry(k).or_insert_with(|| d.clone()); }
        }
        let ds: Vec<(Vec<I2>, &Deck)> = canon.iter().map(|(k, d)| (k.0.clone(), d)).collect();
        let mut out: Vec<DeckC> = ds.iter().map(|(_k, d)| DeckC {
            line: Line::new(d.pts.clone()), h: d.h.clone(), hw: d.hw, depth: d.depth, free: [true, true],
            end_of: [None, None], skip: BTreeSet::new(),
        }).collect();
        // (an end on another deck's band goes on onto it: not free)
        for i in 0..out.len() {
            for side in 0..2 {
                let p = if side == 0 { out[i].line.p[0] } else { *out[i].line.p.last().unwrap() };
                let covered = (0..out.len()).any(|j| j != i && line_dist(p, &out[j].line.p) <= out[j].hw + COVER_M);
                out[i].free[side] = !covered;
                // the hand-over's end there (its skew; its approaches)
                let mut best: Option<(f64, usize)> = None;
                for (k, e) in ends.ends.iter().enumerate() {
                    let dd = norm(sub(e.p, p));
                    if dd < JOIN_M && best.map_or(true, |b| dd < b.0) { best = Some((dd, k)); }
                }
                out[i].end_of[side] = best.map(|b| b.1);
                if let Some((_, k)) = best {
                    out[i].skip.extend(ends.ends[k].approach.iter().copied());
                    out[i].skip.extend(ends.ends[k].junction.iter().copied());
                }
                for (gi, g) in ends.grounds.iter().enumerate() {
                    if norm(sub(g.pts[0], p)) < JOIN_M || norm(sub(*g.pts.last().unwrap(), p)) < JOIN_M { out[i].skip.insert(gi); }
                }
            }
        }
        let mut seg_grid: BTreeMap<(i64, i64), Vec<(u32, u32)>> = BTreeMap::new();
        let mut all = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        for (di, d) in out.iter().enumerate() {
            for s in 0..d.line.p.len() - 1 {
                let bb = seg_box(d.line.p[s], d.line.p[s + 1], d.hw + 0.01);
                all = [all[0].min(bb[0]), all[1].min(bb[1]), all[2].max(bb[2]), all[3].max(bb[3])];
                put(&mut seg_grid, bb, (di as u32, s as u32));
            }
        }
        // the ground roads' and railways' segments near the decks (the only ones a ceiling asks about)
        let mut rl: Vec<Vec<P2>> = rails.iter().filter(|r| r.len() >= 2 && r.iter().all(|q| q.iter().all(|v| v.is_finite())))
            .cloned().collect();
        rl.sort_by(|a, b| a.iter().map(|&q| mm2(q)).cmp(b.iter().map(|&q| mm2(q))));
        rl.dedup_by(|a, b| a.iter().map(|&q| mm2(q)).eq(b.iter().map(|&q| mm2(q))));
        let mut gnd_grid: BTreeMap<(i64, i64), Vec<(u32, u32, u8)>> = BTreeMap::new();
        let near = |bb: &[f64; 4]| bb[2] >= all[0] && bb[0] <= all[2] && bb[3] >= all[1] && bb[1] <= all[3];
        // (M5 r5: a fixed reach, not the read's deepest deck's: every ground part allow() may count at a node lies in
        // the node's index square whichever decks were read; allow() cuts them off at the deck's own need exactly)
        let reach = KEEP_PAST_M + ends.s + ALLOW_CAP_M / SIDE_RAMP + 0.01;
        for (gi, g) in ends.grounds.iter().enumerate() {
            for s in 0..g.pts.len().saturating_sub(1) {
                let bb = seg_box(g.pts[s], g.pts[s + 1], g.hw + CLEAR_M + reach);
                if near(&bb) { put(&mut gnd_grid, bb, (gi as u32, s as u32, 0u8)); }
            }
        }
        for (ri, r) in rl.iter().enumerate() {
            for s in 0..r.len() - 1 {
                let bb = seg_box(r[s], r[s + 1], RAIL_HW_M + reach);
                if near(&bb) { put(&mut gnd_grid, bb, (ri as u32, s as u32, 1u8)); }
            }
        }
        // (666) each deck's free ends with a hand-over end, round its seat (seat_over)
        let mut seat_grid: BTreeMap<(i64, i64), Vec<(u32, u32)>> = BTreeMap::new();
        let mut end_top: BTreeMap<usize, (f64, P2)> = BTreeMap::new();      // end -> (its deck's top there, the way in)
        let mut seat_deck: BTreeMap<usize, usize> = BTreeMap::new();
        for (di, d) in out.iter().enumerate() {
            for side in 0..2 {
                if !d.free[side] { continue; }
                let Some(k) = d.end_of[side] else { continue };
                let e = &ends.ends[k];
                let r = (e.hw + 2.0 * ends.s) * (1.0 + absf(e.sk)) + D0_SQUARES * ends.s + 0.01;
                put(&mut seat_grid, [e.p[0] - r, e.p[1] - r, e.p[0] + r, e.p[1] + r], (di as u32, k as u32));
                let h = if side == 0 { d.h[0] } else { d.h[d.h.len() - 1] };
                let dir = if e.path.len() >= 2 { unit(sub(e.path[1], e.path[0])).unwrap_or([0.0, 0.0]) } else { [0.0, 0.0] };
                end_top.entry(k).or_insert((h, dir));
                seat_deck.entry(k).or_insert(di);
            }
        }
        // (its own approach and a twin's beside it lie at its level: no roads to keep their ground for; a twin is an end
        // within the two half widths + SEAT_TWIN_M, its way in parallel and its deck's top there within SEAT_TWIN_DZ_M;
        // a road at a junction there, a ramp's or a motorway's at an interchange, keeps its ground)
        // (only an approach carrying the deck's line on, leaving the end within SEAT_TWIN_COS of straight on: a road
        // joining at the end at an angle keeps its ground, the seat had raised a service road's lane there into 12 cm
        // steps, Brasilia 15.7905 S 47.8823 W)
        let carries = |p: P2, dir: P2, gi: usize| -> bool {
            let g = &ends.grounds[gi];
            let n = g.pts.len();
            if n < 2 { return false; }
            let first = norm(sub(g.pts[0], p)) <= norm(sub(g.pts[n - 1], p));
            let at = |i: usize| if first { g.pts[i] } else { g.pts[n - 1 - i] };
            let p0 = at(0);
            let mut q = at(1);
            for i in 1..n { q = at(i); if norm(sub(q, p0)) >= SEAT_DIR_M { break; } }
            unit(sub(q, p0)).map_or(false, |t| dot(t, dir) <= -SEAT_TWIN_COS)
        };
        let mut seat_appr: BTreeMap<usize, Vec<(usize, Option<usize>)>> = BTreeMap::new();
        for (&k, &(h, dir)) in &end_top {
            let e = &ends.ends[k];
            let mut a: Vec<(usize, Option<usize>)> = e.approach.iter().filter(|&&gi| carries(e.p, dir, gi)).map(|&gi| (gi, None)).collect();
            for (&o, &(ho, dio)) in &end_top {
                if o == k { continue; }
                let oe = &ends.ends[o];
                if norm(sub(oe.p, e.p)) <= e.hw + oe.hw + SEAT_TWIN_M && dot(dir, dio) >= SEAT_TWIN_COS
                    && absf(ho - h) <= SEAT_TWIN_DZ_M {
                    a.extend(oe.approach.iter().filter(|&&gi| carries(oe.p, dio, gi)).map(|&gi| (gi, Some(o))));
                }
            }
            seat_appr.insert(k, a);
        }
        Ceil { ends, decks: out, rails: rl, seg_grid, gnd_grid, seat_grid, seat_appr, seat_deck }
    }

    pub fn count(&self) -> usize { self.decks.len() }

    /// m deck `di`'s ceiling may cut the ground at q by beside the ground roads (other than its approaches) and the
    /// railways round it: none within their surface (half width + CLEAR_M, a railway's bed RAIL_HW_M) + KEEP_PAST_M +
    /// one lattice square, then SIDE_RAMP per m up to the deck's own need (f64::INFINITY: none nearer; M5 r5).
    fn allow(&self, di: usize, q: P2) -> f64 { self.allow_skip(di, q, None) }

    /// allow() passing over the ground parts in `only` instead of the deck's own skip list when given (seat_over: the
    /// approaches of its end and of the twin ends beside it; a road at a junction there keeps its ground).
    fn allow_skip(&self, di: usize, q: P2, only: Option<&BTreeSet<usize>>) -> f64 {
        let Some(v) = self.gnd_grid.get(&(cell_of(q[0]), cell_of(q[1]))) else { return f64::INFINITY };
        let keep = KEEP_PAST_M + self.ends.s;
        let cap = (self.decks[di].depth + CLEAR_UNDER_M).min(ALLOW_CAP_M);
        let mut best = f64::INFINITY;
        for &(pi, s, kind) in v {
            let (pi, s) = (pi as usize, s as usize);
            let past = if kind == 0 {
                if match only { Some(o) => o.contains(&pi), None => self.decks[di].skip.contains(&pi) } { continue; }
                let g: &Part = &self.ends.grounds[pi];
                seg_near(q, g.pts[s], g.pts[s + 1]).0 - (g.hw + CLEAR_M + keep)
            } else {
                let r = &self.rails[pi];
                seg_near(q, r[s], r[s + 1]).0 - (RAIL_HW_M + keep)
            };
            let a = if past > 0.0 { past * SIDE_RAMP } else { 0.0 };
            if a > cap { continue; }
            if a < best { best = a; }
        }
        best
    }

    /// The ceiling at (x, y) under the z it would cut (f64::INFINITY: none there): the lowest of the decks over it.
    /// Only ceilings under `z` are tested against the ground roads (the rest cut nothing).
    pub fn ceil_under(&self, x: f64, y: f64, z: f64) -> f64 {
        let q = [x, y];
        let Some(v) = self.seg_grid.get(&(cell_of(x), cell_of(y))) else { return f64::INFINITY };
        let d0 = D0_SQUARES * self.ends.s;
        let mut best = f64::INFINITY;
        let mut i = 0;
        while i < v.len() {
            let di = v[i].0 as usize;
            // (the nearest of the deck's listed segments: ties the first, in segment order)
            let d = &self.decks[di];
            let n = d.line.p.len();
            let mut near: Option<(f64, usize, f64, f64)> = None;
            while i < v.len() && v[i].0 as usize == di {
                let s = v[i].1 as usize;
                let (dist, u, raw) = seg_near(q, d.line.p[s], d.line.p[s + 1]);
                if near.map_or(true, |b| dist < b.0) { near = Some((dist, s, u, raw)); }
                i += 1;
            }
            let Some((dist, s, u, raw)) = near else { continue };
            if dist > d.hw || (s == 0 && raw < 0.0) || (s == n - 2 && raw > 1.0) { continue; }
            let t = d.line.s[s] + (d.line.s[s + 1] - d.line.s[s]) * u;
            let top = d.h[s] + (d.h[s + 1] - d.h[s]) * u;
            let mut sf = f64::INFINITY;
            for side in 0..2 {
                if !d.free[side] { continue; }
                let along = match d.end_of[side] {
                    Some(k) => self.ends.local(k, q).0,
                    None => if side == 0 { t } else { d.line.len() - t },
                };
                if along < sf { sf = along; }
            }
            if sf < d0 { continue; }
            let past = sf - FULL_M;
            let need = (d.depth + CLEAR_UNDER_M).min(DROP_M + if past > 0.0 { past * RAMP } else { 0.0 });
            let mut c = top - need;
            if c >= best || c >= z { continue; }
            let a = self.allow(di, q);
            if a.is_finite() && c < z - a { c = z - a; }
            if c < best { best = c; }
        }
        best
    }

    /// (666) The abutment's seat of the ends `active` (seat_decide's: those the hand-over rebuilds): at (x, y) over a
    /// deck (its half width + a lattice square) within its hand-over end's half width (its drop's) and its first
    /// D0_SQUARES lattice squares past it (the hand-over's undropped nodes under the deck, where its top meets the
    /// terrain's own nodes), the ground z raised to the deck's top there when it lies under it by END_TOL_M at most at
    /// the end line (an end farther off is kept whole by the hand-over, not handed over) and by the fill's 1:2 slope
    /// (RAMP) more past it, by no more than allow() lets the deck's ceiling cut beside the ground roads and railways
    /// round it, every road keeping its ground but the end's own approaches and a twin's beside it (within the half
    /// widths + SEAT_TWIN_M). The approach's fill ended at the end line and the ground fell away under the deck's first
    /// metres: the hand-over bent the deck's top down onto those nodes, 7-16 cm, and faded the mismatch out over
    /// BLEND_M: a dip at the end line, then 12-14 % for the deck's first metres (Russell Street's viaduct, Baltimore,
    /// 2026-11-28: "transition from road to bridge is still too bumpy"). z itself where no deck's top lies over it
    /// within that (the same bytes).
    pub fn seat_over(&self, x: f64, y: f64, z: f64, active: &BTreeSet<usize>) -> f64 {
        if active.is_empty() { return z; }
        let q = [x, y];
        let Some(v) = self.seat_grid.get(&(cell_of(x), cell_of(y))) else { return z };
        let d0 = D0_SQUARES * self.ends.s;
        let mut best = z;
        for &(di, k) in v {
            let (di, k) = (di as usize, k as usize);
            if !active.contains(&k) { continue; }
            let e = &self.ends.ends[k];
            // (past the end line, short of the drop, within the hand-over's own half width: its zone's squares)
            let (along, lat) = self.ends.local(k, q);
            if !(along >= 0.0 && along < d0) || absf(lat) > e.hw { continue; }
            let Some(top) = self.seat_top(di, q) else { continue };
            let mut r = top - z;
            // (the fill's own slope under the deck: deeper the farther past the end line, 1:2)
            if !(r > 0.0 && r <= END_TOL_M + RAMP * along) { continue; }
            // (and the fill's side: at most 1:2 in from the end's half width, so the seat meets the ground beside the
            // deck without a step; the row's tips there stood 0.44-0.52 m over their neighbours, Brasilia)
            let side = RAMP * (e.hw - absf(lat));
            if side < r { r = side; }
            // (its own approaches and its twins' give up their ground, a twin's only past that twin's own end line: a
            // twin ending 8 m on has its lane on the ground here, Sydney 33.8606 S 151.2060 E)
            let sk = self.ends.s;
            let skip: BTreeSet<usize> = self.seat_appr.get(&k).map(|v| v.iter()
                .filter(|(_, o)| o.map_or(true, |o| self.ends.local(o, q).0 >= -sk)).map(|&(gi, _)| gi).collect())
                .unwrap_or_default();
            let a = self.allow_skip(di, q, Some(&skip));
            if a.is_finite() && a < r { r = a; }
            if r > 0.0 && z + r > best { best = z + r; }
        }
        best
    }

    /// (666) Deck di's top over q: its height at q's nearest point of its line, over it (its half width + a lattice
    /// square) and within the line's own extent, else None. Before the line's first vertex or past its last, where a
    /// skewed end's row reaches along the road beside it, the end's approach is drawn on the ground: no seat there (its
    /// end vertex's height clamped stood 0.3 m over a skewed deck drawn 5 m back, MD 295; its grade carried on raised
    /// the approach's own lanes past the skewed line into 10-15 cm steps, Vancouver 49.2583 N 123.0203 W).
    fn seat_top(&self, di: usize, q: P2) -> Option<f64> {
        let d = &self.decks[di];
        let n = d.line.p.len();
        let mut near: Option<(f64, usize, f64, f64)> = None;
        for s in 0..n - 1 {
            let (dist, u, raw) = seg_near(q, d.line.p[s], d.line.p[s + 1]);
            if near.map_or(true, |b| dist < b.0) { near = Some((dist, s, u, raw)); }
        }
        let (dist, s, u, raw) = near?;
        if (s == 0 && raw < 0.0) || (s == n - 2 && raw > 1.0) { return None; }
        // (over this deck: another deck's end band reaching over a deck beside or under it is not its seat)
        if dist > d.hw + self.ends.s { return None; }
        let top = d.h[s] + (d.h[s + 1] - d.h[s]) * u;
        // (nor where another deck over q lies lower: q is that deck's, its lanes on it and its ground under it, and a
        // seat to this deck's top there would bury them)
        if let Some(v) = self.seg_grid.get(&(cell_of(q[0]), cell_of(q[1]))) {
            for &(dj, sj) in v {
                let dj = dj as usize;
                if dj == di { continue; }
                let o = &self.decks[dj];
                let sj = sj as usize;
                let (dd, uu, rr) = seg_near(q, o.line.p[sj], o.line.p[sj + 1]);
                let m = o.line.p.len();
                if dd > o.hw || (sj == 0 && rr < 0.0) || (sj == m - 2 && rr > 1.0) { continue; }
                if o.h[sj] + (o.h[sj + 1] - o.h[sj]) * uu < top - SEAT_TWIN_LOW_M { return None; }
                // (nor under another deck's span, away from its own ends: ground raised there stood just under that
                // deck, a hand-over mesh of this end's over it and a 0.35 m step on the lanes, where two decks of an
                // interchange part, Los Angeles 34.0604 N 118.2471 W; a twin's end beside this one keeps its seat)
                if !self.near_own_end(dj, q) { return None; }
            }
        }
        Some(top)
    }

    /// (666) Whether q lies by one of deck di's own hand-over ends: within SEAT_TWIN_M of its zone (its end line to
    /// D0 into the deck, its half width).
    fn near_own_end(&self, di: usize, q: P2) -> bool {
        let d0 = D0_SQUARES * self.ends.s;
        self.decks[di].end_of.iter().flatten().any(|&k| {
            let (along, lat) = self.ends.local(k, q);
            along > -SEAT_TWIN_M && along < d0 + SEAT_TWIN_M && absf(lat) <= self.ends.ends[k].hw + SEAT_TWIN_M
        })
    }

    /// (666) The points where seat_decide reads the ground before the cut, per hand-over end with a deck: (end, x, y,
    /// the deck's top there), in a fixed order (the ends', then SEAT_ALONG x SEAT_LAT): across the end's half width
    /// (left, middle, right) at a third and two thirds of D0_SQUARES past its (skewed) end line, where the hand-over's
    /// undropped nodes lie. The same points (geodetic) whichever frame or box built the ceiling.
    pub fn seat_samples(&self) -> Vec<(usize, f64, f64, f64)> {
        let d0 = D0_SQUARES * self.ends.s;
        let mut out = Vec::new();
        for (&k, &di) in &self.seat_deck {
            let e = &self.ends.ends[k];
            if e.path.len() < 2 { continue; }
            let Some(t) = unit(sub(e.path[1], e.path[0])) else { continue };
            let nl = [-t[1], t[0]];
            for &fa in &SEAT_ALONG {
                for &fl in &SEAT_LAT {
                    let want = fa * d0;
                    let mut q = add(e.p, scale(nl, fl * e.hw));
                    // (onto the skewed end line's offset: two steps along the way in to the wanted distance past it)
                    for _ in 0..2 {
                        let (along, _l) = self.ends.local(k, q);
                        q = add(q, scale(t, want - along));
                    }
                    let (along, lat) = self.ends.local(k, q);
                    if !(along >= 0.0 && along < d0) || absf(lat) > e.hw { continue; }
                    if let Some(top) = self.seat_top(di, q) { out.push((k, q[0], q[1], top)); }
                }
            }
        }
        out
    }

    /// (666) The ends the hand-over will rebuild, so the seat raises their ground: from the ground before the cut at
    /// seat_samples' points (g, in their order), each end whose deck's top lies within END_TOL_M of that ground (the
    /// median of the absolute differences, as handover.rs zone's own rule over its nodes). An end farther off is kept
    /// whole by the hand-over; ground raised under it stood just under its deck: two owners, and an obstruction (MD
    /// 295, 39.2601 N 76.6352 W).
    pub fn seat_decide(&self, g: &[f64]) -> BTreeSet<usize> {
        let samples = self.seat_samples();
        let mut per: BTreeMap<usize, Vec<f64>> = BTreeMap::new();
        for (i, &(k, _x, _y, top)) in samples.iter().enumerate() {
            let Some(&gz) = g.get(i) else { continue };
            if gz.is_finite() { per.entry(k).or_default().push(absf(top - gz)); }
        }
        let mut out = BTreeSet::new();
        for (k, mut v) in per {
            v.sort_by(|a, b| a.partial_cmp(b).unwrap());
            if v[v.len() / 2] <= END_TOL_M { out.insert(k); }
        }
        out
    }

    /// The physics ground at (x, y) from the ground z there: the hand-over's drop, then the ceiling (no seat).
    pub fn ground(&self, x: f64, y: f64, z: f64) -> f64 { self.ground_seated(x, y, z, &BTreeSet::new()) }

    /// ground() with the abutment's seat of the ends `active` (seat_decide's).
    pub fn ground_seated(&self, x: f64, y: f64, z: f64, active: &BTreeSet<usize>) -> f64 {
        let dr = self.ends.drop_at(x, y);
        let z = z - dr;
        let c = self.ceil_under(x, y, z);
        let g = if c < z { c } else { z };
        // (a dropped node is another end's hand-over, its deck's there: no seat; a seat's own squares are undropped)
        if dr > 0.0 { return g; }
        let st = self.seat_over(x, y, g, active);
        // (and under every deck's ceiling there still: a seat beside a neighbour's end, past that neighbour's own first
        // squares, would fill its clearance in again; the seating deck's own ceiling is none within D0 of its end;
        // Codex review of the seat)
        if st > g {
            let c2 = self.ceil_under(x, y, st);
            if c2 < st { return if c2 > g { c2 } else { g }; }
        }
        st
    }

    /// The decks' boxes (x0, y0, x1, y1) grown by their half widths: where a ceiling may lie (probes).
    pub fn boxes(&self) -> Vec<[f64; 4]> {
        self.decks.iter().map(|d| {
            let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
            for q in &d.line.p { b = [b[0].min(q[0]), b[1].min(q[1]), b[2].max(q[0]), b[3].max(q[1])]; }
            [b[0] - d.hw, b[1] - d.hw, b[2] + d.hw, b[3] + d.hw]
        }).collect()
    }
}

// ------------------------------------------------------------------------------------------------ probes' input files

/// A ceiling's whole input as bytes ("RSCEIL01": the ends' parts and skew inputs as the hand-over's file has them, the
/// decks, the railways), so the CLI (`roadsys ceil IN`) can build it again on another platform and compare.
pub fn encode_input(bridges: &[Part], grounds: &[Part], tunnels: &[Vec<P2>], s: f64, sk: Option<&SkewIn>, decks: &[Deck],
                    rails: &[Vec<P2>]) -> Vec<u8> {
    let mut b: Vec<u8> = b"RSCEIL01".to_vec();
    let f = |b: &mut Vec<u8>, v: f64| b.extend_from_slice(&v.to_le_bytes());
    let u = |b: &mut Vec<u8>, v: u32| b.extend_from_slice(&v.to_le_bytes());
    let line = |b: &mut Vec<u8>, p: &[P2]| { u(b, p.len() as u32); for q in p { f(b, q[0]); f(b, q[1]); } };
    f(&mut b, s);
    for parts in [bridges, grounds] {
        u(&mut b, parts.len() as u32);
        for p in parts { f(&mut b, p.hw); line(&mut b, &p.pts); }
    }
    u(&mut b, tunnels.len() as u32);
    for t in tunnels { line(&mut b, t); }
    match sk {
        None => u(&mut b, 0),
        Some(k) => {
            u(&mut b, 1);
            u(&mut b, k.crossed.len() as u32);
            for (q, kind) in &k.crossed { u(&mut b, *kind as u32); line(&mut b, q); }
            u(&mut b, k.nbi.len() as u32);
            for n in &k.nbi { match n { None => u(&mut b, 0), Some(v) => { u(&mut b, 1); for c in v { f(&mut b, *c); } } } }
            u(&mut b, k.noskew.len() as u32);
            for &x in &k.noskew { u(&mut b, x as u32); }
        }
    }
    u(&mut b, decks.len() as u32);
    for d in decks { f(&mut b, d.hw); f(&mut b, d.depth); line(&mut b, &d.pts); for v in &d.h { f(&mut b, *v); } }
    u(&mut b, rails.len() as u32);
    for r in rails { line(&mut b, r); }
    b
}

/// Run an input file: the ceiling and the drop on a 0.5 m grid over every deck's box (their bytes, as compared across
/// platforms) and (points, points with a ceiling).
pub fn run_input(b: &[u8]) -> Result<(Vec<u8>, usize, usize), String> {
    struct R<'a> { b: &'a [u8], i: usize }
    impl R<'_> {
        fn take(&mut self, n: usize) -> Result<&[u8], String> {
            if self.i + n > self.b.len() { return Err("ceil input: truncated".into()); }
            let s = &self.b[self.i..self.i + n]; self.i += n; Ok(s)
        }
        fn u(&mut self) -> Result<u32, String> { Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap())) }
        fn f(&mut self) -> Result<f64, String> { Ok(f64::from_le_bytes(self.take(8)?.try_into().unwrap())) }
        fn line(&mut self) -> Result<Vec<P2>, String> {
            let k = self.u()? as usize;
            let mut p = Vec::with_capacity(k.min(1 << 20));
            for _ in 0..k { p.push([self.f()?, self.f()?]); }
            Ok(p)
        }
    }
    let mut r = R { b, i: 0 };
    if r.take(8)? != b"RSCEIL01" { return Err("ceil input: bad magic".into()); }
    let s = r.f()?;
    let mut lists: Vec<Vec<Part>> = Vec::new();
    for _ in 0..2 {
        let n = r.u()? as usize;
        let mut v = Vec::with_capacity(n.min(1 << 20));
        for _ in 0..n { let hw = r.f()?; let pts = r.line()?; v.push(Part { pts, hw }); }
        lists.push(v);
    }
    let nt = r.u()? as usize;
    let mut tunnels = Vec::new();
    for _ in 0..nt { tunnels.push(r.line()?); }
    let sk = if r.u()? == 1 {
        let mut k = SkewIn::default();
        let nc = r.u()? as usize;
        for _ in 0..nc { let kind = r.u()? as u8; let q = r.line()?; k.crossed.push((q, kind)); }
        let nn = r.u()? as usize;
        for _ in 0..nn { k.nbi.push(if r.u()? == 1 { Some([r.f()?, r.f()?, r.f()?, r.f()?]) } else { None }); }
        let ns = r.u()? as usize;
        for _ in 0..ns { k.noskew.push(r.u()? != 0); }
        Some(k)
    } else { None };
    let nd = r.u()? as usize;
    let mut decks = Vec::new();
    for _ in 0..nd {
        let hw = r.f()?;
        let depth = r.f()?;
        let pts = r.line()?;
        let mut h = Vec::with_capacity(pts.len());
        for _ in 0..pts.len() { h.push(r.f()?); }
        decks.push(Deck { pts, h, hw, depth });
    }
    let nr = r.u()? as usize;
    let mut rails = Vec::new();
    for _ in 0..nr { rails.push(r.line()?); }
    let grounds = lists.pop().unwrap();
    let bridges = lists.pop().unwrap();
    let ends = Ends::build(&bridges, grounds, &tunnels, s, sk.as_ref());
    let c = Ceil::new(ends, &decks, &rails);
    let mut out = Vec::new();
    let (mut n, mut hit) = (0usize, 0usize);
    let zt = decks.iter().flat_map(|d| d.h.iter().cloned()).fold(0.0, f64::max) + 5.0;
    for bb in c.boxes() {
        let (i0, i1) = ((bb[0] * 2.0).floor() as i64, (bb[2] * 2.0).ceil() as i64);
        let (j0, j1) = ((bb[1] * 2.0).floor() as i64, (bb[3] * 2.0).ceil() as i64);
        if (i1 - i0 + 1) * (j1 - j0 + 1) > 4_000_000 { continue; }
        for j in j0..=j1 {
            for i in i0..=i1 {
                let (x, y) = (i as f64 * 0.5, j as f64 * 0.5);
                let cv = c.ceil_under(x, y, zt);
                let dv = c.ends.drop_at(x, y);
                n += 1;
                if cv < zt { hit += 1; }
                out.extend_from_slice(&cv.to_le_bytes());
                out.extend_from_slice(&dv.to_le_bytes());
            }
        }
    }
    Ok((out, n, hit))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn straight(x0: f64, x1: f64, y: f64) -> Vec<P2> { vec![[x0, y], [(x0 + x1) / 2.0, y], [x1, y]] }

    /// a 60 m low deck (top 10.0, depth 1.2) from x 0 to 60, ground roads on from both ends; and its ceiling
    fn scene(extra_ground: Option<Part>) -> Ceil {
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let mut gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 110.0, 0.0), hw: 5.0 }];
        if let Some(g) = extra_ground { gr.push(g); }
        let ends = Ends::new(&br, gr, &[], 1.0);
        Ceil::new(ends, &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 }], &[])
    }

    #[test]
    fn the_ground_under_a_low_deck_lies_under_its_soffit_eased_in_from_its_free_ends() {
        let c = scene(None);
        // mid deck: soffit 8.8 less 0.3
        assert!((c.ground(30.0, 0.0, 10.0) - 8.5).abs() < 1e-12);
        assert!((c.ground(30.0, 4.9, 10.0) - 8.5).abs() < 1e-12);
        // off its width, past its ends and over its approaches: the ground as it was
        assert_eq!(c.ground(30.0, 5.5, 10.0), 10.0);
        assert_eq!(c.ground(-3.0, 0.0, 10.0), 10.0);
        // the hand-over's first squares: the drop alone (none before D0)
        assert_eq!(c.ground(1.0, 0.0, 10.0), 10.0);
        assert!((c.ground(3.0, 0.0, 10.0) - 9.7).abs() < 1e-12);
        // past FULL_M the need grows 1:2 until the whole depth + clearance
        assert!((c.ground(7.0, 0.0, 10.0) - (10.0 - (0.3 + 2.0 * 0.5))).abs() < 1e-12);
        assert!((c.ground(53.0, 0.0, 10.0) - (10.0 - 1.3)).abs() < 1e-12);
        // a ground already deep enough keeps its height
        assert_eq!(c.ground(30.0, 0.0, 5.0), 5.0);
        // a high deck's ceiling over the ground cuts nothing
        let hi = Ceil::new(c.ends.clone(), &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![30.0; 3], hw: 5.0, depth: 1.2 }], &[]);
        assert_eq!(hi.ground(30.0, 0.0, 10.0), 10.0);
    }

    #[test]
    fn the_abutment_seat_raises_the_ground_under_the_decks_first_squares_to_its_top() {
        // the deck's top 10.2 at its west end over a ground at 10.0 (the approach's fill ending at the end line)
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 110.0, 0.0), hw: 5.0 }];
        let ends = Ends::new(&br, gr, &[], 1.0);
        let c = Ceil::new(ends.clone(), &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.2, 10.2, 10.2], hw: 5.0, depth: 1.2 }], &[]);
        // the samples: both ends, 6 each, past their end lines within D0_SQUARES; the ground there decides
        let sm = c.seat_samples();
        assert_eq!(sm.len(), 12, "{:?}", sm);
        assert!(sm.iter().all(|&(_k, x, _y, top)| ((x > 0.0 && x < 1.5) || (x > 58.5 && x < 60.0)) && (top - 10.2).abs() < 1e-12));
        let on = c.seat_decide(&vec![10.0; sm.len()]);
        assert_eq!(on.len(), 2, "both ends hand over");
        let far = c.seat_decide(&vec![9.5; sm.len()]);
        assert!(far.is_empty(), "0.7 m under its deck: kept whole, no seat");
        // without a decision: no seat (ground() as before)
        assert_eq!(c.ground(0.5, 0.0, 10.0), 10.0);
        // within its first D0_SQUARES (1.5 m) past the end line, within its half width: the deck's top
        assert!((c.ground_seated(0.5, 0.0, 10.0, &on) - 10.2).abs() < 1e-12);
        assert!((c.ground_seated(1.2, 4.0, 10.0, &on) - 10.2).abs() < 1e-12);
        assert_eq!(c.ground_seated(0.5, 0.0, 10.0, &far), 10.0);
        // the approach, off its width, from the drop on: as before
        assert_eq!(c.ground_seated(-0.5, 0.0, 10.0, &on), 10.0);
        assert_eq!(c.ground_seated(1.0, 5.5, 10.0, &on), 10.0);
        assert!((c.ground_seated(3.0, 0.0, 10.0, &on) - 9.7).abs() < 1e-12);
        // a ground over the top, or under it by more than END_TOL_M at the end line and the fill's 1:2 slope past it
        assert_eq!(c.ground_seated(1.0, 0.0, 10.4, &on), 10.4);
        assert_eq!(c.ground_seated(0.1, 0.0, 9.8, &on), 9.8);
        assert!((c.ground_seated(1.0, 0.0, 9.8, &on) - 10.2).abs() < 1e-12);
        assert_eq!(c.ground_seated(1.0, 0.0, 9.3, &on), 9.3);
        // a level deck end on its ground (the other tests' scene): nothing changes
        let flat = scene(None);
        let fo = flat.seat_decide(&vec![10.0; flat.seat_samples().len()]);
        assert_eq!(flat.ground_seated(1.0, 0.0, 10.0, &fo), 10.0);
        // a road crossing at the abutment keeps its ground, then the seat eases in at 1:2
        let mut gr2 = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 110.0, 0.0), hw: 5.0 }];
        gr2.push(Part { pts: vec![[1.0, -40.0], [1.0, -6.5]], hw: 0.5 });
        let x = Ceil::new(Ends::new(&br, gr2, &[], 1.0), &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.2; 3], hw: 5.0, depth: 1.2 }], &[]);
        let xo = x.seat_decide(&vec![10.0; x.seat_samples().len()]);
        assert_eq!(x.ground_seated(1.0, -4.5, 10.0, &xo), 10.0);
        assert!((x.ground_seated(1.0, 0.0, 10.0, &xo) - 10.2).abs() < 1e-12);
        // a twin deck overlapping it 0.6 m lower (its own end far away): no seat over the lower one, as without it
        let br3 = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let gr3 = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 110.0, 0.0), hw: 5.0 }];
        let tw = Ceil::new(Ends::new(&br3, gr3.clone(), &[], 1.0),
                           &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.2; 3], hw: 5.0, depth: 1.2 },
                             Deck { pts: vec![[-20.0, 6.0], [20.0, 6.0]], h: vec![9.6; 2], hw: 5.0, depth: 1.2 }], &[]);
        let to = tw.seat_decide(&vec![10.0; tw.seat_samples().len()]);
        assert!((tw.ground_seated(0.5, -3.0, 10.0, &to) - 10.2).abs() < 1e-12, "beside the twin: seated");
        assert_eq!(tw.ground_seated(0.5, 2.0, 10.0, &to), 10.0, "over the lower twin: none");
        // a deck at its height passing over its end zone, its own ends far off: no seat under its span, as without it
        let sp = Ceil::new(Ends::new(&br3, gr3.clone(), &[], 1.0),
                           &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.2; 3], hw: 5.0, depth: 1.2 },
                             Deck { pts: vec![[-40.0, 6.0], [60.0, 6.0]], h: vec![10.2; 2], hw: 5.0, depth: 1.2 }], &[]);
        let so = sp.seat_decide(&vec![10.0; sp.seat_samples().len()]);
        assert!((sp.ground_seated(0.5, -3.0, 10.0, &so) - 10.2).abs() < 1e-12, "beside the span: seated");
        assert_eq!(sp.ground_seated(0.5, 2.0, 10.0, &so), sp.ground(0.5, 2.0, 10.0), "under the span: none");
        // before the deck line's first vertex (a skewed end's row beside the approach): no seat
        assert!(c.seat_top(0, [-0.5, 0.0]).is_none());
        // overlapping staggered ends: a point in A's seat band over B, 4.5 m past B's own end (its ceiling there 0.3 m
        // under its top): the seat keeps under B's ceiling, as without it
        let br5 = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }, Part { pts: vec![[-4.0, 6.0], [60.0, 6.0]], hw: 5.0 }];
        let gr5 = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 110.0, 0.0), hw: 5.0 },
                       Part { pts: vec![[-50.0, 6.0], [-4.0, 6.0]], hw: 5.0 }, Part { pts: vec![[60.0, 6.0], [110.0, 6.0]], hw: 5.0 }];
        let st = Ceil::new(Ends::new(&br5, gr5, &[], 1.0),
                           &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.2; 3], hw: 5.0, depth: 1.2 },
                             Deck { pts: vec![[-4.0, 6.0], [60.0, 6.0]], h: vec![10.2; 2], hw: 5.0, depth: 1.2 }], &[]);
        let so = st.seat_decide(&vec![10.0; st.seat_samples().len()]);
        assert!(st.ground(0.5, 2.0, 10.0) < 10.0, "B's ceiling cuts there");
        assert!(st.ground_seated(0.5, 2.0, 10.0, &so) <= st.ground(0.5, 2.0, 10.0) + 1e-12, "{}", st.ground_seated(0.5, 2.0, 10.0, &so));
        // the end's sides: at most 1:2 in from its half width (the drop's): under the 0.2 m 4.8 m off its line
        let side = RAMP * (c.ends.ends[0].hw - 4.8);
        assert!(side < 0.2 && (c.ground_seated(1.0, 4.8, 10.0, &on) - (10.0 + side)).abs() < 1e-9);
        // a road joining at the end square to the deck keeps its ground; one carrying the deck's line on does not
        let mut gr4 = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 110.0, 0.0), hw: 5.0 }];
        gr4.push(Part { pts: vec![[0.0, 0.0], [0.0, -40.0]], hw: 2.0 });
        let j = Ceil::new(Ends::new(&br, gr4, &[], 1.0), &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.2; 3], hw: 5.0, depth: 1.2 }], &[]);
        let jo = j.seat_decide(&vec![10.0; j.seat_samples().len()]);
        assert_eq!(j.ground_seated(1.0, -1.0, 10.0, &jo), 10.0, "on the joining road: its ground");
    }

    #[test]
    fn a_road_under_the_deck_and_a_railway_keep_their_ground() {
        let c = scene(Some(Part { pts: vec![[30.0, -40.0], [30.0, 40.0]], hw: 3.0 }));
        assert_eq!(c.ground(30.0, 0.0, 10.0), 10.0);
        // (kept to 3 + 0.5 + 1 + 1 m off its line, then 1:2 down to the soffit's need)
        assert_eq!(c.ground(35.5, 1.0, 10.0), 10.0);
        assert!((c.ground(36.5, 1.0, 10.0) - 9.5).abs() < 1e-12);
        assert!((c.ground(42.0, 1.0, 10.0) - 8.5).abs() < 1e-12);
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let ends = Ends::new(&br, vec![], &[], 1.0);
        let r = Ceil::new(ends, &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 }],
                          &[vec![[20.0, -40.0], [20.0, 40.0]]]);
        assert_eq!(r.ground(21.0, 0.0, 10.0), 10.0);
        assert!((r.ground(30.0, 0.0, 10.0) - 8.5).abs() < 1e-12);
        assert!((r.ground(27.0, 0.0, 10.0) - 9.5).abs() < 1e-12);
    }

    #[test]
    fn an_end_going_on_onto_another_deck_is_not_eased() {
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }, Part { pts: straight(60.0, 120.0, 0.0), hw: 5.0 }];
        let ends = Ends::new(&br, vec![], &[], 1.0);
        let d = |a: f64, b: f64| Deck { pts: straight(a, b, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 };
        let c = Ceil::new(ends, &[d(0.0, 60.0), d(60.0, 120.0)], &[]);
        assert!((c.ground(59.0, 0.0, 10.0) - 8.5).abs() < 1e-12);
        assert!((c.ground(61.0, 0.0, 10.0) - 8.5).abs() < 1e-12);
    }

    #[test]
    fn a_nodes_value_is_its_own_decks_whatever_other_decks_were_read() {
        // (M5 r5: a caller reads the decks near its own box; a deep deck far off changes no node of the first, even
        // where a ground road beside it limits a deep cut: the ground far over the deck)
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: vec![[30.0, 9.0], [30.0, 60.0]], hw: 3.0 }];
        let a = Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 0.6 };
        let far = Deck { pts: straight(500.0, 560.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 8.0 };
        let c1 = Ceil::new(Ends::new(&br, gr.clone(), &[], 1.0), &[a.clone()], &[vec![[45.0, 8.0], [45.0, 80.0]]]);
        let c2 = Ceil::new(Ends::new(&br, gr.clone(), &[], 1.0), &[a, far], &[vec![[45.0, 8.0], [45.0, 80.0]]]);
        let mut cut = 0;
        for i in -20..140 {
            for j in -20..20 {
                let (x, y) = (i as f64 * 0.5, j as f64 * 0.5);
                for z in [10.0, 30.0] {
                    let g = c1.ground(x, y, z);
                    assert_eq!(g.to_bits(), c2.ground(x, y, z).to_bits(), "{x} {y} {z}");
                    if g < z { cut += 1; }
                }
            }
        }
        assert!(cut > 0);
    }

    #[test]
    fn the_order_and_copies_of_the_decks_change_nothing_and_the_input_file_runs_again() {
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }];
        let a = Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0, 10.5, 11.0], hw: 5.0, depth: 1.2 };
        let mut rv = a.clone();
        rv.pts.reverse();
        rv.h.reverse();
        let b = Deck { pts: vec![[20.0, -20.0], [20.0, 20.0]], h: vec![9.0, 9.0], hw: 4.0, depth: 0.8 };
        let c1 = Ceil::new(Ends::new(&br, gr.clone(), &[], 1.0), &[a.clone(), b.clone()], &[]);
        let c2 = Ceil::new(Ends::new(&br, gr.clone(), &[], 1.0), &[b.clone(), rv, a.clone()], &[]);
        for i in -20..140 {
            for j in -50..50 {
                let (x, y) = (i as f64 * 0.5, j as f64 * 0.5);
                assert_eq!(c1.ground(x, y, 12.0).to_bits(), c2.ground(x, y, 12.0).to_bits());
            }
        }
        let bytes = encode_input(&br, &gr, &[], 1.0, None, &[a, b], &[]);
        let (o1, n, hit) = run_input(&bytes).unwrap();
        let (o2, _, _) = run_input(&bytes).unwrap();
        assert_eq!(o1, o2);
        assert!(n > 0 && hit > 0);
    }
}
