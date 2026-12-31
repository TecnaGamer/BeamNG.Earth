//! The pocket where two decks part, filled whole.
//!
//! Two decks side by side share the gap between them (deck.rs: a twin's median, each half drawn out from its own edge).
//! Where the gap ends at the piece of road they part from, that road's end stands across it: a row, which has no strip.
//! The two halves are drawn square to their own edges, so a triangle along that end belonged to neither: holes of up to
//! 1.5 m2 in the lanes at the Fort Pitt Bridge, where a car's wheel fell in, with the higher deck's parapet hooked
//! round the hole. The last metres of the gap are therefore one polygon: along the one deck to the road's end, across it,
//! back along the other and over the two halves' outer line, cut into triangles on the vertices that are there.
//!
//! Integer mm and exact tests only; a pocket whose outline is no simple polygon stays as it was.
use crate::geom::*;
use std::collections::BTreeMap;

/// m of the gap filled whole from the road's end: where the decks lie at one height, and where one is a ledge (LEDGE_M)
/// over the other, which keeps its parapet past that
pub const FILL_M: f64 = 15.0;
pub const FILL_LEDGE_M: f64 = 3.0;
/// m of height between the two decks where the filling ends (deck.rs TWIN_DZ_M: further apart they are no twins): past
/// that it would be a ramp from one down to the other, in a lane (5.4 m over 6 m at a fork, GitHub #1584)
pub const FILL_APART_M: f64 = 1.5;
/// slope over the steeper of the two decks' own along the filling, and share of its area steeper than that: one with more
/// is a bank across a lane's edge, where the halves have one step in the middle of the gap; it is made only where no floor
/// closes the hole. A slope of FILL_FLAT is no bank whatever the decks'
pub const FILL_STEEP: f64 = 0.05;
pub const FILL_FLAT: f64 = 0.15;
pub const FILL_STEEP_SHARE: f64 = 0.15;
/// m and edges at most of the road's end across the gap (the widest gap of twins: deck.rs TWIN_M and both decks widened)
pub const END_M: f64 = 20.0;
const END_EDGES: usize = 40;
/// m2 and m round of a hole with the decks' faces all round it, filled whatever stands on its edges
pub const SLIT_M2: f64 = 1.5;
const SLIT_M: f64 = 30.0;
const SAMPLE_M: f64 = 0.5;
const EDGE_M: f64 = 0.15;
/// m between a line's start and the road's end it starts on (the halves' vertices are whole mm)
const FLOOR_TOL_M: f64 = 0.02;
/// m between the two halves' lines where they count as met
const FLOOR_MEET_M: f64 = 0.05;

/// A boundary chain of the decks as the search sees it: its vertices, and per edge the gap to the twin (0: none) and
/// whether it is a ledge over it.
pub struct Side<'a> { pub v: &'a [u32], pub gap: &'a [f64], pub ledge: &'a [bool], pub closed: bool }

/// A pocket: chain x from its vertex xi to its end, the road's end (its vertices, x's last and y's first included),
/// chain y from its start to its vertex yi. shut: both decks have a parapet from there on (the gap goes on open).
/// ring: the chain itself and one such end round a hole (x = y, all of it). cut: it ends where the decks come apart in
/// height.
#[derive(Debug, Clone, PartialEq)]
pub struct Pocket { pub x: usize, pub xi: usize, pub y: usize, pub yi: usize, pub end: Vec<u32>, pub shut: bool, pub ring: bool, pub cut: bool }

/// The pockets of the chains. ends: the directed edges (the deck on their left) with no strip of their own, start ->
/// end; at: a vertex's place in the plane (m); high: its height (m); most: m of the gap at most (the same pockets
/// whatever it is). Each ends where the decks come to lie more than FILL_APART_M over each other.
pub fn find(sides: &[Side], ends: &BTreeMap<u32, Vec<u32>>, at: &dyn Fn(u32) -> P2, high: &dyn Fn(u32) -> f64, most: f64) -> Vec<Pocket> {
    let len = |a: u32, b: u32| norm(sub(at(b), at(a)));
    let mut first: BTreeMap<u32, Vec<usize>> = BTreeMap::new();
    for (i, s) in sides.iter().enumerate() { if !s.closed && !s.gap.is_empty() { first.entry(s.v[0]).or_default().push(i); } }
    let mut out = Vec::new();
    for (x, s) in sides.iter().enumerate() {
        let n = s.gap.len();
        if s.closed || n == 0 { continue; }
        let mut end = vec![s.v[n]];
        let (mut from, mut l) = (s.v[n - 1], 0.0);
        let y = loop {
            // the outline of the gap, on the right: where several edges leave a vertex, the one turning farthest right
            let c = *end.last().unwrap();
            let Some(d) = unit(sub(at(c), at(from))) else { break None };
            let mut next: Option<(f64, u32, Option<usize>)> = None;
            let to = ends.get(&c).into_iter().flatten().map(|&b| (b, None));
            for (b, ch) in first.get(&c).into_iter().flatten().map(|&f| (sides[f].v[1], Some(f))).chain(to) {
                let Some(e) = unit(sub(at(b), at(c))) else { continue };
                let (w, u) = (dot(d, [e[1], -e[0]]), dot(d, e));
                let turn = if w <= 0.0 { 1.0 - u } else { u - 1.0 };        // (left -2..0, straight on 0, right 0..2)
                if next.map(|q| turn > q.0).unwrap_or(true) { next = Some((turn, b, ch)); }
            }
            let Some((_, b, ch)) = next else { break None };
            if ch.is_some() { break ch; }
            l += len(c, b);
            if l > END_M || end.len() > END_EDGES || end.contains(&b) { break None; }
            from = c;
            end.push(b);
        };
        let Some(y) = y else { continue };
        let t = &sides[y];
        if y == x {
            let round: f64 = (0..n).map(|e| len(s.v[e], s.v[e + 1])).sum();
            if s.gap.iter().all(|&g| g > 0.0) && round <= 2.0 * FILL_M { out.push(Pocket { x, xi: 0, y, yi: 0, end, shut: false, ring: true, cut: false }); }
            continue;
        }
        // (one deck's first metres may see no twin yet, across the mouth of the gap: the other's do)
        if !(s.gap[n - 1] > 0.0) && !(t.gap[0] > 0.0) { continue; }
        // how far back: to the first ledge past FILL_LEDGE_M on either side, else `most`, on both
        let nth = |k: usize, rev: bool| if rev { n - 1 - k } else { k };       // (the k-th edge from the road's end)
        let mut far = most;
        for (c, rev) in [(s, true), (t, false)] {
            let mut d = 0.0;
            for k in 0..c.gap.len() {
                let e = nth(k, rev);
                if d >= far || (!(c.gap[e] > 0.0) && d >= FILL_LEDGE_M) { break; }
                if c.ledge[e] { far = d.max(FILL_LEDGE_M); break; }
                d += len(c.v[e], c.v[e + 1]);
            }
        }
        // (and back to the last vertex on each side before one that lies too far over or under the other deck: none at the
        // road's end itself, no pocket)
        let (mut apart, mut cut) = (false, false);
        for (c, rev, o, ro) in [(s, true, t, false), (t, false, s, true)] {
            let (mut d, mut last) = (0.0, 0.0);
            for k in 0..=c.gap.len() {
                let v = c.v[if rev { n - k } else { k }];
                if absf(high(v) - beside(at(v), o, ro, at, high)) > FILL_APART_M {
                    far = last;
                    apart |= k == 0;
                    cut = true;
                    break;
                }
                if d >= far || k == c.gap.len() { break; }
                let e = nth(k, rev);
                last = d;
                d += len(c.v[e], c.v[e + 1]);
            }
        }
        if apart { continue; }
        let reach = |c: &Side, rev: bool| -> usize {
            let (mut k, mut d) = (0, 0.0);
            while k < c.gap.len() && d < far {
                let e = nth(k, rev);
                if !(c.gap[e] > 0.0) && d >= FILL_LEDGE_M { break; }
                d += len(c.v[e], c.v[e + 1]);
                k += 1;
            }
            k
        };
        let (i, j) = (n - reach(s, true), reach(t, false));
        let railed = |c: &Side, e: usize| !(c.gap[e] > 0.0) || c.ledge[e];
        let shut = i > 0 && j < t.gap.len() && railed(s, i - 1) && railed(t, j);
        out.push(Pocket { x, xi: i, y, yi: j, end, shut, ring: false, cut });
    }
    out
}

/// The floor of a gap whose decks come apart in height at once, up to where the outer lines of their halves meet: along
/// the lower deck's line and as high as it, so a step to the higher deck's half and no ramp. x, y: the two outer lines
/// from the road's end on; row: that end from x to y. The floor's outline as find's pockets go round, or None.
pub fn floor(x: &[[f64; 3]], y: &[[f64; 3]], row: &[[f64; 3]]) -> Option<Vec<[f64; 3]>> {
    let flat = |q: [f64; 3]| [q[0], q[1]];
    let k = row.len();
    if k < 2 || x.is_empty() || y.is_empty() { return None; }
    // (each line from its own corner of the road's end on: a half that is drawn past the other's line at once meets it
    // on its end; the corner of a line that starts on the road's end itself is no corner of the floor)
    let on = |q: [f64; 3], a: [f64; 3], b: [f64; 3]| {
        let ab = sub(flat(b), flat(a));
        let t = clampf(dot(sub(flat(q), flat(a)), ab) / dot(ab, ab).max(1e-12), 0.0, 1.0);
        norm(sub(flat(q), lerp(flat(a), flat(b), t))) < FLOOR_TOL_M
    };
    let line = |l: &[[f64; 3]], a: [f64; 3], b: [f64; 3]| -> Vec<[f64; 3]> {
        if on(l[0], a, b) { l.to_vec() } else { std::iter::once(a).chain(l.iter().copied()).collect() }
    };
    let (x, y) = (line(x, row[0], row[1]), line(y, row[k - 1], row[k - 2]));
    let touch = |q: P2, a: P2, b: P2| -> Option<f64> {
        let ab = sub(b, a);
        let t = clampf(dot(sub(q, a), ab) / dot(ab, ab).max(1e-12), 0.0, 1.0);
        (norm(sub(q, lerp(a, b, t))) <= FLOOR_MEET_M).then_some(t)
    };
    let far = |l: &[[f64; 3]], i: usize| norm(sub(flat(l[i]), flat(l[0]))) > FILL_M;
    let mut hit = None;
    'x: for i in 1..x.len() {
        if far(&x, i - 1) { break; }
        for j in 1..y.len() {
            if far(&y, j - 1) { break; }
            let (a, b, c, d) = (flat(x[i - 1]), flat(x[i]), flat(y[j - 1]), flat(y[j]));
            // (or they come within FLOOR_MEET_M at a vertex: either half is drawn to the middle of the gap by itself)
            let meet = seg_x(a, b, c, d).or_else(|| Some((1.0, touch(b, c, d)?))).or_else(|| Some((touch(d, a, b)?, 1.0)));
            if let Some((u, v)) = meet { hit = Some((i, j, u, v)); break 'x; }
        }
    }
    let (i, j, u, v) = hit?;
    let c = lerp(flat(x[i - 1]), flat(x[i]), u);
    let (zx, zy) = (x[i - 1][2] + (x[i][2] - x[i - 1][2]) * u, y[j - 1][2] + (y[j][2] - y[j - 1][2]) * v);
    let low = if zx <= zy { &x[..=i] } else { &y[..=j] };
    let (vs, ks): (Vec<u32>, Vec<f64>) = ((0..low.len() as u32).collect(), vec![0.0; low.len() - 1]);
    let side = Side { v: &vs, gap: &ks, ledge: &[], closed: false };
    let under = |q: [f64; 3]| [q[0], q[1], q[2].min(beside(flat(q), &side, false, &|k| flat(low[k as usize]), &|k| low[k as usize][2]))];
    let mut out = vec![[c[0], c[1], zx.min(zy)]];
    out.extend(x[1..i].iter().rev().map(|&q| under(q)));
    out.push(x[0]);
    out.extend_from_slice(&row[1..k - 1]);
    out.push(y[0]);
    out.extend(y[1..j].iter().map(|&q| under(q)));
    Some(out)
}

/// The height of a chain at its place nearest to q, over its metres next to the road's end (rev: the end is its last vertex).
fn beside(q: P2, c: &Side, rev: bool, at: &dyn Fn(u32) -> P2, high: &dyn Fn(u32) -> f64) -> f64 {
    let n = c.gap.len();
    let v = |k: usize| c.v[if rev { n - k } else { k }];
    let (mut d, mut best) = (0.0, (f64::INFINITY, high(v(0))));
    for k in 0..n {
        if d > FILL_M + END_M { break; }
        let (a, b) = (at(v(k)), at(v(k + 1)));
        let ab = sub(b, a);
        let u = clampf(dot(sub(q, a), ab) / dot(ab, ab).max(1e-12), 0.0, 1.0);
        let r = norm(sub(q, lerp(a, b, u)));
        if r < best.0 { best = (r, high(v(k)) + (high(v(k + 1)) - high(v(k))) * u); }
        d += norm(ab);
    }
    best.1
}

/// The small holes with decks all round (a slit where the edges of two roads that part do not quite meet, 1.8 m by 0.15 m
/// at the Fort Pitt Bridge): each its vertices, clockwise, and the chains' edges on it (chain, edge). ends: as find's.
pub fn slits(sides: &[Side], ends: &BTreeMap<u32, Vec<u32>>, at: &dyn Fn(u32) -> P2) -> Vec<(Vec<u32>, Vec<(usize, usize)>)> {
    type Edge = (u32, Option<(usize, usize)>);
    let mut next: BTreeMap<u32, Vec<Edge>> = BTreeMap::new();
    for (&a, l) in ends { for &b in l { next.entry(a).or_default().push((b, None)); } }
    for (i, s) in sides.iter().enumerate() { for e in 0..s.gap.len() {
        next.entry(s.v[e]).or_default().push((s.v[(e + 1) % s.v.len()], Some((i, e))));
    } }
    let mut seen: std::collections::BTreeSet<(u32, u32)> = Default::default();
    let mut out = Vec::new();
    for (&a, l) in &next { for &(b, own) in l {
        if seen.contains(&(a, b)) { continue; }
        let (mut v, mut on, mut to) = (vec![a], own.into_iter().collect::<Vec<_>>(), b);
        let mut round = norm(sub(at(b), at(a)));
        while to != a && round <= SLIT_M && v.len() < END_EDGES && !v.contains(&to) {
            let Some(d) = unit(sub(at(to), at(*v.last().unwrap()))) else { break };
            v.push(to);
            // (the outline of the hole, on the right: at a vertex the edge turning farthest right, as in find)
            let mut best: Option<(f64, Edge)> = None;
            for &q in next.get(&to).into_iter().flatten() {
                let Some(e) = unit(sub(at(q.0), at(to))) else { continue };
                let (w, u) = (dot(d, [e[1], -e[0]]), dot(d, e));
                let turn = if w <= 0.0 { 1.0 - u } else { u - 1.0 };
                if best.map(|b| turn > b.0).unwrap_or(true) { best = Some((turn, q)); }
            }
            let Some((_, (c, o))) = best else { break };
            round += norm(sub(at(c), at(to)));
            on.extend(o);
            to = c;
        }
        if to != a || v.len() < 3 { continue; }
        for k in 0..v.len() { seen.insert((v[k], v[(k + 1) % v.len()])); }
        let q = |e: usize| sub(at(v[e]), at(a));
        let two: f64 = (1..v.len() - 1).map(|e| q(e + 1)[0] * q(e)[1] - q(e + 1)[1] * q(e)[0]).sum();
        if two > 0.0 && two <= 2.0 * SLIT_M2 { out.push((v, on)); }
    } }
    out
}

/// The polygon's triangles (indices into p, anticlockwise), or None where it is not simple. p: clockwise, in mm.
/// Neighbours at one place are allowed (a half with no width).
pub fn triangles(p: &[I2]) -> Option<Vec<[usize; 3]>> {
    let mut id: Vec<usize> = Vec::new();
    for i in 0..p.len() { if id.last().map(|&k| p[k] != p[i]).unwrap_or(true) { id.push(i); } }
    while id.len() > 1 && p[id[0]] == p[*id.last().unwrap()] { id.pop(); }
    id.reverse();
    let n = id.len();
    if n < 3 || !simple(p, &id) { return None; }
    let area: i128 = (1..n - 1).map(|k| orient(p[id[0]], p[id[k]], p[id[k + 1]])).sum();
    if area <= 0 { return None; }
    let mut out = Vec::new();
    while id.len() > 2 {
        let m = id.len();
        // the ear with the shortest cut (ties: the first)
        let mut best: Option<(i128, usize)> = None;
        for k in 0..m {
            let (a, b, c) = (id[(k + m - 1) % m], id[k], id[(k + 1) % m]);
            let o = orient(p[a], p[b], p[c]);
            if o < 0 || (o == 0 && m > 3 && !flat_between(p[a], p[b], p[c])) { continue; }
            if o > 0 && id.iter().any(|&q| p[q] != p[a] && p[q] != p[b] && p[q] != p[c]
                && orient(p[a], p[b], p[q]) >= 0 && orient(p[b], p[c], p[q]) >= 0 && orient(p[c], p[a], p[q]) >= 0) { continue; }
            // (a vertex in line with its neighbours last: cut off alone it would leave a T joint)
            let d = [(p[c][0] - p[a][0]) as i128, (p[c][1] - p[a][1]) as i128];
            let cost = if o == 0 { i128::MAX } else { d[0] * d[0] + d[1] * d[1] };
            if best.map(|q| cost < q.0).unwrap_or(true) { best = Some((cost, k)); }
        }
        let (_, k) = best?;
        let (a, b, c) = (id[(k + m - 1) % m], id[k], id[(k + 1) % m]);
        if orient(p[a], p[b], p[c]) > 0 { out.push([a, b, c]); }
        id.remove(k);
    }
    Some(out)
}

/// The slope of a deck's line from end to end.
pub fn slope(l: &[[f64; 3]]) -> f64 {
    let d: f64 = l.windows(2).map(|w| norm(sub([w[1][0], w[1][1]], [w[0][0], w[0][1]]))).sum();
    if d < 0.5 { 0.0 } else { absf(l[l.len() - 1][2] - l[0][2]) / d }
}

/// The share (0 to 1, in plan) of the triangles that is steeper than `most`.
pub fn steep_share(tris: &[[[f64; 3]; 3]], most: f64) -> f64 {
    let (mut steep, mut all) = (0.0, 0.0);
    for t in tris {
        let (u, v) = ([0, 1, 2].map(|k| t[1][k] - t[0][k]), [0, 1, 2].map(|k| t[2][k] - t[0][k]));
        let n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
        all += absf(n[2]);
        if norm([n[0], n[1]]) > most * absf(n[2]) { steep += absf(n[2]); }
    }
    if all > 0.0 { steep / all } else { 0.0 }
}

/// Points inside a triangle, SAMPLE_M apart at most, EDGE_M off its edges (none in a sliver).
pub fn inside(t: [[f64; 3]; 3]) -> Vec<[f64; 3]> {
    let l = (0..3).map(|k| norm(sub([t[(k + 1) % 3][0], t[(k + 1) % 3][1]], [t[k][0], t[k][1]]))).fold(0.0, f64::max);
    let n = (((l / SAMPLE_M).ceil()) as usize).max(3);
    // (its height over the edge across from each corner)
    let side = |a: usize, b: usize| norm(sub([t[b][0], t[b][1]], [t[a][0], t[a][1]]));
    let two = absf((t[1][0] - t[0][0]) * (t[2][1] - t[0][1]) - (t[1][1] - t[0][1]) * (t[2][0] - t[0][0]));
    let h = [two / side(1, 2).max(1e-9), two / side(2, 0).max(1e-9), two / side(0, 1).max(1e-9)];
    let mut out = Vec::new();
    for i in 1..n { for j in 1..n - i {
        let (u, v) = (i as f64 / n as f64, j as f64 / n as f64);
        let w = 1.0 - u - v;
        // (at least EDGE_M off every edge: a sliver's points lie on the deck's own edge)
        if [w * h[0], u * h[1], v * h[2]].iter().any(|&d| d < EDGE_M) { continue; }
        out.push([0, 1, 2].map(|k| t[0][k] * w + t[1][k] * u + t[2][k] * v));
    } }
    out
}

fn flat_between(a: I2, b: I2, c: I2) -> bool {
    let d = |p: I2, q: I2| [(q[0] - p[0]) as i128, (q[1] - p[1]) as i128];
    let (u, v) = (d(b, a), d(b, c));
    u[0] * v[0] + u[1] * v[1] <= 0
}

/// No two edges that are not neighbours meet.
fn simple(p: &[I2], id: &[usize]) -> bool {
    let n = id.len();
    let sg = |x: i128| (x > 0) as i32 - (x < 0) as i32;
    let on = |a: I2, b: I2, q: I2| q[0] >= a[0].min(b[0]) && q[0] <= a[0].max(b[0]) && q[1] >= a[1].min(b[1]) && q[1] <= a[1].max(b[1]);
    for i in 0..n {
        let (a, b) = (p[id[i]], p[id[(i + 1) % n]]);
        for j in i + 2..n {
            if i == 0 && j == n - 1 { continue; }
            let (c, d) = (p[id[j]], p[id[(j + 1) % n]]);
            let (s1, s2) = (sg(orient(a, b, c)), sg(orient(a, b, d)));
            let (s3, s4) = (sg(orient(c, d, a)), sg(orient(c, d, b)));
            if s1 * s2 < 0 && s3 * s4 < 0 { return false; }
            if (s1 == 0 && on(a, b, c)) || (s2 == 0 && on(a, b, d)) || (s3 == 0 && on(c, d, a)) || (s4 == 0 && on(c, d, b)) { return false; }
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_slit_with_decks_all_round() {
        let p = [[-58.143, 72.240], [-59.641, 71.283], [-59.722, 71.411], [-70.0, 60.0]];
        let at = |i: u32| p[i as usize];
        let ends = |e: &[(u32, u32)]| { let mut m: BTreeMap<u32, Vec<u32>> = BTreeMap::new(); for &(a, b) in e { m.entry(a).or_default().push(b); } m };
        assert_eq!(slits(&[], &ends(&[(0, 1), (1, 2), (2, 0)]), &at), [(vec![0, 1, 2], vec![])]);
        // (one of its edges a chain's, and another road's edge leaving a corner)
        let side = Side { v: &[1, 2], gap: &[0.0], ledge: &[false], closed: false };
        assert_eq!(slits(&[side], &ends(&[(0, 1), (2, 0), (2, 3)]), &at), [(vec![0, 1, 2], vec![(0, 0)])]);
        assert!(slits(&[], &ends(&[(0, 2), (2, 1), (1, 0)]), &at).is_empty(), "a small deck of its own is no hole");
        let big = |i: u32| [[0.0, 0.0], [0.0, 2.0], [2.0, 0.0]][i as usize];
        assert!(slits(&[], &ends(&[(0, 1), (1, 2), (2, 0)]), &big).is_empty(), "2 m2 are no slit");
    }

    #[test]
    fn a_pocket_ends_where_the_decks_come_apart_in_height() {
        // the road's end across x = 0 from (0, 2) to (0, -2), one deck on either side of the gap past it, a vertex every 2 m
        let mut p: Vec<[f64; 3]> = Vec::new();
        let run = |drop: f64| {
            p.clear();
            for k in (0..=10).rev() { p.push([2.0 * k as f64, 2.0 + 0.2 * k as f64, 20.0]); }
            for k in 0..=10 { p.push([2.0 * k as f64, -2.0 - 0.2 * k as f64, 20.0 - drop * k as f64]); }
            let (x, y): (Vec<u32>, Vec<u32>) = ((0..11).collect(), (11..22).collect());
            let gap = [4.0; 10];
            let no = [false; 10];
            let sides = [Side { v: &x, gap: &gap, ledge: &no, closed: false }, Side { v: &y, gap: &gap, ledge: &no, closed: false }];
            let ends: BTreeMap<u32, Vec<u32>> = [(10u32, vec![11u32])].into();
            let q = p.clone();
            find(&sides, &ends, &|i| [q[i as usize][0], q[i as usize][1]], &|i| q[i as usize][2], FILL_M)
        };
        let mut run = run;
        let far = |q: &[Pocket]| { assert_eq!(q.len(), 1); (10 - q[0].xi, q[0].yi, q[0].cut) };
        assert_eq!(far(&run(0.0)), (8, 8, false));       // (15 m, to the next vertex)
        assert_eq!(far(&run(0.1)), (8, 8, false), "0.8 m apart at 16 m");
        assert_eq!(far(&run(0.4)), (3, 3, true), "1.2 m at the third vertex, 1.6 m at the fourth");
        assert_eq!(far(&run(2.0)), (0, 0, true), "apart at once");
        assert_eq!(far(&run(-2.0)), (0, 0, true), "whichever is the higher");
    }

    #[test]
    fn decks_apart_at_once_get_a_level_floor_up_to_where_their_halves_meet() {
        // GitHub #1584: one deck climbs 3.1 m in its first 2.7 m, the other's outer line is 1.9 m beside its half's
        let x = [[77.34, 15.78, 78.88], [75.51, 15.62, 78.99], [71.72, 16.0, 80.53]];
        let y = [[77.03, 13.93, 78.91], [74.66, 16.07, 82.03], [71.81, 18.48, 85.94]];
        let row = [[77.35, 15.93, 78.88], [76.91, 11.9, 78.91]];
        let area = |f: &[[f64; 3]]| {
            let p: Vec<I2> = f.iter().map(|q| mm2([q[0], q[1]])).collect();
            let t = triangles(&p).expect("a simple outline, clockwise");
            t.iter().map(|q| orient(p[q[0]], p[q[1]], p[q[2]])).sum::<i128>() as f64 / 2e6
        };
        let f = floor(&x, &y, &row).unwrap();
        assert!(f.iter().all(|q| q[2] > 78.8 && q[2] < 79.2), "no higher than the lower deck (81.4 on the other): {f:?}");
        assert!((1.5..2.5).contains(&area(&f)), "{} {f:?}", area(&f));
        // the other way round (mirrored): the same floor
        let m = |l: &[[f64; 3]]| l.iter().map(|q| [q[0], -q[1], q[2]]).collect::<Vec<_>>();
        let r: Vec<[f64; 3]> = m(&row).into_iter().rev().collect();
        let g = floor(&m(&y), &m(&x), &r).unwrap();
        assert!(absf(area(&f) - area(&g)) < 1e-2 && g.iter().all(|q| q[2] < 79.2), "{} {g:?}", area(&g));
        // halves that never meet: no floor
        assert!(floor(&x, &[[77.03, 13.93, 78.91], [70.0, 10.0, 85.0]], &row).is_none());
    }

    #[test]
    fn a_bank_is_told_by_its_share_of_the_filling() {
        // 1 m2 level, 1 m2 climbing 50 %
        let level = [[0.0, 0.0, 5.0], [2.0, 0.0, 5.0], [0.0, 1.0, 5.0]];
        let up = [[0.0, 0.0, 5.0], [0.0, 1.0, 5.0], [-2.0, 0.0, 6.0]];
        assert!(absf(steep_share(&[level, up], 0.15) - 0.5) < 1e-12);
        assert_eq!(steep_share(&[level, up], 0.6), 0.0);
        assert_eq!(steep_share(&[], 0.15), 0.0);
        assert!(absf(slope(&[[0.0, 0.0, 1.0], [3.0, 4.0, 1.5], [3.0, 9.0, 2.0]]) - 0.1) < 1e-12);
        assert_eq!(slope(&[[0.0, 0.0, 1.0]]), 0.0);
    }

    #[test]
    fn a_pocket_is_cut_into_triangles_that_cover_it() {
        // clockwise, one dent, one vertex on a straight edge
        let p: Vec<I2> = [[0, 0], [0, 4000], [2000, 4000], [2000, 1500], [3000, 4000], [6000, 4000], [6000, 0], [3000, 0]].to_vec();
        let t = triangles(&p).unwrap();
        let a: i128 = t.iter().map(|q| { let o = orient(p[q[0]], p[q[1]], p[q[2]]); assert!(o > 0); o }).sum();
        assert_eq!(a, 2 * (24_000_000 - 1_250_000));
        assert!((0..p.len()).all(|i| t.iter().any(|q| q.contains(&i))), "{t:?}");       // (no T joint on the straight edge)
        assert!(triangles(&p.iter().rev().copied().collect::<Vec<_>>()).is_none());       // the wrong way round: no pocket
        assert!(triangles(&[[0, 0], [4000, 4000], [4000, 0], [0, 4000]]).is_none());      // crossing itself
    }
}
