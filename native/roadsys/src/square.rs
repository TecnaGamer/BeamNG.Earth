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

pub const SQ_FORMAT: u64 = 5;    // 2 (M3); 3 (688, tq240): SqStroke.keep; 4 (689): keep at built mouths and in the key, no QP store counters in json; 5 (693, tq255): mlows apart from lows, keep_by (each keep entry's tunnel)
pub const SQUARE_M: f64 = 2000.0;
pub const BAND_M: f64 = 250.0;
pub const MARGIN_M: f64 = 850.0;
const KEEP_M: f64 = BAND_M + 15.0;      // knots kept round the square (its weight reaches BAND_M past it)
const GRID_M: f64 = 32.0;
const MATCH_M: f64 = 3.0;               // m a deck vertex may lie off its structure's knots
const ROAD_MATCH_M: f64 = 1.0;          // m a point of a road may lie off the same road's knots in another square
const MATCH_COS: f64 = 0.7071067811865476;
const SUP_TOL_M: f64 = 3.0;
const JOINT_COS: f64 = 0.7071067811865476;   // (689) cos 45 degrees: a tunnel going on from a deck at a node (keep_ends)
const HELD_SIN: f64 = 0.3;              // (636, T1) a road over a tunnel: its crossing's sine at least this ...
const HELD_PAD_M: f64 = 2.0;            // ... and this past its half width either side: the stretch the tube stays a lid ...
// ... where the cover there takes the road's lowest lid (roads.MAJOR_LOW_H on the classes of roads.CONCRETE_WALL_CLASSES,
// else net::TUNNEL_LID_MIN_M = roads.TUNNEL_LOW_H)
const HELD_MAJOR: [&str; 6] = ["motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"];
const HELD_MAJOR_LOW_M: f64 = 5.0;
const DECK_PAST_M: f64 = 60.0;          // (M5) m past a mapped structure end a deck of the deck builder still takes its profile
const FEAT_TOL_M: f64 = 2.0;
const PIN_STEP_M: f64 = 2.5;
const PIN_FINE_M: f64 = 0.25;
const PIN_FINE_REACH_M: f64 = 20.0;
const PIN_END_IN_M: f64 = 0.05;
const SHARE_REACH_M: f64 = 200.0;
const SHARE_DROP: f64 = 0.9;
const HALF_MAX_M: f64 = 15.0;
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

/// (693, tq255, Codex r238a #3) Whose mouth a keep entry is at: a tunnel the record does not cover (FIXED: kept whatever
/// is flagged legacy), a record's built mouth (BUILT: kept unless its tunnel is flagged legacy) or the mapped end of a
/// tunnel the record covers (MAPPED: kept only when it is flagged legacy, as the record-less solve then builds it).
pub const KEEP_FIXED: u8 = 0;
pub const KEEP_BUILT: u8 = 1;
pub const KEEP_MAPPED: u8 = 2;

/// (693, tq255) One keep entry (station x on its stroke) and its tunnel: src (KEEP_*), the tunnel's map feature and the
/// end of its mapped range at that mouth (feat, p: what Python's legacy(feature, lat, lon) is asked).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct KeepBy { pub x: f64, pub src: u8, pub feat: String, pub p: P2 }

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
    pub keep_by: Vec<KeepBy>,               // (693, tq255) each keep entry with the tunnel whose mouth gave it (legacy_weights)
    pub hand_m: f64,                        // (M3) m from those over which the ground goes back to the plans' own
    pub floors: Vec<f64>,                   // (M3) stations of the floors it is the upper road of (chain_heights' holds)
    pub tun: Vec<crate::tunnel::Run>,       // (T1, BNE_ROADSYS_TUNNELS) its tunnel record: covered runs (tunnel.rs)
    pub tsnap: Vec<crate::tunnel::Snap>,    // (T1) rule P's outward snaps of its mapped ranges' ends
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
        self.tun.iter().flat_map(|r| [(r.mouth0, r.s0), (r.mouth1, r.s1)]).filter(|m| m.0).map(|m| m.1).collect()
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
        let mut best = (f64::INFINITY, 0.0, [1.0, 0.0]);
        for k in 0..self.pts.len().saturating_sub(1) {
            let (a, b) = (self.pts[k], self.pts[k + 1]);
            let ab = sub(b, a);
            let l2 = dot(ab, ab);
            let u = if l2 > 0.0 { clampf(dot(sub(q, a), ab) / l2, 0.0, 1.0) } else { 0.0 };
            let d = norm(sub(q, lerp(a, b, u)));
            if d < best.0 { best = (d, self.s[k] + (self.s[k + 1] - self.s[k]) * u, unit(ab).unwrap_or([1.0, 0.0])); }
        }
        (best.1, best.0, best.2)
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
        for k in self.near(q, r) {
            let st = &self.strokes[k];
            let (s, d, ts) = st.project(q);
            if d > r { continue; }
            // (its feature there, give or take FEAT_TOL_M: a deck's end vertex is its feature's end, where the knots'
            // chord may put the foot on the next feature)
            if !st.feats.iter().any(|f| f.2 == feat && s >= f.0 - FEAT_TOL_M && s <= f.1 + FEAT_TOL_M) { continue; }
            if deck && !st.on_structure(s) { continue; }
            if let Some(t) = t { if absf(dot(t, ts)) < MATCH_COS { continue; } }
            if best.map(|b| (d, st.uid) < (b.0, b.1)).unwrap_or(true) { best = Some((d, st.uid, st.at(s))); }
        }
        best.map(|b| b.2)
    }

    /// (T1) The tunnel record at q (tangent t) on map feature `feat`: (kind of the covered run there: 0 daylight gap,
    /// 1 lid, 2 full tube; 255 not covered; its least inner cover) on the nearest stroke of that feature within
    /// ROAD_MATCH_M (ties by uid), as `sample` finds it. None: no such stroke here.
    pub fn tunnel_at(&self, q: P2, t: Option<P2>, feat: &str) -> Option<(u8, f64)> {
        let mut best: Option<(f64, u64, (u8, f64))> = None;
        for k in self.near(q, ROAD_MATCH_M) {
            let st = &self.strokes[k];
            let (s, d, ts) = st.project(q);
            if d > ROAD_MATCH_M { continue; }
            if !st.feats.iter().any(|f| f.2 == feat && s >= f.0 - FEAT_TOL_M && s <= f.1 + FEAT_TOL_M) { continue; }
            if let Some(t) = t { if absf(dot(t, ts)) < MATCH_COS { continue; } }
            let got = st.tun.iter().find(|r| s >= r.s0 - 1e-6 && s <= r.s1 + 1e-6).map(|r| (r.kind, r.cmin)).unwrap_or((255, f64::NAN));
            if best.map(|b| (d, st.uid) < (b.0, b.1)).unwrap_or(true) { best = Some((d, st.uid, got)); }
        }
        best.map(|b| b.2)
    }

    /// (T1) The portals of the record whose point lies in this square itself (each portal in exactly one square):
    /// (point, outward unit direction, hole reach in (m), map feature there, stroke uid), in stroke order.
    pub fn tunnel_mouths(&self) -> Vec<(P2, P2, f64, String, u64)> {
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
            for r in &st.tun {
                for (on, s, hole, sign) in [(r.mouth0, r.s0, r.hole0, -1.0), (r.mouth1, r.s1, r.hole1, 1.0)] {
                    if !on { continue; }
                    let Some((p, t)) = at(s) else { continue };
                    if !(p[0] >= b[0] && p[0] < b[2] && p[1] >= b[1] && p[1] < b[3]) { continue; }
                    let f = st.feature_at(s).unwrap_or("").to_string();
                    out.push((p, [t[0] * sign, t[1] * sign], hole, f, st.uid));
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
            u(&mut b, st.keep_by.len() as u64);
            for e in &st.keep_by { f(&mut b, e.x); u(&mut b, e.src as u64); f(&mut b, e.p[0]); f(&mut b, e.p[1]); u(&mut b, e.feat.len() as u64); b.extend_from_slice(e.feat.as_bytes()); }
            f(&mut b, st.hand_m);
            u(&mut b, st.floors.len() as u64);
            for a in &st.floors { f(&mut b, *a); }
        }
        // (T1) the tunnel record, only for a square solved with it: the bytes of every other square as before
        if self.tunnels {
            b.extend_from_slice(b"TUN1");
            for (k, st) in self.strokes.iter().enumerate() {
                if st.tun.is_empty() && st.tsnap.is_empty() { continue; }
                u(&mut b, k as u64);
                u(&mut b, st.tun.len() as u64);
                for r in &st.tun {
                    f(&mut b, r.s0); f(&mut b, r.s1);
                    u(&mut b, r.kind as u64 | (r.mouth0 as u64) << 8 | (r.mouth1 as u64) << 9);
                    f(&mut b, r.cmin); f(&mut b, r.hole0); f(&mut b, r.hole1);
                }
                u(&mut b, st.tsnap.len() as u64);
                for q in &st.tsnap { f(&mut b, q.mapped); f(&mut b, q.built); f(&mut b, q.cut); }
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
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n {
                let x = fl(&mut pos)?;
                let src = rd(&mut pos)?;
                if src > KEEP_MAPPED as u64 { return Err("roadsys square: keep source".into()); }
                let p = [fl(&mut pos)?, fl(&mut pos)?];
                let l = rd(&mut pos)? as usize;
                let feat = String::from_utf8(take(&mut pos, l)?).map_err(|e| e.to_string())?;
                st.keep_by.push(KeepBy { x, src: src as u8, feat, p });
            }
            st.hand_m = fl(&mut pos)?;
            let n = rd(&mut pos)? as usize;
            if n > 100_000_000 { return Err("roadsys square: size".into()); }
            for _ in 0..n { st.floors.push(fl(&mut pos)?); }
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
                    sqr.strokes[k].tun.push(crate::tunnel::Run { s0, s1, kind: (fb & 0xff) as u8, mouth0: fb & 0x100 != 0, mouth1: fb & 0x200 != 0, cmin, hole0, hole1 });
                }
                let n = rd(&mut pos)? as usize;
                if n > 1_000_000 { return Err("roadsys square: size".into()); }
                for _ in 0..n { let (a, b2, c) = (fl(&mut pos)?, fl(&mut pos)?, fl(&mut pos)?); sqr.strokes[k].tsnap.push(crate::tunnel::Snap { mapped: a, built: b2, cut: c }); }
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
                 -> (Vec<crate::tunnel::Run>, Vec<crate::tunnel::Snap>) {
    use crate::tunnel::{stroke_record, StrokeIn, SIDE_OFFS, X_MAX};
    let st = &net.strokes[si];
    let (z, g, h) = (&pr.z[si], &pr.g[si], pr.h[si]);
    let m = z.len();
    if m < 2 || g.len() != m { return (Vec::new(), Vec::new()); }
    let len = st.len();
    let s: Vec<f64> = (0..m).map(|i| (i as f64 * h).min(len)).collect();
    let ranges: Vec<(f64, f64)> = st.sup.iter().filter(|u| u.kind == SUP_TUNNEL).map(|u| (u.s0, u.s1)).collect();
    let near = |x: f64| ranges.iter().any(|&(a, b)| x >= a - X_MAX - 10.0 && x <= b + X_MAX + 10.0);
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

/// (689, Codex r240c; tq255, Codex r238a #1 #2) Each kept stroke's keep: its deck ends at a tunnel's mouth
/// (SqStroke::keep_w), made once every kept stroke's record is (its built mouths). A mouth is a portal end of a tunnel:
/// the record's (runs' mouth ends: rule P's snapped portal, not the mapped end) where the stroke has one, else the
/// mapped range's end where no other arm's tunnel goes on (tunnel_goes_on). A deck end is at a mouth when
/// - its own stroke's mouth is within SUP_TOL_M of it (a deck straight into its own tunnel), or
/// - it is the deck end of a joint at a node: an arm D whose deck ends there and an arm T whose mouth is there, each
///   within SUP_TOL_M of the node (two map ends, each with its own tolerance: fort's joint is a deck end 2.14 m before
///   the node and a portal 2.61 m past it), T going on from D (their ways out within JOINT_COS of opposite) and the
///   traffic able to pass from one to the other (one-way strokes: in along one, out along the other). Each arm is in
///   one joint at most: the pairs are taken most opposite first (then by arm order), so two decks at a Y never both
///   claim one mouth and a deck the flow rules out is none.
///   A ground road ending at that node (no deck end of its own there) keeps its end when the deck it hands over to (of
///   the arms whose deck reaches the node, the one its way out is most opposite) is that joint's D: a ramp joining the
///   bridge at its portal (fort's), not a road going on from another deck there.
/// 688 took any end within SUP_TOL_M of anywhere in a tunnel range, any tunnel arm at a node (a side road's), and the
/// mapped ends only (a portal rule P moves out was missed); 689 any deck and any tunnel arm at the node (a Y's second
/// deck, a road going on from a third arm's deck), and a loop's ends as its start.
fn keep_ends(net: &Net, arms: &[Vec<(usize, bool)>], sis: &[usize], strokes: &mut [SqStroke]) {
    let at: BTreeMap<usize, usize> = sis.iter().enumerate().map(|(k, &si)| (si, k)).collect();
    let ns = net.strokes.len();
    // (each stroke's tunnel ranges, in sup order; (693) a mouth is (station, its range's index))
    let ranges: Vec<Vec<(f64, f64)>> = net.strokes.iter().map(|st| st.sup.iter().filter(|u| u.kind == SUP_TUNNEL).map(|u| (u.s0, u.s1)).collect()).collect();
    let rec: Vec<bool> = (0..ns).map(|si| at.get(&si).map(|&k| !strokes[k].tun.is_empty()).unwrap_or(false)).collect();
    let mapped: Vec<Vec<(f64, usize)>> = (0..ns).map(|si| {
        let len = net.strokes[si].len();
        let mut v = Vec::new();
        for (r, &(s0, s1)) in ranges[si].iter().enumerate() {
            if !(s0 <= 1.0 && tunnel_goes_on(net, arms, si, true)) { v.push((s0, r)); }
            if !(s1 >= len - 1.0 && tunnel_goes_on(net, arms, si, false)) { v.push((s1, r)); }
        }
        v
    }).collect();
    // (the record's mouths, each the mouth of the range nearest it, the first of the nearest: pins' owner)
    let range_d = |s: f64, a: f64, b: f64| -> f64 { if s < a { a - s } else if s > b { s - b } else { 0.0 } };
    let built: Vec<Vec<(f64, usize)>> = (0..ns).map(|si| {
        if !rec[si] { return mapped[si].clone(); }
        strokes[at[&si]].mouths().into_iter().map(|m| {
            let mut best: Option<(f64, usize)> = None;
            for (r, &(a, b)) in ranges[si].iter().enumerate() { let d = range_d(m, a, b); if best.map(|x| d < x.0).unwrap_or(true) { best = Some((d, r)); } }
            (m, best.map(|x| x.1).unwrap_or(0))
        }).collect()
    }).collect();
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
    // (one pass over one set of mouths: per kept stroke its keep entries (deck end station, the mouth's stroke, its
    // range, the mouth's station); every mouth within reach gives one, the stations are 692's)
    let pass = |mouths: &[Vec<(f64, usize)>]| -> Vec<Vec<(f64, usize, usize, f64)>> {
        let mouths_at = |o: usize, start: bool| -> Vec<(usize, usize, f64)> {
            mouths[o].iter().filter(|&&(x, _)| { let d = arm_from(net, o, start, x); d >= -SUP_TOL_M && d <= SUP_TOL_M }).map(|&(x, r)| (o, r, x)).collect()
        };
        let mut keep: Vec<Vec<(f64, usize, usize, f64)>> = vec![Vec::new(); sis.len()];
        for a in arms.iter() {
            if a.len() < 2 { continue; }
            let decks: Vec<Option<f64>> = a.iter().map(|&(o, os)| deck_end(o, os)).collect();
            let tmouths: Vec<Vec<(usize, usize, f64)>> = a.iter().map(|&(o, os)| mouths_at(o, os)).collect();
            let mut cand: Vec<(f64, usize, usize)> = Vec::new();
            for (di, &(d, ds)) in a.iter().enumerate() {
                if decks[di].is_none() { continue; }
                for (ti, &(t, ts)) in a.iter().enumerate() {
                    if ti == di || tmouths[ti].is_empty() { continue; }
                    let c = dot(arm_out(net, d, ds), arm_out(net, t, ts));
                    if c > -JOINT_COS { continue; }
                    let flows = (arm_flows_in(net, d, ds) && arm_flows_out(net, t, ts)) || (arm_flows_in(net, t, ts) && arm_flows_out(net, d, ds));
                    if flows { cand.push((c, di, ti)); }
                }
            }
            if cand.is_empty() { continue; }
            cand.sort_by(|p, q| p.0.total_cmp(&q.0).then(p.1.cmp(&q.1)).then(p.2.cmp(&q.2)));
            let mut used = vec![false; a.len()];
            let mut joints: Vec<(usize, usize)> = Vec::new();
            for &(_, di, ti) in &cand {
                if used[di] || used[ti] { continue; }
                used[di] = true;
                used[ti] = true;
                joints.push((di, ti));
            }
            for &(di, ti) in &joints {
                let (d, _) = a[di];
                if let (Some(&k), Some(x)) = (at.get(&d), decks[di]) { for &(t, r, xm) in &tmouths[ti] { keep[k].push((x, t, r, xm)); } }
            }
            // (the ground roads ending here: the deck each hands over to)
            for (ri, &(r, rs)) in a.iter().enumerate() {
                if decks[ri].is_some() || used[ri] { continue; }
                let k = match at.get(&r) { Some(&k) => k, None => continue };
                let mut best: Option<(f64, usize)> = None;
                for (oi, &(o, os)) in a.iter().enumerate() {
                    if oi == ri || !deck_reaches(o, os) { continue; }
                    let c = dot(arm_out(net, r, rs), arm_out(net, o, os));
                    if best.map(|b| c < b.0).unwrap_or(true) { best = Some((c, oi)); }
                }
                if let Some((_, oi)) = best {
                    if let Some(&(_, ti)) = joints.iter().find(|&&(di, _)| di == oi) {
                        let x = if rs { 0.0 } else { net.strokes[r].len() };
                        for &(t, rr, xm) in &tmouths[ti] { keep[k].push((x, t, rr, xm)); }
                    }
                }
            }
        }
        for (k, &si) in sis.iter().enumerate() {
            for u in net.strokes[si].sup.iter().filter(|u| u.kind == SUP_STRUCT) {
                for x in [u.s0, u.s1] {
                    for &(m, r) in &mouths[si] { if absf(x - m) <= SUP_TOL_M { keep[k].push((x, si, r, m)); } }
                }
            }
        }
        keep
    };
    // (693, tq255, Codex r238a #3) the record's pass (built mouths where a kept stroke has a record: keep, as 692) and,
    // where any stroke has one, the mapped pass (what the record-less solve keeps: a tunnel flagged legacy is built so);
    // each entry tagged with its tunnel (legacy_weights picks the active ones by Python's legacy() decision)
    let ka = pass(&built);
    let kb = if rec.iter().any(|&x| x) { pass(&mapped) } else { vec![Vec::new(); sis.len()] };
    let tag = |x: f64, src: u8, t: usize, r: usize, xm: f64| -> KeepBy {
        let (a, b) = ranges[t][r];
        let mid = 0.5 * (a + b);
        let so = &net.strokes[t];
        let feat = so.parts.iter().find(|p| mid >= p.s0 - 1e-6 && mid <= p.s1 + 1e-6)
            .map(|p| feature_of(&net.segs[net.edges[p.edge].seg].fid).to_string()).unwrap_or_default();
        let end = if absf(xm - a) <= absf(xm - b) { a } else { b };
        KeepBy { x, src, feat, p: so.line.at(end).0 }
    };
    for k in 0..sis.len() {
        let mut kk: Vec<f64> = ka[k].iter().map(|e| e.0).collect();
        kk.sort_by(|a, b| a.total_cmp(b));
        kk.dedup_by(|a, b| absf(*a - *b) < 1e-9);
        strokes[k].keep = kk;
        let mut by: Vec<KeepBy> = Vec::new();
        for &(x, t, r, xm) in &ka[k] { by.push(tag(x, if rec[t] { KEEP_BUILT } else { KEEP_FIXED }, t, r, xm)); }
        for &(x, t, r, xm) in &kb[k] { if rec[t] { by.push(tag(x, KEEP_MAPPED, t, r, xm)); } }
        by.sort_by(|a, b| a.x.total_cmp(&b.x).then(a.src.cmp(&b.src)).then(a.feat.cmp(&b.feat))
            .then(a.p[0].total_cmp(&b.p[0])).then(a.p[1].total_cmp(&b.p[1])));
        by.dedup();
        strokes[k].keep_by = by;
    }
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
    let _lay = part::layout(&mut net);
    let t1 = crate::cpu_now();
    let nd = need(&net);
    let win = window(sq);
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
        for u in &st.sup { if u.kind != SUP_GROUND { ss.sup.push((u.s0, u.s1, u.kind, if u.kind == SUP_STRUCT { net::deck_under(*u) - net::LEVEL_MARGIN_M } else { 0.0 })); } }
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
            let deck_there = ends[node].iter().any(|&o| o != si && {
                let so = &net.strokes[o];
                let e = if so.n0 == node { 0.0 } else { so.len() };
                so.sup.iter().any(|u| u.kind == SUP_STRUCT && e >= u.s0 - SUP_TOL_M && e <= u.s1 + SUP_TOL_M)
            });
            if deck_there { ss.hand.push(if start { 0.0 } else { len }); }
        }
        for c in &net.crossings {
            let (sa_, sb_) = (if c.a == si { Some(c.sa) } else { None }, if c.b == si { Some(c.sb) } else { None });
            for x in [sa_, sb_].into_iter().flatten() { if c.upper == si { ss.hand.push(x); ss.floors.push(x); } else { ss.lows.push(x); } }
        }
        // (QP 9) and the edges of each crossed face (the profile's face floors, prof::face_reach's du): holds as the
        // crossing's own station is, so a deck end dropped onto its approach's ground stops at the face's near edge.
        // Held at the centre only, the drop took the deck 1-1.5 m under its floor over the lower road's near side
        // (a 75 m deck's ends dropped 6 m over a motorway carriageway, tq238 F2). Holds only: the ground the profile
        // owns (hand) stays the crossing's
        for c in &net.crossings {
            if c.along || c.upper != si || c.a == c.b { continue; }
            let (us, lo, ls) = if c.a == si { (c.sa, c.b, c.sb) } else { (c.sb, c.a, c.sa) };
            let (du, _, _) = prof::face_reach(&net, si, us, lo, ls);
            for x in [us - du, us + du] { if x > 0.0 && x < len { ss.floors.push(x); } }
        }
        // (M5) its floors over railway lines: held too (a deck end dropped onto its approach stops there)
        for r in net.rail_floors.iter().filter(|r| r.si == si) { ss.hand.push(r.s); ss.floors.push(r.s); }
        ss.floors.sort_by(|a, b| a.partial_cmp(b).unwrap());
        ss.hand.sort_by(|a, b| a.partial_cmp(b).unwrap());
        ss.lows.sort_by(|a, b| a.partial_cmp(b).unwrap());
        ss.hand_m = clampf(0.5 * reach, HAND_MIN_M, HAND_MAX_M);
        if opts.tunnels && st.sup.iter().any(|u| u.kind == SUP_TUNNEL) {
            let (runs, snaps) = tunnel_record(&net, si, &pr, &arms, g_of);
            // (the portals are where the profile owns the ground: the approach meets the floor there, dug down to it
            // where the profile lies under the plans' own (a lows entry: pins_near's dig, faded over hand_m). As hand
            // entries they kept the plans' ground at the mouth, the tunnel's floor was then lifted onto it (tunnelrec's
            // hand-over) and the streets over it lost their floors: Moscow's Garden Ring under Taganskaya Square
            // 2.4 m under the streets, its tube through them)
            // (693, tq255: in mlows, apart from the crossing lows)
            for r in &runs { if r.mouth0 { ss.mlows.push(r.s0); } if r.mouth1 { ss.mlows.push(r.s1); } }
            ss.mlows.sort_by(|a, b| a.total_cmp(b));
            ss.tun = runs;
            ss.tsnap = snaps;
        }
        out.strokes.push(ss);
        sis.push(si);
    }
    keep_ends(&net, &arms, &sis, &mut out.strokes);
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
        for st in &out.strokes { for r in &st.tun { h = net::uid_of("run", &[h, r.s0.to_bits(), r.s1.to_bits(), r.kind as u64, r.mouth0 as u64, r.mouth1 as u64, r.cmin.to_bits(), r.hole0.to_bits(), r.hole1.to_bits()]); } }
    }
    // (689, Codex r240c: the stations whose ground is kept (keep) are in the bytes' checksum and so in the key; squares
    // without any keyed as before)
    for st in &out.strokes { if !st.keep.is_empty() { h = net::uid_of("keep", &[h, st.uid]); for &x in &st.keep { h = net::uid_of("k", &[h, x.to_bits()]); } } }
    // (693, tq255: and each keep entry's tunnel, legacy_weights' choice)
    for st in &out.strokes {
        if st.keep_by.is_empty() { continue; }
        h = net::uid_of("keepby", &[h, st.uid]);
        for e in &st.keep_by { h = net::uid_of("kb", &[h, e.x.to_bits(), e.src as u64, fnv(e.feat.as_bytes()), e.p[0].to_bits(), e.p[1].to_bits()]); }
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
                   pub hand: Vec<f64>, pub low: Vec<f64>,
                   // (637, T1 r5) the same line with any of its stroke's tunnels left off the record (TunnelProfiles' legacy
                   // solve: under water, a record fallback), each tunnel on its own (legacy_weights): the weight before any
                   // tunnel fade (wf), the distance along to the nearest low that is not one of the record's mouths (dbase,
                   // inf: none), the stroke's hand-over reach, and each tunnel range on the stroke (PinTun)
                   pub wf: Vec<f64>, pub dbase: Vec<f64>, pub hand_m: f64, pub tuns: Vec<PinTun>,
                   // (689) per point the kept ground's weight round a deck end at a tunnel's mouth (SqStroke::keep_w): it
                   // takes only the dig of the lows that are not record mouths (dbase's). (693, tq255) Only the entries
                   // whatever is flagged (KEEP_FIXED); the others by tunnel in keeps
                   pub kw: Vec<f64>, pub keeps: Vec<PinKeep> }

/// (693, tq255, Codex r238a #3) The keep entries of one tunnel's mouth on a pin line's stroke (SqStroke::keep_by, one
/// source): the tunnel's map feature and mapped end there (legacy's question), built (KEEP_BUILT: kept unless that
/// tunnel is flagged legacy; else KEEP_MAPPED: only when it is) and per point their keep weight. In (src, feat, p) order.
#[derive(Clone, Debug)]
pub struct PinKeep { pub feat: String, pub p: P2, pub built: bool, pub kw: Vec<f64> }

/// (637) One tunnel range on a pin line's stroke: its map feature, the distance along from the line to it and the
/// nearest end of it (the first of the nearest in station order), and per point the distance along to the range (dt)
/// and to the lows that are its record mouths (dm, inf: none).
#[derive(Clone, Debug)]
pub struct PinTun { pub feat: String, pub dist: f64, pub p: P2, pub dt: Vec<f64>, pub dm: Vec<f64> }

/// (637, T1 r5) A pin line's (weight, low) with the tunnels flagged in legacy (one per PinTun, in its order) as the
/// record leaves them: their fade on the weight (TUNNEL_FADE_M past the range, as without the record) and none of
/// their mouths among the lows; the record's own (no fade, its mouths dug) round the rest. None flagged: the line's
/// own w / low, bit for bit; all flagged: the line as a square without the record has it, bit for bit (one distance
/// taken through smooth, as pins does). A service road beside a record-built motorway mouth keeps the dig that mouth
/// needs although another tunnel on its stroke is a fallback (I-395 N, round 4: CS 20 -> 42).
/// (689) low is the dig weight (SqStroke::dig_w): the base lows' weight less the kept ground's (kw), or the mouths' of the
/// tunnels the record builds, the larger.
/// (693, tq255, Codex r238a #3) The kept ground's weight is the fixed entries' (kw) and those of each keep group (kws,
/// PinKeep's, in its order) that the same decision makes active: a built mouth's unless its tunnel is flagged (klegacy),
/// a mapped end's only when it is. 689-692 kept the built mouth's keep under legacy (a rule-P mouth the legacy solve
/// never digs saved the crossing cut beside it). None flagged: max(kw, built groups) is keep_w (smooth is monotone).
#[allow(clippy::too_many_arguments)]
pub fn legacy_weights(wf: &[f64], dbase: &[f64], kw: &[f64], hand_m: f64, dts: &[&[f64]], dms: &[&[f64]], legacy: &[bool],
                      kws: &[&[f64]], kbuilt: &[bool], klegacy: &[bool]) -> (Vec<f64>, Vec<f64>) {
    let n = wf.len();
    let (mut w, mut low) = (Vec::with_capacity(n), Vec::with_capacity(n));
    let lw = |d: f64| if d.is_finite() { smooth(1.0 - d / hand_m.max(1.0)) } else { 0.0 };
    for i in 0..n {
        let mut dt = f64::INFINITY;
        let mut dm = f64::INFINITY;
        for (t, &leg) in legacy.iter().enumerate() {
            if leg { dt = dt.min(dts[t][i]); } else { dm = dm.min(dms[t][i]); }
        }
        let mut k = kw[i];
        for (g, &b) in kbuilt.iter().enumerate() { if b != klegacy[g] { k = k.max(kws[g][i]); } }
        let wt = if dt.is_finite() { smooth(dt / TUNNEL_FADE_M) } else { 1.0 };
        w.push(wf[i] * wt);
        low.push(((1.0 - k) * lw(dbase[i])).max(lw(dm)));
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
        let owner = |m: f64| -> Option<usize> {
            let mut best: Option<(f64, usize)> = None;
            for (t, &(a, b)) in tunnels.iter().enumerate() { let d = range_d(m, a, b); if best.map(|x| d < x.0).unwrap_or(true) { best = Some((d, t)); } }
            best.map(|x| x.1)
        };
        let mut base_lows: Vec<f64> = st.lows.clone();
        let mut tun_lows: Vec<Vec<f64>> = vec![Vec::new(); tunnels.len()];
        for &x in &st.mlows { if let Some(t) = owner(x) { tun_lows[t].push(x); } else { base_lows.push(x); } }
        // (693, tq255) the keep entries: the fixed ones, and per (source, tunnel) the others (keep_by is in that order
        // within a station; grouped here by first appearance in (src, feat, p) order)
        let keep_fixed: Vec<f64> = st.keep_by.iter().filter(|e| e.src == KEEP_FIXED).map(|e| e.x).collect();
        let mut kgroups: Vec<(u8, String, P2, Vec<f64>)> = Vec::new();
        for e in st.keep_by.iter().filter(|e| e.src != KEEP_FIXED) {
            match kgroups.iter_mut().find(|g| g.0 == e.src && g.1 == e.feat && g.2[0].to_bits() == e.p[0].to_bits() && g.2[1].to_bits() == e.p[1].to_bits()) {
                Some(g) => g.3.push(e.x),
                None => kgroups.push((e.src, e.feat.clone(), e.p, vec![e.x])),
            }
        }
        kgroups.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)).then(a.2[0].total_cmp(&b.2[0])).then(a.2[1].total_cmp(&b.2[1])));
        let kwt = |xs: &[f64], s: f64| -> f64 {
            let d = xs.iter().fold(f64::INFINITY, |m, &x| m.min(absf(s - x)));
            if d.is_finite() { smooth(1.0 - d / st.hand_m.max(1.0)) } else { 0.0 }
        };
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
                    if let Some(mut p) = cur.take() { if p.pts.len() >= 2 { p.half = clampf(p.half, 1.5, HALF_MAX_M); out.push(p); } }
                };
                for (k, &s) in ss.iter().enumerate() {
                    let keep = inn[k] || (k > 0 && inn[k - 1]) || (k + 1 < ss.len() && inn[k + 1]);
                    let feat = st.feature_at(s).unwrap_or("").to_string();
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
                    let c = cur.get_or_insert_with(|| PinRaw { feat: feat.clone(), pts: Vec::new(), tan: Vec::new(), w: Vec::new(), share: Vec::new(), half: 0.0, hand: Vec::new(), low: Vec::new(),
                                                               wf: Vec::new(), dbase: Vec::new(), hand_m: st.hand_m, kw: Vec::new(),
                                                               keeps: if !sqr.tunnels { Vec::new() } else { kgroups.iter().map(|g| PinKeep { feat: g.1.clone(), p: g.2, built: g.0 == KEEP_BUILT, kw: Vec::new() }).collect() },
                                                               tuns: if !sqr.tunnels { Vec::new() } else { tunnels.iter().map(|&(a, b)| PinTun { feat: st.feature_at(0.5 * (a + b)).unwrap_or("").to_string(), dist: f64::INFINITY, p: [0.0, 0.0], dt: Vec::new(), dm: Vec::new() }).collect() } });
                    // (687, tq240 S1: the kept ground's weight is 0 wherever a low digs, so pins_near's
                    // (1 - hand) * low is the dig; 689: low is the dig's weight, dig_w: the crossing lows' save round a
                    // deck end at a tunnel's mouth (keep), the record's mouths' own whatever is near)
                    let lw = low_w(s);
                    c.hand.push(if lw > 0.0 { 0.0 } else { hand_w(s) });
                    c.low.push(if lw > 0.0 { st.dig_w(s) } else { 0.0 });
                    // (each tunnel range on the stroke: its distances, and the line's nearest end of it, first of the nearest
                    // in station order; with the record only)
                    if sqr.tunnels {
                        c.wf.push(wf.max(hand_w(s)));
                        c.dbase.push(near_d(&base_lows, s));
                        c.kw.push(kwt(&keep_fixed, s));
                        for (g, kg) in kgroups.iter().enumerate() { c.keeps[g].kw.push(kwt(&kg.3, s)); }
                    }
                    for (t, &(a, b)) in tunnels.iter().enumerate().take(if sqr.tunnels { usize::MAX } else { 0 }) {
                        let d = range_d(s, a, b);
                        let u = &mut c.tuns[t];
                        u.dt.push(d);
                        u.dm.push(near_d(&tun_lows[t], s));
                        if d < u.dist {
                            u.dist = d;
                            u.p = line_at(if s < a { a } else if s > b { b } else { s }).0;
                        }
                    }
                    c.pts.push(p);
                    c.tan.push(t);
                    // (never faded at the deck end it hands over to, M3: a section's free end there left the approach 1 m
                    // over the deck's end, Springfield)
                    c.w.push(wf.max(hand_w(s)) * wt);
                    c.share.push(1.0 - SHARE_DROP * near(s).min(SHARE_REACH_M) / SHARE_REACH_M);
                    let hw = half_at(s);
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

    /// (QP 9, tq238 F2) The holds of a deck over a wide road are the crossed face's edges too, so a deck end dropped
    /// onto its approach's ground keeps the floor over the whole road under it. The numbers of the place it was found at:
    /// a 75 m secondary deck square over a 14 m motorway carriageway, the profile's deck ends 6 m over the plans'
    /// approach ground. Held at the crossing's centre only, the drop ran from there: 6 m x 8 / 37.5 = 1.3 m under the
    /// floor over the carriageway's edge + 1 m.
    #[test]
    fn a_dropped_deck_end_keeps_the_floor_over_the_whole_crossed_face() {
        let up = seg("m|0", &[[400.0, 1000.0], [1600.0, 1000.0]], 4, 0, 60.0, &[], Some((0.46875, 0.53125)));
        let mut lo = seg("q|0", &[[1000.0, 400.0], [1000.0, 1600.0]], 1, 1, 110.0, &[], None);
        lo.cls_s = "motorway".into(); lo.lanes = 4; lo.pave = 16.0; lo.drive = 14.0;
        let p = Place { segs: vec![up, lo], ..Default::default() };
        prof::store_clear();
        let sq = solve(&p, (0, 0), &|q: &[P2]| vec![656.0; q.len()], Opts::default());
        let st = sq.strokes.iter().find(|s| s.feature_at(600.0) == Some("m")).expect("the deck's stroke");
        let us = 600.0;
        assert!(st.floors.iter().any(|&x| absf(x - us) < 0.5), "{:?}", st.floors);
        // the deck part (the mapped bridge, 562.5 - 637.5) and its heights; both ends dropped 6 m
        let (s0, s1) = (562.5, 637.5);
        let (mut pts, mut z) = (Vec::new(), Vec::new());
        let mut x = s0;
        while x <= s1 + 1e-9 { pts.push([400.0 + x, 1000.0]); z.push(st.at(x)); x += 2.5; }
        let holds: Vec<f64> = st.floors.iter().map(|&x| x - s0).collect();
        let ends = (z[0] - 6.0, z[z.len() - 1] - 6.0);
        let lifts = crate::endmatch::lifts_held(&[(pts.clone(), z)], &[ends], 3.0, 12.0, &[holds]);
        assert!(absf(lifts[0][0] + 6.0) < 1e-9 && absf(lifts[0][lifts[0].len() - 1] + 6.0) < 1e-9, "{:?}", lifts[0]);
        // over the carriageway (7 m each side of its centre) + 1 m: no drop
        for (q, l) in pts.iter().zip(&lifts[0]) {
            if absf(q[0] - 1000.0) <= 8.0 { assert!(absf(*l) < 1e-9, "x {}: dropped {} under its floor", q[0], l); }
        }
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
        let mouths: Vec<f64> = st.tun.iter().flat_map(|r| [(r.mouth0, r.s0), (r.mouth1, r.s1)]).filter(|m| m.0).map(|m| m.1).collect();
        assert!(!mouths.is_empty(), "{:?}", st.tun);
        for m in mouths {
            assert!(st.mlows.iter().any(|&x| absf(x - m) < 1e-9), "{} not in mlows {:?}", m, st.mlows);
            assert!(!st.hand.iter().any(|&x| absf(x - m) < 1e-9), "{} in hand {:?}", m, st.hand);
        }
    }

    /// (693) legacy_weights over a pin line: its tunnels flagged (flags, PinTun order) and its keep groups' (kflags).
    fn leg(l: &PinRaw, flags: &[bool], kflags: &[bool]) -> (Vec<f64>, Vec<f64>) {
        let dts: Vec<&[f64]> = l.tuns.iter().map(|u| u.dt.as_slice()).collect();
        let dms: Vec<&[f64]> = l.tuns.iter().map(|u| u.dm.as_slice()).collect();
        let kws: Vec<&[f64]> = l.keeps.iter().map(|k| k.kw.as_slice()).collect();
        let kb: Vec<bool> = l.keeps.iter().map(|k| k.built).collect();
        legacy_weights(&l.wf, &l.dbase, &l.kw, l.hand_m, &dts, &dms, flags, &kws, &kb, kflags)
    }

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
        let mouths: Vec<f64> = st.tun.iter().flat_map(|r| [(r.mouth0, r.s0), (r.mouth1, r.s1)]).filter(|m| m.0).map(|m| m.1).collect();
        assert!(mouths.len() >= 2, "{:?}", st.tun);
        let lines = pins(&sq);
        let (mut seen_both, mut dug) = (false, 0);
        for l in &lines {
            assert_eq!(l.wf.len(), l.pts.len());
            if l.tuns.len() < 2 { continue; }
            seen_both = true;
            let dts: Vec<&[f64]> = l.tuns.iter().map(|u| u.dt.as_slice()).collect();
            let dms: Vec<&[f64]> = l.tuns.iter().map(|u| u.dm.as_slice()).collect();
            let (w0, low0) = leg(l, &[false, false], &vec![false; l.keeps.len()]);
            for i in 0..w0.len() {
                assert_eq!(w0[i].to_bits(), l.w[i].to_bits(), "w at {}", i);
                assert_eq!(low0[i].to_bits(), l.low[i].to_bits(), "low at {}", i);
            }
            let (w1, low1) = leg(l, &[true, true], &vec![false; l.keeps.len()]);
            for i in 0..w1.len() {
                let dt = dts[0][i].min(dts[1][i]);
                assert_eq!(w1[i].to_bits(), (l.wf[i] * smooth(dt / TUNNEL_FADE_M)).to_bits());
                let want = if l.dbase[i].is_finite() { smooth(1.0 - l.dbase[i] / l.hand_m.max(1.0)) } else { 0.0 };
                assert_eq!(low1[i].to_bits(), want.to_bits());
            }
            // the second tunnel left off the record: round the first one's mouths the line is still dug, unfaded
            let (w2, low2) = leg(l, &[false, true], &vec![false; l.keeps.len()]);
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
            assert_eq!(l.kw.len(), l.pts.len());
            for (i, q) in l.pts.iter().enumerate() {
                let x = q[0] - 400.0;
                if l.low[i] > 0.0 { assert!(l.hand[i] == 0.0 && absf(l.low[i] - st.dig_w(x)) < 1e-9, "station {}", x); }
                if absf(x - m) < 1.0 { seen += 1; assert!(l.low[i] > 0.99, "station {}: low {}", x, l.low[i]); }
            }
            let (w0, low0) = leg(&l, &vec![false; l.tuns.len()], &vec![false; l.keeps.len()]);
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

    /// (689) Rule P moves a portal out (the ground just outside the mapped end stands over D_CUT): the built mouth is
    /// the mouth keep_ends reads. The mapped end is 6 m past the deck's end (494; no keep by it), the built one within
    /// SUP_TOL_M of the deck's end: the deck end keeps.
    #[test]
    fn a_deck_end_at_a_mouth_rule_p_moved_out_keeps() {
        let cliff = |pts: &[P2]| -> Vec<f64> {
            pts.iter().map(|q| if q[0] > 893.0 && q[0] < 1120.0 { 250.0 } else { 50.0 }).collect()
        };
        prof::store_clear();
        let sq = solve(&gap_place(494.0, 6.0), (0, 0), &cliff, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        assert!(st.tsnap.iter().any(|s| absf(s.mapped - 500.0) < 0.5 && s.built < 496.5), "snaps {:?} tun {:?}", st.tsnap, st.tun);
        let mouths = st.mouths();
        assert!(mouths.iter().any(|&x| absf(x - 494.0) < 2.5), "mouths {:?}", mouths);
        assert!(st.keep.iter().any(|&x| absf(x - 494.0) < 0.5), "keep {:?}", st.keep);
        // (record off: the mapped end, 6 m off, keeps nothing)
        prof::store_clear();
        let sq0 = solve(&gap_place(494.0, 6.0), (0, 0), &cliff, Opts::default());
        let st0 = sq0.strokes.iter().find(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        assert!(st0.keep.is_empty(), "keep {:?}", st0.keep);
    }

    /// (tq255, Codex r238a #3) The tunnel of the rule-P test flagged legacy (Python's TunnelProfiles.feature_legacy: the
    /// record does not build it; the old solve builds it from its mapped ends): the keep its built mouth gave the deck end
    /// (494) goes with it. The mapped end is 6 m off the deck's end and keeps nothing, so the crossing low at 470 is dug
    /// whole (low = lw(dbase)). 689-692 kept the built mouth's kw under legacy (the crossing cut lost beside a mouth the
    /// legacy builder never digs).
    #[test]
    fn a_legacy_tunnel_takes_the_keep_of_its_mapped_mouth() {
        let cliff = |pts: &[P2]| -> Vec<f64> {
            pts.iter().map(|q| if q[0] > 893.0 && q[0] < 1120.0 { 250.0 } else { 50.0 }).collect()
        };
        prof::store_clear();
        let sq = solve(&gap_place(494.0, 6.0), (0, 0), &cliff, Opts { tunnels: true, ..Default::default() });
        let st = sq.strokes.iter().find(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        assert!(st.keep_w(470.0) > 0.05, "keep_w(470) {} keep {:?}", st.keep_w(470.0), st.keep);
        // (the entry is the built mouth's, tagged with r's tunnel at its mapped west end (900, 1000); no mapped one)
        assert!(st.keep_by.iter().any(|e| absf(e.x - 494.0) < 0.5 && e.src == KEEP_BUILT && e.feat == "r" && absf(e.p[0] - 900.0) < 0.5), "keep_by {:?}", st.keep_by);
        assert!(!st.keep_by.iter().any(|e| e.src == KEEP_MAPPED), "keep_by {:?}", st.keep_by);
        let mut seen = 0;
        for l in pins(&sq).into_iter().filter(|l| l.feat == "r") {
            let lw = |d: f64| if d.is_finite() { smooth(1.0 - d / l.hand_m.max(1.0)) } else { 0.0 };
            let (_, low) = leg(&l, &vec![true; l.tuns.len()], &l.keeps.iter().map(|k| k.feat == "r").collect::<Vec<bool>>());
            for i in 0..low.len() {
                if lw(l.dbase[i]) > 0.05 { seen += 1; }
                assert!(low[i] >= lw(l.dbase[i]) - 1e-12, "station {}: low {} lw(dbase) {}", l.pts[i][0] - 400.0, low[i], lw(l.dbase[i]));
            }
        }
        assert!(seen > 0, "no pin point round the crossing low");
    }

    /// (tq255, Codex r238a #3) A crossing low at the very station of a record mouth stays a crossing low: 689-692 told the
    /// two apart by station, so it was taken for the mouth (its dig the mouth's, gone with a legacy flag) and the base
    /// lows (low_parts_w's, pins' dbase) never saw it.
    #[test]
    fn a_crossing_low_at_a_record_mouths_station_stays_a_crossing_low() {
        prof::store_clear();
        let mut sq = solve(&gap_place(492.0, 2.6), (0, 0), &gap_hill, Opts { tunnels: true, ..Default::default() });
        let k = sq.strokes.iter().position(|x| x.feature_at(470.0) == Some("r")).expect("the ramp's stroke");
        let m = *sq.strokes[k].mouths().iter().find(|&&x| absf(x - 494.6) < 0.5).expect("the mouth");
        // (a lower road crossing at the mouth's own station: a crossing low, as solve's crossings loop pushes it)
        sq.strokes[k].lows.push(m);
        sq.strokes[k].lows.sort_by(|a, b| a.total_cmp(b));
        assert_eq!(sq.strokes[k].low_parts_w(m).0, 1.0, "lows {:?}", sq.strokes[k].lows);
        let mut seen = 0;
        for l in pins(&sq).into_iter().filter(|l| l.feat == "r") {
            for i in 0..l.pts.len() {
                let x = l.pts[i][0] - 400.0;
                if absf(x - m) < 20.0 { seen += 1; }
                assert!(l.dbase[i] <= absf(x - m) + 1e-9, "station {}: dbase {}", x, l.dbase[i]);
            }
        }
        assert!(seen > 0, "no pin point near the mouth");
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

    /// (693, tq255, Codex r238a #3) A joint's keep entries are tagged with the tunnel arm's tunnel (another stroke: t, at
    /// its mapped end by the node), on the deck end and on the ramp handing over to it; without the record all are
    /// KEEP_FIXED and their stations are keep's.
    #[test]
    fn a_joints_keep_entries_carry_the_tunnel_arms_tunnel() {
        prof::store_clear();
        let sq = solve(&joint_place(false, 0.0, 2.6), (0, 0), &|q: &[P2]| vec![50.0; q.len()], Opts::default());
        let mut n = 0;
        for st in sq.strokes.iter().filter(|x| !x.keep.is_empty()) {
            let xs: Vec<f64> = st.keep_by.iter().map(|e| e.x).collect();
            assert_eq!(xs, st.keep, "keep_by {:?}", st.keep_by);
            for e in &st.keep_by {
                assert!(e.src == KEEP_FIXED && e.feat == "t" && absf(e.p[0] - 1002.6) < 0.5 && absf(e.p[1] - 1000.0) < 0.5, "{:?}", e);
                n += 1;
            }
        }
        assert!(n >= 2, "entries {}", n);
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
}
