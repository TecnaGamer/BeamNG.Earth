//! M4 (BNE_ROADSYS=surface): bridge decks drawn from the road system's own surface faces.
//!
//! The planar partition (part.rs) of a tile's delivered strokes is built in the tile's own frame; its faces on a
//! STRUCTURE support are the deck: its top (drawn road and collider alike, one face set), the slab under it and the
//! parapets on its free edges. Nothing of the per-way deck chain (slabs, pads, welds, merges, trims) takes part.
//!
//! - Heights: every knot of a structure stroke within EXT_M of its structure takes the height today's chain solve
//!   gives that map feature's deck (`lines`: (feature, points (n, 3)) of the deck builder's parts, the same profile the
//!   terrain and the hand-over were made for), the knot projected on the nearest such line of its own feature within
//!   MATCH_OFF_M; past a line's end, its end grade carries on. A structure interval with a knot near the tile that no
//!   line holds is a recorded fallback (its feature listed: the caller keeps today's deck for it); its faces are left
//!   out.
//! - Faces: the structure faces within KEEP_M of the tile's box (strips and zones; per face its kind, map feature and
//!   the structure's drawn depth).
//! - Free edges: an edge of a kept face used by no other face of the partition, not on a row (a deck end or a cut
//!   joint: never a parapet across the road) and with no drivable face at its height just outside it. Chained into runs
//!   (the face on the left), each widened outward by STRIP_W (the parapet's base, part of the slab's top: K_STRIP
//!   faces) and its outer line returned for the parapet.
//! - Markings (mark.rs) whose triangles lie on a kept face at its height.
//!
//! Pure: IEEE + - * / and sqrt only, integer-mm topology from part.rs, BTreeMap / sorted orders only.
use crate::geom::*;
use crate::io::Place;
use crate::net::{self, Net, Opts, K_ZONE, SUP_STRUCT};
use crate::{gorecut, mark, nosefill, part, prof, product};
use std::collections::{BTreeMap, BTreeSet};

pub const K_STRIP: u8 = 9;
/// the filled gap to a twin deck (no parapet; the caller gives it a thin slab: no walls between the twins)
pub const K_MEDIAN: u8 = 10;
/// m a parapet's base reaches past the deck's free edge (roadmesh.PARAPET_W)
pub const STRIP_W: f64 = 0.45;
/// m a knot may lie off its feature's deck line and still take its height
pub const MATCH_OFF_M: f64 = 4.0;
/// m past a structure's ends its stroke's knots take the deck's heights (its end grade carried on past the line's end)
pub const EXT_M: f64 = 12.0;
/// m round the tile's box the faces are kept (the caller clips them to the box)
pub const KEEP_M: f64 = 30.0;
/// m outward from a free edge's middle a drivable face at its height (within COVER_DZ_M) makes it no free edge
pub const COVER_OUT_M: f64 = 0.3;
pub const COVER_DZ_M: f64 = 0.5;
/// m outward from a free edge a structure face at its height makes a twin (the gap filled to its middle, no parapet)
pub const TWIN_M: f64 = 3.0;
const TWIN_STEP_M: f64 = 0.25;
/// (M5) m a twin median's probed half gap is refined to
const MEDIAN_TOL_M: f64 = 0.01;
/// (M5) cos 25 deg: a twin found past TWIN_M runs this near parallel to the free edge
const TWIN_PAR_COS: f64 = 0.9063077870366499;
/// m a twin deck's face may lie above or below the free edge (decks side by side parting in height: no parapet
/// between them until they are a level apart)
pub const TWIN_DZ_M: f64 = 1.5;
/// (#1457) m a twin deck lies lower for the higher one to keep its parapet: a car driving off its edge fell onto the other.
pub const LEDGE_M: f64 = 0.5;
/// m at most a strip widens to the map's paved half width
pub const WIDEN_MAX_M: f64 = 8.0;
/// m a strip's width changes at most per m along the edge (#1749: the map's paved width stepping by metres at a joint
/// put a jog in the parapet; the wider side now tapers off over the narrower one)
pub const WIDEN_RATE: f64 = 0.1;
/// m a side road's mouth lies above or below the bridge it joins at most (the lanes of the bridge stay near even)
pub const SIDE_STEP_M: f64 = 0.3;
const CELL_M: f64 = 8.0;
/// m past a ground end the ground it is brought onto is read (roadsys.END_PAST_M)
pub const END_PAST_M: f64 = 0.5;
/// the ground ends' blend: m of mismatch at most (more: a profile matter, left as it is), the vertical curve's
/// curvature limit (1/m: 0.25 g at 70 mph), its length's bounds (m; at most half the structure)
pub const BLEND_MAX_M: f64 = 1.5;
pub const BLEND_A: f64 = 0.0025;
pub const BLEND_MIN_M: f64 = 8.0;
pub const BLEND_LEN_MAX_M: f64 = 45.0;
/// m between a structure stroke's knots (at most)
pub const NOSE_LEVEL_M: f64 = 15.0;   // m of a ground road either side of a ramp deck's nose on it, held at the deck's height
pub const KNOT_M: f64 = 1.0;

pub struct DeckLine { pub feat: String, pub p: Vec<[f64; 3]> }

pub struct Run { pub p: Vec<[f64; 3]>, pub out: Vec<P2>, pub closed: bool, pub feat: i32 }

#[derive(Default)]
pub struct Decks {
    pub v: Vec<[f64; 3]>,
    pub t: Vec<[u32; 3]>,
    pub kind: Vec<u8>,
    pub feat: Vec<i32>,          // index into feats (-1: none)
    pub depth: Vec<f64>,         // the structure's drawn depth (0: unknown)
    pub feats: Vec<String>,
    pub runs: Vec<Run>,
    pub mv: Vec<[f64; 3]>,
    pub mt: Vec<[u32; 3]>,
    pub mc: Vec<u8>,
    pub fallback: Vec<String>,
    pub json: String,
}

fn bbox_of(p: &[P2]) -> [f64; 4] {
    let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
    for q in p { b[0] = b[0].min(q[0]); b[1] = b[1].min(q[1]); b[2] = b[2].max(q[0]); b[3] = b[3].max(q[1]); }
    b
}

fn grow(b: [f64; 4], d: f64) -> [f64; 4] { [b[0] - d, b[1] - d, b[2] + d, b[3] + d] }

fn inside(b: [f64; 4], p: P2) -> bool { p[0] >= b[0] && p[0] <= b[2] && p[1] >= b[1] && p[1] <= b[3] }

/// A chain's edge line as drawn: its vertices and their outer ones (in Decks::v), these in the plane, their normals.
struct Edged { inner: Vec<u32>, outer: Vec<u32>, pts3: Vec<[f64; 3]>, nrm: Vec<P2>, ledge: Vec<bool>, first: i32 }

/// A deck line's height at q: (lateral offset, height) of the nearest point (past an end: the end grade carried on,
/// up to EXT_M), or None.
fn line_z(l: &DeckLine, q: P2) -> Option<(f64, f64)> {
    let n = l.p.len();
    if n < 2 { return None; }
    let xy = |i: usize| [l.p[i][0], l.p[i][1]];
    let mut best: Option<(f64, f64)> = None;
    for k in 0..n - 1 {
        let (a, b) = (xy(k), xy(k + 1));
        let ab = sub(b, a);
        let l2 = dot(ab, ab);
        if !(l2 > 1e-12) { continue; }
        let u = dot(sub(q, a), ab) / l2;
        let (d, z) = if u < 0.0 && k == 0 || u > 1.0 && k == n - 2 {
            // past an end: along the end's own direction, the end grade over its last ~5 m
            let (e, inner) = if u < 0.0 { (0usize, 1usize) } else { (n - 1, n - 2) };
            let pe = xy(e);
            let mut j = inner;
            let mut run = norm(sub(pe, xy(j)));
            while run < 5.0 && ((e == 0 && j + 1 < n) || (e != 0 && j > 0)) {
                j = if e == 0 { j + 1 } else { j - 1 };
                run = norm(sub(pe, xy(j)));
            }
            let Some(tg) = unit(sub(pe, xy(inner))) else { continue };
            let past = dot(sub(q, pe), tg);
            if past > EXT_M { continue; }
            let lat = absf(cross(tg, sub(q, pe)));
            let g = if run > 1e-6 { (l.p[e][2] - l.p[j][2]) / run } else { 0.0 };
            (lat, l.p[e][2] + g * past)
        } else {
            let u = clampf(u, 0.0, 1.0);
            let m = lerp(a, b, u);
            (norm(sub(q, m)), l.p[k][2] + (l.p[k + 1][2] - l.p[k][2]) * u)
        };
        if best.map(|x| d < x.0).unwrap_or(true) { best = Some((d, z)); }
    }
    best
}

/// A uniform grid over triangles' 2D boxes (cell CELL_M): the triangles that may hold a point.
struct Grid { cells: BTreeMap<(i64, i64), Vec<u32>> }

impl Grid {
    fn new(v: &[[i64; 3]], t: &[[u32; 3]], pick: &[u32]) -> Grid {
        let mut cells: BTreeMap<(i64, i64), Vec<u32>> = BTreeMap::new();
        for &ti in pick {
            let tr = t[ti as usize];
            let xs = [v[tr[0] as usize][0], v[tr[1] as usize][0], v[tr[2] as usize][0]];
            let ys = [v[tr[0] as usize][1], v[tr[1] as usize][1], v[tr[2] as usize][1]];
            let c = |w: i64| ((w as f64 / 1000.0) / CELL_M).floor() as i64;
            let (i0, i1) = (c(*xs.iter().min().unwrap()), c(*xs.iter().max().unwrap()));
            let (j0, j1) = (c(*ys.iter().min().unwrap()), c(*ys.iter().max().unwrap()));
            if (i1 - i0) * (j1 - j0) > 400 { continue; }
            for i in i0..=i1 { for j in j0..=j1 { cells.entry((i, j)).or_default().push(ti); } }
        }
        Grid { cells }
    }
    /// The heights at p of the triangles holding it (in order of the triangles' indices).
    fn heights(&self, v: &[[i64; 3]], t: &[[u32; 3]], p: P2, out: &mut Vec<(u32, f64)>) {
        out.clear();
        let key = ((p[0] / CELL_M).floor() as i64, (p[1] / CELL_M).floor() as i64);
        let Some(list) = self.cells.get(&key) else { return };
        let q = mm2(p);
        for &ti in list {
            let tr = t[ti as usize];
            let a = [v[tr[0] as usize][0], v[tr[0] as usize][1]];
            let b = [v[tr[1] as usize][0], v[tr[1] as usize][1]];
            let c = [v[tr[2] as usize][0], v[tr[2] as usize][1]];
            let o = orient(a, b, c);
            if o == 0 { continue; }
            let (w0, w1, w2) = (orient(b, c, q), orient(c, a, q), orient(a, b, q));
            let ins = if o > 0 { w0 >= 0 && w1 >= 0 && w2 >= 0 } else { w0 <= 0 && w1 <= 0 && w2 <= 0 };
            if !ins { continue; }
            let (f0, f1, f2) = (w0 as f64 / o as f64, w1 as f64 / o as f64, w2 as f64 / o as f64);
            let z = (v[tr[0] as usize][2] as f64 * f0 + v[tr[1] as usize][2] as f64 * f1 + v[tr[2] as usize][2] as f64 * f2) / 1000.0;
            out.push((ti, z));
        }
    }
}

/// The structure strokes and their boxes grown by their widest mapped half width (widen_out's candidates).
fn struct_boxes(net: &Net) -> Vec<(usize, [f64; 4])> {
    let mut out = Vec::new();
    for (si, st) in net.strokes.iter().enumerate() {
        if !st.sup.iter().any(|u| u.kind == SUP_STRUCT) || st.line.p.is_empty() { continue; }
        let half = st.parts.iter().map(|p| net.segs[net.edges[p.edge].seg].pave * 0.5).fold(0.0f64, f64::max);
        out.push((si, grow(bbox_of(&st.line.p), half + 1.0)));
    }
    out
}

/// m a free edge's strip widens at point q, facing out: to the farthest mapped paved edge (line +- the map's paved
/// half width) of any structure stroke whose mapped band holds q, across it (within 60 deg of its normal), past q
/// outward; at most WIDEN_MAX_M. own: the edge's stroke (its map level), usize::MAX for a zone's edge. (M5: any stroke's, not only the edge's own: a ramp mapped beside the main deck
/// before its nose, its line 1.5 m past the main deck's faces, had the parapet across its mapped lanes, I-95)
fn widen_out(net: &Net, sts: &[(usize, [f64; 4])], cuts: &gorecut::Cuts, q: P2, out: P2, own: usize) -> f64 {
    let lvl = if own == usize::MAX { None } else { let st = &net.strokes[own]; Some(st.support_at(st.line.project(q, 0.0, st.len()).0).level) };
    let mut best = 0.0f64;
    for &(sj, b) in sts {
        if !inside(b, q) { continue; }
        let st = &net.strokes[sj];
        let (s_, off) = st.line.project(q, 0.0, st.len());
        if st.support_at(s_).kind != SUP_STRUCT { continue; }
        let part = st.parts.iter().find(|p| s_ >= p.s0 - 1e-6 && s_ <= p.s1 + 1e-6).unwrap_or(&st.parts[0]);
        let half = net.segs[net.edges[part.edge].seg].pave * 0.5;
        let half = half.min(cuts.half(sj, s_, if off >= 0.0 { 0 } else { 1 }));
        if !(half > 0.0) || absf(off) >= half { continue; }
        // (a stroke running along the edge (within 25 deg) at its own map level: never one crossing it or one over it,
        // whose mapped band filled the gap between two carriageways round a ramp crossing them, I-95)
        if let Some(l) = lvl { if st.support_at(s_).level != l { continue; } }
        let t = st.line.at(s_).1;
        let c = dot(out, [-t[1], t[0]]);
        if absf(c) < TWIN_PAR_COS { continue; }
        let ext = if c > 0.0 { half.min(cuts.half(sj, s_, 0)) - off } else { half.min(cuts.half(sj, s_, 1)) + off };
        if ext > best { best = ext; }
    }
    best.min(WIDEN_MAX_M)
}

/// m a free edge's strip may widen at point q, facing out, before it passes a shoulder drawn in (gorecut.rs) of a
/// structure stroke whose mapped band holds q: a tapering strip stops there too (Lake Street's ramp in Chicago, #1785:
/// tapered back out over the Kennedy Expressway's lane). Infinite where none is drawn in.
fn cut_room(net: &Net, sts: &[(usize, [f64; 4])], cuts: &gorecut::Cuts, q: P2, out: P2) -> f64 {
    let mut room = f64::INFINITY;
    if cuts.is_empty() { return room; }
    for &(sj, b) in sts {
        if !inside(b, q) { continue; }
        let st = &net.strokes[sj];
        let (s, off) = st.line.project(q, 0.0, st.len());
        if st.support_at(s).kind != SUP_STRUCT { continue; }
        let part = st.parts.iter().find(|p| s >= p.s0 - 1e-6 && s <= p.s1 + 1e-6).unwrap_or(&st.parts[0]);
        let half = net.segs[net.edges[part.edge].seg].pave * 0.5;
        if absf(off) >= half { continue; }
        let t = st.line.at(s).1;
        let c = dot(out, [-t[1], t[0]]);
        if absf(c) < TWIN_PAR_COS { continue; }
        let cut = cuts.half(sj, s, if c > 0.0 { 0 } else { 1 });
        if cut < half { room = room.min((if c > 0.0 { cut - off } else { cut + off }).max(0.0)); }
    }
    room
}

/// Is cluster cl's junction on a structure (every arm on one at its end there)? Else it is the ground's: no deck face,
/// and a structure ending at it ends on the ground.
/// So is one where more roads come in on a bridge than off it (#1748: a turnaround's ground road meets a motorway mapped
/// as bridge right across it: the ground draws no road the map calls a bridge, and nobody drew the 17 m between).
pub(crate) fn zone_struct(net: &Net, lay: &part::Layout, cl: usize) -> bool {
    let arms = &lay.arms[cl];
    let on = arms.iter().filter(|a| {
        let st = &net.strokes[a.stroke];
        let s = if a.start { st.cut0 } else { st.len() - st.cut1 };
        st.support_at(s).kind == SUP_STRUCT
    }).count();
    on > 0 && (on == arms.len() || (on >= 2 && on > arms.len() - on))
}

/// m the map may end a bridge short of its node: more, and there is a gap between it and the next one.
const AT_NODE_M: f64 = 0.05;

/// Do bridges go on at node, one on another's away from it? Then their ends are no abutments, whatever the junction round
/// them counts as: where the others end on the ground inside the junction's mouth it was the ground's, and a deck was
/// brought down onto the ground under the next one, a step of 0.45 m across the lanes. One answer for all of them: what
/// one does alone is a step to the next. Only at a junction with nothing but bridges, all to this one node: a road on the
/// ground that joins anywhere in it, or over a link inside it, would end at a wall under decks that stay up, so there they
/// come down as at any end. Nor where they are not level with each other or with the ground past them (may_stay).
fn node_goes_on(net: &Net, lay: &part::Layout, cl: usize, node: usize) -> bool {
    let arms = &lay.arms[cl];
    let way = |a: &part::ArmInfo| { let st = &net.strokes[a.stroke]; if a.start { st.line.at(END_PAST_M).1 } else { scale(st.line.at(st.len() - END_PAST_M).1, -1.0) } };
    lay.clusters[cl].len() == 1 && !net.strokes.iter().any(|st| st.absorbed && (st.n0 == node || st.n1 == node))
        && arms.iter().all(|a| {
            let st = &net.strokes[a.stroke];
            let (e, s) = if a.start { (AT_NODE_M, END_PAST_M) } else { (st.len() - AT_NODE_M, st.len() - END_PAST_M) };
            st.support_at(e).kind == SUP_STRUCT && st.support_at(s).kind == SUP_STRUCT
        })
        && (0..arms.len()).any(|i| (0..i).any(|k| dot(way(&arms[i]), way(&arms[k])) < 0.0))
}

/// m the ground past a bridge that ends inside the junction's mouth may lie off it.
const FLUSH_M: f64 = 0.15;
/// The steepest a bridge that stays up may come down at its other end (a street's own limit), and how long a bridge is
/// asked at most, m: a longer one has the length, and its end may be past the deck lines this tile is given. Not a length
/// at which bridges are cut (roads.SKEW_MAX_M 30, levelrules PAST_MAX_M 40): many would be just that long give or take a
/// rounding, which each tile's own frame does another way.
const DOWN_GRADE: f64 = 0.10;
const DOWN_SPAN_M: f64 = 42.0;
/// m the bridges' own heights may differ at the node: more, and they meet on the ground, as at any end.
const LEVEL_M: f64 = 0.1;
/// Cosines of 50 and 150 degrees: two bridges drawn to the node that far apart have a corner between them which a turning
/// car crosses, and which is the ground's: it would be a hole under decks that stay up.
const CORNER_COS: (f64, f64) = (0.6427876096865394, -0.8660254037844387);

/// m a map feature's bridges may be longer in all than the one at a node before it has another one
const OTHER_M: f64 = 0.5;

/// m of bridge on a map feature in all, its lane sections together
fn feature_struct_m(net: &Net, f: &str) -> f64 {
    net.segs.iter().filter(|s| !s.bridge.is_empty() && crate::square::feature_of(&s.fid) == f)
        .map(|s| s.pts.windows(2).map(|w| norm(sub(w[1], w[0]))).sum::<f64>() * s.bridge.iter().map(|b| (b.1.min(1.0) - b.0.max(0.0)).max(0.0)).sum::<f64>()).sum()
}

/// May the bridges of node, which goes on (node_goes_on), stay up at it? Level with each other and with no such corner
/// between them, and with the ground past their other ends where it must be: (point, height, m it may lie off that). One
/// that ends inside the junction's mouth has no rows here: the server draws its own deck line (roadsys.py, a feature not
/// covered), which nothing brings down, so the ground must meet it as it is; and not where its feature has any other
/// bridge: the server hides all of a feature's own deck once one of its bridges is drawn from here, and nobody would
/// draw this one. Any other comes down there over half its
/// length at most (a link of 7 m to streets on the ground).
/// z_of: a stroke's own deck line at a station, the same read from any tile.
fn may_stay(net: &Net, lay: &part::Layout, z_of: &dyn Fn(usize, f64, &net::Sup) -> Option<f64>, cl: usize, node: usize) -> Option<Vec<(P2, f64, f64)>> {
    let mut out = Vec::new();
    let mut ways: Vec<P2> = Vec::new();
    let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
    for a in lay.arms[cl].iter() {
        let st = &net.strokes[a.stroke];
        if (if a.start { st.n0 } else { st.n1 }) != node { return None; }
        let (e, dir, cut) = if a.start { (0.0, 1.0, st.cut0) } else { (st.len(), -1.0, st.len() - st.cut1) };
        let at = e + dir * END_PAST_M;
        let u = st.sup.iter().find(|u| u.kind == SUP_STRUCT && at >= u.s0 && at <= u.s1)?;
        let z = z_of(a.stroke, at, u)?;
        lo = lo.min(z);
        hi = hi.max(z);
        let drawn = st.support_at(cut).kind == SUP_STRUCT;
        if drawn { ways.push(scale(st.line.at(at).1, dir)); }
        let far = if a.start { u.s1 } else { u.s0 };
        let span = absf(far - e);
        if drawn && span > DOWN_SPAN_M { continue; }
        let (p, t) = st.line.at(far);
        let past = add(p, scale(t, dir * END_PAST_M));
        let z = z_of(a.stroke, far, u)?;
        // (a quintic curve's steepest)
        if drawn { out.push((past, z, DOWN_GRADE * 0.5 * span / 1.875)); continue; }
        if feature_struct_m(net, &feature_at(net, a.stroke, inner_s(at, u))) > span + OTHER_M { return None; }
        for o in [0.0, 1.5, -1.5] { out.push((add(past, [-t[1] * o, t[0] * o]), z, FLUSH_M)); }
    }
    let corner = (0..ways.len()).any(|i| (0..i).any(|k| { let c = dot(ways[i], ways[k]); c < CORNER_COS.0 && c > CORNER_COS.1 }));
    if hi - lo <= LEVEL_M && !corner { Some(out) } else { None }
}

/// m between the rows of a bridge drawn on into a junction's mouth, and m its ground may lie under the deck there with
/// nothing more to draw (the hand-over's own tolerance)
const MOUTH_STEP_M: f64 = 1.0;
const MOUTH_GROUND_M: f64 = crate::handover::END_TOL_M;
/// ... and where another bridge goes on from its end
const MOUTH_ON_M: f64 = 0.02;

/// A bridge whose end lies inside the mouth of a junction on the ground: the junction takes the road over some metres
/// before its node, the bridge's last ones with it, and its faces are the ground's, which is raised only from the
/// bridge's end on. Nothing was drawn between: a slot across the whole road, 1.4 m long and 4 m deep at Randolph Street
/// (GitHub #1785). The deck goes on to its end, in the lanes it has, as far as the ground there lies under it. The rows
/// drawn are returned.
fn mouths_on(net: &Net, lay: &part::Layout, pr: &crate::prof::Profiles, d: &[bool], near: [f64; 4], g_of: &dyn Fn(&[P2]) -> Vec<f64>,
             stay: &BTreeSet<(usize, bool)>, built: &mut part::Built) -> usize {
    struct Row { p: Vec<P2>, z: f64 }
    let mut mouths: Vec<(usize, bool, u32, Vec<Row>)> = Vec::new();        // (stroke, at its start, structure, rows)
    let mut qs: Vec<P2> = Vec::new();
    for (cl, arms) in lay.arms.iter().enumerate() {
        if arms.len() < 2 || zone_struct(net, lay, cl) { continue; }
        for a in arms {
            let st = &net.strokes[a.stroke];
            if !d[a.stroke] || st.absorbed || pr.z[a.stroke].is_empty() || built.rows[a.stroke].is_empty() { continue; }
            if (if a.start { st.snap0 } else { st.snap1 }).is_some() { continue; }
            let cut = if a.start { st.cut0 } else { st.len() - st.cut1 };
            let Some(u) = st.sup.iter().find(|u| u.kind == SUP_STRUCT && cut > u.s0 && cut < u.s1) else { continue };
            let end = if a.start { u.s0.max(0.0) } else { u.s1.min(st.len()) };
            let len = absf(end - cut);
            if !(len > 0.05) || !inside(near, st.line.at(cut).0) { continue; }
            let n = (len / MOUTH_STEP_M).ceil() as usize;
            let mut off = Vec::new();
            st.offsets(cut, &mut off);
            let mut rows = Vec::with_capacity(n);
            for i in 1..=n {
                let s = cut + (end - cut) * i as f64 / n as f64;
                let mut p = Vec::new();
                st.row_points(s, &off, &mut p);
                qs.extend_from_slice(&p);
                rows.push(Row { p, z: pr.at(a.stroke, s) });
            }
            mouths.push((a.stroke, a.start, u.sid, rows));
        }
    }
    if mouths.is_empty() { return 0; }
    let g = g_of(&qs);
    let (mut at, mut made) = (0usize, 0usize);
    for (si, start, sid, rows) in &mouths {
        // (not onto the ground where another bridge goes on: its rows stay at the decks' one height, drawn over any ground
        // that lies lower, or the road dipped onto it between the two)
        let on = stay.contains(&(*si, *start));
        let under = if on { MOUTH_ON_M } else { MOUTH_GROUND_M };
        // (to the last row with ground under it, and the one after)
        let mut last = None;
        for (i, r) in rows.iter().enumerate() {
            let low = (0..r.p.len()).any(|k| g.get(at + k).map(|&z| z.is_finite() && z < r.z - under).unwrap_or(false));
            if low { last = Some(i); }
            at += r.p.len();
        }
        let Some(last) = last else { continue };
        let st = &net.strokes[*si];
        let from = if *start { &built.rows[*si][0] } else { built.rows[*si].last().unwrap() };
        let mut prev = from.b.clone();
        let m = &mut built.mesh;
        let n = rows.len().min(last + 2);
        // (its last row on the ground it meets there, each boundary by itself, eased in from the junction's row)
        let k0 = at - rows.iter().map(|r| r.p.len()).sum::<usize>() + rows[..n - 1].iter().map(|r| r.p.len()).sum::<usize>();
        let onto = |k: usize| -> f64 {
            if on { return 0.0; }
            let dz = g.get(k0 + k).copied().unwrap_or(f64::NAN) - rows[n - 1].z;
            if absf(dz) <= MOUTH_GROUND_M { dz } else { 0.0 }
        };
        for (i, r) in rows.iter().take(n).enumerate() {
            let mut next: Vec<u32> = Vec::with_capacity(r.p.len());
            for (k, &p) in r.p.iter().enumerate() {
                // (boundaries one point at the junction's row stay one)
                if k > 0 && prev[k] == prev[k - 1] { next.push(next[k - 1]); continue; }
                let q = mm2(p);
                m.v.push([q[0], q[1], mm(r.z + onto(k) * (i + 1) as f64 / n as f64)]);
                next.push((m.v.len() - 1) as u32);
            }
            for (k, sl) in st.slots.iter().enumerate() {
                let (a, b, c, e) = (prev[k], prev[k + 1], next[k + 1], next[k]);
                if a == b { continue; }
                let tag = part::Tag { kind: sl.kind, sup: SUP_STRUCT, piece: net::piece_of(st.uid), slot: k as u16, sid: *sid };
                for t in if *start { [[c, b, a], [c, a, e]] } else { [[b, c, e], [b, e, a]] } { m.t.push(t); m.tag.push(tag); }
            }
            prev = next;
            made += 1;
        }
    }
    made
}

/// Station s brought inside structure interval u (its feature's, not a neighbour's at a shared end).
fn inner_s(s: f64, u: &net::Sup) -> f64 {
    let m = ((u.s1 - u.s0) * 0.25).min(0.05);
    clampf(s, u.s0 + m, u.s1 - m)
}

fn feature_at(net: &Net, si: usize, s: f64) -> String {
    let st = &net.strokes[si];
    let part = st.parts.iter().find(|q| s >= q.s0 - 1e-6 && s <= q.s1 + 1e-6).unwrap_or(&st.parts[0]);
    crate::square::feature_of(&net.segs[net.edges[part.edge].seg].fid).to_string()
}

/// The tile's decks from a complete read (product::reads_f with field = true), in the tile's own frame: quad its
/// corners, g_of the ground, lines today's deck heights per map feature.
pub fn build(place: &Place, quad: [[f64; 2]; 4], g_of: &dyn Fn(&[P2]) -> Vec<f64>, lines: &[DeckLine], opts: Opts) -> Decks {
    build_skewed(place, quad, g_of, lines, opts, &[])
}

/// m a skewed end (the hand-over's: RoadsysEnds.skews) may lie off a structure interval's end on its stroke
pub const SKEW_MATCH_M: f64 = 1.5;
/// the least |sin| between an end line and its stroke (a flatter one: square)
const SKEW_MIN_UY: f64 = 0.3;

fn structure_ends(st: &net::Stroke) -> impl Iterator<Item = f64> + '_ {
    st.sup.iter().filter(|u| u.kind == SUP_STRUCT).flat_map(|u| [u.s0, u.s1])
        .filter(|&b| b > 1e-6 && b < st.len() - 1e-6)
}

/// Only cells meeting one of these boxes can own a hand-over end that set_skews can match.
pub fn skew_boxes(net: &Net, quad: &[[f64; 2]; 4]) -> Vec<[f64; 4]> {
    // Include the owner of a point exactly on the drawing region's closed east or north edge.
    let region = grow(bbox_of(quad), KEEP_M + 1e-6);
    let r = SKEW_MATCH_M + 1e-6; // hand-over positions are passed to set_skews rounded to micrometres
    let mut boxes = Vec::new();
    for st in net.strokes.iter().filter(|st| !st.absorbed) {
        for b in structure_ends(st) {
            let ([x, y], _) = st.line.at(b);
            let bb = [(x - r).max(region[0]), (y - r).max(region[1]), (x + r).min(region[2]), (y + r).min(region[3])];
            if bb[0] <= bb[2] && bb[1] <= bb[3] { boxes.push(bb); }
        }
    }
    boxes
}

/// (627) Each structure interval end of the strokes with a skewed end (x, y, dx, dy: its point and end line, the
/// hand-over's skew.rs decision) within SKEW_MATCH_M takes a skewed end row (Stroke.skews), unless its span would reach
/// another event of the stroke (a cut-back, a lane's start or end, another support change, a snap): (set, dropped).
pub fn set_skews(net: &mut Net, skews: &[[f64; 4]]) -> (usize, usize) {
    let (mut set, mut dropped) = (0, 0);
    if skews.is_empty() { return (0, 0); }
    let mut off = Vec::new();
    for si in 0..net.strokes.len() {
        let st = &net.strokes[si];
        if st.absorbed { continue; }
        let mut found: Vec<(f64, f64)> = Vec::new();
        for b in structure_ends(st) {
            let (p, t) = st.line.at(b);
            let Some(k) = skews.iter().filter(|q| norm(sub([q[0], q[1]], p)) <= SKEW_MATCH_M)
                .min_by(|x, y| norm(sub([x[0], x[1]], p)).partial_cmp(&norm(sub([y[0], y[1]], p))).unwrap()) else { continue };
            let n = [-t[1], t[0]];
            let d = [k[2], k[3]];
            let (ux, uy) = (dot(d, t), dot(d, n));
            if absf(uy) < SKEW_MIN_UY { dropped += 1; continue; }
            let sk = ux / uy;
            st.offsets(b, &mut off);
            let w = off.iter().fold(0.0f64, |m, &x| m.max(absf(x)));
            let (a0, a1) = (b - absf(sk) * w - part::SKEW_GAP_M, b + absf(sk) * w + part::SKEW_GAP_M);
            let clash = a0 <= st.cut0 || a1 >= st.len() - st.cut1
                || st.sup.iter().any(|u| [u.s0, u.s1].iter().any(|&x| absf(x - b) > 1e-6 && x > a0 && x < a1))
                || st.slots.iter().any(|sl| [sl.alive.0, sl.alive.1].iter().any(|&x| x.is_finite() && x > a0 && x < a1))
                || st.stations.iter().any(|&x| absf(x - b) > 1e-6 && x > a0 && x < a1)
                || (st.snap0.is_some() && a0 < st.cut0 + 20.0) || (st.snap1.is_some() && a1 > st.len() - st.cut1 - 20.0);
            if clash { dropped += 1; continue; }
            found.push((b, sk));
        }
        set += found.len();
        net.strokes[si].skews = found;
    }
    (set, dropped)
}

/// build, the structure ends of `skews` (set_skews) cut along their end lines.
pub fn build_skewed(place: &Place, quad: [[f64; 2]; 4], g_of: &dyn Fn(&[P2]) -> Vec<f64>, lines: &[DeckLine], opts: Opts,
                    skews: &[[f64; 4]]) -> Decks {
    build_with_skews(place, quad, g_of, lines, opts, |_| Ok::<_, std::convert::Infallible>(skews)).unwrap()
}

/// Resolve hand-over decisions on the actual laid-out strokes before building their faces.
pub fn build_with_skews<S: AsRef<[[f64; 4]]>, E>(place: &Place, quad: [[f64; 2]; 4], g_of: &dyn Fn(&[P2]) -> Vec<f64>,
    lines: &[DeckLine], opts: Opts, query: impl FnOnce(&Net) -> Result<S, E>) -> Result<Decks, E> {
    let t0 = crate::cpu_now();
    let order: Vec<usize> = (0..place.segs.len()).collect();
    let opts = Opts { flat_struct: true, ..opts };
    let mut net = net::build_opts(place, &order, opts);
    let lay = part::layout(&mut net);
    let skews = query(&net)?;
    let (skews_set, skews_dropped) = set_skews(&mut net, skews.as_ref());
    let plan = prof::plan(&net, None);
    let bxf = bbox_of(&quad);
    let d = product::delivered(&net, bxf);
    let dp = product::deps_f(&net, &lay, &plan, &d, true);
    let ns = net.strokes.len();
    let need: Vec<bool> = (0..ns).map(|si| dp.full[si] || dp.prof[si]).collect();
    let mut pr = prof::solve(&net, g_of, Some(&need));
    let t1 = crate::cpu_now();
    // today's deck heights on the structure strokes' knots
    let mut ls: Vec<&DeckLine> = lines.iter().filter(|l| l.p.len() >= 2 && l.p.iter().all(|q| q[0].is_finite() && q[1].is_finite() && q[2].is_finite())).collect();
    ls.sort_by(|a, b| a.feat.cmp(&b.feat).then_with(|| {
        let ka: Vec<u64> = a.p.iter().flat_map(|q| [q[0].to_bits(), q[1].to_bits(), q[2].to_bits()]).collect();
        let kb: Vec<u64> = b.p.iter().flat_map(|q| [q[0].to_bits(), q[1].to_bits(), q[2].to_bits()]).collect();
        ka.cmp(&kb)
    }));
    let mut by_feat: BTreeMap<&str, Vec<&DeckLine>> = BTreeMap::new();
    for l in &ls { by_feat.entry(l.feat.as_str()).or_default().push(l); }
    let near = grow(bxf, KEEP_M + EXT_M);
    let mut fixed: Vec<Vec<bool>> = (0..ns).map(|si| vec![false; pr.z[si].len()]).collect();
    let mut knots_fixed = 0usize;
    for si in 0..ns {
        if !need[si] || pr.z[si].is_empty() { continue; }
        let st = &net.strokes[si];
        if !st.sup.iter().any(|u| u.kind == SUP_STRUCT) { continue; }
        // (knots every KNOT_M along a structure stroke: its rows follow today's deck line as drawn, no 5 m chords)
        if pr.h[si] > KNOT_M {
            let n = (st.len() / KNOT_M).ceil().max(1.0) as usize;
            let h = st.len() / n as f64;
            let z: Vec<f64> = (0..=n).map(|j| pr.at(si, j as f64 * h)).collect();
            pr.z[si] = z;
            pr.h[si] = h;
            fixed[si] = vec![false; n + 1];
        }
        for i in 0..pr.z[si].len() {
            let s = (i as f64 * pr.h[si]).min(st.len());
            // (past a structure's end: its own feature's deck, carried on)
            let Some(u) = st.sup.iter().find(|u| u.kind == SUP_STRUCT && s >= u.s0 - EXT_M && s <= u.s1 + EXT_M) else { continue };
            let (p, _t) = st.line.at(s);
            if !inside(near, p) { continue; }
            let f = feature_at(&net, si, inner_s(s, u));
            let Some(cands) = by_feat.get(f.as_str()) else { continue };
            let mut best: Option<(f64, f64)> = None;
            for l in cands {
                if let Some((dd, z)) = line_z(l, p) {
                    if dd <= MATCH_OFF_M && best.map(|b| dd < b.0).unwrap_or(true) { best = Some((dd, z)); }
                }
            }
            if let Some((_dd, z)) = best { pr.z[si][i] = z; fixed[si][i] = true; knots_fixed += 1; }
        }
    }
    // the ground ends: the deck's first metres brought onto the ground just past each end (the physics ground the
    // terrain blocks are made of) over a vertical curve of the comfort limit's length, so the hand-over meets the
    // terrain with no mismatch left to fade over its few metres
    let z_of = |o: usize, s: f64, u: &net::Sup| -> Option<f64> {
        let p = net.strokes[o].line.at(s).0;
        let mut best: Option<(f64, f64)> = None;
        for l in by_feat.get(feature_at(&net, o, inner_s(s, u)).as_str())? {
            if let Some((dd, z)) = line_z(l, p) { if dd <= MATCH_OFF_M && best.map(|b| dd < b.0).unwrap_or(true) { best = Some((dd, z)); } }
        }
        best.map(|b| b.1)
    };
    let mut on_nodes: BTreeSet<usize> = BTreeSet::new();        // (where bridges go on on each other)
    for cl in 0..lay.clusters.len() {
        if lay.clusters[cl].len() != 1 || lay.arms[cl].is_empty() || zone_struct(&net, &lay, cl) { continue; }
        let node = lay.clusters[cl][0];
        if !node_goes_on(&net, &lay, cl, node) { continue; }
        let Some(must) = may_stay(&net, &lay, &z_of, cl, node) else { continue };
        let g = if must.is_empty() { Vec::new() } else { g_of(&must.iter().map(|m| m.0).collect::<Vec<_>>()) };
        if must.iter().enumerate().all(|(i, m)| g.get(i).map(|&g| absf(g - m.1) <= m.2).unwrap_or(false)) { on_nodes.insert(node); }
    }
    // (stroke, end station, direction into the deck, other end, the node where bridges go on)
    let mut ends: Vec<(usize, f64, f64, f64, Option<usize>)> = Vec::new();
    // (per node where a bridge goes on on another: the highest of those ending there)
    let mut through: BTreeMap<usize, f64> = BTreeMap::new();
    let mut stay: BTreeSet<(usize, bool)> = BTreeSet::new();        // (stroke, its start: an end that stays up at such a node)
    let mut qs: Vec<P2> = Vec::new();
    for si in 0..ns {
        if !d[si] || pr.z[si].is_empty() { continue; }
        let st = &net.strokes[si];
        for u in st.sup.iter().filter(|u| u.kind == SUP_STRUCT) {
            for (e, dir, other) in [(u.s0, 1.0, u.s1), (u.s1, -1.0, u.s0)] {
                let out_s = e - dir * END_PAST_M;
                let (p, tg) = st.line.at(e);
                let mut on = None;
                let q = if out_s < st.cut0 || out_s > st.len() - st.cut1 {
                    // (the stroke ends here: at a junction, on the ground unless every arm there is on a structure)
                    let node = if dir > 0.0 { st.n0 } else { st.n1 };
                    let cl = lay.cluster_of.get(node).copied().unwrap_or(usize::MAX);
                    if cl == usize::MAX || zone_struct(&net, &lay, cl) { continue; }
                    // (this bridge itself up to the node, not one that ends before it in the junction's mouth)
                    let at_end = if dir > 0.0 { e <= END_PAST_M } else { e >= st.len() - END_PAST_M };
                    if at_end && on_nodes.contains(&node) {
                        on = Some(node);
                        net.nodes[node].p       // (one reading for all of them)
                    } else { sub(p, scale(tg, dir * END_PAST_M)) }
                } else {
                    if st.support_at(out_s).kind != net::SUP_GROUND { continue; }
                    st.line.at(out_s).0
                };
                if !inside(near, p) { continue; }
                let i = ((e / pr.h[si]).round() as i64).clamp(0, pr.z[si].len() as i64 - 1) as usize;
                if !fixed[si][i] { continue; }
                if let Some(node) = on {
                    let z = through.entry(node).or_insert(f64::NEG_INFINITY);
                    *z = z.max(pr.at(si, e));
                }
                ends.push((si, e, dir, other, on));
                qs.push(q);
            }
        }
    }
    let mut blends = 0usize;
    let mut blend_max_mm = 0.0f64;
    if !qs.is_empty() {
        let gz = g_of(&qs);
        for (k, &(si, e, dir, other, on)) in ends.iter().enumerate() {
            let Some(&g) = gz.get(k) else { continue };
            if !g.is_finite() { continue; }
            let mis = g - pr.at(si, e);
            // (bridges that go on into each other stay as they are over the ground under them. Asked of the highest one, for
            // all: one that came down alone is a step)
            let most = match on.and_then(|n| through.get(&n)) { Some(&z) => g - z, None => mis };
            if on.is_some() && most <= 0.0 { stay.insert((si, dir > 0.0)); continue; }
            if !(absf(mis) > 0.0005 && absf(most) <= BLEND_MAX_M) { continue; }
            let span = absf(other - e);
            let len = clampf((5.7735 * absf(mis) / BLEND_A).sqrt(), BLEND_MIN_M, BLEND_LEN_MAX_M).min(span * 0.5);
            if !(len > 1.0) { continue; }
            let h = pr.h[si];
            for i in 0..pr.z[si].len() {
                let s = i as f64 * h;
                let dd = (s - e) * dir;          // (m into the deck; < 0: the approach)
                if dd < -EXT_M || dd > len { continue; }
                let w = if dd <= 0.0 { 1.0 } else { 1.0 - quintic(dd / len) };
                pr.z[si][i] += mis * w;
            }
            blends += 1;
            blend_max_mm = blend_max_mm.max(absf(mis) * 1000.0);
        }
    }
    // a ground road coming into a junction on a bridge (zone_struct): its mouth at the ground really there, the deck's
    // height SIDE_STEP_M either way at most (its own profile knows nothing of the graded ground: the junction's faces
    // dipped 0.7 m towards it across the bridge's lanes, #1748)
    let mut side: Vec<(usize, f64, P2, f64)> = Vec::new();      // (stroke, station, point, the deck's height)
    for (cl, arms) in lay.arms.iter().enumerate() {
        if arms.is_empty() || !zone_struct(&net, &lay, cl) { continue; }
        let at = |a: &part::ArmInfo| { let st = &net.strokes[a.stroke]; if a.start { st.cut0 } else { st.len() - st.cut1 } };
        let on = |a: &part::ArmInfo| net.strokes[a.stroke].support_at(at(a)).kind == SUP_STRUCT;
        let (mut z, mut n) = (0.0, 0.0);
        for a in arms { if on(a) && !pr.z[a.stroke].is_empty() { z += pr.at(a.stroke, at(a)); n += 1.0; } }
        if !(n > 0.0) { continue; }
        for a in arms {
            if on(a) || pr.z[a.stroke].is_empty() { continue; }
            let p = net.strokes[a.stroke].line.at(at(a)).0;
            if inside(near, p) { side.push((a.stroke, at(a), p, z / n)); }
        }
    }
    if !side.is_empty() {
        let gz = g_of(&side.iter().map(|x| x.2).collect::<Vec<_>>());
        for (k, &(si, s, _p, zd)) in side.iter().enumerate() {
            let want = match gz.get(k) { Some(&g) if g.is_finite() => clampf(g, zd - SIDE_STEP_M, zd + SIDE_STEP_M), _ => zd };
            let (h, dz) = (pr.h[si], want - pr.at(si, s));
            for i in 0..pr.z[si].len() { if absf(i as f64 * h - s) <= h + 1.0 { pr.z[si][i] += dz; } }
        }
    }
    // a ramp's deck whose nose lies on a road on the ground: that road's surface there at the deck's height, which its
    // last row takes (a road off the decks has only this read's solve, far from its graded ground: the row stood 1 to
    // 5 m off, a hump in the ramp's last metres at a tile's edge, #1762)
    for si in 0..ns {
        if !need[si] || pr.z[si].is_empty() { continue; }
        let st = &net.strokes[si];
        for (sn, s) in [(st.snap0, st.cut0), (st.snap1, st.len() - st.cut1)] {
            let Some(sn) = sn else { continue };
            let i = ((s / pr.h[si]).round() as usize).min(pr.z[si].len() - 1);
            let t = sn.trunk;
            if !fixed[si][i] || st.support_at(s).kind != SUP_STRUCT || pr.z[t].is_empty() { continue; }
            let (h, dz) = (pr.h[t], pr.at(si, s) - pr.at(t, sn.s));
            for k in 0..pr.z[t].len() { if !fixed[t][k] && absf(k as f64 * h - sn.s) <= h + NOSE_LEVEL_M { pr.z[t][k] += dz; } }
        }
    }
    // a deck's shoulder drawn in where it hangs low over the lanes of a road beside it (gorecut.rs)
    let gore_cuts = gorecut::draw_in(&mut net, &pr, &need, near, g_of);
    // a structure interval near the tile with a knot no deck line holds: a fallback (today's deck for its feature)
    let mut matched: BTreeMap<(usize, u32), bool> = BTreeMap::new();
    let mut fallback: BTreeSet<String> = BTreeSet::new();
    for si in 0..ns {
        if !d[si] || pr.z[si].is_empty() { continue; }
        let st = &net.strokes[si];
        let h = pr.h[si];
        for u in st.sup.iter().filter(|u| u.kind == SUP_STRUCT) {
            let i0 = ((u.s0 / h).floor() as i64).max(0) as usize;
            let i1 = (((u.s1 / h).ceil() as i64).max(0) as usize).min(pr.z[si].len() - 1);
            let mut ok = true;
            for i in i0..=i1 {
                let s = (i as f64 * h).min(st.len());
                if !inside(grow(bxf, KEEP_M + h), st.line.at(s).0) { continue; }
                if !fixed[si][i] { ok = false; fallback.insert(feature_at(&net, si, inner_s(s, u))); break; }
            }
            matched.insert((si, u.sid), ok);
        }
    }
    let t2 = crate::cpu_now();
    let mut built = part::mesh(&net, &lay, &pr, Some(&d));
    let (marks, _mc) = mark::marks(&net, &built.mesh, &built.rows, &place.style, Some(&d));
    let mouth_rows = mouths_on(&net, &lay, &pr, &d, near, g_of, &stay, &mut built);
    let t3 = crate::cpu_now();
    let m = &built.mesh;
    let mut stroke_of: BTreeMap<u32, usize> = BTreeMap::new();
    for (si, st) in net.strokes.iter().enumerate() { stroke_of.entry(net::piece_of(st.uid)).or_insert(si); }
    let mut zone_of: BTreeMap<u32, usize> = BTreeMap::new();
    for (c, &p) in built.zone_piece.iter().enumerate() { if p != 0 { zone_of.entry(p).or_insert(c); } }
    let keep = grow(bxf, KEEP_M);
    let mut feats: Vec<String> = Vec::new();
    let mut feat_ix: BTreeMap<String, i32> = BTreeMap::new();
    let mut fid = |f: String, feats: &mut Vec<String>| -> i32 {
        if let Some(&i) = feat_ix.get(&f) { return i; }
        let i = feats.len() as i32;
        feats.push(f.clone());
        feat_ix.insert(f, i);
        i
    };
    let pv = |i: u32| { let q = m.v[i as usize]; [q[0] as f64 / 1000.0, q[1] as f64 / 1000.0] };
    // the kept structure faces: (triangle, feature, depth)
    let mut kept: Vec<(u32, i32, f64)> = Vec::new();
    let mut dropped = 0usize;
    for (ti, tr) in m.t.iter().enumerate() {
        let tag = m.tag[ti];
        if tag.sup != SUP_STRUCT { continue; }
        if !tr.iter().any(|&i| inside(keep, pv(i))) { continue; }
        let c = scale(add(add(pv(tr[0]), pv(tr[1])), pv(tr[2])), 1.0 / 3.0);
        let (f, dep, ok) = if tag.kind == K_ZONE {
            let Some(&cl) = zone_of.get(&tag.piece) else { continue };
            let mut best: Option<(u64, String)> = None;
            let (mut dep, mut ok) = (0.0f64, true);
            if !zone_struct(&net, &lay, cl) { continue; }      // (a junction off the structure: the ground's)
            for a in &lay.arms[cl] {
                let st = &net.strokes[a.stroke];
                let s = if a.start { st.cut0 } else { st.len() - st.cut1 };
                let u = st.support_at(s);
                if u.kind != SUP_STRUCT { continue; }
                if !matched.get(&(a.stroke, u.sid)).copied().unwrap_or(false) { ok = false; }
                if u.depth > dep { dep = u.depth; }
                if best.as_ref().map(|b| st.uid < b.0).unwrap_or(true) { best = Some((st.uid, feature_at(&net, a.stroke, s))); }
            }
            (best.map(|b| b.1), dep, ok)
        } else {
            let Some(&si) = stroke_of.get(&tag.piece) else { continue };
            let st = &net.strokes[si];
            let (s, _off) = st.line.project(c, 0.0, st.len());
            let u = st.sup.iter().find(|u| u.kind == SUP_STRUCT && u.sid == tag.sid).copied().unwrap_or_else(|| st.support_at(s));
            (Some(feature_at(&net, si, inner_s(s, &u))), u.depth, matched.get(&(si, tag.sid)).copied().unwrap_or(false))
        };
        if !ok { dropped += 1; if let Some(f) = f { fallback.insert(f); } continue; }
        let fi = match f { Some(f) => fid(f, &mut feats), None => -1 };
        kept.push((ti as u32, fi, dep));
    }
    // a fallback feature's faces all go (its deck stays today's whole)
    if !fallback.is_empty() {
        let fb: BTreeSet<i32> = feats.iter().enumerate().filter(|(_, f)| fallback.contains(*f)).map(|(i, _)| i as i32).collect();
        let n0 = kept.len();
        kept.retain(|k| !fb.contains(&k.1));
        dropped += n0 - kept.len();
    }
    // edges: uses over the whole partition, the rows' own edges
    let ekey = |a: u32, b: u32| if a < b { (a, b) } else { (b, a) };
    let mut uses: BTreeMap<(u32, u32), u32> = BTreeMap::new();
    for tr in &m.t {
        for k in 0..3 {
            let (a, b) = (tr[k], tr[(k + 1) % 3]);
            if a != b { *uses.entry(ekey(a, b)).or_insert(0) += 1; }
        }
    }
    let mut row_edges: BTreeSet<(u32, u32)> = BTreeSet::new();
    for rs in &built.rows { for r in rs { for w in r.b.windows(2) { if w[0] != w[1] { row_edges.insert(ekey(w[0], w[1])); } } } }
    let all: Vec<u32> = (0..m.t.len() as u32).collect();
    let grid = Grid::new(&m.v, &m.t, &all);
    let mut hs: Vec<(u32, f64)> = Vec::new();
    // free directed edges (the face on their left): start -> [(end, feature, depth, twin gap)]; a kept face at its
    // height across a gap of at most TWIN_M outward: a twin deck, the gap filled to its middle, no parapet there
    let kept_ids: Vec<u32> = kept.iter().map(|k| k.0).collect();
    let kgrid = Grid::new(&m.v, &m.t, &kept_ids);
    let dbg_free = std::env::var("ROADSYS_DECK_FREE_DEBUG").is_ok();
    let sboxes = struct_boxes(&net);
    type FreeE = (u32, i32, f64, f64, usize);
    let mut free: BTreeMap<u32, Vec<FreeE>> = BTreeMap::new();
    let mut ledges: BTreeSet<(u32, u32)> = BTreeSet::new();      // (a twin's edges, start and end, over the other deck)
    let mut incoming: BTreeMap<u32, usize> = BTreeMap::new();
    let mut ends: BTreeMap<u32, Vec<u32>> = BTreeMap::new();       // (the decks' own ends: edges with no strip, nosefill.rs)
    let mut end_of: BTreeMap<u32, (i32, f64)> = BTreeMap::new();     // (a face at each: its feature and depth)
    for &(ti, fi, dep) in &kept {
        let tr = m.t[ti as usize];
        let i2 = |i: u32| { let q = m.v[i as usize]; [q[0], q[1]] };
        let ccw = orient(i2(tr[0]), i2(tr[1]), i2(tr[2])) > 0;
        let tg = m.tag[ti as usize];
        let si_of = if tg.kind == K_ZONE { usize::MAX } else { stroke_of.get(&tg.piece).copied().unwrap_or(usize::MAX) };
        for k in 0..3 {
            let (mut a, mut b) = (tr[k], tr[(k + 1) % 3]);
            if a == b { continue; }
            if !ccw { std::mem::swap(&mut a, &mut b); }
            let e = ekey(a, b);
            if uses.get(&e).copied().unwrap_or(0) != 1 { continue; }
            if row_edges.contains(&e) { ends.entry(a).or_default().push(b); end_of.entry(a).or_insert((fi, dep)); continue; }
            let (pa, pb) = (pv(a), pv(b));
            let Some(dir) = unit(sub(pb, pa)) else { continue };
            let out = [dir[1], -dir[0]];
            let mid = scale(add(pa, pb), 0.5);
            let zm = (m.v[a as usize][2] + m.v[b as usize][2]) as f64 / 2000.0;
            grid.heights(&m.v, &m.t, add(mid, scale(out, COVER_OUT_M)), &mut hs);
            if hs.iter().any(|&(_t, z)| absf(z - zm) <= COVER_DZ_M) { ends.entry(a).or_default().push(b); end_of.entry(a).or_insert((fi, dep)); continue; }
            // (M5: a twin is a kept face across a gap of at most TWIN_M once both decks are widened to their map's
            // paved half widths (the strips below): two 14 m carriageways 12 m apart are twins, the gap filled, not
            // two parapets each 2.5 m into the other's mapped lanes)
            let r_self = widen_out(&net, &sboxes, &gore_cuts, mid, out, si_of);
            let mut gap = 0.0;
            let mut top = f64::NEG_INFINITY;
            let mut dd = COVER_OUT_M + TWIN_STEP_M;
            while dd <= TWIN_M + r_self + WIDEN_MAX_M + 1e-9 {
                kgrid.heights(&m.v, &m.t, add(mid, scale(out, dd)), &mut hs);
                let q = add(mid, scale(out, dd));
                let twin = |t: u32, z: f64| -> bool {
                    if absf(z - zm) > TWIN_DZ_M { return false; }
                    if dd <= TWIN_M + 1e-9 { return true; }
                    let tg2 = m.tag[t as usize];
                    let sj = if tg2.kind == K_ZONE { usize::MAX } else { stroke_of.get(&tg2.piece).copied().unwrap_or(usize::MAX) };
                    // (past TWIN_M: a parallel deck only (within 25 deg), never a crossing one: a ramp crossing two
                    // twin carriageways at their height filled the gap round it, I-95)
                    if sj == usize::MAX || sj == si_of { return false; }
                    let st2 = &net.strokes[sj];
                    let (s2, _o) = st2.line.project(q, 0.0, st2.len());
                    absf(dot(dir, st2.line.at(s2).1)) >= TWIN_PAR_COS
                        && dd <= TWIN_M + r_self + widen_out(&net, &sboxes, &gore_cuts, q, [-out[0], -out[1]], sj) + 1e-9
                };
                for &(t, z) in &hs { if twin(t, z) { gap = dd; top = top.max(z); } }
                if gap > 0.0 { break; }
                dd += TWIN_STEP_M;
            }
            if dbg_free {
                let mut hs2: Vec<(u32, f64)> = Vec::new();
                let mut seen: Vec<String> = Vec::new();
                let mut d2 = COVER_OUT_M;
                while d2 <= 12.0 { grid.heights(&m.v, &m.t, add(mid, scale(out, d2)), &mut hs2); for &(t, z) in &hs2 { seen.push(format!("{:.2}:{}:{}:{:.2}", d2, m.tag[t as usize].sup, kept_ids.binary_search(&t).is_ok(), z - zm)); } d2 += 0.5; }
                eprintln!("FREE {:.1} {:.1} zm {:.2} rself {:.2} gap {:.2} si {} seen {}", mid[0], mid[1], zm, r_self, gap, si_of, seen.join(" "));
            }
            if gap > 0.0 && top < zm - LEDGE_M { ledges.insert((a, b)); }
            free.entry(a).or_default().push((b, fi, dep, gap, si_of));
            *incoming.entry(b).or_insert(0) += 1;
        }
    }
    for v in free.values_mut() { v.sort_by(|x, y| x.0.cmp(&y.0)); }
    // chains: open ones from their starts first, then the loops; per edge its twin gap (0: none)
    type Chain = (Vec<u32>, Vec<f64>, Vec<usize>, bool, Vec<(i32, f64)>);     // (.., per edge its face's feature and depth)
    let mut chains: Vec<Chain> = Vec::new();
    let starts: Vec<u32> = free.keys().copied().filter(|v| incoming.get(v).copied().unwrap_or(0) == 0).collect();
    let take = |v: u32, free: &mut BTreeMap<u32, Vec<FreeE>>| -> Option<FreeE> {
        let list = free.get_mut(&v)?;
        if list.is_empty() { return None; }
        let e = list.remove(0);
        if list.is_empty() { free.remove(&v); }
        Some(e)
    };
    for pass in 0..2 {
        loop {
            let st = if pass == 0 {
                match starts.iter().copied().find(|v| free.contains_key(v)) { Some(v) => v, None => break }
            } else {
                match free.keys().next().copied() { Some(v) => v, None => break }
            };
            let mut ch = vec![st];
            let mut gaps = Vec::new();
            let mut sis = Vec::new();
            let mut own: Vec<(i32, f64)> = Vec::new();
            let mut at = st;
            while let Some((b, f, dd, gp, sj)) = take(at, &mut free) {
                own.push((f, dd));
                ch.push(b);
                gaps.push(gp);
                sis.push(sj);
                at = b;
                if b == st { break; }
            }
            let closed = ch.len() > 2 && ch[0] == *ch.last().unwrap();
            if closed { ch.pop(); }
            if ch.len() >= 2 { chains.push((ch, gaps, sis, closed, own)); }
        }
    }
    // output: the kept faces (their vertices remapped), the strips and runs
    let mut out = Decks { feats, ..Default::default() };
    let mut remap: BTreeMap<u32, u32> = BTreeMap::new();
    let mut vid = |i: u32, out: &mut Decks| -> u32 {
        if let Some(&j) = remap.get(&i) { return j; }
        let q = m.v[i as usize];
        let j = out.v.len() as u32;
        out.v.push([q[0] as f64 / 1000.0, q[1] as f64 / 1000.0, q[2] as f64 / 1000.0]);
        remap.insert(i, j);
        j
    };
    for &(ti, fi, dep) in &kept {
        let tr = m.t[ti as usize];
        let t = [vid(tr[0], &mut out), vid(tr[1], &mut out), vid(tr[2], &mut out)];
        out.t.push(t);
        out.kind.push(m.tag[ti as usize].kind);
        out.feat.push(fi);
        out.depth.push(dep);
    }
    let mut strip_tris = 0usize;
    let mut twin_m = 0.0f64;
    // the pockets where two decks part, filled whole (nosefill.rs): their edges have no halves of their own
    let ledge_of: Vec<Vec<bool>> = chains.iter().map(|c| (0..c.1.len()).map(|e| ledges.contains(&(c.0[e], c.0[(e + 1) % c.0.len()]))).collect()).collect();
    let sides: Vec<nosefill::Side> = chains.iter().zip(&ledge_of).map(|(c, l)| nosefill::Side { v: &c.0, gap: &c.1, ledge: l, closed: c.3 }).collect();
    let mut taken: Vec<Vec<bool>> = chains.iter().map(|c| vec![false; c.1.len()]).collect();
    if dbg_free { for (i, c) in chains.iter().enumerate() { eprintln!("CHAIN {} closed {} :: {}", i, c.3, c.0.iter().enumerate().map(|(k, &v)| format!("{:.1},{:.1},{:.1}/{}{:.2}", pv(v)[0], pv(v)[1], m.v[v as usize][2] as f64 / 1000.0, if ledge_of[i].get(k).copied().unwrap_or(false) { "L" } else { "" }, c.1.get(k).copied().unwrap_or(-1.0))).collect::<Vec<_>>().join(" ")); }
        for (a, l) in &ends { for b in l { eprintln!("END {:.1},{:.1} {:.1},{:.1} z {:.2}", pv(*a)[0], pv(*a)[1], pv(*b)[0], pv(*b)[1], m.v[*a as usize][2] as f64 / 1000.0); } } }
    let high = |i: u32| m.v[i as usize][2] as f64 / 1000.0;
    let tries = [nosefill::FILL_M, nosefill::FILL_LEDGE_M].map(|l| nosefill::find(&sides, &ends, &pv, &high, l));
    let mut lines3: Vec<Edged> = Vec::with_capacity(chains.len());
    for (ch, gaps, _sis, closed, own) in &chains {
        // (each edge's strip is its own face's structure, #1749: a chain running on over several bridges took the first
        // one's name and the thickest depth, a girder hung into the road under the next; none of its own: the chain's first)
        let first = own.iter().map(|o| o.0).find(|&f| f >= 0).unwrap_or(-1);
        let k = ch.len();
        let p: Vec<P2> = ch.iter().map(|&i| pv(i)).collect();
        let nseg = if *closed { k } else { k - 1 };
        let mut rn: Vec<P2> = Vec::with_capacity(nseg);
        for s in 0..nseg {
            let d = unit(sub(p[(s + 1) % k], p[s])).unwrap_or([1.0, 0.0]);
            rn.push([d[1], -d[0]]);
        }
        // (a strip's width per edge: half the gap to a twin deck; else STRIP_W past the map's paved half width from its
        // line where the faces end short of it (a carriageway's lanes on its line, its shoulders apart): the slab and
        // parapet as wide as the map's road, as today's decks)
        let reach = |i: usize, e: usize| -> f64 { widen_out(&net, &sboxes, &gore_cuts, p[i], rn[e], _sis[e]) };
        // (M5: a widened strip stops short of any kept face it would reach (another deck at its height, a zone): one
        // owner per drivable point, never a strip lying on a neighbour's face)
        let clear = |e: usize, w: f64| -> f64 {
            let (a, b) = (p[e], p[(e + 1) % k]);
            let mid = scale(add(a, b), 0.5);
            let zm = (m.v[ch[e] as usize][2] + m.v[ch[(e + 1) % k] as usize][2]) as f64 / 2000.0;
            let mut hs2: Vec<(u32, f64)> = Vec::new();
            let mut d = COVER_OUT_M + TWIN_STEP_M;
            while d <= w + 1e-9 {
                kgrid.heights(&m.v, &m.t, add(mid, scale(rn[e], d)), &mut hs2);
                // (to the middle of the gap: the deck across widens or fills its half the same way, never over this one's)
                if hs2.iter().any(|&(_t, z)| absf(z - zm) <= COVER_DZ_M) { return (d * 0.5).max(STRIP_W.min(w)); }
                d += TWIN_STEP_M;
            }
            w
        };
        let ledge: Vec<bool> = (0..nseg).map(|e| ledges.contains(&(ch[e], ch[(e + 1) % k]))).collect();
        let mut ew: Vec<f64> = (0..nseg).map(|e| if ledge[e] { (gaps[e] * 0.5).max(STRIP_W) } else if gaps[e] > 0.0 { gaps[e] * 0.5 } else {
            let w = STRIP_W + reach(e, e).max(reach((e + 1) % k, e));
            if w > STRIP_W { clear(e, w) } else { w }
        }).collect();
        // (a widened strip tapers off: the narrower edges beside it widened too, as far as nothing is in their way)
        if ew.iter().any(|&w| w > STRIP_W) {
            let el: Vec<f64> = (0..nseg).map(|e| norm(sub(p[(e + 1) % k], p[e]))).collect();
            let most: Vec<f64> = (0..nseg).map(|e| STRIP_W + cut_room(&net, &sboxes, &gore_cuts, p[e], rn[e])
                .min(cut_room(&net, &sboxes, &gore_cuts, p[(e + 1) % k], rn[e]))).collect();
            let mut want = ew.clone();
            let laps = if *closed { 2 } else { 1 };
            let mut pass = |fwd: bool| {
                let mut last: Option<usize> = None;
                for i in 0..nseg * laps {
                    let e = if fwd { i % nseg } else { nseg - 1 - i % nseg };
                    if gaps[e] > 0.0 { last = None; continue; }     // (a twin's median: its width is the gap's)
                    if let Some(q) = last { want[e] = want[e].max((want[q] - WIDEN_RATE * 0.5 * (el[q] + el[e])).min(most[e])); }
                    last = Some(e);
                }
            };
            pass(true);
            pass(false);
            for e in 0..nseg { if gaps[e] <= 0.0 && want[e] > ew[e] + 1e-9 { ew[e] = ew[e].max(clear(e, want[e])); } }
        }
        let mut nrm: Vec<P2> = Vec::with_capacity(k);
        let mut wv: Vec<f64> = Vec::with_capacity(k);
        for i in 0..k {
            let (prev, next) = if *closed { (Some((i + nseg - 1) % nseg), Some(i % nseg)) } else {
                (if i > 0 { Some(i - 1) } else { None }, if i < nseg { Some(i) } else { None })
            };
            let (n, c, w) = match (prev, next) {
                (Some(a), Some(b)) => { let n = unit(add(rn[a], rn[b])).unwrap_or(rn[b]); (n, dot(n, rn[b]).max(0.5), ew[a].min(ew[b])) }
                (Some(a), None) => (rn[a], 1.0, ew[a]),
                (None, Some(b)) => (rn[b], 1.0, ew[b]),
                (None, None) => ([0.0, 0.0], 1.0, STRIP_W),
            };
            nrm.push(n);
            wv.push(w / c);
        }
        // (M5: a twin's median fill to the middle of the gap measured at each vertex along its own normal, refined to
        // MEDIAN_TOL_M (the per-edge gaps and the miter left the two halves overlapping by decimetres where the twins
        // are not quite parallel: 46 m2 of coplanar double owners at 973d))
        for i in 0..k {
            let (prev, next) = if *closed { (Some((i + nseg - 1) % nseg), Some(i % nseg)) } else {
                (if i > 0 { Some(i - 1) } else { None }, if i < nseg { Some(i) } else { None })
            };
            let med = prev.map(|a| gaps[a] > 0.0).unwrap_or(false) || next.map(|b| gaps[b] > 0.0).unwrap_or(false);
            if !med { continue; }
            let gmax = prev.map(|a| gaps[a]).unwrap_or(0.0).max(next.map(|b| gaps[b]).unwrap_or(0.0));
            let zi = m.v[ch[i] as usize][2] as f64 / 1000.0;
            let mut hs3: Vec<(u32, f64)> = Vec::new();
            let hit = |d: f64, hs3: &mut Vec<(u32, f64)>| -> bool {
                kgrid.heights(&m.v, &m.t, add(p[i], scale(nrm[i], d)), hs3);
                hs3.iter().any(|&(_t, z)| absf(z - zi) <= TWIN_DZ_M)
            };
            let (mut lo, mut hi) = (COVER_OUT_M, f64::NAN);
            let mut d = COVER_OUT_M + TWIN_STEP_M;
            while d <= gmax * 1.1 + TWIN_STEP_M {
                if hit(d, &mut hs3) { hi = d; break; }
                lo = d;
                d += TWIN_STEP_M;
            }
            if !hi.is_finite() { continue; }
            while hi - lo > MEDIAN_TOL_M {
                let mid = 0.5 * (lo + hi);
                if hit(mid, &mut hs3) { hi = mid; } else { lo = mid; }
            }
            let own = prev.map(|a| ledge[a]).unwrap_or(false) || next.map(|b| ledge[b]).unwrap_or(false);
            wv[i] = wv[i].min((0.5 * (lo + hi) * 0.5).max(if own { STRIP_W } else { 0.0 }));     // (room for its parapet)
        }
        let inner: Vec<u32> = ch.iter().map(|&i| vid(i, &mut out)).collect();
        let mut outer: Vec<u32> = Vec::with_capacity(k);
        let mut pts3: Vec<[f64; 3]> = Vec::with_capacity(k);
        for i in 0..k {
            let z = out.v[inner[i] as usize][2];
            let q = add(p[i], scale(nrm[i], wv[i]));
            let q = [mm(q[0]) as f64 / 1000.0, mm(q[1]) as f64 / 1000.0];
            outer.push(out.v.len() as u32);
            out.v.push([q[0], q[1], z]);
            pts3.push([q[0], q[1], z]);
        }
        lines3.push(Edged { inner, outer, pts3, nrm, ledge, first });
    }
    let slits = nosefill::slits(&sides, &ends, &pv);
    drop(sides);
    let mut fill: Vec<([u32; 3], i32, f64)> = Vec::new();
    let mut pockets: Vec<&nosefill::Pocket> = Vec::new();
    let (mut slits_n, mut floors) = (0usize, 0usize);
    let is_bare = |t: [[f64; 3]; 3], hs: &mut Vec<_>| nosefill::inside(t).iter().all(|c| {
        kgrid.heights(&m.v, &m.t, [c[0], c[1]], hs);
        !hs.iter().any(|&(_t, z): &(u32, f64)| absf(z - c[2]) <= TWIN_DZ_M)
    });
    for n in 0..tries[0].len() {
        // (the whole of it, else its last metres: never over a face that lies in it, a third deck between the two)
        let mut found: Option<(&nosefill::Pocket, Vec<u32>, Vec<[usize; 3]>)> = None;
        let (mut bank, mut met) = (false, false);
        for q in [&tries[0][n], &tries[1][n]] {
            let (a, b) = (&lines3[q.x], &lines3[q.y]);
            let nx = chains[q.x].1.len();
            if (q.xi..nx).any(|e| taken[q.x][e]) || (0..q.yi).any(|e| taken[q.y][e]) { met = true; break; }
            // along x to the road's end, across it, back along y, and over the two halves' outer line
            let mut ids: Vec<u32> = a.inner[q.xi..nx].to_vec();
            for &c in &q.end { ids.push(vid(c, &mut out)); }
            if q.ring { ids.pop(); } else {
                ids.extend_from_slice(&b.inner[1..=q.yi]);
                ids.push(b.outer[q.yi]);
                ids.push(a.outer[q.xi]);
            }
            let line = |l: &[u32]| -> Vec<[f64; 3]> { l.iter().map(|&i| out.v[i as usize]).collect() };
            let at = line(&ids);
            let p: Vec<I2> = at.iter().map(|v| [mm(v[0]), mm(v[1])]).collect();
            let Some(tris) = nosefill::triangles(&p) else { continue };
            let faces: Vec<[[f64; 3]; 3]> = tris.iter().map(|t| t.map(|i| at[i])).collect();
            if !faces.iter().all(|t| is_bare(*t, &mut hs)) { continue; }
            // (not as a bank from one deck up to the other, 0.85 m across the edge of a lane: the halves with
            // their step stay, over a floor. A hole one chain goes all round has no halves to go back to)
            let own = nosefill::slope(&line(&a.inner[q.xi..=nx])).max(nosefill::slope(&line(&b.inner[0..=q.yi])));
            let most = (own + nosefill::FILL_STEEP).max(nosefill::FILL_FLAT);
            bank = !q.ring && nosefill::steep_share(&faces, most) > nosefill::FILL_STEEP_SHARE;
            if found.is_none() || !bank { found = Some((q, ids, tris)); }
            if !bank { break; }
        }
        // the decks apart in height right from the road's end, or a bank between them: a floor as high as the lower one
        let q = &tries[0][n];
        if !met && !q.ring && (bank || (found.is_none() && q.cut)) {
            let (a, b) = (&lines3[q.x], &lines3[q.y]);
            let xs: Vec<[f64; 3]> = a.pts3.iter().rev().copied().collect();
            let row: Vec<[f64; 3]> = q.end.iter().map(|&c| { let i = vid(c, &mut out); out.v[i as usize] }).collect();
            let f = nosefill::floor(&xs, &b.pts3, &row).unwrap_or_default();
            let p: Vec<I2> = f.iter().map(|v| [mm(v[0]), mm(v[1])]).collect();
            let tris = nosefill::triangles(&p).filter(|t| t.iter().all(|t| is_bare(t.map(|i| f[i]), &mut hs)));
            if let Some(tris) = tris {
                let at = out.v.len() as u32;
                out.v.extend(f.iter().map(|v| v.map(|c| mm(c) as f64 / 1000.0)));
                let (own, d) = chains[q.x].4[chains[q.x].1.len() - 1];
                for t in tris { fill.push((t.map(|i| at + i as u32), if own >= 0 { own } else { a.first }, d)); }
                floors += 1;
                continue;
            }
        }
        let Some((q, ids, tris)) = found else { continue };
        let nx = chains[q.x].1.len();
        let (f, d) = chains[q.x].4[nx - 1];
        for t in tris { fill.push(([ids[t[0]], ids[t[1]], ids[t[2]]], if f >= 0 { f } else { lines3[q.x].first }, d)); }
        for e in q.xi..nx { taken[q.x][e] = true; }
        for e in 0..q.yi { taken[q.y][e] = true; }
        pockets.push(q);
    }
    for (v, on) in &slits {
        if on.iter().any(|&(c, e)| taken[c][e]) { continue; }
        let ids: Vec<u32> = v.iter().map(|&c| vid(c, &mut out)).collect();
        let p: Vec<I2> = ids.iter().map(|&i| { let v = out.v[i as usize]; [mm(v[0]), mm(v[1])] }).collect();
        let Some(tris) = nosefill::triangles(&p) else { continue };
        if !tris.iter().all(|t| is_bare(t.map(|i| out.v[ids[i] as usize]), &mut hs)) { continue; }
        let (f, d) = on.first().map(|&(c, e)| (chains[c].4[e].0.max(lines3[c].first), chains[c].4[e].1)).or_else(|| v.iter().find_map(|a| end_of.get(a).copied())).unwrap_or((-1, 0.0));
        for t in tris { fill.push(([ids[t[0]], ids[t[1]], ids[t[2]]], f, d)); }
        for &(c, e) in on { taken[c][e] = true; }
        slits_n += 1;
    }
    for (ci, (ch, gaps, _sis, closed, own)) in chains.iter().enumerate() {
        let Edged { inner, outer, pts3, nrm, ledge, first } = &lines3[ci];
        let first = *first;
        let k = ch.len();
        let nseg = gaps.len();
        let p: Vec<P2> = ch.iter().map(|&i| pv(i)).collect();
        for s in 0..nseg {
            if taken[ci][s] { continue; }
            let (a, b) = (s, (s + 1) % k);
            for t in [[inner[a], outer[a], outer[b]], [inner[a], outer[b], inner[b]]] {
                out.t.push(t);
                out.kind.push(if gaps[s] > 0.0 { K_MEDIAN } else { K_STRIP });
                let (f, d) = own[s];
                out.feat.push(if f >= 0 { f } else { first });
                out.depth.push(d);
                strip_tris += 1;
            }
            if gaps[s] > 0.0 { twin_m += norm(sub(p[b], p[a])); }
        }
        // the parapet runs: the chain's edges with no twin beside them at their height
        let mut s = 0;
        while s < nseg {
            let bare = |s: usize| (gaps[s] > 0.0 && !ledge[s]) || taken[ci][s];
            if bare(s) { s += 1; continue; }
            let s0 = s;
            while s < nseg && !bare(s) { s += 1; }
            let whole = *closed && s0 == 0 && s == nseg;
            let idx: Vec<usize> = if whole { (0..k).collect() } else { (s0..=s).map(|i| i % k).collect() };
            out.runs.push(Run { p: idx.iter().map(|&i| pts3[i]).collect(), out: idx.iter().map(|&i| nrm[i]).collect(), closed: whole, feat: first });
        }
    }
    for (t, f, d) in &fill {
        out.t.push(*t);
        out.kind.push(K_MEDIAN);
        out.feat.push(*f);
        out.depth.push(*d);
    }
    for q in &pockets {
        // (the gap goes on open past a pocket shut on both sides: the parapets of its two decks meet across it)
        let (a, b) = (lines3[q.x].pts3[q.xi], lines3[q.y].pts3[q.yi]);
        let Some(d) = unit([b[0] - a[0], b[1] - a[1]]) else { continue };
        if q.shut {
            out.runs.push(Run { p: vec![a, b], out: vec![[d[1], -d[0]]; 2], closed: false, feat: lines3[q.x].first });
        }
    }
    if !fill.is_empty() {
        // (the halves' outer vertices nothing uses any more)
        let mut to = vec![u32::MAX; out.v.len()];
        for t in &out.t { for &i in t { to[i as usize] = 0; } }
        let mut n = 0u32;
        for q in to.iter_mut() { if *q == 0 { *q = n; n += 1; } }
        let mut i = 0;
        out.v.retain(|_| { i += 1; to[i - 1] != u32::MAX });
        for t in out.t.iter_mut() { for i in t.iter_mut() { *i = to[*i as usize]; } }
    }
    // markings on the kept faces
    let mut mremap: BTreeMap<u32, u32> = BTreeMap::new();
    for (ti, tr) in marks.t.iter().enumerate() {
        let c = [(marks.v[tr[0] as usize][0] + marks.v[tr[1] as usize][0] + marks.v[tr[2] as usize][0]) as f64 / 3000.0,
                 (marks.v[tr[0] as usize][1] + marks.v[tr[1] as usize][1] + marks.v[tr[2] as usize][1]) as f64 / 3000.0];
        let zc = (marks.v[tr[0] as usize][2] + marks.v[tr[1] as usize][2] + marks.v[tr[2] as usize][2]) as f64 / 3000.0;
        kgrid.heights(&m.v, &m.t, c, &mut hs);
        if !hs.iter().any(|&(_t, z)| absf(z - zc) <= 0.25) { continue; }
        let mut t = [0u32; 3];
        for k in 0..3 {
            let i = tr[k];
            t[k] = *mremap.entry(i).or_insert_with(|| {
                let q = marks.v[i as usize];
                out.mv.push([q[0] as f64 / 1000.0, q[1] as f64 / 1000.0, q[2] as f64 / 1000.0]);
                (out.mv.len() - 1) as u32
            });
        }
        out.mt.push(t);
        out.mc.push(marks.colour[ti]);
    }
    out.fallback = fallback.into_iter().collect();
    let t4 = crate::cpu_now();
    out.json = format!(
        "{{\"strokes\":{},\"skews\":{},\"skews_dropped\":{},\"rail_floors\":{},\"delivered\":{},\"knots_fixed\":{},\"blends\":{},\"blend_max_mm\":{:.1},\"gore_cuts\":{},\"mouth_rows\":{},\"faces\":{},\"dropped\":{},\"fallback\":{},\"runs\":{},\"twin_m\":{:.1},\"strip_tris\":{},\"pockets\":{},\"slits\":{},\"floors\":{},\"marks\":{},\"cpu_ms\":{{\"profile\":{:.3},\"heights\":{:.3},\"surface\":{:.3},\"decks\":{:.3},\"total\":{:.3}}}}}",
        ns, skews_set, skews_dropped, net.rail_floors.len(), d.iter().filter(|&&x| x).count(), knots_fixed, blends, blend_max_mm, gore_cuts.len(), mouth_rows, kept.len(), dropped, out.fallback.len(), out.runs.len(), twin_m, strip_tris, pockets.len(), slits_n, floors, out.mt.len(),
        (t1 - t0) * 1e3, (t2 - t1) * 1e3, (t3 - t2) * 1e3, (t4 - t3) * 1e3, (t4 - t0) * 1e3);
    Ok(out)
}

/// The decks' whole input as one file (the CLI's `roadsys decks IN` builds it again, on Linux and on Windows, for the
/// byte comparison): the place, quad and cut (io::write_tile, its ground the heights asked, in order) and the lines.
pub fn encode_input(place: &Place, quad: [[f64; 2]; 4], cut: (f64, f64), ground: &[f64], lines: &[DeckLine], areas_on: bool) -> Vec<u8> {
    encode_input_skewed(place, quad, cut, ground, lines, areas_on, &[])
}

/// encode_input with the skewed ends ("RSDECK02" when there are any, after the lines: their count and x y dx dy).
pub fn encode_input_skewed(place: &Place, quad: [[f64; 2]; 4], cut: (f64, f64), ground: &[f64], lines: &[DeckLine], areas_on: bool,
                           skews: &[[f64; 4]]) -> Vec<u8> {
    let t = crate::io::TileInput { place: place.clone(), quad, id: (0, 0), frame: 0, cut, ground: ground.to_vec(), areas_on };
    let tb = crate::io::write_tile(&t);
    let mut b = if skews.is_empty() { b"RSDECK01".to_vec() } else { b"RSDECK02".to_vec() };
    b.extend_from_slice(&(tb.len() as u64).to_le_bytes());
    b.extend_from_slice(&tb);
    b.extend_from_slice(&(lines.len() as u64).to_le_bytes());
    for l in lines {
        b.extend_from_slice(&(l.feat.len() as u64).to_le_bytes());
        b.extend_from_slice(l.feat.as_bytes());
        b.extend_from_slice(&(l.p.len() as u64).to_le_bytes());
        for q in &l.p { for v in q { b.extend_from_slice(&v.to_bits().to_le_bytes()); } }
    }
    if !skews.is_empty() {
        b.extend_from_slice(&(skews.len() as u64).to_le_bytes());
        for k in skews { for v in k { b.extend_from_slice(&v.to_bits().to_le_bytes()); } }
    }
    b
}

/// encode_input's file built again: (the output's bytes, the decks).
pub fn run_input(b: &[u8]) -> Result<(Vec<u8>, Decks), String> {
    let bad = || "not a roadsys decks input".to_string();
    let u64_at = |i: usize| -> Result<u64, String> { Ok(u64::from_le_bytes(b.get(i..i + 8).ok_or_else(bad)?.try_into().unwrap())) };
    if b.len() < 16 || (&b[..8] != b"RSDECK01" && &b[..8] != b"RSDECK02") { return Err(bad()); }
    let with_skews = &b[..8] == b"RSDECK02";
    let n = u64_at(8)? as usize;
    let t = crate::io::read_tile(b.get(16..16 + n).ok_or_else(bad)?)?;
    let mut i = 16 + n;
    let nl = u64_at(i)? as usize;
    i += 8;
    let mut lines = Vec::with_capacity(nl);
    for _ in 0..nl {
        let k = u64_at(i)? as usize;
        i += 8;
        let feat = String::from_utf8(b.get(i..i + k).ok_or_else(bad)?.to_vec()).map_err(|_| bad())?;
        i += k;
        let np = u64_at(i)? as usize;
        i += 8;
        let mut p = Vec::with_capacity(np);
        for _ in 0..np {
            let mut q = [0.0; 3];
            for c in 0..3 { q[c] = f64::from_bits(u64_at(i)?); i += 8; }
            p.push(q);
        }
        lines.push(DeckLine { feat, p });
    }
    let mut skews: Vec<[f64; 4]> = Vec::new();
    if with_skews {
        let ns = u64_at(i)? as usize;
        i += 8;
        for _ in 0..ns.min(1 << 20) {
            let mut q = [0.0; 4];
            for c in 0..4 { q[c] = f64::from_bits(u64_at(i)?); i += 8; }
            skews.push(q);
        }
    }
    let at = std::cell::Cell::new(0usize);
    let g = |pts: &[P2]| -> Vec<f64> {
        let k = at.get();
        let v: Vec<f64> = (0..pts.len()).map(|j| t.ground.get(k + j).copied().unwrap_or(f64::NAN)).collect();
        at.set(k + pts.len());
        v
    };
    let o = build_skewed(&t.place, t.quad, &g, &lines, Opts { cut_grid: t.cut.0, cut_offset: t.cut.1, areas: t.areas_on, ..Default::default() }, &skews);
    Ok((output_bytes(&o), o))
}

/// The decks' output as bytes (everything but the timings).
pub fn output_bytes(o: &Decks) -> Vec<u8> {
    let mut b = Vec::new();
    let mut f = |v: f64| b.extend_from_slice(&v.to_bits().to_le_bytes());
    for q in &o.v { for &v in q { f(v); } }
    for q in &o.mv { for &v in q { f(v); } }
    for &dd in &o.depth { f(dd); }
    for r in &o.runs { for q in &r.p { for &v in q { f(v); } } for q in &r.out { f(q[0]); f(q[1]); } f(if r.closed { 1.0 } else { 0.0 }); f(r.feat as f64); }
    for t in o.t.iter().chain(o.mt.iter()) { for &v in t { b.extend_from_slice(&v.to_le_bytes()); } }
    b.extend_from_slice(&o.kind);
    b.extend_from_slice(&o.mc);
    for &v in &o.feat { b.extend_from_slice(&v.to_le_bytes()); }
    for st in o.feats.iter().chain(o.fallback.iter()) { b.extend_from_slice(st.as_bytes()); b.push(0); }
    b
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::io::Seg;

    fn seg(fid: &str, pts: &[[f64; 2]], cons: &[(&str, usize)], bridge: Option<(f64, f64)>) -> Seg {
        Seg { fid: fid.into(), code: "US".into(), cls_s: "secondary".into(), pave: 7.0, drive: 7.0, inferred: 2, cls: 4, dir: 0,
              lanes: 2, lfw: -1, lbw: -1, kmh: 60.0, lane_w: 3.5, pts: pts.to_vec(), cons: cons.iter().map(|(c, v)| (c.to_string(), *v)).collect(),
              bridge: bridge.into_iter().collect(), level: bridge.map(|b| vec![(b.0, b.1, 1.0)]).unwrap_or_default(), ..Default::default() }
    }

    fn place(rev: bool) -> Place {
        let mut segs = vec![
            seg("a", &[[-400.0, 0.0], [-40.0, 0.0]], &[("n1", 1)], None),
            seg("b", &[[-40.0, 0.0], [40.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
            seg("c", &[[40.0, 0.0], [400.0, 0.0]], &[("n2", 0)], None),
            seg("x", &[[0.0, -300.0], [0.0, 300.0]], &[], None),
        ];
        if rev { segs.reverse(); }
        Place { segs, ..Default::default() }
    }

    fn g(p: &[P2]) -> Vec<f64> { p.iter().map(|q| 10.0 + 0.001 * q[0]).collect() }

    const Q: [[f64; 2]; 4] = [[-128.0, -128.0], [128.0, -128.0], [128.0, 128.0], [-128.0, 128.0]];

    fn lines() -> Vec<DeckLine> {
        vec![DeckLine { feat: "b".into(), p: vec![[-40.0, 0.0, 10.0], [0.0, 0.0, 16.0], [40.0, 0.0, 10.0]] }]
    }

    #[test]
    fn decks_take_todays_heights_and_parapets_run_along_both_edges() {
        let o = build(&place(false), Q, &g, &lines(), Opts::default());
        assert!(o.fallback.is_empty(), "{:?}", o.fallback);
        assert!(o.t.iter().zip(o.kind.iter()).filter(|(_, &k)| k < K_STRIP).count() > 10);
        // the deck's middle at today's height (flat across: no crossfall on a structure here)
        let mid = o.t.iter().zip(o.kind.iter()).filter(|(_, &k)| k < K_STRIP).flat_map(|(t, _)| t.iter().map(|&i| o.v[i as usize]))
            .filter(|p| absf(p[0]) < 0.5).collect::<Vec<_>>();
        assert!(!mid.is_empty());
        for p in &mid { assert!(absf(p[2] - 16.0) < 0.05, "{:?}", p); }
        // two parapet runs (the two long edges), none across the ends
        assert_eq!(o.runs.len(), 2, "{}", o.json);
        for r in &o.runs {
            let len: f64 = r.p.windows(2).map(|w| norm(sub([w[1][0], w[1][1]], [w[0][0], w[0][1]]))).sum();
            assert!(len > 70.0 && len < 90.0, "{len}");
            assert!(r.p.iter().all(|q| absf(q[1]) > 3.0));
        }
    }

    /// (#1762) A ramp on a bridge up to its nose on a road that is on the ground: the deck ends at its own height there, not
    /// at the road's in this read's solve (4 m lower here; the last row alone hung 1 to 5 m off the deck).
    #[test]
    fn a_ramp_deck_s_last_row_at_its_nose_is_level_with_the_deck() {
        let line = [[-400.0, 70.0], [-160.0, 28.0], [-60.0, 7.0], [0.0, 0.0]];
        let mut segs = vec![seg("a", &[[-600.0, 0.0], [0.0, 0.0]], &[("m", 1)], None), seg("b", &[[0.0, 0.0], [600.0, 0.0]], &[("m", 0)], None),
                            seg("r", &line, &[("m", 3)], Some((0.3, 1.0)))];
        for (s, lanes) in segs.iter_mut().zip([3i64, 4, 1]) {
            s.cls_s = "motorway".into(); s.cls = 1; s.dir = 1; s.lanes = lanes; s.kmh = 100.0;
            s.pave = 4.0 * lanes as f64 + 2.0; s.drive = 3.6 * lanes as f64;
        }
        segs[2].link = true;
        let l = DeckLine { feat: "r".into(), p: line.iter().map(|q| [q[0], q[1], 14.0]).collect() };
        let o = build(&Place { segs, ..Default::default() }, Q, &|p: &[P2]| vec![10.0; p.len()], &[l], Opts::default());
        let z: Vec<f64> = o.t.iter().zip(o.kind.iter()).filter(|(_, &k)| k < K_STRIP).flat_map(|(t, _)| t.iter().map(|&i| o.v[i as usize][2])).collect();
        assert!(z.len() > 30, "{}", o.json);
        assert!(z.iter().all(|&z| absf(z - 14.0) < 0.3), "{:?}", z.iter().fold((99.0f64, 0.0f64), |m, &z| (m.0.min(z), m.1.max(z))));
    }

    /// (#514) Two bridges merge: the ramp's nose lies `before` m before the motorway's bridge begins (the ramp's began
    /// earlier), and its deck 0.35 m over the motorway's. The ramp's lanes are drawn from its nose on, and at the ramp's height.
    #[test]
    fn a_bridge_joining_another_is_drawn_whole_and_at_its_own_height() {
        let line = [[-400.0, 70.0], [-160.0, 28.0], [-60.0, 9.0], [0.0, 0.0]];
        let made = |from: f64| -> (Vec<(f64, f64, f64)>, f64) {
            let mut segs = vec![seg("a", &[[-600.0, 0.0], [0.0, 0.0]], &[("m", 1)], Some((1.0 + from / 600.0, 1.0))),
                                seg("b", &[[0.0, 0.0], [600.0, 0.0]], &[("m", 0)], Some((0.0, 0.5))),
                                seg("r", &line, &[("m", 3)], Some((0.6, 1.0)))];
            for (s, lanes) in segs.iter_mut().zip([3i64, 4, 1]) {
                s.cls_s = "motorway".into(); s.cls = 1; s.dir = 1; s.lanes = lanes; s.kmh = 100.0;
                s.pave = 4.0 * lanes as f64 + 2.0; s.drive = 3.6 * lanes as f64;
            }
            segs[2].link = true;
            let place = Place { segs, ..Default::default() };
            let mut net = crate::net::build(&place, &[0, 1, 2]);
            part::layout(&mut net);
            let nose = net.strokes.iter().find_map(|s| s.snap0.or(s.snap1)).expect("the ramp has its nose on the motorway").s - 600.0;
            let ls = [DeckLine { feat: "a".into(), p: vec![[from, 0.0, 14.0], [0.0, 0.0, 14.0]] },
                      DeckLine { feat: "b".into(), p: vec![[0.0, 0.0, 14.0], [300.0, 0.0, 14.0]] },
                      DeckLine { feat: "r".into(), p: line.iter().map(|q| [q[0], q[1], 14.35 - 0.35 * clampf(1.0 + q[0] / 60.0, 0.0, 1.0)]).collect() }];
            let o = build(&place, Q, &|p: &[P2]| vec![10.0; p.len()], &ls, Opts::default());
            assert!(o.fallback.is_empty(), "{:?}", o.fallback);
            // (the deck's height along the ramp's line, NaN where there is none)
            let at = |q: P2| -> f64 {
                o.t.iter().zip(&o.kind).filter(|(_, &k)| k < K_STRIP).find_map(|(t, _)| {
                    let v = t.map(|i| o.v[i as usize]);
                    let d = (v[1][0] - v[0][0]) * (v[2][1] - v[0][1]) - (v[2][0] - v[0][0]) * (v[1][1] - v[0][1]);
                    let b = ((q[0] - v[0][0]) * (v[2][1] - v[0][1]) - (v[2][0] - v[0][0]) * (q[1] - v[0][1])) / d;
                    let c = ((v[1][0] - v[0][0]) * (q[1] - v[0][1]) - (q[0] - v[0][0]) * (v[1][1] - v[0][1])) / d;
                    if b >= -1e-6 && c >= -1e-6 && b + c <= 1.0 + 1e-6 { Some(v[0][2] + b * (v[1][2] - v[0][2]) + c * (v[2][2] - v[0][2])) } else { None }
                }).unwrap_or(f64::NAN)
            };
            let xs = (0..24).map(|i| nose - 10.0 + i as f64);
            (xs.map(|x| (x, at([x, 9.0 - (x + 60.0) * 0.19]), at([x, 0.0]))).collect(), nose)
        };
        let (_, nose) = made(-300.0);
        assert!(nose < -40.0 && nose > -140.0, "{}", nose);
        let (z, moved) = made(nose + 2.0);
        assert!(moved > nose + 2.0 && moved < nose + 3.0, "{} {}", nose, moved);
        for &(x, ramp, main) in &z {
            assert!(absf(ramp - 14.35) < 0.08, "the ramp at {}: {}", x, ramp);
            if x > nose + 3.0 { assert!(absf(main - 14.0) < 0.05, "the motorway at {}: {}", x, main); }
        }
        // (with the motorway's bridge begun well before, the nose is where it was)
        assert_eq!(made(nose - 20.0).1, nose);
    }

    /// (#1749) The map's paved width steps from 7 to 15 m at a joint on a bridge: the parapet tapers across it.
    #[test]
    fn a_wider_mapped_road_tapers_in_no_jog() {
        let mut segs = vec![
            seg("a", &[[-400.0, 0.0], [-100.0, 0.0]], &[("n1", 1)], None),
            seg("b", &[[-100.0, 0.0], [0.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
            seg("c", &[[0.0, 0.0], [100.0, 0.0]], &[("n2", 0), ("n3", 1)], Some((0.0, 1.0))),
            seg("d", &[[100.0, 0.0], [400.0, 0.0]], &[("n3", 0)], None),
        ];
        segs[2].pave = 15.0;
        let ln = |f: &str, x0: f64, x1: f64| DeckLine { feat: f.into(), p: vec![[x0, 0.0, 16.0], [x1, 0.0, 16.0]] };
        let o = build(&Place { segs, ..Default::default() }, Q, &g, &[ln("b", -100.0, 0.0), ln("c", 0.0, 100.0)], Opts::default());
        assert!(o.fallback.is_empty(), "{:?}", o.fallback);
        assert_eq!(o.runs.len(), 2, "{}", o.json);
        for r in &o.runs {
            for w in r.p.windows(2) {
                let (dx, dy) = (absf(w[1][0] - w[0][0]), absf(w[1][1] - w[0][1]));
                assert!(dy <= 0.25 * dx + 0.02, "a jog: {:?} -> {:?}", w[0], w[1]);
            }
            let y = |x: f64| r.p.iter().filter(|q| absf(q[0] - x) < 3.0).map(|q| absf(q[1])).fold(0.0f64, f64::max);
            assert!(y(50.0) > 7.4 && y(-60.0) < 5.5, "{} {}", y(50.0), y(-60.0));
        }
    }

    /// (#1749) The edge strips of a deck over two bridges mapped end to end are each their own bridge's: name and depth.
    #[test]
    fn an_edge_strip_is_its_own_bridges() {
        let mut segs = vec![
            seg("a", &[[-400.0, 0.0], [-100.0, 0.0]], &[("n1", 1)], None),
            seg("b", &[[-100.0, 0.0], [0.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
            seg("c", &[[0.0, 0.0], [100.0, 0.0]], &[("n2", 0), ("n3", 1)], Some((0.0, 1.0))),
            seg("d", &[[100.0, 0.0], [400.0, 0.0]], &[("n3", 0)], None),
        ];
        segs[1].depth = 3.0;
        segs[2].depth = 0.6;
        let ln = |f: &str, x0: f64, x1: f64| DeckLine { feat: f.into(), p: vec![[x0, 0.0, 16.0], [x1, 0.0, 16.0]] };
        let o = build(&Place { segs, ..Default::default() }, Q, &g, &[ln("b", -100.0, 0.0), ln("c", 0.0, 100.0)], Opts::default());
        assert!(o.fallback.is_empty(), "{:?}", o.fallback);
        let mut seen = BTreeSet::new();
        for (i, t) in o.t.iter().enumerate().filter(|(i, _)| o.kind[*i] == K_STRIP) {
            let x = t.iter().map(|&v| o.v[v as usize][0]).sum::<f64>() / 3.0;
            let want = if x < 0.0 { "b" } else { "c" };
            assert_eq!(o.feats[o.feat[i] as usize], want, "at x = {x}");
            seen.insert(want);
        }
        assert_eq!(seen.len(), 2);
    }

    /// (#1748) A ground road meets a road mapped as one bridge right across it: the deck goes on through the junction,
    /// open to the side road. Where only one road comes in on a bridge, the junction stays the ground's past that
    /// bridge's end; up to it, the ground there far under it, the bridge is drawn (#1785: a slot across the road).
    #[test]
    fn a_side_road_leaves_no_gap_in_a_bridge() {
        let area = |both: bool| {
            let segs = vec![
                seg("a", &[[-400.0, 0.0], [-60.0, 0.0]], &[("n1", 1)], None),
                seg("b", &[[-60.0, 0.0], [0.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
                seg("c", &[[0.0, 0.0], [60.0, 0.0]], &[("n2", 0), ("n3", 1)], if both { Some((0.0, 1.0)) } else { None }),
                seg("d", &[[60.0, 0.0], [400.0, 0.0]], &[("n3", 0)], None),
                seg("t", &[[0.0, 0.0], [0.0, 100.0]], &[("n2", 0)], None),
            ];
            let ln = |f: &str, x0: f64, x1: f64| DeckLine { feat: f.into(), p: vec![[x0, 0.0, 16.0], [x1, 0.0, 16.0]] };
            let mut l = vec![ln("b", -60.0, 0.0)];
            if both { l.push(ln("c", 0.0, 60.0)); }
            let o = build(&Place { segs, ..Default::default() }, Q, &g, &l, Opts::default());
            assert!(o.fallback.is_empty(), "{:?}", o.fallback);
            // no parapet across the side road
            assert!(o.runs.iter().all(|r| r.p.windows(2).all(|w| !(w[0][1].min(w[1][1]) > 2.0 && w[0][0].min(w[1][0]) < -0.5 && w[0][0].max(w[1][0]) > 0.5))), "{both}");
            if !both {
                let x = o.t.iter().zip(&o.kind).filter(|(_, &k)| k < K_STRIP).flat_map(|(t, _)| t.map(|i| o.v[i as usize][0])).fold(f64::NEG_INFINITY, f64::max);
                assert!(absf(x) < 0.01, "the deck ends at {x}, the bridge at 0");
                assert!(o.t.iter().zip(&o.kind).filter(|(_, &k)| k < K_STRIP).all(|(t, _)| {
                    let q = t.map(|i| o.v[i as usize]);
                    (q[1][0] - q[0][0]) * (q[2][1] - q[0][1]) - (q[2][0] - q[0][0]) * (q[1][1] - q[0][1]) > 0.0
                }), "a face of the deck looks down");
            }
            // m2 of deck within 5 m of the node, on the road
            o.t.iter().zip(&o.kind).filter(|(_, &k)| k < K_STRIP).map(|(t, _)| t.map(|i| o.v[i as usize]))
                .filter(|t| absf((t[0][0] + t[1][0] + t[2][0]) / 3.0) < 5.0)
                .map(|t| absf((t[1][0] - t[0][0]) * (t[2][1] - t[0][1]) - (t[2][0] - t[0][0]) * (t[1][1] - t[0][1])) / 2.0).sum::<f64>()
        };
        assert!(area(true) > 55.0, "{}", area(true));
        let one = area(false);
        assert!(one > 30.0 && one < 0.6 * area(true), "{one}");
    }

    /// ... and with the ground there at the bridge's height the junction is the ground's from its mouth on, as before.
    #[test]
    fn a_junction_on_level_ground_takes_the_bridges_last_metres() {
        let far = |lift: f64| {
            let segs = vec![
                seg("a", &[[-400.0, 0.0], [-60.0, 0.0]], &[("n1", 1)], None),
                seg("b", &[[-60.0, 0.0], [0.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
                seg("c", &[[0.0, 0.0], [60.0, 0.0]], &[("n2", 0)], None),
                seg("t", &[[0.0, 0.0], [0.0, 100.0]], &[("n2", 0)], None),
            ];
            let ln = DeckLine { feat: "b".into(), p: vec![[-60.0, 0.0, 16.0], [0.0, 0.0, 16.0]] };
            let gr = move |q: &[P2]| -> Vec<f64> { q.iter().map(|p| if p[0] > -20.0 { 16.0 - lift } else { 10.0 }).collect() };
            let o = build(&Place { segs, ..Default::default() }, Q, &gr, &[ln], Opts::default());
            o.t.iter().zip(&o.kind).filter(|(_, &k)| k < K_STRIP).flat_map(|(t, _)| t.map(|i| o.v[i as usize][0])).fold(f64::NEG_INFINITY, f64::max)
        };
        assert!(far(0.05) < -2.0, "{}", far(0.05));
        assert!(absf(far(4.0)) < 0.01, "{}", far(4.0));
    }

    /// Four roads meet at one node, all of them bridges there: two long ones from the west, two that are on the ground again
    /// after 8 and 5.5 m, inside the junction's mouth. So it counts as the ground's.
    struct Meet { at: f64, past: f64, dz: f64, built: bool, short: f64, west: f64, apart: f64, far: f64, link: f64, more: Vec<Seg>, q: [P2; 4], back: bool, c: &'static str, again: Option<(f64, f64)> }

    fn meet(f: &dyn Fn(&mut Meet)) -> Vec<(String, [f64; 3])> {
        // (west, apart: m of the first one, degrees between the two long ones; far: the ground past its other end;
        // link: that past a link's other end;
        // at: the ground round the node , under the ends of all four; past: that at the other ends; dz: the eastern decks over the western; short: m the
        // map ends the bridges short of the node; c: that road's id, again: where on it there is a second bridge)
        let mut m = Meet { at: 15.5, past: 16.0, dz: 0.0, built: true, short: 0.0, west: 60.0, apart: 45.0, far: 16.0, link: 16.0, more: Vec::new(), q: Q, back: false, c: "c", again: None };
        f(&mut m);
        let east = 16.0 + m.dz;
        let turn = m.apart.to_radians();
        let w = [-84.85 * turn.cos(), -84.85 * turn.sin()];
        let mut segs = vec![
            seg("a", &[[-400.0, 0.0], [-m.west, 0.0]], &[("n1", 1)], None),
            seg("b", &[[-m.west, 0.0], [0.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0 - m.short / m.west))),
            seg("w", &[w, [0.0, 0.0]], &[("n2", 1)], Some((1.0 - 21.5 / 84.85, 1.0 - m.short / 84.85))),
            seg("c", &[[0.0, 0.0], [96.0, 28.0]], &[("n2", 0)], Some((m.short / 100.0, 0.08))),
            seg("d", &[[0.0, 0.0], [60.0, -80.0]], &[("n2", 0)], Some((m.short / 100.0, 0.055))),
        ];
        segs[3].fid = m.c.into();
        segs[3].bridge.extend(m.again);
        segs.append(&mut m.more);
        let mut ls = vec![DeckLine { feat: "b".into(), p: vec![[-m.west, 0.0, 16.0], [0.0, 0.0, 16.0]] },
                          DeckLine { feat: "w".into(), p: vec![[w[0], w[1], 16.0], [0.0, 0.0, 16.0]] },
                          DeckLine { feat: "c".into(), p: vec![[0.0, 0.0, east], [9.6, 2.8, east]] },
                          DeckLine { feat: "d".into(), p: vec![[0.0, 0.0, east], [6.0, -8.0, east]] },
                          DeckLine { feat: "t".into(), p: if m.link < 16.0 { vec![[0.0, 0.0, 16.0], [-5.0, 20.0, 16.0]] } else { vec![[0.0, 0.0, 16.0], [0.0, 9.0, 16.0]] } }];
        if m.again.is_some() || m.c != "c" { ls.push(DeckLine { feat: "c".into(), p: vec![[48.0, 14.0, 16.0], [57.6, 16.8, 16.0]] }); }
        if !m.built { ls.retain(|l| l.feat != "c"); }
        if m.back { segs.reverse(); ls.reverse(); }
        let (at, past, far, x, link) = (m.at, m.past, m.far, 1.0 - m.west, m.link);
        let gr = move |q: &[P2]| -> Vec<f64> { q.iter().map(|&p| if norm(p) < 2.6 { at } else if p[0] < x { far } else if norm(sub(p, [-5.0, 20.0])) < 6.0 { link } else { past }).collect() };
        let o = build(&Place { segs, ..Default::default() }, m.q, &gr, &ls, Opts::default());
        o.t.iter().zip(&o.kind).zip(&o.feat).filter(|((_, &k), &f)| k < K_STRIP && f >= 0)
            .flat_map(|((t, _), &f)| t.map(|i| (o.feats[f as usize].clone(), o.v[i as usize]))).collect()
    }

    /// (lowest, highest, how many) of a bridge's points round the node
    fn round(v: &[(String, [f64; 3])], f: &str) -> (f64, f64, usize) {
        v.iter().filter(|(g, p)| g == f && norm([p[0], p[1]]) < 4.8).fold((f64::INFINITY, f64::NEG_INFINITY, 0), |a, (_, p)| (a.0.min(p[2]), a.1.max(p[2]), a.2 + 1))
    }

    /// Where bridges alone meet and go on as short ones, over ground that lies lower there, they all stay up: no step
    /// between them, with heights a few cm apart too, whatever the ground, either side of every limit a deck's end has.
    #[test]
    fn a_deck_that_goes_on_past_a_junction_has_no_step() {
        for dz in [0.0f64, 0.06, -0.06] {
            for at in [13.0, 14.47, 14.49, 14.52, 14.57, 14.97, 15.03, 15.07, 15.5, 15.9] {
                for short in [0.0, 0.04] {
                    let v = meet(&|m| { m.at = at; m.dz = dz; m.short = short; });
                    for f in ["b", "w"] {
                        let (lo, hi, n) = round(&v, f);
                        assert!(n > 0 && lo > 15.99 && hi < 16.01, "dz {dz} at {at} short {short} {f}: {lo} to {hi}, {n}");
                    }
                }
            }
        }
        // (ground over them all: all come up to it, as at any end)
        let v = meet(&|m| { m.at = 16.5; m.past = 16.1; });
        assert!(absf(round(&v, "b").1 - 16.5) < 0.05, "{:?}", round(&v, "b"));
        // (the first one is drawn up to the node, where the next one begins)
        let to = meet(&|_| ()).iter().filter(|(f, _)| f == "b").map(|(_, p)| p[0]).fold(f64::NEG_INFINITY, f64::max);
        assert!(to > -0.05, "{to}");
        // (whatever the order)
        let sum = |v: Vec<(String, [f64; 3])>| { let mut k: Vec<String> = v.iter().map(|(f, p)| format!("{f} {:.3} {:.3} {:.3}", p[0], p[1], p[2])).collect(); k.sort(); k };
        assert_eq!(sum(meet(&|m| m.dz = 0.06)), sum(meet(&|m| { m.dz = 0.06; m.back = true; })));
    }

    /// Not where anything else joins, or one of them has no room to come down: all come down at the node, as at any end.
    #[test]
    fn decks_come_down_at_a_junction_a_ground_road_joins_too() {
        let t = |p: &[P2], n: &[(&str, usize)], span: Option<(f64, f64)>, f: &str| seg(f, p, n, span);
        // (w, the lowest over the ground past its end: up at the node, or brought down there, or given over to the ground before it)
        let stays = |v: &[(String, [f64; 3])]| { let (lo, _, n) = round(v, "w"); n > 0 && lo > 15.95 };
        assert!(stays(&meet(&|_| ())));
        assert!(stays(&meet(&|m| m.c = "c~lanes0-960")));
        let cases: Vec<(&str, Vec<(String, [f64; 3])>)> = vec![
            ("a street on the ground", meet(&|m| m.more = vec![t(&[[0.0, 0.0], [0.0, 100.0]], &[("n2", 0)], None, "t")])),
            ("one that is a bridge for 2 m", meet(&|m| { m.past = 15.6; m.more = vec![t(&[[0.0, 0.0], [0.0, 100.0]], &[("n2", 0)], Some((0.0, 0.02)), "t")]; })),
            ("streets over a short link", meet(&|m| m.more = vec![
                t(&[[0.0, 0.0], [0.0, 7.0]], &[("n2", 0), ("m", 1)], None, "t"),
                t(&[[0.0, 7.0], [-60.0, 90.0]], &[("m", 0)], None, "t1"), t(&[[0.0, 7.0], [60.0, 90.0]], &[("m", 0)], None, "t2")])),
            ("streets over a link that is a bridge", meet(&|m| m.more = vec![
                t(&[[0.0, 0.0], [0.0, 7.0]], &[("n2", 0), ("m", 1)], Some((0.0, 1.0)), "t"),
                t(&[[0.0, 7.0], [-60.0, 90.0]], &[("m", 0)], None, "t1"), t(&[[0.0, 7.0], [60.0, 90.0]], &[("m", 0)], None, "t2")])),
            ("the next ones end over low ground", meet(&|m| m.past = 15.5)),
            ("the map ends them 0.3 m short of the node", meet(&|m| m.short = 0.3)),
            ("a link of 20 m to streets on the ground", meet(&|m| { m.link = 15.0; m.more = vec![
                t(&[[0.0, 0.0], [-5.0, 20.0]], &[("n2", 0), ("m", 1)], Some((0.0, 1.0)), "t"),
                t(&[[-5.0, 20.0], [-80.0, 90.0]], &[("m", 0)], None, "t1"), t(&[[-5.0, 20.0], [60.0, 90.0]], &[("m", 0)], None, "t2")]; })),
            ("decks 0.2 m apart", meet(&|m| m.dz = 0.2)),
            ("a corner between the long ones", meet(&|m| m.apart = 90.0)),
            ("the next road has another bridge farther on", meet(&|m| m.again = Some((0.5, 0.6)))),
            ("another lane section of the next road has one", meet(&|m| { m.c = "c~lanes0-960"; m.more = vec![
                t(&[[96.0, 28.0], [192.0, 56.0]], &[], Some((0.5, 0.6)), "c~lanes960-1920")]; })),
            ("the next one not built", meet(&|m| m.built = false)),
        ];
        for (what, v) in &cases { assert!(!stays(v), "{what}: {:?}", round(v, "w")); }
    }

    /// A bridge cut at 40 m, as the map reader cuts many, is as long in every tile, whatever its frame makes of the last digit.
    #[test]
    fn a_bridge_just_as_long_as_they_are_cut_is_one_case() {
        let low = |by: f64| round(&meet(&|m| { m.west = 40.0 + by; m.far = 14.5; }), "w").0.min(99.0);
        assert!(absf(low(-1e-7) - low(1e-7)) < 0.001, "{} {}", low(-1e-7), low(1e-7));
    }

    /// The same at a tile's border at the node and beside it, from both sides of it.
    #[test]
    fn decks_that_go_on_are_the_same_from_both_sides_of_a_tiles_border() {
        // (the far end of a bridge 50 m long out of the eastern tile's reach, the ground there level with it or not)
        for (west, far) in [(60.0, 16.0), (50.0, 14.0), (50.0, 16.0), (38.0, 14.5)] { for x in [-30.0, -6.0, -4.0, 0.0, 1.0, 6.0] {
            for past in [16.0, 15.9, 15.5] {
                let side = |q: [P2; 4]| meet(&|m| { m.q = q; m.dz = 0.06; m.past = past; m.west = west; m.far = far; }).iter().filter(|(_, p)| absf(p[0] - x) < 0.02 && absf(p[1]) < 4.0)
                    .fold((f64::INFINITY, f64::NEG_INFINITY), |a, (_, p)| (a.0.min(p[2]), a.1.max(p[2])));
                let a = side([[-200.0, -200.0], [x, -200.0], [x, 200.0], [-200.0, 200.0]]);
                let b = side([[x, -200.0], [200.0, -200.0], [200.0, 200.0], [x, 200.0]]);
                assert!(a == b || absf(a.0 - b.0) < 0.001 && absf(a.1 - b.1) < 0.001, "{west} m, far {far}, border {x} past {past}: {a:?} {b:?}");
            }
        } }
    }

    /// (627) A skewed end (the hand-over's decision at x = -40, its end line at 60 degrees): the deck's end edge runs
    /// along it, the top's corners at -40 -/+ (half width) * cot 60 deg; the square end stays square; the input file
    /// (RSDECK02) builds it again.
    #[test]
    fn a_skewed_end_row_follows_its_end_line() {
        let sk = [[-40.0, 0.0, 0.5, 0.8660254037844386]];
        let o = build_skewed(&place(false), Q, &g, &lines(), Opts::default(), &sk);
        assert!(o.json.contains("\"skews\":1"), "{}", o.json);
        let tops: Vec<[f64; 3]> = o.t.iter().zip(o.kind.iter()).filter(|(_, &k)| k < K_STRIP)
            .flat_map(|(t, _)| t.iter().map(|&i| o.v[i as usize])).collect();
        let xmin_at = |y: f64| tops.iter().filter(|p| absf(p[1] - y) < 0.01).map(|p| p[0]).fold(f64::INFINITY, f64::min);
        let (yl, yr) = (tops.iter().map(|p| p[1]).fold(f64::NEG_INFINITY, f64::max), tops.iter().map(|p| p[1]).fold(f64::INFINITY, f64::min));
        let k = 0.5 / 0.8660254037844386;
        assert!(absf(xmin_at(yl) - (-40.0 + yl * k)) < 0.02, "{} {}", xmin_at(yl), -40.0 + yl * k);
        assert!(absf(xmin_at(yr) - (-40.0 + yr * k)) < 0.02, "{} {}", xmin_at(yr), -40.0 + yr * k);
        let xmax_at = |y: f64| tops.iter().filter(|p| absf(p[1] - y) < 0.01).map(|p| p[0]).fold(f64::NEG_INFINITY, f64::max);
        assert!(absf(xmax_at(yl) - xmax_at(yr)) < 0.02);
        let file = encode_input_skewed(&place(false), Q, (4000.0, 2000.0), &[], &lines(), false, &sk);
        assert_eq!(&file[..8], b"RSDECK02");
    }

    /// A one-lane ramp's deck (b, 8.3 m) 4 m over a two-lane road beside it, their lines 9 m apart: its shoulder on that
    /// side is drawn in up to both its ends, its lane and its other edge stay; 8 m over it, or with that road 20 m off, nothing moves.
    #[test]
    fn a_ramps_shoulder_gives_way_over_the_road_beside_it() {
        let run = |dy: f64, up: f64| {
            let mut segs = place(false).segs;
            segs.truncate(3);
            for s in &mut segs { s.pave = 8.3; s.drive = 4.8; s.lanes = 1; s.dir = 1; s.cls_s = "motorway".into(); s.cls = 1; }
            let mut y = seg("y", &[[-400.0, dy], [400.0, dy]], &[], None);
            y.pave = 13.0; y.drive = 7.2; y.dir = 1; y.cls_s = "motorway".into(); y.cls = 1;
            segs.push(y);
            let ls = vec![DeckLine { feat: "b".into(), p: vec![[-40.0, 0.0, 10.0 + up], [40.0, 0.0, 10.0 + up]] }];
            let o = build(&Place { segs, ..Default::default() }, Q, &g, &ls, Opts::default());
            let top: Vec<[f64; 3]> = o.t.iter().zip(o.kind.iter()).filter(|(_, &k)| k <= K_STRIP)
                .flat_map(|(t, _)| t.iter().map(|&i| o.v[i as usize])).collect();
            let at = |x: f64| top.iter().filter(|p| absf(p[0] - x) < 1.0)
                .fold((f64::INFINITY, f64::NEG_INFINITY), |m, p| (m.0.min(p[1]), m.1.max(p[1])));
            (at(0.0), at(-39.5))
        };
        let (far, far_end) = run(20.0, 4.0);
        let (cut, cut_end) = run(9.0, 4.0);
        assert!(far.1 - cut.1 > 0.5, "{far:?} {cut:?}");
        assert!(cut.1 > 1.5 && absf(cut.0 - far.0) < 0.05, "{far:?} {cut:?}");
        assert!(far_end.1 - cut_end.1 > 0.5 && cut_end.1 > 1.5 && absf(cut_end.0 - far_end.0) < 0.05, "{far_end:?} {cut_end:?}");
        assert!(absf(run(9.0, 8.0).0.1 - far.1) < 0.05);
    }

    /// (#1785) The drawn in shoulder stays so where the bridge goes on wider past it: the wider part's edge tapers off
    /// only as far as the road beside leaves room.
    #[test]
    fn a_wider_bridge_does_not_taper_over_the_road_beside_it() {
        let edge = |wide: f64| {
            let mut segs = vec![
                seg("a", &[[-400.0, 0.0], [-100.0, 0.0]], &[("n1", 1)], None),
                seg("b", &[[-100.0, 0.0], [0.0, 0.0]], &[("n1", 0), ("n2", 1)], Some((0.0, 1.0))),
                seg("c", &[[0.0, 0.0], [100.0, 0.0]], &[("n2", 0), ("n3", 1)], Some((0.0, 1.0))),
                seg("d", &[[100.0, 0.0], [400.0, 0.0]], &[("n3", 0)], None),
            ];
            for s in &mut segs { s.pave = 8.3; s.drive = 4.8; s.lanes = 1; s.dir = 1; s.cls_s = "motorway".into(); s.cls = 1; }
            segs[2].pave = wide;
            let mut y = seg("y", &[[-400.0, 9.0], [-4.0, 9.0]], &[], None);
            y.pave = 13.0; y.drive = 7.2; y.dir = 1; y.cls_s = "motorway".into(); y.cls = 1;
            segs.push(y);
            let ln = |f: &str, x0: f64, x1: f64| DeckLine { feat: f.into(), p: vec![[x0, 0.0, 14.0], [x1, 0.0, 14.0]] };
            let o = build(&Place { segs, ..Default::default() }, Q, &g, &[ln("b", -100.0, 0.0), ln("c", 0.0, 100.0)], Opts::default());
            assert!(o.fallback.is_empty(), "{:?}", o.fallback);
            let out = |x: f64| o.runs.iter().flat_map(|r| r.p.windows(2)).filter(|w| (w[0][0] - x) * (w[1][0] - x) <= 0.0 && w[0][0] != w[1][0])
                .map(|w| w[0][1] + (w[1][1] - w[0][1]) * (x - w[0][0]) / (w[1][0] - w[0][0])).fold(f64::NEG_INFINITY, f64::max);
            (out(-20.0), out(50.0))
        };
        let ((narrow, _), (tapered, wide)) = (edge(8.3), edge(15.0));
        assert!(wide > 7.0 && narrow < 4.0, "{narrow} {wide}");
        assert!(tapered < narrow + 0.1, "{narrow} {tapered}");
    }

    #[test]
    fn a_ground_end_meets_the_ground_just_past_it() {
        let ls = vec![DeckLine { feat: "b".into(), p: vec![[-40.0, 0.0, 10.3], [0.0, 0.0, 16.0], [40.0, 0.0, 10.3]] }];
        let o = build(&place(false), Q, &g, &ls, Opts::default());
        assert!(o.json.contains("\"blends\":2"), "{}", o.json);
        let tops: Vec<[f64; 3]> = o.t.iter().zip(o.kind.iter()).filter(|(_, &k)| k < K_STRIP)
            .flat_map(|(t, _)| t.iter().map(|&i| o.v[i as usize])).collect();
        let near = |x: f64| tops.iter().filter(|p| absf(p[0] - x) < 0.05 && absf(p[1]) < 0.5).map(|p| p[2]).collect::<Vec<_>>();
        for (x, want) in [(-40.0, 10.0 + 0.001 * -40.5), (40.0, 10.0 + 0.001 * 40.5)] {
            let zs = near(x);
            assert!(!zs.is_empty());
            for z in zs { assert!(absf(z - want) < 0.01, "{x}: {z} vs {want}"); }
        }
        for z in near(0.0) { assert!(absf(z - 16.0) < 0.01, "{z}"); }
    }

    #[test]
    fn the_input_file_builds_the_same_decks() {
        let p = place(false);
        let asked = std::cell::RefCell::new(Vec::new());
        let gr = |pts: &[P2]| { let v = g(pts); asked.borrow_mut().extend_from_slice(&v); v };
        let a = build(&p, Q, &gr, &lines(), Opts::default());
        let file = encode_input(&p, Q, (4000.0, 2000.0), &asked.borrow(), &lines(), false);
        let (bytes, b) = run_input(&file).unwrap();
        assert_eq!(output_bytes(&a), bytes);
        assert_eq!(a.t.len(), b.t.len());
    }

    #[test]
    fn twin_decks_share_a_filled_median_and_no_parapet_between_them() {
        let mut segs = Vec::new();
        for (f, y, dir) in [("p", 4.2, 1i64), ("q", -4.2, 1i64)] {
            let xs: [f64; 2] = if f == "p" { [-400.0, 400.0] } else { [400.0, -400.0] };
            let mut sg = seg(f, &[[xs[0], y], [xs[1], y]], &[], Some((0.45, 0.55)));
            sg.dir = dir;
            segs.push(sg);
        }
        let pl = Place { segs, ..Default::default() };
        let ls = vec![DeckLine { feat: "p".into(), p: vec![[-40.0, 4.2, 12.0], [40.0, 4.2, 12.0]] },
                      DeckLine { feat: "q".into(), p: vec![[40.0, -4.2, 12.0], [-40.0, -4.2, 12.0]] }];
        let o = build(&pl, Q, &g, &ls, Opts::default());
        assert!(o.fallback.is_empty(), "{:?}", o.fallback);
        assert!(o.json.contains("twin_m"), "{}", o.json);
        // two runs: the decks' outer edges; none in the median
        assert_eq!(o.runs.len(), 2, "{}", o.json);
        for r in &o.runs { assert!(r.p.iter().all(|q| absf(q[1]) > 5.0), "{:?}", &r.p[..2]); }
    }

    /// (#1457) Two decks side by side, one 1.1 m lower: the median between them stays filled and the higher one keeps its
    /// parapet along it (a car drove off Pittsburgh's upper deck onto the lower one); 0.2 m lower: none, as before.
    #[test]
    fn the_higher_of_two_decks_keeps_its_parapet() {
        let inner = |low: f64| {
            let mut segs = Vec::new();
            for (f, y) in [("p", 4.2), ("q", -4.2)] {
                let xs: [f64; 2] = if f == "p" { [-400.0, 400.0] } else { [400.0, -400.0] };
                let mut sg = seg(f, &[[xs[0], y], [xs[1], y]], &[], Some((0.45, 0.55)));
                sg.dir = 1;
                segs.push(sg);
            }
            let pl = Place { segs, ..Default::default() };
            let zq = 12.0 - low;
            let ls = vec![DeckLine { feat: "p".into(), p: vec![[-40.0, 4.2, 12.0], [40.0, 4.2, 12.0]] },
                          DeckLine { feat: "q".into(), p: vec![[40.0, -4.2, zq], [-40.0, -4.2, zq]] }];
            let o = build(&pl, Q, &g, &ls, Opts::default());
            assert!(o.fallback.is_empty(), "{:?}", o.fallback);
            o.runs.iter().filter(|r| r.p.iter().any(|q| absf(q[0]) < 20.0 && absf(q[1]) < 3.0))
                .map(|r| r.p.iter().filter(|q| absf(q[0]) < 20.0).map(|q| q[2]).fold(f64::INFINITY, f64::min)).collect::<Vec<f64>>()
        };
        assert!(inner(0.2).is_empty(), "{:?}", inner(0.2));
        let one = inner(1.1);
        assert_eq!(one.len(), 1, "{one:?}");
        assert!(one[0] > 11.9, "{one:?}");
    }

    /// (M5) twins whose own faces are more than TWIN_M apart but whose mapped carriageways (14 m each, lines 12 m apart)
    /// meet: one filled median, no parapet in either's mapped lanes; mapped 7 m wide, the same lines keep their gap
    #[test]
    fn twins_apart_until_widened_to_the_maps_width() {
        let build_pair = |pave: f64| {
            let mut segs = Vec::new();
            for (f, y) in [("p", 6.0), ("q", -6.0)] {
                let xs: [f64; 2] = if f == "p" { [-400.0, 400.0] } else { [400.0, -400.0] };
                let mut sg = seg(f, &[[xs[0], y], [xs[1], y]], &[], Some((0.45, 0.55)));
                sg.dir = 1;
                sg.pave = pave;
                sg.drive = 7.0;
                segs.push(sg);
            }
            let pl = Place { segs, ..Default::default() };
            let ls = vec![DeckLine { feat: "p".into(), p: vec![[-40.0, 6.0, 12.0], [40.0, 6.0, 12.0]] },
                          DeckLine { feat: "q".into(), p: vec![[40.0, -6.0, 12.0], [-40.0, -6.0, 12.0]] }];
            build(&pl, Q, &g, &ls, Opts::default())
        };
        let wide = build_pair(14.0);
        assert!(wide.fallback.is_empty(), "{:?}", wide.fallback);
        assert!(wide.runs.iter().all(|r| r.p.iter().all(|q| absf(q[1]) > 12.0)), "{}", wide.json);
        let narrow = build_pair(7.0);
        assert!(narrow.runs.iter().any(|r| r.p.iter().all(|q| absf(q[1]) < 3.0)), "{}", narrow.json);
    }

    /// A bridge of four lanes parting into two, as at the Fort Pitt Bridge: the gap between them is filled whole up to the
    /// road's end across it, at one height and with one deck a ledge over the other (which keeps its parapet, from
    /// the road's end on); past the fill, where both decks have their parapets, one closes the gap between them.
    #[test]
    fn the_gap_where_two_decks_part_has_no_hole() {
        for low in [0.0, 0.9] {
            let p = [[0.0, 0.0], [40.0, 3.0], [100.0, 14.0], [160.0, 30.0], [400.0, 100.0]];
            let q = [[0.0, 0.0], [40.0, -3.0], [100.0, -12.0], [160.0, -26.0], [400.0, -90.0]];
            let mut segs = vec![seg("a", &[[-400.0, 0.0], [0.0, 0.0]], &[("m", 1)], Some((0.0, 1.0))), seg("p", &p, &[("m", 0)], Some((0.0, 1.0))),
                                seg("q", &q, &[("m", 0)], Some((0.0, 1.0)))];
            for (s, lanes) in segs.iter_mut().zip([4i64, 2, 1]) {
                s.cls_s = "motorway".into(); s.cls = 1; s.dir = 1; s.lanes = lanes; s.kmh = 80.0;
                s.pave = 4.0 * lanes as f64 + 6.0; s.drive = 4.0 * lanes as f64;
            }
            // (the lower deck goes down over the 60 m before the gap opens)
            let l = |f: &str, p: &[[f64; 2]], d: f64| DeckLine { feat: f.into(), p: p.iter().map(|q| [q[0], q[1], 20.0 - d * clampf(q[0] / 40.0, 0.0, 1.0)]).collect() };
            let ls = [l("a", &[[-400.0, 0.0], [0.0, 0.0]], 0.0), l("p", &p, 0.0), l("q", &q, low)];
            let o = build(&Place { segs, ..Default::default() }, Q, &|p: &[P2]| vec![0.0; p.len()], &ls, Opts::default());
            assert!(o.fallback.is_empty(), "{:?}", o.fallback);
            // the faces on a grid of 0.1 m, and what of the rest no way leads out of
            let (x0, y0, w, h) = (-20.0, -40.0, 1200usize, 800usize);
            let mut full = vec![false; w * h];
            for t in &o.t {
                let v = t.map(|i| o.v[i as usize]);
                let ix = |f: fn(f64, f64) -> f64, a: usize, o: f64, n: usize| clampf((f(f(v[0][a], v[1][a]), v[2][a]) - o) * 10.0, 0.0, n as f64 - 1.0) as usize;
                let e = |a: [f64; 3], b: [f64; 3], q: P2| (b[0] - a[0]) * (q[1] - a[1]) - (b[1] - a[1]) * (q[0] - a[0]);
                for j in ix(f64::min, 1, y0, h)..=ix(f64::max, 1, y0, h) { for i in ix(f64::min, 0, x0, w)..=ix(f64::max, 0, x0, w) {
                    let c = [x0 + i as f64 * 0.1, y0 + j as f64 * 0.1];
                    if e(v[0], v[1], c) >= -1e-9 && e(v[1], v[2], c) >= -1e-9 && e(v[2], v[0], c) >= -1e-9 { full[j * w + i] = true; }
                } }
            }
            let mut todo: Vec<usize> = (0..w * h).filter(|&k| !full[k] && (k < w || k >= w * (h - 1) || k % w == 0 || k % w == w - 1)).collect();
            for &k in &todo { full[k] = true; }
            while let Some(k) = todo.pop() {
                for n in [k.wrapping_sub(1), k + 1, k.wrapping_sub(w), k + w] { if n < w * h && !full[n] { full[n] = true; todo.push(n); } }
            }
            let holes: Vec<P2> = (0..w * h).filter(|&k| !full[k]).map(|k| [x0 + (k % w) as f64 * 0.1, y0 + (k / w) as f64 * 0.1]).collect();
            // (three cells of the partition's own, a sliver 2 cm wide)
            assert!(holes.len() <= 5, "{low}: {} at {:?}", holes.len(), &holes);
            // (level decks: one filling; 0.9 m apart it would be a bank: the halves, their step and a floor under it)
            let made = if low == 0.0 { "\"pockets\":1,\"slits\":1,\"floors\":0" } else { "\"pockets\":0,\"slits\":1,\"floors\":1" };
            assert!(o.json.contains(made), "{}", o.json);
            assert!(o.t.iter().all(|t| t.iter().all(|&i| (i as usize) < o.v.len())));
            // the outer edges have their parapets still
            for (f, y) in [("left", 1.0), ("right", -1.0)] {
                assert!(o.runs.iter().any(|r| r.p.iter().any(|q| absf(q[0] + 100.0) < 8.0 && q[1] * y > 7.0) && r.p.iter().any(|q| absf(q[0] - 100.0) < 8.0 && q[1] * y > 15.0)), "{f}");
            }
            // between them a parapet starts past the fill only: at one height the two decks' own, closed across the gap
            let inner: Vec<&Run> = o.runs.iter().filter(|r| r.p.iter().any(|q| q[0] > 0.0 && q[0] < 120.0 && absf(q[1] - 0.01 * q[0]) < 6.0)).collect();
            let from = inner.iter().flat_map(|r| &r.p).map(|q| q[0]).fold(f64::INFINITY, f64::min);
            if low == 0.0 {
                assert!(from > 60.0 && inner.len() == 3, "{from} {}", inner.len());
                let shut = inner.iter().find(|r| r.p.len() == 2).unwrap();
                for e in &shut.p { assert!(inner.iter().any(|r| r.p.len() > 2 && (r.p[0] == *e || r.p[r.p.len() - 1] == *e))); }
            } else { assert!(from > 50.0 && from < 60.0 && inner.len() == 2, "{from} {}", inner.len()); }
        }
    }

    #[test]
    fn a_deck_with_no_heights_is_a_fallback() {
        let o = build(&place(false), Q, &g, &[], Opts::default());
        assert_eq!(o.fallback, vec!["b".to_string()]);
        assert!(o.t.is_empty());
    }

    #[test]
    fn the_same_decks_whatever_the_input_order() {
        let a = build(&place(false), Q, &g, &lines(), Opts::default());
        let b = build(&place(true), Q, &g, &lines(), Opts::default());
        assert_eq!(a.v.len(), b.v.len());
        assert_eq!(a.t, b.t);
        for (p, q) in a.v.iter().zip(b.v.iter()) { assert_eq!(p.map(f64::to_bits), q.map(f64::to_bits)); }
        assert_eq!(a.mt.len(), b.mt.len());
    }
}
