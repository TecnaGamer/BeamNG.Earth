//! roads.TunnelProfiles: the floor heights at the joints of a tunnel network, solved over the whole network at once.
//!
//! A mapped tunnel comes as several parts: one way split where its tags change, at a municipal border, at every
//! junction under the mountain (Tromsø's tunnels with roundabouts inside the hill, Stuttgart's underground junctions,
//! GitHub #490), or clipped by the map cells. Each part was given the lower hull of the ground over it with both its
//! ends at the ground there: a joint deep inside the mountain was put at the mountain's surface, so the tube climbed
//! out of the hill to every joint (GitHub #1160, #1161: "the tunnel is very steep", a long tunnel as two short ones
//! with a road over the ridge between them; Tromsø's underground roundabouts drawn on the mountain top, 80 m over the
//! tunnels they join). Here the network's joints get their heights from the hull of the ground along the longest path
//! between two of its portals, then the next longest path between solved nodes, and so on: a straight tunnel split
//! anywhere gets the floor it would have had in one piece.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;
use crate::dm::Dm;
use std::cmp::Ordering;
use std::collections::BinaryHeap;

/// The lower convex hull of (s, g) (s ascending) at every s: the floor a tunnel takes under the ground g between its
/// two end points (which the hull passes through).
pub fn lower_hull(s: &[f64], g: &[f64]) -> Vec<f64> {
    let n = s.len();
    let mut floor = vec![0.0f64; n];
    if n == 0 {
        return floor;
    }
    let mut hull: Vec<usize> = Vec::new();
    for i in 0..n {
        while hull.len() >= 2 {
            let (a, b) = (hull[hull.len() - 2], hull[hull.len() - 1]);
            let cross = (s[b] - s[a]) * (g[i] - g[a]) - (g[b] - g[a]) * (s[i] - s[a]);
            if cross <= 0.0 {
                hull.pop();
            } else {
                break;
            }
        }
        hull.push(i);
    }
    let mut k = 0usize;
    for i in 0..n {
        while k + 1 < hull.len() - 1 && s[hull[k + 1]] <= s[i] {
            k += 1;
        }
        let (a, b) = (hull[k], hull[(k + 1).min(hull.len() - 1)]);
        floor[i] = if b == a || s[b] <= s[a] { g[a] } else { g[a] + (g[b] - g[a]) * (s[i] - s[a]) / (s[b] - s[a]) };
    }
    floor
}

#[derive(PartialEq)]
struct Item(f64, usize);
impl Eq for Item {}
impl Ord for Item {
    fn cmp(&self, o: &Self) -> Ordering {
        // a min heap on distance, then node number (deterministic)
        o.0.partial_cmp(&self.0).unwrap_or(Ordering::Equal).then_with(|| o.1.cmp(&self.1))
    }
}
impl PartialOrd for Item {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}

struct Net<'a> {
    adj: Vec<Vec<(usize, usize)>>, // node -> (edge, other node)
    ea: &'a [i64],
    starts: &'a [i64],
    s: &'a [f64],
    g: &'a [f64],
    street: &'a [f64],
    sl: &'a [f64],
    sr: &'a [f64],
}

impl<'a> Net<'a> {
    fn len(&self, e: usize) -> f64 {
        let (a, b) = (self.starts[e] as usize, self.starts[e + 1] as usize);
        if b > a { self.s[b - 1] - self.s[a] } else { 0.0 }
    }

    /// Shortest paths from node k through unknown nodes only (k itself may be known): (dist, prev (edge, node)).
    fn paths(&self, k: usize, known: &[bool]) -> (Vec<f64>, Vec<Option<(usize, usize)>>) {
        let n = self.adj.len();
        let mut dist = vec![f64::INFINITY; n];
        let mut prev: Vec<Option<(usize, usize)>> = vec![None; n];
        dist[k] = 0.0;
        let mut q = BinaryHeap::new();
        q.push(Item(0.0, k));
        while let Some(Item(d, u)) = q.pop() {
            if d > dist[u] {
                continue;
            }
            if u != k && known[u] {
                continue; // (a known node ends a path)
            }
            for &(e, v) in &self.adj[u] {
                if v == u {
                    continue;
                }
                let nd = d + self.len(e);
                if nd < dist[v] {
                    dist[v] = nd;
                    prev[v] = Some((e, u));
                    q.push(Item(nd, v));
                }
            }
        }
        (dist, prev)
    }

    /// The profile along the path ending at node `end` (prev from paths): s, g, the ground beside it on its left and
    /// right (as walked), the streets over it, and the arc at each of its nodes.
    #[allow(clippy::type_complexity)]
    fn profile(&self, end: usize, prev: &[Option<(usize, usize)>])
               -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<(usize, f64)>) {
        let mut steps = Vec::new(); // (edge, from node) from the end back to the start
        let mut u = end;
        while let Some((e, p)) = prev[u] {
            steps.push((e, p));
            u = p;
        }
        steps.reverse();
        let (mut ss, mut gs, mut nodes) = (Vec::new(), Vec::new(), vec![(u, 0.0)]);
        let (mut ls, mut rs, mut sts) = (Vec::new(), Vec::new(), Vec::new());
        let mut off = 0.0;
        for (e, from) in steps {
            let (a, b) = (self.starts[e] as usize, self.starts[e + 1] as usize);
            let fwd = self.ea[e] as usize == from;
            let l = self.len(e);
            let idx: Vec<usize> = if fwd { (a..b).collect() } else { (a..b).rev().collect() };
            for (m, &i) in idx.iter().enumerate() {
                if m == 0 && !ss.is_empty() {
                    continue; // (the joint's sample: the previous edge's last)
                }
                let si = if fwd { self.s[i] - self.s[a] } else { self.s[b - 1] - self.s[i] };
                ss.push(off + si);
                gs.push(self.g[i]);
                sts.push(self.street.get(i).copied().unwrap_or(0.0));
                let (l, r) = (self.sl.get(i).copied().unwrap_or(f64::NAN), self.sr.get(i).copied().unwrap_or(f64::NAN));
                ls.push(if fwd { l } else { r });
                rs.push(if fwd { r } else { l });
            }
            off += l;
            let to = self.adj[from].iter().find(|&&(e2, _)| e2 == e).map(|&(_, v)| v).unwrap_or(from);
            nodes.push((to, off));
        }
        (ss, gs, ls, rs, sts, nodes)
    }
}

/// The floor of a tunnel line (arc s, its ends' heights in g[0] and g[last]): the lower hull of g, lowered where the map
/// has the tunnel under flat ground (the ground beside it, side_l / side_r, within flat_m of the ground over it,
/// cover_g) with less than `need` over that hull for min_run m or more, min_run m of it with less than open_cover (an
/// open road), to `need` under that ground, eased in and
/// out at `grade` and no lower than `grade` from either end. A city's cut-and-cover tunnel under level streets (Perth's
/// Graham Farmer Freeway under Northbridge, 1.6 km, GitHub #464 #1018; Stuttgart's B14, GitHub #490; I-395 under
/// Washington): the hull of a level street is the street, so the tunnel was an open road through the city at street
/// level, its covered pieces' tubes standing through the streets over them. An open cutting (the ground beside higher:
/// Central Park's sunken transverses) or a hillside (one side higher: a gallery) keeps its hull. need <= 0: the hull.
#[allow(clippy::too_many_arguments)]
pub fn buried_floor(s: &[f64], g: &[f64], gc: &[f64], side_l: &[f64], side_r: &[f64], open_cover: f64, need: f64,
                    grade: f64, flat_m: f64, min_run: f64) -> Vec<f64> {
    buried_floor_flag(s, g, gc, side_l, side_r, open_cover, need, grade, flat_m, min_run, (true, true), None).0
}

/// What a buried line is roofed by (buried_floor_flag's roof): covered, the ground over the floor from which its box is
/// built (roads.BURY_OPEN_M; shallower, the ramp is an open trench), max_grade, the steepest its ramps may be made to
/// reach that, and street, per sample whether a street on the ground crosses over the line there (tunnel_street_marks;
/// > 0.5, empty: none known).
#[derive(Clone, Copy)]
pub struct Roof<'a> {
    pub covered: f64,
    pub max_grade: f64,
    pub street: &'a [f64],
}

/// m: a street over a ramp dug this little under its hull is not cut (the grading eases it)
const STREET_DUG_M: f64 = 0.5;

/// m: a dug stretch has at least this much of it under a roof, or it is not dug (a street and its pavements)
const ROOF_RUN_M: f64 = 20.0;
/// m: a buried floor that misses its cover under a street by no more than this is laid deeper there (deeper_sag) ...
const SAG_M: f64 = 1.0;
/// m: ... by the lack and this much more, SAG_TRIES times at most
const SAG_SPARE_M: f64 = 0.05;
const SAG_TRIES: usize = 3;
/// the ramps' grade goes up by this much at a time (Roof)
const ROOF_GRADE_STEP: f64 = 0.01;

/// The stretches of a buried line (floor `out` under its hull `floor`) with no ROOF_RUN_M of it under `covered` of
/// ground: [first, last] samples, dug below the hull all along. One that runs to an end that is no portal is not
/// judged here: the network goes on there.
fn roofless(s: &[f64], gc: &[f64], floor: &[f64], out: &[f64], covered: f64, portals: (bool, bool))
            -> Vec<(usize, usize)> {
    let n = s.len();
    let dug = |q: usize| floor[q] - out[q] > 1e-9;
    let mut bad = Vec::new();
    let mut i = 0;
    while i < n {
        if !dug(i) {
            i += 1;
            continue;
        }
        let mut j = i;
        while j + 1 < n && dug(j + 1) {
            j += 1;
        }
        let (mut run, mut best) = (0.0f64, 0.0f64);
        for q in i..j {
            if gc[q] - out[q] >= covered && gc[q + 1] - out[q + 1] >= covered {
                run += s[q + 1] - s[q];
                best = best.max(run);
            } else {
                run = 0.0;
            }
        }
        // (an end's own sample keeps its height, so a stretch reaching it starts one sample in)
        let inside = (i <= 1 && !portals.0) || (j + 2 >= n && !portals.1);
        if best < ROOF_RUN_M && !inside {
            bad.push((i, j));
        }
        i = j + 1;
    }
    bad
}

/// buried_floor and whether it buried any of the line (true: its portals stand where the ramps reach the depth).
/// portals: (start, end) is a portal the ramps climb to; else a point inside the tunnel (a joint, a map cell's clip)
/// that holds its height but no ramp. roof: nothing is dug that is not roofed where it matters (Bucharest's
/// Obor underpass, 171 m under a crossroads, was dug 5.4 m and roofed nowhere, an open pit across it: GitHub #1656).
/// The ramps are made steeper, up to max_grade, until every street over the line is over its box and each dug stretch
/// has one; a street still over an open ramp then holds the road at the ground, as a road joining it does, and a
/// stretch with no roof at all is not dug. A stretch in the open shorter than min_run, but with a street over it there,
/// is dug too where every street over it then gets its cover (New York's ramp from the Carey Tunnel under West Street,
/// 100 m of it 3.5 m under a junction: an open trench through the junction's streets).
#[allow(clippy::too_many_arguments)]
pub fn buried_floor_flag(s: &[f64], g: &[f64], gc: &[f64], side_l: &[f64], side_r: &[f64], open_cover: f64,
                         need: f64, grade: f64, flat_m: f64, min_run: f64, portals: (bool, bool),
                         roof: Option<Roof<'_>>) -> (Vec<f64>, bool) {
    let (floor, buried, _) =
        buried_floor_short(s, g, gc, side_l, side_r, open_cover, need, grade, flat_m, min_run, portals, roof);
    (floor, buried)
}

/// buried_floor_flag, and whether only stretches shorter than min_run were dug (Porte d'Italie in Paris, GitHub #1172:
/// the streets nearer its ends, with a lid over the hull and still short of a buried line's cover, keep it: keep_lids).
#[allow(clippy::too_many_arguments)]
pub fn buried_floor_short(s: &[f64], g: &[f64], gc: &[f64], side_l: &[f64], side_r: &[f64], open_cover: f64,
                          need: f64, grade: f64, flat_m: f64, min_run: f64, portals: (bool, bool),
                          roof: Option<Roof<'_>>) -> (Vec<f64>, bool, bool) {
    let n = s.len();
    let floor = lower_hull(s, g);
    if n < 3 || !(need > 0.0) || gc.len() != n || side_l.len() != n || side_r.len() != n {
        return (floor, false, false);
    }
    // the stretches under flat ground the hull leaves shallower than need, where it leaves min_run of the road in the
    // open (less than open_cover over it): a ramp climbing from a trench to the street under a few streets has its
    // cover from the hull, and buried it stayed 6.5 m down to a 6 % ramp cut open through those streets (Porte
    // Maillot's ramp off the Périphérique, 2026-11-12)
    let cand: Vec<bool> = (0..n)
        .map(|i| {
            let (l, r) = (side_l[i] - gc[i], side_r[i] - gc[i]);
            l.abs() < flat_m && r.abs() < flat_m && gc[i] - floor[i] < need
        })
        .collect();
    let mut target = vec![f64::INFINITY; n];
    let mut any = false;
    let mut short: Vec<(usize, usize)> = Vec::new();        // in the open under a street, but for less than min_run
    let over = |q: usize| roof.as_ref().is_some_and(|r| r.street.get(q).is_some_and(|&v| v > 0.5));
    let mut i = 0;
    while i < n {
        if !cand[i] {
            i += 1;
            continue;
        }
        let mut j = i;
        while j + 1 < n && cand[j + 1] {
            j += 1;
        }
        let mut bare = 0.0;
        for q in i..j {
            if gc[q] - floor[q] < open_cover && gc[q + 1] - floor[q + 1] < open_cover {
                bare += s[q + 1] - s[q];
            }
        }
        if s[j] - s[i] >= min_run && bare >= min_run {
            for q in i..=j {
                target[q] = gc[q] - need;
            }
            any = true;
        } else if (i..=j).any(|q| over(q) && gc[q] - floor[q] < open_cover) {
            short.push((i, j));
        }
        i = j + 1;
    }
    if !any && short.is_empty() {
        return (floor, false, false);
    }
    // (and no lower than `grade` from where a road on the ground joins it: HELD)
    let mut held: Vec<(usize, f64)> = (0..n).filter(|&i| side_l[i] == HELD && side_r[i] == HELD && gc[i].is_finite())
        .map(|i| (i, gc[i])).collect();
    let Some(r) = roof else {
        return (ramped(s, &floor, &target, &held, grade, grade, portals), true, false);
    };
    // (a portal's ramp down to a joint the network holds deeper than `grade` reaches: as steep as that takes)
    let fall = match portals {
        (true, false) => floor[0] - floor[n - 1],
        (false, true) => floor[n - 1] - floor[0],
        _ => 0.0,
    };
    let most = r.max_grade.max(grade);
    let first = grade.max((fall / (s[n - 1] - s[0]).max(1e-9)).min(most));
    let street = |q: usize| r.street.get(q).is_some_and(|&v| v > 0.5);
    let uncovered = |out: &[f64]| -> Vec<usize> {
        (0..n).filter(|&q| street(q) && floor[q] - out[q] > STREET_DUG_M && gc[q] - out[q] < r.covered).collect()
    };
    // (the floor for these targets and held samples, the streets over it without their cover, the dug stretches without a
    // roof, and the targets with the sag they were given)
    let solve = |mut target: Vec<f64>, held: &[(usize, f64)]| {
        let mut gr = first;
        let (mut out, mut cut, mut bad);
        loop {
            out = ramped(s, &floor, &target, held, grade, gr, portals);
            cut = uncovered(&out);
            bad = roofless(s, gc, &floor, &out, r.covered, portals);
            if (cut.is_empty() && bad.is_empty()) || gr >= most - 1e-9 {
                break;
            }
            gr = (gr + ROOF_GRADE_STEP).min(most);
        }
        // (short of its cover by no more than the rounding of the floor's own sag takes: laid deeper there. One street in
        // a dip of the ground had 5.93 m for 6.0, was held at the ground for it, and the tunnel was an open trench for
        // 60 m beside the next one, in Prague, GitHub #2202)
        for _ in 0..SAG_TRIES {
            let Some(t) = deeper_sag(s, gc, &out, &target, &cut, r.covered) else { break };
            let o = ramped(s, &floor, &t, held, grade, gr, portals);
            let c = uncovered(&o);
            if c.len() >= cut.len() {
                break;
            }
            bad = roofless(s, gc, &floor, &o, r.covered, portals);
            (target, out, cut) = (t, o, c);
        }
        (target, out, cut, bad)
    };
    // (nor steeper anywhere than such a ramp or than it was: an end that is no portal, a joint inside, holds its height
    // with no ramp from it, and a short dig next to it dropped its whole depth in one step)
    let slope = |v: &[f64]| (1..n).map(|q| (v[q] - v[q - 1]).abs() / (s[q] - s[q - 1]).max(1e-9)).fold(0.0, f64::max);
    let steepest = |base: &[f64]| most.max(slope(&floor)).max(slope(base)) + 1e-6;
    let long = any;
    let alone = target.clone();         // (the long stretches only)
    let mut limit = match (short.is_empty(), any) {
        (true, _) => f64::INFINITY,
        (_, true) => steepest(&solve(target.clone(), &held).1),
        _ => steepest(&floor),
    };
    for (i, j) in short {
        let mut t = target.clone();
        for q in i..=j {
            t[q] = gc[q] - need;
        }
        let (_, out, _, bad) = solve(t.clone(), &held);
        // (a street over an open part of it left as it was, less than STREET_DUG_M deeper, is no gain)
        let open = (i..=j).any(|q| street(q) && gc[q] - out[q] < r.covered);
        if !open && slope(&out) <= limit && !bad.iter().any(|&(a, b)| a <= j && b >= i) {
            target = t;
            any = true;
        }
    }
    if !any {
        return (floor, false, false);
    }
    let mut digs = target != alone;
    let streets = held.clone();
    loop {
        let (t, mut out, cut, bad) = solve(target, &held);
        target = t;
        if digs && cut.is_empty() && slope(&out) > limit {
            // (held for another street since: too steep after all, without the short ones)
            if !long {
                return (floor, false, false);
            }
            (target, held, digs, limit) = (alone.clone(), streets.clone(), false, f64::INFINITY);
            continue;
        }
        if !cut.is_empty() {
            // (each held once: a held sample is on the hull, and the ramp goes on down from there. Taken from the street's
            // own height, a street over the first metres behind a portal, 4 m over the hull already, kept the ramp from
            // the depth the next street needs: a city motorway stood 3.5 m under an avenue)
            held.extend(cut.into_iter().map(|q| (q, floor[q].min(gc[q]))));
            continue;
        }
        for (i, j) in bad {
            out[i..=j].copy_from_slice(&floor[i..=j]);
        }
        let buried = (0..n).any(|q| floor[q] - out[q] > 1e-9);
        return (out, buried, buried && !long);
    }
}

/// The ground gc over a line's floor `out` as its sections are to be read, a lid from `covered` of it on: where the hull
/// alone had open_cover of it, a lid, it still has one.
pub fn keep_lids(s: &[f64], g: &[f64], gc: &[f64], out: &[f64], open_cover: f64, covered: f64) -> Vec<f64> {
    let hull = lower_hull(s, g);
    (0..gc.len()).map(|q| if gc[q] - hull[q] >= open_cover { gc[q].max(out[q] + covered) } else { gc[q] }).collect()
}

/// The targets of a buried line laid deeper round the samples `cut`, streets over the floor `out` with less than
/// `covered` over it: by what each lacks, as far as the rounding of the floor reaches. None: no sample lacks SAG_M or
/// less with a target near it.
fn deeper_sag(s: &[f64], gc: &[f64], out: &[f64], target: &[f64], cut: &[usize], covered: f64) -> Option<Vec<f64>> {
    let mut t = target.to_vec();
    let mut any = false;
    for &q in cut {
        let lack = covered - (gc[q] - out[q]);
        if lack > SAG_M {
            continue;
        }
        for k in 0..s.len() {
            if (s[k] - s[q]).abs() <= 2.0 * BURY_SMOOTH_M && target[k].is_finite() {
                t[k] = t[k].min(target[k] - lack - SAG_SPARE_M);
                any = true;
            }
        }
    }
    any.then_some(t)
}

/// buried_floor's floor for one grade of its ramps (gentle: the grade it follows the ground at between them): the hull `floor` lowered to `target` (infinity: nothing wanted there), eased in
/// and out at grade and no lower than grade from the portals and from the samples held at a height, rounded.
fn ramped(s: &[f64], floor: &[f64], target: &[f64], held: &[(usize, f64)], gentle: f64, grade: f64,
          portals: (bool, bool)) -> Vec<f64> {
    let n = s.len();
    // eased in and out at grade (the lower envelope of the targets' cones), never over the hull
    let mut c = target.to_vec();
    // (under the ground it is buried in, no steeper than gentle: a ramp made steeper for a street over it is no reason
    // for the whole tunnel to follow the ground over it as steeply)
    let step = |q: usize| if target[q].is_finite() && target[q + 1].is_finite() { gentle } else { grade };
    for q in 1..n {
        c[q] = c[q].min(c[q - 1] + step(q - 1) * (s[q] - s[q - 1]));
    }
    for q in (0..n - 1).rev() {
        c[q] = c[q].min(c[q + 1] + step(q) * (s[q + 1] - s[q]));
    }
    let (z0, z1, total) = (floor[0], floor[n - 1], s[n - 1]);
    let mut out = floor.to_vec();
    let mut lows = vec![f64::NEG_INFINITY; n];
    for q in 0..n {
        let a = if portals.0 { z0 - grade * s[q] } else { f64::NEG_INFINITY };
        let b = if portals.1 { z1 - grade * (total - s[q]) } else { f64::NEG_INFINITY };
        let mut low = a.max(b);
        for &(h, z) in held {
            low = low.max(z - grade * (s[q] - s[h]).abs());
        }
        lows[q] = low.min(floor[q]);
        out[q] = floor[q].min(c[q]).max(low);
    }
    // (rounded over BURY_SMOOTH_M: three box passes, the ends held, never over the hull: the target follows every
    // rise of the street over it and the ramps meet it at a kink, crests and dips a car feels at speed)
    for _ in 0..3 {
        let prev = out.clone();
        let mut lo = 0usize;
        let mut hi = 0usize;
        let mut sum = 0.0;
        for q in 0..n {
            while hi < n && s[hi] <= s[q] + BURY_SMOOTH_M {
                sum += prev[hi];
                hi += 1;
            }
            while s[lo] < s[q] - BURY_SMOOTH_M {
                sum -= prev[lo];
                lo += 1;
            }
            out[q] = (sum / (hi - lo) as f64).min(floor[q]).max(lows[q]);
        }
        out[0] = z0;
        out[n - 1] = z1;
    }
    out
}

/// m: the half window of buried_floor's rounding passes
const BURY_SMOOTH_M: f64 = 12.0;

/// The floor height at each node of a tunnel network: edges e from node ea[e] to node eb[e] with their ground profile
/// (arc s from 0 at ea's end, ground g) at s[starts[e]..starts[e + 1]], g alike; fixed[n] the height of a portal node
/// (NaN: a joint inside, or a free end). The longest path (through unknown nodes) between two known nodes first: its
/// ground's lower hull through its two ends gives the nodes along it; then the next, until none is left. Then the free
/// ends: a dead end with less than `cover` of ground over the node it is reached from is a portal at its ground (a
/// map's tunnel end with no road mapped on to it, as before), else a closed end at that node's height (a cavern, a
/// chain cut short by the map cells read). NaN where no portal reaches. street: per sample whether a street crosses over
/// it (Roof.street), along s. Pure.
#[pyfunction(signature = (n_nodes, ea, eb, starts, s, g, side_l, side_r, fixed, cover, bury, street=None))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_chain_nodes<'py>(
    py: Python<'py>,
    n_nodes: usize,
    ea: PyReadonlyArray1<'py, i64>,
    eb: PyReadonlyArray1<'py, i64>,
    starts: PyReadonlyArray1<'py, i64>,
    s: PyReadonlyArray1<'py, f64>,
    g: PyReadonlyArray1<'py, f64>,
    side_l: PyReadonlyArray1<'py, f64>,
    side_r: PyReadonlyArray1<'py, f64>,
    fixed: PyReadonlyArray1<'py, f64>,
    cover: f64,
    bury: PyReadonlyArray1<'py, f64>,
    street: Option<PyReadonlyArray1<'py, f64>>,
) -> Bound<'py, PyArray1<f64>> {
    let (ea, eb, starts, s, g, fixed) =
        (ea.as_slice().unwrap(), eb.as_slice().unwrap(), starts.as_slice().unwrap(), s.as_slice().unwrap(),
         g.as_slice().unwrap(), fixed.as_slice().unwrap());
    chain_nodes(n_nodes, ea, eb, starts, s, g, side_l.as_slice().unwrap(), side_r.as_slice().unwrap(), fixed, cover,
                bury.as_slice().unwrap(), street.as_ref().map_or(&[][..], |v| v.as_slice().unwrap()))
        .into_pyarray(py)
}

#[allow(clippy::too_many_arguments)]
pub fn chain_nodes(n: usize, ea: &[i64], eb: &[i64], starts: &[i64], s: &[f64], g: &[f64], sl: &[f64], sr: &[f64],
                   fixed: &[f64], cover: f64, bury: &[f64], street: &[f64]) -> Vec<f64> {
    // bury: [open_cover, need, grade, flat_m, min_run, covered, max_grade] for buried_floor (need <= 0 or empty: the
    // hull; covered, max_grade: its Roof, none without them)
    let portal: Vec<bool> = (0..n).map(|k| fixed.get(k).map_or(false, |v| v.is_finite())).collect();
    let floor_of = |ss: &[f64], gs: &[f64], gc: &[f64], ls: &[f64], rs: &[f64], sts: &[f64], ends: (bool, bool)|
                   -> Vec<f64> {
        let roof = (bury.len() >= 7).then(|| Roof { covered: bury[5], max_grade: bury[6], street: sts });
        if bury.len() >= 5 {
            buried_floor_flag(ss, gs, gc, ls, rs, bury[0], bury[1], bury[2], bury[3], bury[4], ends, roof).0
        } else {
            lower_hull(ss, gs)
        }
    };
    let mut z: Vec<f64> = (0..n).map(|k| fixed.get(k).copied().unwrap_or(f64::NAN)).collect();
    let mut adj: Vec<Vec<(usize, usize)>> = vec![Vec::new(); n];
    for e in 0..ea.len() {
        let (a, b) = (ea[e] as usize, eb[e] as usize);
        if a >= n || b >= n || starts[e + 1] - starts[e] < 2 {
            continue;
        }
        adj[a].push((e, b));
        if b != a {
            adj[b].push((e, a));
        }
    }
    let net = Net { adj, ea, starts, s, g, street, sl, sr };
    let mut known: Vec<bool> = z.iter().map(|v| v.is_finite()).collect();
    // the ground at each node (its first sample along an edge)
    let mut node_g = vec![f64::NAN; n];
    for e in 0..ea.len() {
        let (a, b) = (starts[e] as usize, starts[e + 1] as usize);
        if b <= a {
            continue;
        }
        let (na, nb) = (ea[e] as usize, eb[e] as usize);
        if na < n && node_g[na].is_nan() {
            node_g[na] = g[a];
        }
        if nb < n && node_g[nb].is_nan() {
            node_g[nb] = g[b - 1];
        }
    }
    loop {
        // the longest of the shortest paths between two known nodes through unknown ones
        let mut best: Option<(f64, usize, usize, Vec<Option<(usize, usize)>>)> = None;
        for k in 0..n {
            if !known[k] {
                continue;
            }
            let (dist, prev) = net.paths(k, &known);
            for j in 0..n {
                if j == k || !known[j] || !dist[j].is_finite() {
                    continue;
                }
                // only a path through at least one unknown node (or none left to give)
                let mut u = j;
                let mut through = false;
                while let Some((_, p)) = prev[u] {
                    if p != k && !known[p] {
                        through = true;
                    }
                    u = p;
                }
                if !through {
                    continue;
                }
                if best.as_ref().map_or(true, |b| dist[j] > b.0 + 1e-9) {
                    best = Some((dist[j], k, j, prev.clone()));
                }
            }
        }
        if let Some((_d, k, j, prev)) = best {
            let (ss, mut gs, ls, rs, sts, nodes) = net.profile(j, &prev);
            if gs.len() < 2 {
                break;
            }
            let gc = gs.clone();
            let last = gs.len() - 1;
            gs[0] = z[k];
            gs[last] = z[j];
            let f = floor_of(&ss, &gs, &gc, &ls, &rs, &sts, (portal[k], portal[j]));
            for &(nd, at) in &nodes {
                if !known[nd] {
                    let i = ss.partition_point(|&v| v < at - 1e-9).min(last);
                    z[nd] = f[i];
                    known[nd] = true;
                }
            }
            continue;
        }
        // no path joins two known nodes: the farthest unknown node from a known one (a dead end)
        let mut far: Option<(f64, usize, usize, Vec<Option<(usize, usize)>>)> = None;
        for k in 0..n {
            if !known[k] {
                continue;
            }
            let (dist, prev) = net.paths(k, &known);
            for j in 0..n {
                if known[j] || !dist[j].is_finite() {
                    continue;
                }
                if far.as_ref().map_or(true, |b| dist[j] > b.0 + 1e-9) {
                    far = Some((dist[j], k, j, prev.clone()));
                }
            }
        }
        let Some((_d, k, j, prev)) = far else { break };
        let (ss, mut gs, ls, rs, sts, nodes) = net.profile(j, &prev);
        if gs.len() < 2 {
            known[j] = true;
            z[j] = node_g[j];
            continue;
        }
        let gc = gs.clone();
        let last = gs.len() - 1;
        gs[0] = z[k];
        let ge = gs[last];
        // shallow: a portal at its ground; deep inside: closed, level with the node it is reached from
        gs[last] = if ge - z[k] < cover { ge } else { z[k] };
        let f = floor_of(&ss, &gs, &gc, &ls, &rs, &sts, (portal[k], false));
        for &(nd, at) in &nodes {
            if !known[nd] {
                let i = ss.partition_point(|&v| v < at - 1e-9).min(last);
                z[nd] = f[i];
                known[nd] = true;
            }
        }
    }
    z
}

/// m: the shortest stretch of a buried line that is a full tunnel between its boxes (boxed_shallow)
const DEEP_RUN_M: f64 = 100.0;

/// A buried line's full runs (kind 2) as boxes (1) where the ground over the floor gc - floor is less than full_cover:
/// one deep spot made the whole line under a street a full tunnel, its vault up through the street wherever only the
/// box fits (Perth's Northbridge tunnel, 6.5 m under the streets for 1.2 km, its 6.8 m tube in their carriageways). A
/// stretch as deep as a full tunnel stays one from DEEP_RUN_M on. Pure.
pub fn boxed_shallow(s: &[f64], gc: &[f64], floor: &[f64], kinds: &mut [i64], full_cover: f64) {
    let n = kinds.len();
    let mut i = 0;
    while i < n {
        if kinds[i] != 2 {
            i += 1;
            continue;
        }
        let deep = |q: usize| gc[q] - floor[q] >= full_cover;
        let mut j = i;
        while j + 1 < n && kinds[j + 1] == 2 && deep(j + 1) == deep(i) {
            j += 1;
        }
        if !deep(i) || s[j] - s[i] < DEEP_RUN_M {
            kinds[i..=j].fill(1);
        }
        i = j + 1;
    }
}

/// Do a line's full tubes (kind 2) have less than full_cover of ground over the floor along more than half of them?
/// Perth's Northbridge Tunnel, once its portals lay at the motorway's height, needed no digging, and one deep spot made
/// 1.4 km of it a full tube, its crown in the streets 6 m over the road. A tube through a hill is shallow only at its
/// mouths. Pure.
pub fn mostly_shallow(s: &[f64], gc: &[f64], floor: &[f64], kinds: &[i64], full_cover: f64) -> bool {
    let (mut shallow, mut all) = (0.0, 0.0);
    for i in 1..kinds.len() {
        if kinds[i] == 2 && kinds[i - 1] == 2 {
            all += s[i] - s[i - 1];
            if gc[i] - floor[i] < full_cover {
                shallow += s[i] - s[i - 1];
            }
        }
    }
    2.0 * shallow > all
}

/// roads.tunnel_side_ground: the ground beside a tunnel line as the burial reads it (buried_floor's side_l / side_r,
/// close_gaps'): per sample i of the line (ground gc), the ground at m offsets going outwards on its left
/// (left[i * m + j]) and on its right. The nearest offset's, unless the line lies in a trench the ground shows: a wall
/// on both sides within the offsets (the ground stepping up wall_m or more from one offset to the next, or 1.6 wall_m
/// over two, to trench_m or more over the line), then the lower wall's top on both sides. One offset saw the floor of a wide trench as flat
/// ground: I-395's cut through Washington is 45-75 m across, its carriageway 20-60 m from the walls, and the tunnel
/// was dug 6.5 m under the trench it runs in (2026-11-12). A sample between two trench stretches less than join_m
/// apart is in the trench too (a lid or a bridge the elevation holds over it). A valley or a hillside (the ground
/// rising gently, or on one side) is no trench. Pure.
#[allow(clippy::too_many_arguments)]
pub fn side_ground(gc: &[f64], left: &[f64], right: &[f64], m: usize, s: &[f64], wall_m: f64, trench_m: f64,
                   join_m: f64) -> (Vec<f64>, Vec<f64>) {
    side_ground_held(gc, left, right, m, s, wall_m, trench_m, join_m, &[])
}

/// The marker in buried_floor's side arrays (both sides) of a sample where the tunnel's road is at the ground: a road
/// on the ground joins it there (join_arcs).
pub const HELD: f64 = f64::INFINITY;

/// The stretches (from, to: arcs) of a tunnel line xy (k, 2 flat; arcs s) where a road on the ground (pts rows
/// starts[r]..starts[r + 1]) that ends on it (within tol m) runs beside it, nearer than `clear` m: a slip road merging
/// into the tunnel's carriageway, or forking off it at its portal, does so at the ground, and the two run at one
/// height until they are a carriageway apart, so the tunnel is not under that ground there (Bologna's Viale Sandro
/// Pertini, mapped as a 580 m tunnel under a roundabout: buried, it ramped down from the fork beside the slip road up
/// to the roundabout, a 1 m ledge between them, 2026-11-12). The road it goes on from at a portal leaves it at once
/// (a stretch of no length). Pure.
pub fn join_arcs(xy: &[f64], s: &[f64], pts: &[f64], starts: &[i64], tol: f64, clear: f64) -> Vec<(f64, f64)> {
    let n = s.len();
    let mut out = Vec::new();
    if n < 2 || xy.len() != 2 * n {
        return out;
    }
    // (distance to the line, the arc there)
    let near = |px: f64, py: f64| -> (f64, f64) {
        let (mut best, mut arc) = (f64::INFINITY, 0.0);
        for i in 0..n - 1 {
            let (ax, ay, bx, by) = (xy[2 * i], xy[2 * i + 1], xy[2 * i + 2], xy[2 * i + 3]);
            let (dx, dy) = (bx - ax, by - ay);
            let l2 = dx * dx + dy * dy;
            let t = if l2 > 0.0 { (((px - ax) * dx + (py - ay) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
            let d = ((px - ax - t * dx).sq() + (py - ay - t * dy).sq()).sqrt();
            if d < best {
                best = d;
                arc = s[i] + t * (s[i + 1] - s[i]);
            }
        }
        (best, arc)
    };
    const STEP_M: f64 = 4.0;
    for r in 0..starts.len().saturating_sub(1) {
        let (a, b) = (starts[r] as usize, starts[r + 1] as usize);
        if b < a + 2 || 2 * b > pts.len() {
            continue;
        }
        for fwd in [true, false] {
            let idx: Vec<usize> = if fwd { (a..b).collect() } else { (a..b).rev().collect() };
            let (d0, a0) = near(pts[2 * idx[0]], pts[2 * idx[0] + 1]);
            if d0 >= tol {
                continue;
            }
            let (mut lo, mut hi) = (a0, a0);
            'walk: for w in idx.windows(2) {
                let (px, py, qx, qy) = (pts[2 * w[0]], pts[2 * w[0] + 1], pts[2 * w[1]], pts[2 * w[1] + 1]);
                let len = ((qx - px).sq() + (qy - py).sq()).sqrt();
                let m = (len / STEP_M).ceil().max(1.0) as usize;
                for k in 1..=m {
                    let t = k as f64 / m as f64;
                    let (d, arc) = near(px + t * (qx - px), py + t * (qy - py));
                    if d >= clear {
                        break 'walk;
                    }
                    lo = lo.min(arc);
                    hi = hi.max(arc);
                }
            }
            out.push((lo, hi));
        }
    }
    out.sort_by(|a, b| a.partial_cmp(b).unwrap());
    out
}

/// side_ground, the samples within the stretches `held` (and the nearest to each) marked HELD on both sides.
#[allow(clippy::too_many_arguments)]
pub fn side_ground_held(gc: &[f64], left: &[f64], right: &[f64], m: usize, s: &[f64], wall_m: f64, trench_m: f64,
                        join_m: f64, held: &[(f64, f64)]) -> (Vec<f64>, Vec<f64>) {
    let (mut sl, mut sr) = side_ground_bare(gc, left, right, m, s, wall_m, trench_m, join_m);
    for &(from, to) in held {
        let mid = 0.5 * (from + to);
        let i = s.partition_point(|&v| v < mid);
        let near = if i > 0 && (i >= s.len() || mid - s[i - 1] <= s[i] - mid) { i - 1 } else { i };
        for q in 0..sl.len() {
            if q == near || (s[q] >= from && s[q] <= to) {
                sl[q] = HELD;
                sr[q] = HELD;
            }
        }
    }
    (sl, sr)
}

#[allow(clippy::too_many_arguments)]
fn side_ground_bare(gc: &[f64], left: &[f64], right: &[f64], m: usize, s: &[f64], wall_m: f64, trench_m: f64,
                    join_m: f64) -> (Vec<f64>, Vec<f64>) {
    let n = gc.len();
    if m == 0 || left.len() != n * m || right.len() != n * m || s.len() != n {
        return (vec![f64::NAN; n], vec![f64::NAN; n]);
    }
    // the top of the wall on one side (NaN: none)
    let wall = |side: &[f64], i: usize| -> f64 {
        // (a step of wall_m from one offset to the next, or of 1.6 wall_m over two: an earth cutting's slope)
        let (mut prev, mut prev2) = (gc[i], gc[i]);
        for j in 0..m {
            let v = side[i * m + j];
            if !v.is_finite() || !prev.is_finite() || !prev2.is_finite() {
                prev2 = prev;
                prev = v;
                continue;
            }
            if (v - prev >= wall_m || v - prev2 >= 1.6 * wall_m) && v - gc[i] >= trench_m {
                // (the wall's top: the offsets from here on while they still climb)
                let mut top = v;
                for q in j + 1..m {
                    let w = side[i * m + q];
                    if w.is_finite() && w >= top {
                        top = w;
                    } else {
                        break;
                    }
                }
                return top;
            }
            prev2 = prev;
            prev = v;
        }
        f64::NAN
    };
    let mut top = vec![f64::NAN; n];
    for i in 0..n {
        if !gc[i].is_finite() {
            continue;
        }
        let (l, r) = (wall(left, i), wall(right, i));
        if l.is_finite() && r.is_finite() {
            top[i] = l.min(r);
        }
    }
    // a short stretch between two trench stretches: in the trench (the nearer one's top)
    let mut i = 0;
    while i < n {
        if top[i].is_finite() {
            i += 1;
            continue;
        }
        let mut j = i;
        while j + 1 < n && !top[j + 1].is_finite() {
            j += 1;
        }
        if i > 0 && j + 1 < n && s[j + 1] - s[i - 1] < join_m {
            for q in i..=j {
                top[q] = if s[q] - s[i - 1] <= s[j + 1] - s[q] { top[i - 1] } else { top[j + 1] };
            }
        }
        i = j + 1;
    }
    let mut sl = vec![f64::NAN; n];
    let mut sr = vec![f64::NAN; n];
    for i in 0..n {
        if top[i].is_finite() {
            sl[i] = top[i].max(gc[i] + trench_m);
            sr[i] = sl[i];
        } else {
            sl[i] = left[i * m];
            sr[i] = right[i * m];
        }
    }
    (sl, sr)
}

/// side_ground_held for Python: (side_l, side_r), held at the ground roads' joins (join_arcs: the line xy (k, 2) flat,
/// the ground roads' points pts (flat) and row starts; tol, clear).
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn tunnel_side_ground<'py>(py: Python<'py>, gc: PyReadonlyArray1<'py, f64>, left: PyReadonlyArray1<'py, f64>,
                               right: PyReadonlyArray1<'py, f64>, m: usize, s: PyReadonlyArray1<'py, f64>,
                               wall_m: f64, trench_m: f64, join_m: f64, xy: PyReadonlyArray1<'py, f64>,
                               pts: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>, tol: f64,
                               clear: f64)
                               -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>) {
    let s = s.as_slice().unwrap();
    let held = join_arcs(xy.as_slice().unwrap(), s, pts.as_slice().unwrap(), starts.as_slice().unwrap(), tol, clear);
    let (l, r) = side_ground_held(gc.as_slice().unwrap(), left.as_slice().unwrap(), right.as_slice().unwrap(), m, s,
                                  wall_m, trench_m, join_m, &held);
    (l.into_pyarray(py), r.into_pyarray(py))
}

/// kinds with each open gap shorter than gap_m between two covered runs (inside the tunnel, not at a portal) covered
/// (the lower kind beside it) unless the ground beside it shows a cutting there (both sides trench_m or more over the
/// ground over the line, on average): the map has the road in a tunnel all along, and a gully crossing over it (the
/// DEM down at the road's level for a few metres) is not daylight: the Schöllenen's galleries stood as two short tubes
/// with a 12 m open road between them (GitHub #1160: "should be one long tunnel"); an open cutting between a park's
/// bridges stays open (Central Park's transverses). Pure.
pub fn close_gaps(s: &[f64], gc: &[f64], side_l: &[f64], side_r: &[f64], kinds: &mut [i64], gap_m: f64,
                  trench_m: f64) {
    let n = kinds.len();
    if n < 3 || s.len() != n || gc.len() != n || side_l.len() != n || side_r.len() != n {
        return;
    }
    let mut q = 0;
    while q < n {
        if kinds[q] != 0 {
            q += 1;
            continue;
        }
        let mut e = q;
        while e + 1 < n && kinds[e + 1] == 0 {
            e += 1;
        }
        if q > 0 && e + 1 < n && s[e + 1] - s[q - 1] < gap_m {
            let (mut sum, mut m) = (0.0, 0usize);
            for v in q..=e {
                let d = side_l[v].min(side_r[v]) - gc[v];
                if d.is_finite() {
                    sum += d;
                    m += 1;
                }
            }
            let cut = m > 0 && sum / m as f64 >= trench_m;
            if m > 0 && !cut {
                let kind = kinds[q - 1].min(kinds[e + 1]);
                for v in q..=e {
                    kinds[v] = kind;
                }
            }
        }
        q = e + 1;
    }
}

fn median(mut v: Vec<f64>) -> f64 {
    v.retain(|x| x.is_finite());
    if v.is_empty() {
        return f64::NAN;
    }
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let n = v.len();
    if n % 2 == 1 { v[n / 2] } else { 0.5 * (v[n / 2 - 1] + v[n / 2]) }
}

/// roads.portal_cover: kinds (per sample at arc s; 0 open, 1 low arch, 2 full) with a major road's open run at either
/// end of its tunnel covered (1) from the section it leads into outwards as far as the ground over the floor (cover)
/// stays `shallow` or more: the map's portal is a cut-and-cover box under shallow ground there (Göschenen's Gotthard
/// portal, 2026-10-28), but its portal stands where that ground ends; covered whole (by the run's median), a ramp
/// leaving a street at grade stood as a 5 m box out of the street, across the street it leaves (I-395 in
/// Washington). An open stub left at the end shorter than min_m: the run covered whole as before; a run shorter than
/// min_m with its median cover shallow or more takes the kind it leads into (CA-1's Tom Lantos tube, 2026-11-09). Pure.
#[pyfunction]
pub fn tunnel_portal_cover<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, cover: PyReadonlyArray1<'py, f64>,
                                s: PyReadonlyArray1<'py, f64>, shallow: f64, min_m: f64, run_rule: bool)
                                -> Bound<'py, PyArray1<i64>> {
    portal_cover(kinds.as_slice().unwrap(), cover.as_slice().unwrap(), s.as_slice().unwrap(), shallow, min_m, run_rule)
        .into_pyarray(py)
}

pub fn portal_cover(kinds: &[i64], cover: &[f64], s: &[f64], shallow: f64, min_m: f64, run_rule: bool) -> Vec<i64> {
    let mut k = kinds.to_vec();
    let n = k.len();
    if n == 0 || !k.iter().any(|&v| v > 0) || cover.len() != n || s.len() != n {
        return k;
    }
    for fwd in [true, false] {
        let idx: Vec<usize> = if fwd { (0..n).collect() } else { (0..n).rev().collect() };
        let Some(pos) = idx.iter().position(|&q| k[q] != 0) else { continue };
        if pos == 0 {
            continue;
        }
        let run = &idx[..pos]; // from the end inwards
        let nxt = idx[pos];
        let med = median(run.iter().map(|&q| cover[q]).collect());
        if (s[nxt] - s[run[0]]).abs() < min_m {
            if med >= shallow {
                for &q in run {
                    k[q] = k[nxt];
                }
            }
            continue;
        }
        if !run_rule {
            // (the median rule alone, BNE_TUNNEL_PORTAL_RUN=off: the whole run or none of it)
            if med >= shallow {
                for &q in run {
                    k[q] = 1;
                }
            }
            continue;
        }
        // from the section it leads into outwards: covered while the ground over the floor stays shallow or more
        let m =run.iter().rev().take_while(|&&q| cover[q].is_finite() && cover[q] >= shallow).count();
        if m == 0 {
            continue;
        }
        let first = run.len() - m; // (the outermost covered sample's place in run)
        let stub = (s[run[first]] - s[run[0]]).abs();
        let from = if stub < min_m && med >= shallow { 0 } else { first };
        for &q in &run[from..] {
            k[q] = 1;
        }
    }
    k
}

/// kinds (per sample at arc s; 0 open, 1 a low arch or box, 2 a full tube) with a full tube's shallow mouth low: where
/// the ground over the floor (cover) `look` m inside a mouth is under the tube's height `high`, the tube stood out of the
/// ground there by as much. From that mouth to where the ground is `soil` over it the section is a low one, sized from
/// its own cover, if that is min_m or more and as much is left of the full tube. A mouth: beside an open section, or the
/// part's end unless it goes on there inside the hill (pinned). Pure.
#[allow(clippy::too_many_arguments)]
pub fn low_mouths(kinds: &[i64], cover: &[f64], s: &[f64], high: f64, soil: f64, look: f64, min_m: f64,
                  pinned: [bool; 2]) -> Vec<i64> {
    let mut k = kinds.to_vec();
    let n = k.len();
    if cover.len() != n || s.len() != n {
        return k;
    }
    let mut a = 0;
    while a < n {
        let mut b = a;
        while b + 1 < n && kinds[b + 1] == kinds[a] {
            b += 1;
        }
        if kinds[a] == 2 {
            let at = [a, b];
            for e in 0..2 {
                let mouth = if e == 0 {
                    if a == 0 { !pinned[0] } else { kinds[a - 1] == 0 }
                } else if b + 1 == n { !pinned[1] } else { kinds[b + 1] == 0 };
                let run: Vec<usize> = if e == 0 { (a..=b).collect() } else { (a..=b).rev().collect() };
                let d = |q: usize| (s[q] - s[at[e]]).abs();
                let Some(&inside) = run.iter().find(|&&q| d(q) >= look) else { continue };
                if !mouth || !(cover[inside] < high) {
                    continue;
                }
                let Some(m) = run.iter().position(|&q| d(q) >= look && !(cover[q] < high + soil)) else { continue };
                let last = *run.last().unwrap();
                if d(run[m]) >= min_m && (s[last] - s[run[m]]).abs() >= min_m && k[run[m]] == 2 {
                    for &q in &run[..m] {
                        k[q] = 1;
                    }
                }
            }
        }
        a = b + 1;
    }
    k
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_low_mouths<'py>(py: Python<'py>, kinds: PyReadonlyArray1<'py, i64>, cover: PyReadonlyArray1<'py, f64>,
                              s: PyReadonlyArray1<'py, f64>, high: f64, soil: f64, look: f64, min_m: f64,
                              pinned0: bool, pinned1: bool) -> Bound<'py, PyArray1<i64>> {
    low_mouths(kinds.as_slice().unwrap(), cover.as_slice().unwrap(), s.as_slice().unwrap(), high, soil, look, min_m,
               [pinned0, pinned1]).into_pyarray(py)
}

#[cfg(test)]
mod low_mouth_tests {
    use super::low_mouths;

    #[test]
    fn a_full_tube_is_low_where_it_would_stand_out_of_the_ground() {
        let run = |k: &[i64], c: &[f64], pinned| {
            low_mouths(k, c, &(0..k.len()).map(|i| i as f64 * 5.0).collect::<Vec<_>>(), 6.8, 0.5, 10.0, 8.0, pinned)
        };
        let c = [4.5, 4.8, 5.0, 6.0, 7.0, 7.4, 9.0, 12.0, 12.0, 12.0];
        assert_eq!(run(&[2; 10], &c, [false, true]), vec![1, 1, 1, 1, 1, 2, 2, 2, 2, 2]);
        let r: Vec<f64> = c.iter().rev().cloned().collect();
        assert_eq!(run(&[2; 10], &r, [true, false]), vec![2, 2, 2, 2, 2, 1, 1, 1, 1, 1]);
        // inside the hill, after a low box, or under ground that rises over it within `look`: as it was
        assert_eq!(run(&[2; 10], &c, [true, true]), vec![2; 10]);
        assert_eq!(run(&[1, 2, 2, 2, 2, 2, 2, 2, 2, 2], &c, [false, true])[1], 2);
        assert_eq!(run(&[2; 5], &[2.0, 5.0, 7.0, 9.0, 12.0], [false, true]), vec![2; 5]);
        // beside an open section; and never the whole tube
        assert_eq!(run(&[0, 2, 2, 2, 2, 2, 2, 2, 2, 2], &c, [false, true]), vec![0, 1, 1, 1, 1, 2, 2, 2, 2, 2]);
        assert_eq!(run(&[2; 5], &[4.0, 5.0, 5.0, 6.0, 7.0], [false, true]), vec![2; 5]);
    }
}

/// (654, BNE_ROADSYS=surface) The sections of an underwater tunnel's part (subsea's floor; 1 a low box, 2 a full tube,
/// never 0): inside the mapped tunnel the road is never open for want of cover (the tunnel record's rule, tunnel plan
/// 4.2), so the dry stretches between a portal and the water are the cut-and-cover box they are, under the ground or
/// a mound over its roof. A full tube where the ground (or the water's surface over it) is `need` or more over the
/// floor; a low box elsewhere; a full run shorter than full_min_m that is not the whole part a low box too (a bump in
/// the ground over the box, not a tube between two boxes). Was: open below `need` (cover >= TUNNEL_COVER or open):
/// Fort McHenry's four bores open trenches for 1,090-1,250 ft from the west portal across the port's lots and through
/// the east portal's ventilation building, 5-9 m tube stubs at the portals and 140-190 ft open gaps at the shore
/// (the player's "broken entrances that stretch for hundreds of feet", 2026-11-26). Pure.
pub fn underwater_kinds(s: &[f64], cover: &[f64], need: f64, full_min_m: f64) -> Vec<i64> {
    let n = cover.len().min(s.len());
    let mut k: Vec<i64> = (0..n).map(|i| if cover[i] >= need { 2 } else { 1 }).collect();
    if n == 0 || k.iter().all(|&v| v == 2) {
        return k;
    }
    let mut q = 0;
    while q < n {
        let mut e = q;
        while e + 1 < n && k[e + 1] == k[q] {
            e += 1;
        }
        // (a run's extent: from the sample shared with the run before to the one shared with the run after)
        let a = if q > 0 { s[q - 1] } else { s[q] };
        let b = if e + 1 < n { s[e + 1] } else { s[e] };
        if k[q] == 2 && b - a < full_min_m {
            for v in &mut k[q..=e] {
                *v = 1;
            }
        }
        q = e + 1;
    }
    k
}

/// The sections of an underwater tunnel's part in the standard roads (0 open, 1 a low box, 2 a full tube): a full tube
/// where the ground (or the water over it) is `need` or more over the floor; on the way down to it on land a low box
/// from where one fits, `fits` or more. It was an open trench there up to `need`: 100 to 200 m of the Holland Tunnel's
/// and Mobile's Wallace Tunnel's ramps, 6 to 8 m under the streets lying over them (the ground on such a ramp came out
/// half way up to the street, a ridge in the lanes). A box is built only next to a full tube, at least min_m long, and
/// an open gap shorter than min_m between two of them is not left. Pure.
pub fn underwater_land_kinds(s: &[f64], cover: &[f64], need: f64, fits: f64, min_m: f64) -> Vec<i64> {
    const DIP_M: f64 = 0.5;
    let n = cover.len().min(s.len());
    let mut k: Vec<i64> = (0..n).map(|i| if cover[i] >= need { 2 } else { 0 }).collect();
    let full = k.clone();
    let mut q = 0;
    while q < n {
        if full[q] != 0 {
            q += 1;
            continue;
        }
        let mut e = q;
        while e + 1 < n && full[e + 1] == 0 {
            e += 1;
        }
        // (from each full tube beside this stretch, as far as a box fits)
        let (mut lo, mut hi) = (q, e + 1); // covered: q..lo and hi..=e
        // (up to the last sample one fits at, over dips of less than DIP_M: under a level street the cover is 6.0 to
        // 6.2 m for hundreds of metres, and the first 5.9 left the Hugh L. Carey Tunnel open from there on, 35 to 160 m)
        if q > 0 {
            for i in (q..=e).take_while(|&i| cover[i] >= fits - DIP_M) {
                if cover[i] >= fits {
                    lo = i + 1;
                }
            }
        }
        if e + 1 < n {
            for i in (lo..=e).rev().take_while(|&i| cover[i] >= fits - DIP_M) {
                if cover[i] >= fits {
                    hi = i;
                }
            }
        }
        if lo < hi && q > 0 && e + 1 < n && s[hi.min(n - 1)] - s[lo.max(1) - 1] < min_m && (lo..hi).all(|i| cover[i] >= fits - 1.0) {
            hi = lo;
        }
        if lo > q && (s[lo - 1] - s[q - 1] >= min_m || lo == hi) {
            k[q..lo].fill(1);
        }
        if hi <= e && (s[e + 1] - s[hi] >= min_m || lo == hi) {
            k[hi..=e].fill(1);
        }
        q = e + 1;
    }
    k
}

#[pyfunction]
pub fn tunnel_underwater_land_kinds<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, cover: PyReadonlyArray1<'py, f64>,
                                         need: f64, fits: f64, min_m: f64) -> Bound<'py, PyArray1<i64>> {
    underwater_land_kinds(s.as_slice().unwrap(), cover.as_slice().unwrap(), need, fits, min_m).into_pyarray(py)
}

#[pyfunction]
pub fn tunnel_underwater_kinds<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, cover: PyReadonlyArray1<'py, f64>,
                                    need: f64, full_min_m: f64) -> Bound<'py, PyArray1<i64>> {
    underwater_kinds(s.as_slice().unwrap(), cover.as_slice().unwrap(), need, full_min_m).into_pyarray(py)
}

/// The squared distance from point p to the segment a-b (no hypot: sqrt-free, IEEE products and sums only, the same
/// bits on every platform).
fn seg_d2(p: [f64; 2], a: [f64; 2], b: [f64; 2]) -> f64 {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let l2 = dx * dx + dy * dy;
    let t = if l2 > 0.0 { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
    let (ex, ey) = (a[0] + t * dx - p[0], a[1] + t * dy - p[1]);
    ex * ex + ey * ey
}

/// How many of line p's points lie within tol of line q (each a slice of [x, y]).
fn near_count(p: &[[f64; 2]], q: &[[f64; 2]], tol: f64) -> usize {
    let t2 = tol * tol;
    if q.len() == 1 {
        return p.iter().filter(|pt| {
            let (ex, ey) = (pt[0] - q[0][0], pt[1] - q[0][1]);
            ex * ex + ey * ey <= t2
        }).count();
    }
    // (the line in runs, each with its box: a point outside a run's box by over tol is not within tol of it. Two copies
    // of a 24 km tunnel, 6,000 points each, were 36 million tests, and its 31 copies 20 seconds)
    const RUN: usize = 32;
    let pad = tol * (1.0 + 1e-9) + 1e-6;
    let boxes: Vec<[f64; 4]> = (0..q.len() - 1).step_by(RUN).map(|a| {
        let run = &q[a..=(a + RUN).min(q.len() - 1)];
        run.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                        |b, v| [b[0].min(v[0]), b[1].min(v[1]), b[2].max(v[0]), b[3].max(v[1])])
    }).collect();
    p.iter().filter(|&&pt| {
        boxes.iter().enumerate().any(|(n, b)| {
            pt[0] >= b[0] - pad && pt[0] <= b[2] + pad && pt[1] >= b[1] - pad && pt[1] <= b[3] + pad
                && q[n * RUN..=((n + 1) * RUN).min(q.len() - 1)].windows(2).any(|w| seg_d2(pt, w[0], w[1]) <= t2)
        })
    }).count()
}

/// (654, BNE_ROADSYS=surface) The copies of one tunnel piece among a network's candidate parts: mapdata stitches a road's
/// copy per map cell to its own extent, and a piece's key (roads._part_keys_new: the start of its range as a fraction
/// of the copy) differs between copies, so one piece came into one network twice under two keys (I-395's motorway
/// 81bf71fa@2953504 and @2953872, round 5, 2026-11-26) and a network asked from another cell held other parts.
/// Parts i and j are one piece when they are of one feature (fid equal) and the share of the shorter's points within
/// tol of the other's line is `share` or more. Returns, per part, its group's representative: the group's first part
/// in the given order (the caller orders them best first: the home copy, the longest, the most map vertices, the key).
/// lines: flat [x0, y0, x1, y1, ...], starts: n + 1 offsets in points. Pure, order-independent grouping (union of
/// pairs), comparisons and IEEE arithmetic only.
pub fn copy_groups(fid: &[i64], starts: &[usize], xy: &[f64], tol: f64, share: f64) -> Vec<usize> {
    let n = fid.len();
    let line = |i: usize| -> Vec<[f64; 2]> {
        (starts[i]..starts[i + 1]).map(|k| [xy[2 * k], xy[2 * k + 1]]).collect()
    };
    let lines: Vec<Vec<[f64; 2]>> = (0..n).map(line).collect();
    let bbox: Vec<[f64; 4]> = lines.iter().map(|l| {
        let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        for p in l {
            b[0] = b[0].min(p[0]);
            b[1] = b[1].min(p[1]);
            b[2] = b[2].max(p[0]);
            b[3] = b[3].max(p[1]);
        }
        b
    }).collect();
    let mut root: Vec<usize> = (0..n).collect();
    fn find(r: &mut [usize], mut q: usize) -> usize {
        while r[q] != q {
            r[q] = r[r[q]];
            q = r[q];
        }
        q
    }
    for i in 0..n {
        for j in (i + 1)..n {
            if fid[i] != fid[j] || lines[i].is_empty() || lines[j].is_empty() || find(&mut root, i) == find(&mut root, j) {
                continue; // (another road's, or in one group already)
            }
            let (a, b) = (bbox[i], bbox[j]);
            if a[0] > b[2] + tol || b[0] > a[2] + tol || a[1] > b[3] + tol || b[1] > a[3] + tol {
                continue;
            }
            // (the shorter in points: its share on the other)
            let (p, q) = if lines[i].len() <= lines[j].len() { (&lines[i], &lines[j]) } else { (&lines[j], &lines[i]) };
            let m = near_count(p, q, tol);
            if (m as f64) >= share * (p.len() as f64) {
                let (ri, rj) = (find(&mut root, i), find(&mut root, j));
                if ri != rj {
                    // (the root is the group's first in order: the representative)
                    let (lo, hi) = if ri < rj { (ri, rj) } else { (rj, ri) };
                    root[hi] = lo;
                }
            }
        }
    }
    (0..n).map(|i| find(&mut root, i)).collect()
}

#[pyfunction]
pub fn tunnel_copy_groups<'py>(py: Python<'py>, fid: PyReadonlyArray1<'py, i64>, starts: PyReadonlyArray1<'py, i64>,
                               xy: PyReadonlyArray1<'py, f64>, tol: f64, share: f64) -> Bound<'py, PyArray1<i64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    copy_groups(fid.as_slice().unwrap(), &st, xy.as_slice().unwrap(), tol, share)
        .into_iter().map(|v| v as i64).collect::<Vec<i64>>().into_pyarray(py)
}

/// Per station of every bore (xy, starts: twin_hold's), the bores running beside it (twin_hold's rule: its nearest point
/// on the other bore inside that one, near parallel within cos_par, within half[a] + half[b] + gap): (segment k on that
/// bore, its fraction t), in the bores' order.
pub(crate) fn bores_beside(xy: &[f64], starts: &[usize], half: &[f64], gap: f64, cos_par: f64) -> Vec<Vec<(usize, f64)>> {
    let nb = half.len();
    let np_ = xy.len() / 2;
    let pt = |k: usize| [xy[2 * k], xy[2 * k + 1]];
    let mut chain_of = vec![0usize; np_];
    for b in 0..nb {
        for c in &mut chain_of[starts[b]..starts[b + 1]] {
            *c = b;
        }
    }
    // the bores' segments (k, k + 1 within one bore) in a grid of CELL squares by their boxes
    const CELL: f64 = 16.0;
    let hmax = half.iter().cloned().fold(0.0f64, f64::max);
    let reach = 2.0 * hmax + gap.max(0.0);
    let key = |v: f64| (v / CELL).floor() as i64;
    let mut grid: std::collections::BTreeMap<(i64, i64), Vec<usize>> = std::collections::BTreeMap::new();
    for b in 0..nb {
        for k in starts[b]..starts[b + 1].saturating_sub(1) {
            let (p, q) = (pt(k), pt(k + 1));
            for gx in key(p[0].min(q[0]))..=key(p[0].max(q[0])) {
                for gy in key(p[1].min(q[1]))..=key(p[1].max(q[1])) {
                    grid.entry((gx, gy)).or_default().push(k);
                }
            }
        }
    }
    let mut near: Vec<Vec<(usize, f64)>> = vec![Vec::new(); np_];
    let mut cand: Vec<usize> = Vec::new();
    for a in 0..nb {
        let (i0, i1) = (starts[a], starts[a + 1]);
        if i1 < i0 + 2 { continue; }
        for g in i0..i1 {
            let p = pt(g);
            let (u, v) = (pt(if g > i0 { g - 1 } else { g }), pt(if g + 1 < i1 { g + 1 } else { g }));
            let (tx, ty) = (v[0] - u[0], v[1] - u[1]);
            let tl = (tx * tx + ty * ty).sqrt();
            if !(tl > 0.0) { continue; }
            let ta = [tx / tl, ty / tl];
            cand.clear();
            for gx in key(p[0] - reach)..=key(p[0] + reach) {
                for gy in key(p[1] - reach)..=key(p[1] + reach) {
                    if let Some(v) = grid.get(&(gx, gy)) { cand.extend(v.iter().copied().filter(|&k| chain_of[k] != a)); }
                }
            }
            cand.sort_unstable();
            cand.dedup();
            // the nearest point on each other bore (the first segment of equal distance)
            let mut best: Vec<(usize, f64, usize, f64, f64)> = Vec::new();     // (bore, d2, k, t, t0)
            for &k in &cand {
                let b = chain_of[k];
                let (aa, bb) = (pt(k), pt(k + 1));
                let (dx, dy) = (bb[0] - aa[0], bb[1] - aa[1]);
                let l2 = dx * dx + dy * dy;
                if !(l2 > 0.0) { continue; }
                let t0 = ((p[0] - aa[0]) * dx + (p[1] - aa[1]) * dy) / l2;
                let t = t0.clamp(0.0, 1.0);
                let (ex, ey) = (aa[0] + t * dx - p[0], aa[1] + t * dy - p[1]);
                let d2 = ex * ex + ey * ey;
                match best.iter_mut().find(|e| e.0 == b) {
                    Some(e) => if d2 < e.1 { *e = (b, d2, k, t, t0); },
                    None => best.push((b, d2, k, t, t0)),
                }
            }
            best.sort_by(|x, y| x.0.cmp(&y.0));
            for &(b, d2, k, t, t0) in &best {
                // (inside b: not its nearest end point with the station past it)
                if (k == starts[b] && t0 < 0.0) || (k + 2 == starts[b + 1] && t0 > 1.0) { continue; }
                let lim = half[a] + half[b] + gap;
                if d2 > lim * lim { continue; }
                let (aa, bb) = (pt(k), pt(k + 1));
                let (dx, dy) = (bb[0] - aa[0], bb[1] - aa[1]);
                let l = (dx * dx + dy * dy).sqrt();
                if ((ta[0] * dx + ta[1] * dy) / l).abs() < cos_par { continue; }
                near[g].push((k, t));
            }
        }
    }
    near
}

/// (654, BNE_ROADSYS=surface) Side-by-side bores of an underwater tunnel held at one floor: the lower of the two at
/// each station, eased back to each bore's own solved floor (its pinned portal) near its ends. subsea.profiles solves
/// each bore's floor alone under its own ground line, so two bores beside each other came a few centimetres apart
/// where their floors meet: 12-14 cm lips between Fort McHenry's bore floors 260-330 ft in from its west portal
/// (2026-11-26). Modelled on the T1 record's twin rule (roadsys prof.rs twin_pairs: near parallel within cos_par,
/// apart by at most their half widths + gap): a station of bore a is held by bore b where its nearest point on b's
/// line lies inside b (not past its ends), the two run within cos_par of parallel and lie within half[a] + half[b] +
/// gap of each other; held fully while the two solved floors differ by dz_full or less, not at all from dz_off (bores
/// at two levels), smoothly between. The hold only lowers a floor (each bore's own floor is under its bounds, the
/// lower of two is too), and a floor's change is eased in over ease_m from each of its ends (with ease_grade > 0, t1g:
/// as long as the change near that end asks at that grade, at most ease_m; a portal keeps its pinned
/// height; a joint with another part keeps its solved one). Iterated to a fixpoint (a row of bores: the lowest holds
/// them all), every round from the last round's floors (Jacobi: the same answer in any order of the bores).
/// xy: flat [x0, y0, ...] of every bore's samples, z their solved floors, s their arcs; starts: n + 1 offsets in
/// samples; half: per bore its half width. Pure: comparisons, IEEE products, sums and sqrt only.
#[allow(clippy::too_many_arguments)]
pub fn twin_hold(xy: &[f64], z: &[f64], s: &[f64], starts: &[usize], half: &[f64], gap: f64, cos_par: f64,
                 dz_full: f64, dz_off: f64, ease_m: f64, ease_grade: f64, grow: f64, scale: Option<&[f64]>) -> Vec<f64> {
    let nb = half.len();
    let np_ = z.len();
    let out = z.to_vec();
    if nb < 2 || starts.len() != nb + 1 || xy.len() != 2 * np_ || s.len() != np_ || starts[nb] != np_
        || starts.windows(2).any(|w| w[1] < w[0]) {
        return out;
    }
    let mut chain_of = vec![0usize; np_];
    for b in 0..nb {
        for c in &mut chain_of[starts[b]..starts[b + 1]] {
            *c = b;
        }
    }
    let smooth = |x: f64| { let x = x.clamp(0.0, 1.0); x * x * (3.0 - 2.0 * x) };
    // per station: the bores holding it, (segment k on that bore, its fraction t, weight by the floors' difference)
    let mut held: Vec<Vec<(usize, f64, f64)>> = vec![Vec::new(); np_];
    for (g, near) in bores_beside(xy, starts, half, gap, cos_par).into_iter().enumerate() {
        for (k, t) in near {
            let zb = z[k] + t * (z[k + 1] - z[k]);
            let dz = (z[g] - zb).abs();
            let w = if dz <= dz_full { 1.0 } else if dz >= dz_off { 0.0 } else { smooth((dz_off - dz) / (dz_off - dz_full)) };
            // (659, t1j: `scale` marks the tunnels' own samples (>= 0.5) on chains carried on along their
            // approaches: an approach's station is held only by another chain's tunnel beside it (portals
            // staggered along the road: one surface across the row there), not by another approach)
            if let Some(sc) = scale {
                if sc.len() == np_ && sc[g] < 0.5 && !(sc[k] >= 0.5 && sc[k + 1] >= 0.5) { continue; }
            }
            if w > 0.0 { held[g].push((k, t, w)); }
        }
    }
    if held.iter().all(|h| h.is_empty()) {
        return out;
    }
    // the hold to its fixpoint with each station's ease (0: its own floor, 1: held fully)
    let fix = |ease: &[f64]| -> Vec<f64> {
        let mut out = z.to_vec();
        let mut nxt = out.clone();
        for _round in 0..64 {
            let mut moved = 0.0f64;
            for g in 0..np_ {
                let mut c = z[g];
                for &(k, t, w) in &held[g] {
                    let zb = out[k] + t * (out[k + 1] - out[k]);
                    if zb < z[g] { c = c.min(z[g] + w * (zb - z[g])); }
                }
                nxt[g] = z[g] + ease[g] * (c - z[g]);
                moved = moved.max((nxt[g] - out[g]).abs());
            }
            std::mem::swap(&mut out, &mut nxt);
            if moved <= 1e-7 { break; }
        }
        out
    };
    // each end's ease length: ease_m; with ease_grade > 0 (t1g) as long as the full hold's changes within ease_m of that
    // end ask (see below), at most ease_m: an end
    // whose neighbours stand at its own height there (side-by-side portals pinned to one line before the solve,
    // subsea.profiles) is held right up to it, one standing apart eased in at that grade (a fixed 40 m left Fort
    // McHenry's bore floors 0.5-15 cm apart for 40 m in from its portals, 2026-11-26)
    let mut len = vec![[ease_m, ease_m]; nb];
    if ease_grade > 0.0 && ease_m > 0.0 {
        let full = fix(&vec![1.0; np_]);
        for (b, lb) in len.iter_mut().enumerate() {
            let (i0, i1) = (starts[b], starts[b + 1]);
            // (each change near the end, less `grow` per metre from the end, over ease_grade: none where the change
            // starts at nothing and grows no faster than `grow` (the bore then takes its neighbour's own profile from
            // its pinned portal on: no kink of its own); a portal standing apart from its neighbour's floor, or a
            // neighbour beside the bore only from its second station on, asks the change over ease_grade)
            let (mut l0, mut l1) = (0.0f64, 0.0f64);
            for g in i0..i1 {
                let d = (full[g] - z[g]).abs();
                let (a0, a1) = (s[g] - s[i0], s[i1 - 1] - s[g]);
                if a0 <= ease_m { l0 = l0.max((d - grow * a0) / ease_grade); }
                if a1 <= ease_m { l1 = l1.max((d - grow * a1) / ease_grade); }
            }
            lb[0] = l0.min(ease_m);
            lb[1] = l1.min(ease_m);
        }
    }
    // each station's ease from its bore's ends
    let ease: Vec<f64> = (0..np_).map(|g| {
        let b = chain_of[g];
        let mut f = 1.0f64;
        for (e, d) in [(0usize, s[g] - s[starts[b]]), (1usize, s[starts[b + 1] - 1] - s[g])] {
            if len[b][e] > 0.0 { f = f.min(smooth(d / len[b][e])); }
        }
        f
    }).collect();
    fix(&ease)
}

#[pyfunction]
#[pyo3(signature = (xy, z, s, starts, half, gap, cos_par, dz_full, dz_off, ease_m, ease_grade=0.0, grow=0.0, scale=None))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_twin_hold<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                             s: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                             half: PyReadonlyArray1<'py, f64>, gap: f64, cos_par: f64, dz_full: f64, dz_off: f64,
                             ease_m: f64, ease_grade: f64, grow: f64, scale: Option<PyReadonlyArray1<'py, f64>>)
                             -> Bound<'py, PyArray1<f64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let sc: Option<Vec<f64>> = scale.map(|a| a.as_slice().unwrap().to_vec());
    twin_hold(xy.as_slice().unwrap(), z.as_slice().unwrap(), s.as_slice().unwrap(), &st, half.as_slice().unwrap(),
              gap, cos_par, dz_full, dz_off, ease_m, ease_grade, grow, sc.as_deref()).into_pyarray(py)
}

/// (654, BNE_ROADSYS=surface, t1g) One set of sections for side-by-side underwater bores: each bore's kinds
/// (tunnelchain underwater_kinds: 1 a low box, 2 a full tube; anything else kept as it is) lowered to a neighbour's box
/// where the two lie side by side (twin_hold's rule: the station's nearest point on the other bore inside it, near
/// parallel within cos_par, within half[a] + half[b] + gap), to a fixpoint (a row takes its lowest), then a full run
/// shorter than full_min_m a box again, and again until nothing changes (both only lower a kind: it ends). Each bore's
/// kinds came from its own cover: the Harbor Tunnel's two bores had their north boxes 95 m and 9 m long, Fort
/// McHenry's west boxes 67-360 m, so a box and a full tube of different heights stood side by side, their inner
/// walls in each other's lanes and the bores never paired as twins (2026-11-26). xy: flat [x0, y0, ...] of every
/// bore's samples, s their arcs, kinds per sample; starts: n + 1 offsets. Pure.
#[allow(clippy::too_many_arguments)]
pub fn row_kinds(xy: &[f64], s: &[f64], kinds: &[i64], starts: &[usize], half: &[f64], gap: f64, cos_par: f64,
                 full_min_m: f64) -> Vec<i64> {
    let nb = half.len();
    let np_ = kinds.len();
    let mut out = kinds.to_vec();
    if nb < 2 || starts.len() != nb + 1 || xy.len() != 2 * np_ || s.len() != np_ || starts[nb] != np_
        || starts.windows(2).any(|w| w[1] < w[0]) {
        return out;
    }
    let pt = |k: usize| [xy[2 * k], xy[2 * k + 1]];
    let mut chain_of = vec![0usize; np_];
    for b in 0..nb {
        for c in &mut chain_of[starts[b]..starts[b + 1]] { *c = b; }
    }
    const CELL: f64 = 16.0;
    let hmax = half.iter().cloned().fold(0.0f64, f64::max);
    let reach = 2.0 * hmax + gap.max(0.0);
    let key = |v: f64| (v / CELL).floor() as i64;
    let mut grid: std::collections::BTreeMap<(i64, i64), Vec<usize>> = std::collections::BTreeMap::new();
    for b in 0..nb {
        for k in starts[b]..starts[b + 1].saturating_sub(1) {
            let (p, q) = (pt(k), pt(k + 1));
            for gx in key(p[0].min(q[0]))..=key(p[0].max(q[0])) {
                for gy in key(p[1].min(q[1]))..=key(p[1].max(q[1])) {
                    grid.entry((gx, gy)).or_default().push(k);
                }
            }
        }
    }
    // per station: the neighbours' nearest samples (the nearer end of the nearest segment on each other bore)
    let mut near: Vec<Vec<usize>> = vec![Vec::new(); np_];
    let mut cand: Vec<usize> = Vec::new();
    for a in 0..nb {
        let (i0, i1) = (starts[a], starts[a + 1]);
        if i1 < i0 + 2 { continue; }
        for g in i0..i1 {
            let p = pt(g);
            let (u, v) = (pt(if g > i0 { g - 1 } else { g }), pt(if g + 1 < i1 { g + 1 } else { g }));
            let (tx, ty) = (v[0] - u[0], v[1] - u[1]);
            let tl = (tx * tx + ty * ty).sqrt();
            if !(tl > 0.0) { continue; }
            let ta = [tx / tl, ty / tl];
            cand.clear();
            for gx in key(p[0] - reach)..=key(p[0] + reach) {
                for gy in key(p[1] - reach)..=key(p[1] + reach) {
                    if let Some(v) = grid.get(&(gx, gy)) { cand.extend(v.iter().copied().filter(|&k| chain_of[k] != a)); }
                }
            }
            cand.sort_unstable();
            cand.dedup();
            let mut best: Vec<(usize, f64, usize, f64, f64)> = Vec::new();     // (bore, d2, k, t, t0)
            for &k in &cand {
                let b = chain_of[k];
                let (aa, bb) = (pt(k), pt(k + 1));
                let (dx, dy) = (bb[0] - aa[0], bb[1] - aa[1]);
                let l2 = dx * dx + dy * dy;
                if !(l2 > 0.0) { continue; }
                let t0 = ((p[0] - aa[0]) * dx + (p[1] - aa[1]) * dy) / l2;
                let t = t0.clamp(0.0, 1.0);
                let (ex, ey) = (aa[0] + t * dx - p[0], aa[1] + t * dy - p[1]);
                let d2 = ex * ex + ey * ey;
                match best.iter_mut().find(|e| e.0 == b) {
                    Some(e) => if d2 < e.1 { *e = (b, d2, k, t, t0); },
                    None => best.push((b, d2, k, t, t0)),
                }
            }
            best.sort_by(|x, y| x.0.cmp(&y.0));
            for &(b, d2, k, t, t0) in &best {
                if (k == starts[b] && t0 < 0.0) || (k + 2 == starts[b + 1] && t0 > 1.0) { continue; }
                let lim = half[a] + half[b] + gap;
                if d2 > lim * lim { continue; }
                let (aa, bb) = (pt(k), pt(k + 1));
                let (dx, dy) = (bb[0] - aa[0], bb[1] - aa[1]);
                let l = (dx * dx + dy * dy).sqrt();
                if ((ta[0] * dx + ta[1] * dy) / l).abs() < cos_par { continue; }
                near[g].push(if t < 0.5 { k } else { k + 1 });
            }
        }
    }
    if near.iter().all(|h| h.is_empty()) {
        return out;
    }
    loop {
        let mut changed = false;
        // a box beside a full tube lowers it (Jacobi rounds to a fixpoint)
        for _round in 0..np_ + 1 {
            let prev = out.clone();
            let mut moved = false;
            for g in 0..np_ {
                if prev[g] != 2 { continue; }
                if near[g].iter().any(|&j| prev[j] == 1) { out[g] = 1; moved = true; }
            }
            if !moved { break; }
            changed = true;
        }
        // a full run shorter than full_min_m: a box
        for b in 0..nb {
            let (i0, i1) = (starts[b], starts[b + 1]);
            let mut i = i0;
            while i < i1 {
                if out[i] != 2 { i += 1; continue; }
                let mut j = i;
                while j + 1 < i1 && out[j + 1] == 2 { j += 1; }
                if s[j] - s[i] < full_min_m {
                    for v in &mut out[i..=j] { *v = 1; }
                    changed = true;
                }
                i = j + 1;
            }
        }
        if !changed { break; }
    }
    out
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_row_kinds<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, s: PyReadonlyArray1<'py, f64>,
                             kinds: PyReadonlyArray1<'py, i64>, starts: PyReadonlyArray1<'py, i64>,
                             half: PyReadonlyArray1<'py, f64>, gap: f64, cos_par: f64, full_min_m: f64)
                             -> Bound<'py, PyArray1<i64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    row_kinds(xy.as_slice().unwrap(), s.as_slice().unwrap(), kinds.as_slice().unwrap(), &st, half.as_slice().unwrap(),
              gap, cos_par, full_min_m).into_pyarray(py)
}

/// (654, BNE_ROADSYS=surface, t1h) The open approaches of an underwater tunnel's portals ramped to the floor there:
/// grading plans each approach road on its own ground, and the floor's portal is pinned before the solve (subsea's
/// raw ground, its row's fitted line), so the road met the floor 0.36-0.44 m off it at Fort McHenry's east and the
/// Harbor Tunnel's north mouths, 0.40 m where the west portals moved to their row's line (the mouth's own plan grades
/// only 4 m into the tube: the approach followed it about halfway). Per portal (px, py; its floor pz in the plans'
/// datum; its way out ox, oy; the floor's grade out of the portal gout): every plan whose line passes within join_m of
/// it, heading out within cos_par, with its own height there within max_delta of the floor, is drawn to the floor's
/// own line out of the portal (pz + gout s: the terrain's squares across the mouth then lie on one plane with the floor,
/// no lip where the floor ends), eased back to its own profile along the plan (smoothstep over L = 1.5 |difference at
/// the portal| / grade, min_len..max_len) on the outer side only, and stops at its own end (the plan ends at the next
/// junction or the cell's edge); its vertex just inside the portal on the floor's line. The portals
/// in turn, each on the heights the last left. xy: flat [x0, y0, ...] of every plan's vertices, z their heights;
/// starts: n + 1 offsets. Returns the new heights and per plan whether it moved. Pure.

/// The nearest point on polyline k (samples i0..i1 of xy / z) to p: (distance, point, height there, segment, fraction
/// unclamped). None for a line of under two samples.
fn nearest_on(xy: &[f64], z: &[f64], i0: usize, i1: usize, p: [f64; 2]) -> Option<(f64, [f64; 2], f64, usize, f64)> {
    let mut best: Option<(f64, [f64; 2], f64, usize, f64)> = None;
    for k in i0..i1.saturating_sub(1) {
        let (a, b) = ([xy[2 * k], xy[2 * k + 1]], [xy[2 * k + 2], xy[2 * k + 3]]);
        let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
        let l2 = dx * dx + dy * dy;
        let t0 = if l2 > 0.0 { ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2 } else { 0.0 };
        let t = t0.clamp(0.0, 1.0);
        let q = [a[0] + t * dx, a[1] + t * dy];
        let d = ((q[0] - p[0]).powi(2) + (q[1] - p[1]).powi(2)).sqrt();
        if best.is_none_or(|b| d < b.0) {
            best = Some((d, q, z[k] + t * (z[k + 1] - z[k]), k, t0));
        }
    }
    best
}

/// nearest_on over the segments cand (their first vertices' indices, ascending) alone: the same answer where the
/// nearest of all is among them (strict comparison in order: ties to the first).
fn nearest_in(xy: &[f64], z: &[f64], cand: &[usize], p: [f64; 2]) -> Option<(f64, [f64; 2], f64, usize, f64)> {
    let mut best: Option<(f64, [f64; 2], f64, usize, f64)> = None;
    for &k in cand {
        let (a, b) = ([xy[2 * k], xy[2 * k + 1]], [xy[2 * k + 2], xy[2 * k + 3]]);
        let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
        let l2 = dx * dx + dy * dy;
        let t0 = if l2 > 0.0 { ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2 } else { 0.0 };
        let t = t0.clamp(0.0, 1.0);
        let q = [a[0] + t * dx, a[1] + t * dy];
        let d = ((q[0] - p[0]).powi(2) + (q[1] - p[1]).powi(2)).sqrt();
        if best.is_none_or(|bst| d < bst.0) {
            best = Some((d, q, z[k] + t * (z[k + 1] - z[k]), k, t0));
        }
    }
    best
}

/// Arc positions along polyline i0..i1, and the samples' points at arcs `at` (linear past its ends along its end
/// segments) with their left normals.
fn arc_of(xy: &[f64], i0: usize, i1: usize) -> Vec<f64> {
    let mut s = vec![0.0f64; i1 - i0];
    for k in i0 + 1..i1 {
        s[k - i0] = s[k - i0 - 1] + ((xy[2 * k] - xy[2 * k - 2]).powi(2) + (xy[2 * k + 1] - xy[2 * k - 1]).powi(2)).sqrt();
    }
    s
}

fn point_at(xy: &[f64], i0: usize, i1: usize, arc: &[f64], at: f64) -> ([f64; 2], [f64; 2]) {
    let n = i1 - i0;
    let mut k = 0usize;
    while k + 2 < n && arc[k + 1] < at { k += 1; }
    let (a, b) = ([xy[2 * (i0 + k)], xy[2 * (i0 + k) + 1]], [xy[2 * (i0 + k + 1)], xy[2 * (i0 + k + 1) + 1]]);
    let l = arc[k + 1] - arc[k];
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let dl = (dx * dx + dy * dy).sqrt().max(1e-12);
    let u = [dx / dl, dy / dl];
    let t = if l > 0.0 { (at - arc[k]) / l } else { 0.0 };
    ([a[0] + t * dx, a[1] + t * dy], [-u[1], u[0]])
}


/// A row of side-by-side bores: its members (part indices, ascending), the tube's line (x, y, z per point) and the
/// width of the road surface covering them all.
pub struct BoreRow {
    pub members: Vec<usize>,
    pub line: Vec<[f64; 3]>,
    pub width: f64,
}

/// (654, BNE_ROADSYS=surface, t1g) Rows of three or more side-by-side tunnel bores, one tube round them all (roads.
/// twin_tunnels pairs two: Fort McHenry's four 14 m bores 11-15 m apart were two twin tubes whose inner walls stood in
/// the neighbouring bores' lanes, 2026-11-26). Two parts are beside each other by twin_tunnels' rule, both ways (each
/// near the other, under half[a] + half[b] + extra, for `share` of its samples every `step` m; their floors within
/// dz_max at those samples); never two parts of one road (`road`: its id per part) nor one going on from the other's
/// end (ends within join_m heading away from there opposite ways). The rows are the connected sets of three or more.
/// A row's tube runs along its longest member (the first of equal length), its line offset to the middle of the row's
/// road surfaces and as long as every member's reach along it (beyond the longest's ends: straight on), its width the
/// surfaces' outer edges apart (medians over the stations where every member lies beside it), its height the members'
/// floors' mean at each station every line_step m (they are held at one floor, twin_hold). xy: flat [x0, y0, ...]
/// of every part's points, z their floors; starts: n + 1 offsets. Pure.
#[allow(clippy::too_many_arguments)]
pub fn bore_rows(xy: &[f64], z: &[f64], starts: &[usize], half: &[f64], road: &[i64], extra: f64, share: f64,
                 dz_max: f64, step: f64, line_step: f64, join_m: f64) -> (Vec<i64>, Vec<BoreRow>) {
    let nb = half.len();
    let mut label = vec![-1i64; nb];
    if starts.len() != nb + 1 || road.len() != nb || z.len() * 2 != xy.len() || starts[nb] != z.len()
        || starts.windows(2).any(|w| w[1] < w[0]) || !(step > 0.0) {
        return (label, Vec::new());
    }
    let ok: Vec<bool> = (0..nb).map(|b| starts[b + 1] >= starts[b] + 2).collect();
    let arcs: Vec<Vec<f64>> = (0..nb).map(|b| if ok[b] { arc_of(xy, starts[b], starts[b + 1]) } else { vec![] }).collect();
    let pt = |k: usize| [xy[2 * k], xy[2 * k + 1]];
    // each part's samples every `step` m (numpy linspace's count) with their floors
    let samples: Vec<Vec<([f64; 2], f64)>> = (0..nb).map(|b| {
        if !ok[b] { return vec![]; }
        let a = &arcs[b];
        let l = *a.last().unwrap();
        let ns = 2usize.max((l / step) as usize + 1);
        (0..ns).map(|i| {
            let at = l * i as f64 / (ns - 1) as f64;
            let (p, _) = point_at(xy, starts[b], starts[b + 1], a, at);
            let mut k = 0usize;
            while k + 2 < a.len() && a[k + 1] < at { k += 1; }
            let seg = a[k + 1] - a[k];
            let t = if seg > 0.0 { ((at - a[k]) / seg).clamp(0.0, 1.0) } else { 0.0 };
            (p, z[starts[b] + k] + t * (z[starts[b] + k + 1] - z[starts[b] + k]))
        }).collect()
    }).collect();
    let beside_of = |a: usize, b: usize| -> bool {
        let reach = half[a] + half[b] + extra;
        let mut near = 0usize;
        for &(p, za) in &samples[a] {
            if let Some((d, _q, zb, _k, _t)) = nearest_on(xy, z, starts[b], starts[b + 1], p) {
                if d < reach {
                    if (za - zb).abs() > dz_max { return false; }
                    near += 1;
                }
            }
        }
        !samples[a].is_empty() && near as f64 / samples[a].len() as f64 >= share
    };
    let goes_on = |a: usize, b: usize| -> bool {
        for ea in [0usize, 1] {
            for eb in [0usize, 1] {
                let (ia, na) = if ea == 0 { (starts[a], starts[a] + 1) } else { (starts[a + 1] - 1, starts[a + 1] - 2) };
                let (ib, nb_) = if eb == 0 { (starts[b], starts[b] + 1) } else { (starts[b + 1] - 1, starts[b + 1] - 2) };
                let (pa, pb) = (pt(ia), pt(ib));
                if ((pa[0] - pb[0]).powi(2) + (pa[1] - pb[1]).powi(2)).sqrt() > join_m { continue; }
                let (qa, qb) = (pt(na), pt(nb_));
                if (qa[0] - pa[0]) * (qb[0] - pb[0]) + (qa[1] - pa[1]) * (qb[1] - pb[1]) < 0.0 { return true; }
            }
        }
        false
    };
    let mut root: Vec<usize> = (0..nb).collect();
    fn find(r: &mut [usize], mut i: usize) -> usize {
        while r[i] != i { r[i] = r[r[i]]; i = r[i]; }
        i
    }
    for a in 0..nb {
        if !ok[a] { continue; }
        for b in a + 1..nb {
            if !ok[b] || road[a] == road[b] || goes_on(a, b) { continue; }
            if !(beside_of(a, b) && beside_of(b, a)) { continue; }
            let (ra, rb) = (find(&mut root, a), find(&mut root, b));
            if ra != rb { root[ra.max(rb)] = ra.min(rb); }
        }
    }
    let mut comps: std::collections::BTreeMap<usize, Vec<usize>> = std::collections::BTreeMap::new();
    for b in 0..nb {
        if ok[b] {
            let r = find(&mut root, b);
            comps.entry(r).or_default().push(b);
        }
    }
    let mut rows = Vec::new();
    for (_r, m) in comps {
        if m.len() < 3 { continue; }
        // the longest member carries the line
        let rf = *m.iter().max_by(|&&a, &&b| arcs[a].last().unwrap().total_cmp(arcs[b].last().unwrap())
            .then(b.cmp(&a))).unwrap();
        let (r0, r1) = (starts[rf], starts[rf + 1]);
        let ra = &arcs[rf];
        let lr = *ra.last().unwrap();
        // a point's place along the reference (straight on past its ends)
        let along = |p: [f64; 2]| -> f64 {
            let (_d, _q, _z, kg, t0) = nearest_on(xy, z, r0, r1, p).unwrap();
            let k = kg - r0;
            let seg = ra[k + 1] - ra[k];
            if k == 0 && t0 < 0.0 { t0 * seg } else if k + 2 == ra.len() && t0 > 1.0 { lr + (t0 - 1.0) * seg }
            else { ra[k] + t0.clamp(0.0, 1.0) * seg }
        };
        let span: Vec<(f64, f64)> = m.iter().map(|&b| {
            let (u, v) = (along(pt(starts[b])), along(pt(starts[b + 1] - 1)));
            (u.min(v), u.max(v))
        }).collect();
        let s_lo = span.iter().map(|v| v.0).fold(f64::INFINITY, f64::min);
        let s_hi = span.iter().map(|v| v.1).fold(f64::NEG_INFINITY, f64::max);
        if !(s_hi > s_lo) { continue; }
        let ns = 2usize.max(((s_hi - s_lo) / line_step.max(0.5)).ceil() as usize + 1);
        let mut st: Vec<(f64, [f64; 2], [f64; 2], usize, f64, f64, f64)> = Vec::with_capacity(ns);     // (s, P, n, count, lo, hi, z)
        for i in 0..ns {
            let s = s_lo + (s_hi - s_lo) * i as f64 / (ns - 1) as f64;
            let (p, n) = point_at(xy, r0, r1, ra, s);
            let (mut lo, mut hi, mut zs, mut cnt) = (f64::INFINITY, f64::NEG_INFINITY, 0.0f64, 0usize);
            for (j, &b) in m.iter().enumerate() {
                if s < span[j].0 - 1e-9 || s > span[j].1 + 1e-9 { continue; }
                let Some((_d, q, zq, _k, _t)) = nearest_on(xy, z, starts[b], starts[b + 1], p) else { continue };
                let o = (q[0] - p[0]) * n[0] + (q[1] - p[1]) * n[1];
                lo = lo.min(o - half[b]);
                hi = hi.max(o + half[b]);
                zs += zq;
                cnt += 1;
            }
            st.push((s, p, n, cnt, lo, hi, if cnt > 0 { zs / cnt as f64 } else { f64::NAN }));
        }
        let most = st.iter().map(|v| v.3).max().unwrap_or(0);
        if most < 2 { continue; }
        let ws: Vec<f64> = st.iter().filter(|v| v.3 == most).map(|v| v.5 - v.4).collect();
        let cs: Vec<f64> = st.iter().filter(|v| v.3 == most).map(|v| 0.5 * (v.4 + v.5)).collect();
        let (width, c) = (median(ws), median(cs));
        let line: Vec<[f64; 3]> = st.iter().filter(|v| v.6.is_finite())
            .map(|v| [v.1[0] + v.2[0] * c, v.1[1] + v.2[1] * c, v.6]).collect();
        if line.len() < 2 { continue; }
        for &b in &m { label[b] = rows.len() as i64; }
        rows.push(BoreRow { members: m, line, width });
    }
    (label, rows)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn tunnel_bore_rows<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                             starts: PyReadonlyArray1<'py, i64>, half: PyReadonlyArray1<'py, f64>,
                             road: PyReadonlyArray1<'py, i64>, extra: f64, share: f64, dz_max: f64, step: f64,
                             line_step: f64, join_m: f64)
                             -> (Bound<'py, PyArray1<i64>>, Vec<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<f64>>, f64)>) {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let (label, rows) = bore_rows(xy.as_slice().unwrap(), z.as_slice().unwrap(), &st, half.as_slice().unwrap(),
                                  road.as_slice().unwrap(), extra, share, dz_max, step, line_step, join_m);
    let rows = rows.into_iter().map(|r| (r.members.iter().map(|&v| v as i64).collect::<Vec<i64>>().into_pyarray(py),
                                         r.line.iter().flatten().copied().collect::<Vec<f64>>().into_pyarray(py),
                                         r.width)).collect();
    (label.into_pyarray(py), rows)
}

/// The graded approach has priority over soil added for an adjacent box.
/// A mouth is described by its endpoint, inward unit tangent and floor grade.
struct MouthApron {
    origin: [f64; 3],
    tangent: [f64; 2],
    grade: f64,
    half: f64,
    band: f64,
}

impl MouthApron {
    fn new(p: [f64; 3], next: [f64; 3], half: f64, band: f64) -> Option<Self> {
        let (dx, dy) = (next[0] - p[0], next[1] - p[1]);
        let len = dx.dhypot(dy);
        if len <= 0.0 || band <= 0.0 { return None; }
        Some(Self { origin: p, tangent: [dx / len, dy / len], grade: (next[2] - p[2]) / len, half, band })
    }

    fn restore(&self, x: f64, y: f64, base: f64, raised: f64) -> f64 {
        let (dx, dy) = (x - self.origin[0], y - self.origin[1]);
        let s = dx * self.tangent[0] + dy * self.tangent[1];
        let d = (dy * self.tangent[0] - dx * self.tangent[1]).abs();
        if s < -2.0 * self.band || s > self.band || d >= self.half { return raised; }
        let w = (2.0 + s / self.band).clamp(0.0, 1.0) * (self.half - d).min(1.0);
        if w <= 0.0 { return raised; }
        if !base.is_finite() { return base; }  // the coarse clearance pass must read this lane
        let target = base.max(self.origin[2] + s * self.grade).min(raised);
        raised + w * (target - raised)
    }
}

#[pyfunction]
pub fn tunnel_mouth_aprons(mut ground: numpy::PyReadwriteArray1<'_, f64>, base: PyReadonlyArray1<'_, f64>,
                           x: PyReadonlyArray1<'_, f64>, y: PyReadonlyArray1<'_, f64>,
                           ends: numpy::PyReadonlyArray2<'_, f64>, band: f64) -> PyResult<()> {
    let (z, base, x, y, ends) = (ground.as_slice_mut()?, base.as_slice()?, x.as_slice()?, y.as_slice()?, ends.as_array());
    if [base.len(), x.len(), y.len()].iter().any(|&n| n != z.len()) || ends.ncols() != 7 {
        return Err(pyo3::exceptions::PyValueError::new_err("invalid tunnel mouth apron arrays"));
    }
    let aprons: Vec<_> = ends.rows().into_iter().filter_map(|e|
        MouthApron::new([e[0], e[1], e[2]], [e[3], e[4], e[5]], e[6], band)).collect();
    for (i, zi) in z.iter_mut().enumerate() {
        let raised = *zi;
        if raised <= base[i] { continue; }
        for a in &aprons {
            *zi = zi.min(a.restore(x[i], y[i], base[i], raised));
        }
    }
    Ok(())
}

// Clip a segment parameter interval to lo <= start + t * delta <= hi.
fn clip(range: &mut [f64; 2], start: f64, delta: f64, lo: f64, hi: f64) -> bool {
    if delta == 0.0 { return start >= lo && start <= hi; }
    let (a, b) = ((lo - start) / delta, (hi - start) / delta);
    range[0] = range[0].max(a.min(b));
    range[1] = range[1].min(a.max(b));
    range[0] <= range[1]
}

type Xyz = [f64; 3];

fn xyz_line(line: numpy::PyReadonlyArray2<'_, f64>) -> PyResult<Vec<Xyz>> {
    let a = line.as_array();
    if a.ncols() != 3 || a.nrows() < 2 || !a.iter().all(|x| x.is_finite()) {
        return Err(pyo3::exceptions::PyValueError::new_err("expected a finite XYZ polyline"));
    }
    Ok(a.rows().into_iter().map(|p| [p[0], p[1], p[2]]).collect())
}

// Subtract the retained station intervals from each branch edge, in its own travel
// direction. Interpolate XYZ on that edge and share the original vertex across edges.
fn outside_shared(branch: &[Xyz], stations: &[f64], kept: &[(f64, f64)]) -> Vec<Vec<Xyz>> {
    let mut runs: Vec<Vec<Xyz>> = Vec::new();
    let limit = branch.len().saturating_add(kept.len()).saturating_mul(4);
    let mut emitted = 0usize;
    let mut intervals = Vec::with_capacity(kept.len());
    for (edge, at) in branch.windows(2).zip(stations.windows(2)) {
        intervals.clear();
        for &(lo, hi) in kept {
            let mut t = [0., 1.];
            if clip(&mut t, at[0], at[1] - at[0], lo, hi) && t[0] < t[1] {
                intervals.push(t);
            }
        }
        intervals.sort_unstable_by(|a, b| a[0].total_cmp(&b[0]));
        let point = |t: f64| if t == 0. { edge[0] } else if t == 1. { edge[1] } else {
            std::array::from_fn(|j| edge[0][j] + t * (edge[1][j] - edge[0][j]))
        };
        let mut cursor = 0.0_f64;
        for &[lo, hi] in intervals.iter().chain(std::iter::once(&[1., 1.])) {
            if cursor < lo {
                emitted += 2;
                if emitted > limit { return Vec::new(); } // leave unproven geometry to the network fallback
                let a = point(cursor);
                if let Some(r) = runs.last_mut().filter(|r| r.last() == Some(&a)) {
                    r.push(point(lo));
                } else {
                    runs.push(vec![a, point(lo)]);
                }
            }
            cursor = cursor.max(hi);
        }
    }
    runs
}

/// In each shell segment's horizontal frame, intersect the carriageways with
/// the two wall strips. The lane width adds no longitudinal reach for parallel bores.
fn safe_shell_runs(sh: &[Xyz], ln: numpy::ndarray::ArrayView2<'_, f64>, ss: &[i64], hw: &[f64],
                   clearance: &[f64], inside: f64, wall: f64, height: f64) -> Vec<(usize, usize)> {
    let mut runs: Vec<(usize, usize)> = Vec::new();
    for i in 0..sh.len().saturating_sub(1) {
        let [x, y, z] = sh[i];
        let (dx, dy, dz) = (sh[i + 1][0] - x, sh[i + 1][1] - y, sh[i + 1][2] - z);
        let len = dx.dhypot(dy);
        if len == 0.0 { continue; }
        let (tx, ty) = (dx / len, dy / len);
        let mut hit = false;
        'lanes: for (l, span) in ss.windows(2).enumerate() {
            let reach = inside + wall + hw[l];
            for k in span[0] as usize..(span[1] as usize).saturating_sub(1) {
                let (ax, ay, az) = (ln[[k, 0]] - x, ln[[k, 1]] - y, ln[[k, 2]] - z);
                let (bx, by) = (ln[[k + 1, 0]] - x, ln[[k + 1, 1]] - y);
                if ax.min(bx) > dx.max(0.0) + reach || ax.max(bx) < dx.min(0.0) - reach
                    || ay.min(by) > dy.max(0.0) + reach || ay.max(by) < dy.min(0.0) - reach { continue; }
                let (lx, ly) = (bx - ax, by - ay);
                let llen = lx.dhypot(ly);
                if llen == 0.0 { continue; }
                let (along, across) = (ax * tx + ay * ty, ay * tx - ax * ty);
                let (da, dc) = (lx * tx + ly * ty, ly * tx - lx * ty);
                let (pad_a, pad_c) = (hw[l] * dc.abs() / llen, hw[l] * da.abs() / llen);
                let mut at = [0.0, 1.0];
                if !clip(&mut at, along, da, -pad_a, len + pad_a) { continue; }
                let grade = dz / len;
                let pad_z = grade.abs() * pad_a;
                if !clip(&mut at, az - grade * along, ln[[k + 1, 2]] - ln[[k, 2]] - grade * da,
                         -clearance[l] - pad_z, height + pad_z) { continue; }
                for sign in [-1.0, 1.0] {
                    let mut side = at;
                    if clip(&mut side, sign * across, sign * dc, inside - pad_c, inside + wall + pad_c) {
                        hit = true;
                        break 'lanes;
                    }
                }
            }
        }
        if !hit {
            if let Some(last) = runs.last_mut().filter(|last| last.1 == i) {
                last.1 += 1;
            } else {
                runs.push((i, i + 1));
            }
        }
    }
    runs
}

type ShellRun = (Option<usize>, f64, Vec<Xyz>);

#[pyfunction]
pub fn tunnel_shell_plan(shell: numpy::PyReadonlyArray2<'_, f64>, width: f64, height: f64,
                         members: Vec<(numpy::PyReadonlyArray2<'_, f64>, f64, f64)>,
                         lanes: numpy::PyReadonlyArray2<'_, f64>, starts: PyReadonlyArray1<'_, i64>,
                         widths: PyReadonlyArray1<'_, f64>, needs: PyReadonlyArray1<'_, f64>,
                         shoulder: f64, wall: f64) -> PyResult<Vec<ShellRun>> {
    let parent = xyz_line(shell)?;
    let ln = lanes.as_array();
    let (ss, hw, clearance) = (starts.as_slice()?, widths.as_slice()?, needs.as_slice()?);
    let valid = |x: f64| x.is_finite() && x >= 0.;
    if ln.ncols() != 3 || !ln.iter().all(|v| v.is_finite()) || ss.len() != hw.len() + 1
        || clearance.len() != hw.len() || ss.first() != Some(&0) || ss.last() != Some(&(ln.nrows() as i64))
        || ss.windows(2).any(|s| s[0] > s[1]) || ![width, height, shoulder, wall].iter().chain(hw).chain(clearance)
            .all(|&x| valid(x)) || members.is_empty() || members.iter().any(|(_, w, h)| !valid(*w) || !valid(*h)) {
        return Err(pyo3::exceptions::PyValueError::new_err("invalid shared shell or carriageway geometry"));
    }
    let mut branches = Vec::with_capacity(members.len());
    for (line, w, h) in members {
        branches.push((xyz_line(line)?, w, h));
    }
    let safe = |axis: &[Xyz], w: f64, h: f64| safe_shell_runs(axis, ln, ss, hw, clearance, w/2. + shoulder, wall, h);
    let last = parent.len()-1;
    let kept = safe(&parent, width, height);
    if kept == [(0, last)] { return Ok(vec![(None, width, parent)]); }

    let mut arc = vec![0.; parent.len()];
    for (i, edge) in parent.windows(2).enumerate() {
        let (dx, dy) = (edge[1][0] - edge[0][0], edge[1][1] - edge[0][1]);
        arc[i + 1] = arc[i] + (dx * dx + dy * dy).sqrt(); // match polyproject's station metric
    }
    let mut stations = Vec::with_capacity(branches.len());
    let mut fitted = 0.0_f64;
    for (branch, w, _) in &branches {
        let proj = crate::polyproject::project(parent.as_flattened(), 3, parent.len(),
                                               branch.as_flattened(), 3, branch.len());
        if !proj.station.iter().chain(&proj.offset).all(|s| s.is_finite()) || !arc[last].is_finite() {
            return Err(pyo3::exceptions::PyValueError::new_err("invalid projected branch stations"));
        }
        fitted = fitted.max(2. * proj.offset.iter().map(|v| v.abs()).fold(0., f64::max) + w);
        stations.push(proj.station);
    }

    let mut runs = Vec::new();
    let mut retained: Vec<_> = kept.iter().map(|&(a,b)| (arc[a],arc[b])).collect();
    // In a packed row, the individual walls may all cross another member. Keep the
    // median row width where safe. Fit just the missing roof to the outer lanes,
    // provided the wider walls also clear every lane and fit in the combined bores.
    let packed: f64 = branches.iter().map(|(_,w,_)| w + 2.*shoulder).sum();
    if branches.len() >= 3 && width < fitted && fitted <= packed && safe(&parent, fitted, height) == [(0,last)] {
        let mut gap = Vec::new();
        let mut cursor = 0;
        for &(a,b) in &kept {
            let mut run = parent[a..=b].to_vec();
            if a > 0 {
                // Change width on a straight edge clear at both widths: coincident
                // end planes across the whole roof, including the outside of a bend.
                run[0] = std::array::from_fn(|k| (2.*parent[a][k] + parent[a+1][k])/3.);
                gap.extend_from_slice(&parent[cursor..=a]);
                gap.push(run[0]);
                runs.push((None, fitted, std::mem::take(&mut gap)));
            }
            if b < last {
                let join = std::array::from_fn(|k| (2.*parent[b][k] + parent[b-1][k])/3.);
                run[b-a] = join;
                gap.push(join);
            }
            cursor = b;
            runs.push((None, width, run));
        }
        if cursor < last {
            gap.extend_from_slice(&parent[cursor..]);
            runs.push((None, fitted, gap));
        }
        retained = vec![(0., arc[last])];
    } else {
        runs.extend(kept.iter().map(|&(a,b)| (None, width, parent[a..=b].to_vec())));
    }
    for (i, ((branch,w,h), at)) in branches.iter().zip(stations).enumerate() {
        for piece in outside_shared(branch, &at, &retained) {
            for (a,b) in safe(&piece, *w, *h) {
                runs.push((Some(i), *w, piece[a..=b].to_vec()));
            }
        }
    }
    Ok(runs)
}

// A triangle in the horizontal footprint of a roof. Its vertices carry the floor
// elevation. Clip a lane edge in barycentric coordinates so adjoining triangles
// give adjoining station intervals even on a bend or grade.
struct RoofTriangle {
    p: Xyz,
    u: Xyz,
    v: Xyz,
    det: f64,
    bounds: [f64; 4],
    height: f64,
}

impl RoofTriangle {
    fn new(p: Xyz, b: Xyz, c: Xyz, height: f64) -> Self {
        let u: Xyz = std::array::from_fn(|i| b[i] - p[i]);
        let v: Xyz = std::array::from_fn(|i| c[i] - p[i]);
        Self { p, u, v, det: u[0]*v[1] - u[1]*v[0], height,
               bounds: [p[0].min(b[0]).min(c[0]), p[1].min(b[1]).min(c[1]),
                        p[0].max(b[0]).max(c[0]), p[1].max(b[1]).max(c[1])] }
    }

    fn covers(&self, a: Xyz, b: Xyz, floor_tol: f64) -> Option<[f64; 2]> {
        let bb = self.bounds;
        if self.det == 0. || !self.det.is_finite() || a[0].min(b[0]) > bb[2] || a[0].max(b[0]) < bb[0]
            || a[1].min(b[1]) > bb[3] || a[1].max(b[1]) < bb[1] { return None; }
        let coords = |q: Xyz| {
            let (x, y) = (q[0] - self.p[0], q[1] - self.p[1]);
            let u = (x*self.v[1] - y*self.v[0]) / self.det;
            let v = (self.u[0]*y - self.u[1]*x) / self.det;
            [u, v, 1. - u - v, q[2] - self.p[2] - u*self.u[2] - v*self.v[2]]
        };
        let (a, b) = (coords(a), coords(b));
        if !a.iter().chain(&b).all(|v| v.is_finite()) { return None; }
        let mut t = [0., 1.];
        for i in 0..3 {
            if !clip(&mut t, a[i], b[i]-a[i], -1e-12, 1.+1e-12) { return None; }
        }
        clip(&mut t, a[3], b[3]-a[3], -floor_tol, floor_tol.min(self.height)).then_some(t)
    }
}

#[pyfunction]
pub fn tunnel_roofs_cover(lane: numpy::PyReadonlyArray2<'_, f64>, roofs: numpy::PyReadonlyArray2<'_, f64>,
                          starts: PyReadonlyArray1<'_, i64>, widths: PyReadonlyArray1<'_, f64>,
                          heights: PyReadonlyArray1<'_, f64>, mouths: [f64; 2], floor_tol: f64) -> PyResult<bool> {
    let lane = xyz_line(lane)?;
    let r = roofs.as_array();
    let (ss, hw, h) = (starts.as_slice()?, widths.as_slice()?, heights.as_slice()?);
    if r.ncols() != 3 || !r.iter().all(|v| v.is_finite()) || ss.len() != hw.len()+1 || hw.len() != h.len()
        || ss.first() != Some(&0) || ss.last() != Some(&(r.nrows() as i64))
        || ss.windows(2).any(|s| s[0] < 0 || s[1].saturating_sub(s[0]) < 2)
        || !mouths.iter().chain([&floor_tol]).all(|x| x.is_finite() && *x >= 0.)
        || !hw.iter().chain(h).all(|x| x.is_finite() && *x > 0.) {
        return Err(pyo3::exceptions::PyValueError::new_err("invalid roof coverage geometry"));
    }
    let points: Vec<Xyz> = r.rows().into_iter().map(|p| [p[0], p[1], p[2]]).collect();
    let mut triangles = Vec::new();
    for (k, span) in ss.windows(2).enumerate() {
        let axis = &points[span[0] as usize..span[1] as usize];
        let mut prev = None;
        for (i, &p) in axis.iter().enumerate() {
            let tangent = |a: Xyz, b: Xyz| {
                let (x, y) = (b[0]-a[0], b[1]-a[1]);
                let d = x.dhypot(y);
                if d == 0. { [0., 0.] } else { [x/d, y/d] }
            };
            let a = tangent(axis[i.saturating_sub(1)], p);
            let b = tangent(p, axis[(i+1).min(axis.len()-1)]);
            let (x, y) = (a[0]+b[0], a[1]+b[1]);
            let d = x.dhypot(y);
            if !(d > 0.) { return Ok(false); }
            let (nx, ny) = (-y/d * hw[k], x/d * hw[k]);
            let left = [p[0]+nx, p[1]+ny, p[2]];
            let right = [p[0]-nx, p[1]-ny, p[2]];
            if let Some((l, r)) = prev {
                triangles.push(RoofTriangle::new(l, r, left, h[k]));
                triangles.push(RoofTriangle::new(r, right, left, h[k]));
            }
            prev = Some((left, right));
        }
    }
    let len = |e: &[Xyz]| (e[1][0]-e[0][0]).dhypot(e[1][1]-e[0][1]);
    let total: f64 = lane.windows(2).map(len).sum();
    if !(total > 0. && total.is_finite()) { return Ok(false); }
    let mut station = 0.;
    let mut covered = Vec::new();
    for edge in lane.windows(2) {
        let length = len(edge);
        if length == 0. { continue; }
        covered.clear();
        // Only the graded band of a real mouth can take the place of its roof.
        let start = ((mouths[0] - station) / length).clamp(0., 1.);
        let end = ((total - mouths[1] - station) / length).clamp(0., 1.);
        station += length;
        if start >= end { continue; }
        covered.extend(triangles.iter().filter_map(|r| r.covers(edge[0], edge[1], floor_tol)));
        covered.sort_unstable_by(|a,b| a[0].total_cmp(&b[0]));
        let mut cursor = start;
        for &[a,b] in &covered {
            if (a-cursor)*length > 1e-7 { break; }
            cursor = cursor.max(b);
        }
        if (end-cursor)*length > 1e-7 { return Ok(false); }
    }
    Ok(true)
}

/// Height of the two shoulders relative to a shared tube's axis. The vault follows the
/// mean floor and each shoulder meets the adjacent carriageway at its own grade.
#[pyfunction]
pub fn tunnel_twin_shoulders(shell: numpy::PyReadonlyArray2<'_, f64>, a: numpy::PyReadonlyArray2<'_, f64>,
                             b: numpy::PyReadonlyArray2<'_, f64>, half: f64) -> PyResult<Vec<[f64; 2]>> {
    let shell = shell.as_array();
    let valid = |line: numpy::ndarray::ArrayView2<'_, f64>| line.ncols() == 3 && line.nrows() >= 2;
    if !valid(shell) || !valid(a.as_array()) || !valid(b.as_array()) {
        return Err(pyo3::exceptions::PyValueError::new_err("expected three XYZ polylines"));
    }
    let mut sides = Vec::with_capacity(4 * shell.nrows());
    for i in 0..shell.nrows() {
        let (prev, next) = (i.saturating_sub(1), (i + 1).min(shell.nrows() - 1));
        let dx = shell[[next, 0]] - shell[[prev, 0]];
        let dy = shell[[next, 1]] - shell[[prev, 1]];
        let scale = half / dx.dhypot(dy).max(1e-9);
        for sign in [1.0, -1.0] {
            sides.extend([shell[[i, 0]] - sign * dy * scale, shell[[i, 1]] + sign * dx * scale]);
        }
    }
    let project = |line: numpy::ndarray::ArrayView2<'_, f64>| {
        let points = match line.as_slice() {
            Some(xyz) => std::borrow::Cow::Borrowed(xyz),
            None => std::borrow::Cow::Owned(line.iter().copied().collect::<Vec<_>>()),
        };
        crate::polyproject::project(&points, 3, line.nrows(), &sides, 2, sides.len() / 2)
    };
    let (pa, pb) = (project(a.as_array()), project(b.as_array()));
    Ok((0..shell.nrows()).map(|i| [2 * i, 2 * i + 1].map(|j| {
        let p = if pa.dist[j] <= pb.dist[j] { &pa } else { &pb };
        p.near[3 * j + 2] - shell[[i, 2]]
    })).collect())
}

/// (667, BNE_ROADSYS=surface, t1k) The safety net that no public road's lane runs under one of our own underwater
/// tubes without its clearance (roads.TunnelProfiles._lanes_in_box: the network built as without the box where one
/// does). Each lane's whole carriageway is walked: along its line every `step` m (each segment's start, the lane's last
/// vertex) and across it at most `step` apart from edge to edge (its half width lane_half), the heights linear along
/// the lane's vertices, each sample's height known to within lane_margin either way (0: exact; a lane read coarsely:
/// its grade's bound over the gap). A box is a roof over a line: within box_half (its span) of the line between its ends
/// (nothing past them), closed there (box_top > 0 at both ends of the nearest segment), flat at the floor + box_top, or
/// (box_vault > 0: its inner half span) a full tube's vault: upright walls wall_h over the floor, a circular arc to
/// box_top at its middle, past the inner half the wall itself. A ground road's lane (lane_ground) is taken at the ground
/// the blocks build under it first (roads.arch_raise_part over every low box in order, box_raise > 0 its span: soil
/// over the roof, or within mouth_m of a mouth at most its floor minus the mouth gap). In box_mouth, bits 1 and 2
/// mark the start and end, and bit 4 selects the flush handover in place of the 2 cm gap. A sample fails under a box (a lane not one of its parts: box_mem, lane_part) where some height within its
/// margin lies over floor_clear above the floor, under the roof by more than tol and less than the lane's clearance
/// (lane_need) under it, or its height is unknown. Returns per lane its failing samples (any is a failure).
/// Nearest segment by distance, ties to the first; no sums but along one segment: the same on any platform.
#[allow(clippy::too_many_arguments)]
pub fn lanes_in_box(lane_xy: &[f64], lane_z: &[f64], lane_starts: &[usize], lane_half: &[f64], lane_need: &[f64],
                    lane_ground: &[i64], lane_part: &[i64], lane_margin: &[f64], box_xy: &[f64], box_z: &[f64],
                    box_top: &[f64], box_starts: &[usize], box_half: &[f64], box_raise: &[f64], box_mouth: &[i64],
                    box_vault: &[f64], box_mem: &[i64], box_mem_starts: &[usize], wall_h: f64, step: f64,
                    floor_clear: f64, tol: f64, soil: f64, mouth_m: f64, wall_width: f64) -> Vec<i64> {
    let nl = lane_starts.len().saturating_sub(1);
    let nb = box_starts.len().saturating_sub(1);
    // each box line's arcs (its own vertices from its start)
    let mut arc = vec![0.0f64; box_z.len()];
    for b in 0..nb {
        let (i0, i1) = (box_starts[b], box_starts[b + 1]);
        for i in i0 + 1..i1 {
            arc[i] = arc[i - 1] + ((box_xy[2 * i] - box_xy[2 * i - 2]).powi(2)
                + (box_xy[2 * i + 1] - box_xy[2 * i - 1]).powi(2)).sqrt();
        }
    }
    // the reach of a box: its roof's span or its raise's, whichever is wider
    let reach: Vec<f64> = (0..nb).map(|b| box_half[b].max(box_raise[b])).collect();
    let mut bb: Vec<[f64; 4]> = Vec::with_capacity(nb);
    for b in 0..nb {
        let (i0, i1) = (box_starts[b], box_starts[b + 1]);
        let mut r = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        for i in i0..i1 {
            r[0] = r[0].min(box_xy[2 * i]);
            r[1] = r[1].min(box_xy[2 * i + 1]);
            r[2] = r[2].max(box_xy[2 * i]);
            r[3] = r[3].max(box_xy[2 * i + 1]);
        }
        let h = reach[b];
        bb.push([r[0] - h, r[1] - h, r[2] + h, r[3] + h]);
    }
    // per box a grid of its segments (each in every cell its bounds and its reach meet), so a sample asks only the
    // segments near it: the nearest of those within the reach is the nearest of all (ties to the first, in order)
    let gsz: Vec<f64> = (0..nb).map(|b| (2.0 * reach[b]).max(4.0)).collect();
    let cell = |b: usize, x: f64, y: f64| -> (i64, i64) {
        (((x - bb[b][0]) / gsz[b]).floor() as i64, ((y - bb[b][1]) / gsz[b]).floor() as i64)
    };
    let mut grid: Vec<std::collections::HashMap<(i64, i64), Vec<usize>>> = Vec::with_capacity(nb);
    for b in 0..nb {
        let (i0, i1) = (box_starts[b], box_starts[b + 1]);
        let mut g: std::collections::HashMap<(i64, i64), Vec<usize>> = std::collections::HashMap::new();
        let h = reach[b];
        for k in i0..i1.saturating_sub(1) {
            let (xa, ya, xb, yb) = (box_xy[2 * k], box_xy[2 * k + 1], box_xy[2 * k + 2], box_xy[2 * k + 3]);
            let (c0, c1) = (cell(b, xa.min(xb) - h, ya.min(yb) - h), cell(b, xa.max(xb) + h, ya.max(yb) + h));
            for cx in c0.0..=c1.0 {
                for cy in c0.1..=c1.1 {
                    g.entry((cx, cy)).or_default().push(k);       // (k ascending: lookups only, no order read)
                }
            }
        }
        grid.push(g);
    }
    // a sample's place under box b: (distance from its line, floor, roof's underside over it, arc along, line's length)
    let under = |b: usize, p: [f64; 2]| -> Option<(f64, f64, f64, f64, f64)> {
        let (i0, i1) = (box_starts[b], box_starts[b + 1]);
        if i1 < i0 + 2 || p[0] < bb[b][0] || p[1] < bb[b][1] || p[0] > bb[b][2] || p[1] > bb[b][3] {
            return None;
        }
        let cand = grid[b].get(&cell(b, p[0], p[1]))?;
        let (d, _q, zf, k, t0) = nearest_in(box_xy, box_z, cand, p)?;
        if d > reach[b] || (k == i0 && t0 < 0.0) || (k + 2 == i1 && t0 > 1.0) {
            return None;
        }
        let (ta, tb) = (box_top[k], box_top[k + 1]);
        if !(ta > 0.0 && tb > 0.0) {
            return None;
        }
        let t = t0.clamp(0.0, 1.0);
        let mut roof = zf + ta + t * (tb - ta);
        let w = box_vault[b];
        if w > 0.0 {
            let crown = roof - zf;
            let rise = crown - wall_h;
            roof = if d >= w || rise <= 0.0 {
                zf + wall_h.min(crown)
            } else {
                let r = (w * w + rise * rise) / (2.0 * rise);
                zf + wall_h + ((r * r - d * d).max(0.0).sqrt() - (r - rise))
            };
        }
        Some((d, zf, roof, arc[k] + t * (arc[k + 1] - arc[k]), arc[i1 - 1]))
    };
    let member = |b: usize, part: i64| -> bool {
        part >= 0 && box_mem[box_mem_starts[b]..box_mem_starts[b + 1]].contains(&part)
    };
    let mut aprons = Vec::new();
    for b in 0..nb {
        let (i, j) = (box_starts[b], box_starts[b + 1]);
        if box_raise[b] <= 0.0 || box_mouth[b] & 4 == 0 || j - i < 2 { continue; }
        let point = |k: usize| [box_xy[2 * k], box_xy[2 * k + 1], box_z[k]];
        for (bit, end, next) in [(1, i, i + 1), (2, j - 1, j - 2)] {
            if box_mouth[b] & bit != 0 {
                aprons.extend(MouthApron::new(point(end), point(next), box_raise[b], mouth_m));
            }
        }
    }
    let fails = |p: [f64; 2], z: f64, m: f64, need: f64, ground: bool, part: i64| -> bool {
        let (mut lo, mut hi) = (z - m, z + m);
        if ground {
            // (the blocks' ground: every low box's raise in turn, arch_raise_part)
            for b in 0..nb {
                if box_raise[b] <= 0.0 {
                    continue;
                }
                let Some((d, zf, roof, s, total)) = under(b, p) else { continue };
                if d > box_raise[b] {
                    continue;
                }
                let mouth = (s <= mouth_m && box_mouth[b] & 1 != 0) || (s >= total - mouth_m && box_mouth[b] & 2 != 0);
                if mouth {
                    let cut = if box_mouth[b] & 4 != 0 { zf } else { zf - 0.02 };
                    (lo, hi) = (lo.min(cut), hi.min(cut));
                } else {
                    (lo, hi) = (lo.max(roof + soil), hi.max(roof + soil));
                }
            }
            let (raised_lo, raised_hi) = (lo, hi);
            for apron in &aprons {
                let l = apron.restore(p[0], p[1], z - m, raised_lo);
                let h = apron.restore(p[0], p[1], z + m, raised_hi);
                if l.is_nan() || h.is_nan() {
                    (lo, hi) = (f64::NAN, f64::NAN);
                    break;
                }
                (lo, hi) = (lo.min(l), hi.min(h));
            }
        }
        for b in 0..nb {
            let own = member(b, part);
            let shared = box_mem_starts[b + 1] - box_mem_starts[b] > 1;
            if own && (!shared || wall_width <= 0.0) { continue; }
            let Some((d, zf, roof, _s, _total)) = under(b, p) else { continue };
            if d > box_half[b] {
                continue;
            }
            // A diverging member (or a joining bore) can cross the outer wall of the
            // shared shell at floor level. Roof clearance alone misses this obstruction.
            if shared && wall_width > 0.0 && !ground && d >= box_half[b] - wall_width && hi + need > zf && lo < roof - tol {
                return true;
            }
            if own { continue; }
            if !(lo.is_finite() && hi.is_finite()) {
                return true;            // (a lane whose height is not known under a roof: not verified)
            }
            let (l, u) = ((zf + floor_clear).max(roof - need), roof - tol);
            if hi > l && lo < u {
                return true;
            }
        }
        false
    };
    let mut out = vec![0i64; nl];
    for (l, o) in out.iter_mut().enumerate() {
        let (i0, i1) = (lane_starts[l], lane_starts[l + 1]);
        if i1 < i0 + 2 {
            continue;
        }
        let hw = lane_half[l].max(0.0);
        let (need, margin) = (lane_need[l], lane_margin[l].max(0.0));
        let ground = lane_ground[l] != 0;
        let part = lane_part[l];
        let m_across = ((2.0 * hw / step).ceil() as usize).max(1);
        let mut n = 0i64;
        for k in i0..i1 - 1 {
            let (a, b) = ([lane_xy[2 * k], lane_xy[2 * k + 1]], [lane_xy[2 * k + 2], lane_xy[2 * k + 3]]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let len = (dx * dx + dy * dy).sqrt();
            if len <= 0.0 {
                continue;
            }
            let nrm = [-dy / len, dx / len];
            let m = ((len / step).ceil() as usize).max(1);
            let last = k + 2 == i1;
            for j in 0..m + usize::from(last) {
                let t = j as f64 / m as f64;
                let c = [a[0] + t * dx, a[1] + t * dy];
                let z = lane_z[k] + t * (lane_z[k + 1] - lane_z[k]);
                for q in 0..=m_across {
                    let off = -hw + 2.0 * hw * (q as f64 / m_across as f64);
                    if fails([c[0] + off * nrm[0], c[1] + off * nrm[1]], z, margin, need, ground, part) {
                        n += 1;
                    }
                }
            }
        }
        *o = n;
    }
    out
}

#[pyfunction]
#[pyo3(signature = (lane_xy, lane_z, lane_starts, lane_half, lane_need, lane_ground, lane_part, lane_margin,
                    box_xy, box_z, box_top, box_starts, box_half, box_raise, box_mouth, box_vault, box_mem,
                    box_mem_starts, wall_h, step, floor_clear, tol, soil, mouth_m, wall_width=0.0))]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_lanes_in_box<'py>(py: Python<'py>, lane_xy: PyReadonlyArray1<'py, f64>, lane_z: PyReadonlyArray1<'py, f64>,
                                lane_starts: PyReadonlyArray1<'py, i64>, lane_half: PyReadonlyArray1<'py, f64>,
                                lane_need: PyReadonlyArray1<'py, f64>, lane_ground: PyReadonlyArray1<'py, i64>,
                                lane_part: PyReadonlyArray1<'py, i64>, lane_margin: PyReadonlyArray1<'py, f64>,
                                box_xy: PyReadonlyArray1<'py, f64>, box_z: PyReadonlyArray1<'py, f64>,
                                box_top: PyReadonlyArray1<'py, f64>, box_starts: PyReadonlyArray1<'py, i64>,
                                box_half: PyReadonlyArray1<'py, f64>, box_raise: PyReadonlyArray1<'py, f64>,
                                box_mouth: PyReadonlyArray1<'py, i64>, box_vault: PyReadonlyArray1<'py, f64>,
                                box_mem: PyReadonlyArray1<'py, i64>, box_mem_starts: PyReadonlyArray1<'py, i64>,
                                wall_h: f64, step: f64, floor_clear: f64, tol: f64, soil: f64, mouth_m: f64, wall_width: f64)
                                -> Bound<'py, PyArray1<i64>> {
    let ls: Vec<usize> = lane_starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let bs: Vec<usize> = box_starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let ms: Vec<usize> = box_mem_starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    lanes_in_box(lane_xy.as_slice().unwrap(), lane_z.as_slice().unwrap(), &ls, lane_half.as_slice().unwrap(),
                 lane_need.as_slice().unwrap(), lane_ground.as_slice().unwrap(), lane_part.as_slice().unwrap(),
                 lane_margin.as_slice().unwrap(), box_xy.as_slice().unwrap(), box_z.as_slice().unwrap(),
                 box_top.as_slice().unwrap(), &bs, box_half.as_slice().unwrap(), box_raise.as_slice().unwrap(),
                 box_mouth.as_slice().unwrap(), box_vault.as_slice().unwrap(), box_mem.as_slice().unwrap(), &ms,
                 wall_h, step.max(0.05), floor_clear, tol, soil, mouth_m, wall_width).into_pyarray(py)
}

#[cfg(test)]
mod lane_box_tests {
    use super::lanes_in_box;

    // a box along x 0..100, floor 0, clear 5, roof half span 6
    const BXY: [f64; 6] = [0.0, 0.0, 50.0, 0.0, 100.0, 0.0];
    const BZ: [f64; 3] = [0.0, 0.0, 0.0];
    const TOP: [f64; 3] = [5.0, 5.0, 5.0];

    #[allow(clippy::too_many_arguments)]
    #[test]
    fn branch_resumes_at_the_shared_end_between_its_vertices() {
        // The shared axis has a vertex at 60; the inclined branch has only 50 and 100.
        let branch = [[50., 2., 5.], [100., 2., 10.]];
        let runs = super::outside_shared(&branch, &[50., 100.], &[(0., 60.)]);
        assert_eq!(runs, vec![vec![[60., 2., 6.], branch[1]]]);
        let reversed = super::outside_shared(&[branch[1], branch[0]], &[100., 50.], &[(0., 60.), (75., 80.)]);
        assert_eq!(reversed, vec![vec![branch[1], [80., 2., 8.]], vec![[75., 2., 7.5], [60., 2., 6.]]]);
    }

    fn go(lxy: &[f64], lz: &[f64], half: f64, ground: i64, margin: f64, top: &[f64], raise: f64, mouth: i64,
          vault: f64, bhalf: f64) -> i64 {
        lanes_in_box(lxy, lz, &[0, lz.len()], &[half], &[4.5], &[ground], &[-1], &[margin], &BXY, &BZ, top, &[0, 3],
                     &[bhalf], &[raise], &[mouth], &[vault], &[0], &[0, 1], 4.6, 0.5, 0.5, 0.01, 0.6, 3.0, 0.3)[0]
    }
    fn run(lxy: &[f64], lz: &[f64], half: f64) -> i64 {
        go(lxy, lz, half, 0, 0.0, &TOP, 0.0, 0, 0.0, 6.0)
    }

    #[test]
    fn inside_under_the_roof_fails_on_its_floor_its_roof_or_past_its_end_not() {
        assert!(run(&[10.0, 3.0, 40.0, 3.0], &[2.0, 2.0], 1.0) > 0, "2 m over the floor, under the roof");
        assert_eq!(run(&[10.0, 0.0, 40.0, 0.0], &[0.0, 0.0], 1.0), 0, "on the floor: in the box");
        assert_eq!(run(&[10.0, 0.0, 40.0, 0.0], &[5.0, 5.0], 1.0), 0, "on the roof: over it");
        assert_eq!(run(&[100.5, 0.0, 130.0, 0.0], &[2.0, 2.0], 1.0), 0, "past the box's end");
        assert_eq!(run(&[10.0, 10.0, 40.0, 10.0], &[2.0, 2.0], 1.0), 0, "beside the box");
        assert_eq!(go(&[10.0, 3.0, 40.0, 3.0], &[2.0, 2.0], 1.0, 0, 0.0, &[0.0, 0.0, 5.0], 0.0, 0, 0.0, 6.0), 0,
                   "an open section: nothing over the lane there");
        // a ground road over a low box: the blocks' ground raised over its roof (none), cut to its floor at a mouth
        assert_eq!(go(&[10.0, 3.0, 40.0, 3.0], &[2.0, 2.0], 1.0, 1, 0.0, &TOP, 7.0, 3, 0.0, 6.0), 0);
        assert_eq!(go(&[10.0, 3.0, 40.0, 3.0], &[f64::NAN, f64::NAN], 1.0, 1, 0.0, &TOP, 7.0, 3, 0.0, 6.0), 0,
                   "raised: verified by the blocks' rule");
        // a full tube's vault (inner half 5, walls 4.6, crown 6.8)
        let full = [6.8, 6.8, 6.8];
        assert!(go(&[10.0, 1.0, 40.0, 1.0], &[5.5, 5.5], 0.2, 0, 0.0, &full, 0.0, 0, 5.0, 5.3) > 0);
        assert_eq!(go(&[10.0, 4.8, 40.0, 4.8], &[5.5, 5.5], 0.2, 0, 0.0, &full, 0.0, 0, 5.0, 5.3), 0);
    }

    #[test]
    fn a_skew_crossing_clipping_a_corner_and_an_edge_only_intrusion_fail() {
        assert!(run(&[95.0, 9.0, 101.0, 3.0], &[2.0, 2.0], 0.5) > 0, "the corner clip");
        assert!(run(&[20.0, 7.0, 60.0, 7.0], &[2.0, 2.0], 1.75) > 0, "the edge inside");
        assert_eq!(run(&[20.0, 7.0, 60.0, 7.0], &[2.0, 2.0], 0.5), 0, "a narrow one stays outside");
        assert!(run(&[10.0, 3.0, 40.0, 3.0], &[f64::NAN, f64::NAN], 1.0) > 0);
    }

    #[test]
    fn a_margin_flags_a_lane_near_failing_and_a_part_skips_its_own_tube() {
        // 0.3 m over the roof's underside: clear exactly, within a 0.5 m margin not
        assert_eq!(run(&[10.0, 3.0, 40.0, 3.0], &[5.3, 5.3], 1.0), 0);
        assert!(go(&[10.0, 3.0, 40.0, 3.0], &[5.3, 5.3], 1.0, 0, 0.5, &TOP, 0.0, 0, 0.0, 6.0) > 0);
        // a lane of the box's own part (box_mem) is not under its own tube
        let n = lanes_in_box(&[10.0, 3.0, 40.0, 3.0], &[2.0, 2.0], &[0, 2], &[1.0], &[4.5], &[0], &[7], &[0.0], &BXY,
                             &BZ, &TOP, &[0, 3], &[6.0], &[0.0], &[0], &[0.0], &[3, 7], &[0, 2], 4.6, 0.5, 0.5, 0.01,
                             0.6, 3.0, 0.3);
        assert_eq!(n, vec![0]);
    }
}

#[cfg(test)]
mod twin_tests {
    use super::twin_hold;

    const COS: f64 = 0.9063077870366499;

    /// (y offset, x start, floors every 4 m along +x) per bore
    fn bores(rows: &[(f64, f64, Vec<f64>)]) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<usize>) {
        let (mut xy, mut z, mut s, mut st) = (vec![], vec![], vec![], vec![0usize]);
        for (y, x0, f) in rows {
            for (i, &v) in f.iter().enumerate() {
                xy.push(x0 + i as f64 * 4.0);
                xy.push(*y);
                z.push(v);
                s.push(i as f64 * 4.0);
            }
            st.push(z.len());
        }
        (xy, z, s, st)
    }

    #[test]
    fn twins_take_the_lower_floor_eased_to_their_portals() {
        let n = 101;                                            // two 400 m bores 11 m apart
        let a: Vec<f64> = (0..n).map(|i| -3.0 - 0.13 * (((i % 20) as f64) / 20.0)).collect();
        let b: Vec<f64> = vec![-3.06; n];
        let (xy, z, s, st) = bores(&[(0.0, 0.0, a.clone()), (11.0, 0.0, b.clone())]);
        let h = twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.0, 0.0, None);
        for i in 10..91 {                                       // (40 m and more from both portals: one floor)
            let lo = a[i].min(b[i]);
            assert!((h[i] - lo).abs() < 1e-6 && (h[n + i] - lo).abs() < 1e-6, "{} {} {} {}", i, h[i], h[n + i], lo);
        }
        assert_eq!((h[0], h[n - 1], h[n], h[2 * n - 1]), (a[0], a[n - 1], b[0], b[n - 1]));  // (pinned portals)
        for i in 0..2 * n { assert!(h[i] <= z[i]); }            // (never raised)
        // the bores in the other order: the same floors
        let (xy2, z2, s2, st2) = bores(&[(11.0, 0.0, b.clone()), (0.0, 0.0, a.clone())]);
        let h2 = twin_hold(&xy2, &z2, &s2, &st2, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.0, 0.0, None);
        assert_eq!(&h2[..n], &h[n..]);
        assert_eq!(&h2[n..], &h[..n]);
    }

    #[test]
    fn far_apart_two_levels_or_past_the_end_are_not_held_and_a_row_takes_its_lowest() {
        let n = 51;
        let a = vec![-3.0; n];
        let b = vec![-3.5; n];
        let (xy, z, s, st) = bores(&[(0.0, 0.0, a.clone()), (30.0, 0.0, b.clone())]);     // 30 m apart
        assert_eq!(twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.0, 0.0, None), z);
        let (xy, z, s, st) = bores(&[(0.0, 0.0, a.clone()), (10.0, 0.0, vec![-6.0; n])]);  // two levels
        assert_eq!(twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.0, 0.0, None), z);
        let (xy, z, s, st) = bores(&[(0.0, 0.0, a.clone()), (10.0, 400.0, b.clone())]);    // past its end
        assert_eq!(twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 0.0, 0.0, 0.0, None), z);
        // a row of three 10 m apart (the outer two not beside each other): the lowest holds all three
        let (xy, z, s, st) = bores(&[(0.0, 0.0, a.clone()), (10.0, 0.0, vec![-3.2; n]), (20.0, 0.0, b.clone())]);
        let h = twin_hold(&xy, &z, &s, &st, &[4.0, 4.0, 4.0], 3.4, COS, 1.0, 2.0, 0.0, 0.0, 0.0, None);
        for (i, v) in h.iter().enumerate() { assert!((v + 3.5).abs() < 1e-6, "{} {}", i, v); }
    }

    #[test]
    fn the_ease_scales_with_the_change_at_the_end() {
        // portals at one height (-3.0), the floors 0.1 m apart from the next station in: held from 0.1 / 0.01 - 4 = 6 m in
        let n = 101;
        let a: Vec<f64> = (0..n).map(|i| if i == 0 || i == n - 1 { -3.0 } else { -3.0 - 0.1 }).collect();
        let b: Vec<f64> = vec![-3.0; n];
        let (xy, z, s, st) = bores(&[(0.0, 0.0, a.clone()), (11.0, 0.0, b.clone())]);
        let h = twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.01, 0.01, None);
        for i in 2..n - 2 { assert!((h[n + i] - h[i]).abs() < 1e-9, "{} {} {}", i, h[i], h[n + i]); }
        assert_eq!((h[n], h[2 * n - 1]), (-3.0, -3.0));
        // a portal 0.2 m over its neighbour's floor there: eased over 0.2 / 0.01 = 20 m, not 40
        let b2: Vec<f64> = (0..n).map(|i| if i == 0 { -2.8 } else { -2.9 }).collect();
        let (xy, z, s, st) = bores(&[(0.0, 0.0, b.clone()), (11.0, 0.0, b2.clone())]);
        let h = twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.01, 0.01, None);
        assert_eq!(h[n], -2.8);                                     // (its portal kept)
        assert!((h[n + 5] + 3.0).abs() < 1e-9 && h[n + 4] > -3.0 + 1e-6, "{:?}", &h[n..n + 7]);   // (20 m in: held)
        // grade 0: the fixed ease as before
        let old = twin_hold(&xy, &z, &s, &st, &[4.0, 4.0], 3.4, COS, 1.0, 2.0, 40.0, 0.0, 0.0, None);
        assert!(old[n + 5] > -3.0 + 1e-6);
    }
}

#[cfg(test)]
mod row_kind_tests {
    use super::row_kinds;

    const COS: f64 = 0.9063077870366499;

    #[test]
    fn side_by_side_sections_as_one() {
        // the Harbor Tunnel's north mouth: one bore's box 96 m long, the other's 8 m, then full tubes; 11 m apart
        let n = 101;                                                 // 400 m, every 4 m
        let mut xy = vec![];
        let mut s = vec![];
        for y in [0.0, 11.0] {
            for i in 0..n { xy.push(i as f64 * 4.0); xy.push(y); s.push(i as f64 * 4.0); }
        }
        let a: Vec<i64> = (0..n).map(|i| if i <= 24 { 1 } else { 2 }).collect();
        let b: Vec<i64> = (0..n).map(|i| if i <= 2 { 1 } else { 2 }).collect();
        let k = [a.clone(), b.clone()].concat();
        let st = [0usize, n, 2 * n];
        let out = row_kinds(&xy, &s, &k, &st, &[5.1, 5.2], 3.4, COS, 30.0);
        assert_eq!(&out[..n], &a[..]);                               // (the longer box stays)
        assert_eq!(&out[n..], &a[..]);                               // (the other's box as long)
        // a full run between two boxes shorter than 30 m: a box
        let c: Vec<i64> = (0..n).map(|i| if (40..=45).contains(&i) { 1 } else { 2 }).collect();
        let d: Vec<i64> = (0..n).map(|i| if (40..=41).contains(&i) || (45..=46).contains(&i) { 1 } else { 2 }).collect();
        let out = row_kinds(&xy, &s, &[c.clone(), d].concat(), &st, &[5.1, 5.2], 3.4, COS, 30.0);
        assert!(out[n + 40..=n + 46].iter().all(|&v| v == 1) && out[40..=46].iter().all(|&v| v == 1));
        assert_eq!(out[39], 2);
        // apart: as they were
        let mut far = xy.clone();
        for i in 0..n { far[2 * (n + i) + 1] = 40.0; }
        assert_eq!(row_kinds(&far, &s, &k, &st, &[5.1, 5.2], 3.4, COS, 30.0), k);
    }
}

#[cfg(test)]
mod row_tests {
    use super::bore_rows;

    const COS: f64 = 0.9063077870366499;

    /// lines along +x from x0 to x1 at y, points every 4 m, floor z0 + gz * x
    fn lines(rows: &[(f64, f64, f64, f64, f64)]) -> (Vec<f64>, Vec<f64>, Vec<usize>) {
        let (mut xy, mut z, mut st) = (vec![], vec![], vec![0usize]);
        for &(y, x0, x1, z0, gz) in rows {
            let k = ((x1 - x0) / 4.0).round() as usize;
            for i in 0..=k {
                let x = x0 + (x1 - x0) * i as f64 / k as f64;
                xy.push(x);
                xy.push(y);
                z.push(z0 + gz * x);
            }
            st.push(z.len());
        }
        (xy, z, st)
    }

    #[test]
    fn four_bores_side_by_side_are_one_row() {
        // Fort McHenry's west mouth: four 14 m bores 11-15 m apart, portals staggered 4.5 m
        let r = [(0.0, 0.0, 400.0, -3.0, 0.0), (11.3, 4.5, 400.0, -3.0, 0.0), (25.9, 9.0, 400.0, -3.0, 0.0),
                 (36.6, 13.5, 400.0, -3.0, 0.0)];
        let (xy, z, st) = lines(&r);
        let (label, rows) = bore_rows(&xy, &z, &st, &[7.0; 4], &[1, 2, 3, 4], 3.4, 0.8, 2.0, 10.0, 4.0, 1.0);
        assert_eq!(label, vec![0, 0, 0, 0]);
        assert_eq!(rows.len(), 1);
        let row = &rows[0];
        assert_eq!(row.members, vec![0, 1, 2, 3]);
        assert!((row.width - (36.6 + 14.0)).abs() < 1e-6, "{}", row.width);
        let (p0, p1) = (row.line[0], row.line[row.line.len() - 1]);
        assert!((p0[0] - 0.0).abs() < 1e-6 && (p1[0] - 400.0).abs() < 1e-6, "{:?} {:?}", p0, p1);   // (all their reach)
        assert!((p0[1] - 18.3).abs() < 1e-6 && (p0[2] + 3.0).abs() < 1e-9, "{:?}", p0);           // (the middle)
        // any order of the parts: the same row (its line along the longest)
        let r2 = [r[2], r[0], r[3], r[1]];
        let (xy2, z2, st2) = lines(&r2);
        let (label2, rows2) = bore_rows(&xy2, &z2, &st2, &[7.0; 4], &[3, 1, 4, 2], 3.4, 0.8, 2.0, 10.0, 4.0, 1.0);
        assert_eq!(label2, vec![0, 0, 0, 0]);
        assert!((rows2[0].width - row.width).abs() < 1e-9);
        // two bores are no row (twin_tunnels pairs them); one road's sections, or floors at two levels, never beside
        let (xy3, z3, st3) = lines(&r[..2]);
        assert!(bore_rows(&xy3, &z3, &st3, &[7.0; 2], &[1, 2], 3.4, 0.8, 2.0, 10.0, 4.0, 1.0).1.is_empty());
        assert!(bore_rows(&xy, &z, &st, &[7.0; 4], &[1, 1, 3, 3], 3.4, 0.8, 2.0, 10.0, 4.0, 1.0).1.is_empty());
        let r4 = [r[0], r[1], (25.9, 9.0, 400.0, -9.0, 0.0), r[3]];
        let (xy4, z4, st4) = lines(&r4);
        assert!(bore_rows(&xy4, &z4, &st4, &[7.0; 4], &[1, 2, 3, 4], 3.4, 0.8, 2.0, 10.0, 4.0, 1.0).1.is_empty());
    }

}

#[cfg(test)]
mod copy_tests {
    use crate::dm::Dm;
    use super::copy_groups;

    fn flat(lines: &[Vec<[f64; 2]>]) -> (Vec<usize>, Vec<f64>) {
        let mut st = vec![0usize];
        let mut xy = vec![];
        for l in lines {
            for p in l {
                xy.push(p[0]);
                xy.push(p[1]);
            }
            st.push(st.last().unwrap() + l.len());
        }
        (st, xy)
    }

    #[test]
    fn copies_merge_pieces_do_not() {
        let a: Vec<[f64; 2]> = (0..50).map(|i| [i as f64 * 4.0, 0.0]).collect();          // a 196 m piece
        let a2: Vec<[f64; 2]> = (0..30).map(|i| [i as f64 * 4.0 + 0.2, 0.3]).collect();    // its clipped copy
        let b: Vec<[f64; 2]> = (0..20).map(|i| [300.0 + i as f64 * 4.0, 0.0]).collect();   // another piece, same road
        let c: Vec<[f64; 2]> = (0..50).map(|i| [i as f64 * 4.0, 0.5]).collect();           // another road beside
        let (st, xy) = flat(&[a.clone(), a2.clone(), b.clone(), c.clone()]);
        let g = copy_groups(&[1, 1, 1, 2], &st, &xy, 1.0, 0.5);
        assert_eq!(g, vec![0, 0, 2, 3]);
        // any order: the same groups (their first member the representative)
        let (st, xy) = flat(&[c, b, a2, a]);
        let g = copy_groups(&[2, 1, 1, 1], &st, &xy, 1.0, 0.5);
        assert_eq!(g, vec![0, 1, 2, 2]);
    }

    #[test]
    fn near_count_by_runs_is_the_plain_count() {
        // (crooked lines of many lengths, a copy beside each that leaves it and comes back)
        let mut seed = 7u64;
        let mut rnd = move || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 33) as f64 / (1u64 << 31) as f64
        };
        for n in [2usize, 3, 32, 33, 34, 65, 200] {
            let (mut x, mut y, mut way) = (0.0f64, 0.0f64, 0.0f64);
            let q: Vec<[f64; 2]> = (0..n).map(|_| {
                way += 1.4 * (rnd() - 0.5);
                x += 4.0 * way.dcos();
                y += 4.0 * way.dsin();
                [x, y]
            }).collect();
            let p: Vec<[f64; 2]> = (0..3 * n).map(|k| {
                let v = q[k % n];
                [v[0] + 5.0 * (rnd() - 0.5), v[1] + 5.0 * (rnd() - 0.5)]
            }).collect();
            for tol in [0.0, 0.33, 1.0, 8.0] {
                let plain = p.iter().filter(|&&pt| q.windows(2).any(|w| super::seg_d2(pt, w[0], w[1]) <= tol * tol)).count();
                assert_eq!(super::near_count(&p, &q, tol), plain, "{n} {tol}");
            }
        }
    }
}

#[cfg(test)]
mod uw_tests {
    use super::underwater_kinds;

    #[test]
    fn never_open_and_short_full_runs_are_boxes() {
        let s: Vec<f64> = (0..12).map(|i| i as f64 * 10.0).collect();
        // portal (0 cover), shallow lots, a 10 m bump of full cover, shallow again, then the deep part
        let c = [0.0, 4.5, 4.6, 9.0, 4.4, 5.0, 7.0, 8.5, 9.0, 12.0, 11.0, f64::NAN];
        let k = underwater_kinds(&s, &c, 7.98, 30.0);
        assert!(k.iter().all(|&v| v == 1 || v == 2));
        assert_eq!(k[3], 1, "a 20 m full run between boxes is a box");
        assert_eq!(&k[7..11], &[2, 2, 2, 2]);
        assert_eq!(k[11], 1, "NaN cover: a box, never open");
        // all deep: one tube
        assert_eq!(underwater_kinds(&s[..3], &[9.0, 9.0, 9.0], 7.98, 30.0), vec![2, 2, 2]);
        // a short part all full stays full (the whole part)
        assert_eq!(underwater_kinds(&[0.0, 5.0], &[9.0, 9.0], 7.98, 30.0), vec![2, 2]);
        // the same on any platform: no float sums, comparisons only
        assert_eq!(underwater_kinds(&s, &c, 7.98, 30.0), k);
    }

    #[test]
    fn on_land_a_box_from_where_one_fits() {
        let k = |c: &[f64]| super::underwater_land_kinds(&(0..c.len()).map(|i| i as f64 * 5.0).collect::<Vec<_>>(), c,
                                                         7.98, 6.0, 8.0);
        // the ramp open up to 6 m of cover, a box to 8 m, the full tube past it; the same the other way
        assert_eq!(k(&[0.0, 3.0, 5.9, 6.0, 6.5, 7.0, 8.0, 9.0]), vec![0, 0, 0, 1, 1, 1, 2, 2]);
        assert_eq!(k(&[9.0, 8.0, 7.0, 6.5, 6.0, 5.9, 3.0, 0.0]), vec![2, 2, 1, 1, 1, 0, 0, 0]);
        // a dip between two full tubes: roofed whole where the box fits all through, open where it does not
        assert_eq!(k(&[9.0, 7.0, 6.2, 7.0, 9.0]), vec![2, 1, 1, 1, 2]);
        assert_eq!(k(&[9.0, 7.0, 7.0, 2.0, 2.0, 2.0, 7.0, 7.0, 9.0]), vec![2, 1, 1, 0, 0, 0, 1, 1, 2]);
        // no full tube beside it: open as before; one sample short of a full tube is no box of its own
        assert_eq!(k(&[6.5, 7.0, 7.0, 6.5]), vec![0, 0, 0, 0]);
        assert_eq!(k(&[0.0, 3.0, 7.0, 8.0, 9.0]), vec![0, 0, 0, 2, 2]);
        // under a level street the cover is hardly 6 m for long: a few cm less here and there end no roof, half a metre
        // does, and it ends where a box fits
        assert_eq!(k(&[0.0, 5.9, 6.1, 5.8, 6.2, 5.9, 7.0, 9.0]), vec![0, 0, 1, 1, 1, 1, 1, 2]);
        assert_eq!(k(&[9.0, 7.0, 5.9, 6.2, 5.8, 6.1, 5.9, 0.0]), vec![2, 1, 1, 1, 1, 1, 0, 0]);
        assert_eq!(k(&[0.0, 6.1, 5.4, 6.2, 7.0, 9.0]), vec![0, 0, 0, 1, 1, 2]);
        // no cover read: open
        assert_eq!(k(&[9.0, f64::NAN, f64::NAN, f64::NAN]), vec![2, 0, 0, 0]);
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn portal_cover_from_inside_out() {
        use super::portal_cover;
        let s: Vec<f64> = (0..10).map(|i| i as f64 * 4.0).collect();
        // a ramp out of a street: no ground over its first metres, then rising; the tube from sample 8
        let cover = [0.0, 0.3, 0.8, 1.2, 1.6, 2.0, 2.4, 3.0, 5.0, 6.0];
        let kinds = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1];
        assert_eq!(portal_cover(&kinds, &cover, &s, 1.5, 8.0, true), vec![0, 0, 0, 0, 1, 1, 1, 1, 1, 1]);
        // a box under a meadow all along: covered whole
        let cover = [1.6, 1.7, 1.8, 2.0, 2.0, 2.0, 2.4, 3.0, 5.0, 6.0];
        assert_eq!(portal_cover(&kinds, &cover, &s, 1.5, 8.0, true), vec![1; 10]);
        // a short open stub before a shallow box: covered whole, as before
        let cover = [1.0, 1.6, 1.8, 2.0, 2.0, 2.0, 2.4, 3.0, 5.0, 6.0];
        assert_eq!(portal_cover(&kinds, &cover, &s, 1.5, 8.0, true), vec![1; 10]);
    }

    use super::*;

    fn run(edges: &[(i64, i64, Vec<f64>)], fixed: &[f64]) -> Vec<f64> {
        let (mut ea, mut eb, mut starts, mut s, mut g) = (vec![], vec![], vec![0i64], vec![], vec![]);
        for (a, b, prof) in edges {
            ea.push(*a);
            eb.push(*b);
            for (i, &v) in prof.iter().enumerate() {
                s.push(i as f64 * 10.0);
                g.push(v);
            }
            starts.push(s.len() as i64);
        }
        let nan = vec![f64::NAN; g.len()];
        chain_nodes(fixed.len(), &ea, &eb, &starts, &s, &g, &nan, &nan, fixed, 8.0, &[], &[])
    }

    #[test]
    fn split_tunnel_joint_inside() {
        // a 2-part tunnel under a ridge: portals at 100 and 110, the ridge 300 m high at the joint
        let z = run(&[(0, 1, vec![100.0, 200.0, 300.0]), (1, 2, vec![300.0, 200.0, 110.0])], &[100.0, f64::NAN, 110.0]);
        assert!((z[1] - 105.0).abs() < 1e-9, "{:?}", z);
    }

    #[test]
    fn reversed_part() {
        let z = run(&[(0, 1, vec![100.0, 200.0, 300.0]), (2, 1, vec![110.0, 200.0, 300.0])], &[100.0, f64::NAN, 110.0]);
        assert!((z[1] - 105.0).abs() < 1e-9, "{:?}", z);
    }

    #[test]
    fn junction_inside_and_branch() {
        // a T under the mountain: 0 -(2 edges)- 3, a branch from joint 1 to portal 4
        let z = run(&[(0, 1, vec![0.0, 100.0, 100.0]), (1, 2, vec![100.0, 100.0, 100.0]), (2, 3, vec![100.0, 50.0, 0.0]),
                      (1, 4, vec![100.0, 60.0, 30.0])],
                    &[0.0, f64::NAN, f64::NAN, 0.0, 30.0]);
        assert!(z[1].abs() < 1e-9 && z[2].abs() < 1e-9, "{:?}", z);
    }

    #[test]
    fn gully_gap_closed_cutting_kept() {
        use super::close_gaps;
        let s: Vec<f64> = (0..10).map(|i| i as f64 * 4.0).collect();
        let gc = vec![100.0; 10];
        let mut k = vec![1, 1, 1, 0, 0, 0, 2, 2, 2, 2];
        let level = gc.clone();
        close_gaps(&s, &gc, &level, &level, &mut k, 40.0, 3.0);
        assert_eq!(k, vec![1, 1, 1, 1, 1, 1, 2, 2, 2, 2]);
        let mut k = vec![1, 1, 1, 0, 0, 0, 2, 2, 2, 2];
        let walls = vec![106.0; 10];
        close_gaps(&s, &gc, &walls, &walls, &mut k, 40.0, 3.0);
        assert_eq!(k, vec![1, 1, 1, 0, 0, 0, 2, 2, 2, 2]);
        let mut k = vec![0, 0, 1, 1, 0, 0, 0, 0, 0, 0];    // (a portal's open run is no gap)
        close_gaps(&s, &gc, &level, &level, &mut k, 40.0, 3.0);
        assert_eq!(k, vec![0, 0, 1, 1, 0, 0, 0, 0, 0, 0]);
    }

    #[test]
    fn buried_under_flat_ground() {
        use super::buried_floor;
        let s: Vec<f64> = (0..=100).map(|i| i as f64 * 10.0).collect();
        let g = vec![20.0; s.len()];           // a level city, a 1 km tunnel under it
        let flat = g.clone();
        let f = buried_floor(&s, &g, &g, &flat, &flat, 4.0, 8.0, 0.06, 2.0, 40.0);
        assert!((f[0] - 20.0).abs() < 1e-9 && (f[100] - 20.0).abs() < 1e-9);
        assert!((f[50] - 12.0).abs() < 1e-9, "{}", f[50]);         // 8 m under the street in the middle
        assert!((f[5] - 17.0).abs() < 1e-9, "{}", f[5]);           // ramping down at 6 % from the portal
        // an open cutting (the ground beside 6 m higher): the hull
        let cut = vec![26.0; s.len()];
        let f = buried_floor(&s, &g, &g, &cut, &cut, 4.0, 8.0, 0.06, 2.0, 40.0);
        assert!(f.iter().all(|&v| (v - 20.0).abs() < 1e-9));
        // a gallery on a hillside: one side higher
        let f = buried_floor(&s, &g, &g, &cut, &flat, 4.0, 8.0, 0.06, 2.0, 40.0);
        assert!(f.iter().all(|&v| (v - 20.0).abs() < 1e-9));
    }

    /// (arcs, floor, buried) of a level line of `len` m (a sample every 4 m) under flat ground at 20 m, as roads.py's
    /// BURY_* have it: roads joining it at the samples `held`, streets over it at the arcs `streets`; roof: the rule
    /// that what is dug is roofed, or as without it.
    fn level_line(len: f64, held: &[usize], streets: &[f64], roof: bool) -> (Vec<f64>, Vec<f64>, bool) {
        let n = (len / 4.0).round() as usize + 1;
        let s: Vec<f64> = (0..n).map(|i| i as f64 * len / (n - 1) as f64).collect();
        let g = vec![20.0; n];
        let mut side = g.clone();
        for &h in held {
            side[h] = super::HELD;
        }
        let street: Vec<f64> = s.iter().map(|&v| if streets.iter().any(|&c| (v - c).abs() <= 6.0) { 1.0 } else { 0.0 })
            .collect();
        let roof = roof.then_some(super::Roof { covered: 6.0, max_grade: 0.08, street: &street });
        let (f, b) = super::buried_floor_flag(&s, &g, &g, &side, &side, 4.0, 6.5, 0.06, 2.0, 150.0, (true, true), roof);
        (s, f, b)
    }

    #[test]
    fn a_short_buried_line_is_roofed_not_an_open_pit() {
        // GitHub #1656: 171 m under a crossroads, dug to 5 m on 6 % ramps and roofed (from 6 m) nowhere
        let (_, f, b) = level_line(171.0, &[], &[], false);
        assert!(b && f.iter().all(|&v| 20.0 - v < 6.0) && f.iter().any(|&v| 20.0 - v > 4.0), "{:?}", f);
        let mut roofed = 0;
        for len in [152.0, 171.0, 190.0, 210.0, 230.0] {
            let (s, f, b) = level_line(len, &[], &[], true);
            let deep: Vec<usize> = (0..f.len()).filter(|&q| 20.0 - f[q] >= 6.0).collect();
            assert!((1..f.len()).all(|q| (f[q] - f[q - 1]).abs() <= 0.08 * (s[q] - s[q - 1]) + 1e-9), "{} m", len);
            if b {
                assert!(s[deep[deep.len() - 1]] - s[deep[0]] >= super::ROOF_RUN_M, "{} m: {:?}", len, f);
                roofed += 1;
            } else {
                assert!(f.iter().all(|&v| v == 20.0), "{} m: {:?}", len, f);
            }
        }
        assert!(roofed >= 3, "{}", roofed);
    }

    #[test]
    fn a_short_line_in_the_open_under_a_street_goes_below_it() {
        // New York, West Street: from one cutting to another, the ground between them flat and 3.5 m over it
        let s: Vec<f64> = (0..71).map(|i| 2.0 * i as f64).collect();
        let g: Vec<f64> = s.iter().map(|&v| (v.min(140.0 - v) / 3.0).min(3.5)).collect();
        let run = |at: &[f64]| {
            let street: Vec<f64> =
                s.iter().map(|&v| if at.iter().any(|&c| (v - c).abs() <= 6.0) { 1.0 } else { 0.0 }).collect();
            let roof = Some(super::Roof { covered: 6.0, max_grade: 0.08, street: &street });
            super::buried_floor_flag(&s, &g, &g, &g, &g, 4.0, 6.5, 0.06, 2.0, 150.0, (true, true), roof)
        };
        let (f, b) = run(&[60.0, 80.0]);
        assert!(b && s.iter().zip(&f).all(|(&v, &z)| (v - 70.0).abs() > 16.0 || 3.5 - z >= 6.0), "{:?}", f);
        assert!((1..f.len()).all(|q| (f[q] - f[q - 1]).abs() <= 0.08 * 2.0 + 1e-9), "{:?}", f);
        // (a mound near its end, 4.5 m over the hull there, had a lid: it keeps it)
        let gc: Vec<f64> = s.iter().zip(&g).map(|(&v, &z)| if (v - 16.0).abs() <= 6.0 { 4.5 } else { z }).collect();
        let lids = super::keep_lids(&s, &g, &gc, &f, 4.0, 6.0);
        for q in 0..s.len() {
            let mound = (s[q] - 16.0).abs() <= 6.0;
            assert!(if mound { lids[q] - f[q] >= 6.0 } else { lids[q] == gc[q] }, "{}", s[q]);
        }
        // no street over it, or one so near its mouth that no ramp gets below it: as it was
        for at in [&[][..], &[20.0][..], &[20.0, 70.0][..]] {
            let (f, b) = run(at);
            assert!(!b && f.iter().all(|&v| v.abs() < 1e-9), "{:?}: {:?}", at, f);
        }
    }

    #[test]
    fn a_long_buried_line_is_as_without_a_roof() {
        assert_eq!(level_line(600.0, &[], &[], false), level_line(600.0, &[], &[300.0], true));
    }

    #[test]
    fn a_street_over_the_ramp_is_not_cut() {
        // 600 m with a street 40 m in: the road crosses it at the ground, then goes down; the one at 300 m is roofed
        let (s, f, b) = level_line(600.0, &[], &[40.0, 300.0], true);
        assert!(b);
        for (&at, &z) in s.iter().zip(&f) {
            if (at - 40.0).abs() <= 6.0 {
                assert!(z == 20.0, "{} {}", at, z);
            }
            if (at - 300.0).abs() <= 6.0 {
                assert!(20.0 - z >= 6.0, "{} {}", at, z);
            }
        }
        // a crossroads 40 m wide over a line too short to be under it on ramps of its own: at the ground, no pit
        let (_, f, b) = level_line(171.0, &[], &[62.0, 109.0], true);
        assert!(!b && f.iter().all(|&v| v == 20.0), "{:?}", f);
        // a street one steeper ramp reaches under (6 % does not: 105 m to 6 m)
        let (s, f, _) = level_line(600.0, &[], &[96.0], true);
        assert!(s.iter().zip(&f).all(|(&at, &z)| (at - 96.0).abs() > 6.0 || 20.0 - z >= 6.0), "{:?}", f);
    }

    #[test]
    fn a_street_behind_the_portal_does_not_hold_the_ramp_from_the_next() {
        // (a city motorway under two streets) the road comes in 4 m down in its own trench, a street
        // over its first metres where no ramp is deep enough yet, the next one 100 m on: 8 % reaches 6 m under that
        // one from the first's place on the hull, not from the street's own height
        let s: Vec<f64> = (0..201).map(|i| i as f64 * 4.0).collect();
        let g: Vec<f64> = s.iter().map(|&v| if v == 0.0 { 16.0 } else { 20.0 }).collect();
        let street: Vec<f64> = s.iter().map(|&v| if (8.0..=28.0).contains(&v) || (96.0..=130.0).contains(&v) { 1.0 }
                                            else { 0.0 }).collect();
        let roof = super::Roof { covered: 6.0, max_grade: 0.08, street: &street };
        let gc: Vec<f64> = vec![20.0; s.len()];
        let (f, b) = super::buried_floor_flag(&s, &g, &gc, &gc, &gc, 4.0, 6.5, 0.06, 2.0, 150.0, (true, true), Some(roof));
        assert!(b);
        for (q, &at) in s.iter().enumerate() {
            assert!(!(96.0..=130.0).contains(&at) || 20.0 - f[q] >= 6.0, "{} {}", at, f[q]);
        }
        assert!((1..f.len()).all(|q| (f[q] - f[q - 1]).abs() <= 0.08 * (s[q] - s[q - 1]) + 1e-9), "{:?}", &f[..40]);
    }

    #[test]
    fn a_street_in_a_dip_of_the_ground_is_still_over_the_tunnel() {
        // (GitHub #2202, Prague: the floor's rounding left 5.93 m of the 6.0 in the dip, and the street held the road at
        // the ground) 600 m under a street whose ground dips by 1.5 m over 40 m
        let s: Vec<f64> = (0..151).map(|i| i as f64 * 4.0).collect();
        let g: Vec<f64> = s.iter().map(|&v| 20.0 - (1.5 - 1.5 * (v - 300.0f64).abs() / 40.0).max(0.0)).collect();
        let street: Vec<f64> = s.iter().map(|&v| if (v - 300.0f64).abs() <= 6.0 { 1.0 } else { 0.0 }).collect();
        let roof = super::Roof { covered: 6.0, max_grade: 0.08, street: &street };
        let run = |need: f64| super::buried_floor_flag(&s, &g, &g, &g, &g, 4.0, need, 0.06, 2.0, 150.0, (true, true),
                                                       Some(roof));
        let (f, b) = run(6.1);
        let k = 75;                                 // (the dip's lowest point)
        let c = super::ramped(&s, &super::lower_hull(&s, &g),
                              &g.iter().map(|&v| v - 6.1).collect::<Vec<f64>>(), &[], 0.06, 0.08, (true, true));
        assert!(g[k] - c[k] < 6.0, "no lack to correct: {}", g[k] - c[k]);
        assert!(b && (k - 1..=k + 1).all(|q| g[q] - f[q] >= 6.0), "{:?}", &f[k - 3..k + 4]);
        assert!((1..f.len()).all(|q| (f[q] - f[q - 1]).abs() <= 0.08 * (s[q] - s[q - 1]) + 1e-9));
        // (no deeper than it takes, and nothing changed away from it)
        assert!(g[k] - f[k] < 6.5 && (0..50).all(|q| (f[q] - c[q]).abs() < 1e-6), "{} {:?}", g[k] - f[k], &f[45..50]);
    }

    #[test]
    fn a_buried_line_is_a_full_tunnel_only_where_it_is_deep() {
        let s: Vec<f64> = (0..100).map(|i| i as f64 * 4.0).collect();
        let floor = vec![0.0; 100];
        let gc: Vec<f64> = (0..100).map(|i| if (10..13).contains(&i) || i >= 60 { 9.0 } else { 6.5 }).collect();
        let mut kinds = vec![2i64; 100];
        kinds[0] = 0;
        boxed_shallow(&s, &gc, &floor, &mut kinds, 8.0);
        assert!(kinds[0] == 0 && kinds[1..60].iter().all(|&k| k == 1) && kinds[60..].iter().all(|&k| k == 2));
    }

    #[test]
    fn a_line_mostly_under_little_ground_is_shallow() {
        let s: Vec<f64> = (0..100).map(|i| i as f64 * 5.0).collect();
        let floor = vec![0.0; 100];
        // a street 6 m over it with one deep spot; a hill over all but its mouths; no full tube at all
        let street: Vec<f64> = (0..100).map(|i| if (40..45).contains(&i) { 9.0 } else { 6.2 }).collect();
        let hill: Vec<f64> = (0..100).map(|i| (i.min(99 - i) as f64) * 2.0 + 4.0).collect();
        assert!(super::mostly_shallow(&s, &street, &floor, &[2; 100], 8.0));
        assert!(!super::mostly_shallow(&s, &hill, &floor, &[2; 100], 8.0));
        assert!(!super::mostly_shallow(&s, &street, &floor, &[1; 100], 8.0));
    }

    #[test]
    fn what_cannot_be_roofed_is_not_dug() {
        // a street joining the line in the middle of 160 m: no room for a ramp and a roof on either side
        let (_, f, b) = level_line(160.0, &[20], &[], true);
        assert!(!b && f.iter().all(|&v| v == 20.0), "{:?}", f);
        // the same join near one end of a longer line: only the side without the room stays at the ground
        let (s, f, b) = level_line(500.0, &[20], &[], true);
        assert!(b, "{:?}", f);
        assert!((0..f.len()).filter(|&q| s[q] <= 80.0).all(|q| f[q] == 20.0), "{:?}", f);
        assert!((f[f.len() / 2 + 10] - 13.5).abs() < 1e-6);
    }

    #[test]
    fn trench_floor_is_not_flat_ground() {
        use super::side_ground;
        let n = 20;
        let s: Vec<f64> = (0..n).map(|i| i as f64 * 4.0).collect();
        let gc = vec![5.0; n];
        let m = 4;
        // a wide trench: the floor for two offsets, then the walls (left at the 3rd offset, right at the 2nd)
        let (mut left, mut right) = (Vec::new(), Vec::new());
        for _ in 0..n {
            left.extend([5.1, 5.2, 11.5, 12.0]);
            right.extend([5.0, 12.0, 12.1, 12.0]);
        }
        let (l, r) = side_ground(&gc, &left, &right, m, &s, 2.5, 3.0, 40.0);
        assert!(l.iter().all(|&v| (v - 12.0).abs() < 1e-9) && r.iter().all(|&v| (v - 12.0).abs() < 1e-9), "{:?}", l);
        // a level city: the nearest offset's ground
        let flat: Vec<f64> = (0..n * m).map(|_| 5.2).collect();
        let (l, r) = side_ground(&gc, &flat, &flat, m, &s, 2.5, 3.0, 40.0);
        assert!(l.iter().chain(r.iter()).all(|&v| (v - 5.2).abs() < 1e-9));
        // a hillside (one wall) and a valley rising gently on both sides: the nearest offset's
        let mut hill = Vec::new();
        let mut gentle = Vec::new();
        for _ in 0..n {
            hill.extend([5.0, 5.0, 5.0, 5.0]);
            gentle.extend([6.0, 7.0, 8.0, 9.0]);
        }
        let (l, _r) = side_ground(&gc, &left, &hill, m, &s, 2.5, 3.0, 40.0);
        assert!((l[3] - 5.1).abs() < 1e-9);
        let (l, r) = side_ground(&gc, &gentle, &gentle, m, &s, 2.5, 3.0, 40.0);
        assert!((l[3] - 6.0).abs() < 1e-9 && (r[3] - 6.0).abs() < 1e-9);
        // a lid over the trench for 16 m (the ground level with the walls there): still the trench
        let mut gl = gc.clone();
        let (mut left2, mut right2) = (left.clone(), right.clone());
        for i in 8..12 {
            gl[i] = 12.0;
            for j in 0..m {
                left2[i * m + j] = 12.0;
                right2[i * m + j] = 12.0;
            }
        }
        let (l, _r) = side_ground(&gl, &left2, &right2, m, &s, 2.5, 3.0, 40.0);
        assert!(l[9] >= 12.0 + 3.0 - 1e-9, "{}", l[9]);
    }

    #[test]
    fn ground_road_joining_holds_the_floor() {
        use super::{buried_floor, join_arcs, side_ground_held, HELD};
        let s: Vec<f64> = (0..=100).map(|i| i as f64 * 10.0).collect();
        let xy: Vec<f64> = s.iter().flat_map(|&v| [v, 0.0]).collect();
        // a slip road ending on the line 300 m in (coming in square), another road ending 30 m beside it, the road the
        // tunnel goes on from at its portal, and a slip road forking off at the portal, 15 m away after 150 m
        let pts = [300.0, 40.0, 300.0, 0.3, 500.0, 60.0, 500.0, 30.0, -50.0, 0.0, 0.0, 0.0, 0.0, 0.0, 300.0, 30.0];
        let arcs = join_arcs(&xy, &s, &pts, &[0, 2, 4, 6, 8], 1.0, 15.0);
        assert_eq!(arcs.len(), 3, "{:?}", arcs);
        assert!(arcs[0] == (0.0, 0.0), "{:?}", arcs);                               // the approach
        assert!(arcs[1].0 == 0.0 && (arcs[1].1 - 148.0).abs() < 5.0, "{:?}", arcs); // the fork, until 15 m apart
        assert!((arcs[2].0 - 300.0).abs() < 1e-9 && (arcs[2].1 - 300.0).abs() < 1e-9);
        let g = vec![20.0; s.len()];
        let flat: Vec<f64> = g.clone();
        let (l, r) = side_ground_held(&g, &flat, &flat, 1, &s, 2.5, 3.0, 60.0, &arcs);
        assert!(l[30] == HELD && r[30] == HELD && l[29] == 20.0 && l[14] == HELD && l[16] == 20.0);
        let f = buried_floor(&s, &g, &g, &l, &r, 4.0, 8.0, 0.06, 2.0, 40.0);
        assert!(f[30] > 19.0, "{}", f[30]);                         // at the ground where the road joins
        assert!(f[10] > 19.0, "{}", f[10]);                         // and beside the fork
        assert!((f[70] - 12.0).abs() < 1e-9, "{}", f[70]);          // buried between the join and the portal
        assert!(f[35] > 20.0 - 0.06 * 50.0 - 1.0, "{}", f[35]);     // ramping away from the join at 6 %
    }

    #[test]
    fn dead_end_deep_and_shallow() {
        let z = run(&[(0, 1, vec![0.0, 50.0, 80.0])], &[0.0, f64::NAN]);
        assert!(z[1].abs() < 1e-9, "{:?}", z);       // closed, level
        let z = run(&[(0, 1, vec![0.0, 3.0, 4.0])], &[0.0, f64::NAN]);
        assert!((z[1] - 4.0).abs() < 1e-9, "{:?}", z); // a portal at its ground
    }
}
