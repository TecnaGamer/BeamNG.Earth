//! M3 structures (BNE_ROADSYS=structures; bridgerewrite/DESIGN.md 6.2): the hand-over between a deck and the ground
//! at its free ends, made on the terrain block's own lattice so the step there is 0 mm by construction, and one owner
//! per drivable point there (the deck over its first metres, the terrain before them).
//!
//! Two halves, each a pure function of the map's parts in one frame, that agree node for node:
//!
//! - `Ends::drop_at`: the ground under the first metres of every ground end of a deck lowered by DROP_M (from
//!   D0_SQUARES lattice squares past the end line to FULL_M along the deck, fading out over TAPER_M), within its half
//!   width (+ PAST_EDGE_M): every evaluator of the physics ground applies it (the terrain blocks, the skins and the
//!   content's drawn ground: roads.block_arch_raise), so a lattice node is dropped or not by its own position alone,
//!   whoever asks. A node on another ground road's surface (a road crossing under the deck, a junction at its end)
//!   keeps its ground. A ground end: a deck part's end that no other deck part (nor tunnel) goes on from and where a
//!   ground part of a road begins (the map's own topology: the same in every process).
//! - `zone`: the deck's exact variant for one anchor rebuilt over the lattice squares round each end (its quantised
//!   node heights, the drop known per node): squares with dropped and undropped corners (H) and the dropped squares
//!   of the first BLEND_M (D near) get the deck's top as lattice polygons whose undropped corners are the terrain's own
//!   nodes (same quantised height: a step of 0 there) and whose dropped corners are the deck's top there plus the end's
//!   mismatch faded out over BLEND_M (quintic: a crown or a quantum's difference becomes a gentle slope change, never
//!   a lip); squares with no dropped corner (U: the approach, up to BACK_M back) lose every deck part lying at ground
//!   level (its slab past the end, its end face, buried girders, pads); the deck beyond is kept as it was. The
//!   polygons share every vertex the kept deck has on their edges (no T-cracks, no lips at the seam).
//!
//! IEEE + - * / and sqrt only, sorted containers (BTreeMap), so the same bytes on every platform.
use crate::geom::*;
use std::collections::{BTreeMap, BTreeSet};

pub const D0_SQUARES: f64 = 1.5;     // the drop starts this many lattice squares past the end line (the base deck,
                                     // shown before the anchor's variant, covers every square it touches)
pub const DROP_M: f64 = 0.3;
pub const FULL_M: f64 = 5.0;         // m along the deck from its end: the full drop up to here ...
pub const TAPER_M: f64 = 3.0;        // ... then fading out over this (only the hand-over's metres: a deck farther on
                                     // keeps the ground the plans give it)
pub const PAST_EDGE_M: f64 = 0.15;   // the drop's half width: the part's half width + this (inside the slab: +0.45)
pub const JOIN_M: f64 = 1.0;         // deck / ground parts' ends this near meet (roads.DECK_JOIN_M)
pub const CLEAR_M: f64 = 0.5;        // a ground road's own surface: its half width + this keeps its ground
pub const SEAT_DIR_M: f64 = 2.0;     // (666) an approach's way out of its end, over its first this many m
pub const SEAT_COS: f64 = 0.94;     // (666) ... within 20 degrees of straight on: it carries the deck's line on
pub const BACK_M: f64 = 30.0;        // m before the end line the deck's ground-level parts are cleared
pub const SHARP_M: f64 = 0.25;       // m: the mouth pass's lateral weight of a hand-over node, 1 / (SHARP_M + its distance)^3
pub const BLEND_M: f64 = 6.0;        // m past the hand-over the end's mismatch fades out over (quintic)
pub const END_TOL_M: f64 = 0.30;     // an end hands over when its deck meets its ground this near (the median at its
                                     // nodes; each hand-over node too)
pub const ZRANGE_M: f64 = 0.60;      // a zone square's deck corners lie within this of each other (one surface)
pub const NEAR_UP_M: f64 = 2.0;      // a deck part over the approach squares within this over the end's ground level ...
pub const NEAR_DOWN_M: f64 = 3.0;    // ... and this under it is the deck's own (its slab past the end, parapet ends) ...
pub const OWN_BAND_M: f64 = 0.6;     // ... in the squares whose centre lies within its drop's half width + this
pub const APPROACH_BAND_M: f64 = 1.2;
pub const NEAR_END_M: f64 = 3.0;     // ... (farther back only along the end's mapped approach)
pub const LINE_TOL_M: f64 = 0.01;     // m before the end line a piece of concrete reaches to be a tunnel's floor
pub const TUBE_PAST_SQ: f64 = 0.75;   // lattice squares past a tunnel's portal a square's centre is still along it (over
                                     // half its diagonal: a square the floor's last bit reaches into)
pub const TOP_ON_GROUND_M: f64 = END_TOL_M; // a top there goes only where it lies this near its square's ground (a deck
                                     // bridging a dip there stays)
pub const TOP_OVER_EDGE_M: f64 = 1.0; // m: ... and over none of its corners by more than this (GitHub #1782: the deck past
                                     // the raised ground's edge, that corner 7 m down, was taken: a hole in the lane)
pub const TOP_NEAR_M: f64 = 3.0;      // m: a deck's top this near a node's ground, over or under it, is the node's
pub const REACH_M: f64 = FULL_M + TAPER_M + 2.0;
pub const MIN_PART_M: f64 = 2.0;
/// (630) an approach shorter than this is a stub into a junction: the roads meeting at its far end are the end's own
/// (their surface over the deck's first metres, a roundabout's ring at a deck end, no road under it)
pub const STUB_M: f64 = REACH_M;

#[derive(Clone, Debug)]
pub struct Part { pub pts: Vec<P2>, pub hw: f64 }

#[derive(Clone, Debug)]
pub struct End {
    pub p: P2,
    pub path: Vec<P2>,       // from p into the deck, cut at REACH_M
    pub cum: Vec<f64>,
    pub hw: f64,             // the drop's half width
    pub bb: [f64; 4],
    pub approach: Vec<usize>,
    /// (630) the ground parts meeting a short approach (STUB_M) at its far end: a junction at the end, whose surface
    /// over the deck's first metres is no road under it (on_ground leaves them out, as the approaches)
    pub junction: Vec<usize>,
    /// (M5, 627) the end line (unit, to the left of the way in) when the end is skewed (skew.rs), and its slope against
    /// the way in: a point `lat` to the left of the line in lies on the end line `lat * sk` along it (0: square)
    pub dir: Option<P2>,
    pub sk: f64,
}

#[derive(Clone, Debug, Default)]
pub struct Ends { pub ends: Vec<End>, pub grounds: Vec<Part>, pub gbb: Vec<[f64; 4]>, pub s: f64,
                  /// The tunnel parts among the grounds (with_tubes): their floor slabs are not the deck's.
                  pub tubes: Vec<Part> }

fn dist(a: P2, b: P2) -> f64 { norm(sub(a, b)) }

fn bbox(p: &[P2], grow: f64) -> [f64; 4] {
    let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
    for q in p { b[0] = b[0].min(q[0]); b[1] = b[1].min(q[1]); b[2] = b[2].max(q[0]); b[3] = b[3].max(q[1]); }
    [b[0] - grow, b[1] - grow, b[2] + grow, b[3] + grow]
}

fn inside(b: &[f64; 4], x: f64, y: f64) -> bool { x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3] }

fn length(p: &[P2]) -> f64 { p.windows(2).map(|w| dist(w[0], w[1])).sum() }

/// The polyline from its start, cut at `reach` m (interpolated).
fn head(p: &[P2], reach: f64) -> Vec<P2> {
    let mut out = vec![p[0]];
    let mut acc = 0.0;
    for w in p.windows(2) {
        let l = dist(w[0], w[1]);
        if l <= 0.0 { continue; }
        if acc + l >= reach {
            out.push(lerp(w[0], w[1], (reach - acc) / l));
            return out;
        }
        acc += l;
        out.push(w[1]);
    }
    out
}

fn mmkey(p: &[P2]) -> Vec<I2> { p.iter().map(|&q| mm2(q)).collect() }

/// (627) m a skewed end's tip keeps off another line's surface; the half width taken for a railway or a waterway
pub const TIP_CLEAR_M: f64 = 1.0;
pub const TIP_OTHER_HW_M: f64 = 2.0;
/// the skew's slope eased by these factors in turn until its tip is clear (then square)
pub const TIP_EASE: [f64; 4] = [1.0, 0.75, 0.5, 0.25];

fn seg_seg_dist(a: P2, b: P2, c: P2, d: P2) -> f64 {
    if seg_x(a, b, c, d).is_some() { return 0.0; }
    let pd = |q: P2, x: P2, y: P2| -> f64 {
        let xy = sub(y, x);
        let l2 = dot(xy, xy);
        let u = if l2 > 0.0 { clampf(dot(sub(q, x), xy) / l2, 0.0, 1.0) } else { 0.0 };
        dist(q, add(x, scale(xy, u)))
    };
    pd(a, c, d).min(pd(b, c, d)).min(pd(c, a, b)).min(pd(d, a, b))
}

fn in_tri(q: P2, a: P2, b: P2, c: P2) -> bool {
    let (d1, d2, d3) = (cross(sub(b, a), sub(q, a)), cross(sub(c, b), sub(q, b)), cross(sub(a, c), sub(q, c)));
    !((d1 < 0.0 || d2 < 0.0 || d3 < 0.0) && (d1 > 0.0 || d2 > 0.0 || d3 > 0.0))
}

/// Is the tip of an end at p (t: into the deck, n: its left) skewed by slope k (deck half width hw) clear of the lines'
/// surfaces (each line's half width + TIP_CLEAR_M)? The tip: the triangle past the square end line, between the square
/// corner and the skewed one on the side where the end line runs back over the approach.
fn tip_clear(p: P2, t: P2, n: P2, k: f64, hw: f64, lines: &[(&[P2], u8)], widths: &[f64]) -> bool {
    let side = if k > 0.0 { -1.0 } else { 1.0 };       // (the corner at lateral side * hw lies k * side * hw along t)
    let a = add(p, scale(n, side * hw));
    let c = add(a, scale(t, k * side * hw));
    for (li, (q, _kind)) in lines.iter().enumerate() {
        let r = widths.get(li).copied().unwrap_or(TIP_OTHER_HW_M) + TIP_CLEAR_M;
        for w in q.windows(2) {
            if in_tri(w[0], p, a, c) || in_tri(w[1], p, a, c) { return false; }
            if seg_seg_dist(w[0], w[1], p, a) <= r || seg_seg_dist(w[0], w[1], a, c) <= r || seg_seg_dist(w[0], w[1], c, p) <= r {
                return false;
            }
        }
    }
    true
}

impl Ends {
    /// The ground ends of the deck parts `bridges` (each part's line in the frame, its half width), the ground parts
    /// `grounds` (their lines and half widths: the approaches, and the roads whose surface keeps its ground) and the
    /// tunnel parts' lines; `s` the terrain lattice's square (m). Duplicates (a part read from two cells) count once.
    pub fn new(bridges: &[Part], grounds: Vec<Part>, tunnels: &[Vec<P2>], s: f64) -> Ends {
        Ends::new_skewed(bridges, grounds, tunnels, s, None)
    }

    /// new, the ends skewed by skew.rs's rule when `skew` is given: (the other lines that may pass under a structure
    /// (railways, waterways) with their kinds, per bridge part (bridges' order) the inventory's record or None). The
    /// ground parts are the roads that may pass under (an end's own approaches left out).
    #[allow(clippy::type_complexity)]
    pub fn new_skewed(bridges: &[Part], grounds: Vec<Part>, tunnels: &[Vec<P2>], s: f64,
                      skew: Option<(&[(Vec<P2>, u8)], &[Option<[f64; 4]>], &[bool])>) -> Ends {
        // (one copy of each part, in a canonical order: the same ends whatever order the cells came in)
        let mut seen: BTreeSet<Vec<I2>> = BTreeSet::new();
        let mut br: Vec<(Vec<I2>, &Part, usize)> = Vec::new();
        for (bi, b) in bridges.iter().enumerate() {
            if b.pts.len() < 2 || !(b.hw > 0.0) || b.pts.iter().any(|q| !q.iter().all(|v| v.is_finite())) { continue; }
            let k = mmkey(&b.pts);
            let mut r = k.clone();
            r.reverse();
            let key = if r < k { r } else { k.clone() };
            if seen.insert(key) { br.push((k, b, bi)); }
        }
        // (a record per part: the first copy's, the parts' keys ordering the rest)
        br.sort_by(|a, b| a.0.cmp(&b.0).then(a.2.cmp(&b.2)));
        let mut gs: Vec<(Vec<I2>, Part, bool)> = Vec::new();
        let mut gseen: BTreeMap<Vec<I2>, usize> = BTreeMap::new();
        for (gi, g) in grounds.into_iter().enumerate() {
            if g.pts.len() < 2 || g.pts.iter().any(|q| !q.iter().all(|v| v.is_finite())) { continue; }
            let k = mmkey(&g.pts);
            // (627: a ground part whose surface cannot be cut along a skewed end line: its ends stay square)
            let ns = skew.map(|x| x.2.get(gi).copied().unwrap_or(false)).unwrap_or(false);
            match gseen.get(&k) {
                Some(&j) => { if ns { gs[j].2 = true; } }
                None => { gseen.insert(k.clone(), gs.len()); gs.push((k, g, ns)); }
            }
        }
        gs.sort_by(|a, b| a.0.cmp(&b.0));
        let noskew_g: Vec<bool> = gs.iter().map(|x| x.2).collect();
        let grounds: Vec<Part> = gs.into_iter().map(|x| x.1).collect();
        let gbb: Vec<[f64; 4]> = grounds.iter().map(|g| bbox(&g.pts, g.hw + CLEAR_M)).collect();
        let mut ends = Vec::new();
        let parts: Vec<&[P2]> = br.iter().map(|x| x.1.pts.as_slice()).collect();
        for (bi, (_k, b, src)) in br.iter().enumerate() {
            if length(&b.pts) < MIN_PART_M { continue; }
            for side in 0..2 {
                let line: Vec<P2> = if side == 0 { b.pts.clone() } else { b.pts.iter().rev().cloned().collect() };
                let p = line[0];
                let dir = |q: &[P2]| -> Option<P2> { q.iter().skip(1).find(|v| dist(**v, q[0]) > 0.5).and_then(|v| unit(sub(*v, q[0]))) };
                let own = dir(&line);
                // (another deck part going on from here; a copy of this one, the same way on from the end (a road read
                // whole and as its lane sections), is no other deck)
                let joined = br.iter().enumerate().any(|(oj, (_k2, o, _))| {
                    if oj == bi { return false; }
                    let ol: Vec<P2> = if dist(o.pts[0], p) < JOIN_M { o.pts.clone() }
                        else if dist(*o.pts.last().unwrap(), p) < JOIN_M { o.pts.iter().rev().cloned().collect() }
                        else { return false };
                    match (own, dir(&ol)) { (Some(a), Some(b)) => dot(a, b) < 0.98, _ => true }
                }) || tunnels.iter().any(|t| !t.is_empty() && (dist(t[0], p) < JOIN_M || dist(*t.last().unwrap(), p) < JOIN_M));
                if joined { continue; }
                let approach: Vec<usize> = grounds.iter().enumerate()
                    .filter(|(_, g)| dist(g.pts[0], p) < JOIN_M || dist(*g.pts.last().unwrap(), p) < JOIN_M)
                    .map(|(i, _)| i).collect();
                if approach.is_empty() { continue; }
                let mut junction: Vec<usize> = Vec::new();
                for &a in &approach {
                    let g = &grounds[a];
                    if length(&g.pts) >= STUB_M { continue; }
                    let far = if dist(g.pts[0], p) < JOIN_M { *g.pts.last().unwrap() } else { g.pts[0] };
                    for (gi, o) in grounds.iter().enumerate() {
                        if gi == a || approach.contains(&gi) || junction.contains(&gi) { continue; }
                        if dist(o.pts[0], far) < JOIN_M || dist(*o.pts.last().unwrap(), far) < JOIN_M { junction.push(gi); }
                    }
                }
                junction.sort_unstable();
                let path = head(&line, REACH_M);
                if path.len() < 2 { continue; }
                let mut cum = vec![0.0];
                for w in path.windows(2) { let l = cum[cum.len() - 1] + dist(w[0], w[1]); cum.push(l); }
                let hw = b.hw + PAST_EDGE_M;
                let mut bb = bbox(&path, hw + 1.0);
                // (627) the end's skew: the structure walked in from here, the lines that may pass under it
                let (mut dir_e, mut sk) = (None, 0.0);
                if let Some((crossed, nbi, _)) = skew.filter(|_| !approach.iter().any(|&gi| noskew_g[gi])) {
                    let (inward, slen) = crate::skew::walk(&parts, bi, side);
                    let mut lines: Vec<(&[P2], u8)> = grounds.iter().enumerate().filter(|(gi, _)| !approach.contains(gi))
                        .map(|(_, g)| (g.pts.as_slice(), crate::skew::KIND_ROAD)).collect();
                    lines.extend(crossed.iter().map(|(q, k)| (q.as_slice(), *k)));
                    let rec = nbi.get(*src).copied().flatten();
                    if let (Some(d), Some(t)) = (crate::skew::decide(&inward, slen, &lines, rec), unit(sub(path[1], path[0]))) {
                        let n = [-t[1], t[0]];
                        let (ux, uy) = (dot(d, t), dot(d, n));
                        if uy > 1e-6 {
                            // (the deck's tip past the square end line, over the approach, kept clear of every other
                            // line's surface + TIP_CLEAR_M: the skew eased (TIP_EASE) until it is, else square)
                            let widths: Vec<f64> = grounds.iter().enumerate().filter(|(gi, _)| !approach.contains(gi))
                                .map(|(_, g)| g.hw).chain(crossed.iter().map(|_| TIP_OTHER_HW_M)).collect();
                            for f in TIP_EASE {
                                let k = ux / uy * f;
                                if k == 0.0 { break; }
                                // (and the skewed rows of both ends apart along the part: deck.rs set_skews' span rule)
                                if absf(k) * b.hw * 2.0 + 2.0 * crate::part::SKEW_GAP_M < length(&b.pts)
                                    && tip_clear(p, t, n, k, b.hw, &lines, &widths) {
                                    dir_e = unit(add(n, scale(t, k)));
                                    sk = k;
                                    bb = bbox(&path, hw + 1.0 + absf(sk) * hw);
                                    break;
                                }
                            }
                        }
                    }
                }
                ends.push(End { p, path, cum, hw, bb, approach, junction, dir: dir_e, sk });
            }
        }
        Ends { ends, grounds, gbb, s, tubes: Vec::new() }
    }

    /// These ends, told which of the ground parts are tunnels (an approach through a tunnel is its own structure).
    /// Repeated points go (a first or last segment of no length has no direction, so no portal).
    pub fn with_tubes(mut self, tubes: Vec<Part>) -> Ends {
        self.tubes = tubes.into_iter().filter(|t| t.pts.iter().all(|q| q.iter().all(|v| v.is_finite()))).filter_map(|t| {
            let mut pts: Vec<P2> = Vec::with_capacity(t.pts.len());
            for q in t.pts { if pts.last().map_or(true, |&l| dist(l, q) > 1e-3) { pts.push(q); } }
            if pts.len() >= 2 { Some(Part { pts, hw: t.hw }) } else { None }
        }).collect();
        self
    }

    /// Is q along a tunnel that end k's approach is or runs with: not past either of its portals (TUBE_PAST_SQ), within
    /// its half width + APPROACH_BAND_M of its line (near_approach's band, so every square cleared along an approach
    /// through a tunnel). A tunnel with a portal on the approach is at its level; so is one whose line at q goes the
    /// approach's way (within 45 degrees). Another only crosses under it in the map.
    pub fn on_tube(&self, k: usize, q: P2) -> bool {
        self.tubes.iter().any(|t| {
            let last = t.pts.len() - 2;
            let past = TUBE_PAST_SQ * self.s;
            let mut best = (f64::INFINITY, [0.0, 0.0]);     // (its nearest segment to q: the distance, the segment)
            for (j, w) in t.pts.windows(2).enumerate() {
                let ab = sub(w[1], w[0]);
                let l = norm(ab);
                let along = dot(sub(q, w[0]), ab) / l;
                if (j == 0 && along < -past) || (j == last && along > l + past) { continue; }
                let d = dist(q, add(w[0], scale(ab, clampf(along / l, 0.0, 1.0))));
                if d < best.0 { best = (d, ab); }
            }
            best.0 <= t.hw + APPROACH_BAND_M
                && (self.near_approach(k, t.pts[0]) || self.near_approach(k, t.pts[last + 1]) || self.along_approach(k, q, best.1))
        })
    }

    /// Does direction v go end k's approach's way (either way, within 45 degrees) at its segment nearest q?
    fn along_approach(&self, k: usize, q: P2, v: P2) -> bool {
        let mut best = (f64::INFINITY, [0.0, 0.0]);
        for &gi in &self.ends[k].approach {
            for w in self.grounds[gi].pts.windows(2) {
                let ab = sub(w[1], w[0]);
                let l2 = dot(ab, ab);
                if l2 <= 0.0 { continue; }
                let d = dist(q, add(w[0], scale(ab, clampf(dot(sub(q, w[0]), ab) / l2, 0.0, 1.0))));
                if d < best.0 { best = (d, ab); }
            }
        }
        let c = dot(best.1, v);
        c * c >= 0.5 * dot(best.1, best.1) * dot(v, v) && c != 0.0
    }

    /// (d, lat) of point q against end k: d the distance along the deck from its end line (negative before it, over
    /// the approach: the first segment carried back), lat the distance off its line.
    pub fn local(&self, k: usize, q: P2) -> (f64, f64) {
        let e = &self.ends[k];
        let mut best = (f64::INFINITY, 0.0, 0.0);
        for j in 0..e.path.len() - 1 {
            let (a, b) = (e.path[j], e.path[j + 1]);
            let ab = sub(b, a);
            let l2 = dot(ab, ab);
            if l2 <= 0.0 { continue; }
            let mut u = dot(sub(q, a), ab) / l2;
            if u > 1.0 { u = 1.0; }
            if u < 0.0 && j > 0 { u = 0.0; }
            let c = add(a, scale(ab, u));
            let dd = dist(q, c);
            if dd < best.0 { best = (dd, e.cum[j] + u * l2.sqrt(), if cross(ab, sub(q, a)) >= 0.0 { dd } else { -dd }); }
        }
        // (627: a skewed end's d from its end line, `lat * sk` along the way in at `lat` to its left)
        if e.sk != 0.0 { return (best.1 - best.2 * e.sk, best.0); }
        (best.1, best.0)
    }

    /// The fraction of DROP_M end k lowers its ground by at q (0 off its band), before the ground roads' exclusion.
    fn weight(&self, k: usize, q: P2) -> f64 {
        let e = &self.ends[k];
        let (d, lat) = self.local(k, q);
        if lat > e.hw { return 0.0; }
        let d0 = D0_SQUARES * self.s;
        if d < d0 { return 0.0; }
        if d <= FULL_M { return 1.0; }
        if d >= FULL_M + TAPER_M { return 0.0; }
        (FULL_M + TAPER_M - d) / TAPER_M
    }

    /// Is q on a ground road's own surface (projecting inside one of its segments within its half width + CLEAR_M),
    /// other than end k's approaches and the junction at a short approach's far end?
    fn on_ground(&self, k: usize, q: P2) -> bool {
        let e = &self.ends[k];
        for (gi, g) in self.grounds.iter().enumerate() {
            if !inside(&self.gbb[gi], q[0], q[1]) || e.approach.contains(&gi) || e.junction.contains(&gi) { continue; }
            for w in g.pts.windows(2) {
                let ab = sub(w[1], w[0]);
                let l2 = dot(ab, ab);
                if l2 <= 0.0 { continue; }
                let u = dot(sub(q, w[0]), ab) / l2;
                if !(u > 0.0 && u < 1.0) { continue; }
                if dist(q, add(w[0], scale(ab, u))) <= g.hw + CLEAR_M { return true; }
            }
        }
        false
    }

    /// (666) Is q within some end's seat band: past its end line (a lattice square short of it) and short of its drop
    /// (a lattice square past it), within its half width + OWN_BAND_M + a lattice square: the squares a seat can raise
    /// at any anchor's lattice (a geotile's content, built with no lattice, leaves its ground-placed items out there).
    pub fn in_seat_band(&self, q: P2) -> bool {
        let d0 = D0_SQUARES * self.s;
        (0..self.ends.len()).any(|k| {
            let (d, l) = self.local(k, q);
            d >= -self.s && d < d0 + self.s && l <= self.ends[k].hw + OWN_BAND_M + self.s
        })
    }

    /// (666) Does q keep its ground for end k's seat: on another ground road's surface (its half width + CLEAR_M + a
    /// lattice square of its line), every road but end k's own approaches that carry its line on (leaving the end within
    /// 20 degrees of straight on over their first SEAT_DIR_M): a road joining at the end at an angle, a twin's lane
    /// still on the ground behind its own end line (Brasilia, Tokyo, Sydney: 12-16 cm steps on their lanes).
    pub fn seat_keeps(&self, k: usize, q: P2) -> bool {
        let e = &self.ends[k];
        let way = match unit(sub(e.path[1.min(e.path.len() - 1)], e.path[0])) { Some(t) => t, None => return true };
        let carries = |gi: usize| -> bool {
            let g = &self.grounds[gi];
            let n = g.pts.len();
            if n < 2 { return false; }
            let first = dist(g.pts[0], e.p) <= dist(g.pts[n - 1], e.p);
            let at = |i: usize| if first { g.pts[i] } else { g.pts[n - 1 - i] };
            let p0 = at(0);
            let mut qq = at(1);
            for i in 1..n { qq = at(i); if dist(qq, p0) >= SEAT_DIR_M { break; } }
            unit(sub(qq, p0)).map_or(false, |t| dot(t, way) <= -SEAT_COS)
        };
        for (gi, g) in self.grounds.iter().enumerate() {
            if e.approach.contains(&gi) && carries(gi) { continue; }
            for w in g.pts.windows(2) {
                let ab = sub(w[1], w[0]);
                let l2 = dot(ab, ab);
                if l2 <= 0.0 { continue; }
                let u = clampf(dot(sub(q, w[0]), ab) / l2, 0.0, 1.0);
                if dist(q, add(w[0], scale(ab, u))) <= g.hw + CLEAR_M + self.s { return true; }
            }
        }
        false
    }

    /// Is q on one of end k's approaches (within its half width + APPROACH_BAND_M of its line: the slab past an end
    /// is the road's width and its parapets', a square's centre half a square off)?
    pub fn near_approach(&self, k: usize, q: P2) -> bool {
        for &gi in &self.ends[k].approach {
            let g = &self.grounds[gi];
            for w in g.pts.windows(2) {
                let ab = sub(w[1], w[0]);
                let l2 = dot(ab, ab);
                if l2 <= 0.0 { continue; }
                let u = clampf(dot(sub(q, w[0]), ab) / l2, 0.0, 1.0);
                if dist(q, add(w[0], scale(ab, u))) <= g.hw + APPROACH_BAND_M { return true; }
            }
        }
        false
    }

    /// m the ground at (x, y) is lowered by (0 almost everywhere).
    pub fn drop_at(&self, x: f64, y: f64) -> f64 {
        let q = [x, y];
        let mut best: f64 = 0.0;
        for k in 0..self.ends.len() {
            if !inside(&self.ends[k].bb, x, y) { continue; }
            let w = self.weight(k, q);
            if w <= 0.0 || DROP_M * w <= best { continue; }
            if self.on_ground(k, q) { continue; }
            best = DROP_M * w;
        }
        best
    }

    /// The same oriented search window used by the zone, with room for its lattice corners.
    pub fn boxes(&self, grow: f64) -> Vec<[f64; 4]> {
        self.ends.iter().filter_map(|e| {
            let t = unit(sub(*e.path.get(1)?, e.p))?;
            let (bb, _, _, _) = zone_bounds(e, self.s, t, [-t[1], t[0]]);
            Some([bb[0] - grow, bb[1] - grow, bb[2] + grow, bb[3] + grow])
        }).collect()
    }
}

// ------------------------------------------------------------------------------------------------------------- zone

/// Components of end windows which can affect the same lattice square. Return indices
/// into the caller's boxes. Invalid windows contribute no geometry.
pub fn end_groups(boxes: &[[f64; 4]], square: f64) -> Vec<Vec<usize>> {
    if !square.is_finite() || square <= 0.0 { return Vec::new(); }
    let mut order: Vec<_> = (0..boxes.len()).filter(|&i| {
        let b = boxes[i];
        b.iter().all(|v| v.is_finite()) && b[0] <= b[2] && b[1] <= b[3]
    }).collect();
    order.sort_by(|&i, &j| boxes[i][0].total_cmp(&boxes[j][0]).then(i.cmp(&j)));

    fn root(parent: &mut [usize], mut i: usize) -> usize {
        while i != parent[i] {
            parent[i] = parent[parent[i]];
            i = parent[i];
        }
        i
    }
    let mut parent: Vec<_> = (0..boxes.len()).collect();
    let mut active: Vec<usize> = Vec::new();
    for &i in &order {
        let b = boxes[i];
        active.retain(|&j| boxes[j][2] + square >= b[0]);
        for &j in &active {
            if boxes[j][3] + square >= b[1] && b[3] + square >= boxes[j][1] {
                let a = root(&mut parent, i);
                let c = root(&mut parent, j);
                parent[a.max(c)] = a.min(c);
            }
        }
        active.push(i);
    }
    let mut groups = BTreeMap::<usize, Vec<usize>>::new();
    for i in order {
        groups.entry(root(&mut parent, i)).or_default().push(i);
    }
    groups.into_values().collect()
}

/// A triangle soup (the deck's shape, every material): vertex positions and texture coordinates, triangles CCW seen
/// from outside, a material per triangle.
#[derive(Clone, Debug, Default)]
pub struct Soup { pub p: Vec<[f64; 3]>, pub uv: Vec<[f64; 2]>, pub t: Vec<[u32; 3]>, pub m: Vec<u32> }

/// The terrain lattice round the ends: node (i0 + a, j0 + b) at (x, y) = ((i0 + a) s, (j0 + b) s), its quantised
/// height z (with the drop) and its drop (row-major in b, a).
#[derive(Clone, Debug, Default)]
pub struct Grid { pub i0: i64, pub j0: i64, pub nx: usize, pub ny: usize, pub s: f64, pub z: Vec<f64>, pub drop: Vec<f64>,
                  /// (666) the nodes' unseated heights, quantised as the terrain quantises them (empty: none given;
                  /// NaN at a node: as z there): what Grid::pre reads a seated node by
                  pub pre: Vec<f64> }

impl Grid {
    fn node(&self, i: i64, j: i64) -> Option<(f64, f64)> {
        let (a, b) = (i - self.i0, j - self.j0);
        if a < 0 || b < 0 || a as usize >= self.nx || b as usize >= self.ny { return None; }
        let k = b as usize * self.nx + a as usize;
        let (z, d) = (self.z[k], self.drop[k]);
        if !(z.is_finite() && d.is_finite()) { return None; }
        Some((z, d))
    }
    fn xy(&self, i: i64, j: i64) -> P2 { [i as f64 * self.s, j as f64 * self.s] }
    /// (666) The ground at a node before the cut: a node the abutment's seat raised (drop < 0) as it lay, any other
    /// as it is (a dropped one after its drop, as zone has always judged it). zone makes its choices on this and builds
    /// on node()'s, so a seat changes no end's or square's choice, only the height built on.
    fn pre(&self, i: i64, j: i64) -> Option<f64> {
        let (z, d) = self.node(i, j)?;
        if d < 0.0 && !self.pre.is_empty() {
            // (the unseated lattice the caller quantised itself: the seated height less the lift, quantised again,
            // could land in another bin than the unseated build's own; Codex review of the seat)
            let k = (j - self.j0) as usize * self.nx + (i - self.i0) as usize;
            if let Some(&v) = self.pre.get(k) { if v.is_finite() { return Some(v); } }
        }
        Some(if d < 0.0 { z + d } else { z })
    }
}

#[derive(Clone, Debug, Default)]
pub struct ZoneStats {
    pub ends: usize, pub ends_kept: usize, pub squares_u: usize, pub squares_h: usize, pub squares_z: usize,
    pub cleared: usize, pub replaced: usize, pub zone_tris: usize, pub split: usize, pub max_mismatch_mm: f64,
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
enum Cls { U, Z, Keep }

type Poly = Vec<([f64; 3], [f64; 2])>;

/// Sutherland-Hodgman of a polygon against one axis-aligned half plane (axis 0 x, 1 y; keep >= c or <= c); points made
/// on the line get exactly c there.
fn clip_axis(poly: &Poly, axis: usize, c: f64, ge: bool) -> Poly {
    let mut out: Poly = Vec::with_capacity(poly.len() + 2);
    let n = poly.len();
    for i in 0..n {
        let (a, b) = (poly[i], poly[(i + 1) % n]);
        let ia = if ge { a.0[axis] >= c } else { a.0[axis] <= c };
        let ib = if ge { b.0[axis] >= c } else { b.0[axis] <= c };
        if ia { out.push(a); }
        if ia != ib {
            let u = (c - a.0[axis]) / (b.0[axis] - a.0[axis]);
            let mut p = [a.0[0] + (b.0[0] - a.0[0]) * u, a.0[1] + (b.0[1] - a.0[1]) * u, a.0[2] + (b.0[2] - a.0[2]) * u];
            p[axis] = c;
            let t = [a.1[0] + (b.1[0] - a.1[0]) * u, a.1[1] + (b.1[1] - a.1[1]) * u];
            out.push((p, t));
        }
    }
    out
}

fn clip_square(poly: &Poly, x0: f64, y0: f64, x1: f64, y1: f64) -> Poly {
    let mut p = clip_axis(poly, 0, x0, true);
    if p.len() < 3 { return Vec::new(); }
    p = clip_axis(&p, 0, x1, false);
    if p.len() < 3 { return Vec::new(); }
    p = clip_axis(&p, 1, y0, true);
    if p.len() < 3 { return Vec::new(); }
    p = clip_axis(&p, 1, y1, false);
    if p.len() < 3 { return Vec::new(); }
    p
}

fn normal3(a: [f64; 3], b: [f64; 3], c: [f64; 3]) -> [f64; 3] {
    let (u, v) = ([b[0] - a[0], b[1] - a[1], b[2] - a[2]], [c[0] - a[0], c[1] - a[1], c[2] - a[2]]);
    [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
}

fn n3(n: [f64; 3]) -> f64 { (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt() }

fn poly_normal(p: &Poly) -> [f64; 3] {
    let mut s = [0.0; 3];
    for k in 1..p.len().saturating_sub(1) {
        let n = normal3(p[0].0, p[k].0, p[k + 1].0);
        s = [s[0] + n[0], s[1] + n[1], s[2] + n[2]];
    }
    s
}

fn ray_tri(p: &[[f64; 3]; 3], x: f64, y: f64) -> Option<f64> {
    let d = (p[1][0] - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (p[1][1] - p[0][1]);
    if absf(d) < 1e-12 { return None; }
    let w1 = ((x - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (y - p[0][1])) / d;
    let w2 = ((p[1][0] - p[0][0]) * (y - p[0][1]) - (x - p[0][0]) * (p[1][1] - p[0][1])) / d;
    let e = -1e-9;
    if w1 < e || w2 < e || w1 + w2 > 1.0 - e { return None; }
    Some(p[0][2] + w1 * (p[1][2] - p[0][2]) + w2 * (p[2][2] - p[0][2]))
}

/// The deck rebuilt over the lattice squares round the ground ends (see the module notes). `top`: the material of the
/// deck's drivable top; `tile_uv`: m per texture repeat of the polygons (world xy / it).
pub fn zone(soup: &Soup, top: u32, ends: &Ends, g: &Grid, tile_uv: f64) -> (Soup, ZoneStats) {
    zone_with(soup, top, ends, g, tile_uv, None, None, None)
}

/// (t1i, the underwater boxes' mouths) What a shape that is one tile's piece of a longer top needs to hand over as
/// the whole would: `tops`, the whole top's faces round the ends (a tunnel floor's own profile: the end's mismatch,
/// whether it hands over and the zone's heights are read on them too, so each tile's piece decides alike; a tile
/// holding a sliver of the slab's end kept it whole, the other tile cleared its own), and `own`, the tile's quad in
/// the lattice's frame: a zone polygon only in the squares whose centre it holds (each square's once).
#[derive(Clone, Debug, Default)]
pub struct ZoneRef { pub tops: Vec<[[f64; 3]; 3]>, pub own: Option<[P2; 4]> }

fn in_quad(q: &[P2; 4], p: P2) -> bool {
    let (mut pos, mut neg) = (true, true);
    for k in 0..4 {
        let (a, b) = (q[k], q[(k + 1) % 4]);
        let t = cross(sub(b, a), sub(p, a));
        if t < 0.0 { pos = false; }
        if t > 0.0 { neg = false; }
    }
    pos || neg
}

/// zone with a reference (None: zone itself).
pub fn zone_ref(soup: &Soup, top: u32, ends: &Ends, g: &Grid, tile_uv: f64, zr: Option<&ZoneRef>) -> (Soup, ZoneStats) {
    zone_with(soup, top, ends, g, tile_uv, zr, None, None)
}

/// The drawn deck's top over the lattice nodes as zone reads it (node -> the top nearest its ground before the cut, or
/// None): seat_plan's, handed to zone_tops so the mesh decides by the very values the seat was decided by.
pub type Tops = BTreeMap<(i64, i64), Option<f64>>;

/// (666) zone() deciding by `tops` (seat_plan's) wherever they hold a node: the seat's own decision, bit for bit.
pub fn zone_tops(soup: &Soup, top: u32, ends: &Ends, g: &Grid, tile_uv: f64, tops: &Tops) -> (Soup, ZoneStats) {
    zone_with(soup, top, ends, g, tile_uv, None, None, Some(tops))
}

/// Rebuild with optional whole-slab faces, tile ownership and previously sampled node tops.
pub fn zone_ref_tops(soup: &Soup, top: u32, ends: &Ends, g: &Grid, tile_uv: f64,
                     zr: Option<&ZoneRef>, tops: Option<&Tops>) -> (Soup, ZoneStats) {
    zone_with(soup, top, ends, g, tile_uv, zr, None, tops)
}

/// (666) The abutment's seat, decided by the zone itself: on the unseated lattice g (no node seated) and the drawn
/// deck `soup`, the undropped corners of the squares the zone rebuilds or clears (its U and Z squares, active ends
/// only) whose drawn top lies over their ground by END_TOL_M at most, each with that top (lattice node, its height),
/// in node order. The terrain raised there to these heights is the ground the zone then builds on: one decision.
pub fn seat_plan(soup: &Soup, top: u32, ends: &Ends, g: &Grid) -> (Vec<((i64, i64), f64)>, Tops) {
    let mut plan = (Vec::new(), Tops::new());
    let _ = zone_with(soup, top, ends, g, 1.0, None, Some(&mut plan), None);
    plan
}

fn zone_bounds(e: &End, s: f64, t0: P2, n0: P2) -> ([f64; 4], f64, f64, f64) {
    let lat = e.hw + 2.0 * s;
    let skx = absf(e.sk) * lat;      // (627: a skewed end's line reaches this far along either way)
    let far = D0_SQUARES * s + BLEND_M + 2.0 * s + skx;
    let back = BACK_M + skx;
    let corners = [add(e.p, add(scale(t0, -back), scale(n0, lat))), add(e.p, add(scale(t0, -back), scale(n0, -lat))),
               add(e.p, add(scale(t0, far), scale(n0, lat))), add(e.p, add(scale(t0, far), scale(n0, -lat)))];
    (bbox(&corners, s), lat, back, far)
}

fn zone_with(soup: &Soup, top: u32, ends: &Ends, g: &Grid, tile_uv: f64, zr: Option<&ZoneRef>,
             plan: Option<&mut (Vec<((i64, i64), f64)>, Tops)>, seat_tops: Option<&Tops>) -> (Soup, ZoneStats) {
    let mut st = ZoneStats { ends: ends.ends.len(), ..Default::default() };
    let s = g.s;
    let d0 = D0_SQUARES * s;
    let corners_of = |i: i64, j: i64| [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)];
    let frames: Vec<Option<(P2, P2)>> = ends.ends.iter().map(|e| unit(sub(e.path[1], e.path[0])).map(|t| (t, [-t[1], t[0]]))).collect();
    // (1) every square round an end (its straight region: BACK_M before it to the blend's end past it, its half width
    // and two squares either side), its corners known; the end it belongs to the one whose line is nearest its centre
    #[derive(Clone, Copy, PartialEq, Debug)]
    enum Raw { U, H, D }
    let mut raw: BTreeMap<(i64, i64), (Raw, usize, f64)> = BTreeMap::new();
    for (k, e) in ends.ends.iter().enumerate() {
        let Some((t0, n0)) = frames[k] else { continue };
        let (bb, lat, back, far) = zone_bounds(e, s, t0, n0);
        let (i0, i1) = ((bb[0] / s).floor() as i64, (bb[2] / s).floor() as i64);
        let (j0, j1) = ((bb[1] / s).floor() as i64, (bb[3] / s).floor() as i64);
        // A square must have all four nodes in the supplied grid. Remote ends cannot contribute.
        for j in j0.max(g.j0)..=j1.min(g.j0.saturating_add(g.ny as i64).saturating_sub(2)) {
            for i in i0.max(g.i0)..=i1.min(g.i0.saturating_add(g.nx as i64).saturating_sub(2)) {
                let cs = corners_of(i, j);
                let mut known = true;
                let mut any_in = false;
                let mut nd = 0;
                for &(a, b) in &cs {
                    match g.node(a, b) {
                        None => { known = false; break; }
                        Some((_z, dr)) => { if dr > 0.0 { nd += 1; } }
                    }
                    let q = sub(g.xy(a, b), e.p);
                    let (dd, ll) = (dot(q, t0), absf(dot(q, n0)));
                    if dd >= -back && dd <= far && ll <= lat { any_in = true; }
                }
                if !known || !any_in { continue; }
                let c = [(i as f64 + 0.5) * s, (j as f64 + 0.5) * s];
                let (_d, l) = ends.local(k, c);
                let r = if nd == 0 { Raw::U } else if nd == 4 { Raw::D } else { Raw::H };
                match raw.get(&(i, j)) {
                    Some(&(_, _, l0)) if l0 <= l => {}
                    _ => { raw.insert((i, j), (r, k, l)); }
                }
            }
        }
    }
    // an undropped corner on the end's side of the drop (not beside it): where the deck meets its approach
    let end_side = |k: usize, a: i64, b: i64| -> bool {
        let (d, l) = ends.local(k, g.xy(a, b));
        d < d0 && l <= ends.ends[k].hw
    };
    // (2) the deck's top near each node: the hit nearest the node's own ground (before the drop)
    let bins = |i, j| g.xy(i, j).map(|v| (v / 4.0).floor() as i64);
    let grid_min = bins(g.i0, g.j0);
    let grid_max = bins(g.i0.saturating_add(g.nx.saturating_sub(1) as i64),
                        g.j0.saturating_add(g.ny.saturating_sub(1) as i64));
    let mut top_grid: BTreeMap<(i64, i64), Vec<usize>> = BTreeMap::new();
    // (the shape's own top faces, then the reference's)
    let mut tops: Vec<[[f64; 3]; 3]> = Vec::new();
    for k in 0..soup.t.len() {
        if soup.m[k] != top { continue; }
        let t = soup.t[k];
        tops.push([soup.p[t[0] as usize], soup.p[t[1] as usize], soup.p[t[2] as usize]]);
    }
    if let Some(r) = zr { tops.extend(r.tops.iter().cloned()); }
    for (k, pts) in tops.iter().enumerate() {
        let n = normal3(pts[0], pts[1], pts[2]);
        if !(n[2] > 0.45 * n3(n)) { continue; }
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for v in pts.iter() { x0 = x0.min(v[0]); y0 = y0.min(v[1]); x1 = x1.max(v[0]); y1 = y1.max(v[1]); }
        let (a0, a1, b0, b1) = ((x0 / 4.0).floor() as i64, (x1 / 4.0).floor() as i64, (y0 / 4.0).floor() as i64, (y1 / 4.0).floor() as i64);
        if (a1 as i128 - a0 as i128 + 1).saturating_mul(b1 as i128 - b0 as i128 + 1) > 40000 { continue; }
        // Only lattice nodes in this job query this index.
        for a in a0.max(grid_min[0])..=a1.min(grid_max[0]) {
            for b in b0.max(grid_min[1])..=b1.min(grid_max[1]) {
                top_grid.entry((a, b)).or_default().push(k);
            }
        }
    }
    let deck_at = |x: f64, y: f64, near: f64| -> Option<f64> {
        let mut best: Option<f64> = None;
        if let Some(v) = top_grid.get(&((x / 4.0).floor() as i64, (y / 4.0).floor() as i64)) {
            for &k in v {
                if let Some(z) = ray_tri(&tops[k], x, y) {
                    if absf(z - near) <= TOP_NEAR_M && best.map_or(true, |b| absf(z - near) < absf(b - near)) { best = Some(z); }
                }
            }
        }
        best
    };
    // each corner's ground before the drop and the deck's top over it (nearest that ground)
    let mut dk: BTreeMap<(i64, i64), Option<f64>> = BTreeMap::new();
    for &(i, j) in raw.keys() {
        for c in corners_of(i, j) {
            if dk.contains_key(&c) { continue; }
            if let Some(v) = seat_tops.and_then(|t| t.get(&c)) { dk.insert(c, *v); continue; }
            let (z, dr) = g.node(c.0, c.1).unwrap();
            let q = g.xy(c.0, c.1);
            dk.insert(c, deck_at(q[0], q[1], z + dr));
        }
    }
    // (3) per end: the mismatch at its hand-over nodes (end-side undropped corners of its H squares under its deck:
    // ground - deck top); active when their median is within END_TOL_M (else the deck is kept whole: a deck end high
    // over or buried under its ground is the profile's to fix, not a hand-over's)
    // (666: decided on the ground before the cut, z + dr: a node the abutment's seat raised, dr < 0, counts as it lay,
    // so the seat changes no end's or square's choice, only the height built on; the seat follows the published top,
    // the faces here may lie 0.3 m under it, and its raised node had turned an end's square to a kept deck buried under
    // the ground, Birmingham 52.5115 N 1.8648 W)
    // (the ground before the cut at a node: a seated one's as it lay; a dropped one's after its drop, as ever)
    let mut mism: BTreeMap<usize, BTreeMap<(i64, i64), (f64, f64)>> = BTreeMap::new();     // end -> node -> (lat, m)
    let mut mism_pre: BTreeMap<usize, BTreeMap<(i64, i64), f64>> = BTreeMap::new();        // end -> node -> |m| before the cut
    for (&(i, j), &(r, k, _)) in &raw {
        if r != Raw::H { continue; }
        let Some((_t0, n0)) = frames[k] else { continue };
        for c in corners_of(i, j) {
            let (z, dr) = g.node(c.0, c.1).unwrap();
            if dr > 0.0 || !end_side(k, c.0, c.1) { continue; }
            if let Some(dz) = dk[&c] {
                mism.entry(k).or_default().insert(c, (dot(sub(g.xy(c.0, c.1), ends.ends[k].p), n0), z - dz));
                mism_pre.entry(k).or_default().insert(c, absf(g.pre(c.0, c.1).unwrap() - dz));
            }
        }
    }
    let mut active: BTreeSet<usize> = BTreeSet::new();
    let mut level: BTreeMap<usize, f64> = BTreeMap::new();         // the end's ground at its hand-over (median)
    for (&k, v) in &mism {
        let mut a: Vec<f64> = mism_pre[&k].values().copied().collect();
        a.sort_by(|p, q| p.partial_cmp(q).unwrap());
        if a.is_empty() { continue; }
        let med = a[a.len() / 2];
        if med <= END_TOL_M {
            active.insert(k);
            let mut zs: Vec<f64> = v.keys().map(|c| g.pre(c.0, c.1).unwrap()).collect();
            zs.sort_by(|p, q| p.partial_cmp(q).unwrap());
            level.insert(k, zs[zs.len() / 2]);
        }
    }
    // (the blend's samples: the hand-over nodes within the tolerance before the cut, each with its mismatch after it:
    // the blend fades a seated node's height out over BLEND_M, not within its square)
    for (k, v) in mism.iter_mut() {
        let mp = &mism_pre[k];
        v.retain(|c, _x| mp[c] <= END_TOL_M);
        if active.contains(k) { for x in v.values() { st.max_mismatch_mm = st.max_mismatch_mm.max(absf(x.1) * 1000.0); } }
    }
    st.ends_kept = st.ends - active.len();
    // the classes: Z (the zone's polygons) for an active end's H squares at its side and its D squares of the blend,
    // each only where the deck's top over its dropped corners is one surface (within ZRANGE_M) and its undropped
    // corners hand over (within END_TOL_M); U (cleared) its approach squares; Keep the rest
    let mut cls: BTreeMap<(i64, i64), (Cls, usize)> = BTreeMap::new();
    let mut hand: BTreeSet<(i64, i64)> = BTreeSet::new();
    for (&(i, j), &(r, k, _)) in &raw {
        let cs = corners_of(i, j);
        let mut c = Cls::Keep;
        if active.contains(&k) {
            match r {
                Raw::U => {
                    // (its own band only: the deck's part past its end lies on its own line; a deck beside it is
                    // another's, whatever its level)
                    // (and past the end's first metres only along its mapped approach: a switchback's other leg
                    // behind the end is its deck, not its slab past the end)
                    let cc = [(i as f64 + 0.5) * s, (j as f64 + 0.5) * s];
                    let (dc, lc) = ends.local(k, cc);
                    if dc < d0 && lc <= ends.ends[k].hw + OWN_BAND_M && (dc >= -NEAR_END_M || ends.near_approach(k, cc)) { c = Cls::U; }
                }
                Raw::H | Raw::D => {
                    let side = r == Raw::H && cs.iter().any(|&(a, b)| g.node(a, b).unwrap().1 <= 0.0 && end_side(k, a, b));
                    let dmin = cs.iter().map(|&(a, b)| ends.local(k, g.xy(a, b)).0).fold(f64::INFINITY, f64::min);
                    // (the end side's squares, and every square of the blend whose undropped corners hand over: its
                    // sides too, so the zone does not meet the kept deck beside its hand-over)
                    let want = side || dmin <= d0 + BLEND_M;
                    let mut zs: Vec<f64> = Vec::new();
                    let mut bare: Vec<(i64, i64)> = Vec::new();         // (undropped corners with no top near their ground)
                    let mut ok = want;
                    for &(a, b) in &cs {
                        if !ok { break; }
                        let (_z, dr) = g.node(a, b).unwrap();
                        match dk[&(a, b)] {
                            None => { if dr > 0.0 { ok = false; } else { bare.push((a, b)); } }
                            Some(dz) => { if dr > 0.0 { zs.push(dz); } else if absf(g.pre(a, b).unwrap() - dz) > END_TOL_M { ok = false; } }
                        }
                    }
                    if ok && !zs.is_empty() {
                        let lo = zs.iter().cloned().fold(f64::INFINITY, f64::min);
                        let hi = zs.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
                        ok = hi - lo <= ZRANGE_M;
                    }
                    // (GitHub #1744: a corner with its ground far below this deck, in a cutting for the road beside, is no
                    // ground the deck meets: its polygons ran down to it, pits 6 m deep in the lanes. By the heights
                    // alone: the top over it may be the next tile's)
                    if ok && !zs.is_empty() {
                        ok = bare.iter().all(|&(a, b)| zs[0] - g.pre(a, b).unwrap() <= TOP_NEAR_M);
                    }
                    if ok && !zs.is_empty() { c = Cls::Z; if r == Raw::H { hand.insert((i, j)); } }
                }
            }
        }
        cls.insert((i, j), (c, k));
    }
    if let Some(out) = plan {
        // (666: seat_plan's: the corners the zone builds on, raised to the drawn top it builds to)
        let mut t: BTreeMap<(i64, i64), f64> = BTreeMap::new();
        for (&(i, j), &(c, k)) in &cls {
            if c == Cls::Keep { continue; }
            for cn in corners_of(i, j) {
                let (_z, dr) = g.node(cn.0, cn.1).unwrap();
                // (its end's side only, the deck's first squares: the blend's side corners meet the kept deck beside)
                if dr > 0.0 || !end_side(k, cn.0, cn.1) { continue; }
                let Some(dz) = dk[&cn] else { continue };
                let pz = g.pre(cn.0, cn.1).unwrap();
                if dz > pz && dz - pz <= END_TOL_M && !ends.seat_keeps(k, g.xy(cn.0, cn.1)) { t.insert(cn, dz); }
            }
        }
        out.0.extend(t);
        out.1 = dk.clone();
        return (Soup::default(), st);
    }
    // squares kept whole (their deck as it was) whose corner a zone square shares: there the zone takes the deck's
    // own height (no fade), so the seam is exact
    let kept_corner = |a: i64, b: i64| -> bool {
        [(a - 1, b - 1), (a, b - 1), (a - 1, b), (a, b)].iter().any(|sq| match cls.get(sq) { None => true, Some((Cls::Keep, _)) => true, _ => false })
    };
    let zkeys: Vec<(i64, i64)> = cls.iter().filter(|(_, c)| c.0 == Cls::Z).map(|(k, _)| *k).collect();
    let mut corner_z: BTreeMap<(i64, i64), f64> = BTreeMap::new();     // the zone's height at its nodes
    for &(i, j) in &zkeys {
        let k = cls[&(i, j)].1;
        let (_t0, n0) = frames[k].unwrap();
        for c in corners_of(i, j) {
            if corner_z.contains_key(&c) { continue; }
            let (z, dr) = g.node(c.0, c.1).unwrap();
            let q = g.xy(c.0, c.1);
            let v = if dr <= 0.0 {
                // (an undropped corner a kept square shares: the kept deck's own height there, so the seam is exact;
                // it hands over within END_TOL_M, beside the lanes)
                match dk[&c] { Some(dz) if kept_corner(c.0, c.1) && !end_side(k, c.0, c.1) => dz, _ => z }
            } else {
                let dz = dk[&c].unwrap();
                if kept_corner(c.0, c.1) { dz } else {
                    // the end's mismatch at this lateral offset (its nearest hand-over nodes), faded out (quintic)
                    let l = dot(sub(q, ends.ends[k].p), n0);
                    let m = match mism.get(&k) {
                        None => 0.0,
                        Some(v) => {
                            let (mut sw, mut sm) = (0.0, 0.0);
                            // (t1i, with a reference: the nodes beside it count far more, 1 / (SHARP_M + |dl|)^3: one
                            // mean over the whole mouth left each node's own few cm in its one square, 4-5 cm second
                            // differences across the Harbor Tunnel's south and Fort McHenry's east mouths. The decks'
                            // ends as before)
                            for &(lv, mv) in v.values() {
                                let w = if zr.is_some() { let a = SHARP_M + absf(lv - l); 1.0 / (a * a * a) }
                                        else { 1.0 / (1.0 + absf(lv - l)) };
                                sw += w; sm += w * mv;
                            }
                            if sw > 0.0 { sm / sw } else { 0.0 }
                        }
                    };
                    let (d, _) = ends.local(k, q);
                    dz + m * (1.0 - quintic((d - (d0 - s)) / BLEND_M))
                }
            };
            corner_z.insert(c, v);
        }
    }
    // (4) every triangle meeting a classified square cut into lattice squares; each piece by its square's class
    let zone_rng = |i: i64, j: i64| -> (f64, f64) {
        let v: Vec<f64> = corners_of(i, j).iter().filter_map(|c| corner_z.get(c).cloned()).collect();
        (v.iter().cloned().fold(f64::INFINITY, f64::min), v.iter().cloned().fold(f64::NEG_INFINITY, f64::max))
    };
    // (a square's ground before the cut: what its cleared approach squares' tops are judged by)
    let ground_rng = |i: i64, j: i64| -> (f64, f64) {
        let v: Vec<f64> = corners_of(i, j).iter().map(|&(a, b)| g.pre(a, b).unwrap()).collect();
        (v.iter().cloned().fold(f64::INFINITY, f64::min), v.iter().cloned().fold(f64::NEG_INFINITY, f64::max))
    };
    // (the cleared squares along a tunnel of their end's approach: its floor slab there is the tunnel's, and nothing here
    // rebuilds it. The square's ground may be the hill over the tube or the portal's hole: Fort Pitt's outbound tube
    // lost the floor of its last 21 m, 2026-12-26)
    let tube_sq: BTreeSet<(i64, i64)> = if ends.tubes.is_empty() { BTreeSet::new() } else {
        cls.iter().filter(|(k, c)| c.0 == Cls::U && ends.on_tube(c.1, [(k.0 as f64 + 0.5) * s, (k.1 as f64 + 0.5) * s])).map(|(k, _)| *k).collect()
    };
    // (whose a piece of concrete is there (n: its triangle's normal): the deck starts at its end line, so what reaches
    // before it is the tunnel's. But not a wall across the lanes in the last metres (NEAR_END_M): that is the deck's end
    // face, which a bend in the first metres turns off the mapped line by up to 0.2 m; left, it stands in the road once
    // the deck's top before it is gone. The tunnel's own end face goes with it, no floor)
    let tubes_own = |sq: &(i64, i64), kk: usize, piece: &Poly, n: [f64; 3]| -> bool {
        if !tube_sq.contains(sq) { return false; }
        let dmin = piece.iter().map(|v| ends.local(kk, [v.0[0], v.0[1]]).0).fold(f64::INFINITY, f64::min);
        let w = match (ends.ends[kk].dir, frames[kk]) { (Some(d), _) => [d[1], -d[0]], (None, Some((t, _))) => t, _ => return false };
        let c = n[0] * w[0] + n[1] * w[1];
        let across = c * c >= 0.5 * (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]);
        dmin < if across { -NEAR_END_M } else { -LINE_TOL_M }
    };
    let mut out = Soup::default();
    let mut vmap: BTreeMap<u32, u32> = BTreeMap::new();
    let mut edge_pts: BTreeMap<(i64, i64), Vec<([f64; 3], [f64; 2])>> = BTreeMap::new();   // kept top vertices per square
    let push_poly = |out: &mut Soup, p: &Poly, m: u32| {
        let base = out.p.len() as u32;
        for v in p { out.p.push(v.0); out.uv.push(v.1); }
        for k in 1..p.len() - 1 { out.t.push([base, base + k as u32, base + k as u32 + 1]); out.m.push(m); }
    };
    for (k, t) in soup.t.iter().enumerate() {
        let pts = [soup.p[t[0] as usize], soup.p[t[1] as usize], soup.p[t[2] as usize]];
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for v in &pts { x0 = x0.min(v[0]); y0 = y0.min(v[1]); x1 = x1.max(v[0]); y1 = y1.max(v[1]); }
        let (a0, a1) = ((x0 / s).floor() as i64, (x1 / s).floor() as i64);
        let (b0, b1) = ((y0 / s).floor() as i64, (y1 / s).floor() as i64);
        let mut meets = false;
        if (a1 - a0 + 1) * (b1 - b0 + 1) <= 250000 {
            'm: for b in b0..=b1 { for a in a0..=a1 { if matches!(cls.get(&(a, b)), Some((Cls::U, _)) | Some((Cls::Z, _))) { meets = true; break 'm; } } }
        }
        if !meets {
            let mut idx = [0u32; 3];
            for c in 0..3 {
                let v = t[c];
                idx[c] = *vmap.entry(v).or_insert_with(|| {
                    out.p.push(soup.p[v as usize]); out.uv.push(soup.uv[v as usize]); (out.p.len() - 1) as u32
                });
            }
            out.t.push(idx);
            out.m.push(soup.m[k]);
            continue;
        }
        let nt = normal3(pts[0], pts[1], pts[2]);
        let is_top = soup.m[k] == top && nt[2] > 0.45 * n3(nt);
        let poly: Poly = (0..3).map(|c| (pts[c], soup.uv[t[c] as usize])).collect();
        // its pieces per square and whether each goes; a triangle none of whose pieces goes stays whole (no seams
        // made where nothing changes: a deck over the zone, a girder beside it)
        let mut pieces: Vec<((i64, i64), Poly, bool)> = Vec::new();
        let mut any_gone = false;
        for b in b0..=b1 {
            for a in a0..=a1 {
                let piece = clip_square(&poly, a as f64 * s, b as f64 * s, (a + 1) as f64 * s, (b + 1) as f64 * s);
                if piece.len() < 3 || n3(poly_normal(&piece)) < 1e-10 { continue; }
                let zmin = piece.iter().map(|v| v.0[2]).fold(f64::INFINITY, f64::min);
                let zmax = piece.iter().map(|v| v.0[2]).fold(f64::NEG_INFINITY, f64::max);
                let gone = match cls.get(&(a, b)) {
                    None | Some((Cls::Keep, _)) => false,
                    // (the deck's own parts at its hand-over's level: its slab past the end, its end face, its
                    // parapets' ends, buried girders; another deck's farther up or down stays)
                    Some(&(Cls::U, kk)) if !is_top && tubes_own(&(a, b), kk, &piece, nt) => false,
                    Some(&(Cls::U, kk)) => {
                        // (a top only where it lies on its square's own ground: a deck bridging a dip there stays)
                        let lv = level[&kk];
                        let (tmin, tmax) = ground_rng(a, b);
                        zmax <= lv + NEAR_UP_M && zmin >= lv - NEAR_DOWN_M && zmax <= tmax + NEAR_UP_M
                            && (!is_top || (zmin >= tmin - TOP_ON_GROUND_M && zmax <= tmax + TOP_ON_GROUND_M
                                            && zmax - tmin <= TOP_OVER_EDGE_M))
                    }
                    Some((Cls::Z, _)) => { let (lo, hi) = zone_rng(a, b); is_top && zmin <= hi + 0.5 && zmax >= lo - 0.5 }
                };
                any_gone |= gone;
                pieces.push(((a, b), piece, gone));
            }
        }
        if !any_gone {
            let mut idx = [0u32; 3];
            for c in 0..3 {
                let v = t[c];
                idx[c] = *vmap.entry(v).or_insert_with(|| {
                    out.p.push(soup.p[v as usize]); out.uv.push(soup.uv[v as usize]); (out.p.len() - 1) as u32
                });
            }
            out.t.push(idx);
            out.m.push(soup.m[k]);
            continue;
        }
        st.split += 1;
        for (sq, piece, gone) in pieces {
            if gone {
                if matches!(cls.get(&sq), Some((Cls::U, _))) { st.cleared += 1; } else { st.replaced += 1; }
                continue;
            }
            if is_top { edge_pts.entry(sq).or_default().extend(piece.iter().cloned()); }
            push_poly(&mut out, &piece, soup.m[k]);
        }
    }
    // (5) the zone's polygons: corners, the kept deck's vertices on their edges, fanned from the centre
    for &(i, j) in &zkeys {
        let (x0, y0, x1, y1) = (i as f64 * s, j as f64 * s, (i + 1) as f64 * s, (j + 1) as f64 * s);
        if let Some(q) = zr.and_then(|r| r.own.as_ref()) {
            if !in_quad(q, [(x0 + x1) / 2.0, (y0 + y1) / 2.0]) { continue; }
        }
        let cz = |a: i64, b: i64| corner_z[&(a, b)];
        let corners = [((i, j), [x0, y0]), ((i + 1, j), [x1, y0]), ((i + 1, j + 1), [x1, y1]), ((i, j + 1), [x0, y1])];
        // neighbours across edge 0 (south), 1 (east), 2 (north), 3 (west)
        let nb = [(i, j - 1), (i + 1, j), (i, j + 1), (i - 1, j)];
        let mut ring: Vec<[f64; 3]> = Vec::new();
        for e in 0..4 {
            let (ca, pa) = corners[e];
            let (cb, pb) = corners[(e + 1) % 4];
            let (za, zb) = (cz(ca.0, ca.1), cz(cb.0, cb.1));
            ring.push([pa[0], pa[1], za]);
            let kept = match cls.get(&nb[e]) { None | Some((Cls::Keep, _)) => true, _ => false };
            if !kept { continue; }
            let Some(vs) = edge_pts.get(&nb[e]) else { continue };
            let (axis, c) = if e % 2 == 0 { (1usize, pa[1]) } else { (0usize, pa[0]) };
            let other = 1 - axis;
            let (lo, hi) = if pa[other] < pb[other] { (pa[other], pb[other]) } else { (pb[other], pa[other]) };
            let zlo = za.min(zb) - 0.6;
            let zhi = za.max(zb) + 0.6;
            let mut on: Vec<[f64; 3]> = vs.iter().map(|v| v.0)
                .filter(|v| v[axis] == c && v[other] > lo + 1e-9 && v[other] < hi - 1e-9 && v[2] >= zlo && v[2] <= zhi).collect();
            let fwd = pb[other] > pa[other];
            on.sort_by(|p, q| if fwd { p[other].partial_cmp(&q[other]).unwrap() } else { q[other].partial_cmp(&p[other]).unwrap() });
            on.dedup_by(|p, q| p[other] == q[other]);
            ring.extend(on);
        }
        let mut c = [0.0; 3];
        for &(cc, pp) in &corners { c[0] += pp[0]; c[1] += pp[1]; c[2] += cz(cc.0, cc.1); }
        let c = [c[0] / 4.0, c[1] / 4.0, c[2] / 4.0];
        let base = out.p.len() as u32;
        out.p.push(c);
        out.uv.push([c[0] / tile_uv, c[1] / tile_uv]);
        for v in &ring { out.p.push(*v); out.uv.push([v[0] / tile_uv, v[1] / tile_uv]); }
        let n = ring.len() as u32;
        for kk in 0..n {
            out.t.push([base, base + 1 + kk, base + 1 + (kk + 1) % n]);
            out.m.push(top);
            st.zone_tris += 1;
        }
    }
    for c in cls.values() { match c.0 { Cls::U => st.squares_u += 1, Cls::Z => st.squares_z += 1, Cls::Keep => {} } }
    st.squares_h = hand.len();
    (out, st)
}


// ------------------------------------------------------------------------------------------------ probes' input files

/// (627) The skew's own inputs (Ends::new_skewed): the other lines that may pass under a structure with their kinds,
/// per bridge part the inventory's record.
#[derive(Clone, Debug, Default)]
pub struct SkewIn { pub crossed: Vec<(Vec<P2>, u8)>, pub nbi: Vec<Option<[f64; 4]>>, pub noskew: Vec<bool> }

impl Ends {
    /// Ends::new, or new_skewed with sk's lines and records.
    pub fn build(bridges: &[Part], grounds: Vec<Part>, tunnels: &[Vec<P2>], s: f64, sk: Option<&SkewIn>) -> Ends {
        match sk {
            None => Ends::new(bridges, grounds, tunnels, s),
            Some(k) => Ends::new_skewed(bridges, grounds, tunnels, s, Some((&k.crossed, &k.nbi, &k.noskew))),
        }
    }
}

/// A zone's whole input as bytes ("RSHOVER1": the parts the ends are made of, the lattice, the soup; "RSHOVER2" (627)
/// with the skew's inputs), so the same build can be run again by the CLI (`roadsys handover IN`) on another platform
/// and its bytes compared.
#[allow(clippy::too_many_arguments)]
pub fn encode_input(bridges: &[Part], grounds: &[Part], tunnels: &[Vec<P2>], soup: &Soup, top: u32, g: &Grid, tile_uv: f64,
                    sk: Option<&SkewIn>, tubes: &[Part]) -> Vec<u8> {
    let mut b: Vec<u8> = if sk.is_some() { b"RSHOVER2".to_vec() } else { b"RSHOVER1".to_vec() };
    let f = |b: &mut Vec<u8>, v: f64| b.extend_from_slice(&v.to_le_bytes());
    let u = |b: &mut Vec<u8>, v: u32| b.extend_from_slice(&v.to_le_bytes());
    f(&mut b, g.s);
    for parts in [bridges, grounds] {
        u(&mut b, parts.len() as u32);
        for p in parts { f(&mut b, p.hw); u(&mut b, p.pts.len() as u32); for q in &p.pts { f(&mut b, q[0]); f(&mut b, q[1]); } }
    }
    u(&mut b, tunnels.len() as u32);
    for t in tunnels { u(&mut b, t.len() as u32); for q in t { f(&mut b, q[0]); f(&mut b, q[1]); } }
    u(&mut b, soup.p.len() as u32);
    for (p, t) in soup.p.iter().zip(soup.uv.iter()) { for c in p { f(&mut b, *c); } f(&mut b, t[0]); f(&mut b, t[1]); }
    u(&mut b, soup.t.len() as u32);
    for (t, m) in soup.t.iter().zip(soup.m.iter()) { for c in t { u(&mut b, *c); } u(&mut b, *m); }
    u(&mut b, top);
    b.extend_from_slice(&g.i0.to_le_bytes());
    b.extend_from_slice(&g.j0.to_le_bytes());
    u(&mut b, g.nx as u32);
    u(&mut b, g.ny as u32);
    for v in &g.z { f(&mut b, *v); }
    for v in &g.drop { f(&mut b, *v); }
    f(&mut b, tile_uv);
    if let Some(k) = sk {
        u(&mut b, k.crossed.len() as u32);
        for (q, kind) in &k.crossed { u(&mut b, *kind as u32); u(&mut b, q.len() as u32); for p in q { f(&mut b, p[0]); f(&mut b, p[1]); } }
        u(&mut b, k.nbi.len() as u32);
        for n in &k.nbi {
            match n { None => u(&mut b, 0), Some(v) => { u(&mut b, 1); for c in v { f(&mut b, *c); } } }
        }
        u(&mut b, k.noskew.len() as u32);
        for &x in &k.noskew { u(&mut b, x as u32); }
    }
    // (666: the unseated lattice, when given: a trailing block, so inputs without one read as before)
    if !g.pre.is_empty() {
        b.extend_from_slice(b"RSHOPRE1");
        for v in &g.pre { f(&mut b, *v); }
    }
    // (the tunnel parts, when there are any: a trailing block as well)
    if !tubes.is_empty() {
        b.extend_from_slice(b"RSHOTUB1");
        u(&mut b, tubes.len() as u32);
        for p in tubes { f(&mut b, p.hw); u(&mut b, p.pts.len() as u32); for q in &p.pts { f(&mut b, q[0]); f(&mut b, q[1]); } }
    }
    b
}

/// The bytes of a soup (positions, uvs, triangles, materials) and of drops, as compared across platforms.
pub fn output_bytes(drops: &[f64], soup: &Soup) -> Vec<u8> {
    let mut b = Vec::new();
    for v in drops { b.extend_from_slice(&v.to_le_bytes()); }
    for p in &soup.p { for c in p { b.extend_from_slice(&c.to_le_bytes()); } }
    for t in &soup.uv { for c in t { b.extend_from_slice(&c.to_le_bytes()); } }
    for t in &soup.t { for c in t { b.extend_from_slice(&c.to_le_bytes()); } }
    for m in &soup.m { b.extend_from_slice(&m.to_le_bytes()); }
    b
}

/// Run an input file: (the drops at every lattice node, the zone's soup, its stats).
pub fn run_input(b: &[u8]) -> Result<(Vec<f64>, Soup, ZoneStats), String> {
    struct R<'a> { b: &'a [u8], i: usize }
    impl R<'_> {
        fn take(&mut self, n: usize) -> Result<&[u8], String> {
            if self.i + n > self.b.len() { return Err("handover input: truncated".into()); }
            let s = &self.b[self.i..self.i + n]; self.i += n; Ok(s)
        }
        fn u(&mut self) -> Result<u32, String> { Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap())) }
        fn i(&mut self) -> Result<i64, String> { Ok(i64::from_le_bytes(self.take(8)?.try_into().unwrap())) }
        fn f(&mut self) -> Result<f64, String> { Ok(f64::from_le_bytes(self.take(8)?.try_into().unwrap())) }
    }
    let mut r = R { b, i: 0 };
    let tag = r.take(8)?.to_vec();
    if tag != b"RSHOVER1" && tag != b"RSHOVER2" { return Err("handover input: bad magic".into()); }
    let s = r.f()?;
    let mut lists: Vec<Vec<Part>> = Vec::new();
    for _ in 0..2 {
        let n = r.u()? as usize;
        let mut v = Vec::with_capacity(n.min(1 << 20));
        for _ in 0..n {
            let hw = r.f()?;
            let k = r.u()? as usize;
            let mut pts = Vec::with_capacity(k.min(1 << 20));
            for _ in 0..k { pts.push([r.f()?, r.f()?]); }
            v.push(Part { pts, hw });
        }
        lists.push(v);
    }
    let nt = r.u()? as usize;
    let mut tunnels = Vec::new();
    for _ in 0..nt { let k = r.u()? as usize; let mut pts = Vec::new(); for _ in 0..k { pts.push([r.f()?, r.f()?]); } tunnels.push(pts); }
    let mut soup = Soup::default();
    let nv = r.u()? as usize;
    for _ in 0..nv { soup.p.push([r.f()?, r.f()?, r.f()?]); soup.uv.push([r.f()?, r.f()?]); }
    let ntr = r.u()? as usize;
    for _ in 0..ntr {
        let t = [r.u()?, r.u()?, r.u()?];
        if t.iter().any(|&v| v as usize >= nv) { return Err("handover input: index out of range".into()); }
        soup.t.push(t); soup.m.push(r.u()?);
    }
    let top = r.u()?;
    let (i0, j0) = (r.i()?, r.i()?);
    let (nx, ny) = (r.u()? as usize, r.u()? as usize);
    let mut g = Grid { i0, j0, nx, ny, s, z: Vec::new(), drop: Vec::new(), pre: Vec::new() };
    for _ in 0..nx * ny { g.z.push(r.f()?); }
    for _ in 0..nx * ny { g.drop.push(r.f()?); }
    let tile_uv = r.f()?;
    let mut sk: Option<SkewIn> = None;
    if tag == b"RSHOVER2" {
        let mut k = SkewIn::default();
        let nc = r.u()? as usize;
        for _ in 0..nc {
            let kind = r.u()? as u8;
            let n = r.u()? as usize;
            let mut q = Vec::with_capacity(n.min(1 << 20));
            for _ in 0..n { q.push([r.f()?, r.f()?]); }
            k.crossed.push((q, kind));
        }
        let nn = r.u()? as usize;
        for _ in 0..nn { k.nbi.push(if r.u()? == 1 { Some([r.f()?, r.f()?, r.f()?, r.f()?]) } else { None }); }
        let nk = r.u()? as usize;
        for _ in 0..nk { k.noskew.push(r.u()? == 1); }
        sk = Some(k);
    }
    if r.i + 8 <= r.b.len() && &r.b[r.i..r.i + 8] == b"RSHOPRE1" {
        r.i += 8;
        for _ in 0..nx * ny { g.pre.push(r.f()?); }
    }
    let mut tubes = Vec::new();
    if r.i + 8 <= r.b.len() && &r.b[r.i..r.i + 8] == b"RSHOTUB1" {
        r.i += 8;
        for _ in 0..r.u()? {
            let hw = r.f()?;
            let mut pts = Vec::new();
            for _ in 0..r.u()? { pts.push([r.f()?, r.f()?]); }
            tubes.push(Part { pts, hw });
        }
    }
    let grounds = lists.pop().unwrap();
    let bridges = lists.pop().unwrap();
    let ends = Ends::build(&bridges, grounds, &tunnels, s, sk.as_ref()).with_tubes(tubes);
    let mut drops = Vec::with_capacity(nx * ny);
    for b in 0..ny { for a in 0..nx { let q = g.xy(i0 + a as i64, j0 + b as i64); drops.push(ends.drop_at(q[0], q[1])); } }
    let (out, st) = zone(&soup, top, &ends, &g, tile_uv);
    Ok((drops, out, st))
}

#[cfg(test)]
mod tests {

    #[test]
    fn connected_end_windows() {
        let boxes = [[8., 0., 12., 2.], [0., 0., 3., 2.], [4., 3., 7., 5.],
                     [0., 9., 12., 10.], [f64::NAN, 0., 0., 0.]];
        assert_eq!(end_groups(&boxes, 1.), vec![vec![1, 2, 0], vec![3]]);
        assert!(end_groups(&boxes, 0.).is_empty());
    }

    #[test]
    fn a_junction_at_a_short_approachs_far_end_is_the_ends_own() {
        // a deck from x = 0 west to -40, a 3 m stub east of its end into a ring road whose surface (half width 5)
        // reaches over the deck's first metres: dropped there as at a plain end; a road crossing under it is not
        let deck = Part { pts: vec![[0.0, 0.0], [-40.0, 0.0]], hw: 5.0 };
        let stub = Part { pts: vec![[0.0, 0.0], [3.0, 0.0]], hw: 4.0 };
        let ring = Part { pts: vec![[3.0, 0.0], [3.0, 20.0]], hw: 5.0 };
        let e = Ends::new(&[deck.clone()], vec![stub.clone(), ring.clone()], &[], 1.0);
        assert_eq!(e.ends.len(), 1);
        assert!(e.drop_at(-2.0, 1.0) > 0.0, "the ring at the end is the end's junction");
        // (a long approach: the roads at its far end are no junction of the end's)
        let long = Part { pts: vec![[0.0, 0.0], [30.0, 0.0]], hw: 4.0 };
        let ring2 = Part { pts: vec![[-3.0, -20.0], [-3.0, 20.0]], hw: 5.0 };
        let f = Ends::new(&[deck], vec![long, ring2], &[], 1.0);
        assert_eq!(f.drop_at(-2.0, 1.0), 0.0, "a road under the deck keeps its ground");
    }

    use super::*;

    fn flat_grid(i0: i64, j0: i64, n: usize, s: f64, z: f64, ends: &Ends) -> Grid {
        let mut g = Grid { i0, j0, nx: n, ny: n, s, z: vec![0.0; n * n], drop: vec![0.0; n * n], pre: Vec::new() };
        for b in 0..n { for a in 0..n {
            let (x, y) = ((i0 + a as i64) as f64 * s, (j0 + b as i64) as f64 * s);
            let d = ends.drop_at(x, y);
            g.drop[b * n + a] = d;
            g.z[b * n + a] = z - d;
        } }
        g
    }

    fn deck_soup(x0: f64, x1: f64, hw: f64, z: f64) -> Soup {
        // a flat deck top from x0 to x1 (|y| <= hw), split into 2 m rows, material 1
        let mut s = Soup::default();
        let mut x = x0;
        while x < x1 - 1e-9 {
            let xn = (x + 2.0).min(x1);
            let b = s.p.len() as u32;
            for p in [[x, -hw, z], [xn, -hw, z], [xn, hw, z], [x, hw, z]] { s.p.push(p); s.uv.push([0.0, 0.0]); }
            s.t.push([b, b + 1, b + 2]); s.t.push([b, b + 2, b + 3]); s.m.push(1); s.m.push(1);
            x = xn;
        }
        s
    }

    fn road_ends() -> Ends {
        // a deck from x = 0.3 to 60 along y = 0.2, its approach on the ground before it
        let b = Part { pts: vec![[0.3, 0.2], [60.0, 0.2]], hw: 4.0 };
        let gnd = Part { pts: vec![[-40.0, 0.2], [0.3, 0.2]], hw: 4.0 };
        Ends::new(&[b], vec![gnd], &[], 1.0)
    }

    /// (627) A 40 m overpass over a road at 60 degrees ends along it: the drop starts D0 past the skewed end line on
    /// either side (0.577 m along per m across); a waterway crossed the same way skews it too; a viaduct's is square.
    #[test]
    fn a_skewed_end_drops_from_its_own_line() {
        let b = Part { pts: vec![[0.3, 0.2], [40.3, 0.2]], hw: 4.0 };
        let gnd = Part { pts: vec![[-40.0, 0.2], [0.3, 0.2]], hw: 4.0 };
        let road = Part { pts: vec![[20.3 - 25.0, 0.2 - 43.30127018922193], [20.3 + 25.0, 0.2 + 43.30127018922193]], hw: 3.5 };
        let none: Vec<(Vec<P2>, u8)> = Vec::new();
        let e = Ends::new_skewed(&[b.clone()], vec![gnd.clone(), road.clone()], &[], 1.0, Some((&none, &[], &[])));
        let k = e.ends.iter().position(|x| dist(x.p, [0.3, 0.2]) < 1e-9).unwrap();
        assert!((e.ends[k].sk - 0.5773502691896257).abs() < 1e-9, "{:?}", e.ends[k].sk);
        assert_eq!(e.drop_at(3.0, 3.2), 0.0);           // (left: the line 1.73 m in)
        assert!(e.drop_at(4.0, 3.2) > 0.0);
        assert!(e.drop_at(0.5, -2.8) > 0.0);            // (right: the line 1.73 m back)
        let sq = Ends::new(&[b.clone()], vec![gnd.clone(), road.clone()], &[], 1.0);
        assert_eq!(sq.drop_at(0.5, -2.8), 0.0);
        let water = vec![(road.pts.clone(), crate::skew::KIND_WATER)];
        let w = Ends::new_skewed(&[b.clone()], vec![gnd.clone()], &[], 1.0, Some((&water, &[], &[])));
        assert!(w.ends.iter().any(|x| x.sk != 0.0));
        // a side road along the end line 2 m before it (the tip would lie on it): the skew eased until clear, or square
        let side = Part { pts: vec![[-2.0 - 25.0, 0.2 - 43.30127018922193], [-2.0 + 25.0, 0.2 + 43.30127018922193]], hw: 2.0 };
        let t = Ends::new_skewed(&[b.clone()], vec![gnd.clone(), road.clone(), side], &[], 1.0, Some((&none, &[], &[])));
        let kt = t.ends.iter().find(|x| dist(x.p, [0.3, 0.2]) < 1e-9).unwrap().sk;
        assert!(kt.abs() < 0.5773502691896257 * 0.75 + 1e-9, "{kt}");
        // an approach whose surface cannot be cut along the line (noskew): square
        let ns = Ends::new_skewed(&[b.clone()], vec![gnd.clone(), road.clone()], &[], 1.0, Some((&none, &[], &[true, false])));
        assert!(ns.ends.iter().all(|x| x.sk == 0.0));
        let more = Part { pts: vec![[40.3, 0.2], [140.3, 0.2]], hw: 4.0 };
        let v = Ends::new_skewed(&[b, more], vec![gnd, road], &[], 1.0, Some((&none, &[], &[])));
        assert!(v.ends.iter().all(|x| x.sk == 0.0));
    }

    #[test]
    fn ground_ends_only() {
        let e = road_ends();
        assert_eq!(e.ends.len(), 1, "the far end has no approach");
        assert!((e.ends[0].p[0] - 0.3).abs() < 1e-12);
        // dropped past 1.5 m, full to 10 m, gone past 18 m, not beside it
        assert_eq!(e.drop_at(1.0, 0.0), 0.0);
        assert_eq!(e.drop_at(3.0, 0.0), DROP_M);
        assert_eq!(e.drop_at(3.0, 4.0), DROP_M);
        assert_eq!(e.drop_at(3.0, 4.5), 0.0);
        assert!(e.drop_at(6.8, 0.2) > 0.0 && e.drop_at(6.8, 0.2) < DROP_M);
        assert_eq!(e.drop_at(9.0, 0.0), 0.0);
        // a road crossing under it keeps its ground
        let b = Part { pts: vec![[0.3, 0.2], [60.0, 0.2]], hw: 4.0 };
        let gnd = Part { pts: vec![[-40.0, 0.2], [0.3, 0.2]], hw: 4.0 };
        let cross = Part { pts: vec![[1.0, -30.0], [1.0, 30.0]], hw: 1.0 };
        let e2 = Ends::new(&[b.clone()], vec![gnd.clone(), cross], &[], 1.0);
        assert_eq!(e2.drop_at(2.0, 0.0), 0.0);
        assert_eq!(e2.drop_at(4.0, 0.0), DROP_M);
        // a copy of the deck from the same end (a road read whole and as its sections) keeps the end
        let sec = Part { pts: vec![[0.3, 0.2], [30.0, 0.2]], hw: 4.0 };
        let e4 = Ends::new(&[b.clone(), sec], vec![gnd.clone()], &[], 1.0);
        assert!(e4.ends.len() >= 1 && e4.drop_at(3.0, 0.0) == DROP_M);
        // an end another deck goes on from is no ground end
        let b2 = Part { pts: vec![[-20.0, 0.2], [0.3, 0.2]], hw: 4.0 };
        let e3 = Ends::new(&[b, b2], vec![gnd], &[], 1.0);
        assert_eq!(e3.ends.len(), 0);
    }

    #[test]
    fn the_zone_meets_the_ground_on_its_own_nodes() {
        let e = road_ends();
        let g = flat_grid(-45, -20, 90, 1.0, 10.0, &e);
        // the deck 3 cm over the ground at its end (a lip today), on from x = 0.3; and a slab 5 m past it, at ground
        let mut soup = deck_soup(0.3, 40.0, 4.45, 10.03);
        let past = deck_soup(-5.0, 0.3, 4.45, 10.02);
        let b = soup.p.len() as u32;
        soup.p.extend(past.p); soup.uv.extend(past.uv);
        for t in past.t { soup.t.push([t[0] + b, t[1] + b, t[2] + b]); }
        soup.m.extend(past.m);
        let (out, st) = zone(&soup, 1, &e, &g, 4.0);
        assert!(st.squares_z > 0 && st.squares_u > 0, "{:?}", st);
        // nothing of the deck left before its end at ground level
        for t in &out.t {
            for &v in t { let p = out.p[v as usize]; assert!(!(p[0] < 0.0 && p[2] < 10.3), "{:?}", p); }
        }
        // every free edge of the top in the lanes: on the ground's own height where it meets the ground (0 mm)
        let mut ec: BTreeMap<((i64, i64, i64), (i64, i64, i64)), (u32, [f64; 3], [f64; 3])> = BTreeMap::new();
        let q = |v: [f64; 3]| ((v[0] * 1000.0).round() as i64, (v[1] * 1000.0).round() as i64, (v[2] * 1000.0).round() as i64);
        for t in &out.t {
            for k in 0..3 {
                let (a, b) = (out.p[t[k] as usize], out.p[t[(k + 1) % 3] as usize]);
                let (ka, kb) = (q(a), q(b));
                if ka == kb { continue; }
                let key = if ka < kb { (ka, kb) } else { (kb, ka) };
                ec.entry(key).or_insert((0, a, b)).0 += 1;
            }
        }
        let mut free = 0;
        for (_k, (n, a, b)) in &ec {
            if *n != 1 { continue; }
            let m = [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0, (a[2] + b[2]) / 2.0];
            if m[1].abs() > 3.0 || m[0] > 3.0 { continue; }   // (the hand-over; the split's own seams farther on are T-joints)
            free += 1;
            // the end's free edges lie on lattice edges at the ground's height
            assert!((m[2] - 10.0).abs() < 1e-9, "a lip at {:?}: {} mm", m, (m[2] - 10.0) * 1000.0);
            assert!(a[0] == a[0].round() || a[1] == a[1].round());
        }
        assert!(free > 0);
        // the deck's height kept past the blend; the mismatch faded in between
        let mut zmax_far: f64 = 0.0;
        for p in &out.p { if p[0] > 9.0 && p[0] < 30.0 && p[1].abs() < 3.0 { zmax_far = zmax_far.max((p[2] - 10.03).abs()); } }
        assert!(zmax_far < 1e-9, "{}", zmax_far);
        // deterministic
        let (out2, _) = zone(&soup, 1, &e, &g, 4.0);
        assert_eq!(out.p.len(), out2.p.len());
        assert!(out.p.iter().zip(out2.p.iter()).all(|(a, b)| a == b));
    }

    #[test]
    fn a_deck_beside_the_end_is_untouched() {
        let e = road_ends();
        let g = flat_grid(-45, -40, 110, 1.0, 10.0, &e);
        let mut soup = deck_soup(0.3, 40.0, 4.45, 10.01);
        // a through deck 10 m beside it at the same level, running past the end line
        let mut other = deck_soup(-30.0, 40.0, 4.45, 10.01);
        for p in other.p.iter_mut() { p[1] += 10.5; }
        let b = soup.p.len() as u32;
        soup.p.extend(other.p.iter().cloned()); soup.uv.extend(other.uv.iter().cloned());
        for t in &other.t { soup.t.push([t[0] + b, t[1] + b, t[2] + b]); }
        soup.m.extend(other.m.iter().cloned());
        let (out, st) = zone(&soup, 1, &e, &g, 4.0);
        assert!(st.squares_h > 0, "{:?}", st);
        // the other deck's top area unchanged
        let area = |s: &Soup, f: &dyn Fn([f64; 3]) -> bool| -> f64 { s.t.iter().filter(|t| f(s.p[t[0] as usize]) && f(s.p[t[1] as usize]) && f(s.p[t[2] as usize]))
            .map(|t| n3(normal3(s.p[t[0] as usize], s.p[t[1] as usize], s.p[t[2] as usize])) / 2.0).sum() };
        let beside = |p: [f64; 3]| p[1] > 5.9;
        assert!((area(&other, &beside) - area(&out, &beside)).abs() < 1e-6, "{} {}", area(&other, &beside), area(&out, &beside));
    }

    /// (Fort Pitt's outbound tube, 2026-12-26) A tunnel's floor slab along the end's approach, or along a tunnel beside
    /// a ground approach, is not the deck's: it stays whole. The deck's own concrete past its end goes as before, and so
    /// does a slab of the same place without a tunnel there; the file runs to the same bytes.
    #[test]
    fn a_tunnels_floor_is_not_the_decks() {
        let b = vec![Part { pts: vec![[0.3, 0.2], [60.0, 0.2]], hw: 4.0 }];
        let area = |s: &Soup, x1: f64| -> f64 { s.t.iter().zip(&s.m).filter(|(t, &m)| m == 0 && t.iter().all(|&v| s.p[v as usize][0] <= x1 + 1e-9))
            .map(|(t, _)| n3(normal3(s.p[t[0] as usize], s.p[t[1] as usize], s.p[t[2] as usize])) / 2.0).sum() };
        let run = |tube: Part, own: Vec<Part>, tubes: &[Part], half: f64| -> (f64, f64) {
            let mut gr = own;
            gr.push(tube);
            let e = Ends::new(&b, gr.clone(), &[], 1.0).with_tubes(tubes.to_vec());
            assert_eq!(e.ends.len(), 1);
            // (the hill from the portal back, at x = -7; the open metres to the deck on the ground)
            let mut g = flat_grid(-45, -20, 90, 1.0, 10.0, &e);
            for (i, z) in g.z.iter_mut().enumerate() { let x = -45.0 + (i % 90) as f64; if x < -7.0 { *z += (-7.0 - x).min(9.0); } }
            let mut soup = deck_soup(0.3, 40.0, 4.45, 10.02);
            for (x0, x1, z) in [(-29.0, -7.0, 9.95), (-2.0, 0.3, 9.9)] {
                let mut f = deck_soup(x0, x1, half, z);
                let n = soup.p.len() as u32;
                for t in f.t.iter_mut() { for v in t.iter_mut() { *v += n; } }
                soup.p.extend(f.p); soup.uv.extend(f.uv); soup.t.extend(f.t.iter()); soup.m.extend(f.m.iter().map(|_| 0));
            }
            let (o, st) = zone(&soup, 1, &e, &g, 4.0);
            assert!(st.squares_h > 0, "{st:?}");
            let (_, o2, _) = run_input(&encode_input(&b, &gr, &[], &soup, 1, &g, 4.0, None, tubes)).unwrap();
            assert_eq!(output_bytes(&[], &o), output_bytes(&[], &o2));
            (area(&o, -7.0) / area(&soup, -7.0), (area(&o, 0.3) - area(&o, -7.0)) / (area(&soup, 0.3) - area(&soup, -7.0)))
        };
        // the approach itself the tunnel: whatever lies flat before the end line is its floor (the second sheet: the
        // decks start at their end lines, so a sheet there is no deck's)
        let t = Part { pts: vec![[-300.0, 0.2], [0.3, 0.2]], hw: 4.0 };
        let (floor, past) = run(t.clone(), vec![], &[t.clone()], 4.0);
        assert!(absf(floor - 1.0) < 1e-9, "{floor}");
        assert!(absf(past - 1.0) < 1e-3, "{past}");        // (but slivers within LINE_TOL_M of the line)
        let (floor, _) = run(t.clone(), vec![], &[], 4.0);
        assert!(floor < 0.2, "{floor}");
        // a tunnel ending at x = -7 beside / under the end's ground approach: its floor stays, the deck's own part goes
        let near = Part { pts: vec![[-60.0, 0.2], [-30.0, 0.2], [-7.0, 0.2]], hw: 4.0 };
        let own = Part { pts: vec![[-40.0, 0.2], [0.3, 0.2]], hw: 4.0 };
        let (floor, past) = run(near.clone(), vec![own], &[near], 4.0);
        assert!(absf(floor - 1.0) < 1e-9, "{floor}");
        assert!(past < 0.01, "{past}");
    }

    /// A closed slab from x0 (at the left edge x0 + yaw, at the right x0 - yaw) to x1, |y - 0.2| <= hw, its top's
    /// material `top`, the rest `m`; turned by (cos, sin) about the origin.
    fn box_soup(x0: f64, yaw: f64, x1: f64, hw: f64, z: f64, top: u32, m: u32, (c, n): (f64, f64)) -> Soup {
        let mut s = Soup::default();
        for h in [z, z - 1.2] {
            for (x, y) in [(x0 - yaw, 0.2 - hw), (x1, 0.2 - hw), (x1, 0.2 + hw), (x0 + yaw, 0.2 + hw)] {
                s.p.push([c * x - n * y, n * x + c * y, h]); s.uv.push([0.0, 0.0]);
            }
        }
        s.t = vec![[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6]];
        for k in 0..4u32 { let l = (k + 1) % 4; s.t.push([k, k + 4, l]); s.t.push([l, k + 4, l + 4]); }
        s.m = vec![top, top];
        s.m.resize(12, m);
        s
    }

    /// (review of fff58e725, P1) The square holding the end line lies along the tunnel too: the deck's end face went on
    /// standing there across the lanes, its top cleared. Closed slabs (the tunnel's concrete 0, the deck's 2, its top 1):
    /// wherever the end line lies in its square, square to the lattice or turned, the deck's concrete goes as it does
    /// without a tunnel, and the tunnel's floor, up to a portal off the lattice, stays whole.
    #[test]
    fn a_decks_end_face_does_not_stay_on_a_tunnels_floor() {
        let turn = |q: P2, r: (f64, f64)| [r.0 * q[0] - r.1 * q[1], r.1 * q[0] + r.0 * q[1]];
        let line = |pts: &[P2], hw: f64, r: (f64, f64)| Part { pts: pts.iter().map(|&q| turn(q, r)).collect(), hw };
        // (up, down, across the lanes) m2 of material m
        let areas = |o: &Soup, m: u32, r: (f64, f64)| -> [f64; 3] {
            let mut a = [0.0; 3];
            for (t, _) in o.t.iter().zip(&o.m).filter(|(_, &k)| k == m) {
                let n = normal3(o.p[t[0] as usize], o.p[t[1] as usize], o.p[t[2] as usize]);
                let l = n3(n);
                if n[2] > 0.5 * l { a[0] += l / 2.0; } else if n[2] < -0.5 * l { a[1] += l / 2.0; }
                else if absf(n[0] * r.0 + n[1] * r.1) > 0.7 * l { a[2] += l / 2.0; }
            }
            a
        };
        let join = |a: &Soup, b: &Soup| -> Soup {
            let mut s = a.clone();
            let n = s.p.len() as u32;
            s.p.extend(b.p.iter()); s.uv.extend(b.uv.iter()); s.m.extend(b.m.iter());
            s.t.extend(b.t.iter().map(|t| [t[0] + n, t[1] + n, t[2] + n]));
            s
        };
        let run = |xe: f64, r: (f64, f64), grounds: &[Part], tubes: &[Part], soup: &Soup| -> Soup {
            let b = vec![line(&[[xe, 0.2], [xe + 60.0, 0.2]], 4.0, r)];
            let e = Ends::new(&b, grounds.to_vec(), &[], 1.0).with_tubes(tubes.to_vec());
            let g = flat_grid(-60, -60, 140, 1.0, 10.0, &e);
            let (o, st) = zone(soup, 1, &e, &g, 4.0);
            assert!(st.squares_h > 0, "{st:?}");
            o
        };
        for r in [(1.0, 0.0), (0.8, 0.6), (0.6, -0.8)] {
            for xe in [0.3, 0.55, 0.7, 0.95] {
                for (mis, yaw) in [(0.02, 0.0), (0.12, 0.0), (0.12, 0.18), (0.28, 0.0)] {
                    let deck = box_soup(xe, yaw, xe + 40.0, 4.45, 10.0 + mis, 1, 2, r);
                    let face = 1.2 * 8.9;
                    let at = format!("end {xe} turned {r:?} deck {mis} over its ground, yaw {yaw}");
                    // the approach the tunnel, up to the deck
                    let t = line(&[[-300.0, 0.2], [xe, 0.2]], 4.0, r);
                    let soup = join(&deck, &box_soup(-40.0, 0.0, xe, 4.2, 9.95, 0, 0, r));
                    let (o, was) = (run(xe, r, &[t.clone()], &[t.clone()], &soup), run(xe, r, &[t.clone()], &[], &soup));
                    let (a, w) = (areas(&o, 2, r), areas(&was, 2, r));
                    assert!(absf(a[2] - w[2]) < 1e-6 && w[2] < 1.05 * face, "{at}: {a:?} {w:?}");    // (its far end's face)
                    if yaw == 0.0 { assert!(absf(a[1] - w[1]) < 1e-6, "{at}: {a:?} {w:?}"); }
                    let (f, all) = (areas(&o, 0, r), areas(&soup, 0, r));
                    assert!(absf(f[0] - all[0]) < 1e-6 && absf(f[1] - all[1]) < 1e-6, "{at}: the floor {f:?} of {all:?}");
                    assert!(areas(&was, 0, r)[0] < 0.7 * all[0], "{at}");
                    // a ground approach on from the tunnel's portal, 7.4 m before the deck: its floor whole as well
                    let tube = line(&[[-300.0, 0.2], [xe - 7.4, 0.2]], 4.0, r);
                    let own = line(&[[xe - 7.4, 0.2], [xe, 0.2]], 4.0, r);
                    let soup = join(&deck, &box_soup(-40.0, 0.0, xe - 7.4, 4.2, 9.95, 0, 0, r));
                    let o = run(xe, r, &[own, tube.clone()], &[tube], &soup);
                    let (f, all) = (areas(&o, 0, r), areas(&soup, 0, r));
                    assert!(absf(f[0] - all[0]) < 1e-6 && absf(f[1] - all[1]) < 1e-6, "{at}: the portal's floor {f:?} of {all:?}");
                    // an ordinary bridge, a tunnel crossing under its ground approach: as if it were not there, even
                    // for a slab reaching over the approach
                    let own = line(&[[-300.0, 0.2], [xe, 0.2]], 4.0, r);
                    let soup = join(&deck, &box_soup(xe - 1.4, 0.0, xe, 4.45, 10.0 + mis, 2, 2, r));
                    for (x, hw) in [(-3.0, 4.0), (-1.0, 1.5)] {
                        let tube = line(&[[x, -60.0], [x, 60.0]], hw, r);
                        let gr = [own.clone(), tube.clone()];
                        assert_eq!(output_bytes(&[], &run(xe, r, &gr, &[tube], &soup)), output_bytes(&[], &run(xe, r, &gr, &[], &soup)), "{at}");
                    }
                }
            }
        }
    }

    /// Which squares lie along a tunnel: repeated points leave its portals where they are; a tunnel only crossing the
    /// approach in the map is none of the end's, one running with it or starting on it is.
    #[test]
    fn a_tunnel_ends_at_its_portals_and_belongs_to_the_approach() {
        let b = [Part { pts: vec![[0.0, 0.0], [60.0, 0.0]], hw: 4.0 }];
        let own = Part { pts: vec![[-60.0, 0.0], [0.0, 0.0]], hw: 4.0 };
        let of = |pts: Vec<P2>, hw: f64| Ends::new(&b, vec![own.clone()], &[], 1.0).with_tubes(vec![Part { pts, hw }]);
        let e = of(vec![[-60.0, 0.0], [-60.0, 0.0], [-30.0, 0.0], [-7.0, 0.0], [-7.0, 0.0]], 4.0);
        assert_eq!(e.tubes[0].pts, vec![[-60.0, 0.0], [-30.0, 0.0], [-7.0, 0.0]]);
        assert!(e.on_tube(0, [-7.5, 0.5]) && e.on_tube(0, [-6.5, 0.5]) && !e.on_tube(0, [-5.5, 0.5]));
        assert!(of(vec![[-7.0, 0.0], [-7.0, 0.0]], 4.0).tubes.is_empty());
        assert!(!of(vec![[-3.0, -60.0], [-3.0, 60.0]], 4.0).on_tube(0, [-2.5, 0.5]));       // crossing under
        assert!(of(vec![[-60.0, 6.0], [40.0, 6.0]], 1.5).on_tube(0, [-9.5, 4.5]));         // beside, the approach's way
        assert!(of(vec![[-9.0, 3.0], [-9.0, 60.0]], 1.5).on_tube(0, [-9.5, 3.5]));         // branching off it
    }

    #[test]
    fn the_same_bytes_whatever_the_parts_order_and_through_a_file() {
        let b = vec![Part { pts: vec![[0.3, 0.2], [60.0, 0.2]], hw: 4.0 }, Part { pts: vec![[60.0, 0.2], [90.0, 0.2]], hw: 4.0 }];
        let gr = vec![Part { pts: vec![[-40.0, 0.2], [0.3, 0.2]], hw: 4.0 }, Part { pts: vec![[4.0, -30.0], [4.0, 30.0]], hw: 0.4 }];
        let e = Ends::new(&b, gr.clone(), &[], 1.0);
        let g = flat_grid(-45, -20, 90, 1.0, 10.0, &e);
        let soup = deck_soup(0.3, 40.0, 4.45, 10.03);
        let one = encode_input(&b, &gr, &[], &soup, 1, &g, 4.0, None, &[]);
        let (mut br, mut grr) = (b.clone(), gr.clone());
        br.reverse(); grr.reverse();
        br.push(b[0].clone());       // (a copy read twice)
        let two = encode_input(&br, &grr, &[], &soup, 1, &g, 4.0, None, &[]);
        let (d1, o1, _) = run_input(&one).unwrap();
        let (d2, o2, _) = run_input(&two).unwrap();
        assert_eq!(output_bytes(&d1, &o1), output_bytes(&d2, &o2));
        let (o3, _) = zone(&soup, 1, &e, &g, 4.0);
        assert_eq!(output_bytes(&[], &o1), output_bytes(&[], &o3));
    }

    #[test]
    fn a_seated_node_counts_as_it_lay() {
        // the ground before the cut 0.12 m over the deck's top (it hands over); the seat raised the nodes past the end
        // line 0.2 m more (dr < 0): the end still hands over, built on the raised nodes; the same ground unseated,
        // 0.32 m over the top, keeps the deck whole
        let e = road_ends();
        let seat = |dz: f64, dr: f64| {
            let mut g = flat_grid(-45, -20, 90, 1.0, 9.8, &e);
            for b in 0..g.ny { for a in 0..g.nx {
                let k = b * g.nx + a;
                let (x, y) = ((g.i0 + a as i64) as f64, (g.j0 + b as i64) as f64);
                if g.drop[k] == 0.0 && x >= 0.0 && x <= 2.0 && y.abs() <= 4.45 { g.z[k] += dz; g.drop[k] = dr; }
            } }
            g
        };
        let soup = deck_soup(0.3, 40.0, 4.45, 9.68);
        let (out, st) = zone(&soup, 1, &e, &seat(0.2, -0.2), 4.0);
        assert!(st.squares_h > 0, "{:?}", st);
        assert!(out.p.iter().any(|p| p[0] > 0.3 && p[0] < 1.8 && p[1].abs() < 3.0 && (p[2] - 10.0).abs() < 1e-9));
        // its first squares' deck top cleared, judged by the ground before the cut (0.12 m over it; the seated ground
        // 0.32 m over it had kept that top buried under the seat)
        for t in &out.t {
            for &v in t {
                let p = out.p[v as usize];
                assert!(!(p[0] > 0.31 && p[0] < 0.99 && p[1].abs() < 3.0 && (p[2] - 9.68).abs() < 1e-9), "{:?}", p);
            }
        }
        let (_o2, st2) = zone(&soup, 1, &e, &seat(0.2, 0.0), 4.0);
        assert_eq!(st2.squares_h, 0, "{:?}", st2);
        // the unseated lattice given decides, not z + drop (the seated height less an unquantised lift can land in
        // another bin at the tolerance): seated 10.10, lift 0.11: z + drop 9.99, 0.31 over the top (kept); the
        // unseated lattice 9.97, 0.29 over it (hands over)
        let mut gq = seat(0.30, -0.11);
        let (_o4, st4) = zone(&soup, 1, &e, &gq, 4.0);
        assert_eq!(st4.squares_h, 0, "{:?}", st4);
        gq.pre = gq.drop.iter().map(|&d| if d < 0.0 { 9.97 } else { f64::NAN }).collect();
        let (_o3, st3) = zone(&soup, 1, &e, &gq, 4.0);
        assert!(st3.squares_h > 0, "{:?}", st3);
    }

    #[test]
    fn the_seat_plan_is_the_zones_own_decision() {
        // the deck's top 0.12 m over its ground at its end: the zone's undropped corners round it raised to the top;
        // 1.5 m over it: the end kept whole, nothing raised
        let e = road_ends();
        let g = flat_grid(-45, -20, 90, 1.0, 10.0, &e);
        let (p, tops) = seat_plan(&deck_soup(0.3, 40.0, 4.45, 10.12), 1, &e, &g);
        assert!(!p.is_empty());
        assert!(p.iter().all(|&((i, _j), z)| (z - 10.12).abs() < 1e-9 && (i as f64) >= -1.0 && (i as f64) <= 2.0), "{:?}", p);
        let mut q = p.clone();
        q.sort_by(|a, b| a.0.cmp(&b.0));
        assert_eq!(p, q, "in node order");
        assert!(seat_plan(&deck_soup(0.3, 40.0, 4.45, 11.5), 1, &e, &g).0.is_empty());
        // a road joining at the end square to the deck keeps its ground there
        let gnd2 = Part { pts: vec![[0.3, 0.2], [0.3, -30.0]], hw: 2.0 };
        let mut e2 = road_ends();
        e2.grounds.push(gnd2);
        assert!(e2.seat_keeps(0, [1.0, -1.0]) && !e2.seat_keeps(0, [1.0, 3.9]));
        // the seat band: the deck's first squares past its end line, its width; not the approach farther back
        assert!(e.in_seat_band([1.0, 0.2]) && e.in_seat_band([0.0, 4.5]) && !e.in_seat_band([-3.0, 0.2]) && !e.in_seat_band([6.0, 0.2]));
        // and the zone's own output is as it was; deciding by the plan's own tops it is the same again
        let (a, _) = zone(&deck_soup(0.3, 40.0, 4.45, 10.12), 1, &e, &g, 4.0);
        let (b, _) = zone_tops(&deck_soup(0.3, 40.0, 4.45, 10.12), 1, &e, &g, 4.0, &tops);
        assert_eq!(a.p, b.p);
        // tops 1.5 m higher (another reading of the deck): the zone decides by them, not by its soup (kept whole)
        let off: Tops = tops.iter().map(|(&k, v)| (k, v.map(|z| z + 1.5))).collect();
        let (_c, sc) = zone_tops(&deck_soup(0.3, 40.0, 4.45, 10.12), 1, &e, &g, 4.0, &off);
        assert_eq!(sc.squares_h, 0, "{:?}", sc);
    }

    #[test]
    fn the_end_box_contains_the_entire_plan() {
        let mut ends = road_ends();
        let soup = deck_soup(0.3, 40.0, 4.45, 10.12);
        for skew in [0.0, -0.75, 0.75] {
            ends.ends[0].sk = skew;
            let full = flat_grid(-80, -80, 161, 1.0, 10.0, &ends);
            let expected = seat_plan(&soup, 1, &ends, &full);
            assert!(!expected.0.is_empty());
            let [x0, y0, x1, y1] = ends.boxes(2.0)[0];
            let side = (x1.ceil() - x0.floor()).max(y1.ceil() - y0.floor()) as usize + 2;
            let local = flat_grid(x0.floor() as i64, y0.floor() as i64, side, 1.0, 10.0, &ends);
            assert_eq!(expected, seat_plan(&soup, 1, &ends, &local));
        }
    }

    /// (GitHub #1744) A lattice node under the deck's first metres that lies in a deep cutting of the road beside: the
    /// deck goes on over it, it does not run down to it.
    #[test]
    fn a_node_in_a_cutting_under_the_deck_is_not_its_ground() {
        let e = road_ends();
        let mut g = flat_grid(-20, -10, 60, 1.0, 100.0, &e);
        for (x, y) in [(4i64, 1i64), (5, 1)] {
            let at = ((y + 10) * 60 + x + 20) as usize;
            assert!(g.drop[at] > 0.0);
            g.drop[at] = 0.0;
            g.z[at] = 94.0;
        }
        let deck = deck_soup(0.3, 60.0, 4.0, 100.0);
        let (o, st) = zone(&deck, 1, &e, &g, 3.0);
        assert!(st.squares_h > 0);
        // (one as the deck's own tile: its top cut off at the tile's border, x = 4.5)
        let (t, _) = zone(&deck_soup(0.3, 4.5, 4.0, 100.0), 1, &e, &g, 3.0);
        assert!(t.p.iter().all(|p| p[2] > 99.0));
        let low = o.p.iter().map(|p| p[2]).fold(f64::INFINITY, f64::min);
        assert!(low > 99.0, "{low}");
        // (and nothing of the deck is missing round them)
        let area: f64 = o.t.iter().map(|t| { let q = t.map(|v| o.p[v as usize]); 0.5 * absf((q[1][0] - q[0][0]) * (q[2][1] - q[0][1]) - (q[2][0] - q[0][0]) * (q[1][1] - q[0][1])) }).sum();
        let (o0, _) = zone(&deck, 1, &e, &flat_grid(-20, -10, 60, 1.0, 100.0, &e), 3.0);
        let area0: f64 = o0.t.iter().map(|t| { let q = t.map(|v| o0.p[v as usize]); 0.5 * absf((q[1][0] - q[0][0]) * (q[2][1] - q[0][1]) - (q[2][0] - q[0][0]) * (q[1][1] - q[0][1])) }).sum();
        assert!(absf(area - area0) < 0.01, "{area} {area0}");
    }

    #[test]
    fn a_deck_past_the_edge_of_the_raised_ground_is_kept() {
        // (GitHub #1782: the squares before the drop lose the deck lying on their ground; at the raised ground's edge
        // one corner is 7 m down, and the square's highest corner said the deck lay on it)
        let e = road_ends();
        let mut g = flat_grid(-20, -10, 60, 1.0, 100.0, &e);
        let at = |x: i64, y: i64| ((y + 10) * 60 + x + 20) as usize;
        assert!(!(g.drop[at(0, 1)] > 0.0));
        let top = |o: &Soup, x: f64, y: f64| o.t.iter().zip(&o.m).filter(|(_, &m)| m == 1)
            .any(|(t, _)| ray_tri(&t.map(|v| o.p[v as usize]), x, y).map_or(false, |z| absf(z - 100.0) < 0.05));
        let deck = deck_soup(-2.0, 60.0, 4.0, 100.0);
        let (o, st) = zone(&deck, 1, &e, &g, 3.0);
        assert!(st.squares_u > 0 && !top(&o, -0.4, 0.4) && !top(&o, 0.4, 1.4), "{st:?}");      // (on the ground: the ground's)
        g.z[at(0, 1)] = 93.0;
        let (o, _) = zone(&deck, 1, &e, &g, 3.0);
        for (x, y) in [(-0.4, 0.4), (0.4, 0.4), (-0.4, 1.4), (0.4, 1.4)] { assert!(top(&o, x, y), "{x} {y}"); }
        assert!(!top(&o, -1.4, 0.4));                                   // (the next square: whole ground again)
    }

    #[test]
    fn a_deck_high_over_its_ground_is_kept() {
        let e = road_ends();
        let g = flat_grid(-45, -20, 90, 1.0, 10.0, &e);
        let soup = deck_soup(0.3, 40.0, 4.45, 11.5);
        let (out, st) = zone(&soup, 1, &e, &g, 4.0);
        assert_eq!(st.squares_h, 0, "{:?}", st);
        let a0: f64 = soup.t.iter().map(|t| { let n = normal3(soup.p[t[0] as usize], soup.p[t[1] as usize], soup.p[t[2] as usize]); n3(n) }).sum();
        let a1: f64 = out.t.iter().map(|t| { let n = normal3(out.p[t[0] as usize], out.p[t[1] as usize], out.p[t[2] as usize]); n3(n) }).sum();
        assert!((a0 - a1).abs() < 1e-6, "{} {}", a0, a1);
    }
}
