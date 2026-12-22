//! Match the solved deck and its connected approaches. Keep both samples around every protected
//! station fixed. Only the part of a mismatch the approach cannot take is offered to the deck.
//! Arc distances, deterministic node order, no platform maths.
use crate::geom::*;

pub const JOIN_M: f64 = 0.75;
const SWEEPS: usize = 400;

pub struct MatchPrm {
    pub ramp_min_m: f64,
    pub clear_m: f64,
    pub ride_a: f64,
}

// A cubic smoothstep's peak slope and curvature are 1.5 d/L and 6 d/L².
fn capacity(len: f64, grade: f64, speed: f64, ride_a: f64) -> f64 {
    (grade * len / 1.5).min(ride_a * len * len / (6.0 * speed * speed))
}

fn smooth(t: f64) -> f64 { t * t * (3.0 - 2.0 * t) }

/// Allowed magnitudes of a negative and a positive change. Each sample is (arc, height, weight).
/// Bound the grade and the three-point curvature of z + change * weight, not just of the change.
/// A measured profile already outside a limit may improve but must not get worse.
pub(crate) fn profile_bounds(samples: impl Iterator<Item = (f64, f64, f64)>, grade: f64,
                             curvature: f64, cap: f64) -> [f64; 2] {
    let mut bounds = [cap; 2];
    let mut constrain = |base: f64, rate: f64, limit: f64| {
        if absf(rate) <= 1e-12 { return; }
        let up = usize::from(rate > 0.0);
        bounds[up] = bounds[up].min((limit - base).max(0.0) / absf(rate));
        bounds[1 - up] = bounds[1 - up].min((limit + base).max(0.0) / absf(rate));
    };
    let mut samples = samples;
    let Some((mut x, mut z, mut w)) = samples.next() else { return bounds };
    let mut prev = None;
    for (s, h, f) in samples {
        let ds = s - x;
        if ds <= 1e-6 { continue; }
        let (g, r) = ((h - z) / ds, (f - w) / ds);
        constrain(g, r, grade);
        if let Some((d0, g0, r0)) = prev {
            let k = 2.0 / (ds + d0);
            constrain((g - g0) * k, (r - r0) * k, curvature);
        }
        prev = Some((ds, g, r));
        (x, z, w) = (s, h, f);
    }
    bounds
}

fn fade(d: f64, room: f64) -> f64 {
    if d < room { smooth(1.0 - d / room) } else { 0.0 }
}

/// How far each end can move along the deck before it meets a protected vertex. Interpolating
/// through zero at a hold *between* two vertices would still move the actual collision triangle.
fn room(arc: &[f64], holds: &[f64]) -> [f64; 2] {
    let len = arc[arc.len() - 1];
    let mut r = [len; 2];
    for &s in holds {
        let s = clampf(s, 0.0, len);
        let a = arc.partition_point(|&x| x <= s).saturating_sub(1);
        let b = arc.partition_point(|&x| x < s).min(arc.len() - 1);
        r[0] = r[0].min(arc[a]);
        r[1] = r[1].min(len - arc[b]);
    }
    r
}

/// (per-vertex deck changes, [ramp length, ramp change] per end, largest unresolved step).
/// A missing ground value is not a request to bring the deck down. Without a run only the
/// bounded deck match is available (the non-surface modes).
pub fn match_ends(parts: &[(Vec<P2>, Vec<f64>)], ends: &[(f64, f64)], holds: &[Vec<f64>],
                  runs: &[(f64, f64)], limits: &[(f64, f64)], prm: &MatchPrm)
                  -> (Vec<Vec<f64>>, Vec<[f64; 4]>, f64) {
    let mut nodes: Vec<(P2, f64)> = Vec::new();
    let mut dirs: Vec<Vec<P2>> = Vec::new();
    let mut of = Vec::with_capacity(parts.len());
    let mut arcs = Vec::with_capacity(parts.len());
    let mut rooms = Vec::with_capacity(parts.len());
    for (i, (p, z)) in parts.iter().enumerate() {
        let mut ix = [0; 2];
        let last = p.len() - 1;
        for (k, (j, q)) in [(0, 1), (last, last - 1)].into_iter().enumerate() {
            // Two decks can end at the same XY without sharing a joint.
            let n = nodes.iter().position(|&(xy, h)| norm(sub(xy, p[j])) <= JOIN_M && absf(h - z[j]) <= JOIN_M)
                .unwrap_or_else(|| { nodes.push((p[j], z[j])); dirs.push(Vec::new()); nodes.len() - 1 });
            dirs[n].push(unit(sub(p[q], p[j])).unwrap_or([1.0, 0.0]));
            ix[k] = n;
        }
        of.push(ix);
        let mut arc = Vec::with_capacity(p.len());
        arc.push(0.0);
        for w in p.windows(2) { arc.push(arc[arc.len() - 1] + norm(sub(w[1], w[0]))); }
        rooms.push(room(&arc, &holds[i]));
        arcs.push(arc);
    }
    let free: Vec<bool> = dirs.iter().map(|ds| ds.iter().all(|a| ds.iter().all(|b| dot(*a, *b) > 0.0))).collect();
    let mut c = vec![0.0f64; nodes.len()];
    let mut target = vec![[0.0; 2]; parts.len()];
    let mut avail = vec![[0.0; 2]; parts.len()];
    let mut adj = vec![Vec::new(); nodes.len()];
    for (i, (_, z)) in parts.iter().enumerate() {
        let (grade, speed) = limits[i];
        for k in 0..2 {
            let n = of[i][k];
            if !free[n] {
                // A hold splits the span: the joint sees a fixed zero, never the opposite end.
                let other = if holds[i].is_empty() { Some(of[i][1 - k]) } else { None };
                adj[n].push((other, 1.0 / rooms[i][k].max(1e-3)));
                continue;
            }
            let (g, run, h) = if k == 0 { (ends[i].0, runs[i].0, z[0]) } else { (ends[i].1, runs[i].1, z[z.len() - 1]) };
            if !g.is_finite() { continue; }
            let d = g - h;
            target[i][k] = d;
            let l = run - prm.clear_m;
            if l >= prm.ramp_min_m && dirs[n].len() == 1 {
                avail[i][k] = capacity(l, grade, speed, prm.ride_a);
            }
            let rem = d - clampf(d, -avail[i][k], avail[i][k]);
            if absf(rem) > absf(c[n]) { c[n] = rem; }
        }
    }
    // Harmonic changes at internal joints, shared by every incident part.
    for _ in 0..SWEEPS {
        let mut changed = false;
        for (n, neighbours) in adj.iter().enumerate() {
            if neighbours.is_empty() { continue; }
            let (mut w, mut v) = (0.0, 0.0);
            for &(o, weight) in neighbours {
                w += weight;
                if let Some(j) = o { v += weight * c[j]; }
            }
            let next = v / w;
            changed |= next != c[n];
            c[n] = next;
        }
        if !changed { break; }
    }

    // With no hold the two weights sum to one: only the difference changes the ride.
    // With a hold each end tapers to zero at its own bracketing vertex.
    let mut spans = Vec::new();
    for (i, (_, z)) in parts.iter().enumerate() {
        let [n, m] = of[i];
        if c[n] == 0.0 && c[m] == 0.0 { continue; }
        let (grade, speed) = limits[i];
        let curve = prm.ride_a / (speed * speed);
        let arc = &arcs[i];
        let len = arc[arc.len() - 1];
        let [a, b] = rooms[i];
        if holds[i].is_empty() {
            let samples = arc.iter().zip(z).map(|(&s, &h)| (s, h, fade(s, len)));
            let bounds = profile_bounds(samples, grade, curve, capacity(len, grade, speed, prm.ride_a));
            spans.push((n, m, bounds));
            continue;
        }
        for (node, run, start) in [(n, a, true), (m, b, false)] {
            if c[node] == 0.0 { continue; }
            let samples = arc.iter().zip(z).map(|(&s, &h)| (s, h, fade(if start { s } else { len - s }, run)));
            let [down, up] = profile_bounds(samples, grade, curve, capacity(run, grade, speed, prm.ride_a));
            c[node] = clampf(c[node], -down, up);
        }
        // A single held knot can see both tapers in the same curvature stencil.
        if c[n] * c[m] > 0.0 && a + b >= len - 1e-6 {
            let j = arc.partition_point(|&s| s < a);
            if j > 0 && j + 1 < arc.len() {
                let samples = (j - 1..=j + 1).map(|k| {
                    let s = arc[k];
                    (s, z[k], c[n] * fade(s, a) + c[m] * fade(len - s, b))
                });
                let scale = profile_bounds(samples, grade, curve, 1.0)[1];
                c[n] *= scale;
                if n != m { c[m] *= scale; }
            }
        }
    }
    // A cap at a shared joint can tighten the next span. Move endpoints only towards
    // zero; a tighter bound can travel at most one simple path through the joints.
    for _ in 0..nodes.len() {
        let mut changed = false;
        for &(n, m, [down, up]) in &spans {
            let (hi, lo, limit) = if c[n] >= c[m] { (n, m, up) } else { (m, n, down) };
            let delta = c[hi] - c[lo];
            if delta <= limit + 1e-12 { continue; }
            if c[lo] >= 0.0 { c[hi] = c[lo] + limit; }
            else if c[hi] <= 0.0 { c[lo] = c[hi] - limit; }
            else {
                let scale = limit / delta;
                c[hi] *= scale;
                c[lo] *= scale;
            }
            changed = true;
        }
        if !changed { break; }
    }

    let mut ramps = vec![[0.0; 4]; parts.len()];
    let mut short = 0.0f64;
    for (i, arc) in arcs.iter_mut().enumerate() {
        let (grade, speed) = limits[i];
        let len = arc[arc.len() - 1];
        let [a, b] = rooms[i];
        let [n, m] = of[i];
        for x in arc {
            *x = c[n] * fade(*x, a) + c[m] * fade(len - *x, b);
        }
        for k in 0..2 {
            let node = of[i][k];
            let g = if k == 0 { ends[i].0 } else { ends[i].1 };
            if !free[node] || !g.is_finite() { continue; }
            let d = c[node] - target[i][k];
            let dz = clampf(d, -avail[i][k], avail[i][k]);
            short = short.max(absf(d - dz));
            if absf(dz) < 0.00005 { continue; }
            let run = if k == 0 { runs[i].0 } else { runs[i].1 };
            ramps[i][2 * k] = prm.ramp_min_m.max(1.5 * absf(dz) / grade)
                .max(speed * (6.0 * absf(dz) / prm.ride_a).sqrt()).min(run - prm.clear_m);
            ramps[i][2 * k + 1] = dz;
        }
    }
    (arcs, ramps, short)
}

/// (M5 round 8) One road line of approach_run's neighbourhood: its points, each connector on it (arc m from its first
/// point, node id) and the arcs where a structure or tunnel range of it begins or ends (stops).
pub struct RunLine { pub pts: Vec<P2>, pub nodes: Vec<(f64, u64)>, pub stops: Vec<f64> }

const RUN_EPS: f64 = 0.05;      // m: a connector this near a line's end is at its end; one ahead lies past this

fn arc_len(p: &[P2]) -> f64 {
    let mut l = 0.0;
    for w in p.windows(2) { l += norm(sub(w[1], w[0])); }
    l
}

fn point_at(p: &[P2], s: f64) -> P2 {
    let mut a = 0.0;
    for w in p.windows(2) {
        let l = norm(sub(w[1], w[0]));
        if l > 0.0 && a + l >= s {
            let u = clampf((s - a) / l, 0.0, 1.0);
            return [w[0][0] + u * (w[1][0] - w[0][0]), w[0][1] + u * (w[1][1] - w[0][1])];
        }
        a += l;
    }
    p[p.len() - 1]
}

/// (M5 round 8) A deck end's approach from arc s0 of line li, walking forward (fwd) or back along it: (m of it free of
/// junctions and structures, at most max_m; its points every <= 2 m over that). A connector ahead ends it (a
/// junction) unless it is the line's own end and exactly one other line meets it there, at that line's own end (the
/// road going on: the walk goes on along it); a structure's or tunnel's range boundary ahead ends it too, as does a
/// line ending with no connector. Pure.
pub fn approach_run(lines: &[RunLine], li: usize, s0: f64, fwd: bool, max_m: f64) -> (f64, Vec<P2>) {
    let mut refs: std::collections::BTreeMap<u64, Vec<(usize, f64)>> = std::collections::BTreeMap::new();
    for (i, l) in lines.iter().enumerate() {
        for &(s, n) in &l.nodes { refs.entry(n).or_default().push((i, s)); }
    }
    let (mut li, mut s, mut fwd) = (li, s0, fwd);
    let mut walked = 0.0f64;
    let mut pts: Vec<P2> = Vec::new();
    for _hop in 0..64 {
        if li >= lines.len() || lines[li].pts.len() < 2 { break; }
        let l = &lines[li];
        let len = arc_len(&l.pts);
        let dist = |x: f64| if fwd { x - s } else { s - x };
        let room = dist(if fwd { len } else { 0.0 }).max(0.0);
        // (the nearest event ahead: 0 the line's end, 1 a connector, 2 a structure's boundary)
        let (mut ev_d, mut kind, mut node) = (room, 0u8, 0u64);
        for &(x, n) in &l.nodes {
            let d = dist(x);
            // (behind or at the start; but a walk starting at the line's end takes the connector there: the road
            // goes on past a deck end at its line's end)
            if d <= RUN_EPS && !(room <= RUN_EPS && absf(d - room) <= RUN_EPS) { continue; }
            let d = if d >= room - RUN_EPS { room } else { d };
            if d < ev_d || (d == ev_d && kind == 0) { ev_d = d; kind = 1; node = n; }
        }
        for &x in &l.stops {
            let d = dist(x);
            if d > RUN_EPS && d < ev_d { ev_d = d; kind = 2; }
        }
        let take = ev_d.min(max_m - walked).max(0.0);
        // At a connector the first line can already be at its end. Emit the joint
        // once: a duplicate zero-length interval has no tangent for a short link.
        if pts.is_empty() { pts.push(point_at(&l.pts, s)); }
        let k = (take / 2.0).ceil() as usize;
        for j in 1..=k {
            let d = take * j as f64 / k as f64;
            pts.push(point_at(&l.pts, if fwd { s + d } else { s - d }));
        }
        walked += take;
        if walked >= max_m { return (max_m, pts); }
        if kind != 1 || ev_d < room { return (walked, pts); }
        // (the line's end at a connector: on over a plain continuation)
        let others: Vec<(usize, f64)> = refs.get(&node).map(|v| v.iter().copied().filter(|&(i, _)| i != li).collect()).unwrap_or_default();
        if others.len() != 1 { return (walked, pts); }
        let (oi, os) = others[0];
        if oi >= lines.len() || lines[oi].pts.len() < 2 { return (walked, pts); }
        let olen = arc_len(&lines[oi].pts);
        if os <= RUN_EPS { fwd = true; } else if olen - os <= RUN_EPS { fwd = false; } else { return (walked, pts); }
        // A new bridge or tunnel can start exactly at the connector, not just ahead of it.
        if lines[oi].stops.iter().any(|&x| absf(x - os) <= RUN_EPS) { return (walked, pts); }
        li = oi;
        s = if fwd { 0.0 } else { olen };
    }
    (walked, pts)
}

/// (M5 round 8) A kept end's approach ramp (roadsys.pins_near): at each arc m s along the approach from its read point,
/// the change to the plans' ground there: dz0 (the deck end's height less that ground at the read point) times a
/// smoothstep from 1 at s = 0 to 0 at s = ramp (0 past it). Pure.
pub fn ramp_dz(s: &[f64], dz0: f64, ramp: f64) -> Vec<f64> {
    s.iter().map(|&x| {
        let f = if ramp > 0.0 { clampf(1.0 - x / ramp, 0.0, 1.0) } else { 0.0 };
        dz0 * smooth(f)
    }).collect()
}

/// The clear run of an ordinary ramp can be longer than the entire road between a deck
/// and a portal. Fit that *road*, not a correction superimposed on its existing climb.
/// Keep the far height exactly; approach the measured tangents only as far as the grade
/// and acceleration of the resulting cubic allow. No feasible chord means no link.
pub fn link_dz(s: &[f64], ground: &[f64], start: f64, tangent: f64,
               grade: f64, curvature: f64) -> Option<Vec<f64>> {
    let n = s.len();
    if n < 3 || ground.len() != n || !start.is_finite() || !tangent.is_finite()
        || !ground.iter().all(|z| z.is_finite()) || !s.windows(2).all(|p| p[1] > p[0]) {
        return None;
    }
    let len = s[n - 1] - s[0];
    let slope = (ground[n - 1] - start) / len;
    if absf(slope) > grade { return None; }
    let last = (ground[n - 1] - ground[n - 2]) / (s[n - 1] - s[n - 2]);
    let (a, b) = (tangent - slope, last - slope);
    // The three Bezier controls of the derivative are slope + scale * [a, -a-b, b].
    // Curvature is linear, so its maximum is at an end.
    let mut scale = 1.0f64;
    for d in [a, -a - b, b] {
        if d > 0.0 { scale = scale.min((grade - slope) / d); }
        if d < 0.0 { scale = scale.min((-grade - slope) / d); }
    }
    let bend = absf(4.0*a + 2.0*b).max(absf(2.0*a + 4.0*b));
    if bend > 0.0 { scale = scale.min(curvature * len / bend); }
    let mut dz = Vec::with_capacity(n);
    for (&x, &h) in s.iter().zip(ground) {
        let t = (x - s[0]) / len;
        let v = start + (x - s[0]) * slope + len * scale * t * (1.0 - t) * (a * (1.0 - t) - b * t);
        // A sample on another level is not a continuation of this approach.
        if absf(v - h) > 3.0 { return None; }
        dz.push(v - h);
    }
    dz[n - 1] = 0.0;
    Some(dz)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn prm() -> MatchPrm { MatchPrm { ramp_min_m: 20.0, clear_m: 20.0, ride_a: 1.962 } }

    #[test]
    fn the_whole_short_link_can_fit_when_an_additive_ramp_cannot() {
        let s: Vec<_> = (0..=18).map(|i| i as f64).collect();
        let g: Vec<_> = s.iter().map(|x| 56.2 + 0.05 * x).collect();
        let dz = link_dz(&s, &g, 57.6, 0.02, 0.05, 0.002).unwrap();
        let h: Vec<_> = g.iter().zip(dz).map(|(z, d)| z + d).collect();
        assert_eq!(h[0], 57.6);
        assert_eq!(h[18], g[18]);
        assert!(h.windows(2).all(|p| absf(p[1] - p[0]) <= 0.05));
        assert!(h.windows(3).all(|p| absf(p[2] - 2.0*p[1] + p[0]) <= 0.00200001));
        assert!(link_dz(&s, &g, 59.0, 0.02, 0.05, 0.002).is_none());
        let mut lower = g;
        lower[9] -= 6.0;
        assert!(link_dz(&s, &lower, 57.6, 0.02, 0.05, 0.002).is_none());
    }

    #[test]
    fn a_ten_metre_hollow_goes_onto_the_connected_approach() {
        let part = ((0..=20).map(|i| [i as f64 * 5.0, 0.0]).collect(), vec![20.0; 21]);
        let (dz, r, short) = match_ends(&[part], &[(10.0, f64::NAN)], &[vec![42.0, 58.0]],
                                       &[(330.0, 0.0)], &[(0.05, 31.3)], &prm());
        assert_eq!(short, 0.0);
        assert!(dz[0].iter().all(|&d| d == 0.0));
        assert_eq!(r[0], [300.0, 10.0, 0.0, 0.0]);
        let arc: Vec<_> = (0..=301).map(|i| i as f64).collect();
        let z = ramp_dz(&arc, r[0][1], r[0][0]);
        assert_eq!(z[0], 10.0);
        assert_eq!(z[300], 0.0);
        assert!(z.windows(2).all(|p| absf(p[1] - p[0]) <= 0.05));
        assert!(z.windows(3).all(|p| absf(p[0] - 2.0*p[1] + p[2]) * 31.3 * 31.3 <= 1.962));
    }

    #[test]
    fn protect_both_brackets_and_limit_the_remaining_run_in_either_direction() {
        let part = ((0..=20).map(|i| [i as f64 * 5.0, 0.0]).collect(), vec![20.0; 21]);
        let (dz, r, short) = match_ends(&[part], &[(10.0, 30.0)], &[vec![42.0, 58.0]],
                                       &[(60.0, 30.0)], &[(0.05, 31.3)], &prm());
        assert!(short > 9.0);
        assert!(r[0][0] <= 40.0 && r[0][1] > 0.0 && r[0][2] == 0.0);
        assert!(dz[0][0] < 0.0 && dz[0][20] > 0.0);
        assert!(dz[0][8..=12].iter().all(|&d| d == 0.0));
        assert!(dz[0].windows(2).all(|p| absf(p[1] - p[0]) <= 5.0 * 0.05));
        assert!(dz[0].windows(3).all(|p| absf(p[0] - 2.0*p[1] + p[2]) * 31.3 * 31.3 <= 25.0 * 1.962));
    }

    #[test]
    fn a_measured_curve_uses_the_same_ride_budget_as_the_match() {
        let v = 31.3;
        let curvature = prm().ride_a / (v * v);
        for (step, holds) in [(1.0, vec![]), (0.65, vec![]), (0.65, vec![10.0])] {
            let mut x: Vec<_> = (0..=20).map(|i| i as f64).collect();
            x[1] = step;
            x[19] = 20.0 - step;
            let xy: Vec<_> = x.iter().map(|&s| [s, 0.0]).collect();
            let z: Vec<_> = x.iter().map(|&s| 0.5 * curvature * (s - 10.0) * (s - 10.0)).collect();
            let run = |left, right| match_ends(&[(xy.clone(), z.clone())], &[(z[0] + left, z[20] + right)],
                                               &[holds.clone()], &[(0.0, 0.0)], &[(0.05, v)], &prm());
            let (dz, _, short) = run(0.133512, 0.0);
            assert!(short > 0.13);
            let final_z: Vec<_> = z.iter().zip(&dz[0]).map(|(h, d)| h + d).collect();
            for j in 1..20 {
                let g = |i| (final_z[i + 1] - final_z[i]) / (x[i + 1] - x[i]);
                let a = 2.0 * (g(j) - g(j - 1)) * v * v / (x[j + 1] - x[j - 1]);
                assert!(absf(a) <= prm().ride_a + 1e-8, "{a}");
            }
            if holds.is_empty() {
                let (dz, _, short) = run(0.3, 0.3);
                assert!(short < 1e-10 && dz[0].iter().all(|d| absf(*d - 0.3) < 1e-10));
            }
        }
    }

    #[test]
    fn both_ends_share_the_curvature_at_one_held_sample() {
        let part = ((0..=20).map(|i| [i as f64, 0.0]).collect(), vec![0.0; 21]);
        let (dz, _, _) = match_ends(&[part], &[(1.0, 1.0)], &[vec![10.0]],
                                    &[(0.0, 0.0)], &[(0.1, 25.0)], &prm());
        assert_eq!(dz[0][10], 0.0);
        assert!(dz[0][0] > 0.0 && dz[0][20] > 0.0);
        assert!(dz[0].windows(3).all(|p| absf(p[0] - 2.0*p[1] + p[2]) * 625.0 <= 1.962 + 1e-9));
    }

    #[test]
    fn a_joint_shares_one_change_but_a_stacked_deck_does_not() {
        let a = (vec![[0.0, 0.0], [50.0, 0.0]], vec![10.0; 2]);
        let b = (vec![[50.0, 0.0], [100.0, 0.0]], vec![10.0; 2]);
        let upper = (a.0.clone(), vec![20.0; 2]);
        let nan = f64::NAN;
        let (dz, _, _) = match_ends(&[a, b, upper], &[(11.0, nan), (nan, 10.0), (nan, nan)],
                                    &vec![vec![]; 3], &[(0.0, 0.0); 3], &[(0.10, 10.0); 3], &prm());
        assert_eq!(dz[0], [1.0, 0.5]);
        assert_eq!(dz[1], [0.5, 0.0]);
        assert_eq!(dz[2], [0.0, 0.0]);
    }

    #[test]
    fn an_approach_runs_to_its_first_junction() {
        // line 0 from the deck end (x = 0) east to node 7, where line 1 alone goes on (from its far end); line 1 meets
        // node 9 at x = 80, where line 2 crosses: a junction
        let l0 = RunLine { pts: vec![[0.0, 0.0], [30.0, 0.0]], nodes: vec![(0.0, 5), (30.0, 7)], stops: vec![] };
        let l1 = RunLine { pts: vec![[100.0, 0.0], [30.0, 0.0]], nodes: vec![(0.0, 11), (20.0, 9), (70.0, 7)], stops: vec![] };
        let l2 = RunLine { pts: vec![[80.0, -50.0], [80.0, 50.0]], nodes: vec![(50.0, 9)], stops: vec![] };
        let (run, pts) = approach_run(&[l0, l1, l2], 0, 1.0, true, 200.0);
        assert!((run - 79.0).abs() < 1e-9, "{}", run);
        assert!((pts[0][0] - 1.0).abs() < 1e-9 && (pts[pts.len() - 1][0] - 80.0).abs() < 1e-9, "{:?}", pts);
        assert!(pts.windows(2).all(|w| norm(sub(w[1], w[0])) <= 2.0 + 1e-9));
        // capped at max_m
        let l0 = RunLine { pts: vec![[0.0, 0.0], [300.0, 0.0]], nodes: vec![], stops: vec![] };
        let (run, pts) = approach_run(&[l0], 0, 0.0, true, 50.0);
        assert!((run - 50.0).abs() < 1e-9 && (pts[pts.len() - 1][0] - 50.0).abs() < 1e-9, "{} {:?}", run, pts.last());
        // a structure ahead ends it; walking back along a line too
        let l0 = RunLine { pts: vec![[0.0, 0.0], [300.0, 0.0]], nodes: vec![], stops: vec![40.0, 250.0] };
        assert!((approach_run(&[l0], 0, 0.0, true, 200.0).0 - 40.0).abs() < 1e-9);
        let l0 = RunLine { pts: vec![[0.0, 0.0], [300.0, 0.0]], nodes: vec![], stops: vec![40.0, 250.0] };
        assert!((approach_run(&[l0], 0, 300.0, false, 200.0).0 - 50.0).abs() < 1e-9);
        // a deck at the start of its line: the walk starts at that end, outward, onto the line going on there
        let l0 = RunLine { pts: vec![[0.0, 0.0], [30.0, 0.0]], nodes: vec![(0.0, 4), (30.0, 5)], stops: vec![30.0] };
        let l1 = RunLine { pts: vec![[-90.0, 0.0], [0.0, 0.0]], nodes: vec![(0.0, 6), (90.0, 4)], stops: vec![] };
        let (run, pts) = approach_run(&[l0, l1], 0, 0.0, false, 200.0);
        assert!((run - 90.0).abs() < 1e-9 && (pts[pts.len() - 1][0] + 90.0).abs() < 1e-9, "{} {:?}", run, pts.last());
        let l0 = RunLine { pts: vec![[0.0, 0.0], [30.0, 0.0]], nodes: vec![(30.0, 7)], stops: vec![] };
        let l1 = RunLine { pts: vec![[30.0, 0.0], [100.0, 0.0]], nodes: vec![(0.0, 7)], stops: vec![0.0, 60.0] };
        assert_eq!(approach_run(&[l0, l1], 0, 1.0, true, 200.0).0, 29.0);
    }
}
