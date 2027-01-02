//! M2 profile squares (BNE_ROADSYS=heights): the one profile per carriageway as bounded, keyed products.
//!
//! A whole vertical component can span a region (one Newark chain's read reached 125 map cells, 98 s of reading): too
//! much to read on a tile's path. So the profiles are solved per square of a fixed grid of the region frame (SQUARE_M),
//! each from the map inside its window (the square grown by BAND_M + MARGIN_M: its read list is that box, nothing
//! else), every Tier B section cut to the window (prof::plan_w: a cut end held to Tier A, height and slope; a coupling
//! outside the window holds nothing), and the squares' answers blended by a partition of unity: weight
//! phi_i(x) phi_j(y), phi a smoothstep ramp over BAND_M either side of each grid line (overlapping Schwarz: inside its
//! square one square's own answer; the MARGIN_M past its band keeps the cut ends' effect out of it). Linear couplings
//! (noses, floors, deck joints) met in every square stay met in the blend (a convex combination with the same weight
//! at the same point). A square is a function of its window's map data and the ground there alone: the same answer
//! whichever chain, tile or process asks, and a product that can be kept on disk or served by its key.
//!
//! What a square keeps (strokes with a Tier B section or a structure, their knots within its blend reach), what it
//! answers (`sample`: a deck vertex's height on the structure of its own map feature; a road point's height on the
//! stroke holding its feature) and its terrain targets (`pins`: the ground runs of its Tier B sections inside the
//! square itself, as heights.rs made them per chain: stations every PIN_STEP_M, every PIN_FINE_M near a structure end
//! or floor, a fade to 0 over the section's free ends, a share falling from its anchors, the road's half width; their
//! heights from the blend, by the caller).
use crate::geom::*;
use crate::io::Place;
use crate::net::{self, Net, Opts, SUP_GROUND, SUP_STRUCT, SUP_TUNNEL};
use crate::part;
use crate::prof;
use std::collections::BTreeMap;
use std::fmt::Write as _;

pub const SQ_FORMAT: u64 = 16;    // 16: QP_FORMAT 19, twin decks measured at two heights are not held together (TWIN_OBS_NEAR_M); 15: QP_FORMAT 18, the approach of a lifted deck takes three quarters of the climb, not half (GitHub #511), half still under another bridge (under_bridge); 14: QP_FORMAT 16, the approach of a lifted deck takes half of the climb (FILL_LIFT_SHARE, GitHub #511); 13 (709): a pin line's width from the lanes' new rows (net.rs outer, hang); 12: QP_FORMAT 15, a pin line's width counts where it is that wide (HALF_STEP_M); 11: QP_FORMAT 14 (net.rs ground_order: a deck just off the ground is not over one that is not; roads passing at a shallow angle keep their clearance); 10: a ground road comes up to the bridge it joins between its ends; a through road keeps its mapped lanes past a fork (net.rs fork_extra); 9: approaches on a smeared slope raised too (on_slope); 8: fitted depths, raised approaches (fill), a fork's side from a lane's width (geom.rs branch_side); 7 (695, tq259): TUN1 carries each run end's owner (End: range, hi, inner), no tsnap (rule P's moved portal shelved), cases over KEEP_ARMS_MAX refused, floors in the key; 6 (694, tq257): kcases (the keep problem) and tq in place of keep_by; 2 (M3); 3 (688, tq240): SqStroke.keep; 4 (689): keep at built mouths and in the key, no QP store counters in json; 5 (693, tq255): mlows apart from lows, keep_by (each keep entry's tunnel)
pub const SQUARE_M: f64 = 2000.0;
pub const BAND_M: f64 = 250.0;
pub const MARGIN_M: f64 = 850.0;
/// (SQ 8) m round the ends of a bridge newer than its survey its approaches are raised to the profile, over how many m
/// that ends, and the raise (m) it begins at and is whole after so many more (less is the ground's own roughness).
const FILL_REACH_M: f64 = 400.0;
const FILL_FADE_M: f64 = 100.0;
/// (SQ 8) The same round a structure's end that is measured (within FILL_OB_M in from it) and solved there within
/// FILL_OB_DZ_M of that; its approaches further on are the survey's.
const FILL_NEAR_M: f64 = 30.0;
const FILL_NEAR_FADE_M: f64 = 20.0;
const FILL_OB_M: f64 = 20.0;
const FILL_OB_DZ_M: f64 = 0.5;
/// (SQ 8) And only of a road that can be that end's approach: no further from its height than this grade makes over
/// the distance and a step, or a road passing under or beside the deck would be raised too.
const FILL_NEAR_GRADE: f64 = 0.1;
const FILL_NEAR_DZ_M: f64 = 0.5;
const FILL_FROM_M: f64 = 0.1;
/// (SQ 9) An end that is not measured counts as well where the ground just past it lies FILL_SLOPE_M or more under the
/// road and comes back up to it (FILL_NEAR_DZ_M) within FILL_BACK_M along the road: the elevation has the slope of the
/// embankment there, smeared over some ten metres, and the abutment on it is the road's.
const FILL_SLOPE_M: f64 = 1.0;
const FILL_BACK_M: f64 = 60.0;
const FILL_FULL_M: f64 = 0.4;
// (SQ 14) A fast road's deck that no survey measured, lifted off the ground at its end for what it crosses: its approach
// comes up part of the way, so the climb is shared between the two. Left on the ground, the deck's last 14 m took all of it,
// 2.4 m on a motorway in Perth (GitHub #511); raised all the way, it buried the roads beside it
const FILL_LIFT_M: f64 = 1.0;           // m the deck's end stands over the ground from where on
const FILL_LIFT_SHARE: f64 = 0.75;      // ... how much of the height its approach takes, less with the distance
const FILL_LIFT_UNDER: f64 = 0.5;       // ... and where another bridge passes over it less than FILL_LIFT_OVER_M above it:
const FILL_LIFT_OVER_M: f64 = 7.5;      // that much closer to its girders (Fort Pitt Bridge, its lower deck's end under a ramp)
// m the lowest land under the deck lies below the land up to FILL_LIFT_BESIDE_M beside it, from where on and where in full:
// on flat land the elevation does not have the road below any lower, so its plan digs it out, and the bridge comes down to
// its own road (Aligarh, India, GitHub #1707: a hump of 3 m on a flat highway else)
const FILL_LIFT_SEEN_M: [f64; 2] = [1.5, 2.0];
const FILL_LIFT_BESIDE_M: f64 = 40.0;
const FILL_LIFT_KMH: f64 = 80.0;
/// (SQ 11) But an end mapped this close before the top of the wall it rests on, the road beside its foot, is at its ground
/// there already: raised from the foot's height, the earth lay 3.6 m high in that road's lane (GitHub #1457).
const WALL_REACH_M: f64 = prof::H_M;
const WALL_M: f64 = 2.0;
const KEEP_M: f64 = BAND_M + 15.0;      // knots kept round the square (its weight reaches BAND_M past it)
const GRID_M: f64 = 32.0;
const MATCH_M: f64 = 3.0;               // m a deck vertex may lie off its structure's knots
const ROAD_MATCH_M: f64 = 1.0;          // m a point of a road may lie off the same road's knots in another square
const MATCH_COS: f64 = 0.7071067811865476;
const SUP_TOL_M: f64 = 3.0;
/// (695, tq259, Codex r238c #6) The most arms a node may have for a keep case to be stated at it. The pairing is an
/// exact maximum matching, first by rank (lex_max_matching): at most 8 x 8 = 64 edges here, 65 matchings of at most 16
/// searches of at most 64 adjacency visits: 66,560 visits per resolution, whatever the map. Over it no case is stated
/// (keep_ends), resolve_joint keeps nothing and both byte readers refuse the case: the deck end at such a node and the
/// ramps handing over to it are dug as any low is (the pre-688 dip); a deck end at its own stroke's mouth still keeps.
/// An integer count of the node's whole arm list, taken before any candidate: the same on every platform.
pub const KEEP_ARMS_MAX: usize = 16;
const JOINT_COS: f64 = 0.7071067811865476;   // (689) cos 45 degrees: a tunnel going on from a deck at a node (keep_ends)
const HELD_SIN: f64 = 0.3;              // (636, T1) a road over a tunnel: its crossing's sine at least this ...
const HELD_PAD_M: f64 = 2.0;            // ... and this past its half width either side: the stretch the tube stays a lid ...
// ... where the cover there takes the road's lowest lid (roads.MAJOR_LOW_H on the classes of roads.CONCRETE_WALL_CLASSES,
// else net::TUNNEL_LID_MIN_M = roads.TUNNEL_LOW_H)
const HELD_MAJOR: [&str; 6] = ["motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"];
const HELD_MAJOR_LOW_M: f64 = 5.0;
const DECK_PAST_M: f64 = 60.0;          // (M5) m past a mapped structure end a deck of the deck builder still takes its profile
const FEAT_TOL_M: f64 = 2.0;
/// (695, tq259) m the net line between two knots ds apart along it with chord c lies off that chord at most: the
/// semi-minor axis of the ellipse with foci the knots and major axis ds (every path of length ds between them lies in
/// it). 0 for a straight stretch; at most ds / 2 (prof::H_M / 2 for road knots).
fn chord_slack(ds: f64, c: f64) -> f64 { 0.5 * (ds * ds - c * c).max(0.0).sqrt() }
const CORNER_LEG_M: f64 = 0.25;         // (695, tq259) m: a corner's leg this short has no direction of its own (SqStroke::corner)
/// (695, tq259) the grid radius round a point that holds every stroke whose envelope (project_env) is within r of it.
const ENV_M: f64 = prof::H_M / 2.0;
const PIN_STEP_M: f64 = 2.5;
const PIN_FINE_M: f64 = 0.25;
const PIN_FINE_REACH_M: f64 = 20.0;
const PIN_END_IN_M: f64 = 0.05;
const SHARE_REACH_M: f64 = 200.0;
const SHARE_DROP: f64 = 0.9;
const HALF_MAX_M: f64 = 15.0;
/// (GitHub #1457) m a pin line's half width may differ within one piece: it counts over the whole piece. An 8 m wide street
/// that ends in a merge raised 20 m of ground all along, over the motorway lane beside it.
const HALF_STEP_M: f64 = 1.0;
const HAND_MIN_M: f64 = 40.0;           // (M3) the reach round a structure end / floor over which the profile's ground
const HAND_MAX_M: f64 = 200.0;          // goes back to the plans' own: half the approach reach, within these
const TUNNEL_FADE_M: f64 = 120.0;       // m past a tunnel portal its section's targets fade in (today's tunnels own
                                        // their portals' heights: TunnelProfiles)

pub fn sq_of(p: P2) -> (i64, i64) { ((p[0] / SQUARE_M).floor() as i64, (p[1] / SQUARE_M).floor() as i64) }

pub fn bounds(sq: (i64, i64)) -> [f64; 4] {
    let (x0, y0) = (sq.0 as f64 * SQUARE_M, sq.1 as f64 * SQUARE_M);
    [x0, y0, x0 + SQUARE_M, y0 + SQUARE_M]
}

pub fn grow(b: [f64; 4], d: f64) -> [f64; 4] { [b[0] - d, b[1] - d, b[2] + d, b[3] + d] }

/// The square's read box (its window).
pub fn window(sq: (i64, i64)) -> [f64; 4] { grow(bounds(sq), BAND_M + MARGIN_M) }

fn smooth(u: f64) -> f64 { let u = clampf(u, 0.0, 1.0); u * u * (3.0 - 2.0 * u) }

fn phi(x: f64, i: i64) -> f64 {
    let (a, b) = (i as f64 * SQUARE_M - BAND_M, (i + 1) as f64 * SQUARE_M - BAND_M);
    smooth((x - a) / (2.0 * BAND_M)) - smooth((x - b) / (2.0 * BAND_M))
}

/// The squares weighing point p, with their weights (> 0; they sum to 1 up to rounding), in (x, y) order.
pub fn weights(p: P2) -> Vec<((i64, i64), f64)> {
    let (i, j) = sq_of(p);
    let mut out = Vec::new();
    for di in -1..=1 {
        let wx = phi(p[0], i + di);
        if wx <= 0.0 { continue; }
        for dj in -1..=1 {
            let wy = phi(p[1], j + dj);
            if wy > 0.0 { out.push(((i + di, j + dj), wx * wy)); }
        }
    }
    out
}

/// The squares whose weight reaches a box.
pub fn squares_of_box(b: [f64; 4]) -> Vec<(i64, i64)> {
    let g = grow(b, BAND_M);
    let (i0, j0) = sq_of([g[0], g[1]]);
    let (i1, j1) = sq_of([g[2], g[3]]);
    let mut out = Vec::new();
    for i in i0..=i1 { for j in j0..=j1 { out.push((i, j)); } }
    out
}

/// A map feature's id as both the deck builder and the lane graph name it: the row id before its first point, less a
/// lane section's suffix.
pub fn feature_of(fid: &str) -> &str {
    let b = fid.split('|').next().unwrap_or(fid);
    b.split("~lanes").next().unwrap_or(b)
}

/// (694, tq257, Codex r238b #3) One end of a tunnel range: what Python's legacy(feature, lat, lon) is asked about it,
/// the map feature of the range just inside that end and the mapped end's point. One question, one answer per end:
/// the old fade towards it, its record mouth's dig and the keeps at its mouth all take that answer (legacy_weights).
/// 693 asked a range at the end nearest the asking line for the fade and the dig, at the end nearest the mouth for a
/// keep, both with the feature at the range's middle: one line could drop a mouth's dig and keep its ground.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct TunEnd { pub feat: String, pub p: P2 }

/// (694, tq257) The tunnel mouths a deck end or an arm has within reach, by where each comes from: fixed (the mapped end
/// of a tunnel without a record: there whatever is flagged), built (a record's mouth: there unless its end is flagged
/// legacy), mapped (the mapped end of a tunnel with a record: there only when it is flagged, as the record-less solve
/// then builds it). active: any there under the flags. The mouths are chosen first; the pairing reads only `active`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Mouths { pub fixed: bool, pub built: Vec<TunEnd>, pub mapped: Vec<TunEnd> }

impl Mouths {
    pub fn any(&self) -> bool { self.fixed || !self.built.is_empty() || !self.mapped.is_empty() }
    pub fn active(&self, leg: &dyn Fn(&TunEnd) -> bool) -> bool {
        self.fixed || self.built.iter().any(|e| !leg(e)) || self.mapped.iter().any(|e| leg(e))
    }
}

/// (694, tq257) One arm at a node, as resolve_joint reads it: id (its stroke's uid, its start end), its way out of the
/// node, whether traffic may enter / leave the node along it, whether it has a deck end within SUP_TOL_M of the node
/// (deck), whether its deck reaches the node (reach: hand's deck_there) and its mouths within SUP_TOL_M of the node.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct KArm { pub id: (u64, bool), pub out: P2, pub fin: bool, pub fout: bool, pub deck: bool, pub reach: bool, pub mouths: Mouths }

/// (694, tq257) One station x of a stroke whose ground may be kept, with the whole question: its own stroke's mouths
/// within SUP_TOL_M of it (arms empty: kept when one is active) or the node it ends at (arm `me` of arms: kept when
/// resolve_joint keeps that arm). The question is stored, not an answer: the answer needs the legacy flags.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct KeepCase { pub x: f64, pub own: Mouths, pub me: usize, pub arms: Vec<KArm> }

impl KeepCase {
    pub fn active(&self, leg: &dyn Fn(&TunEnd) -> bool) -> bool {
        if self.arms.is_empty() { self.own.active(leg) } else { resolve_joint(&self.arms, leg).0.get(self.me).copied().unwrap_or(false) }
    }
    /// Every tunnel end its answer reads.
    pub fn ends(&self) -> Vec<&TunEnd> {
        let mut v: Vec<&TunEnd> = self.own.built.iter().chain(self.own.mapped.iter()).collect();
        for a in &self.arms { v.extend(a.mouths.built.iter().chain(a.mouths.mapped.iter())); }
        v
    }
}

/// (694, tq257) A maximum matching of the edges (deck arm, mouth arm) over n arms, each arm in one edge at most; of the
/// maximum ones the first in the edges' order: an edge is taken when a maximum matching with it and the edges taken
/// before it exists (the lexicographically smallest list of edge positions). Kuhn's augmenting paths: integers only.
pub fn lex_max_matching(n: usize, edges: &[(usize, usize)]) -> Vec<(usize, usize)> {
    fn grow(d: usize, adj: &[Vec<usize>], seen: &mut [bool], mt: &mut [Option<usize>]) -> bool {
        for &t in &adj[d] {
            if seen[t] { continue; }
            seen[t] = true;
            if mt[t].is_none() || grow(mt[t].unwrap(), adj, seen, mt) { mt[t] = Some(d); return true; }
        }
        false
    }
    let most = |used: &[bool]| -> usize {
        let mut adj: Vec<Vec<usize>> = vec![Vec::new(); n];
        for &(d, t) in edges { if !used[d] && !used[t] { adj[d].push(t); } }
        let mut mt: Vec<Option<usize>> = vec![None; n];
        let mut m = 0;
        for d in 0..n {
            if adj[d].is_empty() { continue; }
            let mut seen = vec![false; n];
            if grow(d, &adj, &mut seen, &mut mt) { m += 1; }
        }
        m
    };
    let mut used = vec![false; n];
    let mut left = most(&used);
    let mut out = Vec::new();
    for &(d, t) in edges {
        if left == 0 { break; }
        if d == t || used[d] || used[t] { continue; }
        used[d] = true;
        used[t] = true;
        if most(&used) + 1 == left { out.push((d, t)); left -= 1; } else { used[d] = false; used[t] = false; }
    }
    out
}

/// (694, tq257, Codex r238b #1 #2) THE pairing rule at a node, one pure function: which arms keep their end's ground
/// (per arm, in the arms' order) and the joints (deck arm, mouth arm). Under the flags (leg: a tunnel end is left off
/// the record):
/// 1. the active mouths are chosen first: an arm with an active mouth (Mouths::active) is a mouth arm; of the others
///    one with a deck end is a deck arm;
/// 2. a deck arm D and a mouth arm T can be a joint when T goes on from D (their ways out within JOINT_COS of opposite)
///    and traffic can pass from one to the other (in along one, out along the other);
/// 3. the joints are a maximum matching of those, each arm in one joint at most; of the maximum ones the one that is
///    first by its edges sorted most opposite first, then by D's id, then T's (lex_max_matching: comparisons and
///    integer positions only, no sum of floats);
/// 4. kept: every joint's deck arm; and an arm with no deck end and in no joint (a ground road ending there) when the
///    deck it hands over to is a joint's deck: of the arms whose deck reaches the node and that traffic can pass to or
///    from it, the one its way out is most opposite (ties: the first by id).
/// The arms are read in id order (then by their other fields), so the answer does not depend on the order given; a
/// deck arm in no joint keeps nothing (its ground is dug as any low's is).
/// 693 paired greedily (decks 180 / 205, mouths 0 / -25: one joint where two fit), paired the record's mouths and the
/// mapped ends in two passes and picked from their union by flag (a pairing some flag mixes need was in neither), and
/// handed a one-way ramp to a deck no traffic could pass to.
/// (695, tq259, Codex r238c #5) A mouth arm is a mouth arm only: never a ramp (4.'s receiver; 694 kept an unmatched
/// mouth arm's end as a ramp's) and never the deck a ramp hands over to (694: a mouth arm whose deck reached the node
/// could win that scan and, being no joint's deck, leave the ramp unkept beside the real joint).
/// (695, Codex r238c #6) Over KEEP_ARMS_MAX arms: nothing kept, no joint (the bound of the matching's work; both byte
/// readers refuse such a case, keep_ends states none).
pub fn resolve_joint(arms: &[KArm], leg: &dyn Fn(&TunEnd) -> bool) -> (Vec<bool>, Vec<(usize, usize)>) {
    let n = arms.len();
    if n > KEEP_ARMS_MAX { return (vec![false; n], Vec::new()); }
    let mouth_in: Vec<bool> = arms.iter().map(|a| a.mouths.active(leg)).collect();
    let mut ord: Vec<usize> = (0..n).collect();
    let key = |i: usize| { let a = &arms[i]; (a.id.0, a.id.1, a.out[0].to_bits(), a.out[1].to_bits(), a.fin, a.fout, a.deck, a.reach, mouth_in[i]) };
    ord.sort_by(|&p, &q| key(p).cmp(&key(q)));
    let a: Vec<&KArm> = ord.iter().map(|&i| &arms[i]).collect();
    let mouth: Vec<bool> = ord.iter().map(|&i| mouth_in[i]).collect();
    let flow = |p: &KArm, q: &KArm| (p.fin && q.fout) || (q.fin && p.fout);
    let mut cand: Vec<(f64, usize, usize)> = Vec::new();
    for d in 0..n {
        if mouth[d] || !a[d].deck { continue; }
        for t in 0..n {
            if !mouth[t] { continue; }
            let c = dot(a[d].out, a[t].out);
            if c <= -JOINT_COS && flow(a[d], a[t]) { cand.push((c, d, t)); }
        }
    }
    cand.sort_by(|p, q| p.0.total_cmp(&q.0).then(p.1.cmp(&q.1)).then(p.2.cmp(&q.2)));
    let edges: Vec<(usize, usize)> = cand.iter().map(|e| (e.1, e.2)).collect();
    let joints = lex_max_matching(n, &edges);
    let mut kept = vec![false; n];
    let mut paired = vec![false; n];
    for &(d, t) in &joints { kept[d] = true; paired[d] = true; paired[t] = true; }
    for r in 0..n {
        if a[r].deck || paired[r] || mouth[r] { continue; }
        let mut best: Option<(f64, usize)> = None;
        for o in 0..n {
            if o == r || mouth[o] || !a[o].reach || !flow(a[r], a[o]) { continue; }
            let c = dot(a[r].out, a[o].out);
            if c.is_nan() { continue; }
            if best.map(|b| c < b.0).unwrap_or(true) { best = Some((c, o)); }
        }
        if let Some((_, o)) = best { if joints.iter().any(|j| j.0 == o) { kept[r] = true; } }
    }
    let mut out = vec![false; n];
    for (i, &k) in kept.iter().enumerate() { out[ord[i]] = k; }
    (out, joints.iter().map(|&(d, t)| (ord[d], ord[t])).collect())
}

// (694, tq257) the keep cases' bytes: in the square's own format and, with a line's questions, the blob Python hands
// back to roadsys_pins_legacy unread (legacy_blob / legacy_unblob)
fn put_u(b: &mut Vec<u8>, v: u64) { b.extend_from_slice(&v.to_le_bytes()); }
fn put_f(b: &mut Vec<u8>, v: f64) { b.extend_from_slice(&v.to_bits().to_le_bytes()); }
fn put_end(b: &mut Vec<u8>, e: &TunEnd) { put_u(b, e.feat.len() as u64); b.extend_from_slice(e.feat.as_bytes()); put_f(b, e.p[0]); put_f(b, e.p[1]); }
fn put_mouths(b: &mut Vec<u8>, m: &Mouths) {
    put_u(b, m.fixed as u64);
    for v in [&m.built, &m.mapped] { put_u(b, v.len() as u64); for e in v.iter() { put_end(b, e); } }
}
fn put_cases(b: &mut Vec<u8>, cases: &[KeepCase]) {
    put_u(b, cases.len() as u64);
    for c in cases {
        put_f(b, c.x);
        put_mouths(b, &c.own);
        put_u(b, c.me as u64);
        put_u(b, c.arms.len() as u64);
        for a in &c.arms {
            put_u(b, a.id.0);
            put_u(b, a.id.1 as u64 | (a.fin as u64) << 1 | (a.fout as u64) << 2 | (a.deck as u64) << 3 | (a.reach as u64) << 4);
            put_f(b, a.out[0]);
            put_f(b, a.out[1]);
            put_mouths(b, &a.mouths);
        }
    }
}
struct Rd<'a> { b: &'a [u8], pos: usize }
impl Rd<'_> {
    fn u(&mut self) -> Result<u64, String> {
        if self.pos + 8 > self.b.len() { return Err("roadsys square: short".into()); }
        let v = u64::from_le_bytes(self.b[self.pos..self.pos + 8].try_into().unwrap());
        self.pos += 8;
        Ok(v)
    }
    fn f(&mut self) -> Result<f64, String> { Ok(f64::from_bits(self.u()?)) }
    /// (a count of items of at least `each` bytes: never more than the bytes left hold)
    fn n(&mut self, each: usize) -> Result<usize, String> {
        let n = self.u()?;
        if n > ((self.b.len() - self.pos) / each.max(1)) as u64 { return Err("roadsys square: size".into()); }
        Ok(n as usize)
    }
    fn end(&mut self) -> Result<TunEnd, String> {
        let l = self.n(1)?;
        let feat = String::from_utf8(self.b[self.pos..self.pos + l].to_vec()).map_err(|e| e.to_string())?;
        self.pos += l;
        Ok(TunEnd { feat, p: [self.f()?, self.f()?] })
    }
    fn mouths(&mut self) -> Result<Mouths, String> {
        let fixed = self.u()?;
        if fixed > 1 { return Err("roadsys square: keep mouths".into()); }
        let mut m = Mouths { fixed: fixed == 1, ..Default::default() };
        let n = self.n(24)?;
        for _ in 0..n { m.built.push(self.end()?); }
        let n = self.n(24)?;
        for _ in 0..n { m.mapped.push(self.end()?); }
        Ok(m)
    }
    fn cases(&mut self) -> Result<Vec<KeepCase>, String> {
        let n = self.n(48)?;
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            let x = self.f()?;
            let own = self.mouths()?;
            let me = self.u()?;
            let na = self.n(56)?;
            if na > KEEP_ARMS_MAX { return Err("roadsys square: keep arms over the cap".into()); }
            if (na == 0 && me != 0) || (na > 0 && me >= na as u64) { return Err("roadsys square: keep arm".into()); }
            let mut arms = Vec::with_capacity(na);
            for _ in 0..na {
                let id = self.u()?;
                let fl = self.u()?;
                if fl > 31 { return Err("roadsys square: keep arm flags".into()); }
                let out = [self.f()?, self.f()?];
                arms.push(KArm { id: (id, fl & 1 != 0), out, fin: fl & 2 != 0, fout: fl & 4 != 0, deck: fl & 8 != 0, reach: fl & 16 != 0, mouths: self.mouths()? });
            }
            out.push(KeepCase { x, own, me: me as usize, arms });
        }
        Ok(out)
    }
}

/// (694, tq257) A pin line's questions and keep cases as bytes (RoadsysSquare.tunnel_lines gives them to Python, which
/// hands them back to roadsys_pins_legacy with one flag per question) and back; every byte read, every count checked.
pub fn legacy_blob(qs: &[TunEnd], cases: &[KeepCase]) -> Vec<u8> {
    let mut b: Vec<u8> = b"RSKC".to_vec();
    put_u(&mut b, qs.len() as u64);
    for e in qs { put_end(&mut b, e); }
    put_cases(&mut b, cases);
    b
}
pub fn legacy_unblob(data: &[u8]) -> Result<(Vec<TunEnd>, Vec<KeepCase>), String> {
    if data.len() < 4 || &data[..4] != b"RSKC" { return Err("roadsys keep cases: magic".into()); }
    let mut r = Rd { b: data, pos: 4 };
    let n = r.n(24)?;
    let mut qs = Vec::with_capacity(n);
    for _ in 0..n { qs.push(r.end()?); }
    let cases = r.cases()?;
    if r.pos != data.len() { return Err("roadsys keep cases: trailing bytes".into()); }
    Ok((qs, cases))
}

const FLOOR_LOW_M: f64 = 12.0;      // m from a floor's point its lower road's line is looked for (floor_grounds)
const FLOOR_UNDER_M: f64 = 2.0;     // m under the deck a road there is the crossed one, not the deck's twin

#[derive(Clone, Debug, Default)]
pub struct SqStroke {
    pub uid: u64,
    pub s: Vec<f64>,                 // the kept knots' stations
    pub pts: Vec<P2>,
    pub z: Vec<f64>,
    pub half: Vec<f64>,
    pub feats: Vec<(f64, f64, String)>,      // (s0, s1, map feature) of its parts
    pub sup: Vec<(f64, f64, u8, f64)>,      // non-ground intervals (with a structure's drawn depth, M3)
    pub secs: Vec<(f64, f64, bool, bool, f64)>,   // Tier B sections: (s0, s1, free at s0, free at s1, fade length)
    pub anchors: Vec<f64>,                  // structure ends and floors (the shares' anchors)
    pub hand: Vec<f64>,                     // (M3) where the profile owns the ground: structure ends, floors it is the upper road of
    pub keep: Vec<f64>,                     // (688) those of its hand stations that are deck ends at a tunnel's mouth
    pub lows: Vec<f64>,                     // (M3) floors it is the lower road of (the ground there only dug)
    pub mlows: Vec<f64>,                    // (693, tq255) its record's portals (runs' mouth ends): dug as lows are, kept apart
    pub kcases: Vec<KeepCase>,              // (694, tq257) every station that may be kept with its whole question (keep: those kept with nothing flagged)
    pub tq: Vec<[TunEnd; 2]>,               // (694, tq257) with the record: per tunnel range (sup order) its two ends' questions
    pub tpts: Vec<[P2; 2]>,                 // (695, tq259) with the record: per tunnel range its two mapped end points, exact (the net line's, not the knots' chord): tunnel_mouths' owner point
    pub hand_m: f64,                        // (M3) m from those over which the ground goes back to the plans' own
    pub fill: Vec<f64>,                     // (SQ 8) per station, 1 where the ground is raised to the profile (an approach of a bridge newer than its survey: no ground there knows of it); empty: nowhere
    pub floors: Vec<f64>,                   // (M3) stations of the floors it is the upper road of (chain_heights' holds)
    pub held: Vec<f64>,                     // (SQ 8) those of its floors where it is measured and solved at its measurement
    pub tun: Vec<crate::tunnel::Run>,       // (T1, BNE_ROADSYS_TUNNELS) its tunnel record: covered runs (tunnel.rs)
}

impl SqStroke {
    fn at(&self, s: f64) -> f64 {
        let n = self.s.len();
        if n == 0 { return f64::NAN; }
        if n == 1 || s <= self.s[0] { return self.z[0]; }
        if s >= self.s[n - 1] { return self.z[n - 1]; }
        let k = self.s.partition_point(|&x| x <= s).saturating_sub(1).min(n - 2);
        let l = self.s[k + 1] - self.s[k];
        let u = if l > 0.0 { (s - self.s[k]) / l } else { 0.0 };
        self.z[k] * (1.0 - u) + self.z[k + 1] * u
    }
    /// (T1) The record's (kind, least inner cover) at station s: the run holding s (the first, at a shared end), else,
    /// strictly between two runs of one range (the record's stations are its knots: a vertex may fall between a run's
    /// last station and the next one's first), (695, tq259, Codex r259-roadfix #2) a daylight gap's when either run is
    /// one (the portal is the covered run's end: past it is daylight, never 255 for Python to fill with the covered
    /// kind, which made a covered sliver on the gap's side), else the earlier run's; (255, NaN) off every range.
    pub fn run_at(&self, s: f64) -> (u8, f64) {
        if let Some(r) = self.tun.iter().find(|r| s >= r.s0 - 1e-6 && s <= r.s1 + 1e-6) { return (r.kind, r.cmin); }
        for w in self.tun.windows(2) {
            let (p, q) = (&w[0], &w[1]);
            if s > p.s1 && s < q.s0 && p.own1.range == q.own0.range {
                let r = if p.kind == 0 { p } else if q.kind == 0 { q } else { p };
                return (r.kind, r.cmin);
            }
        }
        (255, f64::NAN)
    }
    fn feature_at(&self, s: f64) -> Option<&str> {
        self.feats.iter().find(|f| s >= f.0 - 1e-6 && s <= f.1 + 1e-6).map(|f| f.2.as_str())
    }
    /// (M5: within DECK_PAST_M past a structure's mapped end too: the deck builder lengthens decks over roads under
    /// them and over lidar-raised stretches; the profile is the carriageway's there as anywhere)
    fn on_structure(&self, s: f64) -> bool {
        self.sup.iter().any(|u| u.2 == SUP_STRUCT && s >= u.0 - DECK_PAST_M && s <= u.1 + DECK_PAST_M)
    }
    fn depth_at(&self, s: f64) -> Option<f64> {
        self.sup.iter().filter(|u| u.2 == SUP_STRUCT && s >= u.0 - DECK_PAST_M && s <= u.1 + DECK_PAST_M).map(|u| u.3).next()
    }
    /// (SQ 8) How far (0..1) the ground at station s is raised to the profile.
    fn fill_w(&self, s: f64) -> f64 {
        let n = self.s.len();
        if self.fill.len() != n || n < 2 { return 0.0; }
        let k = self.s.partition_point(|&x| x <= s).saturating_sub(1).min(n - 2);
        let l = self.s[k + 1] - self.s[k];
        let u = if l > 0.0 { clampf((s - self.s[k]) / l, 0.0, 1.0) } else { 0.0 };
        self.fill[k] * (1.0 - u) + self.fill[k + 1] * u
    }
    /// (M3) 1 at the stations where the plans' ground is kept (hand), falling to 0 over hand_m.
    fn hand_w(&self, s: f64) -> f64 {
        let d = self.hand.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x)));
        if d.is_finite() { smooth(1.0 - d / self.hand_m.max(1.0)) } else { 0.0 }
    }
    /// (M3) 1 at the floors it is the lower road of (lows), falling to 0 over hand_m.
    fn low_w(&self, s: f64) -> f64 {
        let d = self.lows.iter().chain(self.mlows.iter()).fold(f64::INFINITY, |m, &x| m.min(absf(s - x)));
        if d.is_finite() { smooth(1.0 - d / self.hand_m.max(1.0)) } else { 0.0 }
    }
    /// (688) 1 at a deck end that adjoins a tunnel's mouth (keep), falling to 0 over hand_m.
    pub fn keep_w(&self, s: f64) -> f64 {
        let d = self.keep.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x)));
        if d.is_finite() { smooth(1.0 - d / self.hand_m.max(1.0)) } else { 0.0 }
    }
    /// (689) The record's portals on this stroke (its runs' mouth ends, in run order).
    fn mouths(&self) -> Vec<f64> {
        self.tun.iter().flat_map(|r| r.mouths()).map(|m| m.0).collect()
    }
    /// (689) low_w split: the record's portals (mlows: a portal's own approach cut) and the floors it is the lower road
    /// of (lows). low_w is the larger of the two (smooth is monotone: the same number). (693, tq255, Codex r238a #3:
    /// two fields; 689-692 told them apart by station, a crossing at a mouth's own station was taken for the mouth)
    fn low_parts_w(&self, s: f64) -> (f64, f64) {
        let db = self.lows.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x)));
        let dm = self.mlows.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x)));
        let w = |d: f64| if d.is_finite() { smooth(1.0 - d / self.hand_m.max(1.0)) } else { 0.0 };
        (w(db), w(dm))
    }
    /// (687, tq240 S1) The part of (the profile's height less the plans' ground, where below it) the built ground takes
    /// at station s: the low's own weight, whatever else is near. A floor's lower road is built at the height the floor
    /// was solved against; before, a low inside the reach of the stroke's own structure end or upper floor (hand) was
    /// not dug, and the decks over it came down onto a road that stayed up (a ramp 2 m over its profile under two
    /// motorway decks, 30 m past its own deck's end).
    /// (688) Save round a deck end at a tunnel's mouth (keep): the plans' ground there is the hillside the portal is cut
    /// into, kept as before 687. 687 dug a ramp's ground beside a bridge-to-tunnel joint 4.8 m into the portal's face
    /// (the cover over the tube's first metres gone: steps, envelope and buried cells round the mouth).
    /// (689, Codex r240c) keep takes only the crossing lows' dig: a portal's own approach cut (the record's mouths among
    /// the lows) is dug whatever deck end is near (688 scaled both: an approach 2.6 m from a kept deck end lost 99 %).
    pub fn dig_w(&self, s: f64) -> f64 {
        let (base, mouth) = self.low_parts_w(s);
        ((1.0 - self.keep_w(s)) * base).max(mouth)
    }
    /// (station, offset) of q on the kept knots' polyline (nearest; ties the first) and the tangent there.
    fn project(&self, q: P2) -> (f64, f64, P2) {
        let (s, d, t, _g) = self.project_env(q);
        (s, d, t)
    }
    /// project, and (695, tq259, Codex r259-roadfix #1) how far q lies outside the line's own envelope: the least over
    /// the knot segments of (q's distance from the chord less chord_slack). The knots are points of the net line at
    /// stations s (prof::knot_points, deck.rs KNOT_M); between two of them the line is ds = s[k+1] - s[k] long, so every
    /// point of it lies within chord_slack of their chord (the exact ellipse bound). A map vertex at a corner the
    /// chord cuts (5 m knots: up to 2.5 m off, a 60 degree corner 1.06 m) is on its own stroke by this test, as a
    /// point on a straight stretch is by its offset; the station is still the nearest chord point's.
    fn project_env(&self, q: P2) -> (f64, f64, P2, f64) {
        let mut best = (f64::INFINITY, 0.0, [1.0, 0.0]);
        let mut g = f64::INFINITY;
        for k in 0..self.pts.len().saturating_sub(1) {
            let (a, b) = (self.pts[k], self.pts[k + 1]);
            let ab = sub(b, a);
            let l2 = dot(ab, ab);
            let u = if l2 > 0.0 { clampf(dot(sub(q, a), ab) / l2, 0.0, 1.0) } else { 0.0 };
            let d = norm(sub(q, lerp(a, b, u)));
            if d < best.0 { best = (d, self.s[k] + (self.s[k + 1] - self.s[k]) * u, unit(ab).unwrap_or([1.0, 0.0])); }
            g = g.min(d - chord_slack(self.s[k + 1] - self.s[k], l2.sqrt()));
        }
        if self.pts.len() == 1 { g = norm(sub(q, self.pts[0])); }
        (best.1, best.0, best.2, g)
    }
    /// (695, tq259, Codex r259c-roadfix #3) q as a CORNER of the line between two knots: for a match the envelope
    /// accepts and the chord does not (project_env: g within the radius, d over it; the readers call this only then),
    /// the knot segment whose envelope q is nearest (the least g; ties the first): the line runs a -> q -> b there, so
    /// q's station is the knot's plus the segment's length shared by the two legs (|q - a| : |q - b|; exact for a
    /// vertex of a two-leg stretch, where the legs sum to ds), and its tangent is a leg's (a leg under CORNER_LEG_M
    /// has none): the nearest chord point's station and the chord's direction, off by up to half a knot spacing and
    /// by half the turn (a 120 degree turn: the chord 60 degrees off the part's end tangent, the match refused).
    /// (station, the leg in, the leg out). None: no segment.
    fn corner(&self, q: P2) -> Option<(f64, Option<P2>, Option<P2>)> {
        let mut best: Option<(f64, usize)> = None;
        for k in 0..self.pts.len().saturating_sub(1) {
            let c = norm(sub(self.pts[k + 1], self.pts[k]));
            let (a, b) = (self.pts[k], self.pts[k + 1]);
            let ab = sub(b, a);
            let l2 = dot(ab, ab);
            let u = if l2 > 0.0 { clampf(dot(sub(q, a), ab) / l2, 0.0, 1.0) } else { 0.0 };
            let g = norm(sub(q, lerp(a, b, u))) - chord_slack(self.s[k + 1] - self.s[k], c);
            if best.map(|bst| g < bst.0).unwrap_or(true) { best = Some((g, k)); }
        }
        let (_g, k) = best?;
        let (a, b) = (self.pts[k], self.pts[k + 1]);
        let (la, lb) = (norm(sub(q, a)), norm(sub(b, q)));
        let ds = self.s[k + 1] - self.s[k];
        let st = if la + lb > 0.0 { self.s[k] + ds * (la / (la + lb)) } else { self.s[k] };
        let leg = |v: P2, l: f64| if l >= CORNER_LEG_M { unit(v) } else { None };
        Some((st, leg(sub(q, a), la), leg(sub(b, q), lb)))
    }
}

/// (695, tq259, Codex r259c-roadfix #3) sample's / tunnel_at's tangent gate: the chord's direction ts, or (a corner
/// match: SqStroke::corner) either leg's, within MATCH_COS of the asked tangent t.
fn tangent_ok(t: P2, ts: P2, legs: Option<(Option<P2>, Option<P2>)>) -> bool {
    if absf(dot(t, ts)) >= MATCH_COS { return true; }
    match legs {
        Some((a, b)) => a.map(|v| absf(dot(t, v)) >= MATCH_COS).unwrap_or(false) || b.map(|v| absf(dot(t, v)) >= MATCH_COS).unwrap_or(false),
        None => false,
    }
}

#[derive(Clone, Debug, Default)]
pub struct Square {
    pub sq: (i64, i64),
    pub strokes: Vec<SqStroke>,
    pub grid: BTreeMap<(i64, i64), Vec<usize>>,
    pub json: String,               // its stats (in its bytes: a function of its inputs)
    pub key: u64,
    pub cpu_json: String,           // its timings (not in its bytes)
    pub tunnels: bool,              // (T1) solved with the tunnel record (BNE_ROADSYS_TUNNELS): its "TUN1" block
}

impl Square {
    fn index(&mut self) {
        self.grid.clear();
        for (k, st) in self.strokes.iter().enumerate() {
            for w in st.pts.windows(2) {
                let (x0, x1) = ((w[0][0].min(w[1][0]) / GRID_M).floor() as i64, (w[0][0].max(w[1][0]) / GRID_M).floor() as i64);
                let (y0, y1) = ((w[0][1].min(w[1][1]) / GRID_M).floor() as i64, (w[0][1].max(w[1][1]) / GRID_M).floor() as i64);
                for gx in x0..=x1 { for gy in y0..=y1 { let v = self.grid.entry((gx, gy)).or_default(); if v.last() != Some(&k) { v.push(k); } } }
            }
        }
        for v in self.grid.values_mut() { v.sort(); v.dedup(); }
    }

    fn near(&self, q: P2, r: f64) -> Vec<usize> {
        let (x0, x1) = (((q[0] - r) / GRID_M).floor() as i64, ((q[0] + r) / GRID_M).floor() as i64);
        let (y0, y1) = (((q[1] - r) / GRID_M).floor() as i64, ((q[1] + r) / GRID_M).floor() as i64);
        let mut out = Vec::new();
        for gx in x0..=x1 { for gy in y0..=y1 { if let Some(v) = self.grid.get(&(gx, gy)) { out.extend_from_slice(v); } } }
        out.sort();
        out.dedup();
        out
    }

    /// This square's height at q (tangent t) on map feature `feat`: on a structure of that feature within MATCH_M
    /// when `deck`, else on a stroke of that feature within ROAD_MATCH_M; the nearest, ties by uid. None: no such.
    pub fn sample(&self, q: P2, t: Option<P2>, feat: &str, deck: bool) -> Option<f64> {
        let r = if deck { MATCH_M } else { ROAD_MATCH_M };
        let mut best: Option<(f64, u64, f64)> = None;
        // (695, tq259, Codex r259-roadfix #1: a road's vertex within ROAD_MATCH_M of its stroke's envelope, not of the
        // knots' chord, which cuts a corner by up to H_M / 2; a deck's knots are KNOT_M apart, within MATCH_M anyway)
        for k in self.near(q, if deck { r } else { r + ENV_M }) {
            let st = &self.strokes[k];
            let (mut s, d, ts, g) = st.project_env(q);
            if if deck { d > r } else { g > r } { continue; }
            // (r259c #3: a match by the envelope alone is a corner between two knots: its station and tangent the
            // two legs'; every match within r of the chord reads exactly as before)
            let mut legs = None;
            if !deck && d > r { if let Some((sc, la, lb)) = st.corner(q) { s = sc; legs = Some((la, lb)); } }
            // (its feature there, give or take FEAT_TOL_M: a deck's end vertex is its feature's end, where the knots'
            // chord may put the foot on the next feature)
            if !st.feats.iter().any(|f| f.2 == feat && s >= f.0 - FEAT_TOL_M && s <= f.1 + FEAT_TOL_M) { continue; }
            if deck && !st.on_structure(s) { continue; }
            if let Some(t) = t { if !tangent_ok(t, ts, legs) { continue; } }
            if best.map(|b| (d, st.uid) < (b.0, b.1)).unwrap_or(true) { best = Some((d, st.uid, st.at(s))); }
        }
        best.map(|b| b.2)
    }

    /// (T1) The tunnel record at q (tangent t) on map feature `feat`: (kind of the covered run there: 0 daylight gap,
    /// 1 lid, 2 full tube; 255 not covered; its least inner cover) on the nearest stroke of that feature within
    /// ROAD_MATCH_M (ties by uid), as `sample` finds it. None: no such stroke here.
    pub fn tunnel_at(&self, q: P2, t: Option<P2>, feat: &str) -> Option<(u8, f64)> {
        let mut best: Option<(f64, u64, (u8, f64))> = None;
        for k in self.near(q, ROAD_MATCH_M + ENV_M) {
            let st = &self.strokes[k];
            let (mut s, d, ts, g) = st.project_env(q);
            if g > ROAD_MATCH_M { continue; }       // (695: as sample's, the envelope's)
            let mut legs = None;                    // (r259c #3: a corner between two knots, as sample's)
            if d > ROAD_MATCH_M { if let Some((sc, la, lb)) = st.corner(q) { s = sc; legs = Some((la, lb)); } }
            if !st.feats.iter().any(|f| f.2 == feat && s >= f.0 - FEAT_TOL_M && s <= f.1 + FEAT_TOL_M) { continue; }
            if let Some(t) = t { if !tangent_ok(t, ts, legs) { continue; } }
            let got = st.run_at(s);
            if best.map(|b| (d, st.uid) < (b.0, b.1)).unwrap_or(true) { best = Some((d, st.uid, got)); }
        }
        best.map(|b| b.2)
    }

    /// (T1) The portals of the record whose point lies in this square itself (each portal in exactly one square):
    /// (point, outward unit direction, hole reach in (m), map feature there, stroke uid, owner), in stroke order.
    /// (695, tq259, Codex r238c #3) owner: the tunnel end the record made the portal for (tunnel::End): the map
    /// feature of its range just inside that mapped end and the mapped end's point (a portal that is no inner one IS
    /// at that point: rule P's move is shelved), and whether it is a daylight gap's mouth inside the range. The
    /// builder takes a part end's portal by this owner (tunnelrec._ends), never by what is near. Not the legacy
    /// question (st.tq: one per range).
    pub fn tunnel_mouths(&self) -> Vec<(P2, P2, f64, String, u64, TunEnd, bool)> {
        let b = bounds(self.sq);
        let mut out = Vec::new();
        for st in &self.strokes {
            let n = st.s.len();
            if n < 2 { continue; }
            let at = |s: f64| -> Option<(P2, P2)> {
                if s < st.s[0] - 1e-6 || s > st.s[n - 1] + 1e-6 { return None; }
                let k = st.s.partition_point(|&x| x <= s).saturating_sub(1).min(n - 2);
                let l = st.s[k + 1] - st.s[k];
                let u = if l > 0.0 { clampf((s - st.s[k]) / l, 0.0, 1.0) } else { 0.0 };
                Some((lerp(st.pts[k], st.pts[k + 1], u), unit(sub(st.pts[k + 1], st.pts[k])).unwrap_or([1.0, 0.0])))
            };
            let tunnels: Vec<(f64, f64)> = st.sup.iter().filter(|u| u.2 == SUP_TUNNEL).map(|u| (u.0, u.1)).collect();
            for r in &st.tun {
                for (s, hole, own, sign) in r.mouths() {
                    let Some((p, t)) = at(s) else { continue };
                    // (the owner's range: SqStroke.sup's tunnel intervals are the record's ranges in order; from_bytes
                    // and keep_ends hold own.range < tq.len(), pins holds tq.len() == the intervals')
                    let Some(&(ra, rb)) = tunnels.get(own.range) else { continue };
                    let e = if own.hi { rb } else { ra };
                    // (the owner point: the range end's exact mapped point (tpts, the net line's: the map vertex Python's
                    // part ends at), not the knots' chord through it, which cuts a corner by up to h / 2; a square
                    // without tpts (none: tunnels off) the chord's)
                    let op = st.tpts.get(own.range).map(|q| q[own.hi as usize])
                        .unwrap_or_else(|| if own.inner { at(e).map(|x| x.0).unwrap_or(p) } else { p });
                    // (695, tq259, Codex r259-roadfix #1) the square of an outer portal is the one holding its exact
                    // point (op: the part end the builder's box holds), not the chord's p, which may lie in a square
                    // off that box; a gap mouth's is its own point's (op names its range's end, elsewhere)
                    let sel = if own.inner { p } else { op };
                    if !(sel[0] >= b[0] && sel[0] < b[2] && sel[1] >= b[1] && sel[1] < b[3]) { continue; }
                    let f = st.feature_at(s).unwrap_or("").to_string();
                    let inside = if own.hi { (e - 0.01).max(ra) } else { (e + 0.01).min(rb) };
                    let of = st.feature_at(inside).or(st.feature_at(s)).unwrap_or("").to_string();
                    out.push((p, [t[0] * sign, t[1] * sign], hole, f, st.uid, TunEnd { feat: of, p: op }, own.inner));
                }
            }
        }
        out
    }

    /// (M3) The drawn depth (m) of the structure of map feature `feat` under q (as `sample` with deck: the nearest
    /// such structure within MATCH_M, ties by uid; the full depth where its segments gave none); None: no such structure.
    pub fn sample_depth(&self, q: P2, t: Option<P2>, feat: &str) -> Option<f64> {
        let mut best: Option<(f64, u64, f64)> = None;
        for k in self.near(q, MATCH_M) {
            let st = &self.strokes[k];
            let (s, d, ts) = st.project(q);
            if d > MATCH_M { continue; }
            if !st.feats.iter().any(|f| f.2 == feat && s >= f.0 - FEAT_TOL_M && s <= f.1 + FEAT_TOL_M) { continue; }
            let Some(dp) = st.depth_at(s) else { continue };
            if let Some(t) = t { if absf(dot(t, ts)) < MATCH_COS { continue; } }
            if best.map(|b| (d, st.uid) < (b.0, b.1)).unwrap_or(true) { best = Some((d, st.uid, dp)); }
        }
        best.map(|b| b.2)
    }

    /// (687, tq240 S1) The dig weight (SqStroke::dig_w) of the ground at q for a road running along t: the most of the
    /// strokes within MATCH_M of q running that way (within 45 degrees; not the roads crossing there), in stroke order;
    /// 0: none. Not by map feature: the ground just past a deck's end may be the next stroke's. (689: no caller since
    /// roadsys_end_digs went; kept, tested, for S2's level-aware end dig, APPROACH-GROUND-DESIGN.md section 9)
    pub fn dig_at(&self, q: P2, t: Option<P2>) -> f64 {
        let mut best = 0.0f64;
        for k in self.near(q, MATCH_M) {
            let st = &self.strokes[k];
            if st.s.len() < 2 { continue; }
            let (s, d, ts) = st.project(q);
            if d > MATCH_M { continue; }
            if let Some(t) = t { if absf(dot(t, ts)) < MATCH_COS { continue; } }
            let w = st.dig_w(s);
            if w > best { best = w; }
        }
        best
    }

    /// (SQ 8) How far (0..1) the ground at q is raised to the profile of a road running along t there (SqStroke::fill):
    /// the most of the strokes within MATCH_M of q running that way; 0: none.
    pub fn fill_at(&self, q: P2, t: Option<P2>) -> f64 {
        let mut best = 0.0f64;
        for k in self.near(q, MATCH_M) {
            let st = &self.strokes[k];
            if st.s.len() < 2 || st.fill.is_empty() { continue; }
            let (s, d, ts) = st.project(q);
            if d > MATCH_M { continue; }
            if let Some(t) = t { if absf(dot(t, ts)) < MATCH_COS { continue; } }
            let w = st.fill_w(s);
            if w > best { best = w; }
        }
        best
    }

    /// (M3) The floors it holds over other roads inside a box: (point, its map feature) of every station where a stroke
    /// of it is the upper road of a crossing, in stroke order.
    pub fn floor_points(&self, b: [f64; 4]) -> Vec<(P2, String)> {
        let mut out = Vec::new();
        for st in &self.strokes {
            if st.s.len() < 2 { continue; }
            let (s0, s1) = (st.s[0], st.s[st.s.len() - 1]);
            for &x in &st.floors {
                if x < s0 || x > s1 { continue; }
                let n = st.s.len();
                let k = st.s.partition_point(|&v| v <= x).saturating_sub(1).min(n - 2);
                let l = st.s[k + 1] - st.s[k];
                let u = if l > 0.0 { clampf((x - st.s[k]) / l, 0.0, 1.0) } else { 0.0 };
                let p = lerp(st.pts[k], st.pts[k + 1], u);
                if p[0] < b[0] || p[0] > b[2] || p[1] < b[1] || p[1] > b[3] { continue; }
                if let Some(f) = st.feature_at(x) { out.push((p, f.to_string())); }
            }
        }
        out
    }

    /// The floors of floor_points with, for each, where the ground roads crossed there lie: (point, its map feature,
    /// [(point on the road under, its height in the solve)]): the crossing and the road's points a deck's half width to
    /// either side of it. No points where a structure or a tunnel is among the roads crossed, or none is at hand: what
    /// lies under the deck there is not the ground. None either where the deck stands at its measured height: it was never
    /// lifted over the road, and a road solved on the embankment beside it is no road dug out (GitHub #1782).
    pub fn floor_grounds(&self, b: [f64; 4]) -> Vec<(P2, String, Vec<(P2, f64)>)> {
        let up_at = |p: P2, f: &str| self.near(p, 1.0).into_iter().find(|&k| {
            let (s, d, _t) = self.strokes[k].project(p);
            d <= 1e-6 && self.strokes[k].feature_at(s) == Some(f)
        });
        self.floor_points(b).into_iter().map(|(p, f)| {
            let mut lows = Vec::new();
            let Some(up) = up_at(p, &f) else { return (p, f, lows) };
            let u = &self.strokes[up];
            let su = u.project(p).0;
            if u.held.iter().any(|&x| absf(x - su) <= 0.5) { return (p, f, lows); }
            let zu = u.at(su);
            let hu = u.half.iter().fold(0.0f64, |m, &h| m.max(h));
            for k in self.near(p, FLOOR_LOW_M) {
                let lo = &self.strokes[k];
                if k == up || lo.s.len() < 2 { continue; }
                let (s, d, _t) = lo.project(p);
                if d > lo.half.iter().fold(1.0f64, |m, &h| m.max(h)).min(FLOOR_LOW_M) || lo.at(s) > zu - FLOOR_UNDER_M { continue; }
                if lo.sup.iter().any(|x| s + hu >= x.0 && s - hu <= x.1) { return (p, f, Vec::new()); }
                let (s0, s1) = (lo.s[0], lo.s[lo.s.len() - 1]);
                for x in [s - hu, s, s + hu] {
                    if x < s0 || x > s1 { continue; }
                    let j = lo.s.partition_point(|&v| v <= x).saturating_sub(1).min(lo.s.len() - 2);
                    let l = lo.s[j + 1] - lo.s[j];
                    let w = if l > 0.0 { clampf((x - lo.s[j]) / l, 0.0, 1.0) } else { 0.0 };
                    lows.push((lerp(lo.pts[j], lo.pts[j + 1], w), lo.at(x)));
                }
            }
            (p, f, lows)
        }).collect()
    }

    // ------------------------------------------------------------------------------- (de)serialisation, own format

    pub fn to_bytes(&self) -> Vec<u8> {
        let mut b: Vec<u8> = Vec::new();
        let u = |b: &mut Vec<u8>, v: u64| b.extend_from_slice(&v.to_le_bytes());
        let f = |b: &mut Vec<u8>, v: f64| b.extend_from_slice(&v.to_bits().to_le_bytes());
        b.extend_from_slice(b"RSSQ");
        u(&mut b, SQ_FORMAT);
        u(&mut b, self.sq.0 as u64);
        u(&mut b, self.sq.1 as u64);
        u(&mut b, self.key);
        u(&mut b, self.json.len() as u64);
        b.extend_from_slice(self.json.as_bytes());
        u(&mut b, self.strokes.len() as u64);
        for st in &self.strokes {
            u(&mut b, st.uid);
            u(&mut b, st.s.len() as u64);
            for i in 0..st.s.len() { f(&mut b, st.s[i]); f(&mut b, st.pts[i][0]); f(&mut b, st.pts[i][1]); f(&mut b, st.z[i]); f(&mut b, st.half[i]); }
            u(&mut b, st.feats.len() as u64);
            for (a, c, n) in &st.feats { f(&mut b, *a); f(&mut b, *c); u(&mut b, n.len() as u64); b.extend_from_slice(n.as_bytes()); }
            u(&mut b, st.sup.len() as u64);
            for (a, c, k, dp) in &st.sup { f(&mut b, *a); f(&mut b, *c); u(&mut b, *k as u64); f(&mut b, *dp); }
            u(&mut b, st.secs.len() as u64);
            for (a, c, f0, f1, fl) in &st.secs { f(&mut b, *a); f(&mut b, *c); u(&mut b, *f0 as u64 | ((*f1 as u64) << 1)); f(&mut b, *fl); }
            u(&mut b, st.anchors.len() as u64);
            for a in &st.anchors { f(&mut b, *a); }
            u(&mut b, st.hand.len() as u64);
            for a in &st.hand { f(&mut b, *a); }
            u(&mut b, st.keep.len() as u64);
            for a in &st.keep { f(&mut b, *a); }
            u(&mut b, st.lows.len() as u64);
            for a in &st.lows { f(&mut b, *a); }
            u(&mut b, st.mlows.len() as u64);
            for a in &st.mlows { f(&mut b, *a); }
            put_cases(&mut b, &st.kcases);
            u(&mut b, st.tq.len() as u64);
            for q in &st.tq { put_end(&mut b, &q[0]); put_end(&mut b, &q[1]); }
            u(&mut b, st.tpts.len() as u64);
            for e in &st.tpts { for q in e { f(&mut b, q[0]); f(&mut b, q[1]); } }
            f(&mut b, st.hand_m);
            u(&mut b, st.fill.len() as u64);
            for a in &st.fill { f(&mut b, *a); }
            u(&mut b, st.floors.len() as u64);
            for a in &st.floors { f(&mut b, *a); }
            u(&mut b, st.held.len() as u64);
            for a in &st.held { f(&mut b, *a); }
        }
        // (T1) the tunnel record, only for a square solved with it: the bytes of every other square as before
        if self.tunnels {
            b.extend_from_slice(b"TUN1");
            for (k, st) in self.strokes.iter().enumerate() {
                if st.tun.is_empty() { continue; }
                u(&mut b, k as u64);
                u(&mut b, st.tun.len() as u64);
                for r in &st.tun {
                    f(&mut b, r.s0); f(&mut b, r.s1);
                    u(&mut b, r.kind as u64 | (r.mouth0 as u64) << 8 | (r.mouth1 as u64) << 9
                              | (r.own0.hi as u64) << 10 | (r.own0.inner as u64) << 11 | (r.own1.hi as u64) << 12 | (r.own1.inner as u64) << 13);
                    f(&mut b, r.cmin); f(&mut b, r.hole0); f(&mut b, r.hole1);
                    u(&mut b, r.own0.range as u64); u(&mut b, r.own1.range as u64);
                }
            }
            u(&mut b, u64::MAX);
        }
        let h = fnv(&b);
        u(&mut b, h);
        b
    }

    pub fn from_bytes(data: &[u8]) -> Result<Square, String> {
        if data.len() < 12 || &data[..4] != b"RSSQ" { return Err("not a roadsys square".into()); }
        let body = &data[..data.len() - 8];
        let tail = u64::from_le_bytes(data[data.len() - 8..].try_into().unwrap());
        if fnv(body) != tail { return Err("roadsys square: checksum".into()); }
        let mut pos = 4usize;
        let mut u = || -> Result<u64, String> {
            if pos + 8 > body.len() { return Err("roadsys square: short".into()); }
            let v = u64::from_le_bytes(body[pos..pos + 8].try_into().unwrap());
            pos += 8;
            Ok(v)
        };
        // (two readers over one cursor: a closure for u64s, the string reads through it too)
        let fmt = u()?;
        if fmt != SQ_FORMAT { return Err(format!("roadsys square: format {}", fmt)); }
        let sq = (u()? as i64, u()? as i64);
        let key = u()?;
        let mut sqr = Square { sq, key, ..Default::default() };
        let take = |pos: &mut usize, n: usize| -> Result<Vec<u8>, String> {
            if *pos + n > body.len() { return Err("roadsys square: short".into()); }
            let v = body[*pos..*pos + n].to_vec();
            *pos += n;
            Ok(v)
        };
        drop(u);
        let rd = |pos: &mut usize| -> Result<u64, String> {
            if *pos + 8 > body.len() { return Err("roadsys square: short".into()); }
            let v = u64::from_le_bytes(body[*pos..*pos + 8].try_into().unwrap());
            *pos += 8;
            Ok(v)
        };
        let fl = |pos: &mut usize| -> Result<f64, String> { Ok(f64::from_bits(rd(pos)?)) };
        let jn = rd(&mut pos)? as usize;
        sqr.json = String::from_utf8(take(&mut pos, jn)?).map_err(|e| e.to_string())?;
        let ns = rd(&mut pos)? as usize;
        if ns > 10_000_000 { return Err("roadsys square: size".into()); }
        for _ in 0..ns {
            let mut st = SqStroke { uid: rd(&mut pos)?, ..Default::default() };
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.s.push(fl(&mut pos)?); st.pts.push([fl(&mut pos)?, fl(&mut pos)?]); st.z.push(fl(&mut pos)?); st.half.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            for _ in 0..n { let (a, c) = (fl(&mut pos)?, fl(&mut pos)?); let l = rd(&mut pos)? as usize; let s = String::from_utf8(take(&mut pos, l)?).map_err(|e| e.to_string())?; st.feats.push((a, c, s)); }
            let n = rd(&mut pos)? as usize;
            for _ in 0..n { let (a, c) = (fl(&mut pos)?, fl(&mut pos)?); let k = rd(&mut pos)? as u8; st.sup.push((a, c, k, fl(&mut pos)?)); }
            let n = rd(&mut pos)? as usize;
            for _ in 0..n { let (a, c) = (fl(&mut pos)?, fl(&mut pos)?); let b = rd(&mut pos)?; st.secs.push((a, c, b & 1 != 0, b & 2 != 0, fl(&mut pos)?)); }
            let n = rd(&mut pos)? as usize;
            for _ in 0..n { st.anchors.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.hand.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.keep.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.lows.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.mlows.push(fl(&mut pos)?); }
            { let mut r = Rd { b: body, pos }; st.kcases = r.cases()?; let n = r.n(48)?; for _ in 0..n { st.tq.push([r.end()?, r.end()?]); } pos = r.pos; }
            // (695: the ranges' exact end points, one pair per question pair or none)
            let n = rd(&mut pos)? as usize;
            // (r259-roadfix #3: tpts and tq come together, one pair per range, and a range's two slots hold its ONE
            // question (the producer's tend for both ends); a square otherwise would fall back to the chord's owner)
            if n != st.tq.len() { return Err("roadsys square: tunnel end points".into()); }
            let same = |a: &TunEnd, b: &TunEnd| a.feat == b.feat && a.p[0].to_bits() == b.p[0].to_bits() && a.p[1].to_bits() == b.p[1].to_bits();
            if st.tq.iter().any(|q| !same(&q[0], &q[1])) { return Err("roadsys square: tunnel range questions".into()); }
            for _ in 0..n { st.tpts.push([[fl(&mut pos)?, fl(&mut pos)?], [fl(&mut pos)?, fl(&mut pos)?]]); }
            st.hand_m = fl(&mut pos)?;
            let n = rd(&mut pos)? as usize;
            if n != 0 && n != st.s.len() { return Err("roadsys square: fill".into()); }
            for _ in 0..n { st.fill.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.floors.push(fl(&mut pos)?); }
            let n = rd(&mut pos)? as usize;
            if n > st.floors.len() { return Err("roadsys square: held".into()); }
            for _ in 0..n { st.held.push(fl(&mut pos)?); }
            sqr.strokes.push(st);
        }
        if pos + 4 <= body.len() && &body[pos..pos + 4] == b"TUN1" {
            pos += 4;
            sqr.tunnels = true;
            loop {
                let k = rd(&mut pos)?;
                if k == u64::MAX { break; }
                let k = k as usize;
                if k >= sqr.strokes.len() { return Err("roadsys square: tunnel record stroke".into()); }
                let n = rd(&mut pos)? as usize;
                if n > 1_000_000 { return Err("roadsys square: size".into()); }
                for _ in 0..n {
                    let (s0, s1) = (fl(&mut pos)?, fl(&mut pos)?);
                    let fb = rd(&mut pos)?;
                    let (cmin, hole0, hole1) = (fl(&mut pos)?, fl(&mut pos)?, fl(&mut pos)?);
                    let (r0, r1) = (rd(&mut pos)?, rd(&mut pos)?);
                    // (695: every run end's owner is a range of this stroke with its questions; no bit unread)
                    let nq = sqr.strokes[k].tq.len() as u64;
                    if fb >> 14 != 0 || r0 >= nq || r1 >= nq { return Err("roadsys square: tunnel run owner".into()); }
                    let own = |r: u64, sh: u32| crate::tunnel::End { range: r as usize, hi: fb >> sh & 1 != 0, inner: fb >> (sh + 1) & 1 != 0 };
                    sqr.strokes[k].tun.push(crate::tunnel::Run { s0, s1, kind: (fb & 0xff) as u8, mouth0: fb & 0x100 != 0, mouth1: fb & 0x200 != 0, cmin, hole0, hole1, own0: own(r0, 10), own1: own(r1, 12) });
                }
            }
        }
        if pos != body.len() { return Err("roadsys square: trailing bytes".into()); }
        sqr.index();
        Ok(sqr)
    }
}

/// The strokes a square's profiles need: those with a structure, a tunnel, a floor or a deck-level end, the strokes
/// meeting them at a node (secondary sections), and, three times over, the snap trunks and snapped branches of all
/// of them (noses and joints) and the lower roads of their floors.
pub fn need(net: &Net) -> Vec<bool> {
    let ns = net.strokes.len();
    let mut nd = vec![false; ns];
    for (si, st) in net.strokes.iter().enumerate() { if st.sup.iter().any(|u| u.kind != SUP_GROUND) { nd[si] = true; } }
    for c in &net.crossings { nd[c.a] = true; nd[c.b] = true; }
    let mut ends: Vec<Vec<usize>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() { ends[st.n0].push(si); ends[st.n1].push(si); }
    for _round in 0..3 {
        let mut add = nd.clone();
        for si in 0..ns {
            if !nd[si] { continue; }
            let st = &net.strokes[si];
            for n in [st.n0, st.n1] { for &o in &ends[n] { add[o] = true; } }
            for sn in [st.snap0, st.snap1].into_iter().flatten() { add[sn.trunk] = true; }
        }
        for si in 0..ns {
            let st = &net.strokes[si];
            for sn in [st.snap0, st.snap1].into_iter().flatten() { if nd[sn.trunk] { add[si] = true; } }
        }
        if add == nd { break; }
        nd = add;
    }
    nd
}

/// (T1) The tunnel record of stroke si (tunnel.rs) from its profile and ground, the side ground read for the knots
/// round its tunnels (one g_of call, the knots' order: replayed as asked).
fn tunnel_record(net: &Net, si: usize, pr: &prof::Profiles, arms: &[Vec<(usize, bool)>], g_of: &dyn Fn(&[P2]) -> Vec<f64>)
                 -> Vec<crate::tunnel::Run> {
    use crate::tunnel::{stroke_record, StrokeIn, SIDE_OFFS};
    const SIDE_NEAR_M: f64 = 40.0;      // m round a mapped range the side ground is read (as 629-694: rule P's 30 m + 10)
    let st = &net.strokes[si];
    let (z, g, h) = (&pr.z[si], &pr.g[si], pr.h[si]);
    let m = z.len();
    if m < 2 || g.len() != m { return Vec::new(); }
    let len = st.len();
    let s: Vec<f64> = (0..m).map(|i| (i as f64 * h).min(len)).collect();
    let ranges: Vec<(f64, f64)> = st.sup.iter().filter(|u| u.kind == SUP_TUNNEL).map(|u| (u.s0, u.s1)).collect();
    let near = |x: f64| ranges.iter().any(|&(a, b)| x >= a - SIDE_NEAR_M && x <= b + SIDE_NEAR_M);
    let mut pts: Vec<P2> = Vec::new();
    let mut at: Vec<usize> = Vec::new();
    let mut offs = Vec::new();
    for (i, &x) in s.iter().enumerate() {
        if !near(x) { continue; }
        let (p, t) = st.line.at(x);
        st.offsets(x, &mut offs);
        let half = if offs.is_empty() { 3.5 } else { offs[0].max(-offs[offs.len() - 1]) };
        let nrm = [-t[1], t[0]];
        for side in [1.0f64, -1.0] { for o in SIDE_OFFS { let d = side * (half + o); pts.push([p[0] + nrm[0] * d, p[1] + nrm[1] * d]); } }
        at.push(i);
    }
    let gz = if pts.is_empty() { Vec::new() } else { g_of(&pts) };
    let mut side_l = vec![[f64::NAN; 3]; m];
    let mut side_r = vec![[f64::NAN; 3]; m];
    for (k, &i) in at.iter().enumerate() {
        if gz.len() < (k + 1) * 6 { break; }
        for j in 0..3 { side_l[i][j] = gz[k * 6 + j]; side_r[i][j] = gz[k * 6 + 3 + j]; }
    }
    // (636) the roads crossing over its tunnels on the ground (the floors net.rs holds): each one's footprint along this
    // stroke, its half width over the crossing's sine (at least HELD_SIN) + HELD_PAD_M either side
    let mut held: Vec<(f64, f64)> = Vec::new();
    for c in net.crossings.iter() {
        if c.along || c.stacked { continue; }
        let (lo, s_lo, s_up) = if c.upper == c.a { (c.b, c.sb, c.sa) } else { (c.a, c.sa, c.sb) };
        if lo != si || st.support_at(s_lo).kind != SUP_TUNNEL { continue; }
        let up = &net.strokes[c.upper];
        up.offsets(s_up, &mut offs);
        let half = if offs.is_empty() { 3.5 } else { offs[0].max(-offs[offs.len() - 1]) };
        let (t_lo, t_up) = (st.line.at(s_lo).1, up.line.at(s_up).1);
        let sin = absf(t_lo[0] * t_up[1] - t_lo[1] * t_up[0]).max(HELD_SIN);
        let r = half / sin + HELD_PAD_M;
        // (only where a lid fits under that road with its soil: thinner, the mesher's lowest lid stands over the ground
        // and the terrain is raised over it, the road on top with it (Milchbuck's south mouth, 5.7 m): the full tube's
        // cover as before)
        let k = ((s_lo / h).floor().max(0.0) as usize).min(m - 2);
        let u = clampf((s_lo - s[k]) / (s[k + 1] - s[k]).max(1e-9), 0.0, 1.0);
        let cov = (g[k] - z[k]) * (1.0 - u) + (g[k + 1] - z[k + 1]) * u;
        let low_h = if HELD_MAJOR.contains(&st.cls_s.as_str()) { HELD_MAJOR_LOW_M } else { net::TUNNEL_LID_MIN_M };
        if !(cov >= low_h) { continue; }
        held.push((s_lo - r, s_lo + r));
    }
    held.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
    let inp = StrokeIn { s: &s, z, g, side_l: &side_l, side_r: &side_r, ranges: &ranges, joined0: tunnel_goes_on(net, arms, si, true), joined1: tunnel_goes_on(net, arms, si, false), kmh: st.kmh, held: &held };
    stroke_record(&inp)
}

/// (tq255) The arms at each node: (stroke, start) for each stroke end there, the start before the end, by stroke. A
/// loop (n0 == n1) has two arms at its node, each read from its own end.
fn node_arms(net: &Net) -> Vec<Vec<(usize, bool)>> {
    let mut arms: Vec<Vec<(usize, bool)>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() { arms[st.n0].push((si, true)); arms[st.n1].push((si, false)); }
    arms
}

/// (tq255) The way out of its node along stroke o's start end (start) or its last end.
fn arm_out(net: &Net, o: usize, start: bool) -> P2 {
    let so = &net.strokes[o];
    if start { so.line.at(0.0).1 } else { let t = so.line.at(so.len()).1; [-t[0], -t[1]] }
}

/// (tq255) Station x of stroke o as a distance from its start end (start) or its last end.
fn arm_from(net: &Net, o: usize, start: bool, x: f64) -> f64 { if start { x } else { net.strokes[o].len() - x } }

/// (tq255) Traffic may enter the node from arm (o, start) / leave the node along it: a one-way stroke runs along its
/// stations (net.rs strokes: a one-way along its flow), so it leaves at its start and enters at its end.
fn arm_flows_in(net: &Net, o: usize, start: bool) -> bool { !net.strokes[o].oneway || !start }
fn arm_flows_out(net: &Net, o: usize, start: bool) -> bool { !net.strokes[o].oneway || start }

/// (tq255, Codex r238a #2) Stroke si's tunnel range at its start end (start) or its last end goes on in another arm's
/// tunnel there (a joint: no portal): an arm at that node whose own tunnel range reaches its end there (within the
/// record's 1 m, stroke_record's at_start / at_end) and whose way out of the node is within JOINT_COS of straight on
/// from si's. One check for the record (stroke_record's joined0 / joined1) and the mapped fallback (keep_ends).
/// 689 took any arm whose tunnel range came within SUP_TOL_M of its end, at any angle: a side road's tunnel starting
/// 2 m up its arm hid the straight tunnel's portal.
fn tunnel_goes_on(net: &Net, arms: &[Vec<(usize, bool)>], si: usize, start: bool) -> bool {
    let st = &net.strokes[si];
    let node = if start { st.n0 } else { st.n1 };
    let me = arm_out(net, si, start);
    arms[node].iter().any(|&(o, os)| (o, os) != (si, start) && {
        let so = &net.strokes[o];
        let len = so.len();
        let reaches = so.sup.iter().any(|u| u.kind == SUP_TUNNEL && if os { u.s0 <= 1.0 } else { u.s1 >= len - 1.0 });
        reaches && dot(me, arm_out(net, o, os)) <= -JOINT_COS
    })
}

/// (689, Codex r240c; tq255, Codex r238a; 694, tq257, Codex r238b #1 #2 #3) Each kept stroke's keep cases (kcases:
/// every station whose ground may be kept at a tunnel's mouth, with its whole question) and keep (the stations kept
/// with nothing flagged legacy: SqStroke::keep_w), made once every kept stroke's record is (its built mouths).
/// A mouth is a portal end of a tunnel: the record's (runs' mouth ends: rule P's snapped portal, not the mapped end;
/// each the mouth of the nearest range's nearer end) where the stroke has a record, and the mapped range's end where
/// no other arm's tunnel goes on (tunnel_goes_on); which of the two is there is Mouths' business (fixed / built /
/// mapped by the end's legacy flag). A station is kept when
/// - it is a deck end with an active mouth of its own stroke within SUP_TOL_M (a deck straight into its own tunnel), or
/// - it is the end at a node of an arm resolve_joint keeps there: the deck end of a joint (an arm D whose deck ends
///   within SUP_TOL_M of the node and an arm T with an active mouth within SUP_TOL_M of it: two map ends, each with its
///   own tolerance: fort's joint is a deck end 2.14 m before the node and a portal 2.61 m past it), or the end of a
///   ground road that hands over to a joint's deck (a ramp joining the bridge at its portal, fort's).
/// This function only states the cases; the one rule is resolve_joint (and Mouths::active), read here with no flags
/// and by legacy_weights with Python's. Nothing else pairs.
/// 688 took any end within SUP_TOL_M of anywhere in a tunnel range, any tunnel arm at a node (a side road's), and the
/// mapped ends only (a portal rule P moves out was missed); 689 any deck and any tunnel arm at the node (a Y's second
/// deck, a road going on from a third arm's deck), and a loop's ends as its start; 692-693 see resolve_joint.
fn keep_ends(net: &Net, arms: &[Vec<(usize, bool)>], sis: &[usize], strokes: &mut [SqStroke], tunnels: bool) {
    let at: BTreeMap<usize, usize> = sis.iter().enumerate().map(|(k, &si)| (si, k)).collect();
    let ns = net.strokes.len();
    // (each stroke's tunnel ranges, in sup order)
    let ranges: Vec<Vec<(f64, f64)>> = net.strokes.iter().map(|st| st.sup.iter().filter(|u| u.kind == SUP_TUNNEL).map(|u| (u.s0, u.s1)).collect()).collect();
    let rec: Vec<bool> = (0..ns).map(|si| at.get(&si).map(|&k| !strokes[k].tun.is_empty()).unwrap_or(false)).collect();
    // (range r of stroke t at its lower (hi false) or upper end: its question)
    // (695, tq259, user decision 2026-12-02: ONE question per range, its lower end's, for both ends. Legacy is decided
    // per tunnel, not per end: no mix of flags inside a range can be asked or answered)
    let tend = |t: usize, r: usize, _hi: bool| -> TunEnd {
        let hi = false;
        let (a, b) = ranges[t][r];
        let so = &net.strokes[t];
        let mid = 0.5 * (a + b);
        let part = if hi { so.parts.iter().rev().find(|p| p.s0 < b - 1e-6 && p.s1 >= b - 1e-6) } else { so.parts.iter().find(|p| p.s1 > a + 1e-6 && p.s0 <= a + 1e-6) }
            .or_else(|| so.parts.iter().find(|p| mid >= p.s0 - 1e-6 && mid <= p.s1 + 1e-6));
        TunEnd { feat: part.map(|p| feature_of(&net.segs[net.edges[p.edge].seg].fid).to_string()).unwrap_or_default(), p: so.line.at(if hi { b } else { a }).0 }
    };
    // (the mapped ends that are mouths: (station, range, upper end))
    let mapped: Vec<Vec<(f64, usize, bool)>> = (0..ns).map(|si| {
        let len = net.strokes[si].len();
        let mut v = Vec::new();
        for (r, &(s0, s1)) in ranges[si].iter().enumerate() {
            if !(s0 <= 1.0 && tunnel_goes_on(net, arms, si, true)) { v.push((s0, r, false)); }
            if !(s1 >= len - 1.0 && tunnel_goes_on(net, arms, si, false)) { v.push((s1, r, true)); }
        }
        v
    }).collect();
    // (695, tq259, Codex r238c #1: the record's mouths, each with the tunnel end the record made it for (tunnel::End:
    // carried from stroke_record; ranges is tunnel_record's own list, one index space). 694 found the owner again as
    // the range nearest the built station: a portal rule P moved out took the next range's question)
    let built: Vec<Vec<(f64, usize, bool)>> = (0..ns).map(|si| {
        if !rec[si] { return Vec::new(); }
        strokes[at[&si]].tun.iter().flat_map(|r| r.mouths()).filter(|m| m.2.range < ranges[si].len()).map(|m| (m.0, m.2.range, m.2.hi)).collect()
    }).collect();
    // (stroke o's mouths at the stations `near` takes)
    let mouths_of = |o: usize, near: &dyn Fn(f64) -> bool| -> Mouths {
        let mut m = Mouths::default();
        if !rec[o] { m.fixed = mapped[o].iter().any(|e| near(e.0)); return m; }
        for &(x, r, hi) in &built[o] { if near(x) { m.built.push(tend(o, r, hi)); } }
        for &(x, r, hi) in &mapped[o] { if near(x) { m.mapped.push(tend(o, r, hi)); } }
        m
    };
    // (arm (o, start)'s deck end within SUP_TOL_M of its node: the nearest, ties the lower station)
    let deck_end = |o: usize, start: bool| -> Option<f64> {
        let mut best: Option<(f64, f64)> = None;
        for u in net.strokes[o].sup.iter().filter(|u| u.kind == SUP_STRUCT) {
            for x in [u.s0, u.s1] {
                let d = arm_from(net, o, start, x);
                if !(d >= -SUP_TOL_M && d <= SUP_TOL_M) { continue; }
                let c = (absf(d), x);
                if best.map(|b| c.0 < b.0 || (c.0 == b.0 && c.1 < b.1)).unwrap_or(true) { best = Some(c); }
            }
        }
        best.map(|b| b.1)
    };
    // (arm (o, start)'s deck reaches its node: hand's deck_there)
    let deck_reaches = |o: usize, start: bool| -> bool {
        let so = &net.strokes[o];
        let e = if start { 0.0 } else { so.len() };
        so.sup.iter().any(|u| u.kind == SUP_STRUCT && e >= u.s0 - SUP_TOL_M && e <= u.s1 + SUP_TOL_M)
    };
    let mut cases: Vec<Vec<KeepCase>> = vec![Vec::new(); sis.len()];
    // (the nodes with a deck end and a mouth: one case per kept stroke's arm there)
    for a in arms.iter() {
        if a.len() < 2 || a.len() > KEEP_ARMS_MAX { continue; }
        let decks: Vec<Option<f64>> = a.iter().map(|&(o, os)| deck_end(o, os)).collect();
        if decks.iter().all(|d| d.is_none()) { continue; }
        let karms: Vec<KArm> = a.iter().enumerate().map(|(i, &(o, os))| KArm {
            id: (net.strokes[o].uid, os), out: arm_out(net, o, os), fin: arm_flows_in(net, o, os), fout: arm_flows_out(net, o, os),
            deck: decks[i].is_some(), reach: deck_reaches(o, os),
            mouths: mouths_of(o, &|x| { let d = arm_from(net, o, os, x); d >= -SUP_TOL_M && d <= SUP_TOL_M }),
        }).collect();
        if !karms.iter().any(|k| k.mouths.any()) { continue; }
        for (i, &(o, os)) in a.iter().enumerate() {
            let Some(&k) = at.get(&o) else { continue };
            let x = decks[i].unwrap_or(if os { 0.0 } else { net.strokes[o].len() });
            cases[k].push(KeepCase { x, own: Mouths::default(), me: i, arms: karms.clone() });
        }
    }
    // (each kept stroke's deck ends at its own mouths)
    for (k, &si) in sis.iter().enumerate() {
        for u in net.strokes[si].sup.iter().filter(|u| u.kind == SUP_STRUCT) {
            for x in [u.s0, u.s1] {
                let own = mouths_of(si, &|m| absf(x - m) <= SUP_TOL_M);
                if own.any() { cases[k].push(KeepCase { x, own, me: 0, arms: Vec::new() }); }
            }
        }
    }
    for (k, &si) in sis.iter().enumerate() {
        let mut cs = std::mem::take(&mut cases[k]);
        cs.sort_by(|p, q| p.x.total_cmp(&q.x));
        let mut kk: Vec<f64> = cs.iter().filter(|c| c.active(&|_| false)).map(|c| c.x).collect();
        kk.dedup_by(|a, b| absf(*a - *b) < 1e-9);
        strokes[k].keep = kk;
        strokes[k].kcases = cs;
        if tunnels {
            strokes[k].tq = (0..ranges[si].len()).map(|r| [tend(si, r, false), tend(si, r, true)]).collect();
            let so = &net.strokes[si];
            strokes[k].tpts = ranges[si].iter().map(|&(a, b)| [so.line.at(a).0, so.line.at(b).0]).collect();
        }
    }
}

/// (SQ 9) Whether the ground past the structure's end at station e of stroke si (dir: the way out) is the smeared slope of
/// the embankment its road is on (FILL_SLOPE_M): how far off the ground is back at the road. Read up to the next structure.
fn on_slope(st: &net::Stroke, pr: &prof::Profiles, si: usize, e: f64, dir: f64) -> Option<f64> {
    let (h, n) = (pr.h[si], pr.z[si].len().min(pr.g[si].len()));
    let mut i = if dir > 0.0 { (e / h).floor() as i64 + 1 } else { (e / h).ceil() as i64 - 1 };
    let mut first = true;
    while i >= 0 && (i as usize) < n && absf(i as f64 * h - e) <= FILL_BACK_M {
        if st.support_at((i as f64 * h).min(st.len())).kind != SUP_GROUND { return None; }
        let over = pr.z[si][i as usize] - pr.g[si][i as usize];
        if !over.is_finite() || (first && over < FILL_SLOPE_M) { return None; }
        if over <= FILL_NEAR_DZ_M { return Some(absf(i as f64 * h - e)); }
        first = false;
        i += dir as i64;
    }
    None
}

/// (SQ 14) The share of the climb its approach takes where the structure u of stroke si is a fast road's deck without any
/// measurement, its end at station e lifted off the ground (FILL_LIFT_M) over a road
/// that the elevation has lying lower (FILL_LIFT_SEEN_M); 0 else.
fn lifted(st: &net::Stroke, pr: &prof::Profiles, si: usize, u: &net::Sup, e: f64) -> f64 {
    let (h, n) = (pr.h[si], pr.g[si].len());
    if n == 0 || !(st.kmh >= FILL_LIFT_KMH) { return 0.0; }
    let i = ((e / h + 0.5).floor() as usize).min(n - 1);
    if !(pr.at(si, e) - pr.g[si][i] >= FILL_LIFT_M) { return 0.0; }
    let (mut low, mut land) = (f64::INFINITY, f64::NEG_INFINITY);
    for (k, &g) in pr.g[si].iter().enumerate() {
        let s = k as f64 * h;
        if s >= u.s0 && s <= u.s1 {
            if pr.ob[si].get(k).is_some_and(|o| o.is_finite()) { return 0.0; }
            low = low.min(g);
        } else if s >= u.s0 - FILL_LIFT_BESIDE_M && s <= u.s1 + FILL_LIFT_BESIDE_M {
            land = land.max(g);
        }
    }
    if !(low.is_finite() && land.is_finite()) { return 0.0; }
    FILL_LIFT_SHARE * smooth((land - low - FILL_LIFT_SEEN_M[0]) / (FILL_LIFT_SEEN_M[1] - FILL_LIFT_SEEN_M[0]))
}

/// (SQ 15) Whether another road's bridge passes less than FILL_LIFT_OVER_M over stroke si round its structure's end at
/// station e (dir: the way out), where a lifted deck's approach is raised.
fn under_bridge(net: &net::Net, pr: &prof::Profiles, si: usize, e: f64, dir: f64) -> bool {
    let (st, mut offs) = (&net.strokes[si], Vec::new());
    let mut half = |st: &net::Stroke, s: f64| { st.offsets(s, &mut offs); offs.iter().fold(0.0f64, |m, &o| m.max(absf(o))) };
    let mut on = Vec::new();
    let mut d = -FILL_OB_M;
    while d <= 2.0 * FILL_NEAR_M {
        let s = e + dir * d;
        if s >= 0.0 && s <= st.len() { on.push((st.line.at(s).0, pr.at(si, s), half(st, s))); }
        d += pr.h[si];
    }
    net.strokes.iter().enumerate().any(|(o, ot)| {
        if o == si || pr.z[o].is_empty() || !ot.sup.iter().any(|u| u.kind == SUP_STRUCT) { return false; }
        on.iter().any(|&(p, z, w)| {
            let (s, off) = ot.line.project(p, 0.0, ot.len());
            let over = pr.at(o, s) - z;
            over > FILL_LIFT_OVER_M / 3.0 && over < FILL_LIFT_OVER_M && ot.support_at(s).kind == SUP_STRUCT && absf(off) <= w + half(ot, s)
        })
    })
}

/// (SQ 11) Whether the structure's end at station e of a stroke (dir: the way out) lies just before the top of a wall:
/// the ground WALL_M or more under the road at the end, back at it within WALL_REACH_M. z: the road's height at the end.
fn before_wall(st: &net::Stroke, g_of: &dyn Fn(&[P2]) -> Vec<f64>, z: f64, e: f64, dir: f64) -> bool {
    let far = e + dir * WALL_REACH_M;
    if far < 0.0 || far > st.len() || st.support_at(far).kind != SUP_GROUND { return false; }
    let g = g_of(&[st.line.at(e).0, st.line.at(far).0]);
    z - g[0] >= WALL_M && absf(z - g[1]) <= FILL_NEAR_DZ_M
}

/// (710) A road raised right past a structure's end (by another structure's end near it, or a bridge newer than its survey)
/// is raised as much at that end: the deck's last station takes the share of the first one past it. Read as 0 the ground
/// went back down over those metres and the deck, brought onto it (roadsys.py _filled_ends), ended 3.3 m under its own
/// raised approach (a ramp in Vienna, 48.1935, 16.4141). An end already raised keeps its share, and one before a wall
/// (wall(e, dir): before_wall) its ground. h: m between stations, w[0] is station k0's.
fn fill_to_decks(st: &net::Stroke, h: f64, k0: usize, w: &mut [f64], wall: &dyn Fn(f64, f64) -> bool) {
    let was = w.to_vec();
    let sup = |k: usize| st.support_at(((k0 + k) as f64 * h).min(st.len()));
    for k in 1..was.len() {
        for (deck, past, out) in [(k - 1, k, 1.0), (k, k - 1, -1.0)] {
            if was[deck] >= was[past] || sup(past).kind != SUP_GROUND { continue; }
            let u = sup(deck);
            if u.kind != SUP_STRUCT || wall(if out > 0.0 { u.s1 } else { u.s0 }, out) { continue; }
            w[deck] = w[deck].max(was[past]);
        }
    }
}

/// (695) The key h with every stroke's floors (stations, in order) hashed in; h itself where no stroke has any.
fn floors_key(mut h: u64, strokes: &[SqStroke]) -> u64 {
    for st in strokes { if !st.floors.is_empty() { h = net::uid_of("floors", &[h, st.uid]); for &x in &st.floors { h = net::uid_of("fl", &[h, x.to_bits()]); } for &x in &st.held { h = net::uid_of("hd", &[h, x.to_bits()]); } } }
    h
}

/// A square solved from its window's segments (the caller reads the map cells covering window(sq)); g_of: ground
/// heights at points (once, prof::knot_points' order).
pub fn solve(place: &Place, sq: (i64, i64), g_of: &dyn Fn(&[P2]) -> Vec<f64>, opts: Opts) -> Square {
    solve_obs(place, sq, g_of, None, opts)
}

/// solve() with measured deck heights (prof::solve_obs).
pub fn solve_obs(place: &Place, sq: (i64, i64), g_of: &dyn Fn(&[P2]) -> Vec<f64>,
                 obs_of: Option<&dyn Fn(&[prof::ObsRun]) -> Vec<Vec<f64>>>, opts: Opts) -> Square {
    let t0 = crate::cpu_now();
    let order: Vec<usize> = (0..place.segs.len()).collect();
    let mut net = net::build_opts(place, &order, opts);
    let lay = part::layout(&mut net);
    let t1 = crate::cpu_now();
    let nd = need(&net);
    let win = window(sq);
    net::ground_order(&mut net, g_of);
    let pr = prof::solve_obs(&net, g_of, obs_of, Some(&nd), Some(win));
    let t2 = crate::cpu_now();
    let keep = grow(bounds(sq), KEEP_M);
    let inside = |p: P2, b: [f64; 4]| p[0] >= b[0] && p[0] <= b[2] && p[1] >= b[1] && p[1] <= b[3];
    let mut ends: Vec<Vec<usize>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() { ends[st.n0].push(si); ends[st.n1].push(si); }
    let arms = node_arms(&net);
    // (a section's end at a node is held with it, not free, only when every other arm there is in its component)
    let in_comp_at = |node: usize, me: usize, cid: usize| -> bool {
        let others: Vec<usize> = ends[node].iter().copied().filter(|&o| o != me).collect();
        !others.is_empty() && others.iter().all(|&o| pr.sections[o].iter().any(|&(a, b, c)| {
            let len = net.strokes[o].len();
            c == cid && ((net.strokes[o].n0 == node && a <= 0.5) || (net.strokes[o].n1 == node && b >= len - 0.5))
        }))
    };
    if let Ok(v) = std::env::var("ROADSYS_DEBUG_NEAR") {
        let f: Vec<f64> = v.split(',').filter_map(|x| x.parse().ok()).collect();
        if f.len() == 3 {
            for si in 0..net.strokes.len() {
                if !nd[si] || pr.z[si].is_empty() { continue; }
                let st = &net.strokes[si];
                for i in 0..pr.z[si].len() {
                    let s = (i as f64 * pr.h[si]).min(st.len());
                    let p = st.line.at(s).0;
                    if norm(sub(p, [f[0], f[1]])) > f[2] && std::env::var("ROADSYS_DEBUG_UID").map(|u| u != format!("{:x}", st.uid) || i % 10 != 0).unwrap_or(true) { continue; }
                    eprintln!("near stroke {} uid {:x} cls {} kmh {} s {:.0} sup {} lvl {} g {:.2} ob {:.2} a {:.2} z {:.2} sec {:?}", si, st.uid, st.cls, st.kmh, s, st.support_at(s).kind, st.support_at(s).level,
                              pr.g[si][i], pr.ob[si].get(i).copied().unwrap_or(f64::NAN), pr.tier_a[si][i], pr.z[si][i], pr.sections[si].iter().find(|x| s >= x.0 && s <= x.1));
                    if std::env::var("ROADSYS_DEBUG_SNAP").is_ok() { eprintln!("   n0 {} n1 {} len {:.0} snap0 {:?} snap1 {:?} cut {:.1} {:.1}", st.n0, st.n1, st.len(), st.snap0.map(|x| (x.trunk, x.s, x.joint)), st.snap1.map(|x| (x.trunk, x.s, x.joint)), st.cut0, st.cut1); }
                }
            }
        }
    }
    if let Ok(v) = std::env::var("ROADSYS_DEBUG_NODE") {
        let nn: usize = v.parse().unwrap_or(usize::MAX);
        for (si, st) in net.strokes.iter().enumerate() {
            if st.n0 != nn && st.n1 != nn { continue; }
            let zz = if pr.z[si].is_empty() { (f64::NAN, f64::NAN) } else { (pr.z[si][0], pr.z[si][pr.z[si].len() - 1]) };
            let ta = if pr.tier_a[si].is_empty() { (f64::NAN, f64::NAN) } else { (pr.tier_a[si][0], pr.tier_a[si][pr.tier_a[si].len() - 1]) };
            eprintln!("node {} stroke {} uid {:x} cls {} len {:.0} n0 {} n1 {} need {} sup {:?} z {:?} a {:?} secs {:?} snaps {:?} {:?} p0 {:?} p1 {:?}", nn, si, st.uid, st.cls, st.len(), st.n0, st.n1, nd[si],
                      st.sup.iter().map(|u| (u.s0 as i64, u.s1 as i64, u.kind, u.level)).collect::<Vec<_>>(), zz, ta, pr.sections[si], st.snap0.map(|x| (x.trunk, x.s as i64)), st.snap1.map(|x| (x.trunk, x.s as i64)), st.line.at(0.0).0, st.line.at(st.len()).0);
        }
    }
    let mut out = Square { sq, ..Default::default() };
    // (SQ 8) the structure ends whose approaches are raised to the profile: a bridge newer than its survey's,
    // and (near_ends) an end measured near it and solved at its measurement (the deck is the better known of the two: a hole
    // in the elevation beside an abutment brought Chicago's Kennedy ramps' decks 3 m down onto the lanes under them,
    // GitHub #1785)
    let fill_ends: Vec<P2> = pr.stale.iter().flat_map(|&(si, a, b)| [net.strokes[si].line.at(a).0, net.strokes[si].line.at(b).0]).collect();
    let mut near_ends: Vec<(P2, f64, f64, f64, usize)> = Vec::new();     // (an end, its height, how far it reaches, its share, its stroke)
    let mut fill_own: BTreeMap<usize, Vec<(f64, f64, f64)>> = BTreeMap::new();     // (from, to, share)
    for &(si, a, b) in &pr.stale { fill_own.entry(si).or_default().push((a, b, 1.0)); }
    for (si, st) in net.strokes.iter().enumerate() {
        if pr.z[si].is_empty() { continue; }
        for u in st.sup.iter().filter(|u| u.kind == SUP_STRUCT) {
            for (e, dir) in [(u.s0, 1.0), (u.s1, -1.0)] {
                if before_wall(st, g_of, pr.at(si, e), e, -dir) { continue; }
                let known = (0..pr.ob[si].len()).any(|i| {
                    let (s, o) = (i as f64 * pr.h[si], pr.ob[si][i]);
                    let d = (s - e) * dir;
                    d >= 0.0 && d <= FILL_OB_M && s >= u.s0 && s <= u.s1 && o.is_finite() && absf(o - pr.z[si][i]) <= FILL_OB_DZ_M
                });
                let (reach, part) = match (known, on_slope(st, &pr, si, e, -dir)) {
                    (true, _) => (FILL_NEAR_M, 1.0),
                    (false, Some(back)) => ((back + FILL_NEAR_FADE_M).max(FILL_NEAR_M), 1.0),
                    (false, None) => match lifted(st, &pr, si, u, e) {
                        x if x > 0.0 => (2.0 * FILL_NEAR_M, if under_bridge(&net, &pr, si, e, -dir) { x * FILL_LIFT_UNDER / FILL_LIFT_SHARE } else { x }),
                        _ => continue,
                    },
                };
                near_ends.push((st.line.at(e).0, pr.at(si, e), reach, part, si));
                let (a, b) = (e, e + dir * FILL_OB_M);
                fill_own.entry(si).or_default().push((a.min(b).max(u.s0), a.max(b).min(u.s1), part));
            }
        }
    }
    // (#1763) a ground road that joins a bridge between its ends (deck.rs zone_struct) comes up to it: its own junction is
    // as much the bridge's end to it as an abutment (a turnaround stood 1.3 m under the edge of the motorway it leaves)
    for (cl, arms) in lay.arms.iter().enumerate() {
        if arms.is_empty() || !crate::deck::zone_struct(&net, &lay, cl) { continue; }
        let at = |a: &part::ArmInfo| { let st = &net.strokes[a.stroke]; if a.start { st.cut0 } else { st.len() - st.cut1 } };
        let on = |a: &part::ArmInfo| net.strokes[a.stroke].support_at(at(a)).kind == SUP_STRUCT;
        let decks: Vec<f64> = arms.iter().filter(|&a| on(a) && !pr.z[a.stroke].is_empty()).map(|a| pr.at(a.stroke, at(a))).collect();
        if decks.is_empty() { continue; }
        let zd = decks.iter().sum::<f64>() / decks.len() as f64;
        for a in arms.iter().filter(|&a| !on(a)) { near_ends.push((net.strokes[a.stroke].line.at(at(a)).0, zd, FILL_NEAR_M, 1.0, a.stroke)); }
    }
    // (the same where the junction counts as the ground's and a bridge goes on through it on the next one (deck.rs
    // deck_goes_on): its deck stays up, so the roads on the ground that join there come up to it)
    for (cl, arms) in lay.arms.iter().enumerate() {
        if arms.is_empty() || crate::deck::zone_struct(&net, &lay, cl) { continue; }
        let end = |a: &part::ArmInfo| if a.start { 0.0 } else { net.strokes[a.stroke].len() };
        let node = |a: &part::ArmInfo| { let st = &net.strokes[a.stroke]; if a.start { st.n0 } else { st.n1 } };
        let on = |a: &part::ArmInfo| net.strokes[a.stroke].support_at(end(a)).kind == SUP_STRUCT;
        for a in arms.iter().filter(|&a| on(a) && !pr.z[a.stroke].is_empty()) {
            let way = scale(net.strokes[a.stroke].line.at(end(a)).1, if a.start { 1.0 } else { -1.0 });
            if !crate::deck::deck_goes_on(&net, &lay, cl, a.stroke, node(a), way, &|_, _| true) { continue; }
            let zd = pr.at(a.stroke, end(a));
            for b in arms.iter().filter(|&b| node(b) == node(a) && net.strokes[b.stroke].support_at(end(b)).kind == SUP_GROUND) {
                near_ends.push((net.strokes[b.stroke].line.at(end(b)).0, zd, FILL_NEAR_M, 1.0, b.stroke));
            }
        }
    }
    let fitted = crate::fitdepth::depths(&net, &pr, g_of, &|p| sq_of(p) == sq);
    let mut sis: Vec<usize> = Vec::new();       // (each kept stroke's index in net.strokes: keep_ends)
    let mut offs = Vec::new();
    for si in 0..net.strokes.len() {
        if !nd[si] || pr.z[si].is_empty() { continue; }
        let st = &net.strokes[si];
        let len = st.len();
        let h = pr.h[si];
        let m = pr.z[si].len();
        let ins: Vec<bool> = (0..m).map(|i| inside(st.line.at((i as f64 * h).min(len)).0, keep)).collect();
        let (Some(k0), Some(k1)) = (ins.iter().position(|&x| x), ins.iter().rposition(|&x| x)) else { continue };
        let (k0, k1) = (k0.saturating_sub(1), (k1 + 1).min(m - 1));
        let mut ss = SqStroke { uid: st.uid, ..Default::default() };
        for i in k0..=k1 {
            let s = (i as f64 * h).min(len);
            st.offsets(s, &mut offs);
            ss.s.push(s);
            ss.pts.push(st.line.at(s).0);
            ss.z.push(pr.z[si][i]);
            ss.half.push(if offs.is_empty() { 0.0 } else { offs[0].max(-offs[offs.len() - 1]) });
        }
        for p in &st.parts {
            let fid = &net.segs[net.edges[p.edge].seg].fid;
            ss.feats.push((p.s0, p.s1, feature_of(fid).to_string()));
        }
        for (u, &dp) in st.sup.iter().zip(&fitted[si]) { if u.kind != SUP_GROUND { ss.sup.push((u.s0, u.s1, u.kind, dp)); } }
        if !(fill_ends.is_empty() && near_ends.is_empty()) {
            let own = fill_own.get(&si).cloned().unwrap_or_default();
            let mut w: Vec<f64> = (k0..=k1).map(|i| {
                let s = (i as f64 * h).min(len);
                let up = smooth((pr.z[si][i] - pr.g[si][i] - FILL_FROM_M) / FILL_FULL_M);
                // (its own ends too: one the profile does not lift off the ground keeps its abutment's ground)
                let mine = own.iter().filter(|&&(a, b, _)| s >= a - SUP_TOL_M && s <= b + SUP_TOL_M).fold(0.0f64, |m, x| m.max(x.2));
                if mine > 0.0 { return up * mine; }
                if st.support_at(s).kind != SUP_GROUND { return 0.0; }
                let p = st.line.at(s).0;
                if up <= 0.0 { return 0.0; }
                let far = fill_ends.iter().fold(f64::INFINITY, |m, &e| m.min(norm(sub(p, e))));
                let near = near_ends.iter().fold(0.0f64, |m, &(e, ze, reach, part, of)| {
                    let d = norm(sub(p, e));
                    // (part of the way: its own road alone, a side road under a viaduct in Taiwan came up 1.8 m with it)
                    if d >= reach || (part < 1.0 && of != si) { return m; }
                    let off = absf(pr.z[si][i] - ze) - FILL_NEAR_GRADE * d;
                    m.max(part * smooth((reach - d) / if part < 1.0 { FILL_NEAR_M } else { FILL_NEAR_FADE_M }) * smooth((2.0 * FILL_NEAR_DZ_M - off) / FILL_NEAR_DZ_M))
                });
                up * smooth((FILL_REACH_M - far) / FILL_FADE_M).max(near)
            }).collect();
            if w.iter().any(|&x| x > 0.0) {
                fill_to_decks(st, h, k0, &mut w, &|e, out| before_wall(st, g_of, pr.at(si, e), e, out));
                ss.fill = w;
            }
        }
        let reach = prof::reach_m(&net, si);
        let fade = clampf(0.5 * reach, 30.0, 150.0);
        for &(s0, s1, cid) in &pr.sections[si] {
            let free0 = s0 > 0.5 || !in_comp_at(st.n0, si, cid);
            let free1 = s1 < len - 0.5 || !in_comp_at(st.n1, si, cid);
            ss.secs.push((s0, s1, free0, free1, fade));
        }
        for u in &st.sup { if u.kind != SUP_GROUND { ss.anchors.push(u.s0); ss.anchors.push(u.s1); } }
        for c in &net.crossings { if c.a == si { ss.anchors.push(c.sa); } if c.b == si { ss.anchors.push(c.sb); } }
        ss.anchors.sort_by(|a, b| a.partial_cmp(b).unwrap());
        // (M3) the ground the profile owns: round its structures' ends and the floors it is the upper road of; round
        // the floors it is the lower road of only its digs; elsewhere the plans' own (pins, pins_near)
        for u in &st.sup { if u.kind == SUP_STRUCT { ss.hand.push(u.s0); ss.hand.push(u.s1); } }
        // (and its ends at a node where another stroke's structure ends: the deck end it hands over to)
        for (start, node) in [(true, st.n0), (false, st.n1)] {
            // (695, tq259, Codex r238c #5: every end at the node, by (stroke, end). 694 read a loop's start only, and
            // never the stroke's own other end: a loop whose far end is its only deck neighbour handed nothing over)
            let deck_there = ends[node].iter().any(|&o| {
                let so = &net.strokes[o];
                [(so.n0 == node, true, 0.0), (so.n1 == node, false, so.len())].iter().any(|&(on, os, e)| on && (o, os) != (si, start)
                    && so.sup.iter().any(|u| u.kind == SUP_STRUCT && e >= u.s0 - SUP_TOL_M && e <= u.s1 + SUP_TOL_M))
            });
            if deck_there { ss.hand.push(if start { 0.0 } else { len }); }
        }
        for c in &net.crossings {
            let (sa_, sb_) = (if c.a == si { Some(c.sa) } else { None }, if c.b == si { Some(c.sb) } else { None });
            for x in [sa_, sb_].into_iter().flatten() { if c.upper == si { ss.hand.push(x); ss.floors.push(x); } else { ss.lows.push(x); } }
        }
        // (M5) its floors over railway lines: held too (a deck end dropped onto its approach stops there)
        for r in net.rail_floors.iter().filter(|r| r.si == si) { ss.hand.push(r.s); ss.floors.push(r.s); }
        ss.floors.sort_by(|a, b| a.partial_cmp(b).unwrap());
        ss.held = ss.floors.iter().copied().filter(|&x| {
            let i = ((x / h).round() as usize).min(m - 1);
            pr.ob[si].get(i).is_some_and(|&o| o.is_finite() && absf(o - pr.z[si][i]) <= FILL_OB_DZ_M)
        }).collect();
        ss.hand.sort_by(|a, b| a.partial_cmp(b).unwrap());
        ss.lows.sort_by(|a, b| a.partial_cmp(b).unwrap());
        ss.hand_m = clampf(0.5 * reach, HAND_MIN_M, HAND_MAX_M);
        if opts.tunnels && st.sup.iter().any(|u| u.kind == SUP_TUNNEL) {
            let runs = tunnel_record(&net, si, &pr, &arms, g_of);
            // (the portals are where the profile owns the ground: the approach meets the floor there, dug down to it
            // where the profile lies under the plans' own (a lows entry: pins_near's dig, faded over hand_m). As hand
            // entries they kept the plans' ground at the mouth, the tunnel's floor was then lifted onto it (tunnelrec's
            // hand-over) and the streets over it lost their floors: Moscow's Garden Ring under Taganskaya Square
            // 2.4 m under the streets, its tube through them)
            // (693, tq255: in mlows, apart from the crossing lows)
            for r in &runs { for m in r.mouths() { ss.mlows.push(m.0); } }
            ss.mlows.sort_by(|a, b| a.total_cmp(b));
            ss.tun = runs;
        }
        out.strokes.push(ss);
        sis.push(si);
    }
    keep_ends(&net, &arms, &sis, &mut out.strokes, opts.tunnels);
    out.tunnels = opts.tunnels;
    out.strokes.sort_by(|a, b| a.uid.cmp(&b.uid).then(a.s.first().partial_cmp(&b.s.first()).unwrap()));
    out.index();
    // steps where strokes meet inside the kept area (nodes: every solved end there; noses and joints: the branch's
    // snapped end against its trunk there): what a built road would show
    let (mut steps, mut step_max, mut step_at) = (0usize, 0.0f64, [0.0f64, 0.0f64]);
    let zend = |si: usize, start: bool| -> f64 { let z = &pr.z[si]; if start { z[0] } else { z[z.len() - 1] } };
    for (n, node) in net.nodes.iter().enumerate() {
        if !inside(node.p, keep) || net.fork_at[n].is_some() { continue; }
        let mut zs: Vec<f64> = Vec::new();
        for &o in &ends[n] {
            if !nd[o] || pr.z[o].is_empty() { continue; }
            let st = &net.strokes[o];
            if st.n0 == n { zs.push(zend(o, true)); }
            if st.n1 == n { zs.push(zend(o, false)); }
        }
        if zs.len() < 2 { continue; }
        let (lo, hi) = zs.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |a, &z| (a.0.min(z), a.1.max(z)));
        let d = hi - lo;
        if d > 0.05 { steps += 1; }
        if d > step_max { step_max = d; step_at = node.p; }
        if d > 0.2 && std::env::var("ROADSYS_DEBUG_STEPS").is_ok() {
            eprintln!("step {:.2} at node {} ({:.0},{:.0}) cut {} arms {}", d, n, node.p[0], node.p[1], net.cut[n], node.arms.len());
            for &o in &ends[n] {
                let st = &net.strokes[o];
                for (start, nn) in [(true, st.n0), (false, st.n1)] {
                    if nn != n { continue; }
                    let e = if start { 0.0 } else { st.len() };
                    let su = st.support_at(e);
                    eprintln!("   stroke {} uid {:x} cls {} len {:.0} {} sup {} lvl {} need {} z {:.2} secs {:?} snap {:?}", o, st.uid, st.cls, st.len(), if start { "start" } else { "end" },
                              su.kind, su.level, nd[o], if pr.z[o].is_empty() { f64::NAN } else { zend(o, start) }, pr.sections[o], if start { st.snap0.map(|x| (x.trunk, x.joint)) } else { st.snap1.map(|x| (x.trunk, x.joint)) });
                }
            }
        }
    }
    for (si, st) in net.strokes.iter().enumerate() {
        if !nd[si] || pr.z[si].is_empty() { continue; }
        for (start, sn) in [(true, st.snap0), (false, st.snap1)] {
            let Some(sn) = sn else { continue };
            if !nd[sn.trunk] || pr.z[sn.trunk].is_empty() { continue; }
            let s_b = if start { st.cut0 } else { st.len() - st.cut1 };
            let p = st.line.at(s_b).0;
            if !inside(p, keep) { continue; }
            let d = absf(pr.at(si, s_b) - pr.at(sn.trunk, sn.s));
            if d > 0.2 && std::env::var("ROADSYS_DEBUG_STEPS").is_ok() {
                eprintln!("nose step {:.2} at ({:.0},{:.0}) branch {} cls {} sup {} secs {:?} | trunk {} cls {} sup {} s {:.0} secs {:?} joint {}", d, p[0], p[1], si, st.cls, st.support_at(s_b).kind, pr.sections[si],
                          sn.trunk, net.strokes[sn.trunk].cls, net.strokes[sn.trunk].support_at(sn.s).kind, sn.s, pr.sections[sn.trunk], sn.joint);
            }
            if d > 0.05 { steps += 1; }
            if d > step_max { step_max = d; step_at = p; }
        }
    }
    let t3 = crate::cpu_now();
    let mut h = net::uid_of("square", &[SQ_FORMAT, sq.0 as u64, sq.1 as u64]);
    for st in &out.strokes { h = net::uid_of("st", &[h, st.uid]); for &z in &st.z { h = net::uid_of("z", &[h, z.to_bits()]); } }
    if out.tunnels {        // (T1: the record in the key; squares without it keyed as before)
        h = net::uid_of("tun1", &[h]);
        for st in &out.strokes { for r in &st.tun { h = net::uid_of("run", &[h, r.s0.to_bits(), r.s1.to_bits(), r.kind as u64, r.mouth0 as u64, r.mouth1 as u64, r.cmin.to_bits(), r.hole0.to_bits(), r.hole1.to_bits(),
                                                                         r.own0.range as u64, r.own0.hi as u64 | (r.own0.inner as u64) << 1, r.own1.range as u64, r.own1.hi as u64 | (r.own1.inner as u64) << 1]); } }
    }
    // (689, Codex r240c: the stations whose ground is kept (keep) are in the bytes' checksum and so in the key; squares
    // without any keyed as before)
    for st in &out.strokes { if !st.keep.is_empty() { h = net::uid_of("keep", &[h, st.uid]); for &x in &st.keep { h = net::uid_of("k", &[h, x.to_bits()]); } } }
    // (695, tq259, Codex d259: and the floors (chain_heights' holds): in the bytes since M3, never in the key)
    h = floors_key(h, &out.strokes);
    // (SQ 8: and the structures' drawn depths, fitted to the roads under them: a lower road's height is in no kept
    // stroke's own key)
    for st in &out.strokes { for u in &st.sup { if u.2 == SUP_STRUCT { h = net::uid_of("depth", &[h, st.uid, u.0.to_bits(), u.3.to_bits()]); } } }
    for st in &out.strokes { if !st.fill.is_empty() { h = net::uid_of("fill", &[h, st.uid]); for &x in &st.fill { h = net::uid_of("w", &[h, x.to_bits()]); } } }
    // (694, tq257: and the keep cases and the tunnel ends' questions, legacy_weights' inputs)
    for st in &out.strokes {
        if st.kcases.is_empty() && st.tq.is_empty() { continue; }
        let mut b: Vec<u8> = Vec::new();
        put_cases(&mut b, &st.kcases);
        for q in &st.tq { put_end(&mut b, &q[0]); put_end(&mut b, &q[1]); }
        for e in &st.tpts { for q in e { put_f(&mut b, q[0]); put_f(&mut b, q[1]); } }
        h = net::uid_of("kcases", &[h, st.uid, fnv(&b)]);
    }
    out.key = h;
    let ps = &pr.stats;
    let _ = write!(out.json,
        "{{\"format\":{},\"sq\":[{},{}],\"key\":\"{:016x}\",\"segments\":{},\"strokes\":{},\"need\":{},\"kept\":{},\"steps\":{},\"step_max_m\":{:.3},\"step_at\":[{:.0},{:.0}],\
         \"profile\":{{\"tier_a\":{},\"components\":{},\"sections\":{},\"knots\":{},\"biggest_km\":{:.2},\"cap_cuts\":{},\"floors\":{},\"floors_met\":{},\"floors_relaxed\":{},\"floors_measured_out\":{},\"floor_relax_max_m\":{:.3},\"stacked\":{},\"floor_short_max_m\":{:.3},\"floor_faces\":{},\"floor_faces_met\":{},\"grade_viol\":{},\"comfort_viol\":{},\"couple_max_mm\":{:.2}}}}}",
        SQ_FORMAT, sq.0, sq.1, h, place.segs.len(), net.strokes.len(), nd.iter().filter(|&&x| x).count(), out.strokes.len(), steps, step_max, step_at[0], step_at[1],
        ps.tier_a, ps.components, ps.sections, ps.knots, ps.biggest_component_km, ps.cap_cuts,
        ps.crossings, ps.floors_met, ps.floors_relaxed, ps.floors_measured_out, ps.floor_relax_max_m, ps.stacked, ps.floor_short_max_m, ps.floor_faces, ps.floor_faces_met, ps.grade_viol, ps.comfort_viol, ps.couple_max_mm);
    // (689, Codex r240c: the QP store's counters (solves, reused, factor_fail) depend on what this process solved before:
    // here, never in the bytes; in json they made a square's bytes and checksum differ cold and warm)
    let _ = write!(out.cpu_json, "{{\"network\":{:.3},\"profile\":{:.3},\"keep\":{:.3},\"total\":{:.3},\"solves\":{},\"reused\":{},\"factor_fail\":{}}}",
                   (t1 - t0) * 1e3, (t2 - t1) * 1e3, (t3 - t2) * 1e3, (t3 - t0) * 1e3, ps.solves, ps.reused, ps.factor_fail);
    out
}

/// The blended height at q (tangent t, on map feature feat; deck: on its structure) over the squares given (each
/// square's weight there; a square that has no answer is left out and the others' weights renormalised; None: none).
pub fn blend(squares: &BTreeMap<(i64, i64), &Square>, q: P2, t: Option<P2>, feat: &str, deck: bool) -> Option<f64> {
    let (mut sw, mut sz) = (0.0f64, 0.0f64);
    for (sq, w) in weights(q) {
        let Some(s) = squares.get(&sq) else { continue };
        if let Some(z) = s.sample(q, t, feat, deck) { sw += w; sz += w * z; }
    }
    if sw > 0.0 { Some(sz / sw) } else { None }
}

pub struct PinRaw { pub feat: String, pub pts: Vec<P2>, pub tan: Vec<P2>, pub w: Vec<f64>, pub share: Vec<f64>, pub half: f64,
                   pub hand: Vec<f64>, pub low: Vec<f64>, pub fill: Vec<f64>,
                   // (the hand-over weight where the line is a lower road too: hand is 0 there, the ground beside its own deck's
                   // end is still its own while it digs nothing, pins_near's hold; 0 where hand has it)
                   pub onto: Vec<f64>,
                   // (637, T1 r5) the same line with any of its stroke's tunnels left off the record (TunnelProfiles' legacy
                   // solve: under water, a record fallback), each tunnel on its own (legacy_weights): the weight before any
                   // tunnel fade (wf), the distance along to the nearest low that is not one of the record's mouths nor a
                   // crossing low over a tunnel range (dbase, inf: none; 694 r238b #4: those are PinTun's dx), the stroke's hand-over reach, and each tunnel range on the stroke (PinTun)
                   pub wf: Vec<f64>, pub dbase: Vec<f64>, pub hand_m: f64, pub tuns: Vec<PinTun>,
                   // (694, tq257) the questions the line's weights read (qs: tunnel ends, sorted, each once; one legacy
                   // flag each) and its stroke's keep cases with per point each one's keep weight (SqStroke::keep_w of
                   // that station alone), only with the record
                   pub qs: Vec<TunEnd>, pub kcs: Vec<PinCase> }

/// (694, tq257) One keep case of a pin line's stroke: the case, the questions it reads (indices in PinRaw::qs) and per
/// point the keep weight of its station.
#[derive(Clone, Debug)]
pub struct PinCase { pub case: KeepCase, pub q: Vec<usize>, pub kw: Vec<f64> }

/// (637; 694, tq257) One tunnel range on a pin line's stroke: the distance along from the line to it, the end of it
/// facing the line (face: 0 its lower end, 1 its upper; the nearer one, the first of the nearest in station order),
/// its two ends' questions (q: indices in PinRaw::qs), and per point the distance along to the range (dt) and to the
/// lows that are the record mouths of each end (dm[0], dm[1]; inf: none) and to the crossing lows over the range
/// nearer that end (dx[0], dx[1]; inf: none; Codex r238b #4: they exist only with the record).
#[derive(Clone, Debug)]
pub struct PinTun { pub dist: f64, pub face: usize, pub q: [usize; 2], pub dt: Vec<f64>, pub dm: [Vec<f64>; 2], pub dx: [Vec<f64>; 2] }

/// legacy_weights' view of one PinTun (its arrays cut as the line is).
pub struct LegTun<'a> { pub face: usize, pub q: [usize; 2], pub dt: &'a [f64], pub dm: [&'a [f64]; 2], pub dx: [&'a [f64]; 2] }

/// (637, T1 r5) A pin line's (weight, low) with the tunnel ends flagged in legacy (one flag per question of PinRaw::qs)
/// as the record leaves them: a range whose end facing the line is flagged fades the weight (TUNNEL_FADE_M past the
/// range, as without the record), a flagged end's record mouths and crossing lows (dx) are not among the lows; the record's own (no fade,
/// its mouths dug) round the rest. None flagged: the line's own w / low, bit for bit; all flagged: the line as a square
/// without the record has it (one distance taken through smooth, as pins does). A service road beside a record-built
/// motorway mouth keeps the dig that mouth needs although another tunnel on its stroke is a fallback (I-395 N, round
/// 4: CS 20 -> 42).
/// (689) low is the dig weight (SqStroke::dig_w): the base lows' weight less the kept ground's, or the mouths' of the
/// tunnels the record builds, the larger.
/// (694, tq257, Codex r238b #1 #3) The kept ground's weight is the largest of the keep cases active under the same
/// flags (KeepCase::active: the active mouths chosen by the flags first, then resolve_joint once per node). None
/// flagged: that is keep_w (smooth is monotone; SqStroke::keep is the same cases with no flags).
pub fn legacy_weights(wf: &[f64], dbase: &[f64], hand_m: f64, tuns: &[LegTun], qs: &[TunEnd], flags: &[bool], cases: &[KeepCase], kws: &[&[f64]]) -> (Vec<f64>, Vec<f64>) {
    let n = wf.len();
    let (mut w, mut low) = (Vec::with_capacity(n), Vec::with_capacity(n));
    let lw = |d: f64| if d.is_finite() { smooth(1.0 - d / hand_m.max(1.0)) } else { 0.0 };
    let same = |a: &TunEnd, b: &TunEnd| a.feat == b.feat && a.p[0].to_bits() == b.p[0].to_bits() && a.p[1].to_bits() == b.p[1].to_bits();
    let leg = |e: &TunEnd| -> bool { qs.iter().position(|q| same(q, e)).map(|i| flags[i]).unwrap_or(false) };
    let on: Vec<bool> = cases.iter().map(|c| c.active(&leg)).collect();
    for i in 0..n {
        let mut dt = f64::INFINITY;
        let mut dm = f64::INFINITY;
        let mut db = dbase[i];
        for t in tuns {
            if flags[t.q[t.face]] { dt = dt.min(t.dt[i]); }
            for e in 0..2 { if !flags[t.q[e]] { dm = dm.min(t.dm[e][i]); db = db.min(t.dx[e][i]); } }
        }
        let mut k = 0.0f64;
        for (c, &a) in on.iter().enumerate() { if a { k = k.max(kws[c][i]); } }
        let wt = if dt.is_finite() { smooth(dt / TUNNEL_FADE_M) } else { 1.0 };
        w.push(wf[i] * wt);
        low.push(((1.0 - k) * lw(db)).max(lw(dm)));
    }
    (w, low)
}

/// The square's terrain targets (see the module's comment): the ground runs of its Tier B sections whose stations lie
/// in the square (and the first one past it on either side: neighbours' lines meet), each run cut where its map feature
/// changes; heights left to the caller (blend).
pub fn pins(sqr: &Square) -> Vec<PinRaw> {
    let b = bounds(sqr.sq);
    let inside = |p: P2| p[0] >= b[0] && p[0] < b[2] && p[1] >= b[1] && p[1] < b[3];
    let mut out = Vec::new();
    for st in &sqr.strokes {
        if st.s.len() < 2 { continue; }
        let (smin, smax) = (st.s[0], st.s[st.s.len() - 1]);
        let tunnels: Vec<(f64, f64)> = st.sup.iter().filter(|u| u.2 == SUP_TUNNEL).map(|u| (u.0, u.1)).collect();
        let near = |s: f64| -> f64 { st.anchors.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x))) };
        let hand_w = |s: f64| -> f64 { st.hand_w(s) };
        let low_w = |s: f64| -> f64 { st.low_w(s) };
        // (636) the record's mouths among the lows; (637) each one the mouth of the tunnel range nearest it (the first
        // in station order), the other lows the base (dbase); (693, tq255) the mouths are mlows, the crossing lows lows
        let range_d = |s: f64, a: f64, b: f64| -> f64 { if s < a { a - s } else if s > b { s - b } else { 0.0 } };
        // (694, tq257) per tunnel end its own lows (the line's PinTun, asked with that end's question): its record
        // mouths (695, Codex r238c #1: each with the end the record made it for, Run::own, as keep_ends' built: no
        // owner found again from the station) and, Codex r238b #4, the crossing
        // lows over that range (only with the record: net makes no crossing low over SUP_TUNNEL without Opts.tunnels),
        // each with the nearer end of the range it lies in (the first support interval holding it, as net's
        // support_at: SqStroke.sup is the net stroke's in order); the other lows the base (dbase)
        let per_end = sqr.tunnels && st.tq.len() == tunnels.len();
        let mut base_lows: Vec<f64> = Vec::with_capacity(st.lows.len());
        let mut tun_xlows: Vec<[Vec<f64>; 2]> = vec![[Vec::new(), Vec::new()]; tunnels.len()];
        for &x in &st.lows {
            let at = st.sup.iter().position(|u| x >= u.0 && x <= u.1);
            match at {
                Some(j) if per_end && st.sup[j].2 == SUP_TUNNEL => {
                    let t = st.sup[..j].iter().filter(|u| u.2 == SUP_TUNNEL).count();
                    let (a, b) = tunnels[t];
                    tun_xlows[t][(absf(x - a) > absf(x - b)) as usize].push(x);
                }
                _ => base_lows.push(x),
            }
        }
        let mut tun_lows: Vec<[Vec<f64>; 2]> = vec![[Vec::new(), Vec::new()]; tunnels.len()];
        // (mlows is these stations sorted: solve fills both from the runs; low_w reads mlows)
        for (x, _, own, _) in st.tun.iter().flat_map(|r| r.mouths()) {
            if per_end && own.range < tunnels.len() { tun_lows[own.range][own.hi as usize].push(x); } else { base_lows.push(x); }
        }
        // (694, tq257) the stroke's questions: its ranges' ends and every end its keep cases read, sorted, each once
        let same = |a: &TunEnd, b: &TunEnd| a.feat == b.feat && a.p[0].to_bits() == b.p[0].to_bits() && a.p[1].to_bits() == b.p[1].to_bits();
        let mut qs: Vec<TunEnd> = Vec::new();
        if sqr.tunnels {
            for q in &st.tq { qs.push(q[0].clone()); qs.push(q[1].clone()); }
            for c in &st.kcases { for e in c.ends() { qs.push(e.clone()); } }
            qs.sort_by(|a, b| a.feat.cmp(&b.feat).then(a.p[0].total_cmp(&b.p[0])).then(a.p[1].total_cmp(&b.p[1])));
            qs.dedup_by(|a, b| same(a, b));
        }
        let qi = |e: &TunEnd| -> usize { qs.iter().position(|q| same(q, e)).unwrap_or(0) };
        let kwt = |x: f64, s: f64| -> f64 { smooth(1.0 - absf(s - x) / st.hand_m.max(1.0)) };
        let near_d = |xs: &[f64], s: f64| -> f64 { xs.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x))) };
        let line_at = |s: f64| -> (P2, P2) {
            let n = st.s.len();
            let k = st.s.partition_point(|&x| x <= s).saturating_sub(1).min(n - 2);
            let l = st.s[k + 1] - st.s[k];
            let u = if l > 0.0 { clampf((s - st.s[k]) / l, 0.0, 1.0) } else { 0.0 };
            (lerp(st.pts[k], st.pts[k + 1], u), unit(sub(st.pts[k + 1], st.pts[k])).unwrap_or([1.0, 0.0]))
        };
        let half_at = |s: f64| -> f64 {
            let n = st.s.len();
            let k = st.s.partition_point(|&x| x <= s).saturating_sub(1).min(n - 2);
            st.half[k].max(st.half[k + 1])
        };
        for &(s0, s1, free0, free1, fade) in &st.secs {
            let (s0c, s1c) = (s0.max(smin), s1.min(smax));
            if s1c - s0c < 1.0 { continue; }
            let mut cuts: Vec<(f64, f64)> = st.sup.iter().filter(|u| u.1 > s0c && u.0 < s1c).map(|u| (u.0 - PIN_END_IN_M, u.1 + PIN_END_IN_M)).collect();
            cuts.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
            let mut runs: Vec<(f64, f64)> = Vec::new();
            let mut a = s0c;
            for (c0, c1) in cuts { if c0 > a { runs.push((a, c0.min(s1c))); } if c1 > a { a = c1; } }
            if a < s1c { runs.push((a, s1c)); }
            for (r0, r1) in runs {
                if r1 - r0 < 1.0 { continue; }
                let mut ss: Vec<f64> = st.s.iter().copied().filter(|&s| s > r0 && s < r1).collect();
                let mut m = 0.0;
                while m <= PIN_FINE_REACH_M {
                    for e in [r0 + m, r1 - m] { if e >= r0 && e <= r1 && near(e) <= PIN_FINE_REACH_M + 1.0 { ss.push(e); } }
                    m += PIN_FINE_M;
                }
                let mut s = r0;
                while s < r1 { ss.push(s); s += PIN_STEP_M; }
                ss.push(r0);
                ss.push(r1);
                ss.sort_by(|a, b| a.partial_cmp(b).unwrap());
                ss.dedup_by(|a, b| absf(*a - *b) < 0.01);
                // the stations in the square, plus the first one out on either side
                let inn: Vec<bool> = ss.iter().map(|&s| inside(line_at(s).0)).collect();
                let mut cur: Option<PinRaw> = None;
                let flush = |cur: &mut Option<PinRaw>, out: &mut Vec<PinRaw>| {
                    if let Some(mut p) = cur.take() { if p.pts.len() >= 2 { out.push(p); } }
                };
                // (a station where the width changes ends one piece and begins the next: no gap between them)
                let mut steps: Vec<(usize, bool, f64)> = Vec::with_capacity(ss.len());
                let mut wide = f64::NAN;
                for (k, &s) in ss.iter().enumerate() {
                    let hw = clampf(half_at(s), 1.5, HALF_MAX_M);
                    let new = wide.is_finite() && absf(hw - wide) > HALF_STEP_M;
                    if new { steps.push((k, false, 0.0)); }
                    if new || !wide.is_finite() { wide = hw; }
                    steps.push((k, new, hw));
                }
                for (k, new, hw) in steps {
                    let s = ss[k];
                    let keep = inn[k] || (k > 0 && inn[k - 1]) || (k + 1 < ss.len() && inn[k + 1]);
                    let feat = st.feature_at(s).unwrap_or("").to_string();
                    if new { flush(&mut cur, &mut out); }
                    if !keep || cur.as_ref().map(|c| c.feat != feat).unwrap_or(false) {
                        flush(&mut cur, &mut out);
                        if !keep { continue; }
                    }
                    let (p, t) = line_at(s);
                    let df = { let mut v = f64::INFINITY; if free0 { v = v.min(s - s0); } if free1 { v = v.min(s1 - s); } v };
                    let wf = if df.is_finite() { smooth(df / fade) } else { 1.0 };
                    let dt = tunnels.iter().fold(f64::INFINITY, |m, &(a, b)| m.min(if s < a { a - s } else if s > b { s - b } else { 0.0 }));
                    // (T1: the record's floor is this profile: the approach takes it right up to the portal, no fade)
                    let wt_leg = if dt.is_finite() { smooth(dt / TUNNEL_FADE_M) } else { 1.0 };
                    let wt = if sqr.tunnels { 1.0 } else { wt_leg };
                    let c = cur.get_or_insert_with(|| PinRaw { feat: feat.clone(), pts: Vec::new(), tan: Vec::new(), w: Vec::new(), share: Vec::new(), half: 0.0, hand: Vec::new(), low: Vec::new(), fill: Vec::new(), onto: Vec::new(),
                                                               wf: Vec::new(), dbase: Vec::new(), hand_m: st.hand_m, qs: qs.clone(),
                                                               kcs: if !sqr.tunnels { Vec::new() } else { st.kcases.iter().map(|c| { let mut q: Vec<usize> = c.ends().into_iter().map(&qi).collect(); q.sort(); q.dedup(); PinCase { case: c.clone(), q, kw: Vec::new() } }).collect() },
                                                               tuns: if !sqr.tunnels || st.tq.len() != tunnels.len() { Vec::new() } else { st.tq.iter().map(|q| PinTun { dist: f64::INFINITY, face: 0, q: [qi(&q[0]), qi(&q[1])], dt: Vec::new(), dm: [Vec::new(), Vec::new()], dx: [Vec::new(), Vec::new()] }).collect() } });
                    // (687, tq240 S1: the kept ground's weight is 0 wherever a low digs, so pins_near's
                    // (1 - hand) * low is the dig; 689: low is the dig's weight, dig_w: the crossing lows' save round a
                    // deck end at a tunnel's mouth (keep), the record's mouths' own whatever is near)
                    let lw = low_w(s);
                    c.hand.push(if lw > 0.0 { 0.0 } else { hand_w(s) });
                    c.onto.push(if lw > 0.0 { hand_w(s) } else { 0.0 });
                    c.low.push(if lw > 0.0 { st.dig_w(s) } else { 0.0 });
                    c.fill.push(st.fill_w(s));
                    // (each tunnel range on the stroke: its distances, and the line's nearest end of it, first of the nearest
                    // in station order; with the record only)
                    if sqr.tunnels {
                        c.wf.push(wf.max(hand_w(s)));
                        c.dbase.push(near_d(&base_lows, s));
                        for (g, kc) in st.kcases.iter().enumerate() { c.kcs[g].kw.push(kwt(kc.x, s)); }
                    }
                    for (t, u) in c.tuns.iter_mut().enumerate() {
                        let (a, b) = tunnels[t];
                        let d = range_d(s, a, b);
                        u.dt.push(d);
                        for e in 0..2 { u.dm[e].push(near_d(&tun_lows[t][e], s)); u.dx[e].push(near_d(&tun_xlows[t][e], s)); }
                        if d < u.dist {
                            u.dist = d;
                            u.face = if s < a { 0 } else if s > b { 1 } else { (s - a > b - s) as usize };
                        }
                    }
                    c.pts.push(p);
                    c.tan.push(t);
                    // (never faded at the deck end it hands over to, M3: a section's free end there left the approach 1 m
                    // over the deck's end, Springfield)
                    c.w.push(wf.max(hand_w(s)) * wt);
                    c.share.push(1.0 - SHARE_DROP * near(s).min(SHARE_REACH_M) / SHARE_REACH_M);
                    if hw > c.half { c.half = hw; }
                }
                flush(&mut cur, &mut out);
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::io::Seg;

    #[test]
    fn a_lines_width_counts_where_it_is_that_wide() {
        // (GitHub #1457: a street 8 m wide that ends in a merge counted 20 m wide all along)
        let p = place(false, 0.0);
        let sq = solve(&p, (-1, 0), &g, Opts::default());
        let mut wide = sq;
        let before = pins(&wide);
        for st in &mut wide.strokes {
            let Some(x) = st.secs.first().map(|c| 0.5 * (c.0 + c.1)) else { continue };
            for (h, s) in st.half.iter_mut().zip(&st.s) { if *s > x { *h = 11.0; } }
        }
        let after = pins(&wide);
        let len = |v: &[PinRaw]| -> f64 { v.iter().flat_map(|l| l.pts.windows(2)).map(|w| norm(sub(w[0], w[1]))).sum() };
        assert!((len(&before) - len(&after)).abs() < 1e-6, "no gap: {} {}", len(&before), len(&after));
        assert!(after.iter().any(|l| l.half == 11.0) && after.iter().any(|l| l.half < 5.0), "{:?}", after.iter().map(|l| l.half).collect::<Vec<_>>());
        for l in &after { for q in &l.pts {
            let old = before.iter().filter(|b| b.feat == l.feat && b.pts.iter().any(|c| norm(sub(*c, *q)) < 1e-9)).count();
            assert!(old > 0, "a new point {:?}", q);
        } }
    }

    #[test]
    fn the_weights_are_a_partition_of_unity() {
        for &p in &[[10.0, 10.0], [1999.0, 1.0], [2000.0, 2000.0], [-130.0, 2210.0], [3999.9, -1.0], [-2249.0, 250.0]] {
            let w = weights(p);
            let s: f64 = w.iter().map(|x| x.1).sum();
            assert!(absf(s - 1.0) < 1e-12, "{:?} {:?}", p, w);
            for (sq, _) in &w { let b = grow(bounds(*sq), BAND_M); assert!(p[0] >= b[0] && p[0] <= b[2] && p[1] >= b[1] && p[1] <= b[3]); }
        }
        assert_eq!(weights([1000.0, 1000.0]).len(), 1);
    }

    fn seg(fid: &str, pts: &[[f64; 2]], cls: i64, oneway: i64, kmh: f64, cons: &[(&str, usize)], bridge: Option<(f64, f64)>) -> Seg {
        Seg { fid: fid.into(), code: "US".into(), cls_s: "secondary".into(), pave: 7.0, drive: 7.0, inferred: 2, cls, dir: oneway,
              lanes: 2, lfw: -1, lbw: -1, kmh, lane_w: 3.5, pts: pts.to_vec(), cons: cons.iter().map(|(c, v)| (c.to_string(), *v)).collect(),
              bridge: bridge.into_iter().collect(), level: bridge.map(|b| vec![(b.0, b.1, 1.0)]).unwrap_or_default(), ..Default::default() }
    }

    /// A motorway on a bridge over a street near the corner of four squares.
    fn place(rev: bool, dx: f64) -> Place {
        let mut segs = vec![
            seg("a|0", &[[-600.0 + dx, 0.0], [0.0 + dx, 0.0]], 4, 0, 50.0, &[("n0", 1)], None),
            seg("b|0", &[[0.0 + dx, 0.0], [600.0 + dx, 0.0]], 4, 0, 50.0, &[("n0", 0)], None),
            seg("c|0", &[[dx, -600.0], [dx, 0.0]], 4, 0, 50.0, &[("n0", 1)], None),
            seg("m|0", &[[-300.0 + dx, -900.0], [-300.0 + dx, 900.0]], 1, 1, 100.0, &[], Some((0.48, 0.52))),
        ];
        if rev { segs.reverse(); }
        Place { segs, ..Default::default() }
    }

    fn g(p: &[P2]) -> Vec<f64> { p.iter().map(|q| 10.0 + 0.004 * q[0] + 0.002 * q[1]).collect() }

    #[test]
    fn a_square_round_trips_and_answers_the_same_whatever_the_order() {
        prof::store_clear();
        let a = solve(&place(false, 0.0), (-1, 0), &g, Opts::default());
        prof::store_clear();
        let b = solve(&place(true, 0.0), (-1, 0), &g, Opts::default());
        assert_eq!(a.key, b.key);
        assert!(!a.strokes.is_empty(), "{}", a.json);
        let back = Square::from_bytes(&a.to_bytes()).unwrap();
        assert_eq!(back.to_bytes(), a.to_bytes());
        let z = a.sample([-300.0, 0.0], Some([0.0, 1.0]), "m", true).expect("deck sampled");
        assert_eq!(back.sample([-300.0, 0.0], Some([0.0, 1.0]), "m", true), Some(z));
        assert!(a.sample([-300.0, 0.0], Some([0.0, 1.0]), "a", true).is_none());
        assert!(!pins(&a).is_empty());
    }

    /// (SQ 11) Only a bridge's end mapped just before the top of its wall is left out of the raised approaches: the ground
    /// at the end WALL_M or more down, and at the road's own height within WALL_REACH_M past it (GitHub #1457).
    #[test]
    fn a_bridge_end_before_the_top_of_its_wall_is_at_its_ground() {
        let p = Place { segs: vec![seg("a|0", &[[0.0, 0.0], [300.0, 0.0]], 4, 0, 50.0, &[], Some((1.0 / 3.0, 2.0 / 3.0)))], ..Default::default() };
        let net = net::build(&p, &[0]);
        let st = &net.strokes[0];
        let at = |wall: f64, top: f64, z: f64| before_wall(st, &|q: &[P2]| q.iter().map(|q| if q[0] > 200.0 + wall { top } else { 0.0 }).collect(), z, 200.0, 1.0);
        assert!(at(1.0, 6.0, 6.0) && at(4.0, 6.0 + 0.9 * FILL_NEAR_DZ_M, 6.0));
        assert!(!at(1.0, 6.0 + 1.1 * FILL_NEAR_DZ_M, 6.0));     // (the top at another height)
        assert!(!at(1.0, 3.0, 6.0));                            // (an approach to raise)
        assert!(!at(WALL_REACH_M + 1.0, 6.0, 6.0));             // (the wall farther on)
        assert!(!at(1.0, 1.9, 1.9));                            // (a step, no wall)
        assert!(!before_wall(st, &|q: &[P2]| vec![0.0; q.len()], 6.0, 200.0, -1.0));    // (the deck, not the way out)
    }

    /// (QP 12) One low sample over one street does not make a bridge measured well above another street older than its
    /// survey; measured low over both it is.
    #[test]
    fn a_bridge_measured_above_one_road_keeps_its_survey() {
        let mut p = place(false, 0.0);
        p.segs.push(seg("e|0", &[[-600.0, 26.0], [0.0, 26.0]], 4, 0, 50.0, &[], None));
        let run = |far: f64| {
            let ob = move |r: &[prof::ObsRun]| -> Vec<Vec<f64>> {
                r.iter().map(|x| x.pts.iter().map(|q| g(&[*q])[0] + if q[1] > 13.0 { far } else { 0.0 }).collect()).collect()
            };
            prof::store_clear();
            solve_obs(&p, (-1, 0), &g, Some(&ob), Opts::default())
        };
        // (64 m past the deck's end: a measured bridge raises its ground only right beside it, near_ends)
        let past = |s: &Square| s.fill_at([-300.0, -100.0], Some([0.0, 1.0]));
        assert_eq!(past(&run(7.0)), 0.0);
        assert!(past(&run(0.0)) > 0.9);
        prof::store_clear();
    }

    /// (#1763) A side road on the ground, 2 m under the middle of the bridge it joins, is raised to it; where the junction
    /// is the ground's (one of the two carriageway pieces is no bridge) nothing is.
    #[test]
    fn a_side_road_comes_up_to_the_bridge_it_joins() {
        let dip = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| if absf(q[0] + 300.0) < 50.0 { 98.0 } else { 100.0 }).collect() };
        let past = |both: bool| {
            let p = Place { segs: vec![
                seg("a|0", &[[-600.0, 0.0], [-360.0, 0.0]], 1, 1, 100.0, &[("n1", 1)], None),
                seg("b|0", &[[-360.0, 0.0], [-300.0, 0.0]], 1, 1, 100.0, &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
                seg("c|0", &[[-300.0, 0.0], [-240.0, 0.0]], 1, 1, 100.0, &[("n2", 0), ("n3", 1)], if both { Some((0.0, 1.0)) } else { None }),
                seg("d|0", &[[-240.0, 0.0], [0.0, 0.0]], 1, 1, 100.0, &[("n3", 0)], None),
                seg("t|0", &[[-300.0, 0.0], [-300.0, -150.0]], 6, 0, 30.0, &[("n2", 0)], None),
            ], ..Default::default() };
            prof::store_clear();
            let s = solve(&p, (-1, -1), &dip, Opts::default());
            (s.fill_at([-300.0, -12.0], Some([0.0, 1.0])), s.fill_at([-300.0, -100.0], Some([0.0, 1.0])))
        };
        let (near, far) = past(true);
        assert!(near > 0.5 && far == 0.0, "{near} {far}");
        assert_eq!(past(false).0, 0.0);
    }

    /// Side roads on the ground at a junction that counts as the ground's, under a bridge that goes on there on another,
    /// short one: its deck stays up (deck.rs deck_goes_on), and both roads are raised to it; where the next piece is no
    /// bridge nothing is.
    #[test]
    fn side_roads_come_up_to_a_bridge_that_goes_on_past_their_junction() {
        // (left: m of step at the side road's mouth, its ground raised by the share; the same rule's at a whole junction on a
        // bridge, deck.rs SIDE_STEP_M)
        let past = |on: bool, side: f64, low: f64| {
            let dip = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| if absf(q[0] + 300.0) < 7.0 { 100.0 - low } else { 100.0 }).collect() };
            let p = Place { segs: vec![
                seg("a|0", &[[-600.0, 0.0], [-360.0, 0.0]], 1, 1, 100.0, &[("n1", 1)], None),
                seg("b|0", &[[-360.0, 0.0], [-300.0, 0.0]], 1, 1, 100.0, &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
                seg("c|0", &[[-300.0, 0.0], [-292.0, 2.0]], 1, 1, 100.0, &[("n2", 0), ("n3", 1)], if on { Some((0.0, 1.0)) } else { None }),
                seg("d|0", &[[-292.0, 2.0], [0.0, 20.0]], 1, 1, 100.0, &[("n3", 0)], None),
                seg("t|0", &[[-300.0, 0.0], [-300.0, 150.0]], 4, 0, 30.0, &[("n2", 0)], None),
                seg("u|0", &[[-300.0, 0.0], [-300.0, -150.0]], 4, 0, 30.0, &[("n2", 0)], None),
            ], ..Default::default() };
            prof::store_clear();
            let s = solve(&p, (-1, -1), &dip, Opts::default());
            let w = s.fill_at([-300.0, side * 6.0], Some([0.0, 1.0]));
            (w, s.fill_at([-300.0, side * 100.0], Some([0.0, 1.0])), (1.0 - w) * low)
        };
        for side in [1.0, -1.0] {
            for low in [0.5, 1.0] {
                let (near, far, left) = past(true, side, low);
                assert!(far == 0.0 && left < crate::deck::SIDE_STEP_M, "{side} {low} {near} {far} {left}");
                let (none, _, left) = past(false, side, low);
                assert!(none == 0.0 && left > 0.45, "{side} {low} {none}");
            }
        }
    }

    fn crossings_between(p: &Place, a: &str, b: &str) -> usize {
        let order: Vec<usize> = (0..p.segs.len()).collect();
        let n = net::build_opts(p, &order, Opts::default());
        let has = |si: usize, f: &str| n.strokes[si].parts.iter().any(|q| feature_of(&n.segs[n.edges[q.edge].seg].fid) == f);
        n.crossings.iter().filter(|c| (has(c.a, a) && has(c.b, b)) || (has(c.a, b) && has(c.b, a))).count()
    }

    /// (M3) A ramp crossing a deck at a shallow angle where its own deck begins 3 m on is beside it, not under it; a
    /// street under the deck keeps its floor; nothing is held over a tunnel.
    #[test]
    fn decks_side_by_side_and_tunnels_take_no_floor() {
        let mut segs = vec![
            seg("m|0", &[[-300.0, 0.0], [300.0, 0.0]], 1, 1, 100.0, &[], Some((1.0 / 3.0, 2.0 / 3.0))),
            // (crosses y = 0 at x = -40 at ~6 deg, its own deck from x = -37 on)
            seg("r|0", &[[-340.0, -31.5], [-37.0, 0.3], [60.0, 10.5]], 1, 1, 100.0, &[], Some((0.758, 1.0))),
            seg("s|0", &[[0.0, -300.0], [0.0, 300.0]], 4, 0, 50.0, &[], None),
        ];
        let p = Place { segs: segs.clone(), ..Default::default() };
        assert_eq!(crossings_between(&p, "m", "r"), 0, "beside the deck");
        assert!(crossings_between(&p, "m", "s") >= 1, "the street under the deck");
        segs[2].tunnel = vec![(0.4, 0.6)];
        segs[2].level = vec![(0.4, 0.6, -1.0)];
        let p = Place { segs, ..Default::default() };
        assert_eq!(crossings_between(&p, "m", "s"), 0, "over a tunnel");
    }

    /// (M3) Two viaducts side by side at two OSM levels take no floor between them; one over the other's pavement does.
    #[test]
    fn a_deck_beside_another_is_not_over_it() {
        let twin = |dy: f64| {
            let mut a = seg("u|0", &[[-300.0, 0.0], [300.0, 0.0]], 1, 1, 100.0, &[], Some((0.1, 0.9)));
            a.level = vec![(0.1, 0.9, 2.0)];
            let b = seg("l|0", &[[-300.0, dy], [300.0, dy]], 1, 1, 100.0, &[], Some((0.1, 0.9)));
            Place { segs: vec![a, b], ..Default::default() }
        };
        assert_eq!(crossings_between(&twin(9.0), "u", "l"), 0, "side by side");
        assert!(crossings_between(&twin(0.5), "u", "l") > 10, "a double deck");
    }

    /// (M3) A floor takes the structure's drawn depth (+ LEVEL_MARGIN_M) and today's headroom.
    #[test]
    fn a_floor_is_the_lower_roads_clearance_and_the_decks_depth() {
        // (M5) by the lower road's class (a US secondary: 4.5 m), its maxheight sign where it has one (3.8 m + 0.25 m),
        // a footway's 2.5 m
        let floor = |cls: &str, maxh: Vec<(f64, f64, f64)>| {
            let mut m = seg("m|0", &[[-300.0, 0.0], [300.0, 0.0]], 1, 1, 100.0, &[], Some((1.0 / 3.0, 2.0 / 3.0)));
            m.depth = 1.2;
            let mut lo = seg("s|0", &[[0.0, -300.0], [0.0, 300.0]], 4, 0, 50.0, &[], None);
            lo.cls_s = cls.into();
            lo.maxh = maxh;
            let p = Place { segs: vec![m, lo], ..Default::default() };
            let order: Vec<usize> = (0..p.segs.len()).collect();
            let n = net::build_opts(&p, &order, Opts::default());
            n.crossings.iter().find(|c| !c.along).expect("a crossing").floor
        };
        let d = 1.2 + net::LEVEL_MARGIN_M;
        assert!(absf(floor("secondary", vec![]) - (4.5 + d)) < 1e-9);
        assert!(absf(floor("secondary", vec![(0.45, 0.55, 3.8)]) - (3.8 + net::SIGN_MARGIN_M + d)) < 1e-9);
        assert!(absf(floor("secondary", vec![(0.0, 0.1, 3.8)]) - (4.5 + d)) < 1e-9, "a sign elsewhere on the road");
        assert!(absf(floor("footway", vec![]) - (2.5 + d)) < 1e-9);
        assert!(absf(floor("motorway", vec![]) - (4.9 + d)) < 1e-9);
    }

    /// (SQ 8) A square fits a structure's depth to the crossings on its own ground only: the square beside, which holds
    /// the same deck in its margin, keeps the structure's own depth (the deck builder takes the least of the two).
    #[test]
    fn a_crossing_fits_a_depth_in_its_own_square_only() {
        let mut p = place(false, 200.0);     // (the bridge at x = -100: in square (-1, 0), in the margin of (0, 0))
        p.segs[3].depth = 4.0;
        let ob = |r: &[prof::ObsRun]| -> Vec<Vec<f64>> { r.iter().map(|x| x.pts.iter().map(|q| g(&[*q])[0] + 7.0).collect()).collect() };
        let dp = |sq| { prof::store_clear(); solve_obs(&p, sq, &g, Some(&ob), Opts::default()).sample_depth([-100.0, 0.0], Some([0.0, 1.0]), "m").unwrap() };
        assert!(dp((-1, 0)) < 2.6, "{}", dp((-1, 0)));
        assert!(absf(dp((0, 0)) - 4.0) < 1e-9);
        prof::store_clear();
    }

    /// (SQ 8) A deck measured lower than its floor keeps its measured road and is drawn thinner: the lower road's
    /// clearance stays open under it. A deck with room keeps its structure's depth.
    #[test]
    fn a_measured_low_deck_is_drawn_no_deeper_than_the_room_under_it() {
        let mut p = place(false, 0.0);
        p.segs[3].depth = 4.0;
        let q = [-300.0, 0.0];
        let at = |sq: &Square, f: &str, t: P2| sq.sample(q, Some(t), f, f == "m").unwrap();
        prof::store_clear();
        let free = solve(&p, (-1, 0), &g, Opts::default());
        let dp = |sq: &Square| sq.sample_depth(q, Some([0.0, 1.0]), "m").unwrap();
        assert!(absf(dp(&free) - 4.0) < 1e-9, "{}", dp(&free));
        // measured 7 m over the street's ground, 4.5 m of clearance: 2.4 m of structure
        let ob = |r: &[prof::ObsRun]| -> Vec<Vec<f64>> { r.iter().map(|x| x.pts.iter().map(|q| g(&[*q])[0] + 7.0).collect()).collect() };
        prof::store_clear();
        let low = solve_obs(&p, (-1, 0), &g, Some(&ob), Opts::default());
        let apart = at(&low, "m", [0.0, 1.0]) - at(&low, "a", [1.0, 0.0]);
        assert!(apart < 4.5 + 4.0, "the deck follows its measurement: {}", apart);
        assert!(dp(&low) < 4.0 && dp(&low) >= crate::fitdepth::MIN_M, "{}", dp(&low));
        assert!(apart - dp(&low) >= 4.5, "{} m open under {} m of deck", apart - dp(&low), dp(&low));
        assert_ne!(free.key, low.key);
        prof::store_clear();
    }

    /// (SQ 9) A bridge that is not measured, ending on an embankment the elevation has smeared to a slope (GitHub #514): the
    /// ground is raised to the road as far as the slope goes. On ground that is level up to its ends at most half of the way.
    #[test]
    fn an_approach_on_a_smeared_slope_is_raised_as_far_as_it_goes() {
        let p = place(false, 0.0);
        let run = |low: f64| {
            // (level 60 m from the street's line; from there the ground falls to `low` under it at 32 m)
            let hill = move |q: &[P2]| -> Vec<f64> {
                q.iter().map(|a| 20.0 - low * clampf((60.0 - absf(a[1])) / 28.0, 0.0, 1.0)).collect()
            };
            prof::store_clear();
            solve(&p, (-1, 0), &hill, Opts::default())
        };
        let at = |s: &Square, y: f64| s.fill_at([-300.0, y], Some([0.0, 1.0]));
        let (hill, flat) = (run(6.0), run(0.0));
        assert!(at(&hill, 40.0) > 0.9 && at(&hill, 48.0) > 0.9 && at(&hill, -40.0) > 0.9, "{} {}", at(&hill, 40.0), at(&hill, 48.0));
        assert_eq!(at(&hill, 36.0 + FILL_BACK_M + FILL_NEAR_FADE_M + 5.0), 0.0);
        assert_eq!(hill.fill_at([-250.0, 0.0], Some([1.0, 0.0])), 0.0, "the street under it");
        assert!((40..100).step_by(4).all(|y| at(&flat, y as f64) == 0.0));
        prof::store_clear();
    }

    /// (710) Beside a bridge newer than its survey another road's own bridge, not measured: that road is raised right past
    /// its bridge's ends too, so the deck's ends are as well (a ramp in Vienna ended 3.3 m under its raised approach). Its
    /// deck farther in is not, nor an end before a wall, nor one whose road stays on the ground.
    #[test]
    fn a_deck_meets_its_approach_where_another_bridges_end_raises_it() {
        let mut p = place(false, 0.0);
        // (its deck's ends at y = +-37.8: not on a station)
        p.segs.push(seg("n|0", &[[-250.0, -900.0], [-250.0, 900.0]], 1, 1, 100.0, &[], Some((0.479, 0.521))));
        let ob = |r: &[prof::ObsRun]| -> Vec<Vec<f64>> {
            r.iter().map(|x| x.pts.iter().map(|q| if q[0] < -280.0 { g(&[*q])[0] } else { f64::NAN }).collect()).collect()
        };
        prof::store_clear();
        let s = solve_obs(&p, (-1, 0), &g, Some(&ob), Opts::default());
        let at = |y: f64| s.fill_at([-250.0, y], Some([0.0, 1.0]));
        for d in [1.0, -1.0] {
            let (end, past) = (at(d * (37.8 + 0.5)), at(d * 43.0));
            assert!(past > 0.9 && end > 0.9, "raised {past} past the deck's end, {end} at it");
            assert_eq!(at(d * 20.0), 0.0, "the deck farther in");
        }
        prof::store_clear();
        let net = net::build(&Place { segs: vec![seg("a|0", &[[0.0, 0.0], [300.0, 0.0]], 4, 0, 50.0, &[], Some((0.34, 0.66)))], ..Default::default() }, &[0]);
        let run = |w: &[f64], wall: bool| { let mut w = w.to_vec(); fill_to_decks(&net.strokes[0], 20.0, 3, &mut w, &|_e, _out| wall); w };
        // (stations 60, 80 .. 240 m; the deck from 102 to 198)
        let w = [0.2, 0.4, 0.7, 0.0, 0.0, 0.0, 0.0, 0.9, 0.3, 0.0];
        assert_eq!(run(&w, false), [0.2, 0.4, 0.7, 0.7, 0.0, 0.0, 0.9, 0.9, 0.3, 0.0]);
        assert_eq!(run(&w, true), w);
        assert_eq!(run(&[0.0, 0.0, 0.0, 1.0, 0.5, 0.0, 0.8, 0.6, 0.0, 0.0], false), [0.0, 0.0, 0.0, 1.0, 0.5, 0.0, 0.8, 0.6, 0.0, 0.0]);
    }

    /// (SQ 15) A fast road's bridge that no survey measured, on level ground: lifted for the street it crosses, its own approach
    /// comes up three quarters of the way (GitHub #511). A slow road's, back on the ground within FILL_BACK_M, all the way as before.
    #[test]
    fn a_lifted_bridge_shares_the_climb_with_its_approach() {
        // (the street under it `cut` m under the land, so the bridge's ends stand 5.6 m off the ground, or 2.7 m with a cut of 2 m)
        let run = |kmh: f64, cut: f64, under: bool| {
            let g = move |p: &[P2]| -> Vec<f64> { g(p).iter().zip(p).map(|(z, q)| if absf(q[1]) > 20.0 { z + cut } else { *z }).collect() };
            let mut p = place(false, 0.0);
            p.segs[3].kmh = kmh;
            if under { p.segs.push(seg("r|0", &[[-500.0, 50.0], [-100.0, 50.0]], 4, 2, 50.0, &[], Some((0.1, 0.9)))); }
            prof::store_clear();
            solve(&p, (-1, 0), &g, Opts::default())
        };
        let at = |s: &Square, y: f64| s.fill_at([-300.0, y], Some([0.0, 1.0]));
        let (fast, slow) = (run(100.0, 2.0, false), run(50.0, 0.0, false));
        for y in [38.0, -38.0] { assert!(absf(at(&fast, y) - FILL_LIFT_SHARE) < 0.05, "{}", at(&fast, y)); }
        assert!(at(&fast, 80.0) < at(&fast, 60.0) && at(&fast, 36.0 + 2.0 * FILL_NEAR_M + 5.0) == 0.0);
        assert_eq!(fast.fill_at([-250.0, 0.0], Some([1.0, 0.0])), 0.0, "the street under it");
        // (a ramp's bridge over its north approach: the road stays farther below that one's girders)
        let over = run(100.0, 2.0, true);
        assert!(absf(at(&over, 38.0) - FILL_LIFT_UNDER) < 0.05 && absf(at(&over, -38.0) - FILL_LIFT_SHARE) < 0.05, "{} {}", at(&over, 38.0), at(&over, -38.0));
        assert_eq!(at(&run(100.0, 0.0, false), 38.0), 0.0, "flat land: the road below is dug out instead");
        assert!(at(&slow, 38.0) > 0.9, "{}", at(&slow, 38.0));
        prof::store_clear();
    }

    /// (SQ 8, QP 12) A bridge measured on the ground of the road it crosses is newer than its survey: not measured, its
    /// floor held, and its approaches raised to it; the street under it is not. The same bridge measured 7 m up is
    /// measured, with nothing raised.
    #[test]
    fn a_bridge_newer_than_its_survey_rises_and_its_approaches_with_it() {
        let p = place(false, 0.0);
        let q = [-300.0, 0.0];
        let run = |up: f64| {
            let ob = move |r: &[prof::ObsRun]| -> Vec<Vec<f64>> { r.iter().map(|x| x.pts.iter().map(|q| g(&[*q])[0] + up).collect()).collect() };
            prof::store_clear();
            solve_obs(&p, (-1, 0), &g, Some(&ob), Opts::default())
        };
        let apart = |s: &Square| s.sample(q, Some([0.0, 1.0]), "m", true).unwrap() - s.sample(q, Some([1.0, 0.0]), "a", false).unwrap();
        let old = run(0.0);
        assert!(apart(&old) > 6.0, "{}", apart(&old));
        // (the deck ends at y = +-36)
        assert!(old.fill_at([-300.0, 45.0], Some([0.0, 1.0])) > 0.9 && old.fill_at([-300.0, -45.0], Some([0.0, 1.0])) > 0.9);
        assert_eq!(old.fill_at([-250.0, 0.0], Some([1.0, 0.0])), 0.0, "the street under it");
        assert!(pins(&old).iter().any(|l| l.feat == "m" && l.fill.iter().any(|&w| w > 0.9)));
        assert_eq!(Square::from_bytes(&old.to_bytes()).unwrap().to_bytes(), old.to_bytes());
        let new = run(7.0);
        // (measured there, 7 m up over flat ground: raised only close to its ends, not as far as an unmeasured one's)
        assert!(new.fill_at([-300.0, 40.0], Some([0.0, 1.0])) > 0.9);
        assert_eq!(new.fill_at([-300.0, 36.0 + FILL_NEAR_M + 5.0], Some([0.0, 1.0])), 0.0);
        assert!(old.fill_at([-300.0, 36.0 + 60.0], Some([0.0, 1.0])) > new.fill_at([-300.0, 36.0 + 60.0], Some([0.0, 1.0])));
        assert_eq!(new.fill_at([-250.0, 0.0], Some([1.0, 0.0])), 0.0, "the street under it");
        assert!(absf(apart(&new) - 7.0) < 0.3, "{}", apart(&new));
        assert_ne!(old.key, new.key);
        prof::store_clear();
    }

    #[test]
    fn neighbour_squares_agree_inside_their_shared_band() {
        // the bridge 100 m west of the line x = 0 between squares (-1, 0) and (0, 0): both see all of it
        let p = place(false, 200.0);
        let a = solve(&p, (-1, 0), &g, Opts::default());
        let b = solve(&p, (0, 0), &g, Opts::default());
        let (za, zb) = (a.sample([-100.0, 0.0], Some([0.0, 1.0]), "m", true).unwrap(), b.sample([-100.0, 0.0], Some([0.0, 1.0]), "m", true).unwrap());
        assert!(absf(za - zb) < 0.01, "{} {}", za, zb);
        let mut m: BTreeMap<(i64, i64), &Square> = BTreeMap::new();
        m.insert((-1, 0), &a);
        m.insert((0, 0), &b);
        let z = blend(&m, [-100.0, 0.0], Some([0.0, 1.0]), "m", true).unwrap();
        assert!(absf(z - za) < 0.01);
    }

    /// (687, tq240 S1) A road that leaves its own deck and passes under another road's deck 30 m on is the lower road of
    /// that floor inside the reach of its own deck's end: the ground there is dug to the profile all the same (the low's
    /// own weight; the kept ground's weight, hand, is 0 where a low digs), and the point just past its deck's end answers
    /// the same weight (dig_at). Before, hand
    /// took the dig away: the decks over the road followed the profile down and the road did not (2 m, railramp).
    #[test]
    fn a_low_inside_the_reach_of_the_roads_own_deck_end_is_dug() {
        // the ramp r along y = 1000 (station = x - 400): its deck 480 - 600 over the street at station 540, then on the
        // ground under the motorway m's deck at station 630
        let r = seg("r|0", &[[400.0, 1000.0], [1600.0, 1000.0]], 4, 1, 60.0, &[], Some((0.4, 0.5)));
        let s = seg("s|0", &[[940.0, 400.0], [940.0, 1600.0]], 4, 0, 50.0, &[], None);
        let mut m = seg("m|0", &[[1030.0, 400.0], [1030.0, 1600.0]], 1, 1, 100.0, &[], Some((0.45, 0.55)));
        m.cls_s = "motorway".into();
        let p = Place { segs: vec![r, s, m], ..Default::default() };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
        let st = sq.strokes.iter().find(|x| x.feature_at(630.0) == Some("r")).expect("the ramp's stroke");
        assert!(st.lows.iter().any(|&x| absf(x - 630.0) < 0.5), "lows {:?}", st.lows);
        assert!(st.hand.iter().any(|&x| absf(x - 600.0) < 0.5), "hand {:?}", st.hand);
        assert!(st.hand_w(630.0) > 0.05, "the low lies inside the deck end's reach: {} (hand_m {})", st.hand_w(630.0), st.hand_m);
        // the ramp's ground line past its deck: the dig pins_near applies, (1 - hand) * low
        let line = pins(&sq).into_iter().find(|l| l.feat == "r" && l.pts.iter().any(|q| absf(q[0] - 1030.0) < 1.5))
            .expect("the ramp's ground under the motorway");
        let mut seen = 0;
        for (i, q) in line.pts.iter().enumerate() {
            let dig = (1.0 - line.hand[i]) * line.low[i];
            assert!(absf(dig - st.dig_w(q[0] - 400.0)) < 1e-9, "x {}", q[0]);
            if absf(q[0] - 1030.0) < 1.5 { seen += 1; assert!(dig > 0.99, "x {}: dig {} (hand {} low {})", q[0], dig, line.hand[i], line.low[i]); }
            // (and where no low reaches, the plans' ground is kept round the deck end as before)
            if line.low[i] == 0.0 { assert!(absf(line.hand[i] - st.hand_w(q[0] - 400.0)) < 1e-9); }
        }
        assert!(seen > 0);
        // just past the deck's end (0.5 m: chain_heights' read point), along the ramp: the same weight; across it: none
        let e = [1000.5, 1000.0];
        assert!(absf(sq.dig_at(e, Some([1.0, 0.0])) - st.dig_w(600.5)) < 1e-9);
        assert!(sq.dig_at(e, Some([1.0, 0.0])) > 0.05 && sq.dig_at(e, Some([1.0, 0.0])) < 0.99);
        assert_eq!(sq.dig_at(e, Some([0.0, 1.0])), 0.0);
        assert!(sq.dig_at([1030.0, 1000.0], Some([1.0, 0.0])) > 0.99);
        // (the street over which the ramp is the upper road: its own low, as ever)
        assert!(sq.dig_at([940.0, 1000.0], Some([0.0, 1.0])) > 0.99);
        assert_eq!(sq.dig_at([400.0, 400.0], None), 0.0);
    }

    /// (688, tq240) A deck end at a tunnel's mouth keeps the plans' ground round it (keep) even where a low digs: there
    /// the plans' ground is the hillside the portal is cut into. 687 gave every low the dig inside a deck end's reach:
    /// a ramp beside a bridge-to-tunnel joint was dug 4.8 m into the portal's face. Here the ramp r runs on the ground
    /// under the motorway m's deck (station 470), over a short deck (480 - 492) and straight into a tunnel: the dig at
    /// 470 is (1 - keep) * low (689: pins' low, hand 0 there); the deck end not at a mouth (480) gives no keep.
    #[test]
    fn a_deck_end_at_a_tunnels_mouth_keeps_the_ground_a_low_beside_it_would_dig() {
        let mut r = seg("r|0", &[[400.0, 1000.0], [1600.0, 1000.0]], 4, 1, 60.0, &[], Some((0.4, 0.41)));
        r.tunnel = vec![(0.41, 0.6)];
        r.level = vec![(0.4, 0.41, 1.0), (0.41, 0.6, -1.0)];
        let mut m = seg("m|0", &[[870.0, 400.0], [870.0, 1600.0]], 1, 1, 100.0, &[], Some((0.45, 0.55)));
        m.cls_s = "motorway".into();
        let p = Place { segs: vec![r, m], ..Default::default() };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
        let st = sq.strokes.iter().find(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        assert!(st.lows.iter().any(|&x| absf(x - 470.0) < 0.5), "lows {:?}", st.lows);
        assert!(st.keep.iter().any(|&x| absf(x - 492.0) < 0.5) && !st.keep.iter().any(|&x| absf(x - 480.0) < 0.5), "keep {:?} hand {:?}", st.keep, st.hand);
        assert!(st.keep_w(470.0) > 0.05, "keep_w {} (hand_m {})", st.keep_w(470.0), st.hand_m);
        let line = pins(&sq).into_iter().find(|l| l.feat == "r" && l.pts.iter().any(|q| absf(q[0] - 870.0) < 1.5))
            .expect("the ramp's ground under the motorway");
        let mut seen = 0;
        for (i, q) in line.pts.iter().enumerate() {
            let x = q[0] - 400.0;
            assert!(absf((1.0 - line.hand[i]) * line.low[i] - st.dig_w(x)) < 1e-9, "station {}", x);
            // (689: hand is 0 where a low digs; low is the dig's weight, dig_w, the keep already in it)
            if line.low[i] > 0.0 { assert!(line.hand[i] == 0.0 && absf(line.low[i] - st.dig_w(x)) < 1e-9, "station {}: hand {} low {}", x, line.hand[i], line.low[i]); }
            if absf(x - 470.0) < 1.5 { seen += 1; assert!(st.dig_w(x) < st.low_w(x) - 0.05 && line.low[i] > 0.0, "station {}: low {} low_w {}", x, line.low[i], st.low_w(x)); }
        }
        assert!(seen > 0);
        // (the square's bytes carry keep)
        let back = Square::from_bytes(&sq.to_bytes()).unwrap();
        assert_eq!(back.strokes.iter().map(|x| x.keep.clone()).collect::<Vec<_>>(), sq.strokes.iter().map(|x| x.keep.clone()).collect::<Vec<_>>());
    }

    /// (T1, 631) With the tunnel record a street on the ground over a tunnel holds a floor; a deck over it does not (a
    /// covered roadway, T4: its floor moved Seal Beach's connector decks onto each other).
    #[test]
    fn with_the_record_a_street_over_a_tunnel_holds_a_floor_and_a_deck_does_not() {
        let floors = |deck: bool| {
            let up = seg("m|0", &[[-300.0, 0.0], [300.0, 0.0]], 1, 1, 100.0, &[], if deck { Some((1.0 / 3.0, 2.0 / 3.0)) } else { None });
            let mut lo = seg("s|0", &[[0.0, -300.0], [0.0, 300.0]], 4, 0, 50.0, &[], None);
            lo.tunnel = vec![(0.4, 0.6)];
            lo.level = vec![(0.4, 0.6, -1.0)];
            let p = Place { segs: vec![up, lo], ..Default::default() };
            let order: Vec<usize> = (0..p.segs.len()).collect();
            net::build_opts(&p, &order, Opts { tunnels: true, ..Default::default() }).crossings.iter().filter(|c| !c.along).count()
        };
        assert_eq!(floors(false), 1);
        assert_eq!(floors(true), 0);
    }

    /// (T1, 631) The record's portals are where the profile digs the approach to its floor (lows: pins_near lowers the
    /// plans' ground there), not where the plans' own ground is kept (hand): kept, the hand-over lifted the tunnel onto
    /// the plans' approach and the streets over it lost their floors (Moscow's Garden Ring).
    #[test]
    fn a_tunnels_portals_dig_the_approach() {
        let mut t = seg("t|0", &[[100.0, 1000.0], [1900.0, 1000.0]], 4, 0, 60.0, &[], None);
        t.tunnel = vec![(0.4, 0.6)];
        t.level = vec![(0.4, 0.6, -1.0)];
        let p = Place { segs: vec![t], ..Default::default() };
        let hill = |pts: &[P2]| -> Vec<f64> { pts.iter().map(|q| 10.0 + (40.0 - 0.2 * absf(q[0] - 1000.0)).max(0.0)).collect() };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &hill, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|s| !s.tun.is_empty()).expect("a tunnel record");
        let mouths: Vec<f64> = st.mouths();
        assert!(!mouths.is_empty(), "{:?}", st.tun);
        for m in mouths {
            assert!(st.mlows.iter().any(|&x| absf(x - m) < 1e-9), "{} not in mlows {:?}", m, st.mlows);
            assert!(!st.hand.iter().any(|&x| absf(x - m) < 1e-9), "{} in hand {:?}", m, st.hand);
        }
    }

    /// (694) legacy_weights over a pin line: one flag per question (PinRaw::qs).
    fn leg(l: &PinRaw, flags: &[bool]) -> (Vec<f64>, Vec<f64>) {
        let tuns: Vec<LegTun> = l.tuns.iter().map(|u| LegTun { face: u.face, q: u.q, dt: &u.dt, dm: [&u.dm[0], &u.dm[1]], dx: [&u.dx[0], &u.dx[1]] }).collect();
        let cases: Vec<KeepCase> = l.kcs.iter().map(|k| k.case.clone()).collect();
        let kws: Vec<&[f64]> = l.kcs.iter().map(|k| k.kw.as_slice()).collect();
        // (through the blob, as Python hands it back)
        let (qs, cases2) = legacy_unblob(&legacy_blob(&l.qs, &cases)).expect("the blob reads back");
        assert!(qs == l.qs && cases2 == cases);
        legacy_weights(&l.wf, &l.dbase, l.hand_m, &tuns, &qs, flags, &cases2, &kws)
    }
    fn none(l: &PinRaw) -> Vec<bool> { vec![false; l.qs.len()] }
    fn all(l: &PinRaw) -> Vec<bool> { vec![true; l.qs.len()] }

    /// (637, T1 r5) Legacy per tunnel: none flagged gives the line's own weights and lows bit for bit, all flagged the
    /// line as without the record (every tunnel's fade, no record mouth among the lows), and one flagged keeps the other
    /// tunnel's mouth dug and unfaded (a fallback beside a record-built mouth no longer takes that mouth's dig away).
    #[test]
    fn legacy_is_chosen_per_tunnel() {
        let mut t = seg("t|0", &[[100.0, 1000.0], [1900.0, 1000.0]], 4, 0, 60.0, &[], None);
        t.tunnel = vec![(0.3, 0.4), (0.6, 0.7)];
        t.level = vec![(0.3, 0.4, -1.0), (0.6, 0.7, -1.0)];
        let p = Place { segs: vec![t], ..Default::default() };
        let hill = |pts: &[P2]| -> Vec<f64> { pts.iter().map(|q| 10.0 + (30.0 - 0.25 * absf(q[0] - 730.0)).max(0.0) + (30.0 - 0.25 * absf(q[0] - 1270.0)).max(0.0)).collect() };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &hill, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|s| !s.tun.is_empty()).expect("a tunnel record");
        let mouths: Vec<f64> = st.mouths();
        assert!(mouths.len() >= 2, "{:?}", st.tun);
        let lines = pins(&sq);
        let (mut seen_both, mut dug) = (false, 0);
        for l in &lines {
            assert_eq!(l.wf.len(), l.pts.len());
            if l.tuns.len() < 2 { continue; }
            seen_both = true;
            let dts: Vec<&[f64]> = l.tuns.iter().map(|u| u.dt.as_slice()).collect();
            let dms: Vec<Vec<f64>> = l.tuns.iter().map(|u| (0..u.dt.len()).map(|i| u.dm[0][i].min(u.dm[1][i])).collect()).collect();
            assert_eq!(l.qs.len(), 2, "(695) two ranges, one question each: {:?}", l.qs);
            let (w0, low0) = leg(l, &none(l));
            for i in 0..w0.len() {
                assert_eq!(w0[i].to_bits(), l.w[i].to_bits(), "w at {}", i);
                assert_eq!(low0[i].to_bits(), l.low[i].to_bits(), "low at {}", i);
            }
            let (w1, low1) = leg(l, &all(l));
            for i in 0..w1.len() {
                let dt = dts[0][i].min(dts[1][i]);
                assert_eq!(w1[i].to_bits(), (l.wf[i] * smooth(dt / TUNNEL_FADE_M)).to_bits());
                let want = if l.dbase[i].is_finite() { smooth(1.0 - l.dbase[i] / l.hand_m.max(1.0)) } else { 0.0 };
                assert_eq!(low1[i].to_bits(), want.to_bits());
            }
            // the second tunnel left off the record: round the first one's mouths the line is still dug, unfaded
            let (w2, low2) = leg(l, &(0..l.qs.len()).map(|q| l.tuns[1].q.contains(&q)).collect::<Vec<bool>>());
            for i in 0..w2.len() {
                if dms[0][i] < 1.0 && dts[1][i] > TUNNEL_FADE_M {
                    assert!(low2[i] > 0.99 && w2[i] == l.wf[i], "at {}: low {} w {} wf {}", i, low2[i], w2[i], l.wf[i]);
                    dug += 1;
                }
                assert!(w2[i] <= l.wf[i] && low2[i] <= low0[i] + 1e-12);
            }
        }
        assert!(seen_both, "no pin line sees both tunnels");
        assert!(dug > 0, "no point by the first tunnel's mouth");
    }

    /// (689) The ramp r of 688's test with the record on and its own tunnel's mouth 2.6 m past its deck's end (494.6):
    /// the deck end keeps (keep_ends: its own mouth within SUP_TOL_M) and the portal's own approach cut is dug whole
    /// (dig_w = max(kept base, mouth)); 688 scaled the mouth's dig by the keep too (99 % of it gone 2.6 m from a deck end).
    /// pins' line carries it (hand 0, low the dig weight) and legacy_weights with nothing flagged is that line's, bit for bit.
    fn gap_place(deck1: f64, gap: f64) -> Place {
        let mut r = seg("r|0", &[[400.0, 1000.0], [1600.0, 1000.0]], 4, 1, 60.0, &[], Some((0.4, deck1 / 1200.0)));
        let t0 = (deck1 + gap) / 1200.0;
        r.tunnel = vec![(t0, 0.6)];
        r.level = vec![(0.4, deck1 / 1200.0, 1.0), (t0, 0.6, -1.0)];
        let mut m = seg("m|0", &[[870.0, 400.0], [870.0, 1600.0]], 1, 1, 100.0, &[], Some((0.45, 0.55)));
        m.cls_s = "motorway".into();
        Place { segs: vec![r, m], ..Default::default() }
    }
    fn gap_hill(pts: &[P2]) -> Vec<f64> {
        pts.iter().map(|q| 50.0 + clampf(0.75 * (q[0] - 890.0), 0.0, 30.0) - clampf(0.75 * (q[0] - 1120.0), 0.0, 30.0)).collect()
    }

    #[test]
    fn a_deck_end_2_6_m_before_its_own_tunnels_mouth_keeps_and_the_portals_cut_is_dug() {
        prof::store_clear();
        let sq = solve(&gap_place(492.0, 2.6), (0, 0), &gap_hill, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        let mouths = st.mouths();
        let m = *mouths.iter().find(|&&x| absf(x - 494.6) < 0.5).unwrap_or_else(|| panic!("mouths {:?} tun {:?}", mouths, st.tun));
        assert!(st.mlows.iter().any(|&x| absf(x - m) < 1e-9), "mlows {:?}", st.mlows);
        assert!(st.keep.iter().any(|&x| absf(x - 492.0) < 0.5), "keep {:?} hand {:?}", st.keep, st.hand);
        // (688's dig there: the case Codex r240c found)
        assert!((1.0 - st.keep_w(m)) * st.low_w(m) < 0.5, "keep_w {} low_w {}", st.keep_w(m), st.low_w(m));
        assert!(st.dig_w(m) > 0.99, "dig_w {}", st.dig_w(m));
        for x in [m - 10.0, m - 5.0, m] { assert!(st.dig_w(x) >= st.low_parts_w(x).1 && st.low_parts_w(x).1 > 0.5, "station {}", x); }
        // (the crossing low at 470 is still kept: its dig is the base's, scaled)
        assert!(st.low_parts_w(470.0).0 > 0.99 && st.dig_w(470.0) < 0.99, "dig_w(470) {}", st.dig_w(470.0));
        let mut seen = 0;
        for l in pins(&sq).into_iter().filter(|l| l.feat == "r") {
            for k in &l.kcs { assert_eq!(k.kw.len(), l.pts.len()); }
            for (i, q) in l.pts.iter().enumerate() {
                let x = q[0] - 400.0;
                if l.low[i] > 0.0 { assert!(l.hand[i] == 0.0 && absf(l.low[i] - st.dig_w(x)) < 1e-9, "station {}", x); }
                if absf(x - m) < 1.0 { seen += 1; assert!(l.low[i] > 0.99, "station {}: low {}", x, l.low[i]); }
            }
            let (w0, low0) = leg(&l, &none(&l));
            for i in 0..w0.len() {
                assert_eq!(w0[i].to_bits(), l.w[i].to_bits(), "w at {}", i);
                assert_eq!(low0[i].to_bits(), l.low[i].to_bits(), "low at {}", i);
            }
        }
        assert!(seen > 0, "no pin point at the mouth");
    }

    /// (689) A square's bytes and key do not depend on what the process solved before (the QP store warm or cold): 688's
    /// json carried the store's counters (solves, reused), so the same square differed cold and warm.
    #[test]
    fn a_square_is_the_same_cold_and_warm() {
        let p = gap_place(492.0, 2.6);
        prof::store_clear();
        let a = solve(&p, (0, 0), &gap_hill, Opts { tunnels: true, ..Default::default() });
        let b = solve(&p, (0, 0), &gap_hill, Opts { tunnels: true, ..Default::default() });
        assert_eq!(a.key, b.key);
        assert!(a.to_bytes() == b.to_bytes());
        assert!(a.strokes.iter().any(|x| !x.keep.is_empty()));
    }

    /// (695, tq259: rule P's outward move shelved) A portal is the mapped end however deep the ground outside it: the
    /// mapped end 6 m past the deck's end (494) keeps nothing, with the record as without, flagged or not.
    #[test]
    fn a_mouth_6_m_past_a_deck_end_keeps_nothing_whatever_the_ground() {
        let cliff = |pts: &[P2]| -> Vec<f64> {
            pts.iter().map(|q| if q[0] > 893.0 && q[0] < 1120.0 { 250.0 } else { 50.0 }).collect()
        };
        for tunnels in [true, false] {
            prof::store_clear();
            let sq = solve(&gap_place(494.0, 6.0), (0, 0), &cliff, Opts { tunnels, ..Default::default() });
            let st = sq.strokes.iter().find(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
            if tunnels { assert!(st.mouths().iter().any(|&x| absf(x - 500.0) < 1e-6) && !st.mouths().iter().any(|&x| x < 499.0), "mouths {:?}", st.mouths()); }
            assert!(st.keep.is_empty(), "keep {:?}", st.keep);
            assert!(!st.kcases.iter().any(|c| c.active(&|_| true)), "kcases {:?}", st.kcases);
        }
    }

    /// (695, tq259, Codex r238c #1) ONE END RECORD. Two tunnels of one road 16 m apart under deep ground: each portal
    /// is at its mapped end and names its own tunnel's end, for every reader: the portal Python gets (tunnel_mouths'
    /// owner: the feature and that mapped end's point), the pin lines' mouth distances (dm) and so legacy_weights, and
    /// the bytes. One legacy question per tunnel (tq[r][0] == tq[r][1]), the two tunnels' apart.
    #[test]
    fn a_portals_owner_point_is_the_mapped_vertex_not_the_knots_chord() {
        // (695, tq259 own pass) a tunnel ending at a 60 degree corner of its way: the squares' knots (h apart) cut the
        // corner, so the portal's point on their chord lies off the map vertex Python's part ends at; tunnelrec._ends
        // matches the owner point within OWN_M (1 m), so the owner point must be the vertex itself (tpts, exact),
        // through the bytes too
        let (c, sn) = (0.5f64, 0.866_025_403_784_438_6f64);
        let v = [602.5, 1000.0];
        let mut t = seg("t|0", &[[100.0, 1000.0], v, [v[0] + 800.0 * c, v[1] + 800.0 * sn]], 4, 0, 60.0, &[], None);
        let len = 502.5 + 800.0;
        t.tunnel = vec![(300.0 / len, 502.5 / len)];
        t.level = vec![(300.0 / len, 502.5 / len, -1.0)];
        let p = Place { segs: vec![t], ..Default::default() };
        let flat = |pts: &[P2]| -> Vec<f64> { vec![50.0; pts.len()] };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &flat, Opts { tunnels: true, ..Default::default() });
        let pm = sq.tunnel_mouths();
        let hi = pm.iter().find(|m| absf(m.5.p[0] - v[0]) < 5.0 && absf(m.5.p[1] - v[1]) < 5.0).unwrap_or_else(|| panic!("no portal near the corner: {:?}", pm));
        assert!(absf(hi.5.p[0] - v[0]) < 1e-6 && absf(hi.5.p[1] - v[1]) < 1e-6, "owner {:?}, vertex {:?}, chord point {:?}", hi.5.p, v, hi.0);
        let back = Square::from_bytes(&sq.to_bytes()).unwrap();
        let pb = back.tunnel_mouths();
        assert_eq!(format!("{:?}", pb), format!("{:?}", pm));
        // (the bytes refuse end points that do not pair with the questions)
        let mut bad = sq.clone();
        let k = bad.strokes.iter().position(|s| !s.tpts.is_empty()).unwrap();
        bad.strokes[k].tpts.push([[0.0, 0.0], [0.0, 0.0]]);
        assert!(Square::from_bytes(&bad.to_bytes()).is_err());
        // (Codex r259-roadfix #3) no end points with questions (the chord's owner would come back) and two questions
        // for one range are refused too; the producer's own bytes read back
        let mut bad = sq.clone();
        bad.strokes[k].tpts.clear();
        assert!(!bad.strokes[k].tq.is_empty() && Square::from_bytes(&bad.to_bytes()).is_err());
        let mut bad = sq.clone();
        bad.strokes[k].tq[0][1].p[0] += 1e-9;
        assert!(Square::from_bytes(&bad.to_bytes()).is_err());
        let mut bad = sq.clone();
        bad.strokes[k].tq[0][1].feat.push('x');
        assert!(Square::from_bytes(&bad.to_bytes()).is_err());
        assert!(Square::from_bytes(&sq.to_bytes()).is_ok());
    }

    /// (695, tq259, Codex r259-roadfix #1) The corner fixture's map vertex reads its own stroke: tunnel_at and sample
    /// (non-deck) match within ROAD_MATCH_M of the line's envelope between two knots (project_env), not of the knots'
    /// chord, which lies over ROAD_MATCH_M off the vertex there (694: None, the network fell back as "unmatched"); and
    /// the outer portal there is exported by the square holding its exact point (the part end), not the chord's.
    #[test]
    fn a_corner_vertex_is_on_its_own_stroke_and_its_portal_in_its_own_square() {
        let (c, sn) = (0.5f64, 0.866_025_403_784_438_6f64);
        // (the vertex 0.4 m under the square's north edge: the chord through the corner runs inside the turn, north of it)
        let v = [602.5, 1999.6];
        let mut t = seg("t|0", &[[100.0, v[1]], v, [v[0] + 800.0 * c, v[1] + 800.0 * sn]], 4, 0, 60.0, &[], None);
        let len = 502.5 + 800.0;
        t.tunnel = vec![(300.0 / len, 502.5 / len)];
        t.level = vec![(300.0 / len, 502.5 / len, -1.0)];
        let p = Place { segs: vec![t], ..Default::default() };
        let flat = |pts: &[P2]| -> Vec<f64> { vec![50.0; pts.len()] };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &flat, Opts { tunnels: true, ..Default::default() });
        prof::store_clear();
        let up = solve(&p, (0, 1), &flat, Opts { tunnels: true, ..Default::default() });
        // (the chord is over ROAD_MATCH_M off the vertex: the old test refused it)
        let k = sq.strokes.iter().position(|s| !s.tun.is_empty()).expect("the tunnel's stroke");
        let (_s, d, _t, g) = sq.strokes[k].project_env(v);
        assert!(d > ROAD_MATCH_M && g <= ROAD_MATCH_M, "chord offset {}, envelope gap {}", d, g);
        assert!(sq.tunnel_at(v, None, "t").is_some(), "tunnel_at at the corner vertex");
        assert!(sq.sample(v, None, "t", false).map(|z| z.is_finite()).unwrap_or(false), "sample at the corner vertex");
        // (a point 1.5 m off the envelope on the outside of the turn is still no match: the slack is the envelope's only)
        assert!(sq.tunnel_at([v[0], v[1] - 2.0 - d], None, "t").is_none());
        let own = |s: &Square| s.tunnel_mouths().into_iter()
            .filter(|m| !m.6 && absf(m.5.p[0] - v[0]) < 1e-6 && absf(m.5.p[1] - v[1]) < 1e-6).collect::<Vec<_>>();
        let (a, b) = (own(&sq), own(&up));
        assert_eq!((a.len(), b.len()), (1, 0), "the portal in the square of its exact point only: {:?} / {:?}", a, b);
        assert!(a[0].0[1] >= 2000.0, "the fixture's chord point lies in the next square: {:?}", a[0].0);
    }

    /// (695, tq259, Codex r259c-roadfix #3) A part's end vertex at a 120 degree turn halfway between two knots 5 m
    /// apart along the line: inside the envelope (g 0), 2.17 m off the chord, the chord 60 degrees off the part's end
    /// tangent (|dot| 0.5 < MATCH_COS: refused, the network "unmatched"). Read as the corner it is: accepted on either
    /// leg's tangent, refused across both, its station the knot's + 2.5 m (here the chord's foot too; a corner 1.5 m
    /// past a knot: the chord's foot is the knot, the corner's station 1.5 m on); a match within ROAD_MATCH_M of the
    /// chord reads as before (the chord's station and tangent only).
    #[test]
    fn a_corner_between_two_knots_takes_its_station_and_tangent_from_the_legs() {
        use crate::tunnel::{End, Run};
        let (c, sn) = (-0.5f64, 0.866_025_403_784_438_6f64);
        let v = [12.5, 0.0];
        let b = [v[0] + 2.5 * c, v[1] + 2.5 * sn];
        let far = [b[0] + 5.0 * c, b[1] + 5.0 * sn];
        let run = |s0: f64, s1: f64, kind: u8| Run { s0, s1, kind, mouth0: false, mouth1: false, cmin: 9.0, hole0: 0.0, hole1: 0.0,
                                                    own0: End { range: 0, hi: false, inner: false }, own1: End { range: 0, hi: true, inner: false } };
        let st = SqStroke { uid: 7, s: vec![0.0, 5.0, 10.0, 15.0, 20.0], pts: vec![[0.0, 0.0], [5.0, 0.0], [10.0, 0.0], b, far],
                            z: vec![0.0, 5.0, 10.0, 15.0, 20.0], half: vec![3.5; 5], feats: vec![(0.0, 12.5, "a".into()), (12.5, 20.0, "b".into())],
                            tun: vec![run(0.0, 12.0, 2), run(12.0, 20.0, 1)], ..Default::default() };
        let (s, d, _t, g) = st.project_env(v);
        assert!(d > 2.0 && g.abs() < 1e-9 && (s - 12.5).abs() < 1e-9, "chord offset {}, envelope gap {}, chord station {}", d, g, s);
        assert!(absf(dot([1.0, 0.0], _t)) < MATCH_COS, "the chord is 60 degrees off the end tangent");
        let (sc, la, lb) = st.corner(v).unwrap();
        assert!((sc - 12.5).abs() < 1e-12 && la == Some([1.0, 0.0]) && lb.is_some(), "{} {:?} {:?}", sc, la, lb);
        let mut sq = Square { strokes: vec![st], ..Default::default() };
        sq.index();
        // the part ending at the vertex along the incoming leg, the one leaving it along the outgoing leg
        assert_eq!(sq.tunnel_at(v, Some([1.0, 0.0]), "a").map(|x| x.0), Some(1), "refused on the chord's tangent before");
        assert_eq!(sq.tunnel_at(v, Some([c, sn]), "b").map(|x| x.0), Some(1));
        assert!((sq.sample(v, Some([1.0, 0.0]), "a", false).unwrap() - 12.5).abs() < 1e-9, "the height at the corner's station");
        // (at this turn the chord and the two legs lie 60 degrees apart: every direction is within 45 of one; the gate
        // itself: neither the chord nor a leg within MATCH_COS: refused; a leg under CORNER_LEG_M has no say)
        assert!(!tangent_ok([0.0, 1.0], [1.0, 0.0], Some((Some([1.0, 0.0]), None))));
        assert!(tangent_ok([0.0, 1.0], [1.0, 0.0], Some((None, Some([c, sn])))) && !tangent_ok([0.0, 1.0], [1.0, 0.0], None));
        // on a straight stretch (within ROAD_MATCH_M of the chord) nothing changed: the chord's station and tangent
        assert_eq!(sq.tunnel_at([7.0, 0.4], Some([1.0, 0.0]), "a").map(|x| x.0), Some(2));
        assert!((sq.sample([7.0, 0.4], Some([1.0, 0.0]), "a", false).unwrap() - 7.0).abs() < 1e-12);
        assert!(sq.tunnel_at([7.0, 0.4], Some([0.0, 1.0]), "a").is_none());
        // a deck's match stays the chord's (MATCH_M, no corner rule)
        assert!(sq.sample(v, Some([1.0, 0.0]), "a", true).is_none());
        // the station: a corner 1.5 m past the knot at 10 (3.5 m before the next): the chord's foot is the knot (10)
        let v2 = [11.5, 0.0];
        let b2 = [v2[0] + 3.5 * c, v2[1] + 3.5 * sn];
        let st2 = SqStroke { uid: 8, s: vec![0.0, 5.0, 10.0, 15.0], pts: vec![[0.0, 0.0], [5.0, 0.0], [10.0, 0.0], b2],
                             z: vec![0.0, 5.0, 10.0, 15.0], half: vec![3.5; 4], feats: vec![(0.0, 15.0, "a".into())], ..Default::default() };
        let (s, d, _t, g) = st2.project_env(v2);
        assert!(d > ROAD_MATCH_M && g <= 0.0 && (s - 10.0).abs() < 1e-12, "{} {} {}", d, g, s);
        let mut sq2 = Square { strokes: vec![st2], ..Default::default() };
        sq2.index();
        assert!((sq2.sample(v2, Some([1.0, 0.0]), "a", false).unwrap() - 11.5).abs() < 1e-9, "the corner's own station");
    }

    /// (695, tq259, Codex r259-roadfix #2) A station between two runs of one range reads the record's answer: a gap's
    /// next to a gap (past a covered run's last station is daylight: 694 read 255 and Python filled it with the covered
    /// kind, a covered sliver past the portal on the gap's side), the earlier run's between two covered ones, 255 between
    /// two ranges or off them; a run's own stations (a shared end the first run's) as before.
    #[test]
    fn a_vertex_between_a_portal_and_its_gap_reads_the_gap() {
        use crate::tunnel::{End, Run};
        let run = |s0: f64, s1: f64, kind: u8, range: usize| Run { s0, s1, kind, mouth0: false, mouth1: false, cmin: kind as f64,
                                                                  hole0: 0.0, hole1: 0.0, own0: End { range, hi: false, inner: false },
                                                                  own1: End { range, hi: true, inner: false } };
        let st = SqStroke { tun: vec![run(10.0, 95.0, 2, 0), run(100.0, 150.0, 0, 0), run(155.0, 200.0, 1, 0),
                                      run(203.0, 240.0, 2, 0), run(300.0, 320.0, 2, 1)], ..Default::default() };
        let k = |s: f64| st.run_at(s).0;
        assert_eq!((k(95.0), k(99.0), k(100.0), k(152.0), k(156.0)), (2, 0, 0, 0, 1));
        assert_eq!((k(201.0), k(203.0), k(260.0), k(5.0), k(330.0), k(310.0)), (1, 2, 255, 255, 255, 2));
        assert_eq!(st.run_at(99.0).1, 0.0);
    }

    #[test]
    fn a_portal_names_its_own_tunnels_end_for_every_reader() {
        let mut t = seg("t|0", &[[100.0, 1000.0], [1900.0, 1000.0]], 4, 0, 60.0, &[], None);
        t.tunnel = vec![(500.0 / 1800.0, 600.0 / 1800.0), (616.0 / 1800.0, 800.0 / 1800.0)];
        t.level = vec![(500.0 / 1800.0, 600.0 / 1800.0, -1.0), (616.0 / 1800.0, 800.0 / 1800.0, -1.0)];
        let p = Place { segs: vec![t], ..Default::default() };
        let cliff = |pts: &[P2]| -> Vec<f64> { pts.iter().map(|q| if q[0] > 590.0 && q[0] < 912.0 { 80.0 } else { 50.0 }).collect() };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &cliff, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|s| !s.tun.is_empty()).expect("a tunnel record");
        assert_eq!(st.tq.len(), 2, "sup {:?}", st.sup);
        assert!(st.tq.iter().all(|q| q[0] == q[1]) && st.tq[0][0] != st.tq[1][0], "tq {:?}", st.tq);
        let end = st.tun.iter().flat_map(|r| r.mouths()).find(|m| absf(m.0 - 600.0) < 1e-6).unwrap_or_else(|| panic!("no portal at the mapped end: tun {:?}", st.tun));
        assert_eq!(end.2, crate::tunnel::End { range: 0, hi: true, inner: false });
        // (the invariant over the whole square: every run end's owner is a range of its stroke, every portal that is
        // no inner one at its range's mapped end; mlows are the mouths)
        for s in &sq.strokes {
            let tun: Vec<(f64, f64)> = s.sup.iter().filter(|u| u.2 == SUP_TUNNEL).map(|u| (u.0, u.1)).collect();
            for r in &s.tun {
                for o in [r.own0, r.own1] { assert!(o.range < s.tq.len() && o.range < tun.len(), "{:?}", r); }
                for (x, _, o, _) in r.mouths() { if !o.inner { assert_eq!(x, if o.hi { tun[o.range].1 } else { tun[o.range].0 }, "{:?}", r); } }
            }
            let mut m = s.mouths();
            m.sort_by(|a, b| a.total_cmp(b));
            assert_eq!(m, s.mlows);
        }
        // (Python's portals: four, each its own owner: feature t, the owner's point the portal's own)
        let pm = sq.tunnel_mouths();
        assert_eq!(pm.len(), 4, "{:?}", pm);
        for m in &pm { assert!(m.5.feat == "t" && absf(m.5.p[0] - m.0[0]) < 1e-9 && absf(m.5.p[1] - m.0[1]) < 1e-9 && !m.6, "{:?}", m); }
        for x in [600.0, 700.0, 716.0, 900.0] { assert!(pm.iter().any(|m| absf(m.0[0] - x) < 1e-6), "{} in {:?}", x, pm); }
        let mut seen = 0;
        for l in pins(&sq).into_iter().filter(|l| l.feat == "t") {
            assert_eq!(l.tuns.len(), 2);
            for (i, q) in l.pts.iter().enumerate() {
                let s = q[0] - 100.0;
                assert!(absf(l.tuns[0].dm[1][i] - absf(s - 600.0)) < 1e-6, "station {}: {}", s, l.tuns[0].dm[1][i]);
                assert!(absf(l.tuns[1].dm[0][i] - absf(s - 616.0)) < 1e-6, "station {}: {}", s, l.tuns[1].dm[0][i]);
                seen += 1;
            }
        }
        assert!(seen > 0);
        let back = Square::from_bytes(&sq.to_bytes()).unwrap();
        assert!(back.strokes.iter().zip(&sq.strokes).all(|(a, b)| a.tun == b.tun) && back.to_bytes() == sq.to_bytes());
        // (a run owner naming a range the stroke does not have is refused: the bytes re-summed, as a writer's bug would be)
        let mut bad = sq.clone();
        let k = bad.strokes.iter().position(|s| !s.tun.is_empty()).unwrap();
        bad.strokes[k].tun[0].own0.range = 2;
        assert!(Square::from_bytes(&bad.to_bytes()).is_err());
    }

    /// (tq255, Codex r238a #3) A crossing low at the very station of a record mouth stays a crossing low: 689-692 told the
    /// two apart by station, so it was taken for the mouth (its dig the mouth's, gone with a legacy flag) and the base
    /// lows (low_parts_w's, pins' dbase) never saw it. (694, tq257, Codex r238b #4) Which list holds it is the support
    /// under it, never the mouth: here the mouth is the range's own end, so a crossing there lies over SUP_TUNNEL (only
    /// with the record) and goes with that end (dx, not dbase); one 1 m short of it lies on the ground: dbase.
    #[test]
    fn a_crossing_low_at_a_record_mouths_station_stays_a_crossing_low() {
        prof::store_clear();
        let mut sq = solve(&gap_place(492.0, 2.6), (0, 0), &gap_hill, Opts { tunnels: true, ..Default::default() });
        let k = sq.strokes.iter().position(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        let m = *sq.strokes[k].mouths().iter().find(|&&x| absf(x - 494.6) < 0.5).expect("the mouth");
        let g = m - 1.0;
        let tr = sq.strokes[k].sup.iter().filter(|u| u.2 == SUP_TUNNEL).position(|u| m >= u.0 && m <= u.1).expect("the mouth on its range");
        assert!(!sq.strokes[k].sup.iter().any(|u| g >= u.0 && g <= u.1), "{} on a structure {:?}", g, sq.strokes[k].sup);
        // (lower roads crossing at the mouth's own station and 1 m short of it: crossing lows, as solve's crossings loop
        // pushes them)
        for x in [m, g] { sq.strokes[k].lows.push(x); }
        sq.strokes[k].lows.sort_by(|a, b| a.total_cmp(b));
        assert_eq!(sq.strokes[k].low_parts_w(m).0, 1.0, "lows {:?}", sq.strokes[k].lows);
        let mut seen = 0;
        for l in pins(&sq).into_iter().filter(|l| l.feat == "r") {
            let u = &l.tuns[tr];
            let (a, b) = { let r = sq.strokes[k].sup.iter().filter(|u| u.2 == SUP_TUNNEL).nth(tr).unwrap(); (r.0, r.1) };
            let e = (absf(m - a) > absf(m - b)) as usize;
            for i in 0..l.pts.len() {
                let x = l.pts[i][0] - 400.0;
                if absf(x - m) < 20.0 { seen += 1; }
                assert!(l.dbase[i] <= absf(x - g) + 1e-9, "station {}: dbase {}", x, l.dbase[i]);
                assert!(u.dx[e][i] <= absf(x - m) + 1e-9, "station {}: dx {}", x, u.dx[e][i]);
                assert!(u.dx[1 - e][i] == f64::INFINITY, "station {}: other end's dx {}", x, u.dx[1 - e][i]);
            }
        }
        assert!(seen > 0, "no pin point near the mouth");
    }

    /// (694, tq257, Codex r238b #4) A ground road crossing over a tagged tunnel a few m inside its range makes the tunnel
    /// road a crossing low only with the record (net: a low over SUP_TUNNEL needs Opts.tunnels; the recordless solve
    /// skips that crossing). It belongs to the nearer end of that range: none flagged, the line's own low bit for bit;
    /// that end flagged, it digs nothing (all flagged: the lows the recordless square has); the other end flagged only,
    /// the near end's approach keeps its dig unchanged.
    #[test]
    fn a_crossing_low_over_a_tunnel_goes_with_its_tunnel() {
        let mut t = seg("t|0", &[[100.0, 1000.0], [1900.0, 1000.0]], 4, 0, 60.0, &[], None);
        t.tunnel = vec![(0.4, 0.6)];
        t.level = vec![(0.4, 0.6, -1.0)];
        // (the range is s 720..1080; g crosses over it at s 732)
        let g = seg("g|0", &[[832.0, 400.0], [832.0, 1600.0]], 4, 0, 50.0, &[], None);
        let p = Place { segs: vec![t, g], ..Default::default() };
        let hill = |pts: &[P2]| -> Vec<f64> { pts.iter().map(|q| 10.0 + (40.0 - 0.2 * absf(q[0] - 1000.0)).max(0.0)).collect() };
        prof::store_clear();
        let bare = solve(&p, (0, 0), &hill, Opts { tunnels: false, ..Default::default() });
        let bt = bare.strokes.iter().find(|s| s.feature_at(300.0) == Some("t")).expect("t's stroke, no record");
        assert!(!bt.lows.iter().any(|&x| x > 719.0 && x < 1081.0), "recordless lows {:?}", bt.lows);
        prof::store_clear();
        let sq = solve(&p, (0, 0), &hill, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|s| s.feature_at(300.0) == Some("t")).expect("t's stroke");
        let x = *st.lows.iter().find(|&&x| x > 720.0 && x < 745.0).expect("the crossing low inside the range");
        let lw = |d: f64, h: f64| if d.is_finite() { smooth(1.0 - d / h.max(1.0)) } else { 0.0 };
        let (mut near, mut seen) = (0, 0);
        for l in pins(&sq).into_iter().filter(|l| l.feat == "t" && l.tuns.len() == 1) {
            let (w0, low0) = leg(&l, &none(&l));
            for i in 0..w0.len() { assert_eq!(low0[i].to_bits(), l.low[i].to_bits(), "none flagged: low at {}", i); }
            let q = l.tuns[0].q;
            assert_eq!(q[0], q[1], "(695) one question per tunnel");
            let (_, low1) = leg(&l, &all(&l));
            let (_, low_near) = leg(&l, &(0..l.qs.len()).map(|k| k == q[0]).collect::<Vec<bool>>());
            let (_, low_far) = leg(&l, &(0..l.qs.len()).map(|k| k == q[1]).collect::<Vec<bool>>());
            for i in 0..l.pts.len() {
                let s = l.pts[i][0] - 100.0;
                if s > 720.0 { continue; }
                seen += 1;
                // (all flagged: the lows without the record: no crossing low in the range, no record mouth)
                let rec: Vec<f64> = st.lows.iter().copied().filter(|&y| y < 719.0 || y > 1081.0).collect();
                let d = rec.iter().fold(f64::INFINITY, |m, &y| m.min(absf(s - y)));
                assert_eq!(low1[i].to_bits(), lw(d, l.hand_m).to_bits(), "all flagged at s {}: low {} dbase {}", s, low1[i], l.dbase[i]);
                if absf(s - x) < 0.5 * l.hand_m {
                    near += 1;
                    assert!(low_near[i] < low0[i], "near end flagged at s {}: low {} (record {})", s, low_near[i], low0[i]);
                    assert_eq!(low_far[i].to_bits(), low_near[i].to_bits(), "(695) the tunnel's one flag at s {}", s);
                }
            }
        }
        assert!(seen > 0 && near > 0, "no pin point on the near approach ({} {})", seen, near);
    }

    /// (689) A deck-tunnel joint at a node: the bridge b's deck ends at the node, the tunnel t (another stroke: a
    /// two-way road) goes on from it, its mapped tunnel starting `mouth` m on; the ramp r joins at the node from the
    /// south, on the ground under the motorway m 25 m before the node. Fort's ramp (stroke 6f8caf): its end and b's deck
    /// end keep (deck end 0 m + mouth 2.6 m; and fort's own joint, deck end 2.14 m before the node, mouth 2.61 m past:
    /// each map end within SUP_TOL_M of the node). The tunnel turning north instead (a side road's tunnel arm, not going
    /// on from the deck: 688 kept it), the mouth 3.5 m past the node or the deck ending 3.5 m before it keep nothing.
    fn joint_place(t_north: bool, deck_gap: f64, mouth: f64) -> Place {
        let b = seg("b|0", &[[400.0, 1000.0], [1000.0, 1000.0]], 4, 1, 60.0, &[("n", 1)], Some((0.8, (600.0 - deck_gap) / 600.0)));
        let tp: &[[f64; 2]] = if t_north { &[[1000.0, 1000.0], [1000.0, 1600.0]] } else { &[[1000.0, 1000.0], [1600.0, 1000.0]] };
        let mut t = seg("t|0", tp, 4, 0, 60.0, &[("n", 0)], None);
        t.tunnel = vec![(mouth / 600.0, 0.5)];
        t.level = vec![(mouth / 600.0, 0.5, -1.0)];
        let r = seg("r|0", &[[1000.0, 400.0], [1000.0, 1000.0]], 4, 0, 50.0, &[("n", 1)], None);
        let mut m = seg("m|0", &[[700.0, 975.0], [1300.0, 975.0]], 1, 1, 100.0, &[], Some((0.4, 0.6)));
        m.cls_s = "motorway".into();
        Place { segs: vec![b, t, r, m], ..Default::default() }
    }

    #[test]
    fn a_deck_tunnel_joint_keeps_its_deck_end_and_the_ramp_joining_it_and_nothing_else() {
        let run = |t_north: bool, deck_gap: f64, mouth: f64| -> (Vec<f64>, Vec<f64>, f64, f64) {
            prof::store_clear();
            let sq = solve(&joint_place(t_north, deck_gap, mouth), (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
            let feats: Vec<String> = sq.strokes.iter().map(|x| format!("{:?}", x.feature_at(1.0))).collect();
            let b = sq.strokes.iter().find(|x| x.feature_at(590.0 - deck_gap) == Some("b") && x.on_structure(590.0 - deck_gap))
                .unwrap_or_else(|| panic!("b's own stroke {:?}", feats));
            let r = sq.strokes.iter().find(|x| x.feature_at(575.0) == Some("r")).unwrap_or_else(|| panic!("r's own stroke {:?}", feats));
            assert!(r.lows.iter().any(|&x| absf(x - 575.0) < 0.5), "r's lows {:?}", r.lows);
            (b.keep.clone(), r.keep.clone(), r.dig_w(575.0), r.low_w(575.0))
        };
        for (deck_gap, mouth) in [(0.0, 2.6), (2.14, 2.61)] {
            let (bk, rk, dig, low) = run(false, deck_gap, mouth);
            assert!(bk.iter().any(|&x| absf(x - (600.0 - deck_gap)) < 0.5), "{} {}: b keep {:?}", deck_gap, mouth, bk);
            assert!(rk.iter().any(|&x| absf(x - 600.0) < 0.5), "{} {}: r keep {:?}", deck_gap, mouth, rk);
            assert!(low > 0.99 && dig < low - 0.05, "{} {}: dig {} low {}", deck_gap, mouth, dig, low);
        }
        for (t_north, deck_gap, mouth) in [(true, 0.0, 2.6), (false, 0.0, 3.5), (false, 3.5, 0.5)] {
            let (bk, rk, dig, low) = run(t_north, deck_gap, mouth);
            assert!(bk.is_empty() && rk.is_empty(), "{} {} {}: b keep {:?} r keep {:?}", t_north, deck_gap, mouth, bk, rk);
            assert_eq!(dig.to_bits(), low.to_bits());
        }
    }

    /// (694, tq257) A joint's keep is its cases read with no flags, on the deck end and on the ramp handing over to it;
    /// without the record the tunnel arm's mouth is fixed (no question), with it the cases name t's end by the node;
    /// all flagged, the stations kept are the record-less solve's (stroke by stroke); the cases and the questions
    /// round-trip in the square's bytes.
    #[test]
    fn a_joints_keep_is_its_cases_with_no_flags_and_all_flagged_the_recordless_solves() {
        let flat = |q: &[P2]| vec![50.0; q.len()];
        prof::store_clear();
        let sq = solve(&joint_place(false, 0.0, 2.6), (0, 0), &flat, Opts::default());
        let mut n = 0;
        for st in &sq.strokes {
            let mut xs: Vec<f64> = st.kcases.iter().filter(|c| c.active(&|_| false)).map(|c| c.x).collect();
            xs.dedup_by(|a, b| absf(*a - *b) < 1e-9);
            assert_eq!(xs, st.keep, "kcases {:?}", st.kcases);
            assert!(st.tq.is_empty());
            for c in st.kcases.iter().filter(|c| c.active(&|_| false)) {
                assert!(c.ends().is_empty() && c.arms.iter().filter(|a| a.mouths.fixed).count() == 1 && c.me < c.arms.len(), "{:?}", c);
                n += 1;
            }
        }
        assert!(n >= 2, "cases {}", n);
        prof::store_clear();
        let sq1 = solve(&joint_place(false, 0.0, 2.6), (0, 0), &flat, Opts { tunnels: true, ..Default::default() });
        let back = Square::from_bytes(&sq1.to_bytes()).expect("round trip");
        for (st, st2) in sq1.strokes.iter().zip(back.strokes.iter()) {
            assert!(st.kcases == st2.kcases && st.tq == st2.tq && st.keep == st2.keep);
            let st0 = sq.strokes.iter().find(|x| x.uid == st.uid && x.s.first().map(|v| v.to_bits()) == st.s.first().map(|v| v.to_bits())).expect("the same stroke without the record");
            let mut xs: Vec<f64> = st.kcases.iter().filter(|c| c.active(&|_| true)).map(|c| c.x).collect();
            xs.dedup_by(|a, b| absf(*a - *b) < 1e-9);
            assert_eq!(xs, st0.keep, "uid {:x}: kcases {:?}", st.uid, st.kcases);
        }
        let mut bad = sq1.to_bytes();
        let l = bad.len();
        bad.truncate(l - 9);
        assert!(Square::from_bytes(&bad).is_err());
    }

    // ---------------------------------------------------------------------------- (694, tq257) the pairing rule

    fn arm(id: u64, deg: f64, deck: bool, mouths: Mouths) -> KArm {
        let r = deg.to_radians();
        KArm { id: (id, true), out: [r.cos(), r.sin()], fin: true, fout: true, deck, reach: deck, mouths }
    }
    fn fixed() -> Mouths { Mouths { fixed: true, ..Default::default() } }
    fn end(name: &str) -> TunEnd { TunEnd { feat: name.to_string(), p: [1.0, 2.0] } }
    fn kept_ids(arms: &[KArm], leg: &dyn Fn(&TunEnd) -> bool) -> (Vec<(u64, bool)>, Vec<((u64, bool), (u64, bool))>) {
        let (k, j) = resolve_joint(arms, leg);
        let mut ids: Vec<(u64, bool)> = k.iter().enumerate().filter(|x| *x.1).map(|x| arms[x.0].id).collect();
        ids.sort();
        let mut js: Vec<((u64, bool), (u64, bool))> = j.iter().map(|&(d, t)| (arms[d].id, arms[t].id)).collect();
        js.sort();
        (ids, js)
    }

    /// (Codex r238b #2) Decks at 180 and 205 degrees, mouths at 0 and -25: greedy took 180 -> 0 and left the second
    /// deck out; 180 -> -25 and 205 -> 0 are two joints.
    #[test]
    fn two_joints_fit_where_greedy_made_one() {
        let arms = vec![arm(1, 180.0, true, Mouths::default()), arm(2, 205.0, true, Mouths::default()), arm(3, 0.0, false, fixed()), arm(4, -25.0, false, fixed())];
        let (ids, js) = kept_ids(&arms, &|_| false);
        assert_eq!(ids, vec![(1, true), (2, true)]);
        assert_eq!(js, vec![((1, true), (4, true)), ((2, true), (3, true))]);
    }

    /// (Codex r238b #1) Decks at 180 and 210, tunnel arms at 0 (a: its built mouth at the node, its mapped end 6 m off)
    /// and 5 (b: its mouth at the node built and mapped; or no record). Nothing flagged: two joints. a flagged alone:
    /// its mouth is not there, b's goes on from the 180 deck (most opposite) and the 210 deck keeps nothing (a itself
    /// is then a ground road there, handing over to the joint's deck: kept as a ramp is); 693 kept the built pass's
    /// pairing (b with the 210 deck) under that flag.
    #[test]
    fn the_active_mouths_are_chosen_before_the_pairing() {
        for b_rec in [true, false] {
            let bm = if b_rec { Mouths { fixed: false, built: vec![end("b")], mapped: vec![end("b")] } } else { fixed() };
            let arms = vec![arm(1, 180.0, true, Mouths::default()), arm(2, 210.0, true, Mouths::default()),
                            arm(3, 0.0, false, Mouths { fixed: false, built: vec![end("a")], mapped: Vec::new() }), arm(4, 5.0, false, bm)];
            assert_eq!(kept_ids(&arms, &|_| false).0, vec![(1, true), (2, true)]);
            let (ids, js) = kept_ids(&arms, &|e| e.feat == "a");
            assert_eq!(ids, vec![(1, true), (3, true)], "b_rec {}", b_rec);
            assert_eq!(js, vec![((1, true), (4, true))]);
            // (both flagged: b's mapped end still there, a's not: the same)
            assert_eq!(kept_ids(&arms, &|_| true).0, vec![(1, true), (3, true)]);
        }
    }

    /// (Codex r238b #2) A ground road hands over only to a deck traffic can pass to or from: a one-way ramp leaving the
    /// node beside a one-way deck leaving it is no hand-over; the two-way ramp, or the ramp arriving, is.
    #[test]
    fn a_ramp_hands_over_only_where_traffic_can_pass() {
        let mk = |ramp_in: bool, ramp_out: bool| {
            let mut d = arm(1, 180.0, true, Mouths::default());
            d.fin = false;                  // (the deck carries traffic away from the node)
            let t = arm(2, 0.0, false, fixed());
            let mut r = arm(3, 20.0, false, Mouths::default());
            r.fin = ramp_in;
            r.fout = ramp_out;
            vec![d, t, r]
        };
        assert_eq!(kept_ids(&mk(false, true), &|_| false).0, vec![(1, true)]);
        assert_eq!(kept_ids(&mk(true, true), &|_| false).0, vec![(1, true), (3, true)]);
        assert_eq!(kept_ids(&mk(true, false), &|_| false).0, vec![(1, true), (3, true)]);
    }

    /// The whole rule against a brute force, over small random nodes (2-6 arms, ways out on a 5 degree grid, every mix
    /// of deck / reach / flow / mouth sources and flags): each arm in one joint at most; the joints are a maximum
    /// matching of the allowed edges and of those the first by rank; the kept arms follow from them; every order of the
    /// arms gives the same answer by id; all flagged is the node without a record (mapped ends fixed), none flagged the
    /// node with its built mouths fixed.
    #[test]
    fn the_pairing_is_a_maximum_matching_first_by_rank_whatever_the_order() {
        let mut seed = 0x9e3779b97f4a7c15u64;
        let mut rnd = |n: u64| -> u64 { seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407); (seed >> 33) % n };
        let (mut two, mut strand, mut ramps) = (0, 0, 0);
        for round in 0..4000 {
            let n = 2 + rnd(5) as usize;
            let mut arms: Vec<KArm> = Vec::new();
            for i in 0..n {
                let deck = rnd(2) == 0;
                let mouths = match rnd(5) {
                    0 | 1 => Mouths::default(),
                    2 => fixed(),
                    _ => Mouths { fixed: false, built: if rnd(3) > 0 { vec![end(&format!("e{}", i))] } else { Vec::new() }, mapped: if rnd(3) > 0 { vec![end(&format!("e{}", i))] } else { Vec::new() } },
                };
                let mut a = arm(100 - i as u64 * 7, 5.0 * rnd(72) as f64, deck, mouths);
                a.reach = deck || rnd(4) == 0;
                match rnd(6) { 0 => a.fin = false, 1 => a.fout = false, _ => {} }
                arms.push(a);
            }
            let fl: Vec<bool> = (0..n).map(|_| rnd(2) == 0).collect();
            let leg = |e: &TunEnd| -> bool { fl[e.feat[1..].parse::<usize>().unwrap()] };
            let (kept, joints) = resolve_joint(&arms, &leg);
            // the brute force: roles, allowed edges, ranks by (dot, D id, T id)
            let mouth: Vec<bool> = arms.iter().map(|a| a.mouths.fixed || a.mouths.built.iter().any(|e| !leg(e)) || a.mouths.mapped.iter().any(|e| leg(e))).collect();
            let flow = |p: usize, q: usize| (arms[p].fin && arms[q].fout) || (arms[q].fin && arms[p].fout);
            let mut es: Vec<(f64, (u64, bool), (u64, bool), usize, usize)> = Vec::new();
            for d in 0..n { for t in 0..n {
                if d == t || mouth[d] || !arms[d].deck || !mouth[t] { continue; }
                let c = arms[d].out[0] * arms[t].out[0] + arms[d].out[1] * arms[t].out[1];
                if c <= -JOINT_COS && flow(d, t) { es.push((c, arms[d].id, arms[t].id, d, t)); }
            } }
            es.sort_by(|p, q| p.0.total_cmp(&q.0).then(p.1.cmp(&q.1)).then(p.2.cmp(&q.2)));
            assert!(es.len() <= 16, "round {}", round);
            let mut best: Option<Vec<usize>> = None;
            for mask in 0u32..(1u32 << es.len()) {
                let pick: Vec<usize> = (0..es.len()).filter(|k| mask >> k & 1 == 1).collect();
                let mut used = vec![false; n];
                let mut ok = true;
                for &k in &pick { let (d, t) = (es[k].3, es[k].4); if used[d] || used[t] { ok = false; break; } used[d] = true; used[t] = true; }
                if !ok { continue; }
                let better = match &best { None => true, Some(b) => pick.len() > b.len() || (pick.len() == b.len() && pick < *b) };
                if better { best = Some(pick); }
            }
            let best = best.unwrap();
            let mut want: Vec<(usize, usize)> = best.iter().map(|&k| (es[k].3, es[k].4)).collect();
            want.sort();
            let mut got = joints.clone();
            got.sort();
            assert_eq!(got, want, "round {}: arms {:?} flags {:?}", round, arms, fl);
            let mut seen = vec![0; n];
            for &(d, t) in &joints { seen[d] += 1; seen[t] += 1; }
            assert!(seen.iter().all(|&c| c <= 1));
            if joints.len() >= 2 { two += 1; }
            // (greedy by rank would have made fewer)
            { let mut used = vec![false; n]; let mut g = 0; for e in &es { if !used[e.3] && !used[e.4] { used[e.3] = true; used[e.4] = true; g += 1; } } if g < joints.len() { strand += 1; } }
            // the kept arms from the joints
            for r in 0..n {
                let want_k = if joints.iter().any(|j| j.0 == r) { true } else if arms[r].deck || joints.iter().any(|j| j.1 == r) || arms[r].mouths.active(&leg) { false } else {
                    let mut b: Option<(f64, (u64, bool), usize)> = None;
                    for o in 0..n {
                        if o == r || arms[o].mouths.active(&leg) || !arms[o].reach || !flow(r, o) { continue; }
                        let c = arms[r].out[0] * arms[o].out[0] + arms[r].out[1] * arms[o].out[1];
                        if b.map(|x| c < x.0 || (c == x.0 && arms[o].id < x.1)).unwrap_or(true) { b = Some((c, arms[o].id, o)); }
                    }
                    let k = b.map(|x| joints.iter().any(|j| j.0 == x.2)).unwrap_or(false);
                    if k { ramps += 1; }
                    k
                };
                assert_eq!(kept[r], want_k, "round {} arm {}: arms {:?} joints {:?}", round, r, arms, joints);
            }
            // every order of the arms (all of them up to 5 arms, 40 shuffles of 6): the same answer by id
            let base = kept_ids(&arms, &leg);
            let mut perm: Vec<usize> = (0..n).collect();
            let heap = |perm: &mut Vec<usize>, f: &mut dyn FnMut(&[usize])| {
                // (Heap's algorithm, iterative)
                let m = perm.len();
                let mut c = vec![0usize; m];
                f(perm);
                let mut i = 0;
                while i < m { if c[i] < i { if i % 2 == 0 { perm.swap(0, i); } else { perm.swap(c[i], i); } f(perm); c[i] += 1; i = 0; } else { c[i] = 0; i += 1; } }
            };
            let mut check = |p: &[usize]| { let sh: Vec<KArm> = p.iter().map(|&i| arms[i].clone()).collect(); assert_eq!(kept_ids(&sh, &leg), base, "round {} order {:?}", round, p); };
            if n <= 5 { heap(&mut perm, &mut check); } else { for _ in 0..40 { for i in (1..n).rev() { let j = rnd(i as u64 + 1) as usize; perm.swap(i, j); } check(&perm); } }
            // all flagged = no record (mapped ends fixed); none flagged = the built mouths fixed
            let twin = |built: bool| -> Vec<KArm> { arms.iter().map(|a| { let mut b = a.clone(); b.mouths = Mouths { fixed: a.mouths.fixed || if built { !a.mouths.built.is_empty() } else { !a.mouths.mapped.is_empty() }, ..Default::default() }; b }).collect() };
            assert_eq!(kept_ids(&arms, &|_| true), kept_ids(&twin(false), &|_| false), "round {}", round);
            assert_eq!(kept_ids(&arms, &|_| false), kept_ids(&twin(true), &|_| true), "round {}", round);
        }
        assert!(two > 20 && strand > 0 && ramps > 20, "two-joint nodes {} greedy-stranded {} ramps kept {}", two, strand, ramps);
    }

    /// The blob Python carries: read back whole, refused short, long or with a count past its bytes.
    #[test]
    fn the_keep_blob_reads_back_or_is_refused() {
        let cases = vec![KeepCase { x: 3.5, own: Mouths { fixed: false, built: vec![end("a")], mapped: vec![end("b")] }, me: 0, arms: Vec::new() },
                         KeepCase { x: 0.0, own: Mouths::default(), me: 1, arms: vec![arm(1, 180.0, true, Mouths::default()), arm(2, 0.0, false, fixed())] }];
        let qs = vec![end("a"), end("b")];
        let b = legacy_blob(&qs, &cases);
        assert!(legacy_unblob(&b) == Ok((qs, cases)));
        for cutn in 0..b.len() { assert!(legacy_unblob(&b[..cutn]).is_err(), "cut {}", cutn); }
        let mut long = b.clone();
        long.push(0);
        assert!(legacy_unblob(&long).is_err());
        let mut huge = b.clone();
        huge[4..12].copy_from_slice(&u64::MAX.to_le_bytes());
        assert!(legacy_unblob(&huge).is_err());
        let mut me = b.clone();
        let l = me.len();
        // (the node case's `me` past its arms: refused; found by its value 1 followed by the arm count 2)
        let at = (0..l - 16).rev().find(|&i| me[i..i + 8] == 1u64.to_le_bytes() && me[i + 8..i + 16] == 2u64.to_le_bytes()).unwrap();
        me[at..at + 8].copy_from_slice(&2u64.to_le_bytes());
        assert!(legacy_unblob(&me).is_err());
    }

    /// (tq255, Codex r238a #1) A four-arm node: the west deck b and the east tunnel t are the joint; the north deck n
    /// ends there too and the south road s goes on from it (n's ground-level continuation). s hands over to n, not to
    /// the joint's deck: it keeps nothing (689: deck_there found n, joint(node, None) found b, s lost part of its
    /// crossing cut 25 m before the node).
    #[test]
    fn a_road_going_on_from_another_deck_at_a_joint_keeps_nothing() {
        let b = seg("b|0", &[[400.0, 1000.0], [1000.0, 1000.0]], 4, 1, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let mut t = seg("t|0", &[[1000.0, 1000.0], [1600.0, 1000.0]], 4, 0, 60.0, &[("n", 0)], None);
        t.tunnel = vec![(2.6 / 600.0, 0.5)];
        t.level = vec![(2.6 / 600.0, 0.5, -1.0)];
        let n = seg("n|0", &[[1000.0, 1600.0], [1000.0, 1000.0]], 4, 1, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let s = seg("s|0", &[[1000.0, 400.0], [1000.0, 1000.0]], 4, 0, 50.0, &[("n", 1)], None);
        let mut m = seg("m|0", &[[700.0, 975.0], [1300.0, 975.0]], 1, 1, 100.0, &[], Some((0.4, 0.6)));
        m.cls_s = "motorway".into();
        prof::store_clear();
        let sq = solve(&Place { segs: vec![b, t, n, s, m], ..Default::default() }, (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
        let bs = sq.strokes.iter().find(|x| x.feature_at(590.0) == Some("b") && x.on_structure(590.0)).expect("b");
        let ss = sq.strokes.iter().find(|x| x.feature_at(575.0) == Some("s")).expect("s");
        assert!(bs.keep.iter().any(|&x| absf(x - 600.0) < 0.5), "b keep {:?}", bs.keep);
        assert!(ss.keep.is_empty(), "s keep {:?}", ss.keep);
        assert_eq!(ss.dig_w(575.0).to_bits(), ss.low_w(575.0).to_bits());
    }

    /// The stations a stroke keeps with the tunnels whose feature leg() names flagged legacy (694: its keep cases).
    fn kept_under(st: &SqStroke, leg: &dyn Fn(&str) -> bool) -> Vec<f64> {
        st.kcases.iter().filter(|c| c.active(&|e: &TunEnd| leg(&e.feat))).map(|c| c.x).collect()
    }

    /// (Codex r238b #1 at square level, restated for 695: rule P's move shelved, so a record's portal and the mapped end
    /// are one place.) Decks end at a four-arm node, ways out 180 (d1) and 210 (d2); tunnel a leaves it at 0, its mapped
    /// end 6 m on (no mouth at the node, record or not, however deep the ridge over it); tunnel b at 5, its mouth 2.6 m
    /// on. b goes on from d1 (the most opposite); d2 keeps nothing. No legacy flag changes that: a flag chooses between
    /// the record's mouth and the mapped end, the same place (the flags' own cases: resolve_joint's unit tests).
    #[test]
    fn a_mouth_at_a_node_is_the_same_under_every_flag() {
        let deg = |d: f64| [1000.0 + 600.0 * d.to_radians().cos(), 1000.0 + 600.0 * d.to_radians().sin()];
        let d1 = seg("d1|0", &[deg(180.0), [1000.0, 1000.0]], 4, 0, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let d2 = seg("d2|0", &[deg(210.0), [1000.0, 1000.0]], 4, 0, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let mut a = seg("a|0", &[[1000.0, 1000.0], deg(0.0)], 4, 0, 60.0, &[("n", 0)], None);
        let mut b = seg("b|0", &[[1000.0, 1000.0], deg(5.0)], 4, 0, 60.0, &[("n", 0)], None);
        for (t, m) in [(&mut a, 6.0), (&mut b, 2.6)] {
            t.tunnel = vec![(m / 600.0, 0.5)];
            t.level = vec![(m / 600.0, 0.5, -1.0)];
        }
        let cliff = |q: &[P2]| -> Vec<f64> { q.iter().map(|p| if p[0] > 999.0 && p[0] < 1300.0 { 650.0 } else { 50.0 }).collect() };
        prof::store_clear();
        let sq = solve(&Place { segs: vec![d1, d2, a, b], ..Default::default() }, (0, 0), &cliff, Opts { tunnels: true, ..Default::default() });
        let at = |f: &str| sq.strokes.iter().find(|x| x.feature_at(590.0) == Some(f) && x.on_structure(590.0)).unwrap_or_else(|| panic!("{}", f));
        let kept = |f: &str, leg: &dyn Fn(&str) -> bool| kept_under(at(f), leg).iter().any(|&x| absf(x - 600.0) < 0.5);
        let ta = sq.strokes.iter().find(|x| x.feature_at(10.0) == Some("a") && !x.tun.is_empty()).expect("a's record");
        assert!(ta.mouths().iter().all(|&x| x > 5.9), "a's mouths {:?} tun {:?}", ta.mouths(), ta.tun);
        for flags in [[false, false], [true, false], [false, true], [true, true]] {
            let leg = |f: &str| (f == "a" && flags[0]) || (f == "b" && flags[1]);
            assert!(kept("d1", &leg) && !kept("d2", &leg), "flags {:?}: d1 {:?} d2 {:?}", flags, at("d1").kcases, at("d2").kcases);
        }
    }

    /// (Codex r238b #2, square level; fails at 3a3528c96) Two decks end at a four-arm node, their ways out at 180 and 205
    /// degrees; two tunnels (no record: mapped mouths 2.6 m on) leave it at 0 and -25. 180 -> -25 and 205 -> 0 are two
    /// joints (each within 45 degrees of opposite); 693's greedy took 180 -> 0 (the best dot) and the 205 deck kept nothing.
    #[test]
    fn two_decks_and_two_tunnels_at_a_node_make_two_joints() {
        let (c, s) = (25f64.to_radians().cos() * 600.0, 25f64.to_radians().sin() * 600.0);
        let d1 = seg("d1|0", &[[400.0, 1000.0], [1000.0, 1000.0]], 4, 0, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let d2 = seg("d2|0", &[[1000.0 - c, 1000.0 - s], [1000.0, 1000.0]], 4, 0, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let mut t1 = seg("t1|0", &[[1000.0, 1000.0], [1600.0, 1000.0]], 4, 0, 60.0, &[("n", 0)], None);
        let mut t2 = seg("t2|0", &[[1000.0, 1000.0], [1000.0 + c, 1000.0 - s]], 4, 0, 60.0, &[("n", 0)], None);
        for t in [&mut t1, &mut t2] {
            t.tunnel = vec![(2.6 / 600.0, 0.5)];
            t.level = vec![(2.6 / 600.0, 0.5, -1.0)];
        }
        for rev in [false, true] {
            let mut segs = vec![d1.clone(), d2.clone(), t1.clone(), t2.clone()];
            if rev { segs.reverse(); }
            prof::store_clear();
            let sq = solve(&Place { segs, ..Default::default() }, (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
            for f in ["d1", "d2"] {
                let st = sq.strokes.iter().find(|x| x.feature_at(590.0) == Some(f) && x.on_structure(590.0)).unwrap_or_else(|| panic!("{}", f));
                assert!(st.keep.iter().any(|&x| absf(x - 600.0) < 0.5), "rev {}: {} keep {:?}", rev, f, st.keep);
            }
        }
    }

    /// (tq255, Codex r238a #1) A Y of two one-way decks at a tunnel's mouth: d1 flows into the node and on into the
    /// one-way tunnel t, d2 flows out of the node (both ways out within 45 degrees of t's): only d1 is the joint's deck
    /// (689 kept both). The south road r makes the node a four-arm one (no fork, no strokes joined through it).
    #[test]
    fn a_one_way_deck_flowing_away_from_a_one_way_tunnel_is_no_joint() {
        let d1 = seg("d1|0", &[[400.0, 1000.0], [1000.0, 1000.0]], 4, 1, 60.0, &[("n", 1)], Some((0.8, 1.0)));
        let d2 = seg("d2|0", &[[1000.0, 1000.0], [400.0, 940.0]], 4, 1, 60.0, &[("n", 0)], Some((0.0, 0.2)));
        let mut t = seg("t|0", &[[1000.0, 1000.0], [1600.0, 1000.0]], 4, 1, 60.0, &[("n", 0)], None);
        t.tunnel = vec![(2.6 / 600.0, 0.5)];
        t.level = vec![(2.6 / 600.0, 0.5, -1.0)];
        let r = seg("r|0", &[[1000.0, 400.0], [1000.0, 1000.0]], 4, 0, 50.0, &[("n", 1)], None);
        prof::store_clear();
        let sq = solve(&Place { segs: vec![d1, d2, t, r], ..Default::default() }, (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
        let s1 = sq.strokes.iter().find(|x| x.feature_at(590.0) == Some("d1") && x.on_structure(590.0)).expect("d1");
        let s2 = sq.strokes.iter().find(|x| x.feature_at(10.0) == Some("d2") && x.on_structure(10.0)).expect("d2");
        assert!(s1.keep.iter().any(|&x| absf(x - 600.0) < 0.5), "d1 keep {:?}", s1.keep);
        assert!(s2.keep.is_empty(), "d2 keep {:?}", s2.keep);
    }

    /// (tq255, Codex r238a #2) The deck b ends at the node, the straight tunnel t starts there (its mouth at the node), a
    /// tunnel on the north arm u starts 2 m up it. u does not go on from t (90 degrees): t's mouth is a mouth, in the
    /// mapped fallback and in the record (689's `joined` took u's range + SUP_TOL_M as t's continuation, so t had no mouth
    /// and b kept nothing).
    #[test]
    fn a_side_tunnel_near_a_node_hides_no_mouth() {
        let place = || {
            let b = seg("b|0", &[[400.0, 1000.0], [1000.0, 1000.0]], 4, 1, 60.0, &[("n", 1)], Some((0.8, 1.0)));
            let mut t = seg("t|0", &[[1000.0, 1000.0], [1600.0, 1000.0]], 4, 0, 60.0, &[("n", 0)], None);
            t.tunnel = vec![(0.0, 0.5)];
            t.level = vec![(0.0, 0.5, -1.0)];
            let mut u = seg("u|0", &[[1000.0, 1000.0], [1000.0, 1600.0]], 4, 0, 60.0, &[("n", 0)], None);
            u.tunnel = vec![(2.0 / 600.0, 0.5)];
            u.level = vec![(2.0 / 600.0, 0.5, -1.0)];
            let r = seg("r|0", &[[1000.0, 400.0], [1000.0, 1000.0]], 4, 0, 50.0, &[("n", 1)], None);
            Place { segs: vec![b, t, u, r], ..Default::default() }
        };
        let hill = |q: &[P2]| -> Vec<f64> { q.iter().map(|p| if p[0] > 1000.0 || p[1] > 1000.0 { 90.0 } else { 50.0 }).collect() };
        for tunnels in [false, true] {
            prof::store_clear();
            let sq = solve(&place(), (0, 0), &hill, Opts { tunnels, ..Default::default() });
            let bs = sq.strokes.iter().find(|x| x.feature_at(590.0) == Some("b") && x.on_structure(590.0)).expect("b");
            assert!(bs.keep.iter().any(|&x| absf(x - 600.0) < 0.5), "tunnels {}: b keep {:?}", tunnels, bs.keep);
            if tunnels {
                let ts = sq.strokes.iter().find(|x| x.feature_at(10.0) == Some("t") && !x.tun.is_empty()).expect("t's record");
                assert!(ts.mouths().iter().any(|&x| x < 0.5), "t's mouths {:?} tun {:?}", ts.mouths(), ts.tun);
            }
        }
    }

    /// (tq255, Codex r238a #2) A loop stroke (both ends at the node) whose deck ends at its far end there, the tunnel t
    /// going on from it: that end is read as the end's own (689 read every end at a loop's node as its start: the deck
    /// end at station len was never seen).
    #[test]
    fn a_loops_terminal_deck_end_at_a_joint_keeps() {
        let l = seg("l|0", &[[1000.0, 1000.0], [1000.0, 1600.0], [400.0, 1600.0], [400.0, 1000.0], [1000.0, 1000.0]], 4, 0, 60.0,
                    &[("n", 0), ("x", 2), ("n", 4)], Some((0.9, 1.0)));
        let mut t = seg("t|0", &[[1000.0, 1000.0], [1600.0, 1000.0]], 4, 0, 60.0, &[("n", 0)], None);
        t.tunnel = vec![(2.6 / 600.0, 0.5)];
        t.level = vec![(2.6 / 600.0, 0.5, -1.0)];
        let r = seg("r|0", &[[1000.0, 400.0], [1000.0, 1000.0]], 4, 0, 50.0, &[("n", 1)], None);
        let p = Place { segs: vec![l, t, r], ..Default::default() };
        let net = net::build_opts(&p, &(0..p.segs.len()).collect::<Vec<_>>(), Opts::default());
        let li = net.strokes.iter().position(|st| st.n0 == st.n1).expect("a loop stroke");
        let len = net.strokes[li].len();
        prof::store_clear();
        let sq = solve(&p, (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
        let ls = sq.strokes.iter().find(|x| x.uid == net.strokes[li].uid).expect("the loop's stroke");
        assert!(ls.keep.iter().any(|&x| absf(x - len) < 0.5), "loop len {} keep {:?}", len, ls.keep);
    }
    /// (695, tq259, Codex r238c #5 #6) The role rule and the cap, over the whole rule: a mouth arm is never kept as a
    /// ramp and never a ramp's deck; at KEEP_ARMS_MAX arms the node is resolved, one arm more and nothing is kept and
    /// no joint made, whatever the flags (100 and 200 arms: the same, no matching run); both byte readers refuse a
    /// case over the cap; a case of a stroke's own mouth (no arms) is not the cap's business.
    #[test]
    fn a_mouth_arm_is_only_a_mouth_arm_and_a_node_over_the_cap_keeps_nothing() {
        // deck d (way out 180), tunnel t going on from it (0), a second mouth arm u at 90 whose deck reaches the node,
        // a ground ramp r at 200: r hands over to d (u is no deck to hand over to), u is not kept as a ramp
        let mut u = arm(3, 90.0, false, fixed());
        u.reach = true;
        let arms = vec![arm(1, 180.0, true, Mouths::default()), arm(2, 0.0, false, fixed()), u, arm(4, 200.0, false, Mouths::default())];
        let (kept, joints) = resolve_joint(&arms, &|_| false);
        assert_eq!(joints, vec![(0, 1)]);
        assert_eq!(kept, vec![true, false, false, true], "{:?}", arms);
        // the cap: n / 2 decks at 180 +- a little, n / 2 mouths opposite
        let node = |n: usize| -> Vec<KArm> { (0..n).map(|i| if i % 2 == 0 { arm(i as u64, 180.0 + 0.1 * i as f64, true, Mouths::default()) } else { arm(i as u64, 0.1 * i as f64, false, fixed()) }).collect() };
        let at_cap = resolve_joint(&node(KEEP_ARMS_MAX), &|_| false);
        assert_eq!(at_cap.1.len(), KEEP_ARMS_MAX / 2);
        assert_eq!(at_cap.0.iter().filter(|&&k| k).count(), KEEP_ARMS_MAX / 2);
        for n in [KEEP_ARMS_MAX + 1, 100, 200] {
            for flag in [false, true] {
                let (k, j) = resolve_joint(&node(n), &|_| flag);
                assert!(k.len() == n && k.iter().all(|&x| !x) && j.is_empty(), "{} arms", n);
            }
            let case = KeepCase { x: 1.0, own: Mouths::default(), me: 0, arms: node(n) };
            assert!(!case.active(&|_| false));
            assert!(legacy_unblob(&legacy_blob(&[], &[case])).is_err(), "{} arms: the blob reader", n);
        }
        let ok = KeepCase { x: 1.0, own: Mouths::default(), me: 0, arms: node(KEEP_ARMS_MAX) };
        assert!(legacy_unblob(&legacy_blob(&[], &[ok.clone()])).is_ok());
        // (the square's reader: the same case written into a square's stroke)
        prof::store_clear();
        let mut sq = solve(&gap_place(494.0, 2.6), (0, 0), &gap_hill, Opts { tunnels: true, ..Default::default() });
        let k = sq.strokes.iter().position(|s| !s.kcases.is_empty()).expect("a stroke with keep cases");
        assert!(sq.strokes[k].kcases.iter().any(|c| c.arms.is_empty() && c.active(&|_| false)), "the own-stroke keep");
        sq.strokes[k].kcases.push(ok);
        assert!(Square::from_bytes(&sq.to_bytes()).is_ok());
        sq.strokes[k].kcases.push(KeepCase { x: 2.0, own: Mouths::default(), me: 0, arms: node(KEEP_ARMS_MAX + 1) });
        assert!(Square::from_bytes(&sq.to_bytes()).is_err());
    }

    /// (SQ 8) A deck solved at its measured height was never lifted over the road under it: no ground there gives way to
    /// it (GitHub #1782). Measured, the square holds its floor there; not measured, it does not. Both read back.
    #[test]
    fn a_deck_at_its_measured_height_gives_nothing() {
        let up = seg("m|0", &[[-300.0, 0.0], [300.0, 0.0]], 1, 1, 100.0, &[], Some((1.0 / 3.0, 2.0 / 3.0)));
        let lo = seg("s|0", &[[0.0, -300.0], [0.0, 300.0]], 4, 0, 50.0, &[], None);
        let p = Place { segs: vec![up, lo], ..Default::default() };
        let ground = |q: &[P2]| -> Vec<f64> { q.iter().map(|_| 10.0).collect() };
        let seen = |runs: &[prof::ObsRun]| -> Vec<Vec<f64>> { runs.iter().map(|r| vec![20.0; r.pts.len()]).collect() };
        let under = |sq: &Square| -> (usize, usize) {
            let g = sq.floor_grounds([-10.0, -10.0, 10.0, 10.0]);
            (g.len(), g.iter().map(|x| x.2.len()).sum())
        };
        prof::store_clear();
        let bare = solve(&p, (0, 0), &ground, Opts::default());
        prof::store_clear();
        let sq = solve_obs(&p, (0, 0), &ground, Some(&seen), Opts::default());
        assert!(bare.strokes.iter().all(|s| s.held.is_empty()));
        assert!(sq.strokes.iter().any(|s| !s.held.is_empty()), "the measured deck holds its floor");
        assert!(under(&bare).1 > 0, "{:?}", under(&bare));
        assert!(under(&sq).0 > 0 && under(&sq).1 == 0, "{:?}", under(&sq));
        let back = Square::from_bytes(&sq.to_bytes()).unwrap();
        assert!(sq.strokes.iter().zip(&back.strokes).all(|(a, b)| a.held == b.held && a.floors == b.floors));
        let st = |held: &[f64]| SqStroke { uid: 1, floors: vec![10.0], held: held.to_vec(), ..Default::default() };
        assert_ne!(floors_key(7, &[st(&[])]), floors_key(7, &[st(&[10.0])]));
    }

    /// (695, Codex d259) The floors are in the key: a floor moved, added or on another stroke is another key; none, the
    /// key as it was.
    #[test]
    fn the_floors_are_in_the_key() {
        let st = |uid: u64, floors: &[f64]| SqStroke { uid, floors: floors.to_vec(), ..Default::default() };
        assert_eq!(floors_key(7, &[st(1, &[]), st(2, &[])]), 7);
        let base = floors_key(7, &[st(1, &[10.0, 20.0]), st(2, &[])]);
        for other in [vec![st(1, &[10.0, 20.5]), st(2, &[])], vec![st(1, &[10.0]), st(2, &[])], vec![st(1, &[10.0, 20.0, 30.0]), st(2, &[])],
                      vec![st(1, &[10.0]), st(2, &[20.0])], vec![st(1, &[]), st(2, &[10.0, 20.0])]] {
            assert!(floors_key(7, &other) != base && floors_key(7, &other) != 7);
        }
        assert_eq!(base, floors_key(7, &[st(1, &[10.0, 20.0]), st(2, &[])]));
    }

}
