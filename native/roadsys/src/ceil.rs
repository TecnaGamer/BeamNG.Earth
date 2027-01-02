//! M5 (BNE_ROADSYS=surface; bridgerewrite/DESIGN.md G5 / D5): the ground under a deck at most at its soffit less
//! CLEAR_UNDER_M. A pure function of the hand-over's ends (handover.rs `Ends`: its drop, its skewed end lines and its
//! ground roads) and the decks round a place as the bridge chains published them (each part's line in the frame, its
//! top's heights per vertex, its half width and its structure's drawn depth), so every evaluator of the physics ground
//! (the terrain blocks, the skins, the content's drawn ground, the hand-over's lattice) lowers a node by its own
//! position alone, whoever asks: `Ceil::ground` = min(the ground less the hand-over's drop, the ceiling there).
//!
//! The ceiling under a deck part at arc t: its top there less `need`, need = the depth + CLEAR_UNDER_M, eased in from a
//! free end (an end no other deck goes on from, at a hand-over's end one passing over or under it by more than ON_ONTO_M counting as none): none for the first D0_SQUARES lattice squares (the hand-over's own,
//! where the deck meets its ground on the terrain's nodes), then the hand-over's DROP_M up to FULL_M, then deeper by
//! RAMP per m (a 1:2 abutment slope) until the whole need. A node on another ground road's surface (a road under the
//! deck, a twin beside it) or on a railway keeps its ground, as the drop's does, and the lattice square round
//! it; farther the cut eases in at 1:2 (SIDE_RAMP). Low decks only: a deck high over its
//! ground has its ceiling far over it.
//!
//! Ground standing OVER a deck's top at a hand-over end (Fort Pitt, 2026-12-26: a 3 m service road's fill, 4 m over the
//! motorway deck's last metres, across its lanes) is no ground the deck meets. In the first D0_SQUARES squares it is cut
//! to DROP_M under the deck's top (`over_top`), as past them; within END_TOL_M of the top it stays: those nodes are the
//! hand-over's, which builds the deck to them, and a cut one would change its choices. A ground road at least NARROW_M
//! narrower than the end's approach that joins or crosses it (`lost`: its ground gives way to the approach's right at the
//! end line) keeps nothing over the top there, and where its fill reaches under the deck another road keeps its own
//! surface alone: whole to FULL_M along the deck, eased out to REACH_M. At or under the deck's top nothing changes.
//!
//! IEEE + - * / and sqrt only, BTreeMap / sorted Vec, so the same bytes on every platform.
use crate::geom::*;
use crate::handover::{head, seg_seg_dist, Ends, Part, SkewIn, CLEAR_M, D0_SQUARES, DROP_M, END_TOL_M, FULL_M, JOIN_M, REACH_M};
use std::collections::{BTreeMap, BTreeSet};

pub const CLEAR_UNDER_M: f64 = 0.3;  // m under the soffit the ground stays at least (G5)
pub const RAMP: f64 = 0.5;           // m of need per m along the deck past FULL_M from a free end (1:2)
pub const COVER_M: f64 = 0.5;        // a deck end within another deck's half width + this goes on onto it (not free)
pub const ON_ONTO_M: f64 = 3.0;      // m ... its top this near that end's at most: a ramp passing far over the end carries nothing on
pub const RAIL_HW_M: f64 = 4.0;      // a railway's bed (double track and its ballast shoulders): its line + this keeps its ground
pub const KEEP_PAST_M: f64 = 1.0;    // m past a ground road's surface (half width + CLEAR_M) + one lattice square its
                                     // ground is kept whole (its drawn surface wider than the plain width, the
                                     // lattice's squares round it flat: its mesh, draped node by node, is never under
                                     // the terrain's interpolation) ...
pub const SIDE_RAMP: f64 = 0.5;      // ... then cut at most this per m farther (a 1:2 slope down under the deck)
pub const NARROW_M: f64 = 1.5;       // m of half width (a 3 m lane in all) a road is narrower than an approach by to give way to it: both
                                     // the map's plain widths (a deck's may be its cross-section's), two of one class never
pub const SAME_LEVEL_M: f64 = 1.0;   // m a deck's top and the ground may differ for an approach beside it to be one pavement with it
pub const CELL_M: f64 = 8.0;         // the segments' index square
pub const ALLOW_CAP_M: f64 = 8.3;    // (M5 r5) a ground road or railway limits a deck's cut only within the deck's own
                                     // need (its depth + CLEAR_UNDER_M, at most this: the deepest structure's, 8 m +
                                     // 0.3) of its keep (its distance past it * SIDE_RAMP), the reach the cell's deepest
                                     // deck's need gave before: so a node's value is its own decks' whatever other decks
                                     // a caller read

/// One deck part: its line in the frame, its top's height per vertex (the frame's own heights as the evaluators'
/// ground has them), its half width and its structure's drawn depth.
#[derive(Clone, Debug)]
pub struct Deck { pub pts: Vec<P2>, pub h: Vec<f64>, pub hw: f64, pub depth: f64 }

/// Ground in the query that a deck from the direct footprint read can cover. That ground alone needs
/// the full search for other decks affecting the end ease. Bounds are enu_bounds rows (xmin,xmax,ymin,ymax).
pub fn covered_box(query: [f64; 4], bounds: &[[f64; 4]], pad: f64) -> Option<[f64; 4]> {
    let mut covered: Option<[f64; 4]> = None;
    for &[xmin, xmax, ymin, ymax] in bounds {
        if ![xmin, xmax, ymin, ymax].iter().all(|v| v.is_finite()) { return None; }
        let a = [(xmin - pad).max(query[0]), (ymin - pad).max(query[1]),
                 (xmax + pad).min(query[2]), (ymax + pad).min(query[3])];
        if a[0] <= a[2] && a[1] <= a[3] {
            covered = Some(match covered {
                None => a,
                Some(b) => [b[0].min(a[0]), b[1].min(a[1]), b[2].max(a[2]), b[3].max(a[3])],
            });
        }
    }
    covered
}

#[derive(Clone, Debug)]
struct DeckC {
    line: Line,
    h: Vec<f64>,
    hw: f64,
    depth: f64,
    free: [bool; 2],
    end_of: [Option<usize>; 2],     // the hand-over's end at each end (its skewed end line), when one lies there
    skip: BTreeSet<usize>,          // the ground parts that are its approaches (their surface goes on from its ends)
    lost: [BTreeSet<usize>; 2],     // per end: narrower ground parts whose line meets its approach within REACH_M of it. They
                                    // count within REACH_M along the deck alone: a node there (HALF_MAX_M off at most)
                                    // has the approach and the road within the 60 m every caller reads round its box
}

/// Which ground roads and railways limit a cut (Ceil::allow).
#[derive(Clone, Copy, PartialEq, Debug)]
enum Keep {
    All,        // each its surface and the 1:2 slope beside it
    Lost,       // the deck's lost roads alone, as far as a 1:2 slope from ALLOW_CAP_M goes: may their fill lie here?
    Surface,    // each its own surface (and one lattice square: its drawn edge lies flat), the lost roads nothing
}

#[derive(Clone, Debug, Default)]
pub struct Ceil {
    pub ends: Ends,
    decks: Vec<DeckC>,
    rails: Vec<Vec<P2>>,
    seg_grid: BTreeMap<(i64, i64), Vec<(u32, u32)>>,       // (deck, segment) by index square
    gnd_grid: BTreeMap<(i64, i64), Vec<(u32, u32, u8)>>,   // (part, segment, 0 ground / 1 rail) by index square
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

/// Does deck d carry on another deck's end at p? p within its band, and (z: that end's top) its top there not ON_ONTO_M
/// over or under it.
fn carries_on(d: &DeckC, p: P2, z: Option<f64>) -> bool {
    d.line.p.windows(2).enumerate().any(|(s, w)| {
        let (dist, u, _raw) = seg_near(p, w[0], w[1]);
        dist <= d.hw + COVER_M && z.map_or(true, |z| absf(d.h[s] + (d.h[s + 1] - d.h[s]) * u - z) <= ON_ONTO_M)
    })
}

/// The ceiling where the ground stands `over` m over a deck's top, with no step in the ground's height: DROP_M under the
/// top, the hand-over's own (at the top itself the two surfaces were one, the ground a few cm through the drawn deck). In
/// the first squares eased from the ground's own height at END_TOL_M over the top (None: within that, where the deck is
/// built to the ground) to the whole at twice that; past them as far under the top as the ground is over it.
fn over_top(top: f64, over: f64, first: bool) -> Option<f64> {
    if !(over > if first { END_TOL_M } else { 0.0 }) { return None; }
    let c = if first { END_TOL_M - (over - END_TOL_M) * ((END_TOL_M + DROP_M) / END_TOL_M) } else { -over };
    Some(top + if c > -DROP_M { c } else { -DROP_M })
}

/// Does q lie beside the line: its nearest point (ties: the first segment's) none of the line's two ends?
fn beside(q: P2, p: &[P2]) -> bool {
    let mut best: Option<(f64, usize, f64)> = None;
    for (s, w) in p.windows(2).enumerate() {
        let (d, _u, raw) = seg_near(q, w[0], w[1]);
        if best.map_or(true, |b| d < b.0) { best = Some((d, s, raw)); }
    }
    best.map_or(false, |(_d, s, raw)| !(s == 0 && raw <= 0.0) && !(s + 2 == p.len() && raw >= 1.0))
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
            end_of: [None, None], skip: BTreeSet::new(), lost: [BTreeSet::new(), BTreeSet::new()],
        }).collect();
        // (an end on another deck's band goes on onto it: not free. Not one that only lies under a deck or over one: in
        // Pittsburgh a street's bridge ends right under a ramp 11 m above, GitHub #1457; its ground was cut to the whole
        // need up to the mapped end, and the skewed end's other side, which no deck covers, was a pit 1.3 m deep in the lane)
        for i in 0..out.len() {
            for side in 0..2 {
                let p = if side == 0 { out[i].line.p[0] } else { *out[i].line.p.last().unwrap() };
                // the hand-over's end there (its skew; its approaches)
                let mut best: Option<(f64, usize)> = None;
                for (k, e) in ends.ends.iter().enumerate() {
                    let dd = norm(sub(e.p, p));
                    if dd < JOIN_M && best.map_or(true, |b| dd < b.0) { best = Some((dd, k)); }
                }
                out[i].end_of[side] = best.map(|b| b.1);
                // (an end that is no hand-over's keeps the whole cut under any deck: nothing builds its first squares to
                // the ground, which would stand over it there)
                let z = best.map(|_| if side == 0 { out[i].h[0] } else { *out[i].h.last().unwrap() });
                out[i].free[side] = !(0..out.len()).any(|j| j != i && carries_on(&out[j], p, z));
                if let Some((_, k)) = best {
                    out[i].skip.extend(ends.ends[k].approach.iter().copied());
                    out[i].skip.extend(ends.ends[k].junction.iter().copied());
                }
                for (gi, g) in ends.grounds.iter().enumerate() {
                    if norm(sub(g.pts[0], p)) < JOIN_M || norm(sub(*g.pts.last().unwrap(), p)) < JOIN_M { out[i].skip.insert(gi); }
                }
            }
        }
        // (the lost roads, once every end's approaches are known)
        for d in out.iter_mut() {
            for side in 0..2 {
                let Some(k) = d.end_of[side].filter(|_| d.free[side]) else { continue };
                let e = &ends.ends[k];
                for &ai in &e.approach {
                    let mut a = ends.grounds[ai].pts.clone();
                    if norm(sub(a[0], e.p)) > norm(sub(a[a.len() - 1], e.p)) { a.reverse(); }
                    let a = head(&a, REACH_M);
                    for (gi, g) in ends.grounds.iter().enumerate() {
                        if !(g.hw + NARROW_M <= ends.grounds[ai].hw) || d.skip.contains(&gi) || d.lost[side].contains(&gi) { continue; }
                        let bb = &ends.gbb[gi];       // (grown by more than 0: JOIN_M more covers the test below)
                        if a.iter().all(|q| q[0] < bb[0] - JOIN_M) || a.iter().all(|q| q[0] > bb[2] + JOIN_M)
                            || a.iter().all(|q| q[1] < bb[1] - JOIN_M) || a.iter().all(|q| q[1] > bb[3] + JOIN_M) { continue; }
                        if g.pts.windows(2).any(|v| a.windows(2).any(|w| seg_seg_dist(v[0], v[1], w[0], w[1]) <= JOIN_M)) {
                            d.lost[side].insert(gi);
                        }
                    }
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
        Ceil { ends, decks: out, rails: rl, seg_grid, gnd_grid }
    }

    pub fn count(&self) -> usize { self.decks.len() }

    /// m deck `di`'s ceiling may cut the ground at q by beside the ground roads (other than its approaches) and the
    /// railways round it: none within their surface (half width + CLEAR_M, a railway's bed RAIL_HW_M) + KEEP_PAST_M +
    /// one lattice square, then SIDE_RAMP per m up to the deck's own need (f64::INFINITY: none nearer; M5 r5).
    /// An approach counts too where the deck runs along it at one height (top: the deck's there, z: the ground's): a ramp
    /// leaving its motorway on a bridge tagged from the split on lies on the motorway's own pavement there, drawn as
    /// ground; cut under the ramp's soffit, the motorway's lanes had a 1.75 m trench (GitHub #1762).
    /// who: the roads and railways asked, and how much of its ground each keeps (Keep); near: the ends whose lost roads count.
    fn allow(&self, di: usize, q: P2, top: f64, z: f64, who: Keep, near: [bool; 2]) -> f64 {
        let Some(v) = self.gnd_grid.get(&(cell_of(q[0]), cell_of(q[1]))) else { return f64::INFINITY };
        let keep = KEEP_PAST_M + self.ends.s;
        let cap = if who == Keep::Lost { ALLOW_CAP_M } else { (self.decks[di].depth + CLEAR_UNDER_M).min(ALLOW_CAP_M) };
        let mut best = f64::INFINITY;
        for &(pi, s, kind) in v {
            let (pi, s) = (pi as usize, s as usize);
            let lost = kind == 0 && (0..2).any(|e| near[e] && self.decks[di].lost[e].contains(&pi));
            let out = match who { Keep::All => false, Keep::Lost => !lost, Keep::Surface => lost };
            if out { continue; }
            // (m past the ground road's or railway's keep; an approach's is its own surface whoever asks)
            let keep = if who == Keep::Surface { self.ends.s } else { keep };
            let mut own = false;
            let past = if kind == 0 {
                let g: &Part = &self.ends.grounds[pi];
                let (dist, _u, raw) = seg_near(q, g.pts[s], g.pts[s + 1]);
                own = self.decks[di].skip.contains(&pi);
                if own && (!(absf(top - z) <= SAME_LEVEL_M) || (s == 0 && raw <= 0.0) || (s + 2 == g.pts.len() && raw >= 1.0)) { continue; }
                // (an approach with a vertex just past the end line is not beside the deck: its second segment, clamped,
                // had kept a fill up to 1 m over the deck's top)
                if own && who == Keep::Surface && !beside(q, &g.pts) { continue; }
                // (an approach's own surface alone: the ramp's drawn deck begins right beside it)
                dist - (g.hw + if own { 0.0 } else { CLEAR_M + keep })
            } else {
                let r = &self.rails[pi];
                seg_near(q, r[s], r[s + 1]).0 - (RAIL_HW_M + keep)
            };
            if past > 0.0 && who == Keep::Surface && !own { continue; }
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
            let (mut sf, mut hand) = (f64::INFINITY, false);       // (hand: that end is a hand-over's)
            for side in 0..2 {
                if !d.free[side] { continue; }
                let along = match d.end_of[side] {
                    Some(k) => self.ends.local(k, q).0,
                    None => if side == 0 { t } else { d.line.len() - t },
                };
                if along < sf { sf = along; hand = d.end_of[side].is_some(); }
            }
            // the ground over the deck's top: the first squares of a hand-over end, and near it a lost road's fill
            let first = sf < d0;
            if first && !(hand && sf >= 0.0) { continue; }
            // (by the arc along the deck itself: an end's local stops counting at its path's length)
            let arc = [t, d.line.len() - t];
            let near = [arc[0] < REACH_M && !d.lost[0].is_empty(), arc[1] < REACH_M && !d.lost[1].is_empty()];
            if first || near[0] || near[1] {
                if let Some(mut c) = over_top(top, z - top, first).filter(|c| *c < best) {
                    let fill = (near[0] || near[1]) && self.allow(di, q, top, z, Keep::Lost, near).is_finite();
                    if first || fill {
                        let a = self.allow(di, q, top, z, if fill { Keep::Surface } else { Keep::All }, near);
                        if a.is_finite() && c < z - a { c = z - a; }
                        if !first {
                            // (the whole cut to FULL_M from the end, none from REACH_M)
                            let m = match near { [true, true] => arc[0].min(arc[1]), [true, false] => arc[0], _ => arc[1] };
                            if m > FULL_M { c = z - (z - c) * ((REACH_M - m) / (REACH_M - FULL_M)); }
                        }
                        if c < best { best = c; }
                    }
                }
            }
            if first { continue; }
            let past = sf - FULL_M;
            let need = (d.depth + CLEAR_UNDER_M).min(DROP_M + if past > 0.0 { past * RAMP } else { 0.0 });
            let mut c = top - need;
            if c >= best || c >= z { continue; }
            let a = self.allow(di, q, top, z, Keep::All, [false; 2]);
            if a.is_finite() && c < z - a { c = z - a; }
            if c < best { best = c; }
        }
        best
    }

    /// The physics ground at (x, y) from the ground z there: the hand-over's drop, then the ceiling.
    pub fn ground(&self, x: f64, y: f64, z: f64) -> f64 {
        let z = z - self.ends.drop_at(x, y);
        let c = self.ceil_under(x, y, z);
        if c < z { c } else { z }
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

    #[test]
    fn discovery_covers_each_direct_footprint_up_to_the_query_edges() {
        let query = [-10.0, -20.0, 10.0, 20.0];
        let east = [7.0, 30.0, 1.0, 3.0];
        let west = [-8.0, -5.0, -17.0, -16.0];
        let far = [-50.0, 40.0, 26.0, 60.0];
        assert_eq!(covered_box(query, &[far], 5.0), None);
        assert_eq!(covered_box(query, &[east, far, west], 5.0), Some([-10.0, -20.0, 10.0, 8.0]));
        assert_eq!(covered_box(query, &[east, [f64::NAN; 4]], 5.0), None);
    }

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
    fn a_motorway_keeps_its_ground_where_a_ramps_deck_runs_along_it() {
        // a ramp's deck from the split at x = 0, 1 m aside per 20 m; the motorway goes on straight past it, both at 10.0
        let ramp = vec![[0.0, 0.0], [100.0, 5.0], [200.0, 40.0]];
        let br = vec![Part { pts: ramp.clone(), hw: 4.0 }];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 6.0 }, Part { pts: straight(0.0, 200.0, 0.0), hw: 6.0 }];
        let at = |h: f64| Ceil::new(Ends::new(&br, gr.clone(), &[], 1.0), &[Deck { pts: ramp.clone(), h: vec![h; 3], hw: 4.0, depth: 1.45 }], &[]);
        let c = at(10.0);
        for x in [10.0, 40.0, 80.0] { assert_eq!(c.ground(x, 3.0, 10.0), 10.0, "x {}", x); }
        // clear of the motorway the ground lies under the ramp's soffit as before
        assert!((c.ground(180.0, 33.0, 10.0) - (10.0 - 1.75)).abs() < 1e-9);
        // a deck well under the ground is no pavement of its approach's: cut as before
        assert!(at(8.0).ground(40.0, 3.0, 10.0) < 8.0);
        // and the approach that ends at the deck keeps nothing under it
        assert!(c.ground(-3.0, 0.0, 10.0) == 10.0);
    }

    /// m over the deck's top (10.0) the ground h over it ends at
    fn over(c: &Ceil, x: f64, y: f64, h: f64) -> f64 { c.ground(x, y, 10.0 + h) - 10.0 }

    #[test]
    fn ground_over_a_decks_first_squares_is_cut_under_its_top() {
        let c = scene(None);
        for x in [0.0, 0.5, 1.0, 1.4, 58.7, 59.5, 60.0] {
            for y in [-4.5, 0.0, 4.5] {
                for h in [0.6, 1.0, 4.0] { assert!((over(&c, x, y, h) + 0.3).abs() < 1e-9, "{x} {y} {h}"); }
                // the ground the deck meets, and a lower one: as it was, to the bit (the hand-over builds on those nodes)
                for h in [0.3 - 1e-9, 0.1, 0.0, -0.2, -3.0] { assert_eq!(c.ground(x, y, 10.0 + h), 10.0 + h, "{x} {y} {h}"); }
            }
        }
        // no step in the ground's height: down from its own at END_TOL_M over the top to DROP_M under it at twice that
        assert!((over(&c, 1.0, 0.0, 0.3 + 1e-6) - 0.3).abs() < 1e-5);
        assert!(over(&c, 1.0, 0.0, 0.45).abs() < 1e-12);
        // the graded road up to the abutment, beside the deck, and past the first squares: as before
        assert_eq!(over(&c, -0.5, 0.0, 4.0), 4.0);
        assert_eq!(over(&c, 1.0, 5.5, 4.0), 4.0);
        assert!((over(&c, 7.0, 0.0, 4.0) + 1.3).abs() < 1e-12);
    }

    #[test]
    fn a_narrow_roads_fill_across_a_deck_end_does_not_stand_over_the_deck() {
        // (Fort Pitt: a 3 m service road ending on the approach 2 m before the end line, coming in over the deck's side)
        let joins = Part { pts: vec![[1.0, 40.0], [1.0, 7.0], [-2.0, 0.0]], hw: 1.5 };
        let crosses = Part { pts: vec![[-2.0, -40.0], [-2.0, 40.0]], hw: 1.5 };
        for g in [joins, crosses] {
            let c = scene(Some(g));
            for x in [0.0, 0.5, 1.0, 1.4] { for y in [-4.5, 0.0, 4.5] { assert!((over(&c, x, y, 4.0) + 0.3).abs() < 1e-12, "{x} {y}"); } }
            // past the first squares under the deck's top, not over it
            for x in [1.6, 2.0, 3.0, 4.0] { for y in [0.0, 4.5] { assert!(over(&c, x, y, 4.0) <= -0.3 + 1e-12, "{x} {y}"); } }
            // at the deck's level the road is a street meeting it there: its ground as it was
            for x in [0.5, 1.0] { assert_eq!(c.ground(x, 4.5, 10.2), 10.2); }
        }
    }

    #[test]
    fn an_approach_with_a_vertex_near_the_end_keeps_no_fill_over_the_deck() {
        // (Fort Pitt's approach: vertices 2.1 and 4.7 m from the end line; the fill 0.9 m over the deck there)
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let gr = vec![Part { pts: vec![[-50.0, 0.0], [-4.7, 0.0], [-2.1, 0.0], [0.0, 0.0]], hw: 5.0 },
                      Part { pts: vec![[-2.1, -40.0], [-2.1, 0.0]], hw: 1.5 }];
        let c = Ceil::new(Ends::new(&br, gr, &[], 1.0), &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 }], &[]);
        assert!((over(&c, 1.0, 0.0, 0.9) + 0.3).abs() < 1e-12);
        assert!((over(&c, 2.0, 0.0, 1.2) + 0.3).abs() < 1e-12);
    }

    #[test]
    fn a_road_that_does_not_give_way_at_the_end_keeps_its_ground() {
        // as wide as the deck, across its approach
        let c = scene(Some(Part { pts: vec![[-2.0, -40.0], [-2.0, 40.0]], hw: 5.0 }));
        assert_eq!(over(&c, 1.0, 0.0, 4.0), 4.0);
        // narrower, along the deck's side, meeting no approach: its surface and the slope beside it
        let c = scene(Some(Part { pts: vec![[-40.0, 7.0], [40.0, 7.0]], hw: 2.0 }));
        assert_eq!(over(&c, 1.0, 4.0, 4.0), 4.0);
        assert!((over(&c, 3.0, 4.0, 4.0) - 3.7).abs() < 1e-12);       // (the hand-over's drop alone, as before)
        // a wider road beside a lost road's fill keeps its own surface and a lattice square past it, no slope
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }, Part { pts: vec![[-2.0, -40.0], [-2.0, 0.0]], hw: 1.5 },
                      Part { pts: straight(-40.0, 40.0, 9.0), hw: 6.0 }];
        let c = Ceil::new(Ends::new(&br, gr, &[], 1.0), &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 }], &[]);
        assert_eq!(over(&c, 1.0, 2.0, 4.0), 4.0);
        assert!((over(&c, 1.0, 1.0, 4.0) + 0.3).abs() < 1e-12);
        // and a railway's bed
        let ends = Ends::new(&br, vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }], &[], 1.0);
        let c = Ceil::new(ends, &[Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 }], &[vec![[1.0, -40.0], [1.0, 40.0]]]);
        assert_eq!(over(&c, 1.0, 0.0, 4.0), 4.0);
    }

    #[test]
    fn a_street_of_the_approachs_class_does_not_give_way_whatever_the_decks_cross_section() {
        // (the deck's half width its cross-section's, 5.5; the approach's 3.75 and the street's the map's plain widths)
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 3.75 }];
        let deck = Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.5, depth: 1.2 };
        let at = |street: f64| {
            let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 3.75 }, Part { pts: vec![[-2.0, -40.0], [-2.0, 40.0]], hw: street }];
            Ceil::new(Ends::new(&br, gr, &[], 1.0), &[deck.clone()], &[])
        };
        for street in [3.75, 3.65, 3.0] { assert_eq!(over(&at(street), 1.0, 4.0, 4.0), 4.0, "{street}"); }
        assert!((over(&at(1.5), 1.0, 4.0, 4.0) + 0.3).abs() < 1e-12);
    }

    #[test]
    fn a_road_giving_way_counts_near_the_end_alone() {
        // a narrow frontage road leaving the approach and running beside a long deck, its fill over the deck's top: far
        // along, a node has one value whether its caller read the end's approach or not, and the road its ground
        let br = vec![Part { pts: straight(0.0, 400.0, 0.0), hw: 7.0 }];
        let deck = Deck { pts: straight(0.0, 400.0, 0.0), h: vec![10.0; 3], hw: 7.0, depth: 1.2 };
        let side = Part { pts: vec![[-5.0, 0.0], [10.0, -8.0], [395.0, -8.0]], hw: 2.5 };
        let at = |gr: Vec<Part>| Ceil::new(Ends::new(&br, gr, &[], 1.0), &[deck.clone()], &[]);
        let with = at(vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 7.0 }, side.clone()]);
        let without = at(vec![side]);
        let mut kept = 0;
        for i in 10..=390 {
            for j in -7..=7 {
                for h in [0.2, 1.5, 4.0] {
                    let (x, y) = (i as f64, j as f64);
                    let g = with.ceil_under(x, y, 10.0 + h);
                    assert_eq!(g.to_bits(), without.ceil_under(x, y, 10.0 + h).to_bits(), "{x} {y} {h}");
                    if !(g < 10.0 + h) { kept += 1; }
                }
            }
        }
        assert!(kept > 0);
        // a slip road climbing beside the deck keeps its lane there
        let slip = Part { pts: vec![[-5.0, 0.0], [20.0, -5.0], [60.0, -13.0]], hw: 2.5 };
        let c = at(vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 7.0 }, slip]);
        for (x, y) in [(10.0, -3.0), (20.0, -5.0), (30.0, -7.0)] {
            let z = 10.0 + 0.05 * (x + 5.0);
            assert!(!(c.ceil_under(x, y, z) < z), "{x}");
        }
        // and no step where the cut ends: whole to 5 m from the end, none at 10 m
        let c = scene(Some(Part { pts: vec![[1.0, -40.0], [1.0, -6.0], [-2.0, 0.0]], hw: 1.5 }));
        let at = |x: f64| c.ceil_under(x, 0.0, 10.4).min(10.4);
        let mut last = at(1.6);
        for k in 0..100 { let v = at(1.6 + k as f64 * 0.1); assert!((v - last).abs() < 0.11, "{k} {last} {v}"); last = v; }
    }

    #[test]
    fn a_motorway_keeps_its_ground_at_a_ramps_deck_end_beside_it() {
        // (GitHub #1762's scene at the split: the motorway banked 0.8 m over the ramp's top is still its pavement)
        let ramp = vec![[0.0, 0.0], [100.0, 5.0], [200.0, 40.0]];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 6.0 }, Part { pts: straight(0.0, 200.0, 0.0), hw: 6.0 }];
        let c = Ceil::new(Ends::new(&[Part { pts: ramp.clone(), hw: 4.0 }], gr, &[], 1.0),
                          &[Deck { pts: ramp, h: vec![10.0; 3], hw: 4.0, depth: 1.45 }], &[]);
        for x in [0.5, 1.0, 1.3] { for z in [10.0, 10.8] { assert_eq!(c.ground(x, 3.0, z), z, "{x} {z}"); } }
    }

    #[test]
    fn a_lower_decks_end_is_cut_under_an_upper_deck_and_the_upper_alone_changes_nothing() {
        let br = vec![Part { pts: straight(0.0, 60.0, 0.0), hw: 5.0 }, Part { pts: vec![[1.0, -30.0], [1.0, 30.0]], hw: 5.0 }];
        let gr = vec![Part { pts: straight(-50.0, 0.0, 0.0), hw: 5.0 }];
        let low = Deck { pts: straight(0.0, 60.0, 0.0), h: vec![10.0; 3], hw: 5.0, depth: 1.2 };
        let up = Deck { pts: vec![[1.0, -30.0], [1.0, 30.0]], h: vec![16.0; 2], hw: 5.0, depth: 1.2 };
        // (the lower deck's own end lies in the upper's plan, 6 m under it: a free end like any other, its ground cut to
        // DROP_M under its top there and to the whole need farther in)
        let c = Ceil::new(Ends::new(&br, gr.clone(), &[], 1.0), &[low.clone(), up.clone()], &[]);
        assert!((c.ground(1.0, 0.0, 12.0) - 9.7).abs() < 1e-12);
        assert!((c.ground(3.0, 0.0, 12.0) - 9.7).abs() < 1e-12);
        assert!((c.ground(8.0, 0.0, 12.0) - 8.5).abs() < 1e-12);
        let c = Ceil::new(Ends::new(&br, gr, &[], 1.0), &[up], &[]);
        assert_eq!(c.ground(1.0, 0.0, 12.0), 12.0);
    }

    /// (#1457) A street's bridge ends along a skewed line right under a ramp far above it. Where the line lies inside the
    /// mapped end no deck covers the ground: it stays there, as without the ramp. A deck at the end's own height carries
    /// the road on: the ground under both is cut whole.
    #[test]
    fn a_ramp_far_over_a_skewed_end_digs_no_pit_before_it() {
        let b = vec![[0.3, 0.2], [40.3, 0.2]];
        let gr = vec![Part { pts: vec![[-40.0, 0.2], [0.3, 0.2]], hw: 4.0 },
                      Part { pts: vec![[20.3 - 25.0, 0.2 - 43.30127018922193], [20.3 + 25.0, 0.2 + 43.30127018922193]], hw: 3.5 }];
        let over = vec![[0.3, -30.0], [0.3, 30.0]];
        let run = |h: Option<f64>| {
            let ends = Ends::new_skewed(&[Part { pts: b.clone(), hw: 4.0 }], gr.clone(), &[], 1.0, Some((&Vec::new(), &[], &[])));
            assert!(ends.ends.iter().any(|e| e.sk != 0.0));
            let mut decks = vec![Deck { pts: b.clone(), h: vec![10.0; 2], hw: 4.0, depth: 1.0 }];
            if let Some(h) = h { decks.push(Deck { pts: over.clone(), h: vec![h; 2], hw: 5.0, depth: 1.0 }); }
            Ceil::new(ends, &decks, &[])
        };
        let (alone, far) = (run(None), run(Some(21.0)));
        for (x, y) in [(0.5, 3.0), (1.0, 3.0), (1.5, 3.0), (1.0, 2.0)] { assert_eq!(far.ground(x, y, 10.0), 10.0, "{x} {y}"); }
        for i in 0..80 { for j in -8..9 {
            let (x, y) = (i as f64 * 0.5, j as f64 * 0.5);
            assert_eq!(far.ground(x, y, 10.0).to_bits(), alone.ground(x, y, 10.0).to_bits(), "{x} {y}");
            // (a ramp passing under the end is none that goes on either; the ground is under that one too)
            assert!(run(Some(4.0)).ground(x, y, 10.0) <= alone.ground(x, y, 10.0));
        } }
        // (a ramp that winds round: the turn at the end's own height carries on, whichever turn is nearer)
        let ends = Ends::new(&[Part { pts: b.clone(), hw: 4.0 }], gr.clone(), &[], 1.0);
        let wind = Deck { pts: vec![[0.3, -30.0], [0.3, 30.0], [-2.7, 30.0], [-2.7, -30.0]], h: vec![18.0, 18.0, 10.0, 10.0], hw: 5.0, depth: 1.0 };
        let c = Ceil::new(ends, &[Deck { pts: b.clone(), h: vec![10.0; 2], hw: 4.0, depth: 1.0 }, wind], &[]);
        assert!(c.ground(1.0, 0.0, 12.0) <= 8.71);
        // (no ground road from the end: no hand-over there, the ground over the deck is cut under the ramp as before)
        let low = Deck { pts: b.clone(), h: vec![10.0; 2], hw: 4.0, depth: 1.0 };
        let c = Ceil::new(Ends::new(&[Part { pts: b.clone(), hw: 4.0 }], vec![], &[], 1.0), &[low, Deck { pts: over.clone(), h: vec![21.0; 2], hw: 5.0, depth: 1.0 }], &[]);
        for x in [0.5, 1.0, 1.4] { assert!(c.ground(x, 0.0, 14.0) <= 8.71, "{x}"); }
        for h in [10.0, 10.0 + ON_ONTO_M, 10.0 - ON_ONTO_M] { assert!(run(Some(h)).ground(1.0, 3.0, 10.0) <= 8.71, "{h}"); }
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
