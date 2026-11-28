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
    /// right (as walked), and the arc at each of its nodes.
    #[allow(clippy::type_complexity)]
    fn profile(&self, end: usize, prev: &[Option<(usize, usize)>])
               -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, Vec<(usize, f64)>) {
        let mut steps = Vec::new(); // (edge, from node) from the end back to the start
        let mut u = end;
        while let Some((e, p)) = prev[u] {
            steps.push((e, p));
            u = p;
        }
        steps.reverse();
        let (mut ss, mut gs, mut nodes) = (Vec::new(), Vec::new(), vec![(u, 0.0)]);
        let (mut ls, mut rs) = (Vec::new(), Vec::new());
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
                let (l, r) = (self.sl.get(i).copied().unwrap_or(f64::NAN), self.sr.get(i).copied().unwrap_or(f64::NAN));
                ls.push(if fwd { l } else { r });
                rs.push(if fwd { r } else { l });
            }
            off += l;
            let to = self.adj[from].iter().find(|&&(e2, _)| e2 == e).map(|&(_, v)| v).unwrap_or(from);
            nodes.push((to, off));
        }
        (ss, gs, ls, rs, nodes)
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
    buried_floor_flag(s, g, gc, side_l, side_r, open_cover, need, grade, flat_m, min_run, (true, true)).0
}

/// buried_floor and whether it buried any of the line (true: its portals stand where the ramps reach the depth).
/// portals: (start, end) is a portal the ramps climb to; else a point inside the tunnel (a joint, a map cell's clip)
/// that holds its height but no ramp.
#[allow(clippy::too_many_arguments)]
pub fn buried_floor_flag(s: &[f64], g: &[f64], gc: &[f64], side_l: &[f64], side_r: &[f64], open_cover: f64,
                         need: f64, grade: f64, flat_m: f64, min_run: f64, portals: (bool, bool))
                         -> (Vec<f64>, bool) {
    let n = s.len();
    let floor = lower_hull(s, g);
    if n < 3 || !(need > 0.0) || gc.len() != n || side_l.len() != n || side_r.len() != n {
        return (floor, false);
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
        }
        i = j + 1;
    }
    if !any {
        return (floor, false);
    }
    // eased in and out at grade (the lower envelope of the targets' cones), never over the hull
    let mut c = target.clone();
    for q in 1..n {
        c[q] = c[q].min(c[q - 1] + grade * (s[q] - s[q - 1]));
    }
    for q in (0..n - 1).rev() {
        c[q] = c[q].min(c[q + 1] + grade * (s[q + 1] - s[q]));
    }
    let (z0, z1, total) = (floor[0], floor[n - 1], s[n - 1]);
    // (and no lower than `grade` from where a road on the ground joins it: HELD)
    let held: Vec<usize> = (0..n).filter(|&i| side_l[i] == HELD && side_r[i] == HELD && gc[i].is_finite()).collect();
    let mut out = floor.clone();
    let mut lows = vec![f64::NEG_INFINITY; n];
    for q in 0..n {
        let a = if portals.0 { z0 - grade * s[q] } else { f64::NEG_INFINITY };
        let b = if portals.1 { z1 - grade * (total - s[q]) } else { f64::NEG_INFINITY };
        let mut low = a.max(b);
        for &h in &held {
            low = low.max(gc[h] - grade * (s[q] - s[h]).abs());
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
    (out, true)
}

/// m: the half window of buried_floor's rounding passes
const BURY_SMOOTH_M: f64 = 12.0;

/// The floor height at each node of a tunnel network: edges e from node ea[e] to node eb[e] with their ground profile
/// (arc s from 0 at ea's end, ground g) at s[starts[e]..starts[e + 1]], g alike; fixed[n] the height of a portal node
/// (NaN: a joint inside, or a free end). The longest path (through unknown nodes) between two known nodes first: its
/// ground's lower hull through its two ends gives the nodes along it; then the next, until none is left. Then the free
/// ends: a dead end with less than `cover` of ground over the node it is reached from is a portal at its ground (a
/// map's tunnel end with no road mapped on to it, as before), else a closed end at that node's height (a cavern, a
/// chain cut short by the map cells read). NaN where no portal reaches. Pure.
#[pyfunction]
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
) -> Bound<'py, PyArray1<f64>> {
    let (ea, eb, starts, s, g, fixed) =
        (ea.as_slice().unwrap(), eb.as_slice().unwrap(), starts.as_slice().unwrap(), s.as_slice().unwrap(),
         g.as_slice().unwrap(), fixed.as_slice().unwrap());
    chain_nodes(n_nodes, ea, eb, starts, s, g, side_l.as_slice().unwrap(), side_r.as_slice().unwrap(), fixed, cover,
                bury.as_slice().unwrap())
        .into_pyarray(py)
}

#[allow(clippy::too_many_arguments)]
pub fn chain_nodes(n: usize, ea: &[i64], eb: &[i64], starts: &[i64], s: &[f64], g: &[f64], sl: &[f64], sr: &[f64],
                   fixed: &[f64], cover: f64, bury: &[f64]) -> Vec<f64> {
    // bury: [open_cover, need, grade, flat_m, min_run] for buried_floor (need <= 0 or empty: the hull)
    let portal: Vec<bool> = (0..n).map(|k| fixed.get(k).map_or(false, |v| v.is_finite())).collect();
    let floor_of = |ss: &[f64], gs: &[f64], gc: &[f64], ls: &[f64], rs: &[f64], ends: (bool, bool)| -> Vec<f64> {
        if bury.len() >= 5 {
            buried_floor_flag(ss, gs, gc, ls, rs, bury[0], bury[1], bury[2], bury[3], bury[4], ends).0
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
    let net = Net { adj, ea, starts, s, g, sl, sr };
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
            let (ss, mut gs, ls, rs, nodes) = net.profile(j, &prev);
            if gs.len() < 2 {
                break;
            }
            let gc = gs.clone();
            let last = gs.len() - 1;
            gs[0] = z[k];
            gs[last] = z[j];
            let f = floor_of(&ss, &gs, &gc, &ls, &rs, (portal[k], portal[j]));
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
        let (ss, mut gs, ls, rs, nodes) = net.profile(j, &prev);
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
        let f = floor_of(&ss, &gs, &gc, &ls, &rs, (portal[k], false));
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
    p.iter().filter(|&&pt| {
        if q.len() == 1 {
            let (ex, ey) = (pt[0] - q[0][0], pt[1] - q[0][1]);
            return ex * ex + ey * ey <= t2;
        }
        q.windows(2).any(|w| seg_d2(pt, w[0], w[1]) <= t2)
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
            if fid[i] != fid[j] || lines[i].is_empty() || lines[j].is_empty() {
                continue;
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
    let smooth = |x: f64| { let x = x.clamp(0.0, 1.0); x * x * (3.0 - 2.0 * x) };
    // per station: the bores holding it, (segment k on that bore, its fraction t, weight by the floors' difference)
    let mut held: Vec<Vec<(usize, f64, f64)>> = vec![Vec::new(); np_];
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

/// (654, BNE_ROADSYS=surface, t1g) Side-by-side portals of an underwater tunnel's bores pinned to one line before the
/// solve: subsea.profiles pins each bore's free portal at the ground there, and Fort McHenry's four west portals,
/// abreast 11-15 m apart, took the ground of a DEM cut at each, 1.6 m apart; their floors then met a few centimetres
/// to decimetres apart, and holding them after the solve left 0.27-0.69 m mouth steps (the open approaches follow a
/// portal only partly). Two free ends (per bore [start, end] in `free`) are side by side when their outward directions
/// (the end against the sample `look` samples in) lie within cos_par of each other, their portals within half[a] +
/// half[b] + gap across that direction and along_max along it, their heights within dz_max; rows of them
/// (transitively) are fitted one line p = a + b t over t, the portal's place along the row's mean direction (least
/// squares, the slope at most grade, a then the mean of p - b t), each portal moved to it by at most max_move (0: all
/// the way): each end's new height, NaN for an end in no row. Every sum in the ends' order (the bores' as given:
/// subsea's chains of its sorted part keys). xy: flat [x0, y0, ...] of every bore's samples; starts: n + 1 offsets;
/// p: per bore [start, end] its portal heights. Pure.
#[allow(clippy::too_many_arguments)]
pub fn portal_rows(xy: &[f64], starts: &[usize], half: &[f64], p: &[f64], free: &[bool], gap: f64, cos_par: f64,
                   along_max: f64, dz_max: f64, grade: f64, look: usize, max_move: f64) -> Vec<f64> {
    let nb = half.len();
    let mut out = vec![f64::NAN; 2 * nb];
    if starts.len() != nb + 1 || p.len() != 2 * nb || free.len() != 2 * nb || starts.windows(2).any(|w| w[1] < w[0])
        || starts[nb] * 2 != xy.len() {
        return out;
    }
    let pt = |k: usize| [xy[2 * k], xy[2 * k + 1]];
    // each free end: its point and outward unit direction
    let mut ends: Vec<(usize, [f64; 2], [f64; 2])> = Vec::new();     // (end index 2 b + e, point, outward)
    for b in 0..nb {
        let (i0, i1) = (starts[b], starts[b + 1]);
        if i1 < i0 + 2 { continue; }
        let lk = look.max(1).min(i1 - i0 - 1);
        for e in 0..2usize {
            if !free[2 * b + e] || !p[2 * b + e].is_finite() { continue; }
            let (a, q) = if e == 0 { (pt(i0), pt(i0 + lk)) } else { (pt(i1 - 1), pt(i1 - 1 - lk)) };
            let (dx, dy) = (a[0] - q[0], a[1] - q[1]);
            let l = (dx * dx + dy * dy).sqrt();
            if !(l > 0.0) { continue; }
            ends.push((2 * b + e, a, [dx / l, dy / l]));
        }
    }
    let n = ends.len();
    let mut root: Vec<usize> = (0..n).collect();
    fn find(r: &mut [usize], mut i: usize) -> usize {
        while r[i] != i { r[i] = r[r[i]]; i = r[i]; }
        i
    }
    for i in 0..n {
        for j in i + 1..n {
            let (ei, pi, di) = ends[i];
            let (ej, pj, dj) = ends[j];
            if ei / 2 == ej / 2 { continue; }
            if di[0] * dj[0] + di[1] * dj[1] < cos_par { continue; }
            let v = [pj[0] - pi[0], pj[1] - pi[1]];
            let along = v[0] * di[0] + v[1] * di[1];
            let across = (v[0] * di[1] - v[1] * di[0]).abs();
            if across > half[ei / 2] + half[ej / 2] + gap || along.abs() > along_max { continue; }
            if (p[ei] - p[ej]).abs() > dz_max { continue; }
            let (ri, rj) = (find(&mut root, i), find(&mut root, j));
            if ri != rj { root[ri.max(rj)] = ri.min(rj); }
        }
    }
    let mut rows: std::collections::BTreeMap<usize, Vec<usize>> = std::collections::BTreeMap::new();
    for i in 0..n {
        let r = find(&mut root, i);
        rows.entry(r).or_default().push(i);
    }
    for (_r, m) in rows {
        if m.len() < 2 { continue; }
        let (mut ux, mut uy) = (0.0f64, 0.0f64);
        for &i in &m { ux += ends[i].2[0]; uy += ends[i].2[1]; }
        let ul = (ux * ux + uy * uy).sqrt();
        if !(ul > 0.0) { continue; }
        let u = [ux / ul, uy / ul];
        let o = ends[m[0]].1;
        let t: Vec<f64> = m.iter().map(|&i| (ends[i].1[0] - o[0]) * u[0] + (ends[i].1[1] - o[1]) * u[1]).collect();
        let pv: Vec<f64> = m.iter().map(|&i| p[ends[i].0]).collect();
        let k = m.len() as f64;
        let tm = t.iter().sum::<f64>() / k;
        let pm = pv.iter().sum::<f64>() / k;
        let (mut stp, mut stt) = (0.0f64, 0.0f64);
        for (a, b) in t.iter().zip(&pv) { stp += (a - tm) * (b - pm); stt += (a - tm) * (a - tm); }
        let slope = if stt > 1e-9 { (stp / stt).clamp(-grade, grade) } else { 0.0 };
        let a0 = pv.iter().zip(&t).map(|(pp, tt)| pp - slope * tt).sum::<f64>() / k;
        for (&i, tt) in m.iter().zip(&t) {
            let fit = a0 + slope * tt;
            let p0 = p[ends[i].0];
            out[ends[i].0] = if max_move > 0.0 { p0 + (fit - p0).clamp(-max_move, max_move) } else { fit };
        }
    }
    out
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

/// (654, BNE_ROADSYS=surface, t1h) Each free portal (per bore [start, end] in `free`) standing beside another bore's
/// floor: that floor there (the lowest of several), NaN for one standing beside none. Beside by twin_hold's rule: the
/// portal's nearest point on the other bore inside it (not past its end), the two near parallel within cos_par at
/// their stations, within half[a] + half[b] + gap. The Harbor Tunnel's north portals are mapped 29 m apart along the
/// road, each floor falling at the grade from its own, so the two floors stood 2.1-2.6 m apart abreast; the portal
/// further in takes its neighbour's floor and the network is solved again (subsea.profiles). xy: flat [x0, y0, ...]
/// of every bore's samples, z their (held) floors; starts: n + 1 offsets. Pure.
#[allow(clippy::too_many_arguments)]
pub fn stagger_pins(xy: &[f64], z: &[f64], starts: &[usize], half: &[f64], free: &[bool], gap: f64, cos_par: f64)
                    -> Vec<f64> {
    let nb = half.len();
    let np_ = z.len();
    let mut out = vec![f64::NAN; 2 * nb];
    if starts.len() != nb + 1 || free.len() != 2 * nb || xy.len() != 2 * np_ || starts[nb] != np_
        || starts.windows(2).any(|w| w[1] < w[0]) {
        return out;
    }
    let pt = |k: usize| [xy[2 * k], xy[2 * k + 1]];
    for a in 0..nb {
        let (i0, i1) = (starts[a], starts[a + 1]);
        if i1 < i0 + 2 { continue; }
        for e in 0..2usize {
            if !free[2 * a + e] { continue; }
            let (g, h) = if e == 0 { (i0, i0 + 1) } else { (i1 - 1, i1 - 2) };
            let p = pt(g);
            let (ux, uy) = (pt(h)[0] - p[0], pt(h)[1] - p[1]);
            let ul = (ux * ux + uy * uy).sqrt();
            if !(ul > 0.0) { continue; }
            let ta = [ux / ul, uy / ul];
            let mut best = f64::NAN;
            for b in 0..nb {
                if b == a { continue; }
                let (j0, j1) = (starts[b], starts[b + 1]);
                let Some((d, _q, zb, k, t0)) = nearest_on(xy, z, j0, j1, p) else { continue };
                if (k == j0 && t0 < 0.0) || (k + 2 == j1 && t0 > 1.0) { continue; }
                if d > half[a] + half[b] + gap { continue; }
                let (aa, bb) = (pt(k), pt(k + 1));
                let (dx, dy) = (bb[0] - aa[0], bb[1] - aa[1]);
                let l = (dx * dx + dy * dy).sqrt();
                if !(l > 0.0) || ((ta[0] * dx + ta[1] * dy) / l).abs() < cos_par { continue; }
                if !(zb >= best) { best = if best.is_nan() { zb } else { best.min(zb) }; }
            }
            out[2 * a + e] = best;
        }
    }
    out
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_stagger_pins<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                                starts: PyReadonlyArray1<'py, i64>, half: PyReadonlyArray1<'py, f64>,
                                free: PyReadonlyArray1<'py, bool>, gap: f64, cos_par: f64) -> Bound<'py, PyArray1<f64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    stagger_pins(xy.as_slice().unwrap(), z.as_slice().unwrap(), &st, half.as_slice().unwrap(), free.as_slice().unwrap(),
                 gap, cos_par).into_pyarray(py)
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
const RAMP_CURV: f64 = 0.006;        // 1 / m: the ramp's curvature at the portal at most (0.6 g at 70 mph), its length allowing
const RAMP_SLOPE_M: f64 = 4.0;      // m out of the portal a plan's own grade there is read over (portal_ramps)
const PORTAL_AT_M: f64 = 1e-3;      // m out of a portal a plan's vertex is still the portal's own (portal_ramps)

#[allow(clippy::too_many_arguments)]
pub fn portal_ramps(xy: &[f64], z: &[f64], starts: &[usize], portals: &[[f64; 6]], join_m: f64, cos_par: f64,
                    max_delta: f64, grade: f64, min_len: f64, max_len: f64) -> (Vec<f64>, Vec<bool>) {
    let np_ = z.len();
    let nplan = starts.len().saturating_sub(1);
    let mut out = z.to_vec();
    let mut moved = vec![false; nplan];
    if xy.len() != 2 * np_ || starts.last().copied() != Some(np_) || starts.windows(2).any(|w| w[1] < w[0])
        || !(grade > 0.0) {
        return (out, moved);
    }
    for pr in portals {
        let (p, pz, o, gout) = ([pr[0], pr[1]], pr[2], [pr[3], pr[4]], pr[5]);
        let ol = (o[0] * o[0] + o[1] * o[1]).sqrt();
        if !(ol > 0.0) || !pz.is_finite() { continue; }
        let o = [o[0] / ol, o[1] / ol];
        for (q, mv) in moved.iter_mut().enumerate() {
            let (i0, i1) = (starts[q], starts[q + 1]);
            if i1 < i0 + 2 { continue; }
            let Some((d, _qp, zq, k, t0)) = nearest_on(xy, &out, i0, i1, p) else { continue };
            if d > join_m { continue; }
            let t = t0.clamp(0.0, 1.0);
            // the plan's way at the portal, taken outward
            let (a, b) = ([xy[2 * k], xy[2 * k + 1]], [xy[2 * k + 2], xy[2 * k + 3]]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let dl = (dx * dx + dy * dy).sqrt();
            if !(dl > 0.0) { continue; }
            let c = (dx * o[0] + dy * o[1]) / dl;
            if c.abs() < cos_par { continue; }
            let delta = pz - zq;
            if delta.abs() > max_delta || delta.abs() < 1e-4 { continue; }
            let len = (1.5 * delta.abs() / grade).clamp(min_len, max_len);
            // arc from the portal's point on the plan, along the plan outward (forward when it heads out, else back)
            let forward = c > 0.0;
            let seg = dl;
            let mut s = if forward { (1.0 - t) * seg } else { t * seg };
            let mut idx: Vec<usize> = Vec::new();
            if forward {
                let mut j = k + 1;
                loop {
                    idx.push(j);
                    if j + 1 >= i1 { break; }
                    j += 1;
                }
            } else {
                let mut j = k;
                loop {
                    idx.push(j);
                    if j == i0 { break; }
                    j -= 1;
                }
            }
            let mut arcs: Vec<f64> = Vec::with_capacity(idx.len());
            let mut prev = [p[0], p[1]];
            for (n, &j) in idx.iter().enumerate() {
                let v = [xy[2 * j], xy[2 * j + 1]];
                if n > 0 { s += ((v[0] - prev[0]).powi(2) + (v[1] - prev[1]).powi(2)).sqrt(); }
                prev = v;
                arcs.push(s);
            }
            // (all within the plan: a ramp longer than the plan ends at its far end, steeper, never cut off there with
            // a step to the next road's plan)
            // (t1i) a vertical curve, not a blend onto the floor's line: the plan moved by a cubic that takes the
            // difference delta and the floor's slope against the plan's own (m) at the portal and neither at the ramp's
            // end; its length 2 |delta| / |m| where the floor lies under a plan it climbs out to (the cubic is then the
            // parabola from the floor's grade to the plan's: one curvature all along, m^2 / (2 |delta|)). The blend onto
            // the floor's line turned from the plan's grade to the floor's within min_len whatever the grades: a floor
            // leaving at 8 % under a level approach, a crest of 1.0-1.26 g at 70 mph at the Harbor Tunnel's south
            // mouths (2026-11-27).
            let gp = idx.iter().zip(&arcs).find(|(_, &a)| a >= RAMP_SLOPE_M).or(idx.iter().zip(&arcs).last())
                .map(|(&j, &a)| if a > 1e-6 { (out[j] - zq) / a } else { 0.0 }).unwrap_or(0.0);
            let m = gout - gp;
            // (... and never shorter than 4 |m| / RAMP_CURV: the cubic's curvature at the portal where the difference is
            // small against the turn: Fort McHenry's east bore, its plan falling 6 % out of a portal the floor climbs 8 %
            // to, turned 14 % in min_len, a crest of 2.1 g at 70 mph)
            let len = if delta * m < 0.0 { 2.0 * delta.abs() / m.abs() } else { len };
            let len = len.max(4.0 * m.abs() / RAMP_CURV).clamp(min_len, max_len);
            let len = len.min(arcs.last().copied().unwrap_or(0.0)).max(1e-6);
            for (&j, &s) in idx.iter().zip(&arcs) {
                if s >= len { break; }
                let t = s / len;
                out[j] += delta * (2.0 * t * t * t - 3.0 * t * t + 1.0) + m * len * (t * t * t - 2.0 * t * t + t);
            }
            // the vertex just inside the portal on that segment (the plan's end there, or a vertex past it): to the floor
            // (t1i: a vertex AT the portal too, within PORTAL_AT_M either way: a plan beginning at the portal has its
            // first vertex there, 0 or a rounding's 1e-13 m out of it, and kept its own height: Fort McHenry's west
            // bore 2, 0.87 m under its floor at the portal's vertex, the ground dipping 0.23 m into the mouth)
            let back = if forward { k } else { k + 1 };
            if back >= i0 && back < i1 && ((xy[2 * back] - p[0]) * o[0] + (xy[2 * back + 1] - p[1]) * o[1]) <= PORTAL_AT_M {
                let din = (xy[2 * back] - p[0]) * o[0] + (xy[2 * back + 1] - p[1]) * o[1];     // (<= 0: inside)
                out[back] = pz + gout * din;
            }
            *mv = true;
        }
    }
    (out, moved)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn tunnel_portal_ramps<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                                starts: PyReadonlyArray1<'py, i64>, portals: PyReadonlyArray1<'py, f64>, join_m: f64,
                                cos_par: f64, max_delta: f64, grade: f64, min_len: f64, max_len: f64)
                                -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<bool>>) {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let pr: Vec<[f64; 6]> = portals.as_slice().unwrap().chunks_exact(6).map(|c| [c[0], c[1], c[2], c[3], c[4], c[5]]).collect();
    let (z, m) = portal_ramps(xy.as_slice().unwrap(), z.as_slice().unwrap(), &st, &pr, join_m, cos_par, max_delta,
                              grade, min_len, max_len);
    (z.into_pyarray(py), m.into_pyarray(py))
}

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

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_portal_rows<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                               half: PyReadonlyArray1<'py, f64>, p: PyReadonlyArray1<'py, f64>,
                               free: PyReadonlyArray1<'py, bool>, gap: f64, cos_par: f64, along_max: f64, dz_max: f64,
                               grade: f64, look: usize, max_move: f64) -> Bound<'py, PyArray1<f64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    portal_rows(xy.as_slice().unwrap(), &st, half.as_slice().unwrap(), p.as_slice().unwrap(), free.as_slice().unwrap(),
                gap, cos_par, along_max, dz_max, grade, look, max_move).into_pyarray(py)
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
mod stagger_tests {
    use super::stagger_pins;

    #[test]
    fn a_portal_further_in_takes_its_neighbours_floor() {
        // two bores 13 m apart, their west portals at x = 0 and x = 29, each floor falling 8 % from its own (2.4 m)
        let (mut xy, mut z) = (vec![], vec![]);
        for (y, x0) in [(0.0, 0.0), (13.0, 29.0)] {
            for i in 0..=50 {
                let x = x0 + i as f64 * (400.0 - x0) / 50.0;
                xy.push(x);
                xy.push(y);
                z.push((2.4 - 0.08 * (x - x0)).max(-10.0));
            }
        }
        let st = [0usize, 51, 102];
        let out = stagger_pins(&xy, &z, &st, &[5.2, 5.2], &[true, false, true, false], 3.4, 0.906);
        assert!(out[0].is_nan());                                    // (the outer portal: nobody beside it there)
        assert!((out[2] - (2.4 - 0.08 * 29.0)).abs() < 1e-9, "{:?}", out);
        assert!(out[1].is_nan() && out[3].is_nan());                 // (not free)
    }
}

#[cfg(test)]
mod ramp_tests {
    use super::{portal_ramps, RAMP_CURV};

    #[test]
    fn the_approach_meets_the_floor_and_eases_back() {
        // a portal at x = 0 (the tube to +x, its way out -x), its floor 0.4 m under the approach there
        let n = 41;                                                  // the approach from x = -160 to 0, every 4 m
        let xy: Vec<f64> = (0..n).flat_map(|i| [-160.0 + 4.0 * i as f64, 0.0]).collect();
        let z = vec![2.0; n];
        let (out, moved) = portal_ramps(&xy, &z, &[0, n], &[[0.0, 0.0, 1.6, -1.0, 0.0, 0.0]], 2.0, 0.866, 1.5, 0.02,
                                        10.0, 60.0);
        assert!(moved[0]);
        assert!((out[n - 1] - 1.6).abs() < 1e-9);                    // (at the portal: the floor)
        // eased over 1.5 * 0.4 / 0.02 = 30 m: its own height from there on, never more than 3 % between
        assert_eq!(out[n - 1 - 8], 2.0);
        for i in 0..n - 1 { assert!((out[i + 1] - out[i]).abs() / 4.0 <= 0.03 + 1e-9, "{} {:?}", i, &out[n - 10..]); }
        // the plan the other way round (from the portal out): the same
        let xy2: Vec<f64> = (0..n).flat_map(|i| [-4.0 * i as f64, 0.0]).collect();
        let (out2, _) = portal_ramps(&xy2, &z, &[0, n], &[[0.0, 0.0, 1.6, -1.0, 0.0, 0.0]], 2.0, 0.866, 1.5, 0.02,
                                     10.0, 60.0);
        let rev: Vec<f64> = out2.iter().rev().copied().collect();
        for i in 0..n { assert!((rev[i] - out[i]).abs() < 1e-9); }
        // (t1i) the plan's vertex at the portal a rounding out of it (the portal's point from the tunnel's line, the
        // plan's from the road's: 1e-10 m apart): the floor's there all the same (it kept its own height)
        let mut xy4 = xy2.clone();
        xy4[0] = -1e-10;
        let (out4, _) = portal_ramps(&xy4, &z, &[0, n], &[[0.0, 0.0, 1.6, -1.0, 0.0, 0.0]], 2.0, 0.866, 1.5, 0.02,
                                     10.0, 60.0);
        assert!((out4[0] - 1.6).abs() < 1e-9, "{}", out4[0]);
        for i in 1..n { assert!((out4[i] - out2[i]).abs() < 1e-6); }
        // a road crossing over the mouth, or one 2 m higher: left alone
        let xy3: Vec<f64> = (0..n).flat_map(|i| [0.5, -80.0 + 4.0 * i as f64]).collect();
        assert!(!portal_ramps(&xy3, &z, &[0, n], &[[0.0, 0.0, 1.6, -1.0, 0.0, 0.0]], 2.0, 0.866, 1.5, 0.02, 10.0, 60.0).1[0]);
        assert!(!portal_ramps(&xy, &vec![3.7; n], &[0, n], &[[0.0, 0.0, 1.6, -1.0, 0.0, 0.0]], 2.0, 0.866, 1.5, 0.02, 10.0,
                              60.0).1[0]);
    }

    #[test]
    fn a_steep_floor_under_a_level_approach_is_met_on_one_vertical_curve() {
        // (t1i) a level approach at 2.0, the portal sunk 1.09 m under it, the floor rising 8 % out of the portal: met
        // on one curve 4 x 0.08 / RAMP_CURV = 53.3 m long (the parabola's 27.25 m at least), its curvature within
        // RAMP_CURV (0.6 g at 70 mph) all along, within 5 cm of the approach's own height
        let n = 81;
        let xy: Vec<f64> = (0..n).flat_map(|i| [-(i as f64), 0.0]).collect();       // (from the portal out, every 1 m)
        let z = vec![2.0; n];
        let (out, moved) = portal_ramps(&xy, &z, &[0, n], &[[0.0, 0.0, 0.91, -1.0, 0.0, 0.08]], 2.0, 0.866, 3.0, 0.02,
                                        10.0, 80.0);
        assert!(moved[0]);
        assert!((out[0] - 0.91).abs() < 1e-9);
        assert!((out[1] - out[0] - 0.08).abs() < 0.003, "{}", out[1] - out[0]);     // (leaves on the floor's grade)
        for i in 1..n - 1 {
            let d2 = (out[i - 1] - 2.0 * out[i] + out[i + 1]).abs();
            assert!(d2 <= RAMP_CURV + 1e-6, "{} {}", i, d2);
            assert!(out[i] <= 2.05);
        }
        assert!(out[27] < 2.0);
        assert_eq!(out[54], 2.0);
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
    use super::{bore_rows, portal_rows};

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

    #[test]
    fn side_by_side_portals_on_one_line() {
        // four portals (bores heading -x from their portal at x0), staggered 4.5 m, the DEM's heights 1.6 m apart
        let r = [(0.0, -9.4, 400.0, 0.0, 0.0), (11.3, -4.9, 400.0, 0.0, 0.0), (25.9, 0.5, 400.0, 0.0, 0.0),
                 (36.6, 4.2, 400.0, 0.0, 0.0)];
        let (xy, _z, st) = lines(&r);
        let p = [-2.04, 0.0, -2.41, 0.0, -2.67, 0.0, -3.62, 0.0];
        let free = [true, false, true, false, true, false, true, false];
        let out = portal_rows(&xy, &st, &[7.0; 4], &p, &free, 3.4, COS, 25.0, 2.0, 0.04, 2, 0.0);
        let pins: Vec<f64> = (0..4).map(|b| out[2 * b]).collect();
        for b in 0..4 { assert!(pins[b].is_finite() && out[2 * b + 1].is_nan()); }
        // one line, its slope at most 4 % (from the first portal to the last: 13.6 m)
        let slope = (pins[3] - pins[0]) / 13.6;
        assert!((slope.abs() - 0.04).abs() < 1e-9, "{:?}", pins);
        let mean = |v: &[f64]| v.iter().sum::<f64>() / v.len() as f64;
        assert!((mean(&pins) - mean(&[-2.04, -2.41, -2.67, -3.62])).abs() < 1e-9);
        // apart: no row
        let r2 = [r[0], (80.0, -4.9, 400.0, 0.0, 0.0)];
        let (xy2, _z2, st2) = lines(&r2);
        let out2 = portal_rows(&xy2, &st2, &[7.0; 2], &p[..4], &free[..4], 3.4, COS, 25.0, 2.0, 0.04, 2, 0.0);
        assert!(out2.iter().all(|v| v.is_nan()));
    }
}

#[cfg(test)]
mod copy_tests {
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
        chain_nodes(fixed.len(), &ea, &eb, &starts, &s, &g, &nan, &nan, fixed, 8.0, &[])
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
