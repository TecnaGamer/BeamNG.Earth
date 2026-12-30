//! grading.underpass_offsets: the dips of ground roads under short overpasses, along the roads joined to them (after
//! wyo-backroads' PR #374, whose Python ran a full-graph Dijkstra per crossing: ~15 s of downtown Los Angeles' 36 road
//! tiles before it was limited to the edges a dip reaches).
use crate::dm::Dm;

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap};
use std::f64::consts::PI;

/// roads._EndJoin: points within tol of an earlier one join it (the nearest; the lower index on a tie).
struct Join {
    tol: f64,
    grid: HashMap<(i64, i64), Vec<usize>>,
    pts: Vec<(f64, f64)>,
}

impl Join {
    fn node(&mut self, x: f64, y: f64) -> usize {
        let (gx, gy) = ((x / self.tol).floor() as i64, (y / self.tol).floor() as i64);
        let (mut best, mut bd) = (usize::MAX, self.tol * self.tol);
        for dx in -1..=1 {
            for dy in -1..=1 {
                if let Some(v) = self.grid.get(&(gx + dx, gy + dy)) {
                    for &i in v {
                        let (qx, qy) = self.pts[i];
                        let d = (qx - x).sq() + (qy - y).sq();
                        if d < bd || (d == bd && best != usize::MAX && i < best) {
                            best = i;
                            bd = d;
                        }
                    }
                }
            }
        }
        if best != usize::MAX {
            return best;
        }
        self.pts.push((x, y));
        self.grid.entry((gx, gy)).or_default().push(self.pts.len() - 1);
        self.pts.len() - 1
    }
}

#[derive(PartialEq)]
struct Item(f64, usize);
impl Eq for Item {}
impl Ord for Item {
    fn cmp(&self, o: &Self) -> Ordering {
        o.0.total_cmp(&self.0).then_with(|| o.1.cmp(&self.1))
    }
}
impl PartialOrd for Item {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}

/// Shortest distances along the edges from the seeds, only those up to limit (the rest stay infinite).
pub(crate) fn dijkstra(adj: &[Vec<(usize, f64)>], seeds: &[(usize, f64)], limit: f64, d: &mut [f64], touched: &mut Vec<usize>) {
    dijkstra_by(adj, seeds, limit, d, touched, |dd, _, _, w, _| dd + w)
}

/// The same queue with a caller-supplied step. Bridge chains may have single-precision edge lengths.
pub(crate) fn dijkstra_by<W: Copy>(adj: &[Vec<(usize, W)>], seeds: &[(usize, f64)], limit: f64, d: &mut [f64],
    touched: &mut Vec<usize>, mut step: impl FnMut(f64, usize, usize, W, f64) -> f64) {
    let mut q = BinaryHeap::new();
    for &(n, d0) in seeds {
        if d0 <= limit && d0 < d[n] {
            if d[n].is_infinite() {
                touched.push(n);
            }
            d[n] = d0;
            q.push(Item(d0, n));
        }
    }
    while let Some(Item(dd, u)) = q.pop() {
        if dd > d[u] {
            continue;
        }
        for &(v, w) in &adj[u] {
            let nd = step(dd, u, v, w, d[v]);
            if nd <= limit && nd < d[v] {
                if d[v].is_infinite() {
                    touched.push(v);
                }
                d[v] = nd;
                q.push(Item(nd, v));
            }
        }
    }
}

fn clip01(v: f64) -> f64 {
    v.clamp(0.0, 1.0)
}

/// The rounds a drop is handed on in `through` at most: each road on goes further up the first one's ramp, so it ends
/// by itself well before.
const THROUGH_ROUNDS: usize = 200;
/// m: a drop handed on when it is at least this much deeper than the line's own there.
const THROUGH_MIN_M: f64 = 0.1;
/// ... and from a lowered line at least this share of it: a line in the dip already (its ends joined) keeps its own
/// ramps. Taken a little deeper at such a place, the streets of Vienna's Suedtiroler Platz, 3 m down, got a kink at each.
const THROUGH_SHARE: f64 = 0.5;
/// m between two lines' middles up to which one that leaves a lowered line runs beside it: it lies at that one's height
/// so far (`beside`). Held flat from the fork, a bus lane leaving a service road on that road's ramp ran 0.3 m under it
/// with a step between their lanes, Vienna's Suedtiroler Platz. Only where that one climbs: a side street beside an
/// underpass stays up, on its way to the street at the bridge's end.
const BESIDE_M: f64 = 10.0;
/// ... read every so many m.
const BESIDE_STEP_M: f64 = 2.0;
/// m: a line's point this near a bridge's end or a tunnel's mouth is at it (`held_at`).
const PIN_M: f64 = 1.0;
/// m either side of a lowered road's middle where a line through it lies at its height, whatever its bridge near by.
const PIN_CORE_M: f64 = 6.0;
/// m per m: how steeply at most a line that follows leaves a held line it meets (`through`).
const HELD_GRADE: f64 = 0.15;

/// A drop taken from a lowered line: where (the arc on this one), how deep that line lies, and the metres of road from it
/// to there. way: 1 it holds for the arcs from there up, -1 down, 0 both ways. by:
/// the lowered line it runs beside there, and the arc on that one.
#[derive(Clone, Copy)]
struct Taken {
    arc: f64,
    deep: f64,
    far: f64,
    way: f64,
    by: Option<(usize, f64)>,
}

type Side = (f64, f64, f64, f64);

/// What a line takes from the lowered ones it meets, and where it meets a line that is held, that one's own drop there:
/// held = [(arc, m, m per m)]: how steeply at most it leaves that, NaN where it does not count (`give_way`). beside: the stretches it runs beside a lowered line, that one's drops there
/// (which, [(arc, m, metres of road from it: Taken.far, the arc on that one)]), arcs rising.
#[derive(Default)]
struct Follow {
    at: Vec<Taken>,
    beside: Vec<(usize, Vec<Side>)>,
    held: Vec<Held>,
}

type Held = (f64, f64, f64);

/// A drop c, d metres of road on from where it is taken: held for flat m, then a cosine ramp back up whose steepest grade
/// is grade. By the way from the lowered road, over however many roads: each road's end lies at the height of the next
/// one's, and the last of it is where one road's ramp would end.
fn ramp(c: f64, d: f64, flat: f64, grade: f64) -> f64 {
    c * 0.5 * (1.0 + (PI * clip01((d - flat) / (c * PI / (2.0 * grade)).max(1e-9))).dcos())
}

/// The drop at arc s of a line that follows f, as another line takes it there (its arc still s); at a held line's not
/// under that one.
fn followed_from(f: &Follow, s: f64, flat: f64, grade: f64) -> (f64, Taken) {
    let mut best = (0.0f64, Taken { arc: s, deep: 0.0, far: 0.0, way: 0.0, by: None });
    for (m, b) in &f.beside {
        let k = b.partition_point(|q| q.0 < s);
        let (v, far, on) = if k < b.len() && b[k].0 == s {
            (b[k].1, b[k].2, b[k].3)
        } else if k == 0 || k == b.len() {
            continue;
        } else {
            let ((s0, v0, f0, o0), (s1, v1, f1, o1)) = (b[k - 1], b[k]);
            let t = (s - s0) / (s1 - s0);
            (v0 + (v1 - v0) * t, f0 + (f1 - f0) * t, o0 + (o1 - o0) * t)
        };
        if v > best.0 {
            best = (v, Taken { arc: s, deep: v, far, way: 0.0, by: Some((*m, on)) });
        }
    }
    for t in &f.at {
        if t.way * (s - t.arc) < 0.0 {
            continue;
        }
        let far = t.far + (s - t.arc).abs();
        let mut v = ramp(t.deep, far, flat, grade);
        let mut on = Taken { arc: s, deep: t.deep, far, way: 0.0, by: None };
        // (not on past a held line: come up to that one's height it went straight back down behind it)
        for &(s0, c, grade) in &f.held {
            if !grade.is_nan() && c < v && (s0 - t.arc) * (s - s0) > 0.0 {
                v = c;
                on = Taken { deep: c, far: 0.0, ..on };
            }
        }
        if v > best.0 {
            best = (v, on);
        }
    }
    let cap = f.held.iter().fold(f64::INFINITY, |cap, &(s0, c, grade)| cap.min(c + grade * (s - s0).abs()));
    if cap < best.0 {
        // (as far up the ramp as the held line leaves of it)
        let c = best.1.deep;
        let u = (2.0 * cap / c - 1.0).clamp(-1.0, 1.0).dacos() / PI;
        best = (cap, Taken { arc: s, deep: c, far: flat + u * (c * PI / (2.0 * grade)), way: 0.0, by: None });
    }
    best
}

fn followed(f: &Follow, s: f64, flat: f64, grade: f64) -> f64 {
    followed_from(f, s, flat, grade).0
}

/// The point of a line (its points, their arcs) nearest to p: (squared distance, arc).
fn nearest(pts: &[(f64, f64)], arc: &[f64], p: (f64, f64)) -> (f64, f64) {
    let mut best = (f64::INFINITY, 0.0);
    for (k, w) in pts.windows(2).enumerate() {
        let ((ax, ay), (bx, by)) = (w[0], w[1]);
        let (abx, aby) = (bx - ax, by - ay);
        let t = clip01(((p.0 - ax) * abx + (p.1 - ay) * aby) / (abx * abx + aby * aby).max(1e-12));
        let d = (ax + t * abx - p.0).sq() + (ay + t * aby - p.1).sq();
        if d < best.0 {
            best = (d, arc[k] + t * (arc[k + 1] - arc[k]));
        }
    }
    best
}

/// The point at arc s of a line.
fn point_at(pts: &[(f64, f64)], arc: &[f64], s: f64) -> (f64, f64) {
    let k = arc.partition_point(|&a| a <= s).clamp(1, pts.len() - 1);
    let t = clip01((s - arc[k - 1]) / (arc[k] - arc[k - 1]).max(1e-12));
    (pts[k - 1].0 + t * (pts[k].0 - pts[k - 1].0), pts[k - 1].1 + t * (pts[k].1 - pts[k - 1].1))
}

/// What a line (l: its points, their arcs) that leaves a lowered one (m, line by) takes of it from t's place going up
/// (way 1) or down (-1) its arcs, c deep there: m's own drop beside it while m climbs and runs within BESIDE_M (not past
/// m's end: the line going on there tells; not past a held one, at the arcs stops), then its own ramp on from there. Off a
/// road it crosses that is the drop at the crossing, held for flat m from it; off one it forks from that road's ramp up,
/// as long as the pavements may touch.
fn beside(
    l: (&[(f64, f64)], &[f64]),
    m: (&[(f64, f64)], &[f64]),
    (c, t, way): (f64, &Taken, f64),
    stops: &[Held],
    own: &mut impl FnMut(usize, f64) -> f64,
    flat: f64,
) -> (Vec<Side>, Taken) {
    let (by, sm) = t.by.unwrap_or((usize::MAX, 0.0));
    let (len, mend) = (l.1[l.1.len() - 1], m.1[m.1.len() - 1]);
    let mut run = vec![(t.arc, c, t.far, sm)];
    loop {
        let (at, v, _, _) = run[run.len() - 1];
        let next = (at + way * BESIDE_STEP_M).max(0.0).min(len);
        if next == at || stops.iter().any(|h| (h.0 - t.arc) * way > 0.0 && (h.0 - next) * way <= 0.0) {
            break;
        }
        let (d, near) = nearest(m.0, m.1, point_at(l.0, l.1, next));
        if d > BESIDE_M * BESIDE_M || ((near <= 0.0 || near >= mend) && near != sm) {
            break;
        }
        let drop = own(by, near);
        if drop > v + 1e-9 {
            break;
        }
        // (the way it went on its own, not along with the lowered line, is the way off that)
        let far = (t.far + (next - t.arc).abs() - (near - sm).abs()).clamp(0.0, flat);
        run.push((next, drop.max(v - HELD_GRADE * (next - at).abs()), far, near));
    }
    let (arc, deep, far, _) = run[run.len() - 1];
    if way < 0.0 {
        run.reverse();
    }
    (run, Taken { arc, deep, far, way, by: None })
}

/// Do two boxes (x0, y0, x1, y1) come within tol of each other?
fn meets(a: &[f64; 4], b: &[f64; 4], tol: f64) -> bool {
    a[0] <= b[2] + tol && b[0] <= a[2] + tol && a[1] <= b[3] + tol && b[1] <= a[3] + tol
}

/// Has the line a point of its own at p (half of tol)?
fn shares(pts: &[(f64, f64)], p: (f64, f64), tol: f64) -> bool {
    pts.iter().any(|q| (q.0 - p.0).sq() + (q.1 - p.1).sq() <= 0.25 * tol * tol)
}

/// Where line l meets the held ones, and how deep each lies there itself, and where it has a point at one of pins, its own
/// drop there: Follow.held.
fn held_at(
    pts: &[Vec<(f64, f64)>],
    arcs: &[Vec<f64>],
    boxes: &[[f64; 4]],
    hold: &[bool],
    l: usize,
    pins: &[(f64, f64)],
    own: &mut impl FnMut(usize, f64) -> f64,
    tol: f64,
) -> (Vec<Held>, usize) {
    let mut held = Vec::new();
    // (a bridge's end or a tunnel's mouth stands at the height the road meets it at: no drop of another road's there)
    let b = &boxes[l];
    for p in pins.iter().filter(|p| meets(b, &[p.0, p.1, p.0, p.1], PIN_M)) {
        for (k, q) in pts[l].iter().enumerate() {
            if (q.0 - p.0).sq() + (q.1 - p.1).sq() <= PIN_M * PIN_M {
                held.push((arcs[l][k], own(l, arcs[l][k]), HELD_GRADE));
            }
        }
    }
    let pinned = held.len();
    for h in (0..pts.len()).filter(|&h| hold[h] && pts[h].len() > 1 && meets(&boxes[l], &boxes[h], tol)) {
        for (k, &p) in pts[l].iter().enumerate() {
            let (d, sh) = nearest(&pts[h], &arcs[h], p);
            if d <= tol * tol && (k == 0 || k + 1 == pts[l].len() || shares(&pts[h], p, tol)) {
                held.push((arcs[l][k], own(h, sh), HELD_GRADE));
            }
        }
        for (p, sh) in [(pts[h][0], 0.0), (pts[h][pts[h].len() - 1], arcs[h][arcs[h].len() - 1])] {
            let (d, s) = nearest(&pts[l], &arcs[l], p);
            if d <= tol * tol {
                held.push((s, own(h, sh), HELD_GRADE));
            }
        }
    }
    (held, pinned)
}

/// The pins among a line's held places (`held_at`'s first ones) where it meets a lowered road at arc s, c deep: the road's
/// lanes come first. A pin on the road itself (tol) does not count, or the line stood as a bank across it; one near it is
/// left as steeply as it takes to be c deep PIN_CORE_M from the road's middle (half the way to a nearer pin).
fn give_way(pins: &mut [Held], s: f64, c: f64, tol: f64) {
    for (s0, own, grade) in pins {
        let room = (s - *s0).abs();
        *grade = if room <= tol || grade.is_nan() { f64::NAN } else { grade.max((c - *own) / (room - PIN_CORE_M.min(0.5 * room))) };
    }
}

/// {line: Follow}: the drops lines take where they meet a lowered one other than end to end. The dips' graph joins
/// ends alone, so a road through a junction with its middle kept its height there and lay as a bank across the lowered
/// one (a driveway 1.8 m over the road under Hospental's bridge, 46.62053 8.57108). They meet at an end of either within
/// tol of the other, or at a point both have within tol where they cross (the map's own junction: roads crossing with no
/// common point are one over the other). A road that follows hands its drop on the same way, by the metres of road from the lowered one. hold: lines
/// that never follow; one that follows comes back up to a held line it meets (HELD_GRADE). The lowered lines' own dips stay as they are.
fn through(
    pts: &[Vec<(f64, f64)>],
    hold: &[bool],
    pins: &[(f64, f64)],
    lowered: Vec<usize>,
    own: &mut impl FnMut(usize, f64) -> f64,
    tol: f64,
    flat: f64,
    grade: f64,
) -> HashMap<usize, Follow> {
    let arcs: Vec<Vec<f64>> = pts
        .iter()
        .map(|p| {
            let mut arc = vec![0.0];
            for w in p.windows(2) {
                arc.push(arc.last().unwrap() + (w[1].0 - w[0].0).dhypot(w[1].1 - w[0].1));
            }
            arc
        })
        .collect();
    let boxes: Vec<[f64; 4]> = pts
        .iter()
        .map(|p| {
            p.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY], |b, q| {
                [b[0].min(q.0), b[1].min(q.1), b[2].max(q.0), b[3].max(q.1)]
            })
        })
        .collect();
    let mut follow: HashMap<usize, Follow> = HashMap::new();
    let mut held: HashMap<usize, (Vec<Held>, usize)> = HashMap::new();
    // (line, the arc on it, m): where a line meets a lowered one, for its pins
    let mut met: Vec<(usize, f64, f64)> = Vec::new();
    let mut from = lowered;
    for round in 0..THROUGH_ROUNDS {
        let mut new: Vec<(usize, Taken)> = Vec::new();
        // (line, arc it leaves the lowered one at, that one, its stretch beside that, its ramp from there on)
        let mut leave: Vec<(usize, f64, usize, Vec<Side>, Taken)> = Vec::new();
        // (line, arc, the lowered one it runs beside from there, m, ..)
        let mut off: Vec<(usize, f64, usize, f64, Taken)> = Vec::new();
        for &m in &from {
            if pts[m].len() < 2 {
                continue;
            }
            let (a, z) = (pts[m][0], pts[m][pts[m].len() - 1]);
            for l in 0..pts.len() {
                let bm = &boxes[m];
                if l == m || hold[l] || pts[l].len() < 2 || !meets(&boxes[l], bm, tol) {
                    continue;
                }
                let mut meet: Vec<(f64, f64)> = Vec::new(); // (arc on l, arc on m)
                for (p, sm) in [(a, 0.0), (z, arcs[m][arcs[m].len() - 1])] {
                    let (d, s) = nearest(&pts[l], &arcs[l], p);
                    if d <= tol * tol {
                        meet.push((s, sm));
                    }
                }
                for (k, &p) in pts[l].iter().enumerate() {
                    if p.0 < bm[0] - tol || p.0 > bm[2] + tol || p.1 < bm[1] - tol || p.1 > bm[3] + tol {
                        continue;
                    }
                    let (d, s) = nearest(&pts[m], &arcs[m], p);
                    let end = k == 0 || k + 1 == pts[l].len();
                    // (l's middle on m's: only where m has a point there too)
                    if d <= tol * tol && (end || shares(&pts[m], p, tol)) {
                        meet.push((arcs[l][k], s));
                    }
                }
                for (s, sm) in meet {
                    // (a lowered line's own drop, then what the ones that follow took: every line joined to those goes
                    // along, at half their depth they stood up to 1.5 m over the end)
                    let (c, t, more) = if round == 0 {
                        let c = own(m, sm);
                        let t = Taken { arc: sm, deep: c, far: 0.0, way: 0.0, by: Some((m, sm)) };
                        (c, t, THROUGH_MIN_M.max(THROUGH_SHARE * c))
                    } else if let Some(f) = follow.get(&m) {
                        let (c, t) = followed_from(f, sm, flat, grade);
                        (c, t, THROUGH_MIN_M)
                    } else {
                        continue;
                    };
                    if c > more && c > own(l, s).max(follow.get(&l).map_or(0.0, |f| followed(f, s, flat, grade))) + more {
                        let t = Taken { arc: s, ..t };
                        met.push((l, s, c));
                        // (beside the lowered road still, also where one that left it goes on as another line)
                        match t.by {
                            Some((by, _)) => off.push((l, s, by, c, t)),
                            None => new.push((l, t)),
                        }
                    }
                }
            }
        }
        for &(l, s, by, c, t) in &off {
            let (stops, pinned) = held.entry(l).or_insert_with(|| held_at(pts, &arcs, &boxes, hold, l, pins, own, tol));
            // (not at a pin on a lowered road itself (`give_way`): the same ones for all the places it meets them at, or
            // the stretches of two close by left a gap between them)
            let stops: Vec<Held> = stops.iter().enumerate()
                .filter(|(k, h)| k >= pinned || !met.iter().any(|m| m.0 == l && (h.0 - m.1).abs() <= tol))
                .map(|(_, h)| *h).collect();
            for way in [-1.0, 1.0] {
                let (run, t) = beside((&pts[l], &arcs[l]), (&pts[by], &arcs[by]), (c, &t, way), &stops, own, flat);
                leave.push((l, s, by, run, t));
            }
        }
        // (one lowered road in several pieces, equally deep there: each way the piece the line runs beside the longest. Two
        // roads of their own depths both count, or the line went one way at the one's and the other way at the other's)
        let mut runs: Vec<Option<(usize, Vec<Side>)>> = vec![None; new.len()];
        for k in 0..leave.len() {
            let (l, s, by, run, t) = &leave[k];
            let long = |t: &Taken, s: f64| (t.arc - s).abs();
            let deep = |run: &[Side], way: f64| if way > 0.0 { run[0].1 } else { run[run.len() - 1].1 };
            let worse = leave.iter().enumerate().any(|(j, (l2, s2, _, run2, t2))| {
                l2 == l && t2.way == t.way && (s2 - s).abs() <= tol && j != k
                    && (deep(run2, t.way) - deep(run, t.way)).abs() <= THROUGH_MIN_M && {
                    let (a, b) = (long(t2, *s2), long(t, *s));
                    a > b || (a == b && j < k)
                }
            });
            if !worse {
                new.push((*l, *t));
                runs.push(Some((*by, run.clone())));
            }
        }
        if new.is_empty() {
            break;
        }
        from = new.iter().map(|n| n.0).collect();
        from.sort_unstable();
        from.dedup();
        for (k, (l, t)) in new.into_iter().enumerate() {
            if !follow.contains_key(&l) {
                let held = held.entry(l).or_insert_with(|| held_at(pts, &arcs, &boxes, hold, l, pins, own, tol)).0.clone();
                follow.insert(l, Follow { held, ..Follow::default() });
            }
            let f = follow.entry(l).or_default();
            f.at.push(t);
            if let Some(run) = runs[k].take() {
                f.beside.push(run);
            }
        }
        for (l, s, c) in met.drain(..) {
            if let (Some(f), Some((_, pinned))) = (follow.get_mut(&l), held.get(&l)) {
                give_way(&mut f.held[..*pinned], s, c, tol);
            }
        }
    }
    follow
}

enum Req {
    // a part joined to nothing: grading.under_dip's ramps, made shorter (up to max_grade) to end inside it
    Alone { sc: f64, depth: f64, r0: f64, r1: f64 },
    // a dip spreading along the joined roads: distances from the crossing to the nodes it reaches
    Joined { part: usize, sc: f64, depth: f64, run: f64, dist: HashMap<usize, f64> },
}

/// Offsets (m, <= 0) of points along ground road lines for the requirements (line, arc m, depth m) of the
/// overpasses they cross under.
/// - The lines (xy, cut by starts) join where their end points are within tol of each other.
/// - A requirement on a line joined to nothing: flat for flat m either side of the crossing, then a cosine ramp
///   back up whose steepest grade is grade, made steeper (up to max_grade) to end inside the line, or less deep
///   (to what fits; none under 0.3 m).
/// - Else the dip runs along the joined lines by distance through the junctions: flat, then a cosine ramp at half
///   grade, easing to 0 towards a loose end (a node of one line).
/// - Several dips: the 8-norm of their depths, capped at max_drop.
/// - At a junction of 3+ lines (no loose end within jflat + jfade, no crossing within jflat + jfade + flat): every
///   line there takes the deepest drop within jflat of it, blended back over jfade (smoothstep).
/// - With prm's 8th value (grade_through > 0): a line that goes on THROUGH a place where another line is lowered (its
///   middle, or an end no join took) takes that line's drop there: `through`. hold: 1 per line that never does; pins (k, 2): the bridges' ends
///   and tunnels' mouths, where none does.
/// The queries (qxy, qline) are points on those lines: each is placed at the nearest point of its line.
/// prm: [flat, grade, max_grade, max_drop, jflat, jfade, tol(, grade_through)]. req may carry a 4th column: that dip's own grade in
/// place of grade (at most grade, at least depth * grade / max_drop; 0 or NaN: grade); a joined dip on its own grade
/// ends before the nearest junction it reaches (never shorter than at grade). Pure and deterministic for a given input
/// order.
#[pyfunction]
#[pyo3(signature = (xy, starts, req, qxy, qline, prm, hold=None, pins=None))]
#[allow(clippy::too_many_arguments)]
pub fn underpass_offsets<'py>(
    py: Python<'py>,
    xy: PyReadonlyArray2<'py, f64>,
    starts: PyReadonlyArray1<'py, i64>,
    req: PyReadonlyArray2<'py, f64>,
    qxy: PyReadonlyArray2<'py, f64>,
    qline: PyReadonlyArray1<'py, i64>,
    prm: PyReadonlyArray1<'py, f64>,
    hold: Option<PyReadonlyArray1<'py, u8>>,
    pins: Option<PyReadonlyArray2<'py, f64>>,
) -> Bound<'py, PyArray1<f64>> {
    let (xy, starts, req, qxy, qline, prm) =
        (xy.as_array(), starts.as_array(), req.as_array(), qxy.as_array(), qline.as_array(), prm.as_array());
    let (flat, grade, max_grade, max_drop, jflat, jfade, tol) = (prm[0], prm[1], prm[2], prm[3], prm[4], prm[5], prm[6]);
    let nl = starts.len().saturating_sub(1);
    let nq = qline.len();
    let mut out = vec![0.0f64; nq];
    if nl == 0 || req.shape()[0] == 0 {
        return out.into_pyarray(py);
    }
    let rng = |l: usize| starts[l] as usize..starts[l + 1] as usize;
    let len: Vec<f64> = (0..nl)
        .map(|l| {
            let r = rng(l);
            (r.start + 1..r.end).map(|k| (xy[[k, 0]] - xy[[k - 1, 0]]).dhypot(xy[[k, 1]] - xy[[k - 1, 1]])).sum()
        })
        .collect();
    // the graph: nodes at the joined end points, an edge per line
    let mut join = Join { tol, grid: HashMap::new(), pts: Vec::new() };
    let mut ends = Vec::with_capacity(nl);
    for l in 0..nl {
        let r = rng(l);
        if r.is_empty() {
            ends.push((usize::MAX, usize::MAX));
            continue;
        }
        let a = join.node(xy[[r.start, 0]], xy[[r.start, 1]]);
        let b = join.node(xy[[r.end - 1, 0]], xy[[r.end - 1, 1]]);
        ends.push((a, b));
    }
    let nn = join.pts.len();
    let mut adj: Vec<Vec<(usize, f64)>> = vec![Vec::new(); nn];
    let mut inc: Vec<Vec<usize>> = vec![Vec::new(); nn];
    let mut degree = vec![0usize; nn];
    for (l, &(a, b)) in ends.iter().enumerate() {
        if a == usize::MAX {
            continue;
        }
        adj[a].push((b, len[l]));
        adj[b].push((a, len[l]));
        inc[a].push(l);
        inc[b].push(l);
        degree[a] += 1;
        degree[b] += 1;
    }
    let max_run = max_drop * PI / grade;
    let mut buf = vec![f64::INFINITY; nn];
    let mut touched = Vec::new();
    // distance to the nearest loose end (only up to the longest ramp: past it a ramp never eases)
    let loose: Vec<(usize, f64)> = (0..nn).filter(|&n| degree[n] == 1).map(|n| (n, 0.0)).collect();
    let mut terminal = vec![f64::INFINITY; nn];
    dijkstra(&adj, &loose, flat + max_run + 1.0, &mut terminal, &mut touched);
    touched.clear();
    let jreach = jflat + jfade + flat;
    let mut source = vec![f64::INFINITY; nn];
    let mut reqs: Vec<Req> = Vec::new();
    let mut by_line: HashMap<usize, Vec<usize>> = HashMap::new();
    for r in 0..req.shape()[0] {
        let (part, sc, depth) = (req[[r, 0]] as usize, req[[r, 1]], req[[r, 2]]);
        if part >= nl || ends[part].0 == usize::MAX || !(depth > 0.0) {
            continue;
        }
        let (a, b) = ends[part];
        let ll = len[part];
        // (a 4th column: this dip's own ramp grade, gentler than grade for a fast road (grading.UNDER_SPEED), never so
        // gentle that its ramp outruns max_drop's at grade: every dip still ends within max_run)
        let own = req.shape()[1] > 3 && req[[r, 3]] > 0.0;
        let run0 = depth * PI / grade;
        let grade = if own { req[[r, 3]].min(grade).max(depth * grade / max_drop) } else { grade };
        let mut run = depth * PI / grade;
        let limit = (flat + run + 1.0).max(jreach + 1.0);
        dijkstra(&adj, &[(a, sc), (b, ll - sc)], limit, &mut buf, &mut touched);
        let mut dist = HashMap::with_capacity(touched.len());
        for &n in &touched {
            source[n] = source[n].min(buf[n]);
            dist.insert(n, buf[n]);
            buf[n] = f64::INFINITY;
        }
        touched.clear();
        if degree[a] == 1 && degree[b] == 1 {
            let room = [sc, ll - sc];
            let runs = |depth: f64| -> Option<(f64, f64)> {
                let run = depth * PI / (2.0 * grade);
                let mut rr = [0.0; 2];
                for (k, r) in room.iter().enumerate() {
                    let avail = r - flat;
                    if avail >= run {
                        rr[k] = run;
                    } else if avail > 0.0 && depth * PI / (2.0 * avail) <= max_grade {
                        rr[k] = avail;
                    } else {
                        return None;
                    }
                }
                Some((rr[0], rr[1]))
            };
            let got = match runs(depth) {
                Some(rr) => Some((depth, rr)),
                None => {
                    let fit = (room[0].min(room[1]) - flat).max(0.0) * 2.0 * max_grade / PI;
                    if fit < 0.3 {
                        None
                    } else {
                        runs(depth.min(fit)).map(|rr| (depth.min(fit), rr))
                    }
                }
            };
            if let Some((d, (r0, r1))) = got {
                by_line.entry(part).or_default().push(reqs.len());
                reqs.push(Req::Alone { sc, depth: d, r0, r1 });
            }
            continue;
        }
        if own {
            // (a longer ramp ends jflat before the nearest junction (3+ lines) it would reach, never shorter than the dip at
            // grade had: the roads joining there get no more of it than before. Run on through a junction, a trunk's
            // 1 m dip, 52 -> 208 m long, put a drop on a slip road 75 m on, blended back over jfade: a crest on it)
            #[allow(clippy::iter_over_hash_type, clippy::disallowed_methods)] // (a minimum: the order does not matter)
            let jd = dist.iter().filter(|(n, _)| degree[**n] > 2).map(|(_, d)| *d).fold(f64::INFINITY, f64::min);
            run = run.min((jd - flat - jflat).max(run0));      // (and clear of its common drop's reach)
        }
        let mut lines: Vec<usize> = vec![part];
        #[allow(clippy::iter_over_hash_type)] // hash order: the lines are sorted and deduplicated after
        for (&n, &d) in &dist {
            if d < flat + run + 1.0 {
                lines.extend(inc[n].iter().copied());
            }
        }
        lines.sort_unstable();
        lines.dedup();
        for l in lines {
            by_line.entry(l).or_default().push(reqs.len());
        }
        reqs.push(Req::Joined { part, sc, depth, run, dist });
    }
    let base = |l: usize, s: f64| -> f64 {
        let Some(rs) = by_line.get(&l) else { return 0.0 };
        let (ea, eb) = ends[l];
        let ll = len[l];
        let mut power = 0.0f64;
        for &r in rs {
            match &reqs[r] {
                Req::Alone { sc, depth, r0, r1 } => {
                    let d = s - sc;
                    let rr = if d < 0.0 { *r0 } else { *r1 };
                    let u = clip01((d.abs() - flat) / rr.max(1e-9));
                    power += (depth * 0.5 * (1.0 + (PI * u).dcos())).sq().sq().sq();
                }
                Req::Joined { part, sc, depth, run, dist } => {
                    let da = dist.get(&ea).copied().unwrap_or(f64::INFINITY);
                    let db = dist.get(&eb).copied().unwrap_or(f64::INFINITY);
                    let mut d = (da + s).min(db + ll - s);
                    if l == *part {
                        d = d.min((s - sc).abs());
                    }
                    let u = clip01((d - flat) / run.max(1e-9));
                    let mut drop = depth * 0.5 * (1.0 + (PI * u).dcos());
                    let room = (terminal[ea] + s).min(terminal[eb] + ll - s);
                    let v = clip01(room / run.max(1e-9));
                    drop = drop.min(depth * 0.5 * (1.0 - (PI * v).dcos()));
                    power += drop.sq().sq().sq();
                }
            }
        }
        power.dpowf(1.0 / 8.0).min(max_drop)
    };
    // the junctions' common drops (made when a query needs one)
    let mut common: HashMap<usize, f64> = HashMap::new();
    let mut common_of = |n: usize| -> f64 {
        if let Some(&c) = common.get(&n) {
            return c;
        }
        let mut c = 0.0f64;
        for &l in &inc[n] {
            let ll = len[l];
            for (end, at) in [(ends[l].0, true), (ends[l].1, false)] {
                if end != n {
                    continue;
                }
                for t in 0..=(jflat.floor() as i64) {
                    let t = (t as f64).min(ll);
                    c = c.max(base(l, if at { t } else { ll - t }));
                }
            }
        }
        common.insert(n, c);
        c
    };
    let joint = |n: usize| degree[n] > 2 && terminal[n] > jflat + jfade && source[n] > jreach;
    // a line's own drop: its dips and its junctions' common ones
    let mut own_drop = |l: usize, s: f64| -> f64 {
        let (ea, eb) = ends[l];
        let mut nodes = [(ea, true), (eb, false)];
        nodes.sort_by_key(|&(n, at)| (n, !at));
        let mut drop = base(l, s);
        for (n, at) in nodes {
            if joint(n) {
                let u = clip01(((if at { s } else { len[l] - s }) - jflat) / jfade);
                let blend = u * u * (3.0 - 2.0 * u);
                drop = common_of(n) * (1.0 - blend) + drop * blend;
            }
        }
        drop
    };
    let grade_through = if prm.len() > 7 { prm[7] } else { 0.0 };
    let follow = if grade_through > 0.0 {
        let pts: Vec<Vec<(f64, f64)>> = (0..nl).map(|l| rng(l).map(|k| (xy[[k, 0]], xy[[k, 1]])).collect()).collect();
        let hold: Vec<bool> = match &hold {
            Some(h) => h.as_array().iter().map(|&v| v != 0).collect(),
            None => vec![false; nl],
        };
        // (the lines a dip or a junction's common drop reaches)
        #[allow(clippy::iter_over_hash_type)] // hash order: sorted and deduplicated after
        let mut lowered: Vec<usize> = by_line.keys().copied().collect();
        for l in lowered.clone() {
            lowered.extend(inc[ends[l].0].iter().chain(&inc[ends[l].1]).copied());
        }
        lowered.sort_unstable();
        lowered.dedup();
        let pins: Vec<(f64, f64)> = pins.map_or(Vec::new(), |p| p.as_array().rows().into_iter().map(|r| (r[0], r[1])).collect());
        through(&pts, &hold, &pins, lowered, &mut own_drop, tol, jflat, grade_through)
    } else {
        HashMap::new()
    };
    // the queries, line by line
    let mut order: Vec<usize> = (0..nq).collect();
    order.sort_by_key(|&q| qline[q]);
    let mut k = 0;
    while k < nq {
        let l = qline[order[k]];
        let mut e = k;
        while e < nq && qline[order[e]] == l {
            e += 1;
        }
        if l < 0 || l as usize >= nl || ends[l as usize].0 == usize::MAX {
            k = e;
            continue;
        }
        let l = l as usize;
        let (ea, eb) = ends[l];
        let mut nodes: Vec<(usize, bool)> = vec![(ea, true), (eb, false)];
        nodes.sort_by_key(|&(n, at)| (n, !at));
        let joints: Vec<(bool, f64)> =
            nodes.iter().filter(|&&(n, _)| joint(n)).map(|&(n, at)| (at, common_of(n))).collect();
        let fol = follow.get(&l);
        if fol.is_none() && !by_line.contains_key(&l) && joints.iter().all(|&(_, c)| c <= 0.0) {
            k = e;
            continue;
        }
        let r = rng(l);
        let ll = len[l];
        let mut arc = Vec::with_capacity(r.len());
        arc.push(0.0);
        for k2 in r.start + 1..r.end {
            arc.push(arc.last().unwrap() + (xy[[k2, 0]] - xy[[k2 - 1, 0]]).dhypot(xy[[k2, 1]] - xy[[k2 - 1, 1]]));
        }
        for &q in &order[k..e] {
            let (px, py_) = (qxy[[q, 0]], qxy[[q, 1]]);
            // the nearest point of the line
            let (mut bd, mut s) = (f64::INFINITY, 0.0);
            if r.len() == 1 {
                s = 0.0;
            }
            for j in r.start..r.end.saturating_sub(1) {
                let (ax, ay, bx, by) = (xy[[j, 0]], xy[[j, 1]], xy[[j + 1, 0]], xy[[j + 1, 1]]);
                let (abx, aby) = (bx - ax, by - ay);
                let t = clip01(((px - ax) * abx + (py_ - ay) * aby) / (abx * abx + aby * aby).max(1e-12));
                let d = (ax + t * abx - px).sq() + (ay + t * aby - py_).sq();
                if d < bd {
                    bd = d;
                    let i = j - r.start;
                    s = arc[i] + t * (arc[i + 1] - arc[i]);
                }
            }
            let mut drop = base(l, s);
            for &(at, c) in &joints {
                let u = clip01(((if at { s } else { ll - s }) - jflat) / jfade);
                let blend = u * u * (3.0 - 2.0 * u);
                drop = c * (1.0 - blend) + drop * blend;
            }
            if let Some(f) = fol {
                drop = drop.max(followed(f, s, jflat, grade_through));
            }
            out[q] = -drop;
        }
        k = e;
    }
    out.into_pyarray(py)
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOL: f64 = 2.0;
    const FLAT: f64 = 12.0;
    const GRADE: f64 = 0.08;

    /// `through` with line 0 lowered by dip(arc) and every other line at its own height.
    fn follow(pts: &[Vec<(f64, f64)>], hold: &[bool], dip: impl Fn(f64) -> f64) -> HashMap<usize, Follow> {
        through(pts, hold, &[], vec![0], &mut |l, s| if l == 0 { dip(s) } else { 0.0 }, TOL, FLAT, GRADE)
    }

    fn drop_at(f: &HashMap<usize, Follow>, l: usize, s: f64) -> f64 {
        f.get(&l).map_or(0.0, |at| followed(at, s, FLAT, GRADE))
    }

    /// (Hospental) A driveway whose middle passes the end of a road lowered 1.8 m: it lies at the road's height there and
    /// climbs back at 8 % at most.
    #[test]
    fn a_road_through_the_junction_follows_the_lowered_one() {
        let road = vec![(0.0, -60.0), (0.0, 0.0)];
        let drive = vec![(-100.0, 1.0), (0.5, 1.0), (100.0, 1.0)];
        let f = follow(&[road, drive], &[false; 2], |_| 1.8);
        assert_eq!(drop_at(&f, 1, 100.0), 1.8);
        assert_eq!(drop_at(&f, 1, 0.0), 0.0);
        let z: Vec<f64> = (0..201).map(|s| drop_at(&f, 1, s as f64)).collect();
        assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() <= GRADE + 1e-9), "{z:?}");
    }

    /// (Vienna's Suedtiroler Platz) A bus lane forking off a road on that road's own ramp lies level with it as long as they
    /// run side by side, whichever way it leaves and wherever the map cuts the road; one that crosses it stays level over
    /// its lanes.
    #[test]
    fn a_road_forking_off_on_the_ramp_goes_with_it() {
        let dip = |s: f64| ramp(3.0, (s - 60.0).abs(), FLAT, 0.03);
        for (way, cut) in [(1.0, None), (1.0, Some(106.0)), (1.0, Some(94.0)), (1.0, Some(100.0))] {
            let mut l = vec![vec![(0.0, 0.0), (100.0, 0.0), (200.0, 0.0)], vec![(100.0, 0.0), (100.0 + way * 80.0, 12.0)]];
            let mut from = 200.0;
            if let Some(c) = cut {
                l[0] = if c > 100.0 { vec![(0.0, 0.0), (100.0, 0.0), (c, 0.0)] } else { vec![(0.0, 0.0), (c, 0.0)] };
                l.push(if c < 100.0 { vec![(c, 0.0), (100.0, 0.0), (200.0, 0.0)] } else { vec![(c, 0.0), (200.0, 0.0)] });
                from = c;
            }
            let mut own = |k: usize, s: f64| match k { 0 => dip(s), 2 => dip(from + s), _ => 0.0 };
            let low = if cut.is_some() { vec![0, 2] } else { vec![0] };
            let f = through(&l, &[false; 3][..l.len()], &[], low, &mut own, TOL, FLAT, GRADE);
            for at in [0.0, 5.0, 15.0, 30.0, 50.0] {
                if cut == Some(106.0) && at > 5.0 { continue; }     // (cut beside it: level up to there)
                let (z, road) = (drop_at(&f, 1, at), dip(100.0 + way * at * 80.0 / 80f64.dhypot(12.0)));
                assert!((z - road).abs() < 0.03, "{way} {cut:?} {at}: {z} {road}");
            }
        }
        // (the fork itself in two pieces)
        let at = |d: f64| (100.0 + d * 80.0 / 80f64.dhypot(12.0), d * 12.0 / 80f64.dhypot(12.0));
        let f = follow(&[vec![(0.0, 0.0), (100.0, 0.0), (200.0, 0.0)], vec![at(0.0), at(30.0)], vec![at(30.0), at(80.0)]], &[false; 3], dip);
        for d in [0.0, 10.0, 25.0, 35.0] {
            assert!((drop_at(&f, 2, d) - dip(at(30.0 + d).0)).abs() < 0.03, "{d}: {}", drop_at(&f, 2, d));
        }
        let f = follow(&[vec![(0.0, 0.0), (100.0, 0.0), (200.0, 0.0)], vec![(100.0, -60.0), (100.0, 0.0), (100.0, 60.0)]], &[false; 2], dip);
        for at in [48.5, 55.0, 60.0, 65.0, 71.5] {
            assert!((drop_at(&f, 1, at) - dip(100.0)).abs() < 1e-9, "level across the road at {at}");
        }
        assert!(drop_at(&f, 1, 90.0) < dip(100.0) - 0.5);
    }

    /// A side street beside an underpass, from the road before its dip (0.4 m down there) to the street at the bridge's end:
    /// it stays up, and so does that one.
    #[test]
    fn a_side_street_beside_the_underpass_stays_up() {
        let dip = |s: f64| ramp(5.0, (s - 200.0).abs(), FLAT, 0.06);
        let s0 = (0..200).rev().map(f64::from).find(|&s| dip(s) < 0.4).unwrap();
        let l = [vec![(0.0, 0.0), (s0, 0.0), (400.0, 0.0)], vec![(s0, 0.0), (s0 + 15.0, 8.0), (200.0, 8.0)],
                 vec![(200.0, 8.0), (200.0, 90.0)]];
        let f = follow(&l, &[false; 3], dip);
        let deepest = (0..160).map(|s| drop_at(&f, 1, s as f64).max(drop_at(&f, 2, s as f64))).fold(0.0, f64::max);
        assert!(deepest > 0.3 && deepest < 0.4, "{deepest}");
        assert_eq!(drop_at(&f, 2, 0.0), 0.0);
    }

    /// A fork beside the lowered road that comes to a held one: up to its height there, and not down again behind it.
    #[test]
    fn a_fork_stays_up_behind_a_held_road() {
        let l = [vec![(0.0, 0.0), (300.0, 0.0)], vec![(0.0, 0.0), (40.0, 5.0), (120.0, 9.0)], vec![(40.0, 5.0), (40.0, 80.0)]];
        let f = follow(&l, &[false, false, true], |_| 3.0);
        assert_eq!(drop_at(&f, 1, 0.0), 3.0);
        let z: Vec<f64> = (0..121).map(|s| drop_at(&f, 1, s as f64)).collect();
        assert!(z.windows(2).all(|w| w[1] <= w[0] + 1e-9 && w[0] - w[1] <= HELD_GRADE + 1e-9), "{z:?}");
        assert!(z[41] < 1e-9, "{z:?}");
    }

    /// A street through a junction of two lowered roads, one deeper than the other: at the deeper one's height both ways.
    #[test]
    fn a_street_through_two_lowered_roads_takes_the_deeper_one() {
        let dip = |s: f64| ramp(3.0, (s - 60.0).abs(), FLAT, 0.03);
        for deg in [15f64, 30.0, 60.0, 105.0, 150.0, 200.0, 330.0] {
            let (x, y) = (60.0 * deg.to_radians().dcos(), 60.0 * deg.to_radians().dsin());
            let l = [vec![(0.0, 0.0), (100.0, 0.0), (200.0, 0.0)], vec![(85.0, -58.0), (100.0, 0.0), (115.0, 58.0)],
                     vec![(100.0, 0.0), (100.0 + x, y)]];
            let mut own = |k: usize, s: f64| match k { 0 => dip(s), 2 => 0.45 + 0.01 * s, _ => 0.0 };
            let f = through(&l, &[false; 3], &[], vec![0, 2], &mut own, TOL, FLAT, GRADE);
            let z: Vec<f64> = (0..1190).map(|s| drop_at(&f, 1, 0.1 * s as f64)).collect();
            assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() < 0.02), "{deg}: {z:?}");
            assert!((drop_at(&f, 1, 15f64.dhypot(58.0)) - dip(100.0)).abs() < 1e-9, "{deg}");
        }
    }

    /// Two dips on one road, a lane forking off beside the shallow one: the deep one far on has no say.
    #[test]
    fn a_dip_far_on_the_same_road_has_no_say() {
        let dip = |s: f64| ramp(1.5, (s - 60.0).abs(), FLAT, 0.03).max(ramp(5.0, (s - 1200.0).abs(), FLAT, 0.03));
        let f = follow(&[vec![(0.0, 0.0), (100.0, 0.0), (1400.0, 0.0)], vec![(100.0, 0.0), (180.0, 12.0)]], &[false; 2], dip);
        for d in [0.0, 10.0, 30.0, 50.0] {
            assert!((drop_at(&f, 1, d) - dip(100.0 + d * 80.0 / 80f64.dhypot(12.0))).abs() < 0.03, "{d}");
        }
    }

    /// A street through a lowered road that ends at a bridge 40 m on: at the bridge it keeps its height, 3 to 6 m down on
    /// the road, and comes up no steeper than HELD_GRADE where that is far enough.
    #[test]
    fn a_street_keeps_its_height_at_its_bridge() {
        for c in [3.0, 4.0, 6.0] {
            let l = [vec![(0.0, -200.0), (0.0, 0.0), (0.0, 200.0)], vec![(-90.0, 0.0), (0.0, 0.0), (40.0, 0.0)]];
            let run = |pins: &[(f64, f64)]| through(&l, &[false; 2], pins, vec![0], &mut |k, _| if k == 0 { c } else { 0.0 }, TOL, FLAT, GRADE);
            let (free, held) = (run(&[]), run(&[(40.0, 0.4)]));
            assert!(drop_at(&free, 1, 130.0) > 1.5, "a dead end may stay down");
            assert_eq!(drop_at(&held, 1, 130.0), 0.0);
            assert!((drop_at(&held, 1, 90.0) - f64::min(c, 40.0 * HELD_GRADE)).abs() < 1e-9, "on the lowered road: its height");
            for s in 0..90 {
                assert!(drop_at(&held, 1, s as f64) == drop_at(&free, 1, s as f64), "the other way as before");
            }
        }
    }

    /// Its bridge nearer than that slope needs: the street still lies level across the lowered road, and climbs to its
    /// bridge from there; a bridge's end on the lowered road itself changes nothing.
    #[test]
    fn a_street_meets_the_lowered_road_beside_its_bridge() {
        for (d, c) in [(3.0, 3.0), (5.0, 3.0), (10.0, 3.0), (10.0, 5.0), (20.0, 5.0)] {
            let l = [vec![(0.0, -200.0), (0.0, 0.0), (0.0, 200.0)], vec![(-90.0, 0.0), (0.0, 0.0), (d, 0.0), (90.0, 0.0)]];
            let run = |p: f64| through(&l, &[false; 2], &[(p, 0.4)], vec![0], &mut |k, _| if k == 0 { c } else { 0.0 }, TOL, FLAT, GRADE);
            let held = run(d);
            let level = f64::min(6.0, 0.5 * d);
            for s in 0..=10 {
                assert!((drop_at(&held, 1, 90.0 + 0.1 * s as f64 * level) - c).abs() < 1e-9, "{d} {c}: no bank on the road");
            }
            assert_eq!(drop_at(&held, 1, 90.0 + d), 0.0, "{d} {c}");
            let z: Vec<f64> = (0..=180).map(|s| drop_at(&held, 1, s as f64)).collect();
            assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() <= f64::max(HELD_GRADE, c / (d - level)) + 1e-9), "{d} {c}: {z:?}");
            let (on, free) = (run(0.0), run(500.0));
            assert!((0..=180).all(|s| drop_at(&on, 1, s as f64) == drop_at(&free, 1, s as f64)), "{d} {c}: a pin on the road");
        }
    }

    /// A bridge's end on one of two lowered carriageways a street crosses, whichever the map lists first, and one where
    /// the street has several points within a lane's width: no bank on either road.
    #[test]
    fn a_bridge_end_on_a_lowered_road_never_lifts_the_street_there() {
        let road = |x: f64| vec![(x, -200.0), (x, 0.0), (x, 200.0)];
        for gap in [15.0, 25.0] {
            let street = vec![(-90.0, 0.0), (0.0, 0.0), (gap, 0.0), (100.0, 0.0)];
            for l in [[road(0.0), road(gap), street.clone()], [road(gap), road(0.0), street.clone()]] {
                for pin in [0.0, gap] {
                    let f = through(&l, &[false; 3], &[(pin, 0.0)], vec![0, 1], &mut |k, _| if k < 2 { 3.0 } else { 0.0 }, TOL, FLAT, GRADE);
                    for s in [90.0, 90.0 + gap] {
                        assert!(drop_at(&f, 2, s) > 2.5, "{gap} {pin} {s}: {}", drop_at(&f, 2, s));
                    }
                }
            }
        }
        for more in [vec![0.0, 0.5], vec![0.0, 0.8], vec![0.0, 1.0], vec![-0.8, 0.0, 0.8], vec![-1.0, 0.0, 1.0]] {
            let mut street = vec![(-90.0, 0.0)];
            street.extend(more.iter().map(|&x| (x, 0.0)));
            street.push((100.0, 0.0));
            for &pin in &more {
                let l = [road(0.0), street.clone()];
                let f = through(&l, &[false; 2], &[(pin, 0.0)], vec![0], &mut |k, _| if k == 0 { 3.0 } else { 0.0 }, TOL, FLAT, GRADE);
                for s in -20..=20 {
                    let z = drop_at(&f, 1, 90.0 + 0.1 * s as f64);
                    assert!(z > 2.8, "{more:?} {pin} {s}: {z}");
                }
            }
            // (one near by: level between the points, whatever the lowered road is cut into)
            for q in 5..=15 {
                let pin = 0.25 * q as f64;
                let mut street = street.clone();
                street.insert(street.len() - 1, (pin, 0.0));
                for l in [vec![road(0.0), street.clone()], vec![vec![(0.0, -200.0), (0.0, 0.0)], street, vec![(0.0, 0.0), (0.0, 200.0)]]] {
                    let low = if l.len() == 2 { vec![0] } else { vec![0, 2] };
                    let f = through(&l, &[false; 3][..l.len()], &[(pin, 0.0)], low, &mut |k, _| if k != 1 { 3.0 } else { 0.0 }, TOL, FLAT, GRADE);
                    let (a, b) = (more[0].min(0.0), more[more.len() - 1].min(0.5 * pin));
                    for s in 0..=20 {
                        let z = drop_at(&f, 1, 90.0 + a + (b - a) * 0.05 * s as f64);
                        assert!(z > 2.8, "{more:?} {pin} {s} {}: {z}", l.len());
                    }
                }
            }
        }
    }

    /// Two roads crossing: with a point both have there (the map's junction) the other follows, without one it is a
    /// bridge the map does not name.
    #[test]
    fn a_crossing_needs_the_maps_junction() {
        let joined = |both: bool| {
            let mut other = vec![(-50.0, 0.0), (50.0, 0.0)];
            if both { other.insert(1, (0.0, 0.0)); }
            follow(&[vec![(0.0, -50.0), (0.0, 0.0), (0.0, 50.0)], other], &[false; 2], |_| 3.0)
        };
        assert_eq!(drop_at(&joined(true), 1, 50.0), 3.0);
        assert!(joined(false).is_empty());
    }

    /// A street that ends on the lowered road's middle comes down to it; the street joined to that one's far end, 30 m
    /// on, takes what is left there. One 5 m off meets neither.
    #[test]
    fn a_street_ending_on_the_lowered_road_hands_it_on() {
        let road = vec![(0.0, -80.0), (0.0, 80.0)];
        let l = [road, vec![(1.0, 0.0), (31.0, 0.0)], vec![(31.0, 0.0), (31.0, 90.0)], vec![(5.0, 20.0), (60.0, 20.0)]];
        let f = follow(&l, &[false; 4], |_| 3.0);
        assert_eq!(drop_at(&f, 1, 0.0), 3.0);
        let left = drop_at(&f, 1, 30.0);
        assert!(left > 1.0 && left < 3.0, "{left}");
        assert!((drop_at(&f, 2, 0.0) - left).abs() < 1e-9);
        assert!(!f.contains_key(&3));
    }

    /// Three roads meet at one joint, all 1.5 m down; the first is taken down to 3 m by the lowered road through its
    /// middle and hands that on: the others' ends stay level with its own.
    #[test]
    fn roads_joined_to_one_that_follows_stay_level_with_it() {
        let l = [vec![(0.0, -60.0), (0.0, 0.0)], vec![(-40.0, 0.0), (0.0, 0.0), (4.0, 0.0)],
                 vec![(4.0, 0.0), (80.0, 30.0)], vec![(4.0, 0.0), (80.0, -30.0)]];
        let own = |l: usize, _s: f64| if l == 0 { 3.05 } else { 1.52 };
        let f = through(&l, &[false; 4], &[], vec![0], &mut { own }, TOL, FLAT, GRADE);
        assert!((drop_at(&f, 1, 40.0) - 3.05).abs() < 1e-9);
        for k in [2, 3] {
            assert!((drop_at(&f, k, 0.0) - 3.05).abs() < 1e-9, "{k}: {}", drop_at(&f, k, 0.0));
        }
    }

    /// A chain of streets of 9 m each from the lowered road: every joint level, back at their own height as far on as one
    /// long street would be.
    #[test]
    fn a_chain_of_short_streets_climbs_like_one_long_one() {
        let mut l = vec![vec![(0.0, -60.0), (0.0, 60.0)]];
        l.extend((0..15).map(|k| vec![(9.0 * k as f64, 0.0), (9.0 * (k + 1) as f64, 0.0)]));
        let f = follow(&l, &[false; 16], |_| 4.0);
        let one = Follow { at: vec![Taken { arc: 0.0, deep: 4.0, far: 0.0, way: 0.0, by: None }], ..Follow::default() };
        for k in 1..16 {
            for s in [0.0, 4.5, 9.0] {
                let want = followed(&one, 9.0 * (k - 1) as f64 + s, FLAT, GRADE);
                assert!((drop_at(&f, k, s) - want).abs() <= THROUGH_MIN_M, "{k} {s}");
            }
        }
    }

    /// A street 30 m long from the lowered road to a trunk road that is held: down at the one, at its height at the other.
    #[test]
    fn a_street_comes_back_up_to_a_held_road() {
        let l = [vec![(0.0, -60.0), (0.0, 60.0)], vec![(0.0, 0.0), (30.0, 0.0)], vec![(30.0, -80.0), (30.0, 80.0)]];
        let f = follow(&l, &[false, false, true], |_| 4.0);
        assert_eq!(drop_at(&f, 1, 0.0), 4.0);
        assert_eq!(drop_at(&f, 1, 30.0), 0.0);
        let z: Vec<f64> = (0..31).map(|s| drop_at(&f, 1, s as f64)).collect();
        assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() <= HELD_GRADE + 1e-9), "{z:?}");
    }

    /// A road held (a motorway's) never follows, nor one already most of the way down.
    #[test]
    fn a_held_road_and_one_in_the_dip_keep_theirs() {
        let l = [vec![(0.0, -60.0), (0.0, 0.0)], vec![(-100.0, 0.0), (100.0, 0.0)]];
        assert!(follow(&l, &[false, true], |_| 3.0).is_empty());
        let own = |mine: f64| through(&l, &[false; 2], &[], vec![0], &mut |l, _| if l == 0 { 3.0 } else { mine }, TOL, FLAT, GRADE);
        assert!(own(1.6).is_empty());
        assert_eq!(drop_at(&own(1.4), 1, 100.0), 3.0);
    }
}
