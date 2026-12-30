//! roadmesh.tunnel: one hollow where tunnels meet inside a hill.
//!
//! Each bore's tube is built round its own road, so where a bore branches off or two of them meet, each tube's wall ran on
//! straight across the other's lanes (Tromso's roundabouts in the mountain; Oslo's Operatunnelen, GitHub
//! #1213). The parts of a tube that stand inside another one at the same level are taken out:
//! what is left is the outline of both together. Comparisons, IEEE products, sums and sqrt only, no hash order: the same
//! on every machine.
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// A tunnel's room: its floor's centre line, the half width and height kept clear, the height its walls stand upright
/// (from there an elliptic vault; its height itself for a box or a lane in the open), and how far past its (start, end)
/// it reaches (a tube cut at a tile's edge runs on a little).
pub struct Room {
    pub line: Vec<[f64; 3]>,
    pub half: f64,
    pub high: f64,
    pub wall: f64,
    pub past: [f64; 2],
}

/// m under a room's floor from which a wall goes: its foot too. With the outline's margin at the floor as well, a strip up
/// to 0.3 m high of every wall stayed across the lanes (Tromso's lower roundabout, seen in the game).
const FOOT_M: f64 = 0.3;
/// A triangle whose normal leans up or down less than this is a wall, not a floor.
const WALL_NZ: f64 = 0.7;

/// How the rooms take a tube apart: margin, m inside a room's outline a wall must stand to go (two pieces of one bore
/// meet wall on wall); level, m the two floors may differ; piece, the longest side (m) a cut edge is stepped in.
pub struct Rules {
    pub margin: f64,
    pub level: f64,
    pub piece: f64,
}

type P5 = [f64; 5];     // (x, y, z, u, v)

impl Room {
    /// The segments (from, to) that can hold p. The tube ends in a straight cut across its last segment: p past it is not in the ones
    /// just before that either, though a bend puts it beside them (an arm that curves into a roundabout reached 2 m
    /// past its end there, and the ring's wall was missing for as long).
    fn open_to(&self, p: &[f64]) -> (usize, usize) {
        let m = self.line.len().saturating_sub(1);
        // (how many segments from this end on; at: the i-th point from it)
        let shut = |at: &dyn Fn(usize) -> [f64; 3], past: f64| -> usize {
            let Some(i) = (1..=m).find(|&i| at(i)[0] != at(0)[0] || at(i)[1] != at(0)[1]) else { return 0 };
            let (e, q) = (at(0), at(i));
            let (dx, dy) = (e[0] - q[0], e[1] - q[1]);
            if (p[0] - e[0]) * dx + (p[1] - e[1]) * dy <= past * (dx * dx + dy * dy).sqrt() {
                return 0;
            }
            let mut along = 0.0;
            for k in 1..=m {
                let (a, b) = (at(k - 1), at(k));
                along += ((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1])).sqrt();
                if along > self.half {
                    return k;
                }
            }
            m
        };
        let first = shut(&|i| self.line[i], self.past[0]);
        (first, m - shut(&|i| self.line[m - i], self.past[1]))
    }

    /// The floor's height beside point p, and p's distance from the centre line; None past the room's ends.
    fn at(&self, p: &[f64], segs: &[usize]) -> Option<(f64, f64)> {
        let mut best: Option<(f64, f64)> = None;
        let n = self.line.len();
        let (first, last) = self.open_to(p);
        for &k in segs {
            if k < first || k >= last {
                continue;
            }
            let (a, b) = (self.line[k], self.line[k + 1]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let l2 = dx * dx + dy * dy;
            if !(l2 > 0.0) {
                continue;
            }
            let l = l2.sqrt();
            let t0 = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2;
            if (k == 0 && t0 * l < -self.past[0]) || (k + 2 == n && (t0 - 1.0) * l > self.past[1]) {
                continue;
            }
            let t = t0.clamp(0.0, 1.0);
            // (past an end the distance is still from the line carried on)
            let free = (k == 0 && t0 < 0.0) || (k + 2 == n && t0 > 1.0);
            let s = if free { t0 } else { t };
            let (ex, ey) = (p[0] - a[0] - s * dx, p[1] - a[1] - s * dy);
            let d = (ex * ex + ey * ey).sqrt();
            if best.is_none_or(|q| d < q.1) {
                best = Some((a[2] + t * (b[2] - a[2]), d));
            }
        }
        best
    }

    /// Is p (of a wall, or of a floor or vault) inside, margin off the outline, and its own tube's floor (at p) within level of this one's?
    fn holds(&self, p: &[f64], segs: &[usize], own: &Room, own_segs: &[usize], wall: bool, r: &Rules) -> bool {
        let Some((z, d)) = self.at(p, segs) else { return false };
        let h = p[2] - z;
        if !(h > if wall { -FOOT_M } else { r.margin }) || h > self.high - r.margin || d > self.half - r.margin {
            return false;
        }
        if h > self.wall {
            // (the vault: an ellipse from the walls' tops)
            let (a, b) = ((self.half - r.margin).max(1e-6), (self.high - r.margin - self.wall).max(1e-6));
            let (x, y) = (d / a, (h - self.wall) / b);
            if x * x + y * y > 1.0 {
                return false;
            }
        }
        own.floor_near(p, own_segs).is_some_and(|o| (o - z).abs() <= r.level)
    }

    /// The floor's height at the line's nearest point to p.
    fn floor_near(&self, p: &[f64], segs: &[usize]) -> Option<f64> {
        let mut best: Option<(f64, f64)> = None;
        for &k in segs {
            let w = [self.line[k], self.line[k + 1]];
            let (dx, dy) = (w[1][0] - w[0][0], w[1][1] - w[0][1]);
            let l2 = dx * dx + dy * dy;
            let t = if l2 > 0.0 { (((p[0] - w[0][0]) * dx + (p[1] - w[0][1]) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
            let (ex, ey) = (p[0] - w[0][0] - t * dx, p[1] - w[0][1] - t * dy);
            let d2 = ex * ex + ey * ey;
            if best.is_none_or(|q| d2 < q.0) {
                best = Some((d2, w[0][2] + t * (w[1][2] - w[0][2])));
            }
        }
        best.map(|q| q.1)
    }

    fn bounds(&self) -> [f64; 6] {
        let mut b = [f64::INFINITY, f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        let r = self.half + self.past[0].max(self.past[1]);
        for p in &self.line {
            for c in 0..3 {
                let (lo, hi) = if c < 2 { (r, r) } else { (0.0, self.high) };
                b[c] = b[c].min(p[c] - lo);
                b[c + 3] = b[c + 3].max(p[c] + hi);
            }
        }
        b
    }

    /// Per kept segment its distance from (x, y) in plan.
    fn far(&self, c: &[f64; 3], segs: &[usize]) -> Vec<f64> {
        segs.iter().map(|&k| {
            let (a, b) = (self.line[k], self.line[k + 1]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let l2 = dx * dx + dy * dy;
            let t = if l2 > 0.0 { (((c[0] - a[0]) * dx + (c[1] - a[1]) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
            let (ex, ey) = (c[0] - a[0] - t * dx, c[1] - a[1] - t * dy);
            (ex * ex + ey * ey).sqrt()
        }).collect()
    }
}

/// A room a triangle may stand in, and the segments of its line that can hold a point of it.
#[derive(Clone)]
struct Near<'a> {
    room: &'a Room,
    segs: Vec<usize>,
    bounds: [f64; 6],
}

/// m: added to every reach below, so that rounding never drops a segment that counts
const REACH_SLACK_M: f64 = 1e-6;

impl<'a> Near<'a> {
    fn new(room: &'a Room, bounds: [f64; 6]) -> Self {
        Near { room, segs: (0..room.line.len().saturating_sub(1)).collect(), bounds }
    }

    /// The room for the points of triangle t (rad: its corners' reach round c): None when it can hold none of them. The
    /// answer for each point stays the same: a held point is within `lim` of its nearest segment, and a segment is
    /// left out only when the whole triangle is farther than that from it: out of reach, or past one side of its line
    /// (a wall along its neighbour's, the commonest case).
    fn within(&self, t: &[P5; 3], c: &[f64; 3], rad: f64, r: &Rules) -> Option<Near<'a>> {
        let q = self.room;
        let lim = q.half - r.margin + REACH_SLACK_M;
        let reach = lim + q.past[0].max(q.past[1]) + rad;
        let beside = |k: usize| {
            let (a, b) = (q.line[k], q.line[k + 1]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let l = lim * (dx * dx + dy * dy).sqrt();
            let off = t.map(|p| (p[1] - a[1]) * dx - (p[0] - a[0]) * dy);
            off.iter().all(|v| *v > l) || off.iter().all(|v| *v < -l)
        };
        let far = q.far(c, &self.segs);
        let segs: Vec<usize> = self.segs.iter().zip(&far).filter(|w| *w.1 <= reach && !beside(*w.0)).map(|w| *w.0).collect();
        let at_height = segs.iter().any(|&k| {
            let (a, b) = (q.line[k][2], q.line[k + 1][2]);
            c[2] + rad + REACH_SLACK_M >= a.min(b) - FOOT_M && c[2] - rad - REACH_SLACK_M <= a.max(b) + q.high
        });
        at_height.then_some(Near { room: q, segs, bounds: self.bounds })
    }
}

/// The segments of a tube's own line that can be the nearest to a point within rad of c.
fn own_near(own: &Room, segs: &[usize], c: &[f64; 3], rad: f64) -> Vec<usize> {
    let far = own.far(c, segs);
    let reach = far.iter().copied().fold(f64::INFINITY, f64::min) + 2.0 * rad + REACH_SLACK_M;
    segs.iter().zip(&far).filter(|w| *w.1 <= reach).map(|w| *w.0).collect()
}

/// The lowest and the highest floor of these segments of a room.
fn floors(q: &Room, segs: &[usize]) -> [f64; 2] {
    segs.iter().flat_map(|&k| [q.line[k][2], q.line[k + 1][2]])
        .fold([f64::INFINITY, f64::NEG_INFINITY], |b, z| [b[0].min(z), b[1].max(z)])
}

fn meets(t: &[P5; 3], b: &[f64; 6]) -> bool {
    (0..3).all(|c| t.iter().map(|p| p[c]).fold(f64::INFINITY, f64::min) <= b[c + 3]
                   && t.iter().map(|p| p[c]).fold(f64::NEG_INFINITY, f64::max) >= b[c])
}

/// Is triangle t a wall's?
fn upright(t: &[P5; 3]) -> bool {
    let (u, v) = ([t[1][0] - t[0][0], t[1][1] - t[0][1], t[1][2] - t[0][2]], [t[2][0] - t[0][0], t[2][1] - t[0][1], t[2][2] - t[0][2]]);
    let n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
    n[2] * n[2] < WALL_NZ * WALL_NZ * (n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
}

/// Triangle t of a tube (own) without its parts inside the rooms: Some(pieces) or None when it stays as it is.
fn cut(t: &[P5; 3], own: &Room, own_segs: &[usize], rooms: &[Near], wall: bool, r: &Rules) -> Option<Vec<[P5; 3]>> {
    let mid = [(t[0][0] + t[1][0] + t[2][0]) / 3.0, (t[0][1] + t[1][1] + t[2][1]) / 3.0, (t[0][2] + t[1][2] + t[2][2]) / 3.0];
    let rad = t.iter().map(|p| {
        let d = [p[0] - mid[0], p[1] - mid[1], p[2] - mid[2]];
        (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt()
    }).fold(0.0, f64::max);
    let mut near: Vec<Near> = rooms.iter().filter(|q| meets(t, &q.bounds)).filter_map(|q| q.within(t, &mid, rad, r)).collect();
    if near.is_empty() {
        return None;
    }
    let own_segs = own_near(own, own_segs, &mid, rad);
    // (and a road that crosses at another level all along both pieces: holds() refuses every point)
    let o = floors(own, &own_segs);
    near.retain(|q| {
        let f = floors(q.room, &q.segs);
        f[0] - o[1] <= r.level + REACH_SLACK_M && o[0] - f[1] <= r.level + REACH_SLACK_M
    });
    if near.is_empty() {
        return None;
    }
    let side = |i: usize| -> f64 {
        let (a, b) = (&t[i], &t[(i + 1) % 3]);
        ((a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]) + (a[2] - b[2]) * (a[2] - b[2])).sqrt()
    };
    let l = [side(0), side(1), side(2)];
    let e = if l[0] >= l[1] && l[0] >= l[2] { 0 } else if l[1] >= l[2] { 1 } else { 2 };
    if l[e] <= r.piece {
        // (whole: judged by its middle alone, the pieces of two vaults that cross left a gap of 0.3 m between them, the dark
        // behind them seen through it)
        let gone = near.iter().any(|q| t.iter().all(|p| q.room.holds(p, &q.segs, own, &own_segs, wall, r)));
        return if gone { Some(Vec::new()) } else { None };
    }
    let (a, b, c) = (t[e], t[(e + 1) % 3], t[(e + 2) % 3]);
    let mut m = [0.0; 5];
    for k in 0..5 {
        m[k] = (a[k] + b[k]) / 2.0;
    }
    let halves = [[a, m, c], [m, b, c]];
    let got = [cut(&halves[0], own, &own_segs, &near, wall, r), cut(&halves[1], own, &own_segs, &near, wall, r)];
    if got[0].is_none() && got[1].is_none() {
        return None;
    }
    let mut out = Vec::new();
    for (h, g) in halves.iter().zip(got) {
        match g {
            None => out.push(*h),
            Some(v) => out.extend(v),
        }
    }
    Some(out)
}

/// The mesh (points (x, y, z, u, v), triangles, each one's material and tube, -1 none) with every tube opened where it
/// stands in another room at its level: the same points, the pieces' own after them.
pub fn open_rooms(pts: &[P5], tris: &[[i64; 3]], mat: &[i64], owner: &[i64], rooms: &[Room], tubes: usize, r: &Rules)
                  -> (Vec<P5>, Vec<[i64; 3]>, Vec<i64>) {
    let bounds: Vec<[f64; 6]> = rooms.iter().map(|q| q.bounds()).collect();
    // (per tube the rooms its own box meets)
    let near: Vec<Vec<Near>> = (0..tubes).map(|k| (0..rooms.len()).filter(|&j| j != k
        && (0..3).all(|c| bounds[j][c] <= bounds[k][c + 3] + 5.0 && bounds[j][c + 3] >= bounds[k][c] - 5.0))
        .map(|j| Near::new(&rooms[j], bounds[j])).collect()).collect();
    let all: Vec<Vec<usize>> = rooms[..tubes].iter().map(|q| (0..q.line.len().saturating_sub(1)).collect()).collect();
    let (mut p, mut t, mut m) = (pts.to_vec(), Vec::with_capacity(tris.len()), Vec::with_capacity(tris.len()));
    for ((tri, &mt), &o) in tris.iter().zip(mat).zip(owner) {
        let got = if o >= 0 && (o as usize) < tubes && !near[o as usize].is_empty() {
            let q = [pts[tri[0] as usize], pts[tri[1] as usize], pts[tri[2] as usize]];
            cut(&q, &rooms[o as usize], &all[o as usize], &near[o as usize], upright(&q), r)
        } else {
            None
        };
        match got {
            None => {
                t.push(*tri);
                m.push(mt);
            }
            Some(v) => for q in v {
                let n = p.len() as i64;
                p.extend(q);
                t.push([n, n + 1, n + 2]);
                m.push(mt);
            },
        }
    }
    (p, t, m)
}

/// m: a closing wall is made of strips this wide at most; its foot under the floor; how far past a room's end and
/// outline a strip still counts as inside it (the next tube starts at the very end, the walls stand on the outline).
const STRIP_M: f64 = 0.25;
const END_FOOT_M: f64 = 0.1;
const END_PAST_M: f64 = 1.0;
const END_SLACK_M: f64 = 0.05;
/// m a closing wall reaches past the wall and past the vault it ends on: a tube on a bend is laid a little off its line's
/// straight end, and a slit of 0.2 m from floor to roof stayed open. Well inside a tube's shoulder.
const END_LAP_M: f64 = 0.25;
const END_LAP_UP_M: f64 = 0.1;

/// The height over the floor of a tube's section ((offset, height) from one foot over the vault to the other) at the
/// offset o from its middle; none: open to the sky.
fn roof(sec: &[[f64; 2]], o: f64) -> f64 {
    if sec.is_empty() {
        return f64::INFINITY;
    }
    sec.windows(2).filter(|w| w[0][0].min(w[1][0]) <= o && o <= w[0][0].max(w[1][0]))
        .map(|w| if w[0][0] == w[1][0] { w[0][1].max(w[1][1]) }
             else { w[0][1] + (w[1][1] - w[0][1]) * (o - w[0][0]) / (w[1][0] - w[0][0]) })
        .fold(0.0, f64::max)
}

/// The walls (points (x, y, z, across, up), triangles, seen from both sides) that close tube `own` at an end inside a
/// hill (at: 0 its start, 1 its end) beside and over the tubes it meets there (each a room and its section). A tube ends
/// in a straight cut, so where an arm comes in beside another tube, or two bores' one tube ends before their own go on,
/// the part of the cut that nothing goes on from was open to the void: the strip beside the next tube, and what is
/// over its vault where that is lower or curves in (daylight at the shoulder of Tromso's upper roundabout; where Fort
/// McHenry's bores change their height). None where its middle meets no other room: that end is no joint.
pub fn end_wall(own: (&Room, &[[f64; 2]]), at: usize, rooms: &[(&Room, &[[f64; 2]])], level: f64) -> (Vec<P5>, Vec<[i64; 3]>) {
    let (mut p, mut t) = (Vec::new(), Vec::new());
    let (own, sec) = own;
    let n = own.line.len();
    if n < 2 {
        return (p, t);
    }
    let (e, q) = if at == 0 { (own.line[0], own.line[1]) } else { (own.line[n - 1], own.line[n - 2]) };
    let (dx, dy) = (e[0] - q[0], e[1] - q[1]);
    let l = (dx * dx + dy * dy).sqrt();
    if !(l > 0.0) {
        return (p, t);
    }
    let u = [-dy / l, dx / l];
    let on = |o: f64| [e[0] + o * u[0], e[1] + o * u[1], e[2]];
    // (one that ends here too, the same way on, does not go on from here: two bores' tubes that ended side by side each took
    // the other for the next one, and neither closed the step down to the low arch before them: a band of daylight across
    // Fort McHenry's third bore)
    let past = |r: &Room, start: bool| {
        let m = r.line.len();
        let at = |i: usize| if start { r.line[i] } else { r.line[m - 1 - i] };
        let Some(i) = (1..m).find(|&i| at(i)[0] != at(0)[0] || at(i)[1] != at(0)[1]) else { return END_PAST_M };
        let (rx, ry) = (at(0)[0] - at(i)[0], at(0)[1] - at(i)[1]);
        if rx * dx + ry * dy > 0.5 * l * (rx * rx + ry * ry).sqrt() { -END_SLACK_M } else { END_PAST_M }
    };
    let long: Vec<(Room, Vec<usize>, &[[f64; 2]])> = rooms.iter().map(|(r, s)| (
        Room { line: r.line.clone(), half: r.half, high: r.high, wall: r.wall, past: [past(r, true), past(r, false)] },
        (0..r.line.len().saturating_sub(1)).collect(), *s)).collect();
    // (how high over this tube's floor the others leave it open at o, `slack` past their outlines: NaN beside them all.
    // A floor that lies in another road's tube has no roof of its own: that tube's counts)
    let open = |o: f64, slack: f64| {
        let c = on(o);
        let (mut tube, mut floor) = (f64::NAN, f64::NAN);
        for (r, segs, s) in &long {
            let Some((z, d)) = r.at(&c, segs) else { continue };
            if d > r.half + slack || (z - e[2]).abs() > level {
                continue;
            }
            if s.len() == 1 {
                floor = f64::INFINITY;
            } else {
                tube = tube.max(z - e[2] + roof(s, d.min(r.half)));
            }
        }
        if tube.is_nan() { floor } else { tube }
    };
    if open(0.0, END_SLACK_M).is_nan() {
        return (p, t);
    }
    let top = |o: f64| roof(sec, o.clamp(-own.half, own.half));
    // (the strips' edges, and between two of them where the others' outline runs)
    let k = (2.0 * own.half / STRIP_M).ceil() as usize;
    let mut cuts: Vec<f64> = vec![-own.half];
    for i in 0..k {
        let (a, b) = (cuts[cuts.len() - 1], -own.half + 2.0 * own.half * (i + 1) as f64 / k as f64);
        let (mut lo, mut hi) = (a, b);
        let side = open(a, 0.0).is_nan();
        if side != open(b, 0.0).is_nan() {
            while hi - lo > 1e-4 {
                let m = (lo + hi) / 2.0;
                if open(m, 0.0).is_nan() == side { lo = m } else { hi = m }
            }
            cuts.push((lo + hi) / 2.0);
        }
        cuts.push(b);
    }
    // (per strip its ends and the heights it goes up from there; one beside the others starts under the floor and
    // laps the wall it meets)
    let bare: Vec<bool> = cuts.windows(2).map(|w| open((w[0] + w[1]) / 2.0, 0.0).is_nan()).collect();
    let mut from = 0;
    while from < bare.len() {
        let to = (from..bare.len()).find(|&i| bare[i] != bare[from]).unwrap_or(bare.len());
        if bare[from] && cuts[to] - cuts[from] <= END_SLACK_M {
            from = to;              // (wall on wall)
            continue;
        }
        for i in from..to {
            let (mut a, mut b) = (cuts[i], cuts[i + 1]);
            let (la, lb) = if bare[from] {
                a -= if i == from && from > 0 { END_LAP_M } else { 0.0 };
                b += if i + 1 == to && to < bare.len() { END_LAP_M } else { 0.0 };
                (-END_FOOT_M, -END_FOOT_M)
            } else {
                // (just inside the strip: at its very edge the others may end)
                let inset = 1e-3 * (b - a);
                (open(a + inset, END_SLACK_M), open(b - inset, END_SLACK_M))
            };
            let (ta, tb) = (top(a), top(b));
            if !(la.is_finite() && lb.is_finite()) || (ta - la).max(tb - lb) <= END_SLACK_M {
                continue;
            }
            let lap = if bare[from] { 0.0 } else { END_LAP_UP_M };
            let m = p.len() as i64;
            for (o, h) in [(a, (la - lap).min(ta)), (b, (lb - lap).min(tb)), (b, tb), (a, ta)] {
                let c = on(o);
                p.push([c[0], c[1], c[2] + h, o / 4.0, h / 4.0]);
            }
            t.extend([[m, m + 1, m + 2], [m, m + 2, m + 3], [m, m + 2, m + 1], [m, m + 3, m + 2]]);
        }
        from = to;
    }
    (p, t)
}

/// m: a floor's end this near a tube's cross section still counts there.
const REACH_PAST_M: f64 = 0.5;
/// m: ... and a floor whose height differs less than this from the tube's.
const REACH_DZ_M: f64 = 0.6;

/// How far the floors inside one tube reach to its (left, right) at each of its cross sections: [offset from the axis,
/// height, offset, height], NaN where none does. axis: the tube's line, unit left at each point; half: the tube's half
/// width; floors: (line, half width). A tube round two bores is as wide as both together with a walk along each wall; a
/// bore that leaves it narrows sooner than the tube, and between its floor and the walk there was nothing to stand on (the
/// walk of one such tunnel, 1.2 m wide over 136 m). Pure.
pub fn floor_reach(axis: &[[f64; 3]], left: &[[f64; 2]], half: f64, floors: &[(Vec<[f64; 3]>, f64)]) -> Vec<[f64; 4]> {
    axis.iter().zip(left).map(|(m, u)| {
        let mut out = [f64::NAN; 4];
        let along = |p: &[f64; 3]| (p[0] - m[0]) * u[1] - (p[1] - m[1]) * u[0];
        let off = |p: &[f64; 3]| (p[0] - m[0]) * u[0] + (p[1] - m[1]) * u[1];
        for (line, w) in floors {
            let mut meet = |o: f64, z: f64| {
                if (z - m[2]).abs() > REACH_DZ_M || o.abs() > half {
                    return;
                }
                if !(out[0] >= o + w) {
                    (out[0], out[1]) = (o + w, z);
                }
                if !(out[2] <= o - w) {
                    (out[2], out[3]) = (o - w, z);
                }
            };
            for q in line.windows(2) {
                let (a, b) = (along(&q[0]), along(&q[1]));
                if a * b <= 0.0 && a != b {
                    let t = a / (a - b);
                    meet(off(&q[0]) + t * (off(&q[1]) - off(&q[0])), q[0][2] + t * (q[1][2] - q[0][2]));
                }
            }
            for p in [line.first(), line.last()].into_iter().flatten() {
                if along(p).abs() <= REACH_PAST_M {
                    meet(off(p), p[2]);
                }
            }
        }
        out
    }).collect()
}

/// floor_reach: axis (k, 3), left (k, 2), lines (n, 3) of the floors, starts (f + 1), halves (f): (k, 4).
#[pyfunction]
pub fn tunnel_floor_reach<'py>(py: Python<'py>, axis: PyReadonlyArray2<'py, f64>, left: PyReadonlyArray2<'py, f64>, half: f64,
                               lines: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                               halves: PyReadonlyArray1<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (ax, le, li, hv) = (axis.as_array(), left.as_array(), lines.as_array(), halves.as_array());
    let st: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    if ax.ncols() != 3 || le.ncols() != 2 || li.ncols() != 3 || le.nrows() != ax.nrows() || st.len() != hv.len() + 1
        || st.windows(2).any(|w| w[0] > w[1]) || st.last().is_some_and(|&v| v > li.nrows()) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_floor_reach: the lines do not fit"));
    }
    let p3 = |a: &numpy::ndarray::ArrayView2<'_, f64>, i: usize| [a[[i, 0]], a[[i, 1]], a[[i, 2]]];
    let axis: Vec<[f64; 3]> = (0..ax.nrows()).map(|i| p3(&ax, i)).collect();
    let left: Vec<[f64; 2]> = (0..le.nrows()).map(|i| [le[[i, 0]], le[[i, 1]]]).collect();
    let floors: Vec<(Vec<[f64; 3]>, f64)> = st.windows(2).zip(hv).map(|(w, &h)| ((w[0]..w[1]).map(|i| p3(&li, i)).collect(), h)).collect();
    let rows: Vec<Vec<f64>> = floor_reach(&axis, &left, half, &floors).iter().map(|r| r.to_vec()).collect();
    if rows.is_empty() {
        return Ok(PyArray2::zeros(py, [0, 4], false));
    }
    Ok(PyArray2::from_vec2(py, &rows)?)
}

/// end_wall for each (room, end) in ends: (points (n, 3), triangles (m, 3), uvs (n, 2), the room each triangle closes
/// (m,)). lines, starts, dims as tunnel_open_rooms'; secs (k, 2) with sec_starts (rooms + 1): each room's section, an empty
/// one is open to the sky, a single point is a floor in another road's tube. None: nothing to close.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_end_walls<'py>(py: Python<'py>, lines: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                             dims: PyReadonlyArray2<'py, f64>, secs: PyReadonlyArray2<'py, f64>,
                             sec_starts: PyReadonlyArray1<'py, i64>, ends: PyReadonlyArray2<'py, i64>, level: f64)
                             -> PyResult<Option<Mesh<'py>>> {
    let (li, di, en) = (lines.as_array(), dims.as_array(), ends.as_array());
    let st: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    let bad = |m: &str| pyo3::exceptions::PyValueError::new_err(format!("tunnel_end_walls: {m}"));
    if li.ncols() != 3 || di.ncols() < 3 || di.nrows() + 1 != st.len() || en.ncols() != 2 || st.windows(2).any(|w| w[0] > w[1])
        || st.last().is_some_and(|&v| v > li.nrows()) {
        return Err(bad("the rooms do not fit"));
    }
    let rooms: Vec<Room> = st.windows(2).enumerate().map(|(k, w)| Room {
        line: (w[0]..w[1]).map(|i| [li[[i, 0]], li[[i, 1]], li[[i, 2]]]).collect(),
        half: di[[k, 0]], high: di[[k, 1]], wall: di[[k, 2]], past: [0.0, 0.0],
    }).collect();
    let (se, ss) = (secs.as_array(), sec_starts.as_array());
    let ss: Vec<usize> = ss.iter().map(|&v| v.max(0) as usize).collect();
    if se.ncols() != 2 || ss.len() != st.len() || ss.windows(2).any(|w| w[0] > w[1]) || ss.last().is_some_and(|&v| v > se.nrows()) {
        return Err(bad("the sections do not fit"));
    }
    let secs: Vec<Vec<[f64; 2]>> = ss.windows(2).map(|w| (w[0]..w[1]).map(|i| [se[[i, 0]], se[[i, 1]]]).collect()).collect();
    let (mut p, mut t, mut of) = (Vec::<P5>::new(), Vec::<i64>::new(), Vec::<i64>::new());
    for e in en.rows() {
        let k = usize::try_from(e[0]).ok().filter(|&k| k < rooms.len()).ok_or_else(|| bad("an end of no room"))?;
        let c = if e[1] == 0 { rooms[k].line.first() } else { rooms[k].line.last() };
        let Some(c) = c.copied() else { continue };
        // (the rooms that can reach this end)
        let near: Vec<(&Room, &[[f64; 2]])> = rooms.iter().enumerate().filter(|(j, q)| {
            let (b, r) = (q.bounds(), rooms[k].half + END_PAST_M);
            *j != k && (0..2).all(|x| b[x] <= c[x] + r && b[x + 3] >= c[x] - r)
        }).map(|(j, q)| (q, secs[j].as_slice())).collect();
        let (q, w) = end_wall((&rooms[k], &secs[k]), usize::from(e[1] != 0), &near, level);
        let m = p.len() as i64;
        of.extend(std::iter::repeat_n(k as i64, w.len()));
        p.extend(q);
        t.extend(w.into_iter().flatten().map(|v| v + m));
    }
    if of.is_empty() {
        return Ok(None);
    }
    let err = |e: numpy::ndarray::ShapeError| pyo3::exceptions::PyValueError::new_err(e.to_string());
    let pos = p.iter().flat_map(|q| [q[0], q[1], q[2]]).collect();
    let uv = p.iter().flat_map(|q| [q[3], q[4]]).collect();
    Ok(Some((numpy::ndarray::Array2::from_shape_vec((p.len(), 3), pos).map_err(err)?.into_pyarray(py),
             numpy::ndarray::Array2::from_shape_vec((of.len(), 3), t).map_err(err)?.into_pyarray(py),
             numpy::ndarray::Array2::from_shape_vec((p.len(), 2), uv).map_err(err)?.into_pyarray(py), of.into_pyarray(py))))
}

type Mesh<'py> = (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<i64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i64>>);

/// open_rooms over a tunnel mesh: pos (n, 3), tris (m, 3), uv (n, 2), mat and owner (m,). lines (k, 3) with starts (rooms
/// + 1): each room's floor line, the mesh's tubes (owner's numbers) first, then the lanes in the open; dims (rooms, 5):
/// half, high, wall, past at the start, past at the end; rules: [margin, level, piece]. None: nothing to open.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_open_rooms<'py>(py: Python<'py>, pos: PyReadonlyArray2<'py, f64>, tris: PyReadonlyArray2<'py, i64>,
                              uv: PyReadonlyArray2<'py, f64>, mat: PyReadonlyArray1<'py, i64>, owner: PyReadonlyArray1<'py, i64>,
                              lines: PyReadonlyArray2<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                              dims: PyReadonlyArray2<'py, f64>, tubes: usize, rules: [f64; 3]) -> PyResult<Option<Mesh<'py>>> {
    let (pos, uv, tr, li, di) = (pos.as_array(), uv.as_array(), tris.as_array(), lines.as_array(), dims.as_array());
    let pts: Vec<P5> = (0..pos.nrows()).map(|i| [pos[[i, 0]], pos[[i, 1]], pos[[i, 2]], uv[[i, 0]], uv[[i, 1]]]).collect();
    let tris: Vec<[i64; 3]> = tr.rows().into_iter().map(|q| [q[0], q[1], q[2]]).collect();
    let n = pts.len() as i64;
    if tris.iter().flatten().any(|&v| v < 0 || v >= n) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_open_rooms: a triangle past the points"));
    }
    let st: Vec<usize> = starts.as_array().iter().map(|&v| v.max(0) as usize).collect();
    let rooms: Vec<Room> = st.windows(2).enumerate().map(|(k, w)| Room {
        line: (w[0]..w[1].min(li.nrows())).map(|i| [li[[i, 0]], li[[i, 1]], li[[i, 2]]]).collect(),
        half: di[[k, 0]], high: di[[k, 1]], wall: di[[k, 2]], past: [di[[k, 3]], di[[k, 4]]],
    }).collect();
    let (mat, owner): (Vec<i64>, Vec<i64>) = (mat.as_array().to_vec(), owner.as_array().to_vec());
    let r = Rules { margin: rules[0], level: rules[1], piece: rules[2].max(0.05) };
    let tubes = tubes.min(rooms.len());
    let (p, t, m) = py.detach(|| open_rooms(&pts, &tris, &mat, &owner, &rooms, tubes, &r));
    if p.len() == pts.len() && t.len() == tris.len() {
        return Ok(None);
    }
    let flat = |it: Vec<f64>, c: usize| -> PyResult<Bound<'py, PyArray2<f64>>> {
        let k = it.len() / c;
        Ok(numpy::ndarray::Array2::from_shape_vec((k, c), it).map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?
           .into_pyarray(py))
    };
    let tt = numpy::ndarray::Array2::from_shape_vec((t.len(), 3), t.into_iter().flatten().collect())
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?.into_pyarray(py);
    Ok(Some((flat(p.iter().flat_map(|q| [q[0], q[1], q[2]]).collect(), 3)?, tt,
             flat(p.iter().flat_map(|q| [q[3], q[4]]).collect(), 2)?, m.into_pyarray(py))))
}

#[cfg(test)]
mod tests {
    use super::*;

    const R: Rules = Rules { margin: 0.15, level: 1.0, piece: 0.3 };

    fn room(a: [f64; 3], b: [f64; 3]) -> Room {
        Room { line: vec![a, b], half: 5.0, high: 6.8, wall: 4.6, past: [0.0, 0.0] }
    }

    /// The upright wall along y = side of a tube along x (0..40, floor 0), 4.6 m high: two triangles.
    fn wall(side: f64) -> (Vec<P5>, Vec<[i64; 3]>) {
        (vec![[0.0, side, 0.0, 0.0, 0.0], [40.0, side, 0.0, 40.0, 0.0], [40.0, side, 4.6, 40.0, 4.6], [0.0, side, 4.6, 0.0, 4.6]],
         vec![[0, 1, 2], [0, 2, 3]])
    }

    fn area(p: &[P5], t: &[[i64; 3]]) -> f64 {
        t.iter().map(|q| {
            let (a, b, c) = (p[q[0] as usize], p[q[1] as usize], p[q[2] as usize]);
            ((b[0] - a[0]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[0] - a[0])).abs() / 2.0
        }).sum()
    }

    #[test]
    fn a_bend_at_the_end_does_not_reach_past_it() {
        // (straight north, its last 2 m turned 45 degrees to the left)
        let r = Room { line: vec![[0.0, -20.0, 0.0], [0.0, 0.0, 0.0], [-1.4, 1.4, 0.0]], half: 5.0, high: 6.8, wall: 4.6, past: [0.0; 2] };
        assert!(r.at(&[1.5, 4.5, 1.0], &[0, 1]).is_none());      // (4.7 m from the bend, past the end's cut)
        assert!(r.at(&[2.5, -3.0, 1.0], &[0, 1]).is_some());
        assert!(r.at(&[-1.0, 0.8, 1.0], &[0, 1]).is_some());
        // (a loop that comes back to its start: past its end lies its own start)
        let o = Room { line: vec![[0.0, 0.0, 0.0], [30.0, 0.0, 0.0], [30.0, 30.0, 0.0], [-30.0, 30.0, 0.0], [-30.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
                       half: 5.0, high: 6.8, wall: 4.6, past: [0.0; 2] };
        assert!(o.at(&[1.0, 2.0, 1.0], &[0, 1, 2, 3, 4]).is_some());
    }

    /// room()'s section: 4.6 m upright, a vault of straight pieces to 6.8 m; k times as high.
    fn section(half: f64, k: f64) -> Vec<[f64; 2]> {
        let v = [(1.0, 0.0), (1.0, 4.6), (0.7, 6.1), (0.0, 6.8), (-0.7, 6.1), (-1.0, 4.6), (-1.0, 0.0)];
        v.iter().map(|q| [q.0 * half, q.1 * k]).collect()
    }

    /// The span along y and the area of an end's walls (each seen from both sides).
    fn walls(p: &[P5], t: &[[i64; 3]]) -> (f64, f64, f64) {
        let (lo, hi) = p.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |b, q| (b.0.min(q[1]), b.1.max(q[1])));
        let a: f64 = t.iter().map(|q| {
            let (a, b, c) = (p[q[0] as usize], p[q[1] as usize], p[q[2] as usize]);
            ((b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1])).abs() / 2.0
        }).sum();
        (lo, hi, a / 2.0)
    }

    #[test]
    fn an_arm_beside_a_ring_is_closed_where_nothing_goes_on() {
        // (a tube along x that ends at 0; another across its end reaches to y = 3 only, its vault down to 4.6 m there)
        let sec = section(5.0, 1.0);
        let own = room([-20.0, 0.0, 0.0], [0.0, 0.0, 0.0]);
        let ring = room([-20.0, -2.0, 0.1], [20.0, -2.0, 0.1]);
        let (p, t) = end_wall((&own, &sec), 1, &[(&ring, &sec)], 1.0);
        let (lo, hi, area) = walls(&p, &t);
        // (over the ring's vault from where that is under this one's, y = -0.75; beside it from its wall to this one's)
        assert!(lo > -1.1 && lo < -0.5 && (hi - 5.0).abs() < 1e-9, "{lo} {hi}");
        assert!(p.iter().all(|q| q[0].abs() < 1e-9 && q[2] <= 6.8));
        // every point of this end that the ring's section does not hold has the wall before it
        let at = |y: f64, z: f64| t.iter().any(|q| {
            let w = q.map(|i| p[i as usize]);
            let s = |a: P5, b: P5| (b[1] - a[1]) * (z - a[2]) - (b[2] - a[2]) * (y - a[1]);
            let v = [s(w[0], w[1]), s(w[1], w[2]), s(w[2], w[0])];
            v.iter().all(|x| *x >= -1e-9) || v.iter().all(|x| *x <= 1e-9)
        });
        let mut open = 0;
        for i in 0..200 {
            for j in 0..136 {
                let (y, z) = (-4.99 + 0.05 * i as f64, 0.02 + 0.05 * j as f64);
                if z >= roof(&sec, y) - 1e-3 {
                    continue;
                }
                let held = (y + 2.0).abs() <= 5.0 && z - 0.1 <= roof(&sec, y + 2.0);
                let near = (y + 2.0).abs() <= 4.74 && z - 0.1 <= roof(&sec, y + 2.0) - 0.11;
                assert!(held || at(y, z), "open at {y} {z}");
                assert!(!near || !at(y, z), "a wall in the ring at {y} {z}");
                open += usize::from(!held);
            }
        }
        assert!(area > 0.0025 * open as f64 - 0.2 && area < 0.0025 * open as f64 + 2.5, "{area} {open}");
        // (a tube going straight on: nothing; another at another level or none at all: no joint; into the open: nothing)
        let on = room([0.0, 0.0, 0.0], [20.0, 0.0, 0.0]);
        assert!(end_wall((&own, &sec), 1, &[(&on, &sec)], 1.0).1.is_empty());
        assert!(end_wall((&own, &sec), 1, &[(&on, &[])], 1.0).1.is_empty());
        assert!(end_wall((&own, &sec), 1, &[(&room([-20.0, -2.0, 7.0], [20.0, -2.0, 7.0]), &sec)], 1.0).1.is_empty());
        assert!(end_wall((&own, &sec), 1, &[], 1.0).1.is_empty());
        // (a lower one going on: closed over its vault, not under it; the lower one's own end has nothing to close)
        let (low, small) = (Room { high: 3.4, wall: 2.3, ..room([0.0, 0.0, 0.0], [20.0, 0.0, 0.0]) }, section(5.0, 0.5));
        let (p, t) = end_wall((&own, &sec), 1, &[(&low, &small)], 1.0);
        assert!(!t.is_empty() && p.iter().all(|q| q[2] >= roof(&small, q[1].clamp(-5.0, 5.0)) - 0.101));
        // (so too with the second road's floor in that tube; its floor alone: nothing known to close)
        let floor = [[0.0, 0.0]];
        assert_eq!(end_wall((&own, &sec), 1, &[(&low, &small), (&on, &floor)], 1.0).1.len(), t.len());
        assert!(end_wall((&own, &sec), 1, &[(&on, &floor)], 1.0).1.is_empty());
        assert!(end_wall((&low, &small), 0, &[(&own, &sec)], 1.0).1.is_empty());
        // (a second bore's tube that ends beside it, the low one going on under both: the whole step is closed still; one
        // that goes on past this end is what it was)
        let beside = |x: f64| room([-20.0, 3.0, 0.0], [x, 3.0, 0.0]);
        for x in [-0.4, 0.0, 0.04] {
            let (p, w) = end_wall((&own, &sec), 1, &[(&beside(x), &sec), (&low, &small)], 1.0);
            assert_eq!((w.len(), walls(&p, &w).2), (t.len(), walls(&end_wall((&own, &sec), 1, &[(&low, &small)], 1.0).0, &t).2), "{x}");
        }
        assert!(end_wall((&own, &sec), 1, &[(&beside(20.0), &sec), (&low, &small)], 1.0).1.len() < t.len());
    }

    #[test]
    fn a_branch_opens_the_wall_it_leaves_through() {
        let (p, t) = wall(5.0);
        let rooms = [room([0.0, 0.0, 0.0], [40.0, 0.0, 0.0]), room([20.0, 0.0, 0.0], [20.0, 40.0, 0.0])];
        let (q, u, m) = open_rooms(&p, &t, &[3, 3], &[0, 0], &rooms, 2, &R);
        assert_eq!(u.len(), m.len());
        // 9.7 m of the wall, down to the floor
        let gone = 40.0 * 4.6 - area(&q, &u);
        assert!((gone - 9.7 * 4.6).abs() < 2.5, "{gone}");
        for c in &u {
            let mid = (0..3).map(|k| q[c[k] as usize][0]).sum::<f64>() / 3.0;
            assert!((mid - 20.0).abs() > 4.8, "{mid}");
            // (the texture goes on over the pieces)
            for k in 0..3 {
                assert!((q[c[k] as usize][0] - q[c[k] as usize][3]).abs() < 1e-9);
            }
        }
    }

    #[test]
    fn tubes_apart_at_another_level_or_wall_on_wall_stay() {
        let (p, t) = wall(5.0);
        let own = || room([0.0, 0.0, 0.0], [40.0, 0.0, 0.0]);
        for other in [room([20.0, 12.0, 0.0], [20.0, 40.0, 0.0]), room([20.0, 0.0, 2.0], [20.0, 40.0, 2.0]),
                      room([30.0, 0.0, 0.0], [80.0, 0.0, 0.0])] {
            let (q, u, _) = open_rooms(&p, &t, &[0, 0], &[0, 0], &[own(), other], 2, &R);
            assert_eq!((q.len(), u.len()), (4, 2));
        }
        // what belongs to no tube stays
        let (_, u, _) = open_rooms(&p, &t, &[0, 0], &[-1, -1], &[own(), room([20.0, 0.0, 0.0], [20.0, 40.0, 0.0])], 2, &R);
        assert_eq!(u.len(), 2);
    }

    #[test]
    fn a_floor_stays_where_the_wall_beside_it_goes() {
        // a floor strip 0.1 m over the other room's floor, and the wall standing on it
        let (mut p, mut t) = wall(5.0);
        p.extend([[0.0, 4.0, 0.1, 0.0, 0.0], [40.0, 4.0, 0.1, 0.0, 0.0], [40.0, 5.0, 0.1, 0.0, 0.0], [0.0, 5.0, 0.1, 0.0, 0.0]]);
        t.extend([[4, 5, 6], [4, 6, 7]]);
        let rooms = [room([0.0, 0.0, 0.0], [40.0, 0.0, 0.0]), room([20.0, 0.0, 0.0], [20.0, 40.0, 0.0])];
        let (_, u, m) = open_rooms(&p, &t, &[0, 0, 1, 1], &[0, 0, 0, 0], &rooms, 2, &R);
        assert_eq!(u.iter().zip(&m).filter(|q| *q.1 == 1).count(), 2);
        assert!(m.iter().filter(|v| **v == 0).count() > 2);
    }

    #[test]
    fn a_lane_in_the_open_opens_only_its_own_width() {
        let (p, t) = wall(5.0);
        let lane = Room { half: 2.0, high: 4.5, wall: 4.5, ..room([20.0, 0.0, 0.0], [20.0, 40.0, 0.0]) };
        let (q, u, _) = open_rooms(&p, &t, &[0, 0], &[0, 0], &[room([0.0, 0.0, 0.0], [40.0, 0.0, 0.0]), lane], 1, &R);
        let gone = 40.0 * 4.6 - area(&q, &u);
        assert!((gone - 3.7 * 4.2).abs() < 3.0, "{gone}");
    }
}

#[cfg(test)]
mod reach_tests {
    use super::floor_reach;

    #[test]
    fn the_floors_reach_as_far_as_the_widest_at_the_tubes_level() {
        let axis: Vec<[f64; 3]> = (0..=10).map(|i| [i as f64 * 10.0, 0.0, 5.0]).collect();
        let left = vec![[0.0, 1.0]; 11];
        let line = |y: f64, z: f64, to: f64| vec![[0.0, y, z], [to, y, z]];
        let floors = vec![(line(3.0, 5.1, 100.0), 3.5), (line(-3.0, 5.0, 60.0), 3.0), (line(0.0, 9.0, 100.0), 7.0)];
        let got = floor_reach(&axis, &left, 8.0, &floors);
        assert_eq!(got[0], [6.5, 5.1, -6.0, 5.0]);          // (a road 4 m over them is no floor of this tube)
        assert_eq!(got[6], [6.5, 5.1, -6.0, 5.0]);
        assert_eq!(got[7], [6.5, 5.1, -0.5, 5.1]);          // where the second one has left
        assert!(floor_reach(&axis, &left, 8.0, &[]).iter().flatten().all(|v| v.is_nan()));
    }
}
