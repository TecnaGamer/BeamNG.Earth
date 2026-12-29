//! The track a train can run on (BNE_RAIL_COLLIDE, "Solid railway rails").
//!
//! The mapped lines are corners joined at points: a wheelset needs one smooth line. Every part's rails follow the running
//! mean of its line, carried on through the part joined to its end, so corners, joints and the toe of a turnout become
//! curves and both parts agree at the joint. The heights are carried over the joints the same way: level with the roads
//! they cross, and a turnout's branch level with the through track while the two overlap.
//!
//! A rail is one solid box, whole wherever no other track runs through it. Where a track's rail stands inside another
//! track's gauge only one of the two can be solid: those stretches are pieces of their own ("bne_rail_sw<k>") which the
//! mod makes solid for the route that is set (railparts.lua). The panel between the rails of a road crossing
//! ("bne_rail_x") is solid for cars and not for a train.
use super::*;
use std::collections::{BTreeMap, BTreeSet};

/// m: half the stretch a rail's line is the mean of. A corner of t radians becomes an arc of 2 W / t, W t / 4 off it.
const W: f64 = 8.;
const WZ: f64 = 2.;
/// ... and what a crossing's height is held for past the road, which that mean then keeps to its edges
const HOLD: f64 = 2.5;
/// the lowest a track lies past a crossing, over its own height (its flanges just over the ground), and how fast it gets there
const LOW: f64 = LIFT + 0.03 - HEAD;
const EASE: f64 = 0.04;
/// m between the stations of a rail's line
const DS: f64 = 0.5;
/// the steepest a crossover is, over 4 m
const STEEP: f64 = 0.1;
/// m from a part's end to the track it joins; and in height (parts of different levels are not joined)
const JOIN: f64 = 0.5;
const JOIN_DZ: f64 = 1.5;
/// ... of two bridges that share a point: one structure, whatever ground the later one's end was laid over
const DECK_DZ: f64 = 4.;
/// two ends are one line when it turns less than this there (35 degrees)
const COS_ON: f64 = 0.819_152_044_288_991_8;
/// m: the rail's top over the bed and over the ballast; the collider's reach outward and under the ballast's top
const HEAD: f64 = 0.58;
const TOP: f64 = 0.28;
const BOX_W: f64 = 0.30;
const BOX_DOWN: f64 = 0.10;
/// The widest gauge a collider has: a wheelset built for the standard gauge falls between wider rails.
const GAUGE: f64 = 1.435;
/// m: the rail's top over the road at a crossing. A wheel's flange hangs under the rail's top, and the ground there is
/// the road, which nothing can open; so the rails stand over it and the road's panels lead up to them.
const LIFT: f64 = 0.21;
/// ... and where the track runs along a street (no crossing to ramp up to)
const LIFT_STREET: f64 = 0.03;
const STREET_SIN: f64 = 0.35;
const CROSS_MAX: f64 = 45.;
/// m of track past a street on which its rails are still too low over the ground for a flange (they rise by RAMP)
const STREET_CLEAR: f64 = 12.;
/// points of a track along a street (2 m apart) that lie on one straight line
const STREET_N: usize = 6;
/// the track's ramp to a crossing, and the longest it may be before it gets steeper
const RAMP: f64 = 1. / 60.;
const RAMP_M: f64 = 32.;
/// m between two axes under which a branch keeps the through track's height, and the length it then takes to its own
const LEVEL_M: f64 = 3.3;
const LEVEL_FADE: f64 = 40.;
/// ... and that under which their rails' boxes touch; how far along a track its height is looked up
const TOUCH_M: f64 = 2.1;
/// m along a track its height and the tracks that set it are looked up; the least a correction takes to go
const LONG_M: f64 = 110.;
const FADE_MIN: f64 = 10.;
/// m: rails of tracks closer in height than this meet; a rail this far into a gauge is still outside it
const SAME_DZ: f64 = 0.6;
const EPS: f64 = 0.005;
/// m from a deck's axis to its walls' middle (sections.rs), and from there to another track's axis its trains need free
const WALL_OUT: f64 = 2.25;
const WALL_FREE: f64 = 1.8;
/// m between two places where the same tracks meet, and of a route told to the mod either way of one
const ZONE_GAP: f64 = 12.;
const ROUTE_M: f64 = 160.;
/// pieces a tile has at most: the mod's list (railparts.lua PIECES, railways.GATE_PARTS_MAX)
const PIECES: usize = 160;
/// the crossing's panels: the road's way up to the rails per m of height, its least length, the flat part at the rails
const UP_PER_M: f64 = 40.;
const UP_MIN: f64 = 4.;
const SHOULDER: f64 = 0.5;
const PANEL_LEAD: f64 = 1.5;
const PANEL_GAP: f64 = 0.06;
const END_M: f64 = 1.5;
/// ... and past the road's edges (a kerb's own line, a footway's slab begin a little beside them)
const WIDER: f64 = 0.75;
/// m from a track its slope and its shoulder reach at most
const SLOPE_M: f64 = 12.;

type V = [f64; 3];
fn mix(a: f64, b: f64, t: f64) -> f64 {
    a + (b - a) * t
}
fn smooth(t: f64) -> f64 {
    let t = t.clamp(0., 1.);
    t * t * (3. - 2. * t)
}
fn xy(v: V) -> Point {
    Point(v[0], v[1])
}
/// The nearest place of the line p to q: (distance, signed offset to the left, arc, is it inside the line's length).
fn foot(p: &[Point], s: &[f64], q: Point, range: std::ops::Range<usize>) -> Option<(f64, f64, f64, bool)> {
    let mut best: Option<(f64, f64, f64, bool)> = None;
    let last = p.len() - 2;
    for i in range {
        let d = p[i + 1] - p[i];
        let l2 = d.dot(d);
        if l2 < 1e-12 {
            continue;
        }
        let raw = (q - p[i]).dot(d) / l2;
        let t = raw.clamp(0., 1.);
        let off = q - (p[i] + d * t);
        let dist = off.norm();
        if best.is_none_or(|b| dist < b.0) {
            let inside = (raw >= 0. || i > 0) && (raw <= 1. || i < last);
            let side = off.dot(d.left()) / l2.sqrt();
            best = Some((dist, side, s[i] + (s[i + 1] - s[i]) * t, inside));
        }
    }
    best
}
fn interp(x: f64, xs: &[f64], ys: &[f64]) -> f64 {
    let k = xs.partition_point(|v| *v <= x);
    if k == 0 {
        return ys[0];
    }
    if k == xs.len() {
        return ys[k - 1];
    }
    let w = xs[k] - xs[k - 1];
    mix(ys[k - 1], ys[k], if w > 0. { (x - xs[k - 1]) / w } else { 0. })
}

/// A place on a part with a way to go: part, arc, +1 / -1 along it.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Way {
    n: usize,
    a: f64,
    dir: f64,
}
/// A stretch of a walk: from `way`, `len` long, `at` m from the walk's start.
struct Leg {
    way: Way,
    at: f64,
    len: f64,
}
/// A level crossing on a part: arcs, bed heights there.
#[derive(Clone, Copy, Debug)]
struct Cross {
    a: f64,
    za: f64,
    b: f64,
    zb: f64,
    /// the road's direction there; None: the track runs along the street
    road: Option<Point>,
    /// its rails are almost at the ground there: no space for flanges
    low: bool,
}
struct Part {
    p: Vec<Point>,
    s: Vec<f64>,
    z: Vec<f64>,
    gauge: f64,
    rank: (i64, String),
    next: [Option<Way>; 2],
    rival: [Option<Way>; 2],
    cross: Vec<Cross>,
    deck: bool,
}
impl Part {
    /// m of height between its end and another track d m from it that are still a joint
    fn level(&self, o: &Part, d: f64) -> f64 {
        if self.deck && o.deck && d < 0.05 { DECK_DZ } else { JOIN_DZ }
    }
    fn len(&self) -> f64 {
        self.s[self.s.len() - 1]
    }
    fn at(&self, a: f64) -> V {
        let k = self.s.partition_point(|v| *v <= a).clamp(1, self.s.len() - 1);
        let w = self.s[k] - self.s[k - 1];
        let t = if w > 0. { ((a - self.s[k - 1]) / w).clamp(0., 1.) } else { 0. };
        at(
            self.p[k - 1] + (self.p[k] - self.p[k - 1]) * t,
            mix(self.z[k - 1], self.z[k], t),
        )
    }
    /// The way out at end e (0: the start), and its unit direction.
    fn out(&self, e: usize) -> Point {
        let n = self.p.len();
        let (a, b) = if e == 0 { (self.at(4f64.min(self.len())), self.p[0]) } else { (self.at((self.len() - 4.).max(0.)), self.p[n - 1]) };
        let d = b - xy(a);
        d / d.norm().max(1e-9)
    }
    fn dir(&self, a: f64, sign: f64) -> Point {
        let (b, c) = ((a + 4. * sign).clamp(0., self.len()), a.clamp(0., self.len()));
        let d = xy(self.at(b)) - xy(self.at(c));
        d / d.norm().max(1e-9)
    }
}
type Parts = Vec<Option<Part>>;

/// Where each end goes on: the straightest of the parts that end there and the lines it ends on. An end whose way on
/// belongs to another part (a branch joining a line, or the line's own two ends) has that part as its rival.
fn link(parts: &mut Parts) {
    let mut found: Vec<(usize, usize, Option<(Way, bool)>)> = vec![];
    for n in 0..parts.len() {
        let Some(part) = &parts[n] else { continue };
        for e in 0..2 {
            let (q, z) = if e == 0 { (part.p[0], part.z[0]) } else { (part.p[part.p.len() - 1], part.z[part.z.len() - 1]) };
            let out = part.out(e);
            let mut offers: Vec<(f64, f64, &(i64, String), Way, bool)> = vec![];
            let mut offer = |d: f64, cos: f64, rank, way, inner| {
                if cos >= COS_ON {
                    offers.push((d, cos, rank, way, inner));
                }
            };
            for (m, other) in parts.iter().enumerate() {
                let Some(o) = other else { continue };
                if m != n {
                    let near = o.p.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY], |[a, b, c, d], q| {
                        [a.min(q.0), b.min(q.1), c.max(q.0), d.max(q.1)]
                    });
                    if !contains(expanded(near, JOIN), q) {
                        continue;
                    }
                }
                let mut at_end = false;
                for f in 0..2 {
                    if m == n && (f == e || o.len() < 60.) {
                        continue;
                    }
                    let (qo, zo) = if f == 0 { (o.p[0], o.z[0]) } else { (o.p[o.p.len() - 1], o.z[o.z.len() - 1]) };
                    if (qo - q).norm() <= JOIN && (zo - z).abs() <= part.level(o, (qo - q).norm()) {
                        at_end = true;
                        let way = Way { n: m, a: if f == 0 { 0. } else { o.len() }, dir: if f == 0 { 1. } else { -1. } };
                        offer((qo - q).norm(), -o.out(f).dot(out), &o.rank, way, false);
                    }
                }
                if m == n || at_end {
                    continue;
                }
                if let Some((d, _, a, _)) = foot(&o.p, &o.s, q, 0..o.p.len() - 1) {
                    if d <= JOIN && a > JOIN && a < o.len() - JOIN && (o.at(a)[2] - z).abs() <= part.level(o, d) {
                        for dir in [1., -1.] {
                            offer(d, o.dir(a, dir).dot(out), &o.rank, Way { n: m, a, dir }, true);
                        }
                    }
                }
            }
            // (the line it ends on, not a straighter one beside that: a branch that has just left it)
            let near = offers.iter().map(|o| o.0).fold(f64::INFINITY, f64::min) + JOIN / 5.;
            let mut best: Option<&(f64, f64, &(i64, String), Way, bool)> = None;
            for o in offers.iter().filter(|o| o.0 <= near) {
                if best.is_none_or(|b| o.1 > b.1 + 1e-9 || (o.1 > b.1 - 1e-9 && o.2 < b.2)) {
                    best = Some(o);
                }
            }
            found.push((n, e, best.map(|b| (b.3, b.4))));
        }
    }
    for (n, e, f) in &found {
        parts[*n].as_mut().unwrap().next[*e] = f.map(|f| f.0);
    }
    for (n, e, f) in found {
        let Some((way, inner)) = f else { continue };
        let rival = if inner {
            Some(Way { dir: -way.dir, ..way })
        } else {
            let end = usize::from(way.dir < 0.);
            parts[way.n].as_ref().unwrap().next[end].filter(|w| {
                // (the other end's own way on: this very end, or another part's)
                let back = if e == 0 { 0. } else { parts[n].as_ref().unwrap().len() };
                w.n != n || w.a != back
            })
        };
        parts[n].as_mut().unwrap().rival[e] = rival;
    }
}
fn walk(parts: &Parts, from: Way, dist: f64) -> Vec<Leg> {
    let (mut way, mut at, mut out) = (from, 0., vec![]);
    for _ in 0..32 {
        let part = parts[way.n].as_ref().unwrap();
        let room = if way.dir > 0. { part.len() - way.a } else { way.a };
        let len = room.min(dist - at);
        if len > 0. {
            out.push(Leg { way, at, len });
        }
        at += room;
        if at >= dist {
            break;
        }
        match part.next[usize::from(way.dir > 0.)] {
            Some(w) => way = w,
            None => break,
        }
    }
    out
}
/// The points of a walk (its start first).
fn trail(parts: &Parts, from: Way, dist: f64) -> Vec<V> {
    let mut out: Vec<V> = vec![];
    let mut put = |v: V| {
        if out.last().is_none_or(|l| (xy(*l) - xy(v)).norm() > 1e-6) {
            out.push(v)
        }
    };
    for leg in walk(parts, from, dist) {
        let part = parts[leg.way.n].as_ref().unwrap();
        let (a, b) = (leg.way.a, leg.way.a + leg.way.dir * leg.len);
        put(part.at(a));
        let (lo, hi) = (a.min(b), a.max(b));
        let mut mid: Vec<usize> = (0..part.s.len()).filter(|&i| part.s[i] > lo + 1e-9 && part.s[i] < hi - 1e-9).collect();
        if leg.way.dir < 0. {
            mid.reverse()
        }
        for i in mid {
            put(at(part.p[i], part.z[i]));
        }
        put(part.at(b));
    }
    out
}
/// The part's line with `reach` m of its way on at both ends (mirrored about its end where nothing follows), and the arc
/// of the part's start in it.
fn carried(parts: &Parts, n: usize, reach: f64) -> (Vec<V>, Vec<f64>) {
    let part = parts[n].as_ref().unwrap();
    let own: Vec<V> = part.p.iter().zip(&part.z).map(|(p, z)| at(*p, *z)).collect();
    let mut ends = [vec![], vec![]];
    for (e, ext) in ends.iter_mut().enumerate() {
        if let Some(w) = part.next[e] {
            *ext = trail(parts, w, reach);
        }
        let mut chain: Vec<V> = ext.iter().rev().copied().collect();
        if e == 0 {
            chain.extend(own.iter())
        } else {
            chain.extend(own.iter().rev())
        }
        // (chain: from the far end of what follows, back over the part itself)
        let mut far = 0.;
        let mut last = if e == 0 { own[0] } else { own[own.len() - 1] };
        for v in ext.iter() {
            far += (xy(*v) - xy(last)).norm();
            last = *v;
        }
        let (c, mut run) = (chain[0], 0.);
        for w in chain.windows(2) {
            if far + run >= reach {
                break;
            }
            run += (xy(w[1]) - xy(w[0])).norm();
            ext.push(std::array::from_fn(|k| 2. * c[k] - w[1][k]));
        }
    }
    let [before, after] = ends;
    let mut line: Vec<V> = before.into_iter().rev().collect();
    let mut start = line.len();
    line.extend(own);
    line.extend(after);
    let mut kept: Vec<V> = Vec::with_capacity(line.len());
    for (i, v) in line.into_iter().enumerate() {
        if i == start {
            start = usize::MAX - kept.len();
        }
        if kept.last().is_none_or(|l| (xy(*l) - xy(v)).norm() > 1e-6) {
            kept.push(v)
        }
    }
    let k = (usize::MAX - start).min(kept.len() - 1);
    let mut s = arclengths(&kept.iter().map(|v| xy(*v)).collect::<Vec<_>>());
    // (the part's own start is arc 0; it was dropped as a double of the point before it, or is kept[k])
    let k = if k > 0 && (xy(kept[k]) - part.p[0]).norm() > (xy(kept[k - 1]) - part.p[0]).norm() { k - 1 } else { k };
    let s0 = s[k];
    for v in &mut s {
        *v -= s0
    }
    (kept, s)
}
/// The mean of the line (points v at arcs s) over [a - W, a + W], exact for the polyline.
struct Mean {
    v: Vec<V>,
    s: Vec<f64>,
    i: Vec<V>,
}
impl Mean {
    fn new((v, s): (Vec<V>, Vec<f64>)) -> Self {
        let mut i = vec![[0.; 3]];
        for k in 1..v.len() {
            let h = (s[k] - s[k - 1]) / 2.;
            let last = i[k - 1];
            i.push(std::array::from_fn(|c| last[c] + (v[k][c] + v[k - 1][c]) * h));
        }
        Self { v, s, i }
    }
    fn upto(&self, a: f64) -> V {
        let n = self.s.len();
        let k = self.s.partition_point(|v| *v <= a).clamp(1, n - 1);
        let w = self.s[k] - self.s[k - 1];
        let d = a - self.s[k - 1];
        let t = if w > 0. { d / w } else { 0. };
        std::array::from_fn(|c| {
            let e = mix(self.v[k - 1][c], self.v[k][c], t);
            self.i[k - 1][c] + (self.v[k - 1][c] + e) * d / 2.
        })
    }
    /// (its height over a shorter way: what is level across two tracks stays so)
    fn at(&self, a: f64) -> V {
        let over = |w: f64, c: usize| (self.upto(a + w)[c] - self.upto(a - w)[c]) / (2. * w);
        [over(W, 0), over(W, 1), over(WZ, 2)]
    }
}

/// A part's rails: the line between them at stations DS apart, its left normals and its bed.
struct Line {
    n: usize,
    a: Vec<f64>,
    p: Vec<Point>,
    s: Vec<f64>,
    u: Vec<Point>,
    z: Vec<f64>,
    gauge: f64,
    collider: f64,
}
impl Line {
    fn new(parts: &Parts, n: usize) -> Self {
        let part = parts[n].as_ref().unwrap();
        let mean = Mean::new(carried(parts, n, 2. * W + 1.));
        let lo = if part.rival[0].is_some() { -W } else { 0. };
        let hi = part.len() + if part.rival[1].is_some() { W } else { 0. };
        let k = ((hi - lo) / DS).ceil().max(1.) as usize;
        let a: Vec<f64> = (0..=k).map(|i| lo + (hi - lo) * i as f64 / k as f64).collect();
        let v: Vec<V> = a.iter().map(|a| mean.at(*a)).collect();
        // (the direction of a mean is the chord it moves along)
        let u = a
            .iter()
            .map(|a| {
                let (b, c) = (mean.at(a + 0.25), mean.at(a - 0.25));
                let d = xy(b) - xy(c);
                (d / d.norm().max(1e-9)).left()
            })
            .collect();
        let p: Vec<Point> = v.iter().map(|v| xy(*v)).collect();
        Line {
            n,
            s: arclengths(&p),
            a,
            p,
            u,
            z: v.iter().map(|v| v[2]).collect(),
            gauge: part.gauge,
            collider: part.gauge.min(if part.gauge < 1.7 { GAUGE } else { part.gauge }),
        }
    }
    /// The stations of i..=j a straight piece may join: within 1 cm of the line, 12 m at most.
    fn sparse(&self, i: usize, j: usize) -> Vec<usize> {
        let mut out = vec![i];
        let mut from = i;
        while from < j {
            let mut to = from + 1;
            while to < j && self.s[to + 1] - self.s[from] <= 12. {
                let (a, b) = (self.p[from], self.p[to + 1]);
                let (d, w) = (b - a, self.s[to + 1] - self.s[from]);
                let l = d.norm().max(1e-9);
                let fits = (from + 1..=to).all(|k| {
                    let t = (self.s[k] - self.s[from]) / w;
                    ((self.p[k] - a).dot(d.left()) / l).abs() <= 0.01
                        && (mix(self.z[from], self.z[to + 1], t) - self.z[k]).abs() <= 0.005
                });
                if !fits {
                    break;
                }
                to += 1;
            }
            out.push(to);
            from = to;
        }
        out
    }
}

/// Two tracks whose rails stand in each other's gauge, at one place.
struct Junction {
    pair: [usize; 2],
    set: usize,
    c: Point,
    z: f64,
    r: f64,
}
/// The places of `lines` where the rail box `side` of line l at station k stands inside another line's gauge.
struct Grid(BTreeMap<(i64, i64), Vec<(usize, usize)>>);
const CELL: f64 = 1.5;
fn cell(p: Point) -> (i64, i64) {
    ((p.0 / CELL).floor() as i64, (p.1 / CELL).floor() as i64)
}
impl Grid {
    fn new(lines: &[Line]) -> Self {
        let mut g: BTreeMap<_, Vec<_>> = BTreeMap::new();
        for (l, line) in lines.iter().enumerate() {
            for (k, p) in line.p.iter().enumerate() {
                g.entry(cell(*p)).or_default().push((l, k));
            }
        }
        Self(g)
    }
    /// Is another part's line within r of q, at about its height?
    fn by(&self, lines: &[Line], n: usize, q: Point, z: f64, r: f64) -> bool {
        let ((x, y), c) = (cell(q), (r / CELL).ceil() as i64);
        (-c..=c).any(|dx| {
            (-c..=c).any(|dy| {
                let here = self.0.get(&(x + dx, y + dy)).into_iter().flatten();
                here.copied().any(|(m, k)| lines[m].n != n && (lines[m].p[k] - q).norm() < r && (lines[m].z[k] - z).abs() < SAME_DZ)
            })
        })
    }
    /// {line: (signed offset, arc)} of the lines whose own rails q lies between.
    fn inside(&self, lines: &[Line], l: usize, q: Point, z: f64, out: &mut BTreeMap<usize, f64>) {
        let (x, y) = cell(q);
        let mut near: BTreeMap<usize, (f64, usize)> = BTreeMap::new();
        for dx in -1..=1 {
            for dy in -1..=1 {
                for &(m, k) in self.0.get(&(x + dx, y + dy)).into_iter().flatten() {
                    if m != l {
                        let d = (lines[m].p[k] - q).norm();
                        let e = near.entry(m).or_insert((d, k));
                        if d < e.0 {
                            *e = (d, k)
                        }
                    }
                }
            }
        }
        for (m, (_, k)) in near {
            let o = &lines[m];
            let r = k.saturating_sub(1)..(k + 1).min(o.p.len() - 1);
            if let Some((_, side, a, true)) = foot(&o.p, &o.s, q, r) {
                if side.abs() < o.collider / 2. - EPS && (interp(a, &o.s, &o.z) - z).abs() < SAME_DZ {
                    out.entry(m).or_insert(a);
                }
            }
        }
    }
}

/// A flat slab: its middle, the directions of its two sides and half their lengths.
pub(super) struct Slab {
    pub p: Point,
    pub t: Point,
    pub n: Point,
    pub hx: f64,
    pub hy: f64,
}
pub(super) struct Plan {
    parts: Parts,
    /// what is not drawn: what was not to be, and the crossovers no train could take
    pub gone: Vec<bool>,
    pub blocked: Vec<Vec<bool>>,
    lines: Vec<Line>,
    grid: Grid,
    walks: Vec<(usize, f64)>,
}
struct Road {
    p: Vec<Point>,
    s: Vec<f64>,
    z: Vec<f64>,
    /// m from its line to its edges, a little over; the box it then lies in
    reach: f64,
    near: Bounds,
}
/// Per point of a track with its bed at z: does it lie on a road at its own height? (railways._blocked asks the height of
/// the nearest segment's start: on a slope a road with few points was never crossed.)
fn on_roads(roads: &[Road], p: &[Point], z: &[f64], dz: f64) -> Vec<bool> {
    let on = |q: Point, z: f64| {
        roads.iter().filter(|r| contains(r.near, q)).any(|r| {
            foot(&r.p, &r.s, q, 0..r.p.len() - 1).is_some_and(|f| f.0 < r.reach && (interp(f.2, &r.s, &r.z) - z).abs() < dz)
        })
    };
    p.iter().zip(z).map(|(q, z)| on(*q, *z)).collect()
}
/// The road the track crosses at p: its direction where it is nearest.
fn road_at(roads: &[Road], p: Point) -> Option<Point> {
    let mut best: Option<(f64, Point)> = None;
    for r in roads {
        if let Some((d, _, a, _)) = foot(&r.p, &r.s, p, 0..r.p.len() - 1) {
            if best.as_ref().is_none_or(|b| d < b.0) {
                let k = r.s.partition_point(|v| *v <= a).clamp(1, r.s.len() - 1);
                let t = r.p[k] - r.p[k - 1];
                best = Some((d, t / t.norm().max(1e-9)));
            }
        }
    }
    best.map(|b| b.1)
}
/// The bed that puts the rails `lift` over the road along a crossing: a straight line over every height read there.
fn over_road(s: &[f64], z: &[f64], lift: f64) -> (f64, f64) {
    let n = s.len() as f64;
    let (ms, mz) = (s.iter().sum::<f64>() / n, z.iter().sum::<f64>() / n);
    let w: f64 = s.iter().map(|v| (v - ms) * (v - ms)).sum();
    let g = if w > 1e-9 { s.iter().zip(z).map(|(a, b)| (a - ms) * (b - mz)).sum::<f64>() / w } else { 0. };
    let g = g.clamp(-0.04, 0.04);
    let up = s.iter().zip(z).map(|(a, b)| b - (mz + g * (a - ms))).fold(f64::NEG_INFINITY, f64::max);
    let at = |a: f64| mz + g * (a - ms) + up + lift - HEAD;
    (at(s[0]), at(s[s.len() - 1]))
}
fn level_crossings(part: &mut Part, roads: &[Road], blk: &[bool], ground: &[f64], dz: f64) {
    // (ground: per blocked point its height at the axis and at both rails)
    let (mut i, mut k) = (0, 0);
    while i < blk.len() {
        if !blk[i] {
            i += 1;
            continue;
        }
        let a = i;
        while i < blk.len() && blk[i] {
            i += 1
        }
        let b = i - 1;
        let z = &ground[3 * k..3 * (k + b + 1 - a)];
        k += b + 1 - a;
        let s: Vec<f64> = (a..=b).flat_map(|j| [part.s[j]; 3]).collect();
        // (the road's edges between two points of the track)
        let edge = |mut on: f64, mut off: f64| {
            for _ in 0..8 {
                let m = (on + off) / 2.;
                let v = part.at(m);
                if on_roads(roads, &[xy(v)], &[v[2]], dz)[0] { on = m } else { off = m }
            }
            on
        };
        let sa = if a > 0 { edge(part.s[a], part.s[a - 1]) } else { part.s[a] };
        let sb = if b + 1 < blk.len() { edge(part.s[b], part.s[b + 1]) } else { part.s[b] };
        let mid = (sa + sb) / 2.;
        let (d, road) = (part.dir((mid - 2.).max(0.), 1.), road_at(roads, xy(part.at(mid))));
        let road = road.filter(|r| r.dot(d.left()).abs() >= STREET_SIN && sb - sa <= CROSS_MAX);
        // (along a street: piece by piece, it goes up and down as the street does)
        let long = if road.is_some() { b + 1 - a } else { STREET_N };
        let mut from = a;
        while from <= b {
            let to = if b < from + long + long / 2 { b } else { from + long - 1 };
            let j = 3 * (from - a)..3 * (to + 1 - a);
            let (za, zb) = over_road(&s[j.clone()], &z[j], if road.is_some() { LIFT } else { LIFT_STREET });
            let g = (zb - za) / (part.s[to] - part.s[from]).max(1e-9);
            let (ea, eb) = (if from == a { sa } else { part.s[from] }, if to == b { sb } else { part.s[to] });
            part.cross.push(Cross {
                a: ea,
                za: za - g * (part.s[from] - ea),
                b: eb,
                zb: zb + g * (eb - part.s[to]),
                road: road.map(|r| r * r.dot(d.left()).signum()),
                low: road.is_none(),
            });
            from = to + 1;
        }
    }
}
/// Where the track's sleepers reach into a street it only runs beside (Tile::in_street: the rails' top there, does a rail
/// lie in it): lower there too, piece by piece as along a street, away from its crossings, whose heights stay.
fn beside_streets(part: &mut Part, blk: &[bool], beside: &[Option<(f64, bool)>]) {
    let far = |s: f64| !part.cross.iter().any(|c| c.road.is_some() && s > c.a - FADE_MIN && s < c.b + FADE_MIN);
    let on: Vec<_> = (0..blk.len()).map(|i| beside[i].filter(|_| !blk[i] && far(part.s[i]))).collect();
    let mut from = 0;
    while from < on.len() {
        let Some((_, low)) = on[from] else {
            from += 1;
            continue;
        };
        let z: Vec<f64> = on[from..].iter().take(STREET_N).map_while(|o| o.filter(|o| o.1 == low).map(|o| o.0)).collect();
        let to = from + z.len() - 1;
        let (za, zb) = over_road(&part.s[from..=to], &z, LIFT_STREET);
        part.cross.push(Cross { a: part.s[from], za, b: part.s[to], zb, road: None, low });
        from = to + 1;
    }
}
/// A stretch of line whose height is set by something else: from lo to hi, at any rate in `core`; the correction to its own
/// height there (at arcs, ascending).
struct Knot {
    lo: f64,
    hi: f64,
    core: [f64; 2],
    c: Vec<(f64, f64)>,
}
impl Knot {
    fn at(&self, s: f64) -> f64 {
        let k = self.c.partition_point(|v| v.0 <= s);
        if k == 0 {
            return self.c[0].1;
        }
        if k == self.c.len() {
            return self.c[k - 1].1;
        }
        let (a, b) = (self.c[k - 1], self.c[k]);
        mix(a.1, b.1, (s - a.0) / (b.0 - a.0).max(1e-9))
    }
    /// m past its end `hi` / before `lo` its correction takes to go
    fn fade(&self, s: f64, most: f64) -> f64 {
        let c = self.at(s).abs();
        (c / RAMP).clamp(FADE_MIN.min(most), most.max(c * 25.))
    }
}
/// The corrections at arcs s: each knot's own, faded out past it, or over to the next one's where that is too near.
fn settled(mut knots: Vec<Knot>, s: &[f64], most: f64) -> Vec<f64> {
    knots.sort_by(|a, b| (a.core[0] + a.core[1]).total_cmp(&(b.core[0] + b.core[1])));
    if knots.is_empty() {
        return vec![0.; s.len()];
    }
    // (between two: None: each fades out by itself, else from where to where one goes over to the other)
    let over: Vec<Option<(f64, f64)>> = knots
        .windows(2)
        .map(|w| {
            let gap = w[1].lo - w[0].hi;
            if gap >= w[0].fade(w[0].hi, most) + w[1].fade(w[1].lo, most) {
                return None;
            }
            let (a, b) = if gap >= FADE_MIN { (w[0].hi, w[1].lo) } else { (w[0].core[1], w[1].core[0]) };
            let (a, b, m) = (a.min(b), a.max(b), (a + b) / 2.);
            Some((a.min(m - 2.), b.max(m + 2.)))
        })
        .collect();
    // each knot's own, and what it leaves past the side it fades on
    let own = |k: usize, s: f64| -> f64 {
        let n = &knots[k];
        let alone = |i: usize| over.get(i).is_none_or(|o| o.is_none());
        let past = if s > n.hi && alone(k) {
            (s - n.hi) / n.fade(n.hi, most)
        } else if s < n.lo && (k == 0 || alone(k - 1)) {
            (n.lo - s) / n.fade(n.lo, most)
        } else {
            0.
        };
        n.at(s) * (1. - smooth(past.min(1.)))
    };
    // (one over the other in their order: a way over that begins before the last has ended goes on from where that is)
    let one = |s: f64| -> f64 {
        let mut v = own(0, s);
        for (i, o) in over.iter().enumerate() {
            v = match *o {
                Some((a, b)) => mix(v, own(i + 1, s), smooth((s - a) / (b - a))),
                None if s >= knots[i].hi + knots[i].fade(knots[i].hi, most) => own(i + 1, s),
                None => v,
            }
        }
        v
    };
    s.iter().map(|s| one(*s)).collect()
}
/// A piece of a part's line carried on: the part, its arcs there, and where arc a lies: s = s0 + k a.
struct Span {
    n: usize,
    from: f64,
    to: f64,
    s0: f64,
    k: f64,
}
/// A part's line with its way on at both ends (none where it ends on a line, if `own`): points and heights by arc.
struct Long {
    p: Vec<Point>,
    z: Vec<f64>,
    s: Vec<f64>,
    spans: Vec<Span>,
}
impl Long {
    fn new(parts: &Parts, n: usize, own: bool) -> Self {
        let part = parts[n].as_ref().unwrap();
        let mut spans = vec![Span { n, from: 0., to: part.len(), s0: 0., k: 1. }];
        let mut ends = [vec![], vec![]];
        for e in 0..2 {
            let mut way = part.next[e].filter(|_| !(own && part.rival[e].is_some()));
            let (mut at, sign) = if e == 0 { (0., -1.) } else { (part.len(), 1.) };
            let mut left = LONG_M;
            for _ in 0..32 {
                let Some(w) = way.filter(|_| left > 0.) else { break };
                let p = parts[w.n].as_ref().unwrap();
                let (a, b) = if w.dir > 0. { (w.a, p.len()) } else { (0., w.a) };
                let k = sign * w.dir;
                let s0 = at - k * w.a;
                spans.push(Span { n: w.n, from: a, to: b, s0, k });
                let mut own_pts: Vec<(f64, V)> = vec![(at, p.at(w.a))];
                own_pts.extend((0..p.s.len()).filter(|&i| p.s[i] > a + 1e-9 && p.s[i] < b - 1e-9).map(|i| (s0 + k * p.s[i], self::at(p.p[i], p.z[i]))));
                let end = if w.dir > 0. { p.len() } else { 0. };
                own_pts.push((s0 + k * end, p.at(end)));
                ends[e].extend(own_pts);
                at = s0 + k * end;
                left -= b - a;
                let far = usize::from(w.dir > 0.);
                way = p.next[far].filter(|_| !(own && p.rival[far].is_some()));
            }
        }
        let [before, after] = ends;
        let mut all: Vec<(f64, V)> = before;
        all.extend((0..part.s.len()).map(|i| (part.s[i], at(part.p[i], part.z[i]))));
        all.extend(after);
        all.sort_by(|a, b| a.0.total_cmp(&b.0));
        all.dedup_by(|b, a| b.0 - a.0 < 1e-6);
        Long { p: all.iter().map(|v| xy(v.1)).collect(), z: all.iter().map(|v| v.1[2]).collect(), s: all.iter().map(|v| v.0).collect(), spans }
    }
    fn at(&self, s: f64) -> Point {
        let k = self.s.partition_point(|v| *v <= s).clamp(1, self.s.len() - 1);
        let t = ((s - self.s[k - 1]) / (self.s[k] - self.s[k - 1]).max(1e-9)).clamp(0., 1.);
        self.p[k - 1] + (self.p[k] - self.p[k - 1]) * t
    }
    fn ends(&self) -> (f64, f64) {
        (self.s[0], self.s[self.s.len() - 1])
    }
}
/// Arcs from a to b, 1 m apart at most.
fn steps(a: f64, b: f64) -> Vec<f64> {
    let n = (b - a).ceil().max(1.) as usize;
    (0..=n).map(|i| a + (b - a) * i as f64 / n as f64).collect()
}
/// The part's bed with every crossing near enough along the line, its own and those past its ends, at the road's height:
/// the track's own height corrected there, and again its own 40 m on (however steep it climbs).
fn levelled(parts: &Parts, n: usize) -> Vec<f64> {
    let part = parts[n].as_ref().unwrap();
    let line = Long::new(parts, n, false);
    let mut knots = vec![];
    for span in &line.spans {
        for c in &parts[span.n].as_ref().unwrap().cross {
            if c.b < span.from || c.a > span.to {
                continue;
            }
            let (a, b) = (span.s0 + span.k * c.a, span.s0 + span.k * c.b);
            let (a, za, b, zb) = if a <= b { (a, c.za, b, c.zb) } else { (b, c.zb, a, c.za) };
            // (as steep as over the road for the rails to be the road's to its edges)
            let g = (zb - za) / (b - a).max(1e-9);
            // (and past them not so low that the ground beside a road in a dip stands where the flanges run)
            let own = |s: f64| za + g * (s - a) - interp(s, &line.s, &line.z);
            let past = |s: f64, edge: f64| own(s).max((own(edge) + EASE * (s - edge).abs()).min(LOW));
            let c = steps(a - HOLD, b + HOLD)
                .into_iter()
                .map(|s| (s, if s < a { past(s, a) } else if s > b { past(s, b) } else { own(s) }))
                .collect();
            knots.push(Knot { lo: a - HOLD, hi: b + HOLD, core: [a, b], c });
        }
    }
    let c = settled(knots, &part.s, RAMP_M);
    part.z.iter().zip(c).map(|(z, c)| z + c).collect()
}
/// A place where a track has another one's height: on its carried line from lo to hi (core: where their rails touch), and
/// per arc there the other's part and arc.
struct Tie {
    lo: f64,
    hi: f64,
    core: [f64; 2],
    to: Vec<(f64, usize, f64)>,
    anchor: usize,
    dz: f64,
}
/// The tie of `line` to the track `other` (a trail's legs and points) from its arc s0 on, before and / or after it.
fn tie(line: &Long, parts: &Parts, other: &[Leg], s0: f64, ways: [bool; 2], dz: f64) -> Option<Tie> {
    let (mut p, mut s, mut on): (Vec<Point>, Vec<f64>, Vec<(usize, f64, f64)>) = (vec![], vec![], vec![]);
    for (l, leg) in other.iter().enumerate() {
        let part = parts[leg.way.n].as_ref().unwrap();
        for a in steps(0., leg.len) {
            p.push(xy(part.at(leg.way.a + leg.way.dir * a)));
            s.push(leg.at + a);
        }
        on.push((l, leg.at, leg.at + leg.len));
    }
    if p.len() < 2 {
        return None;
    }
    let find = |x: f64| -> (f64, usize, f64) {
        let f = foot(&p, &s, line.at(x), 0..p.len() - 1).unwrap_or((f64::INFINITY, 0., 0., false));
        let l = on.iter().rposition(|v| v.1 <= f.2).unwrap_or(0);
        let way = other[l].way;
        (f.0, way.n, way.a + way.dir * (f.2 - other[l].at))
    };
    let (first, last) = line.ends();
    let mut sides = [vec![], vec![]];
    let mut core = [s0, s0];
    for (e, side) in sides.iter_mut().enumerate().filter(|(e, _)| ways[*e]) {
        let sign = if e == 0 { -1. } else { 1. };
        let mut touch = true;
        for k in 0..=(LONG_M as usize) {
            let x = s0 + sign * k as f64;
            if x < first - 1e-6 || x > last + 1e-6 {
                break;
            }
            let (d, n, a) = find(x);
            if d > LEVEL_M {
                break;
            }
            touch &= d <= TOUCH_M;
            if touch {
                core[e] = x
            }
            side.push((x, n, a));
        }
    }
    let [mut to, after] = sides;
    to.reverse();
    let anchor = if ways[0] { to.len().saturating_sub(1) } else { 0 };
    to.extend(after.into_iter().skip(usize::from(ways[0] && !to.is_empty())));
    (!to.is_empty()).then(|| Tie { lo: to[0].0, hi: to[to.len() - 1].0, core, to, anchor, dz })
}
/// Tracks have one height where they are one structure: a branch the through track's, then over to its own, also down the
/// parts that go on from it (the map often cuts a line just behind its turnout); a crossover from one track's to the
/// other's; of two tracks that cross the later one's. All of a line's places at once, from its own height without any.
fn join(parts: &mut Parts) {
    let mut across: Vec<Vec<(f64, usize, f64)>> = vec![vec![]; parts.len()];
    for (m, b, n, a) in diamonds(parts) {
        if parts[n].as_ref().unwrap().rank < parts[m].as_ref().unwrap().rank {
            across[m].push((b, n, a))
        } else {
            across[n].push((a, m, b))
        }
    }
    let mut order: Vec<usize> = (0..parts.len()).filter(|&n| parts[n].is_some()).collect();
    order.sort_by(|&a, &b| parts[a].as_ref().unwrap().rank.cmp(&parts[b].as_ref().unwrap().rank).then(a.cmp(&b)));
    let mut lines: Vec<(usize, Long, Vec<Tie>, Vec<f64>)> = vec![];
    for n in order {
        let line = Long::new(parts, n, true);
        let mut ties = vec![];
        for span in &line.spans {
            let part = parts[span.n].as_ref().unwrap();
            for e in 0..2 {
                let (Some(rival), end) = (part.rival[e], if e == 0 { 0. } else { part.len() }) else { continue };
                if end < span.from - 1e-6 || end > span.to + 1e-6 {
                    continue;
                }
                let before = (e == 1) == (span.k > 0.);
                let o = parts[rival.n].as_ref().unwrap();
                let dz = part.level(o, (xy(part.at(end)) - xy(o.at(rival.a))).norm());
                ties.extend(tie(&line, parts, &walk(parts, rival, LONG_M), span.s0 + span.k * end, [before, !before], dz));
            }
            for &(a, m, b) in across[span.n].iter().filter(|v| v.0 >= span.from && v.0 <= span.to) {
                let mut legs = walk(parts, Way { n: m, a: b, dir: -1. }, LONG_M);
                // (one way through: the legs before it turned round)
                let far = legs.last().map_or(0., |l| l.at + l.len);
                legs.reverse();
                for l in &mut legs {
                    let at = far - l.at - l.len;
                    *l = Leg { way: Way { a: l.way.a + l.way.dir * l.len, dir: -l.way.dir, ..l.way }, at, len: l.len };
                }
                legs.extend(walk(parts, Way { n: m, a: b, dir: 1. }, LONG_M).into_iter().map(|l| Leg { at: l.at + far, ..l }));
                ties.extend(tie(&line, parts, &legs, span.s0 + span.k * a, [true, true], JOIN_DZ));
            }
        }
        if !ties.is_empty() {
            let own = parts[n].as_ref().unwrap().z.clone();
            lines.push((n, line, ties, own));
        }
    }
    for _ in 0..3 {
        // (a ladder's tracks each branch from the last: the next pass reads the corrected ones)
        for (n, line, ties, own) in &lines {
            let mut knots: Vec<Knot> = vec![];
            for t in ties {
                let c: Vec<(f64, f64)> =
                    t.to.iter().map(|&(s, m, a)| (s, parts[m].as_ref().unwrap().at(a)[2] - interp(s, &line.s, &line.z))).collect();
                if c[t.anchor].1.abs() <= t.dz {
                    knots.push(Knot { lo: t.lo, hi: t.hi, core: t.core, c });
                }
            }
            // (its level crossings stay as they are, where no other track is by)
            let held = knots.len();
            for span in &line.spans {
                for c in parts[span.n].as_ref().unwrap().cross.iter().filter(|c| c.b > span.from && c.a < span.to) {
                    let (a, b) = (span.s0 + span.k * c.a.max(span.from), span.s0 + span.k * c.b.min(span.to));
                    let mut left = vec![(a.min(b), a.max(b))];
                    for k in &knots[..held] {
                        // (what is too short goes at once: the list would double with each place)
                        let parts = left.into_iter().flat_map(|(a, b)| [(a, b.min(k.lo)), (a.max(k.hi), b)]);
                        left = parts.filter(|(a, b)| b - a > 2.).collect();
                    }
                    knots.extend(left.into_iter().map(|(a, b)| Knot { lo: a, hi: b, core: [a, b], c: vec![(a, 0.)] }));
                }
            }
            let part = parts[*n].as_mut().unwrap();
            let c = settled(knots, &part.s, LEVEL_FADE);
            part.z = own.iter().zip(c).map(|(z, c)| z + c).collect();
        }
    }
}
/// Where two parts cross away from their ends: (part, arc, part, arc).
fn diamonds(parts: &Parts) -> Vec<(usize, f64, usize, f64)> {
    let mut cells: BTreeMap<(i64, i64), Vec<(usize, usize)>> = BTreeMap::new();
    let cell = |v: f64| (v / 8.).floor() as i64;
    let mut seen = BTreeSet::new();
    let mut out = vec![];
    for (n, part) in parts.iter().enumerate() {
        let Some(part) = part else { continue };
        for k in 0..part.p.len() - 1 {
            let (p, q) = (part.p[k], part.p[k + 1]);
            for x in cell(p.0.min(q.0))..=cell(p.0.max(q.0)) {
                for y in cell(p.1.min(q.1))..=cell(p.1.max(q.1)) {
                    let here = cells.entry((x, y)).or_default();
                    for &(m, i) in here.iter() {
                        if m == n || !seen.insert((m, i, n, k)) {
                            continue;
                        }
                        let o = parts[m].as_ref().unwrap();
                        let (d, e, w) = (q - p, o.p[i + 1] - o.p[i], o.p[i] - p);
                        let den = d.0 * e.1 - d.1 * e.0;
                        if den.abs() < 1e-9 {
                            continue;
                        }
                        let (t, u) = ((w.0 * e.1 - w.1 * e.0) / den, (w.0 * d.1 - w.1 * d.0) / den);
                        if !((0. ..1.).contains(&t) && (0. ..1.).contains(&u)) {
                            continue;
                        }
                        let (a, b) = (mix(part.s[k], part.s[k + 1], t), mix(o.s[i], o.s[i + 1], u));
                        let inner = |a: f64, p: &Part| a > 2. * JOIN && a < p.len() - 2. * JOIN;
                        if inner(a, part) && inner(b, o) && (part.at(a)[2] - o.at(b)[2]).abs() <= JOIN_DZ {
                            out.push((m, b, n, a));
                        }
                    }
                    here.push((n, k));
                }
            }
        }
    }
    // (the map may cut one of them or both just there: the ends that go on straight over another track)
    for (n, part) in parts.iter().enumerate() {
        let Some(part) = part else { continue };
        for e in 0..2 {
            let Some(next) = part.next[e].filter(|_| part.rival[e].is_none()) else { continue };
            let a = if e == 0 { 0. } else { part.len() };
            let v = part.at(a);
            for (m, o) in parts.iter().enumerate().filter(|(m, _)| *m != n && *m != next.n) {
                let Some(o) = o else { continue };
                let Some((d, _, b, _)) = foot(&o.p, &o.s, xy(v), 0..o.p.len() - 1) else { continue };
                if d > JOIN / 5. || (v[2] - o.at(b)[2]).abs() > JOIN_DZ {
                    continue;
                }
                let end = if b < 2. * JOIN { Some(0) } else { (b > o.len() - 2. * JOIN).then_some(1) };
                // (not one that branches off it there, nor the track of which it is the other way on)
                if end.is_none_or(|f: usize| o.rival[f].is_none() && o.next[f].is_none_or(|w| w.n != n && w.n != next.n)) {
                    out.push((n, a, m, b));
                }
            }
        }
    }
    out
}
/// A crossover between two tracks whose heights are too far apart for the way there is from one to the other (two decks of
/// one viaduct, mapped in different pieces): its rails and deck would stand across the tracks it joins.
fn too_steep(part: &Part) -> bool {
    let n = (part.len() / 0.5) as usize;
    let z = |k: usize| part.at(0.5 * k as f64)[2];
    part.rival.iter().all(Option::is_some) && part.len() <= LONG_M && (8..=n).any(|k| (z(k) - z(k - 8)).abs() > 4. * STEEP)
}
pub(super) fn prepare<'p>(tile: &mut Tile<'p>, gone: &[bool]) -> PyResult<Plan> {
    let py = tile.rw.py();
    let (dz, pad): (f64, f64) = (tile.rw.getattr("CROSSING_DZ")?.extract()?, tile.rw.getattr("CROSSING_PAD_M")?.extract()?);
    let mut roads = vec![];
    for c in tile.crossers.try_iter()? {
        let c = c?;
        let (p, z): (_, Vec<f64>) = (points(c.get_item(0)?.extract()?)?, c.get_item(2)?.extract()?);
        if p.len() >= 2 && z.len() == p.len() {
            let reach = c.get_item(1)?.extract::<f64>()? + pad;
            let far = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
            let near = p.iter().fold(far, |[a, b, c, d], q| [a.min(q.0), b.min(q.1), c.max(q.0), d.max(q.1)]);
            roads.push(Road { s: arclengths(&p), p, z, reach, near: expanded(near, reach) });
        }
    }
    let mut parts: Parts = vec![];
    let mut blocked = vec![];
    for (n, gone) in gone.iter().enumerate() {
        let (fid, class, kind, line): (String, String, String, Obj) = tile.rails.get_item(n)?.extract()?;
        let zb = tile.prof.get_item(n)?.get_item(0)?;
        let p = points(line.extract()?)?;
        let z: Vec<f64> = zb.extract()?;
        blocked.push(vec![false; p.len()]);
        // (no length: a closed way of a metre or two, sampled to one place twice)
        let point = arclengths(&p).last().is_none_or(|s| *s < 0.01);
        if class == "tram" || *gone || point || z.len() != p.len() || z.iter().any(|z| !z.is_finite()) {
            parts.push(None);
            continue;
        }
        if kind == "ground" {
            blocked[n] = match &tile.runs {
                Some(r) if r.get_item(n)?.is_none() => vec![false; p.len()],
                Some(r) => r.get_item(n)?.get_item("blk")?.extract()?,
                None => on_roads(&roads, &p, &z, dz),
            };
        }
        let gauge = tile
            .gauges
            .call_method1("get", (&fid, tile.rw.call_method1("gauge", (&class, &tile.style))?))?
            .extract()?;
        let wear = tile.worn.call_method1("get", (&fid, 0))?.extract()?;
        parts.push(Some(Part {
            s: arclengths(&p),
            p,
            z,
            gauge,
            rank: (wear, fid),
            next: [None; 2],
            rival: [None; 2],
            cross: vec![],
            deck: kind == "bridge",
        }));
    }
    link(&mut parts);
    for (part, blk) in parts.iter_mut().zip(&blocked) {
        let Some(part) = part.as_mut().filter(|_| blk.contains(&true)) else { continue };
        let u = normals(&part.p);
        let half = part.gauge / 2.;
        let at: Vec<Point> = (0..blk.len())
            .filter(|&i| blk[i])
            .flat_map(|i| [part.p[i], part.p[i] + u[i] * half, part.p[i] - u[i] * half])
            .collect();
        level_crossings(part, &roads, blk, &heights(py, &tile.ground, &at)?, dz);
    }
    for (n, (part, blk)) in parts.iter_mut().zip(&blocked).enumerate() {
        let Some(part) = part.as_mut().filter(|p| !p.deck) else { continue };
        let (_, _, kind, _): (String, String, String, Obj) = tile.rails.get_item(n)?.extract()?;
        if kind == "ground" {
            let top: Vec<f64> = part.z.iter().map(|z| z + 0.3).collect();
            let beside = tile.in_street(&part.p, &normals(&part.p), &top)?;
            beside_streets(part, blk, &beside);
        }
    }
    let level: Vec<_> = (0..parts.len()).map(|n| parts[n].as_ref().map(|_| levelled(&parts, n))).collect();
    for (part, z) in parts.iter_mut().zip(level) {
        if let (Some(part), Some(z)) = (part, z) {
            part.z = z
        }
    }
    join(&mut parts);
    let steep: Vec<usize> = (0..parts.len()).filter(|&n| parts[n].as_ref().is_some_and(too_steep)).collect();
    if !steep.is_empty() {
        let mut gone = gone.to_vec();
        for n in steep {
            gone[n] = true
        }
        return prepare(tile, &gone);
    }
    for (n, part) in parts.iter().enumerate() {
        if let Some(part) = part {
            let z = part.z.clone().into_pyarray(py).into_any();
            let zg = tile.prof.get_item(n)?.get_item(1)?;
            tile.prof.set_item(n, (&z, zg))?;
            tile.finals.set_item(n, z)?;
        }
    }
    let reach = expanded(tile.clip, 40.);
    let lines: Vec<Line> = (0..parts.len())
        .filter(|&n| parts[n].as_ref().is_some_and(|p| p.p.iter().any(|p| contains(reach, *p))))
        .map(|n| Line::new(&parts, n))
        .collect();
    let grid = Grid::new(&lines);
    Ok(Plan { gone: gone.to_vec(), parts, blocked, lines, grid, walks: vec![] })
}

/// One rail's box over the stations i..=j.
fn solid(mesh: &mut RailMesh, l: &Line, side: f64, i: usize, j: usize, mat: i64) {
    let k = l.sparse(i, j);
    let v: Vec<f64> = k.iter().map(|&k| l.s[k] / 3.).collect();
    let row = |off: f64, z: f64| -> Vec<V> { k.iter().map(|&k| at(l.p[k] + l.u[k] * (side * off), l.z[k] + 0.30 + z)).collect() };
    let (g, o) = (l.collider / 2., l.collider / 2. + BOX_W);
    let (a, b) = (row(g, TOP), row(o, TOP));
    let (c, d) = (row(g, -BOX_DOWN), row(o, -BOX_DOWN));
    let to = |sign: f64| -> Vec<V> { k.iter().map(|&k| at(l.u[k] * (side * sign), 0.)).collect() };
    mesh.band(&a, &b, 0., 0.02, &v, mat, &[[0., 0., 1.]]);
    mesh.band(&c, &a, 0., 0.05, &v, mat, &to(-1.));
    mesh.band(&d, &b, 0., 0.05, &v, mat, &to(1.));
    let end = |e: usize, sign: f64| {
        let t = Point(l.u[k[e]].1, -l.u[k[e]].0) * sign;
        ([c[e], d[e]], [a[e], b[e]], at(t, 0.))
    };
    for (lo, hi, n) in [end(0, -1.), end(k.len() - 1, 1.)] {
        mesh.band(&lo, &hi, 0., 0.05, &[0., 0.1], mat, &[n]);
    }
}
/// One drawn rail over the stations i..=j.
fn drawn(mesh: &mut RailMesh, l: &Line, side: f64, i: usize, j: usize, mat: i64) {
    let k = l.sparse(i, j);
    let v: Vec<f64> = k.iter().map(|&k| l.s[k] / 3.).collect();
    let row = |off: f64, z: f64| -> Vec<V> { k.iter().map(|&k| at(l.p[k] + l.u[k] * (side * off), l.z[k] + 0.30 + z)).collect() };
    let (g, o) = (l.gauge / 2., l.gauge / 2. + 0.07);
    let (a, b) = (row(g, TOP), row(o, TOP));
    let to = |sign: f64| -> Vec<V> { k.iter().map(|&k| at(l.u[k] * (side * sign), 0.)).collect() };
    mesh.band(&a, &b, 0., 0.02, &v, mat, &[[0., 0., 1.]]);
    mesh.band(&row(g, TOP - 0.16), &a, 0., 0.05, &v, mat, &to(-1.));
    mesh.band(&row(o, TOP - 0.16), &b, 0., 0.05, &v, mat, &to(1.));
}

/// The track route through the arc a of part n, ROUTE_M either way, a few points of it.
fn route(parts: &Parts, n: usize, a: f64) -> Vec<V> {
    // (a place before a branch's end lies on the track it leaves)
    let part = parts[n].as_ref().unwrap();
    let at = a.clamp(0., part.len());
    let mut back = trail(parts, Way { n, a: at, dir: -1. }, ROUTE_M - (a - at));
    back.reverse();
    let on = trail(parts, Way { n, a: at, dir: 1. }, ROUTE_M + (a - at));
    if !on.is_empty() {
        back.pop(); // (both begin there; none goes on from a track's last point)
    }
    back.extend(on);
    thin(&back, 0.12, 0.4)
}
/// The points of a line that keep it within `off` m aside and `up` m of height.
fn thin(line: &[V], off: f64, up: f64) -> Vec<V> {
    let mut keep = vec![0];
    let mut from = 0;
    while from + 1 < line.len() {
        let mut to = from + 1;
        while to + 1 < line.len() {
            let (a, b) = (line[from], line[to + 1]);
            let d = xy(b) - xy(a);
            let l = d.norm().max(1e-9);
            let fits = (from + 1..=to).all(|k| {
                let q = xy(line[k]) - xy(a);
                let t = q.dot(d) / (l * l);
                (q.dot(d.left()) / l).abs() <= off && (mix(a[2], b[2], t) - line[k][2]).abs() <= up
            });
            if !fits {
                break;
            }
            to += 1;
        }
        keep.push(to);
        from = to;
    }
    keep.into_iter().map(|k| line[k]).collect()
}
fn flat(line: &[V], origin: Point) -> Vec<f64> {
    flat_to(line, origin, 2)
}
fn flat_to(line: &[V], origin: Point, digits: usize) -> Vec<f64> {
    let r = |v: f64| crate::roadnet::pyfloat::py_round(v, digits);
    line.iter().flat_map(|v| [r(v[0] - origin.0), r(v[1] - origin.1), r(v[2] + HEAD)]).collect()
}

/// Which of two tracks has its rails whole until a train asks for the other: the one the other branches from, else the
/// better kept one, else by name (the same in every tile).
fn first(parts: &Parts, a: usize, b: usize) -> usize {
    let branch = |n: usize, m: usize| {
        let p = parts[n].as_ref().unwrap();
        (0..2).any(|e| p.rival[e].is_some_and(|w| w.n == m) || (p.rival[e].is_some() && p.next[e].is_some_and(|w| w.n == m)))
    };
    match (branch(a, b), branch(b, a)) {
        (true, false) => 1,
        (false, true) => 0,
        _ => usize::from(parts[b].as_ref().unwrap().rank < parts[a].as_ref().unwrap().rank),
    }
}

impl Plan {
    /// Per part: m each edge of its ballast (1.8 m out, left and right) is lower by so that it lies in no lower track's gauge.
    pub fn shed(&self) -> Vec<[Vec<f64>; 2]> {
        let mut out: Vec<[Vec<f64>; 2]> = self.parts.iter().map(|p| [(); 2].map(|_| vec![0.; p.as_ref().map_or(0, |p| p.p.len())])).collect();
        for (l, line) in self.lines.iter().enumerate() {
            let part = self.parts[line.n].as_ref().unwrap();
            let u = normals(&part.p);
            for (k, sg) in [1., -1.].into_iter().enumerate() {
                for i in 0..part.p.len() {
                    for w in [0.9, 1.2, 1.5, 1.8] {
                        let mut on = BTreeMap::new();
                        self.grid.inside(&self.lines, l, part.p[i] + u[i] * (sg * w), part.z[i], &mut on);
                        for (&m, &a) in &on {
                            let over = part.z[i] - interp(a, &self.lines[m].s, &self.lines[m].z) - 0.03;
                            out[line.n][k][i] = f64::max(out[line.n][k][i], over * 3.6 / (w + 1.8));
                        }
                    }
                }
            }
        }
        out
    }
    /// Per part: where the walls of its deck (left and right) would stand in the way of another track's trains.
    pub fn open(&self) -> Vec<[Vec<bool>; 2]> {
        let own = |n: usize| self.parts[n].as_ref().unwrap();
        let mut out: Vec<[Vec<bool>; 2]> = self.parts.iter().map(|p| [(); 2].map(|_| vec![false; p.as_ref().map_or(0, |p| p.p.len())])).collect();
        for line in &self.lines {
            let part = own(line.n);
            let u = normals(&part.p);
            for (k, sg) in [1., -1.].into_iter().enumerate() {
                for i in 0..part.p.len() {
                    out[line.n][k][i] = self.grid.by(&self.lines, line.n, part.p[i] + u[i] * (sg * WALL_OUT), part.z[i], WALL_FREE);
                }
            }
        }
        out
    }
    /// Does a slab of a footway (its middle, its axes and half sizes, its bed) lie between a track's rails anywhere? It
    /// is then solid only while no train comes; the places on those tracks are told to the mod.
    pub fn in_the_way(&mut self, s: &Slab, z: f64) -> bool {
        let mut on = BTreeMap::new();
        let n = |h: f64| (h / 0.2).ceil().max(1.) as i64;
        let (nx, ny) = (n(s.hx), n(s.hy));
        for i in -nx..=nx {
            for j in -ny..=ny {
                let q = s.p + s.t * (s.hx * i as f64 / nx as f64) + s.n * (s.hy * j as f64 / ny as f64);
                self.grid.inside(&self.lines, usize::MAX, q, z, &mut on);
            }
        }
        for (&l, &a) in &on {
            let line = &self.lines[l];
            let part = self.parts[line.n].as_ref().unwrap();
            self.walks.push((line.n, interp(a, &line.s, &line.a).clamp(0., part.len())));
        }
        !on.is_empty()
    }
    /// The rails, drawn and solid, and the crossings' panels into the tile's mesh; what the mod sets while it runs:
    /// {"pieces": [[[junction, side], ...], ...], "junctions": [{a, b, set, c, r}], "x": [routes],
    /// "xc": [[x, y, z, r] of each one's crossings], "street": [[x, y, z, r] where a track lies in a road], "tracks": [{g: gauge, l: the middle, the rails' tops}]}, points in
    /// the tile.
    pub fn finish<'p>(mut self, tile: &Tile<'p>, bounds: Bounds) -> PyResult<Bound<'p, PyDict>> {
        let py = tile.rw.py();
        let clip = tile.clip;
        let origin = Point(bounds[0], bounds[1]);
        // per line and rail: the tracks whose gauge it stands in at each station, with the arc on them
        let mut hits: Vec<[Vec<BTreeMap<usize, f64>>; 2]> = vec![];
        for (l, line) in self.lines.iter().enumerate() {
            hits.push([1., -1.].map(|side| {
                (0..line.p.len())
                    .map(|k| {
                        let mut out = BTreeMap::new();
                        if contains(clip, line.p[k]) {
                            for w in [EPS * 2., 0.1, 0.2, BOX_W] {
                                let q = line.p[k] + line.u[k] * (side * (line.collider / 2. + w));
                                self.grid.inside(&self.lines, l, q, line.z[k], &mut out);
                            }
                        }
                        out
                    })
                    .collect()
            }));
        }
        // a pair of tracks may meet at more than one place (a passing loop): split where neither meets the other
        let mut meets: BTreeMap<[usize; 2], Vec<(f64, usize, usize, usize)>> = BTreeMap::new();
        for (l, rails) in hits.iter().enumerate() {
            for (r, rail) in rails.iter().enumerate() {
                for (k, on) in rail.iter().enumerate() {
                    for (&m, &a) in on {
                        let arc = if l < m { self.lines[l].s[k] } else { a };
                        meets.entry([l.min(m), l.max(m)]).or_default().push((arc, l, r, k));
                    }
                }
            }
        }
        let mut junctions: Vec<Junction> = vec![];
        let mut of: BTreeMap<(usize, usize, usize), BTreeSet<(usize, usize)>> = BTreeMap::new();
        for (pair, mut at_) in meets {
            at_.sort_by(|a, b| a.0.total_cmp(&b.0).then((a.1, a.2, a.3).cmp(&(b.1, b.2, b.3))));
            let mut from = 0;
            for i in 1..=at_.len() {
                if i < at_.len() && at_[i].0 - at_[i - 1].0 <= ZONE_GAP {
                    continue;
                }
                let zone = &at_[from..i];
                from = i;
                let place = |&(_, l, _, k): &(f64, usize, usize, usize)| (self.lines[l].p[k], self.lines[l].z[k]);
                let (mut lo, mut hi, mut z) = (Point(f64::INFINITY, f64::INFINITY), Point(f64::NEG_INFINITY, f64::NEG_INFINITY), 0.);
                for m in zone {
                    let (p, h) = place(m);
                    lo = Point(lo.0.min(p.0), lo.1.min(p.1));
                    hi = Point(hi.0.max(p.0), hi.1.max(p.1));
                    z += h / zone.len() as f64;
                }
                // (on a track: in a curve the middle between a long zone's ends lies beside both)
                let mid = (lo + hi) / 2.;
                let near = |m: &(f64, usize, usize, usize)| (place(m).0 - mid).norm();
                let c = zone.iter().min_by(|a, b| near(a).total_cmp(&near(b))).map_or(mid, |m| place(m).0);
                let r = zone.iter().map(|m| (place(m).0 - c).norm()).fold(0., f64::max);
                let j = junctions.len();
                for &(_, l, r, k) in zone {
                    of.entry((l, r, k)).or_default().insert((j, usize::from(l == pair[1])));
                }
                junctions.push(Junction { pair, set: first(&self.parts, self.lines[pair[0]].n, self.lines[pair[1]].n), c, z, r });
            }
        }
        // the stretches of each rail with the same junctions on them
        type Key = Vec<(usize, usize)>;
        let mut fixed: Vec<(usize, usize, usize, usize)> = vec![];
        let mut pieces: BTreeMap<Key, Vec<(usize, usize, usize, usize)>> = BTreeMap::new();
        for (l, line) in self.lines.iter().enumerate() {
            for r in 0..2 {
                let key = |k: usize| -> Key { of.get(&(l, r, k)).map(|s| s.iter().copied().collect()).unwrap_or_default() };
                let last = line.p.len() - 1;
                let mut k = 0;
                while k < last {
                    if !(contains(clip, line.p[k]) && contains(clip, line.p[k + 1])) {
                        k += 1;
                        continue;
                    }
                    // (a segment has both its ends' junctions: a rail inside a gauge is never left to the fixed ones)
                    let of_seg = |k: usize| -> Key {
                        let mut a: BTreeSet<_> = key(k).into_iter().collect();
                        a.extend(key(k + 1));
                        a.into_iter().collect()
                    };
                    let (from, tag) = (k, of_seg(k));
                    k += 1;
                    while k < last && contains(clip, line.p[k + 1]) && of_seg(k) == tag {
                        k += 1
                    }
                    if tag.is_empty() {
                        fixed.push((l, r, from, k))
                    } else {
                        pieces.entry(tag).or_default().push((l, r, from, k))
                    }
                }
            }
        }
        let mut order: Vec<(f64, Key)> = pieces
            .iter()
            .map(|(k, v)| (v.iter().map(|&(l, _, i, j)| self.lines[l].s[j] - self.lines[l].s[i]).sum::<f64>(), k.clone()))
            .collect();
        order.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
        // (over the mod's list: the shortest stay as they are set now, their other route shut)
        let shut = order.len().saturating_sub(PIECES);
        for (_, key) in order.split_off(order.len() - shut) {
            if key.iter().all(|&(j, side)| junctions[j].set == side) {
                fixed.extend(pieces.remove(&key).unwrap());
            }
        }
        let mut mesh = tile.mesh.borrow_mut();
        let coll = mesh.mat("bne_rail_collider");
        for (l, r, i, j) in fixed {
            solid(&mut mesh, &self.lines[l], [1., -1.][r], i, j, coll);
        }
        let told = PyList::empty(py);
        let mut used = BTreeSet::new();
        // (a switch's rails under a road are there for a car whichever way it is set: with the crossing's panels)
        let loose: Vec<(usize, usize, usize, usize)> = pieces.values().flatten().copied().collect();
        for (k, (_, key)) in order.iter().enumerate() {
            let mat = mesh.mat(&format!("bne_rail_sw{}", k + 1));
            for &(l, r, i, j) in &pieces[key] {
                solid(&mut mesh, &self.lines[l], [1., -1.][r], i, j, mat);
            }
            used.extend(key.iter().map(|k| k.0));
            told.append(key.iter().map(|&(j, side)| vec![j, side]).collect::<Vec<_>>())?;
        }
        // (every track's middle and gauge, close enough to set a train's wheels on it: the mod's railplace.lua)
        let tracks = PyList::empty(py);
        for line in &self.lines {
            let inside: Vec<bool> = line.p.iter().map(|p| !contains(clip, *p)).collect();
            let w: usize = tile.worn.call_method1("get", (&self.parts[line.n].as_ref().unwrap().rank.1, 0))?.extract()?;
            let steel = mesh.mat(&tile.rw.getattr("STEEL_WORN")?.get_item(w)?.extract::<String>()?);
            for (i, j) in runs(&inside) {
                for side in [1., -1.] {
                    drawn(&mut mesh, line, side, i, j, steel);
                }
                let middle: Vec<V> = (i..=j).map(|k| at(line.p[k], line.z[k])).collect();
                if middle.len() > 1 {
                    let d = PyDict::new(py);
                    d.set_item("g", crate::roadnet::pyfloat::py_round(line.gauge, 3))?;
                    d.set_item("l", flat_to(&thin(&middle, 0.005, 0.01), origin, 3))?;
                    tracks.append(d)?;
                }
            }
        }
        let list = PyList::empty(py);
        for (j, q) in junctions.iter().enumerate() {
            let d = PyDict::new(py);
            if used.contains(&j) {
                for (name, l) in ["a", "b"].into_iter().zip(q.pair) {
                    let (n, line) = (self.lines[l].n, &self.lines[l]);
                    let a = foot(&line.p, &line.s, q.c, 0..line.p.len() - 1).map_or(0., |f| interp(f.2, &line.s, &line.a));
                    d.set_item(name, flat(&route(&self.parts, n, a), origin))?;
                }
                d.set_item("set", q.set)?;
            }
            // (where it is also for one over the mod's list: no train is put in it)
            d.set_item("c", flat(&[at(q.c, q.z)], origin))?;
            d.set_item("r", crate::roadnet::pyfloat::py_round(q.r, 1))?;
            list.append(d)?;
        }
        drop(mesh);
        self.panels(tile, bounds, &loose)?;
        let x = PyList::empty(py);
        // (one route for those of a part 60 m on from the first: its middle, and how far they reach from it)
        let mut seen: Vec<(usize, f64, f64)> = vec![];
        self.walks.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)));
        for &(n, a) in &self.walks {
            match seen.last_mut().filter(|l| l.0 == n && a - l.1 <= 60.) {
                Some(l) => l.2 = a,
                None => seen.push((n, a, a)),
            }
        }
        let xc = PyList::empty(py);
        for (n, from, to) in seen {
            let part = self.parts[n].as_ref().unwrap();
            x.append(flat(&route(&self.parts, n, from), origin))?;
            let mut c = flat(&[part.at((from + to) / 2.)], origin);
            let wide = part.cross.iter().filter(|c| c.road.is_some() && c.a <= to && c.b >= from).map(|c| (c.b - c.a) / 2.);
            c.push(((to - from) / 2. + wide.fold(2., f64::max)).ceil());
            xc.append(c)?;
        }
        // (where a track lies in a street, its rails almost at the ground: no space for flanges, no train is put there)
        let street = PyList::empty(py);
        for line in &self.lines {
            let part = self.parts[line.n].as_ref().unwrap();
            for c in part.cross.iter().filter(|c| c.low) {
                let mid = part.at((c.a + c.b) / 2.);
                if [part.at(c.a), mid, part.at(c.b)].iter().any(|v| contains(clip, xy(*v))) {
                    let mut p = flat(&[mid], origin);
                    p.push(((c.b - c.a) / 2. + STREET_CLEAR).ceil());
                    street.append(p)?;
                }
            }
        }
        let out = PyDict::new(py);
        out.set_item("pieces", told)?;
        out.set_item("street", street)?;
        out.set_item("junctions", list)?;
        out.set_item("x", x)?;
        out.set_item("xc", xc)?;
        out.set_item("tracks", tracks)?;
        if shut > 0 {
            out.set_item("shut", shut)?;
        }
        Ok(out)
    }
    /// The road's way up to the rails at each crossing whose middle the tile holds: a slope either side, the space
    /// between neighbouring tracks filled, and a panel between the rails.
    fn panels(&mut self, tile: &Tile<'_>, bounds: Bounds, loose: &[(usize, usize, usize, usize)]) -> PyResult<()> {
        let py = tile.rw.py();
        let mut told = vec![];
        for (l, line) in self.lines.iter().enumerate() {
            let part = self.parts[line.n].as_ref().unwrap();
            for c in &part.cross {
                let Some(road) = c.road else { continue };
                let mid = xy(part.at((c.a + c.b) / 2.));
                if !(mid.0 >= bounds[0] && mid.0 < bounds[2] && mid.1 >= bounds[1] && mid.1 < bounds[3]) {
                    continue;
                }
                told.push((line.n, (c.a + c.b) / 2.));
                let k0 = line.a.partition_point(|a| *a < c.a - WIDER).saturating_sub(1);
                let k1 = line.a.partition_point(|a| *a <= c.b + WIDER).min(line.a.len() - 1).max(k0);
                let alone = (k0..=k1).all(|k| [1., -1.].iter().all(|&s| matches!(self.beside(l, k, s, road), Beside::Nothing)));
                let mut ks: Vec<usize> = (k0..=k1).step_by(if alone { 2 } else { 1 }).collect();
                if ks[ks.len() - 1] != k1 {
                    ks.push(k1)
                }
                if ks.len() < 2 {
                    continue;
                }
                let top = |k: usize| line.z[k] + HEAD;
                let outer = line.gauge / 2. + 0.07;
                // (sheared along the road, so that the panels' edges are the road's)
                let place = |k: usize, side: f64, q: f64| line.p[k] + road * (side * q / road.dot(line.u[k]).max(STREET_SIN));
                let ends = [ks[0], ks[ks.len() - 1]];
                for side in [1., -1.] {
                    // (the tracks may meet within the crossing: each stretch by what is beside it there)
                    let near: Vec<Beside> = ks.iter().map(|&k| self.beside(l, k, side, road)).collect();
                    let kind = |b: &Beside| match b {
                        Beside::Nothing => 0,
                        Beside::Track(m, ..) if *m > l => 1,
                        _ => 2, // (the other track's panels fill it, or the two rails touch)
                    };
                    let mut from = 0;
                    while from < ks.len() {
                        let what = kind(&near[from]);
                        let mut to = from;
                        while to + 1 < ks.len() && kind(&near[to + 1]) == what {
                            to += 1
                        }
                        // (a slope on to the next station, where tracks cross: as long as it lies in no track's gauge)
                        let clear = |i: usize| {
                            (0..12).all(|j| {
                                let mut on = BTreeMap::new();
                                self.grid.inside(&self.lines, l, place(ks[i], side, outer + 0.1 + 0.25 * j as f64), line.z[ks[i]], &mut on);
                                on.is_empty()
                            })
                        };
                        let (mut first, mut last) = (from, to);
                        if what == 0 && first > 0 && clear(first - 1) {
                            first -= 1
                        }
                        if what == 0 && last + 1 < ks.len() && clear(last + 1) {
                            last += 1
                        }
                        from = to + 1;
                        let (ks, near) = (&ks[first..=last], &near[first..=last]);
                        if what == 2 || ks.len() < 2 {
                            continue;
                        }
                        let v: Vec<f64> = ks.iter().map(|&k| line.s[k] / 4.).collect();
                        let rim: Vec<f64> = ks.iter().map(|&k| self.rim(l, k, side, road, outer)).collect();
                        let edge = |i: usize, q: f64| place(ks[i], side, rim[i] + q);
                        let row = |q: f64| -> Vec<Point> { (0..ks.len()).map(|i| edge(i, q)).collect() };
                        let mut rows: Vec<Vec<V>> = vec![ks.iter().zip(row(0.)).map(|(&k, p)| at(p, top(k) - 0.005)).collect()];
                        if what == 1 {
                            let over = |b: &Beside| if let Beside::Track(_, q, z) = b { at(*q, z + HEAD - 0.005) } else { [0.; 3] };
                            rows.push(near.iter().map(over).collect());
                        } else {
                            let base = row(SHOULDER);
                            let g = heights(py, &tile.ground, &base)?;
                            let up = ks.iter().zip(&g).map(|(&k, g)| ((top(k) - g).abs() * UP_PER_M).max(UP_MIN));
                            let long = up.fold(0., f64::max).min(SLOPE_M);
                            rows.push(ks.iter().zip(&base).map(|(&k, p)| at(*p, top(k) - 0.005)).collect());
                            for t in [0.12, 0.25, 0.4, 0.6, 0.75, 0.88, 1.] {
                                let pts = row(SHOULDER + long * t);
                                let g = heights(py, &tile.ground, &pts)?;
                                let tuck = if t == 1. { -0.04 } else { 0.01 };
                                let to = |((&k, p), g)| at(p, mix(top(k) - 0.005, g + tuck, smooth(t)));
                                rows.push(ks.iter().zip(pts).zip(g).map(to).collect());
                            }
                        }
                        // (its two ends: a slope down to the ground beside the road, where no track is in its way)
                        let mut sides = vec![];
                        for e in [0, ks.len() - 1] {
                            let t = Point(line.u[ks[e]].1, -line.u[ks[e]].0) * if e == 0 { -1. } else { 1. };
                            let edge: Vec<V> = rows.iter().map(|r| r[e]).collect();
                            let out: Vec<Point> = edge.iter().map(|p| xy(*p) + t * END_M).collect();
                            let mut on = BTreeMap::new();
                            for (p, q) in edge.iter().zip(&out) {
                                for i in 1..=4 {
                                    self.grid.inside(&self.lines, l, xy(*p) + (*q - xy(*p)) * (i as f64 / 4.), p[2] - TOP - 0.3, &mut on);
                                }
                            }
                            let low: Vec<V> = if ends.contains(&ks[e]) && on.is_empty() {
                                let g = heights(py, &tile.ground, &out)?;
                                out.iter().zip(g).zip(&edge).map(|((q, g), p)| at(*q, (g - 0.04).min(p[2]))).collect()
                            } else {
                                edge.iter().map(|p| [p[0], p[1], p[2] - 0.7]).collect()
                            };
                            sides.push((low, edge, t));
                        }
                        let mut mesh = tile.mesh.borrow_mut();
                        let (mat, bank) = (mesh.mat("bne_bridge_asphalt"), mesh.mat("bne_rail_ballast"));
                        let mut u = 0.;
                        for w in rows.windows(2) {
                            let un = u + (xy(w[1][0]) - xy(w[0][0])).norm() / 4.;
                            mesh.band(&w[0], &w[1], u, un, &v, mat, &[[0., 0., 1.]]);
                            u = un;
                        }
                        for (low, edge, t) in sides {
                            let v: Vec<f64> = (0..edge.len()).map(|i| i as f64 / 4.).collect();
                            let flat = low.iter().zip(&edge).any(|(a, b)| (xy(*a) - xy(*b)).norm() > 0.1);
                            let (mat, n) = if flat { (bank, [0., 0., 1.]) } else { (mat, at(t, 0.)) };
                            mesh.band(&low, &edge, 0., 0.4, &v, mat, &[n]);
                        }
                    }
                }
                // between the rails, its ends sloping down along the track (a wheel that comes with it solid rides up)
                let lead = (PANEL_LEAD / DS) as usize;
                let (a, b) = (k0.saturating_sub(lead), (k1 + lead).min(line.p.len() - 1));
                let mut full = vec![a];
                full.extend(ks.iter().copied().filter(|&k| k > a && k < b));
                full.push(b);
                let z = |k: usize| top(k) - 0.012 - if k < k0 || k > k1 { 0.27 } else { 0. };
                let row = |q: f64, d: f64| -> Vec<V> { full.iter().map(|&k| at(line.p[k] + line.u[k] * q, z(k) - d)).collect() };
                let v: Vec<f64> = full.iter().map(|&k| line.s[k] / 3.2).collect();
                let mut mesh = tile.mesh.borrow_mut();
                // (the solid one is gone when a train comes: no groove in it for a car's wheel)
                for (name, half) in [("bne_rail_xing_rubber", line.gauge / 2. - PANEL_GAP), ("bne_rail_x", line.collider / 2. + 0.03)] {
                    let mat = mesh.mat(name);
                    mesh.band(&row(half, 0.), &row(-half, 0.), 0., 0.45, &v, mat, &[[0., 0., 1.]]);
                    for sg in [1., -1.] {
                        let to: Vec<V> = full.iter().map(|&k| at(line.u[k] * sg, 0.)).collect();
                        mesh.band(&row(sg * half, 0.25), &row(sg * half, 0.), 0., 0.1, &v, mat, &to);
                    }
                }
                let mat = mesh.mat("bne_rail_x");
                for &(_, r, i, j) in loose.iter().filter(|v| v.0 == l) {
                    let (i, j) = (i.max(k0.saturating_sub(1)), j.min(k1 + 1));
                    if i < j {
                        solid(&mut mesh, line, [1., -1.][r], i, j, mat);
                    }
                }
            }
        }
        self.walks.extend(told);
        Ok(())
    }
    /// m from line l's axis to where its slope begins on that side at station k: at its own rail's edge, or at that of a
    /// branch that goes on along it there (its rails lie a little beside: the corner at its points is eased)
    /// and just past its end.
    fn rim(&self, l: usize, k: usize, side: f64, road: Point, outer: f64) -> f64 {
        let line = &self.lines[l];
        let across = |u: Point| road.dot(u).abs().max(STREET_SIN);
        let (d, p) = (road * side, line.p[k]);
        let mut rim = outer;
        for (_, o) in self.lines.iter().enumerate().filter(|(m, _)| *m != l) {
            let long = self.parts[o.n].as_ref().unwrap().len();
            for i in 0..o.p.len() - 1 {
                if (o.a[i] >= 2. * DS && o.a[i + 1] <= long - 2. * DS) || (o.p[i] - p).norm() > 4. || (o.z[i] - line.z[k]).abs() > SAME_DZ {
                    continue;
                }
                if let Some(t) = ahead(p, d, o.p[i], o.p[i + 1]) {
                    if t.0.abs() < 1.5 {
                        rim = rim.max((t.0 + (o.gauge / 2. + 0.07) / across(o.u[i])) * across(line.u[k]));
                    }
                }
            }
        }
        rim
    }
    /// What is next along the road on that side of line l at its station k, as far as its slope may reach.
    fn beside(&self, l: usize, k: usize, side: f64, road: Point) -> Beside {
        let line = &self.lines[l];
        let (d, p) = (road * side, line.p[k]);
        let across = |u: Point| road.dot(u).abs().max(STREET_SIN);
        let mut best: Option<(f64, usize, usize, f64)> = None;
        for (m, o) in self.lines.iter().enumerate().filter(|(m, _)| *m != l) {
            let long = self.parts[o.n].as_ref().unwrap().len();
            for i in 0..o.p.len() - 1 {
                // (a branch's line goes on along the track it leaves: that is no track beside it)
                if o.a[i] < -1e-6 || o.a[i + 1] > long + 1e-6 {
                    continue;
                }
                let Some((t, s)) = ahead(p, d, o.p[i], o.p[i + 1]) else { continue };
                // (as far as either's slope may go: each of the two sees the other, or neither does)
                let most = (line.gauge.max(o.gauge) + SHOULDER + SLOPE_M) / across(line.u[k]).min(across(o.u[i]));
                if !(t > 1e-6 && t < most) || best.as_ref().is_some_and(|b| b.0 <= t) {
                    continue;
                }
                let z = mix(o.z[i], o.z[i + 1], s);
                if (z - line.z[k]).abs() < SAME_DZ {
                    best = Some((t, m, i, z));
                }
            }
        }
        let Some((t, m, i, z)) = best else { return Beside::Nothing };
        // (up to the other's rail, or one of a branch that goes on along it there)
        let o = &self.lines[m];
        let far = t - self.rim(m, i, -side, road, o.gauge / 2. + 0.07) / across(o.u[i]);
        if far > (line.gauge / 2. + 0.07) / across(line.u[k]) + 0.02 {
            Beside::Track(m, p + d * far, z)
        } else {
            Beside::Joined
        }
    }
}
/// Where the way from p along d meets the segment a b: m along d (before p: under 0), and the share of the segment.
fn ahead(p: Point, d: Point, a: Point, b: Point) -> Option<(f64, f64)> {
    let e = b - a;
    let den = d.0 * e.1 - d.1 * e.0;
    if den.abs() < 1e-9 {
        return None;
    }
    let w = a - p;
    let (t, s) = ((w.0 * e.1 - w.1 * e.0) / den, (w.0 * d.1 - w.1 * d.0) / den);
    (0. ..=1.).contains(&s).then_some((t, s))
}
/// What lies along the road beside a track: a track (its line, its near rail's outer edge, its bed), one so near that the
/// rails touch, or none.
enum Beside {
    Nothing,
    Track(usize, Point, f64),
    Joined,
}
