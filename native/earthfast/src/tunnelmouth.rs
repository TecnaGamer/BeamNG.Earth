//! grading._Planner._mouth_ramps: a road cut into the hill before a tunnel's portal instead of climbing its side.
//!
//! The elevation has the hillside at a portal, or smears it over the last metres before it: the road planned on that
//! ground climbed 3 to 18 m at 10 to 60 % up to the mouth, and the tunnel came down again behind it (GitHub #1751; 89
//! of 259 portals at 76 places). No motorway does: where the ground climbs to the portal steeper than its class of
//! road ever would, the road takes the highest line under that ground that is no steeper than its class's grade.
//! Comparisons, IEEE products, sums and sqrt only, no hash order: the same on every machine.
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;
use crate::dm::Dm;

use crate::tunnelapproach::{arm_heights, Walked};

/// The rules of one portal: the grade its road keeps, the climb toward the portal that no such road has.
#[derive(Clone, Copy)]
pub struct Class {
    pub grade: f64,
    pub climb: f64,
}

/// The rules of all: a climb is read over `window` m or more, within `near` m of the portal; a cut under `least` at
/// the portal is none, one over `most` or longer than `near` m no hill's face (a ledge over a gorge); the line goes on `past` m from the cut's end, level there and curving up on a
/// radius of `radius` m to the class's grade.
pub struct Rules {
    pub window: f64,
    pub near: f64,
    pub least: f64,
    pub most: f64,
    pub past: f64,
    pub radius: f64,
}

/// m of cut at most before a tunnel in a short gap between two, and how level (m) the farther half of such a gap is.
const GAP_MOST_M: f64 = 6.0;
const GAP_LEVEL_M: f64 = 0.6;

/// The (window, most) of an approach shorter than two windows that lies level in its farther half: the open cut between
/// two lids (19 m at Baltimore's Harbor Tunnel, where a lid's edge at a slant was read at the portal and its floor stood
/// 3 m over the road). None: the rules as they are; ground that goes on falling there is a gorge's edge.
fn gap(d: &[f64], g: &[f64], r: &Rules) -> Option<(f64, f64)> {
    let long = *d.last()?;
    let far = d.iter().zip(g).filter(|(d, _)| **d >= 0.5 * long).map(|(_, g)| *g);
    let (lo, hi) = far.fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), v| (a.min(v), b.max(v)));
    (long < 2.0 * r.window && hi - lo <= GAP_LEVEL_M).then_some((0.4 * long, r.most.min(GAP_MOST_M)))
}

/// The road's line under the ground g at the arcs d (m from the portal outward, d[0] = 0) and how many of its
/// samples are the cut's (1: none, the ground comes to the portal as such a road may), or, where the cut is out of
/// the rules, Err: whether a climb is left as it is by it. The cut is the one the portal lies in: another hump
/// further out is that road's own. Past it the line holds down what is left of the hill in the road's own smoothed
/// profile, never under the ground's own line. own: the ground of the portal itself where g[0] is the hill behind it (the
/// portal may stand halfway up its wall): that hill shows a climb, but the road never starts over its own ground.
pub fn ramp(d: &[f64], g: &[f64], c: Class, r: &Rules, own: Option<f64>) -> Result<(Vec<f64>, usize), bool> {
    let n = d.len();
    if n < 3 || g.len() != n || g.iter().any(|v| !v.is_finite()) {
        return Err(false);
    }
    let (window, most) = gap(d, g, r).unwrap_or((r.window, r.most));
    let steep = (0..n).any(|i| (i + 1..n).any(|j| {
        let run = d[j] - d[i];
        d[j] <= r.near && run >= window && g[i] - g[j] >= c.climb * run
    }));
    let under: Vec<f64> = (0..n)
        .map(|i| (0..n).fold(f64::INFINITY, |m, j| m.min(g[j] + c.grade * (d[i] - d[j]).abs())))
        .collect();
    let cut = g[0] - under[0];
    let foot = if steep && cut >= r.least { (0..n).find(|&i| g[i] - under[i] <= 0.05).ok_or(true)? } else { 0 };
    // (an approach that ends at the foot of the hill runs onto a viaduct there: the ground under it is the gorge's)
    if d[n - 1] - d[foot] < window || foot > 0 && (cut > most || d[foot] > r.near) {
        return Err(foot > 0);
    }
    let mut line = under.clone();
    if foot == 0 {
        // (the hill behind it is no ground of the road's: a road that comes down to its portal shows no climb against it,
        // and kept the hill's height, 2 m or more over the road)
        line[0] = if own.is_some() { under[0] } else { g[0] };
    }
    if let Some(o) = own {
        line[0] = line[0].min(o);
    }
    let end = (foot..n).find(|&i| d[i] >= d[foot] + r.past).unwrap_or(n - 1);
    let bend = c.grade * r.radius;          // (m over which the curve comes to the grade)
    for i in foot + 1..=end {
        let x = d[i] - d[foot];
        let up = if x < bend { x * x / (2.0 * r.radius) } else { c.grade * (x - 0.5 * bend) };
        line[i] = under[i].max(line[foot] + up);
    }
    line.truncate(end + 1);
    Ok((line, foot + 1))
}

/// The line of ramp (its samples at the arcs d, its cut's number of samples) lowered to a portal at `low` and from there up
/// at `grade`, over the ground g (tunnelroom.rs). None: it lies there already, or does not come back within its length.
pub fn deeper(line: &[f64], cut: usize, d: &[f64], g: &[f64], low: f64, grade: f64) -> Option<(Vec<f64>, usize)> {
    let to: Vec<f64> = line.iter().zip(d).map(|(z, d)| z.min(low + grade * d)).collect();
    let e = line.len().checked_sub(1)?;
    if to[0] >= line[0] || to[e] < line[e].min(g[e]) - 0.05 {
        return None;
    }
    let m = (0..to.len()).rev().find(|&i| g[i] - to[i] > 0.05 && to[i] < line[i]).map_or(0, |i| i + 1);
    Some((to, m.max(cut)))
}

/// How many times its class's grade a fork's arm may climb at from its portal, to be up under a road that crosses it (arm)
const ARM_STEEPER: [f64; 4] = [1.0, 1.25, 1.5, 2.0];

/// The line of ramp for the other arm of a road that forks at a portal (its cut's number of samples): from the portal's
/// own height z0 on (arm_heights), as gently as no other road holds it up (`free`, by the line and the samples of the cut
/// it makes in the ground g). None: one does at any grade, as over a road that is not forked; the arm keeps its height.
pub fn arm<T>(line: &[f64], cut: usize, d: &[f64], g: &[f64], z0: f64, grade: f64, mut free: impl FnMut(&[f64], usize) -> Option<T>)
              -> Option<(Vec<f64>, T)> {
    ARM_STEEPER.iter().find_map(|k| {
        let to = arm_heights(d, line, z0, k * grade);
        let m = (0..to.len()).rev().find(|&i| g[i] - to[i] > 0.05).map_or(0, |i| i + 1).max(cut);
        free(&to, m).map(|t| (to, t))
    })
}

/// Per approach whether the road stands `least` m or more over its line at the portal p (z: the line there): the
/// plans' vertices within 1.5 m of it, the highest. True where no plan comes to it.
pub fn high(p: &[[f64; 2]], z: &[f64], q: &[[f64; 2]], h: &[f64], least: f64) -> Vec<bool> {
    p.iter().zip(z).map(|(p, z)| {
        let top = q.iter().zip(h).filter(|(q, _)| {
            let (x, y) = (q[0] - p[0], q[1] - p[1]);
            x * x + y * y < 2.25
        }).fold(f64::NEG_INFINITY, |m, (_, &h)| m.max(h));
        top == f64::NEG_INFINITY || top - z >= least
    }).collect()
}

/// The approaches (their lines from the portal outward) that go with a kept one: the open metres between two tunnels are
/// one road, lowered from both of its portals or left with a hump before the one whose own end the plan met. An approach
/// up to `short` m long whose line runs from about one portal to about the other's (`near` m), the other kept.
pub fn mates(l: &[&[[f64; 2]]], kept: &[bool], near: f64, short: f64) -> Vec<bool> {
    let d = |a: [f64; 2], b: [f64; 2]| (a[0] - b[0]).dhypot(a[1] - b[1]);
    let fits = |a: &[[f64; 2]]| a.len() >= 2 && a.windows(2).map(|w| d(w[0], w[1])).sum::<f64>() <= short;
    l.iter().zip(kept).map(|(a, &k)| k || fits(a) && l.iter().zip(kept).any(|(b, &kb)| {
        kb && fits(b) && d(a[0], b[b.len() - 1]) <= near && d(b[0], a[a.len() - 1]) <= near
    })).collect()
}

/// Does another road cross the approach p where it is cut by more than `deep`? It would be left hanging over the cut or
/// be cut through: a street over a road just before its tunnel is none of this. Lines along it (its own road, the other
/// carriageway) cross it at no angle; `own` (step of p, line): the line p itself was read from there, which its straight
/// step leaves at any angle where that line bends (on_walk).
pub fn crossed(p: &[[f64; 2]], cut: &[f64], lines: &[Vec<[f64; 2]>], deep: f64, own: impl Fn(usize, usize) -> bool) -> bool {
    p.windows(2).zip(cut.windows(2)).enumerate().filter(|(_, (_, c))| c[0].max(c[1]) > deep).any(|(i, (s, _))| {
        let r = [s[1][0] - s[0][0], s[1][1] - s[0][1]];
        let (x0, x1) = (s[0][0].min(s[1][0]), s[0][0].max(s[1][0]));
        let (y0, y1) = (s[0][1].min(s[1][1]), s[0][1].max(s[1][1]));
        lines.iter().enumerate().any(|(k, l)| l.windows(2).any(|q| {
            if q[0][0].max(q[1][0]) < x0 || q[0][0].min(q[1][0]) > x1 || q[0][1].max(q[1][1]) < y0 || q[0][1].min(q[1][1]) > y1 {
                return false;
            }
            let e = [q[1][0] - q[0][0], q[1][1] - q[0][1]];
            let den = r[0] * e[1] - r[1] * e[0];
            let size = ((r[0] * r[0] + r[1] * r[1]) * (e[0] * e[0] + e[1] * e[1])).sqrt();
            if den.abs() <= 0.4 * size || size <= 0.0 {
                return false;
            }
            let w = [q[0][0] - s[0][0], q[0][1] - s[0][1]];
            let (t, u) = ((w[0] * e[1] - w[1] * e[0]) / den, (w[0] * r[1] - w[1] * r[0]) / den);
            // (a side road that ends on it is a junction: it comes down with the road)
            let long = (e[0] * e[0] + e[1] * e[1]).sqrt();
            (0.0..=1.0).contains(&t) && u * long > 1.0 && (1.0 - u) * long > 1.0 && !own(i, k)
        }))
    })
}

/// Is `line` one that the approach itself (its samples d m from the portal) follows on its step i or the one before or
/// after it (walked: tunnelapproach's approach_walks)? By the line's index: another street at the same place is none. Nor
/// is a line it only comes to further out: a street over the cut that a loop joins past it crosses the cut like any other.
pub fn on_walk(d: &[f64], walked: &[Walked], i: usize, line: usize) -> bool {
    let (from, to) = (d[i.saturating_sub(1)], d[(i + 2).min(d.len() - 1)]);
    walked.iter().any(|&(k, a, b)| k == line && a <= to && b >= from)
}

/// m behind a portal where the roads beside its tunnel are looked for
const PAST_IN_M: f64 = 10.0;

/// The direction an approach q leaves its portal in.
fn way_out(q: &[[f64; 2]]) -> Option<[f64; 2]> {
    let (a, b) = (q.first()?, q.get(1)?);
    let o = [b[0] - a[0], b[1] - a[1]];
    let size = (o[0] * o[0] + o[1] * o[1]).sqrt();
    (size > 0.0).then(|| [o[0] / size, o[1] / size])
}

/// Where line l runs along the tunnel PAST_IN_M behind the portal p (o: its way out): the metres beside the way in and
/// the point, of its nearest pass. None: it does not, or crosses the tunnel there.
pub fn past_portal(p: [f64; 2], o: [f64; 2], l: &[[f64; 2]]) -> Option<(f64, [f64; 2])> {
    let at = |v: [f64; 2]| {
        let (x, y) = (v[0] - p[0], v[1] - p[1]);
        (-(x * o[0] + y * o[1]), x * o[1] - y * o[0])
    };
    let mut best: Option<(f64, [f64; 2])> = None;
    for w in l.windows(2) {
        let ((a, u), (b, v)) = (at(w[0]), at(w[1]));
        // (a street across the tunnel is none of it)
        let along = (b - a).abs() >= 0.866 * ((b - a) * (b - a) + (v - u) * (v - u)).sqrt();
        if (a - PAST_IN_M) * (b - PAST_IN_M) <= 0.0 && a != b && along {
            let t = (PAST_IN_M - a) / (b - a);
            let side = u + (v - u) * t;
            if best.map_or(true, |(s, _)| side.abs() < s.abs()) {
                best = Some((side, [w[0][0] + t * (w[1][0] - w[0][0]), w[0][1] + t * (w[1][1] - w[0][1])]));
            }
        }
    }
    best
}

/// Does line l keep `room` m from the cut q of an approach (from its portal outward)? A slip road that climbs to the street
/// beside the mouth has its own wall there, and a street behind the portal lies on the roof (Brisbane's Inner City Bypass).
pub fn clear(q: &[[f64; 2]], l: &[[f64; 2]], room: f64) -> bool {
    q.iter().all(|p| l.windows(2).all(|w| {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let t = (((p[0] - w[0][0]) * d[0] + (p[1] - w[0][1]) * d[1]) / (d[0] * d[0] + d[1] * d[1]).max(1e-12)).clamp(0.0, 1.0);
        let (x, y) = (w[0][0] + t * d[0] - p[0], w[0][1] + t * d[1] - p[1]);
        x * x + y * y >= room * room
    }))
}

/// Line l from its point p on, away from the portal behind the way out o: p and the points every 5 m over `m` m of it.
fn further_in(p: [f64; 2], o: [f64; 2], l: &[[f64; 2]], m: f64) -> Vec<[f64; 2]> {
    let on = |w: &[[f64; 2]]| {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let t = (((p[0] - w[0][0]) * d[0] + (p[1] - w[0][1]) * d[1]) / (d[0] * d[0] + d[1] * d[1]).max(1e-12)).clamp(0.0, 1.0);
        let (x, y) = (w[0][0] + t * d[0] - p[0], w[0][1] + t * d[1] - p[1]);
        (x * x + y * y < 1e-6).then_some(d)
    };
    let mut out = vec![p];
    let Some((k, d)) = l.windows(2).enumerate().find_map(|(k, w)| on(w).map(|d| (k, d))) else { return out };
    let ahead: Vec<[f64; 2]> = if d[0] * o[0] + d[1] * o[1] < 0.0 {
        l[k + 1..].to_vec()
    } else {
        l[..=k].iter().rev().copied().collect()
    };
    let (mut at, mut left, mut next) = (p, 5.0, m);
    for q in ahead {
        loop {
            let v = [q[0] - at[0], q[1] - at[1]];
            let len = (v[0] * v[0] + v[1] * v[1]).sqrt();
            if len < left {
                left -= len;
                at = q;
                break;
            }
            at = [at[0] + v[0] * left / len, at[1] + v[1] * left / len];
            out.push(at);
            (left, next) = (5.0, next - 5.0);
            if next <= 0.0 {
                return out;
            }
        }
    }
    out.push(at);
    out
}

/// Line l without its end past its own road's portals [x, y, the way out]: a tunnel carried out past its mapped end has
/// the last metres of its own road drawn in it, which held the road up as one that goes on over the tunnel (Perth's
/// Graham Farmer Freeway). A longer end than OWN_END_M is another road's.
pub fn own_end(l: &[[f64; 2]], portals: &[[f64; 4]]) -> Vec<[f64; 2]> {
    const OWN_END_M: f64 = 40.0;
    const ON_M: f64 = 1.5;
    let mut l = l.to_vec();
    for p in portals {
        for flip in [false, true] {
            if flip {
                l.reverse();
            }
            // (from the line's end on: the first pass over the portal, going out)
            let (mut run, mut cut) = (0.0, None);
            for (k, w) in l.windows(2).enumerate() {
                let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
                let len = (d[0] * d[0] + d[1] * d[1]).sqrt();
                let t = (((p[0] - w[0][0]) * d[0] + (p[1] - w[0][1]) * d[1]) / (len * len).max(1e-12)).clamp(0.0, 1.0);
                let c = [w[0][0] + t * d[0], w[0][1] + t * d[1]];
                let (x, y) = (c[0] - p[0], c[1] - p[1]);
                if x * x + y * y <= ON_M * ON_M && d[0] * p[2] + d[1] * p[3] > 0.0 {
                    if run + t * len > 0.0 && run + t * len <= OWN_END_M {
                        cut = Some((k, c));
                    }
                    break;
                }
                run += len;
                if run > OWN_END_M {
                    break;
                }
            }
            if let Some((k, c)) = cut {
                l.drain(..=k);
                l.insert(0, c);
            }
            if flip {
                l.reverse();
            }
        }
    }
    l
}

/// Does a road that lies on the approach q (from the portal outward) go on over the tunnel or beside it, on the ground:
/// a fork at the mouth or before it, a carriageway drawn next to a lid? It is lowered with the approach and cannot be
/// past the portal: it stepped 5.4 m there (Vienna's A23). On it: within `on` m of a sample, running along it; past the
/// portal: still within `wide` m of the way in PAST_IN_M behind it (its own road's last metres are none). One within
/// `beside` m there lies in the mouth's own width, on the approach or not (0: such a road is no matter, the ground
/// already drops to the mouth over a wall). `low`: is that line's ground past the portal as low as the road that is cut?
/// Such a road lies in the cut beside the tunnel and holds nothing up; nor does one with room beside the cut (clear).
pub fn goes_on(q: &[[f64; 2]], lines: &[Vec<[f64; 2]>], on: f64, wide: f64, beside: f64, mut low: impl FnMut(usize) -> bool) -> bool {
    let Some(o) = way_out(q) else { return false };
    lines.iter().enumerate().any(|(n, l)| {
        let past = past_portal(q[0], o, l).map_or(f64::INFINITY, |(u, _)| u.abs());
        if past >= wide.max(beside) || low(n) {
            return false;
        }
        past < beside || past < wide && q.windows(2).any(|w| {
            let e = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
            l.windows(2).any(|s| {
                let f = [s[1][0] - s[0][0], s[1][1] - s[0][1]];
                let (l2, m) = (f[0] * f[0] + f[1] * f[1], ((e[0] * e[0] + e[1] * e[1]) * (f[0] * f[0] + f[1] * f[1])).sqrt());
                if l2 <= 0.0 || (e[0] * f[0] + e[1] * f[1]).abs() < 0.866 * m {
                    return false;
                }
                w.iter().any(|p| {
                    let t = (((p[0] - s[0][0]) * f[0] + (p[1] - s[0][1]) * f[1]) / l2).clamp(0.0, 1.0);
                    let (x, y) = (s[0][0] + t * f[0] - p[0], s[0][1] + t * f[1] - p[1]);
                    x * x + y * y <= on * on
                })
            })
        })
    })
}

/// The `beside` of goes_on for a cut of m samples (ramp's): 0 where it takes down the portal's own alone. The ground a step
/// before the mouth is the road's own there and the sample the lid's edge: a street over the lid is no matter, as over an
/// underwater mouth. One at a slant held two of the four mouths between the Harbor Tunnel's lids at that edge, and the
/// road climbed 3 m in 12 m from the level of the other two (Baltimore's I-895).
pub fn in_width(m: usize, beside: f64) -> f64 {
    if m == 2 { 0.0 } else { beside }
}

/// The approaches within `wide` m of a held one keep their height with it, and those beside these: the carriageways of
/// one road before its portals are one surface, and one cut alone took the other's edge down with it. Not where the held
/// one's ground (grounds, per sample) lies no more than LEVEL_M over the cut: both are down there already (its portal's
/// own sample may be the lid's edge: the next one's counts there). A street beside one tube of the Harbor Tunnel held
/// the other's portal 3 m over its road.
pub fn hold_beside(ways: &[&[[f64; 2]]], grounds: &[&[f64]], kept: &mut [Option<Vec<f64>>], mut held: Vec<usize>, wide: f64) {
    const LEVEL_M: f64 = 1.0;
    let top = |h: usize, j: usize| if j == 0 && grounds[h].len() > 1 { grounds[h][0].min(grounds[h][1]) } else { grounds[h][j] };
    while let Some(h) = held.pop() {
        for n in 0..kept.len() {
            let Some(line) = &kept[n] else { continue };
            let near = ways[n].iter().zip(line).any(|(a, z)| ways[h].iter().enumerate().any(|(j, b)| {
                let (x, y) = (a[0] - b[0], a[1] - b[1]);
                x * x + y * y < wide * wide && top(h, j) > z + LEVEL_M
            }));
            if near {
                kept[n] = None;
                held.push(n);
            }
        }
    }
}

/// Would the cuts tilt a tunnel of `long` m between two portals, at `to` with them and `from` without, steeper than
/// `most` and than it was? A town's underpass 24 m long climbed 16 % with one end 3.8 m lower.
pub fn tilts(from: [f64; 2], to: [f64; 2], long: f64, most: f64) -> bool {
    let (was, now) = ((from[1] - from[0]).abs(), (to[1] - to[0]).abs());
    now > was && now > most * long
}

/// A plan (its points p, its heights z) lowered to `to`, never raised; what it is lowered by meaned over `half` m either
/// side along it (a triangle, no wider than the way to the plan's nearer end, whose height is `to`'s): no crest where
/// the line meets the road's own height. The plan's own bits where nothing near is lowered.
pub fn lowered(p: &[[f64; 2]], z: &[f64], to: &[f64], half: f64) -> Vec<f64> {
    let n = z.len();
    let by: Vec<f64> = z.iter().zip(to).map(|(a, b)| (b - a).min(0.0)).collect();
    if by.iter().all(|&v| v == 0.0) {
        return z.to_vec();
    }
    let mut s = vec![0.0; n];
    for i in 1..n {
        let (x, y) = (p[i][0] - p[i - 1][0], p[i][1] - p[i - 1][1]);
        s[i] = s[i - 1] + (x * x + y * y).sqrt();
    }
    (0..n).map(|i| {
        let h = half.min(s[i] - s[0]).min(s[n - 1] - s[i]);
        if h <= 0.0 {
            return if by[i] < 0.0 { z[i] + by[i] } else { z[i] };
        }
        let (mut sum, mut all) = (0.0, 0.0);
        let mut k = i;
        while k > 0 && s[i] - s[k - 1] < h {
            k -= 1;
        }
        while k < n && s[k] - s[i] < h {
            let own = 0.5 * (s[(k + 1).min(n - 1)] - s[k.saturating_sub(1)]);
            let w = (1.0 - (s[k] - s[i]).abs() / h) * own;
            sum += w * by[k];
            all += w;
            k += 1;
        }
        if sum < 0.0 && all > 0.0 { z[i] + sum / all } else { z[i] }
    }).collect()
}

/// Per approach its ramp: xy flat, d and g per sample of all approaches (each from its portal outward, the portal
/// first), starts n + 1 offsets, classes flat (grade, climb, beside) per approach, other per approach the one at its tunnel's
/// other portal (-1: none known) and long that tunnel's length, the ground roads' lines (lxy, lstarts), rules
/// [window, near, least, most, past, radius, deep, on, wide], own per approach the portal's own ground where its g is the
/// hill behind it (NaN: it is its own), sides rows [approach, line, a height of that line's ground
/// past the portal, the metres between the two roads' middles from which they have room beside each other]
/// (tunnel_mouth_sides; the lowest counts), deep per approach the height its portal needs for the streets over its tunnel
/// (tunnel_portal_room; NaN: none), fork per approach the height of the portal it forks off at (arm; NaN: it is no fork's
/// other arm), walked rows [approach, line, from this many m from its portal, to this many] of the lines an approach was
/// read from (tunnel_approach_walks), which do not cross it there (on_walk). Also per approach whether such a road keeps its own height beside the cut. (the lines' heights one after
/// another, their n + 1 offsets).
#[pyfunction]
#[pyo3(signature = (xy, d, g, starts, classes, other, long, lxy, lstarts, rules, own=None, sides=None, deep=None, fork=None, walked=None))]
#[allow(clippy::too_many_arguments)]
#[allow(clippy::type_complexity)]
pub fn tunnel_mouth_ramps<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, d: PyReadonlyArray1<'py, f64>,
                               g: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                               classes: PyReadonlyArray1<'py, f64>, other: PyReadonlyArray1<'py, i64>,
                               long: PyReadonlyArray1<'py, f64>, lxy: PyReadonlyArray1<'py, f64>,
                               lstarts: PyReadonlyArray1<'py, i64>, rules: [f64; 9],
                               own: Option<PyReadonlyArray1<'py, f64>>, sides: Option<PyReadonlyArray2<'py, f64>>,
                               deep: Option<PyReadonlyArray1<'py, f64>>, fork: Option<PyReadonlyArray1<'py, f64>>,
                               walked: Option<PyReadonlyArray2<'py, f64>>)
                               -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<bool>>)> {
    let bad = |m: &str| pyo3::exceptions::PyValueError::new_err(format!("tunnel_mouth_ramps: {m}"));
    let pairs = |a: PyReadonlyArray1<'py, f64>| -> Vec<[f64; 2]> {
        a.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect()
    };
    let offs = |a: PyReadonlyArray1<'py, i64>, n: usize| -> Option<Vec<usize>> {
        let v: Vec<usize> = a.as_array().iter().map(|&v| usize::try_from(v).ok()).collect::<Option<_>>()?;
        (v.first() == Some(&0) && v.last() == Some(&n) && v.windows(2).all(|w| w[0] <= w[1])).then_some(v)
    };
    let (xy, lxy) = (pairs(xy), pairs(lxy));
    let cls: Vec<[f64; 3]> = classes.as_array().to_vec().chunks_exact(3).map(|c| [c[0], c[1], c[2]]).collect();
    let (d, g) = (d.as_array().to_vec(), g.as_array().to_vec());
    let st = offs(starts, xy.len()).ok_or_else(|| bad("the approaches' offsets do not fit"))?;
    let ls = offs(lstarts, lxy.len()).ok_or_else(|| bad("the lines' offsets do not fit"))?;
    let (other, long) = (other.as_array().to_vec(), long.as_array().to_vec());
    let own: Vec<Option<f64>> = own.map_or_else(|| vec![None; cls.len()],
                                                |a| a.as_array().iter().map(|&v| v.is_finite().then_some(v)).collect());
    let deep: Vec<Option<f64>> = deep.map_or_else(|| vec![None; cls.len()],
                                                  |a| a.as_array().iter().map(|&v| v.is_finite().then_some(v)).collect());
    let fork: Vec<Option<f64>> = fork.map_or_else(|| vec![None; cls.len()],
                                                  |a| a.as_array().iter().map(|&v| v.is_finite().then_some(v)).collect());
    if deep.len() != cls.len() || fork.len() != cls.len() || d.len() != xy.len() || g.len() != xy.len() || cls.len() + 1 != st.len() || other.len() != cls.len()
        || long.len() != cls.len() || own.len() != cls.len() || other.iter().any(|&o| o >= cls.len() as i64) || st.windows(2).any(|w| w[0] == w[1]) {
        return Err(bad("the approaches' arrays do not fit"));
    }
    let lines: Vec<Vec<[f64; 2]>> = ls.windows(2).map(|w| lxy[w[0]..w[1]].to_vec()).collect();
    let r = Rules { window: rules[0], near: rules[1], least: rules[2], most: rules[3], past: rules[4], radius: rules[5] };
    let ways: Vec<&[[f64; 2]]> = st.windows(2).map(|w| &xy[w[0]..w[1]]).collect();
    let sides: std::collections::BTreeMap<(usize, usize), (f64, f64)> = sides.map_or_else(Default::default, |a| {
        let mut low = std::collections::BTreeMap::new();
        for r in a.as_array().outer_iter().filter(|r| r.len() == 4) {
            let v = low.entry((r[0] as usize, r[1] as usize)).or_insert((f64::INFINITY, r[3]));
            v.0 = r[2].min(v.0);
        }
        low
    });
    let mut on: Vec<Vec<Walked>> = vec![Vec::new(); ways.len()];
    for r in walked.iter().flat_map(|a| a.as_array().outer_iter().map(|r| r.to_vec()).collect::<Vec<_>>()) {
        if r.len() != 4 || !(r[0] >= 0.0 && r[0] < on.len() as f64 && r[1] >= 0.0 && r[1] < lines.len() as f64) {
            return Err(bad("the followed lines' rows do not fit"));
        }
        on[r[0] as usize].push((r[1] as usize, r[2], r[3]));
    }
    let mut kept: Vec<Option<Vec<f64>>> = Vec::with_capacity(ways.len());
    let mut apart = vec![false; ways.len()];
    // (of an approach made deeper: its line without that and its `apart`; Some(None): a road holds that line up)
    let mut plain: Vec<Option<Option<(Vec<f64>, bool)>>> = vec![None; ways.len()];
    let mut held = Vec::new();              // (the approaches that keep their height though the ground climbs)
    for (n, (w, c)) in st.windows(2).zip(&cls).enumerate() {
        let (q, h) = (ways[n], &g[w[0]..w[1]]);
        // (None: a road holds the line up; else whether one keeps its own height beside its cut)
        let free = |line: &[f64], m: usize| {
            let mut kept = false;
            let cut: Vec<f64> = line[..m].iter().zip(h).map(|(a, b)| b - a).collect();
            let held = crossed(&q[..m], &cut, &lines, rules[6], |i, l| on_walk(&d[w[0]..w[1]], &on[n], i, l)) || goes_on(&q[..line.len()], &lines, rules[7], rules[8], in_width(m, c[2]),
                |l| sides.get(&(n, l)).is_some_and(|&(v, room)| {
                    // (nearer the road that is cut than the ground it is cut out of)
                    let low = m > 1 && v - line[0] < 0.5 * (h[0] - line[0]);
                    let beside = !low && m > 1 && clear(&q[..m], &lines[l], room);
                    kept |= beside;
                    low || beside
                }));
            (!held).then_some(kept)
        };
        let arcs = &d[w[0]..w[1]];
        kept.push(match ramp(arcs, h, Class { grade: c[0], climb: c[1] }, &r, own[n]) {
            Err(climbs) => {
                if climbs {
                    held.push(n);
                }
                None
            }
            Ok((line, m)) if fork[n].is_some() => {
                let to = fork[n].and_then(|z0| arm(&line, m, arcs, h, z0, c[0], &free));
                to.map(|(line, beside)| {
                    apart[n] = beside;
                    line
                })
            }
            Ok((line, m)) => {
                // (the deeper one first; where a road holds it up, the line as it was)
                let flat = free(&line, m).map(|beside| (line.clone(), beside));
                let low = deep[n].and_then(|v| deeper(&line, m, arcs, h, v, c[0]))
                    .and_then(|(to, m)| free(&to, m).map(|beside| (to, beside)));
                if low.is_some() {
                    plain[n] = Some(flat.clone());
                }
                if let Some((line, beside)) = low.or(flat) {
                    apart[n] = beside;
                    Some(line)
                } else {
                    if m > 1 {
                        held.push(n);
                    }
                    None
                }
            }
        });
    }
    for n in 0..kept.len() {
        let Ok(m) = usize::try_from(other[n]) else { continue };
        let at = |i: usize| own[i].unwrap_or(g[st[i]]);
        let (from, z) = ([at(n), at(m)], |i: usize| kept[i].as_ref().map_or(at(i), |l| l[0]));
        if (plain[n].is_some() || plain[m].is_some()) && tilts(from, [z(n), z(m)], long[n], cls[n][1]) {
            for k in [n, m] {
                if let Some(flat) = plain[k].take() {
                    if flat.is_none() {
                        held.push(k);
                    }
                    apart[k] = flat.as_ref().is_some_and(|f| f.1);
                    kept[k] = flat.map(|f| f.0);
                }
            }
        }
        let z = |i: usize| kept[i].as_ref().map_or(at(i), |l| l[0]);
        if tilts(from, [z(n), z(m)], long[n], cls[n][1]) {
            (kept[n], kept[m]) = (None, None);
            held.extend([n, m]);
        }
    }
    let grounds: Vec<&[f64]> = st.windows(2).map(|w| &g[w[0]..w[1]]).collect();
    hold_beside(&ways, &grounds, &mut kept, held, rules[8]);
    let (mut z, mut to) = (Vec::new(), vec![0i64]);
    for line in kept {
        z.extend(line.into_iter().flatten());
        to.push(z.len() as i64);
    }
    Ok((z.into_pyarray(py), to.into_pyarray(py), apart.into_pyarray(py)))
}

/// The ground roads' lines (lxy flat, lstarts; lroad: each one's road) without their ends past their own roads' portals
/// (portals flat [x, y, the way out], proad: each one's road): own_end. (lxy flat, lstarts).
#[pyfunction]
pub fn tunnel_own_ends<'py>(py: Python<'py>, lxy: PyReadonlyArray1<'py, f64>, lstarts: PyReadonlyArray1<'py, i64>,
                            lroad: PyReadonlyArray1<'py, i64>, portals: PyReadonlyArray1<'py, f64>,
                            proad: PyReadonlyArray1<'py, i64>)
                            -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>)> {
    let xy: Vec<[f64; 2]> = lxy.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect();
    let ports: Vec<[f64; 4]> = portals.as_array().to_vec().chunks_exact(4).map(|c| [c[0], c[1], c[2], c[3]]).collect();
    let (st, lr, pr) = (lstarts.as_array().to_vec(), lroad.as_array().to_vec(), proad.as_array().to_vec());
    if st.len() != lr.len() + 1 || pr.len() != ports.len() || st[0] != 0 || st[st.len() - 1] != xy.len() as i64
        || st.windows(2).any(|w| w[0] > w[1]) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_own_ends: the lines' arrays do not fit"));
    }
    let (mut out, mut to) = (Vec::with_capacity(2 * xy.len()), vec![0i64]);
    for (w, road) in st.windows(2).zip(&lr) {
        let own: Vec<[f64; 4]> = ports.iter().zip(&pr).filter(|(_, r)| *r == road).map(|(p, _)| *p).collect();
        out.extend(own_end(&xy[w[0] as usize..w[1] as usize], &own).into_iter().flatten());
        to.push(out.len() as i64 / 2);
    }
    Ok((out.into_pyarray(py), to.into_pyarray(py)))
}

/// Rows [approach, line, x, y] of the lines (lxy flat, lstarts) that run within `wide` m of an approach's way in past its
/// portal (xy flat, starts: the approaches): where they do (past_portal), and on from there over `m` m (further_in).
#[pyfunction]
pub fn tunnel_mouth_sides<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                               lxy: PyReadonlyArray1<'py, f64>, lstarts: PyReadonlyArray1<'py, i64>, wide: f64, m: f64)
                               -> PyResult<Bound<'py, PyArray2<f64>>> {
    let pairs = |a: PyReadonlyArray1<'py, f64>| -> Vec<[f64; 2]> {
        a.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect()
    };
    let (xy, lxy, st, ls) = (pairs(xy), pairs(lxy), starts.as_array().to_vec(), lstarts.as_array().to_vec());
    let fits = |s: &[i64], n: usize| s.first() == Some(&0) && s.last() == Some(&(n as i64)) && s.windows(2).all(|w| w[0] <= w[1]);
    if !fits(&st, xy.len()) || !fits(&ls, lxy.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_mouth_sides: the offsets do not fit"));
    }
    let mut out: Vec<f64> = Vec::new();
    for (n, w) in st.windows(2).enumerate() {
        let q = &xy[w[0] as usize..w[1] as usize];
        let Some(o) = way_out(q) else { continue };
        for (k, l) in ls.windows(2).enumerate() {
            let line = &lxy[l[0] as usize..l[1] as usize];
            let Some((side, p)) = past_portal(q[0], o, line) else { continue };
            if side.abs() < wide {
                out.extend(further_in(p, o, line, m).into_iter().flat_map(|p| [n as f64, k as f64, p[0], p[1]]));
            }
        }
    }
    let rows = out.len() / 4;
    Ok(numpy::ndarray::Array2::from_shape_vec((rows, 4), out).expect("rows of 4").into_pyarray(py))
}

/// The plans (xy flat, z, starts n + 1 offsets) lowered to `to` (lowered).
#[pyfunction]
pub fn tunnel_mouth_lower<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                               to: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>, half: f64)
                               -> PyResult<Bound<'py, PyArray1<f64>>> {
    let p: Vec<[f64; 2]> = xy.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect();
    let (z, to, st) = (z.as_array().to_vec(), to.as_array().to_vec(), starts.as_array().to_vec());
    if p.len() != z.len() || to.len() != z.len() || st.first() != Some(&0) || st.last() != Some(&(z.len() as i64))
        || st.windows(2).any(|w| w[0] > w[1]) {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_mouth_lower: the plans' arrays do not fit"));
    }
    let mut out = Vec::with_capacity(z.len());
    for w in st.windows(2) {
        let (a, b) = (w[0] as usize, w[1] as usize);
        out.extend(lowered(&p[a..b], &z[a..b], &to[a..b], half));
    }
    Ok(out.into_pyarray(py))
}

/// high: the portals (xy flat, z) against the plans' vertices (qxy flat, qz). 1 / 0 per portal.
#[pyfunction]
pub fn tunnel_mouth_high<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                              qxy: PyReadonlyArray1<'py, f64>, qz: PyReadonlyArray1<'py, f64>, least: f64)
                              -> PyResult<Bound<'py, PyArray1<i64>>> {
    let pairs = |a: PyReadonlyArray1<'py, f64>| -> Vec<[f64; 2]> {
        a.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect()
    };
    let (p, q, z, h) = (pairs(xy), pairs(qxy), z.as_array().to_vec(), qz.as_array().to_vec());
    if p.len() != z.len() || q.len() != h.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_mouth_high: the arrays do not fit"));
    }
    Ok(high(&p, &z, &q, &h, least).into_iter().map(i64::from).collect::<Vec<_>>().into_pyarray(py))
}

/// mates: the approaches' lines (xy flat, starts m + 1 offsets) and which are kept (0 / 1). 1 / 0 per approach.
#[pyfunction]
pub fn tunnel_mouth_mates<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                               kept: PyReadonlyArray1<'py, i64>, near: f64, short: f64)
                               -> PyResult<Bound<'py, PyArray1<i64>>> {
    let p: Vec<[f64; 2]> = xy.as_array().to_vec().chunks_exact(2).map(|c| [c[0], c[1]]).collect();
    let (st, k) = (starts.as_array().to_vec(), kept.as_array().to_vec());
    if st.len() != k.len() + 1 || st[0] != 0 || st.windows(2).any(|w| w[1] < w[0]) || st[k.len()] as usize != p.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_mouth_mates: the arrays do not fit"));
    }
    let l: Vec<&[[f64; 2]]> = st.windows(2).map(|w| &p[w[0] as usize..w[1] as usize]).collect();
    let k: Vec<bool> = k.iter().map(|&v| v != 0).collect();
    Ok(mates(&l, &k, near, short).into_iter().map(i64::from).collect::<Vec<_>>().into_pyarray(py))
}

/// m over a tunnel's floor that its lanes need clear, and that the ground in front may stand over it.
const LANE_CLEAR_M: f64 = 4.0;
const LANE_LEVEL_M: f64 = 1.0;

/// Does the terrain square with corners q (x, y) and heights h stand up across the lanes (half m either side of the
/// floor line (x, y, z) per point), from under LANE_CLEAR_M over the floor to over LANE_LEVEL_M?
pub fn across(line: &[[f64; 3]], half: f64, q: &[[f64; 2]; 4], h: &[f64; 4]) -> bool {
    let c = [(q[0][0] + q[3][0]) / 2.0, (q[0][1] + q[3][1]) / 2.0];
    let mut best = (f64::INFINITY, 0.0);
    for (k, w) in line.windows(2).enumerate() {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let t0 = ((c[0] - w[0][0]) * d[0] + (c[1] - w[0][1]) * d[1]) / (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        if (k == 0 && t0 < 0.0) || (k + 2 == line.len() && t0 > 1.0) {
            continue;       // (past the portal: the road in front)
        }
        let t = t0.clamp(0.0, 1.0);
        let off = [c[0] - w[0][0] - t * d[0], c[1] - w[0][1] - t * d[1]];
        let far = off[0] * off[0] + off[1] * off[1];
        if far < best.0 {
            best = (far, w[0][2] + t * (w[1][2] - w[0][2]));
        }
    }
    let (lo, hi) = h.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), &v| (a.min(v), b.max(v)));
    best.0 <= half * half && lo < best.1 + LANE_CLEAR_M && hi > best.1 + LANE_LEVEL_M
}

/// roads.spare_carriageways: which terrain squares (iy, ix) of the heights u (sample (0, 0) at (x0, y0)) stand up across
/// the lanes of a tunnel (line (k, 3), half its road's width): a hole there is never filled for a road over the tunnel.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_squares_across<'py>(py: Python<'py>, squares: PyReadonlyArray2<'py, i64>, u: PyReadonlyArray2<'py, f64>, x0: f64,
                                  y0: f64, square: f64, line: PyReadonlyArray2<'py, f64>, half: f64)
                                  -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (sq, u, l) = (squares.as_array(), u.as_array(), line.as_array());
    if sq.ncols() != 2 || l.ncols() != 3 || l.nrows() < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_squares_across: squares (k, 2), line (n, 3)"));
    }
    let line: Vec<[f64; 3]> = l.outer_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let got: Vec<bool> = sq.outer_iter().map(|r| {
        let (iy, ix) = (r[0], r[1]);
        if iy < 0 || ix < 0 || iy as usize + 1 >= u.nrows() || ix as usize + 1 >= u.ncols() {
            return false;
        }
        let at = [(0, 0), (0, 1), (1, 0), (1, 1)].map(|(dy, dx)| (iy + dy, ix + dx));
        across(&line, half, &at.map(|(y, x)| [x0 + x as f64 * square, y0 + y as f64 * square]),
               &at.map(|(y, x)| u[[y as usize, x as usize]]))
    }).collect();
    Ok(got.into_pyarray(py))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tunnelapproach::approach_walks;

    const R: Rules = Rules { window: 20.0, near: 60.0, least: 1.0, most: 20.0, past: 90.0, radius: 600.0 };
    const MOTORWAY: Class = Class { grade: 0.06, climb: 0.09 };

    /// A harbour motorway: 20 m of open road between two roofs, lowered from the first portal alone.
    #[test]
    fn the_road_between_two_portals_is_lowered_from_both() {
        let one = [[0.0, 0.0], [5.0, 0.0], [10.0, 0.0], [15.0, 0.0]];
        let back = [[19.0, 0.5], [14.0, 0.5], [9.0, 0.5], [4.0, 0.5]];
        let away = [[19.0, 0.5], [24.0, 0.5], [29.0, 0.5], [34.0, 0.5]];      // (the other way out: another road)
        let far = [[40.0, 0.0], [35.0, 0.0], [30.0, 0.0], [25.0, 0.0]];
        let m = |l: &[&[[f64; 2]]], k: &[bool]| mates(l, k, 6.0, 40.0);
        assert_eq!(m(&[&one, &back, &away, &far], &[true, false, false, false]), [true, true, false, false]);
        assert_eq!(m(&[&one, &back], &[false, false]), [false, false]);
        assert_eq!(mates(&[&one, &back], &[true, false], 6.0, 10.0), [true, false]);        // (a long way between them)
    }

    fn at(f: impl Fn(f64) -> f64) -> (Vec<f64>, Vec<f64>) {
        let d: Vec<f64> = (0..=30).map(|i| 5.0 * i as f64).collect();
        let g = d.iter().map(|&x| f(x)).collect();
        (d, g)
    }

    #[test]
    fn a_portal_made_deeper_climbs_back_at_the_class_s_grade() {
        // (level ground at 10 m, 100 m of it: 1.2 m deeper at 6 % is back up after 20 m)
        let d: Vec<f64> = (0..21).map(|k| 5.0 * k as f64).collect();
        let g = vec![10.0; 21];
        let (z, m) = super::deeper(&g, 1, &d, &g, 8.8, 0.06).unwrap();
        assert_eq!(m, 4);
        for (z, d) in z.iter().zip(&d) {
            assert!((z - (8.8 + 0.06 * d).min(10.0)).abs() < 1e-9);
        }
        assert!(super::deeper(&g, 1, &d, &g, 10.5, 0.06).is_none());           // (it lies there already)
        assert!(super::deeper(&g[..3], 1, &d[..3], &g[..3], 8.8, 0.06).is_none());     // (too short to come back)
    }

    #[test]
    fn a_motorway_falling_to_its_portal_starts_at_its_own_ground() {
        // (5 % down to a portal at 0 m, the ground 5 m inside at `hill`: from 2.05 to 2.75 m the portal stood on it)
        let d: Vec<f64> = (0..13).map(|i| 5.0 * i as f64).collect();
        for hill in [2.05, 2.5, 2.75, 3.0] {
            let mut g: Vec<f64> = d.iter().map(|v| 0.05 * v).collect();
            g[0] = hill;
            let was = ramp(&d, &g, MOTORWAY, &R, None).unwrap().0[0];
            assert!((was - if hill < 3.0 { hill } else { 0.55 }).abs() < 1e-9, "{hill} {was}");
            assert_eq!(ramp(&d, &g, MOTORWAY, &R, Some(0.0)).unwrap().0[0], 0.0, "{hill}");
        }
    }

    #[test]
    fn a_portal_with_the_hill_behind_it_keeps_its_road() {
        // (a road that comes down to its tunnel at 4 %, the hill 2.5 m up behind the portal: no climb is seen against it)
        let d: Vec<f64> = (0..13).map(|i| 5.0 * i as f64).collect();
        let mut g: Vec<f64> = d.iter().map(|v| 3.0 + 0.04 * v).collect();
        g[0] = 5.5;
        assert_eq!(ramp(&d, &g, MOTORWAY, &R, None).unwrap().0[0], 5.5);
        let (z, m) = ramp(&d, &g, MOTORWAY, &R, Some(3.0)).unwrap();
        assert!(m == 1 && z[0] == 3.0 && z.iter().zip(&d).all(|(z, d)| (z - 3.0 - 0.04 * d).abs() < 0.6), "{z:?}");
        // (its point halfway up the wall: the road's height, not the wall's)
        assert!((ramp(&d, &g, MOTORWAY, &R, Some(4.5)).unwrap().0[0] - 3.5).abs() < 1e-9);
        // (a level road and a high wall, a climb: the same)
        let mut h = vec![3.0; 13];
        h[0] = 11.0;
        let (z, m) = ramp(&d, &h, MOTORWAY, &R, Some(3.0)).unwrap();
        assert!(m > 1 && z[0] == 3.0, "{z:?}");
    }

    #[test]
    fn a_hillside_before_the_mouth_is_cut() {
        // (level at 100 m, then 8 m up over the last 30 m)
        let (d, g) = at(|x| 100.0 + if x < 30.0 { 8.0 * (1.0 - x / 30.0) } else { 0.0 });
        let (z, m) = ramp(&d, &g, MOTORWAY, &R, None).unwrap();
        assert!((z[0] - 101.8).abs() < 1e-9 && m == 7);
        assert!(z[..m].iter().zip(&g).all(|(a, b)| a <= b));
        assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() <= 0.06 * 5.0 + 1e-9));
        assert!((z[m] - 100.0).abs() < 0.03 && d[z.len() - 1] == 120.0);
        // (another hump 80 m out is none of the cut's)
        let (d, h) = at(|x| 100.0 + if x < 30.0 { 8.0 * (1.0 - x / 30.0) } else { 0.0 } + if x == 80.0 { 5.0 } else { 0.0 });
        assert_eq!(ramp(&d, &h, MOTORWAY, &R, None).unwrap(), (z, m));
    }

    #[test]
    fn a_climb_the_road_may_have_is_its_line() {
        for climb in [-0.08, 0.05] {                    // (up to the mouth as such a road may, down into it)
            let (d, g) = at(|x| 100.0 + climb * x);
            let (z, m) = ramp(&d, &g, MOTORWAY, &R, None).unwrap();
            assert_eq!(m, 1);
            assert!(z[0] == g[0] && z.iter().zip(&g).all(|(a, b)| a - b > -0.6));
        }
        let (d, g) = at(|x| 100.0 - 0.6 * x.min(30.0)); // (a viaduct from the foot of the hill)
        assert!(ramp(&d, &g, MOTORWAY, &R, None).is_ok() && ramp(&d[..8], &g[..8], MOTORWAY, &R, None) == Err(true));
        let (d, g) = at(|x| 100.0 - 0.6 * x.min(60.0)); // (36 m of rock: the line is not the road's)
        assert!(ramp(&d, &g, MOTORWAY, &R, None).is_err());
        let (d, g) = at(|x| if x < 75.0 { 110.0 } else { 90.0 - 0.6 * (x - 75.0).min(0.0) });   // (a ledge over a gorge)
        let deep = Rules { near: 100.0, ..R };
        assert!(ramp(&d, &g, MOTORWAY, &deep, None).is_ok() && ramp(&d, &g, MOTORWAY, &R, None).map_or(true, |v| v.1 == 1));
    }

    #[test]
    fn a_lids_slanting_edge_in_a_short_gap_is_cut() {
        // (19 m of open cut between two lids, the elevation's lid at the portal: the Harbor Tunnel's north entrance)
        let d = [0.0, 5.0, 10.0, 15.0, 19.0];
        let g = [0.4, -2.9, -3.2, -3.2, -3.3];
        let (z, m) = ramp(&d, &g, MOTORWAY, &R, None).unwrap();
        assert!(m == 2 && (z[0] + 2.6).abs() < 1e-9, "{z:?} {m}");
        // (level: its own line; falling on to a gorge, and with no level ground at all: as before)
        assert_eq!(ramp(&d, &[-3.0; 5], MOTORWAY, &R, None).unwrap().1, 1);
        assert_eq!(ramp(&d, &[0.4, -2.9, -3.2, -4.5, -6.0], MOTORWAY, &R, None), Err(false));
        assert_eq!(ramp(&d, &[8.0, 0.0, 0.0, 0.0, 0.0], MOTORWAY, &R, None), Err(true));
    }

    #[test]
    fn a_road_over_its_line_at_the_portal() {
        let (p, z) = ([[0.0, 0.0], [50.0, 0.0], [99.0, 0.0]], [10.0, 10.0, 10.0]);
        let (q, h) = ([[0.5, 0.0], [0.0, 1.0], [50.0, 0.0]], [10.2, 12.0, 10.5]);
        assert_eq!(high(&p, &z, &q, &h, 1.0), vec![true, false, true]);
    }

    #[test]
    fn a_street_over_the_cut_and_a_side_road_into_it() {
        let p: Vec<[f64; 2]> = (0..5).map(|i| [5.0 * i as f64, 0.0]).collect();
        let cut = [6.0, 4.0, 2.0, 0.5, 0.0];
        let over = |l: [[f64; 2]; 2]| crossed(&p, &cut, &[l.to_vec()], 1.0, |_, _| false);
        assert!(over([[7.0, -20.0], [7.0, 20.0]]));
        assert!(!over([[18.0, -20.0], [18.0, 20.0]]));
        assert!(!over([[7.0, 0.0], [7.0, 20.0]]));
        assert!(!over([[-5.0, 0.2], [40.0, -0.2]]));
    }

    #[test]
    fn a_road_that_goes_on_beside_the_tunnel() {
        let q: Vec<[f64; 2]> = (0..8).map(|i| [-5.0 * i as f64, 0.0]).collect();
        let road = vec![[-50.0, 0.0], [0.4, 0.0]];                      // (its own road, 0.4 m past the portal)
        let on = |l: Vec<[f64; 2]>| goes_on(&q, &[road.clone(), l], 1.75, 20.0, 12.0, |_| false);
        assert!(!goes_on(&q, &[road.clone()], 1.75, 20.0, 12.0, |_| false));
        assert!(on(vec![[0.0, 0.0], [30.0, 8.0]]));                     // (a branch from the portal on the lid)
        assert!(on(vec![[-30.0, 1.0], [40.0, 15.0]]));                  // (a carriageway that draws away from it)
        assert!(on(vec![[-50.0, 6.0], [50.0, 6.0]]));                   // (one drawn in the mouth's width)
        assert!(!goes_on(&q, &[vec![[-50.0, 6.0], [50.0, 6.0]]], 1.75, 20.0, 0.0, |_| false));     // (over an underwater mouth's wall)
        assert!(!on(vec![[-50.0, 12.5], [50.0, 12.5]]));                  // (a street beside it all along)
        assert!(!on(vec![[9.0, -40.0], [12.0, 40.0]]));                 // (a street over the tunnel)
        assert!(!on(vec![[-10.0, -40.0], [-10.0, 0.0]]));               // (a side road)
    }

    #[test]
    fn a_street_over_a_lids_edge_does_not_hold_one_end_of_an_open_cut_up() {
        // (30 m of level road between two mouths, each portal's own sample on its lid's edge; a street at 24 degrees over
        // the lid behind the second one, 10 m behind its portal)
        let street = [vec![[60.0, -8.93], [0.0, 17.79]]];
        let g = [0.3, -3.0, -3.1, -3.0, -3.1, -3.0, -3.0];
        let d: Vec<f64> = (0..7).map(|i| 5.0 * i as f64).collect();
        let held = |q: &[[f64; 2]], g: &[f64]| {
            let (line, m) = ramp(&d, g, MOTORWAY, &R, None).unwrap();
            let cut: Vec<f64> = line[..m].iter().zip(g).map(|(a, b)| b - a).collect();
            let own = |b| crossed(&q[..m], &cut, &street, 1.5, |_, _| false) || goes_on(&q[..line.len()], &street, 1.75, 20.0, b, |_| false);
            (m, line[0], own(in_width(m, 12.0)), own(12.0))
        };
        let west: Vec<[f64; 2]> = d.iter().map(|x| [*x, 0.0]).collect();
        let east: Vec<[f64; 2]> = d.iter().map(|x| [30.0 - x, 0.0]).collect();
        for (q, near) in [(&west, false), (&east, true)] {
            let (m, z, now, was) = held(q, &g);
            assert!(m == 2 && z < -2.6 && !now && was == near, "{m} {z} {now} {was}");
        }
        // (a hill smeared over the metres before the mouth: the street on it holds the road up as before)
        let (m, _, now, was) = held(&east, &[2.0, 0.3, -1.4, -3.0, -3.0, -3.0, -3.0]);
        assert!(m > 2 && now && was, "{m}");
    }

    #[test]
    fn a_street_across_a_forks_arm_holds_its_cut_up() {
        // (level ground 3.5 m over the portal, which its main road is cut down to; a street across the arm)
        let d: Vec<f64> = (0..24).map(|i| 5.0 * i as f64).collect();
        let q: Vec<[f64; 2]> = d.iter().map(|x| [-x, 0.0]).collect();
        let g = [15.0; 24];
        let (line, m) = ramp(&d, &g, MOTORWAY, &R, None).unwrap();
        assert!(m == 1 && line[0] == 15.0);
        let with = |x: Option<f64>| {
            let street: Vec<_> = x.iter().map(|x| vec![[-x, -50.0], [-x, 50.0]]).collect();
            arm(&line, m, &d, &g, 11.5, MOTORWAY.grade, |l, m| {
                let cut: Vec<f64> = l[..m].iter().zip(&g).map(|(a, b)| b - a).collect();
                (!crossed(&q[..m], &cut, &street, 1.5, |_, _| false)).then_some(m)
            })
        };
        let (free, m) = with(None).unwrap();
        assert!(free[0] == 11.5 && (free[4] - 11.5 - 20.0 * MOTORWAY.grade).abs() < 1e-9 && m > 8, "{m} {free:?}");
        let (held, _) = with(Some(22.0)).unwrap();      // (steeper, to be up under the street)
        assert!(held[0] == 11.5 && 15.0 - free[4] > 1.5 && 15.0 - held[4] <= 1.5, "{held:?}");
        assert_eq!(with(Some(60.0)).unwrap().0, free);  // (it is up there as it is)
        assert!(with(Some(7.0)).is_none());             // (right at the mouth: no way up)
    }

    #[test]
    fn a_forks_arm_is_not_held_up_by_its_own_bend() {
        // (as above, the arm's own line among the lines: it turns 45 degrees 11.5 m out, between two samples)
        let g = [15.0; 24];
        let turn = |x: f64| vec![[-x, 0.0], [-11.5, 0.0], [-111.5, 100.0]];
        // (the lines beside the one from the portal; do they hold the arm up?)
        let held = |lines: &[Vec<[f64; 2]>], own: bool| {
            let (q, walked) = approach_walks(&[[0.0, 0.0, -1.0, 0.0, 5.0]], lines, 115.0, 2.0, 1.0, 0.866).remove(0);
            let q: Vec<[f64; 2]> = std::iter::once([0.0, 0.0]).chain(q).collect();
            let d: Vec<f64> = (0..q.len()).map(|i| 5.0 * i as f64).collect();
            assert_eq!(q.len(), 24);
            let (line, m) = ramp(&d, &g, MOTORWAY, &R, None).unwrap();
            arm(&line, m, &d, &g, 11.5, MOTORWAY.grade, |l, m| {
                let cut: Vec<f64> = l[..m].iter().zip(&g).map(|(a, b)| b - a).collect();
                (!crossed(&q[..m], &cut, lines, 1.5, |i, k| own && on_walk(&d, &walked, i, k))).then_some(m)
            }).is_none()
        };
        let one = vec![turn(0.0)];
        assert!(held(&one, false) && !held(&one, true));
        // (the bend on the line that goes on from the arm's first one)
        let two = vec![turn(6.0), vec![[0.0, 0.0], [-6.0, 0.0]]];
        assert!(held(&two, false) && !held(&two, true));
        // (another street drawn just there, and one across it)
        assert!(held(&[turn(0.0), turn(0.0)], true));
        assert!(held(&[turn(0.0), vec![[-7.0, -50.0], [-7.0, 50.0]]], true));
        // (one over the cut that the arm joins further out)
        let d: Vec<f64> = (0..24).map(|i| 5.0 * i as f64).collect();
        let loops = [(0, 0.0, 60.0), (1, 60.0, 115.0)];
        assert!(on_walk(&d, &loops, 1, 0) && !on_walk(&d, &loops, 1, 1) && on_walk(&d, &loops, 12, 1));
        assert!(on_walk(&d, &loops, 12, 0) && !on_walk(&d, &loops, 14, 0) && on_walk(&d, &loops, 22, 1));
    }

    #[test]
    fn a_road_in_the_cut_beside_the_tunnel_holds_nothing_up() {
        let q: Vec<[f64; 2]> = (0..8).map(|i| [-5.0 * i as f64, 0.0]).collect();
        let lines = [vec![[-60.0, 9.0], [15.0, 11.0]], vec![[-60.0, 1.0], [40.0, 15.0]]];
        assert!(goes_on(&q, &lines, 1.75, 20.0, 12.0, |_| false));
        assert!(!goes_on(&q, &lines[..1], 1.75, 20.0, 12.0, |n| n == 0));
        assert!(goes_on(&q, &lines, 1.75, 20.0, 12.0, |n| n == 0));
        assert!(clear(&q[..6], &lines[0], 9.0) && !clear(&q[..6], &lines[0], 11.0) && !clear(&q[..6], &lines[1], 9.0));
        let (side, p) = past_portal(q[0], [-1.0, 0.0], &lines[0]).unwrap();
        assert!((side.abs() - (9.0 + 2.0 * 70.0 / 75.0)).abs() < 1e-9 && (p[0] - 10.0).abs() < 1e-9);
        assert_eq!(further_in(p, [-1.0, 0.0], &lines[0], 20.0).len(), 3);        // (its end 5 m on)
        assert_eq!(further_in([10.0, 0.0], [-1.0, 0.0], &[[90.0, 0.0], [-9.0, 0.0]], 10.0), [[10.0, 0.0], [15.0, 0.0], [20.0, 0.0]]);
        assert!(past_portal(q[0], [-1.0, 0.0], &[[9.0, -40.0], [12.0, 40.0]]).is_none());
    }

    #[test]
    fn a_roads_own_last_metres_past_its_portal() {
        let port = [[0.0, 0.0, -1.0, 0.0]];             // (its road comes from x < 0)
        assert_eq!(own_end(&[[-90.0, 0.0], [-20.0, 0.0], [15.0, 0.0]], &port), [[-90.0, 0.0], [-20.0, 0.0], [0.0, 0.0]]);
        assert_eq!(own_end(&[[15.0, 0.2], [-90.0, 0.2]], &port), [[0.0, 0.2], [-90.0, 0.2]]);
        for l in [vec![[-90.0, 0.0], [60.0, 0.0]], vec![[-90.0, 0.0], [0.0, 0.0]], vec![[-90.0, 5.0], [15.0, 5.0]]] {
            assert_eq!(own_end(&l, &port), l);
        }
    }

    #[test]
    fn a_plan_is_lowered_without_a_crest() {
        let p: Vec<[f64; 2]> = (0..=50).map(|i| [2.0 * i as f64, 0.0]).collect();
        let z = vec![10.0; 51];
        let to: Vec<f64> = p.iter().map(|v| 4.0 + 0.1 * v[0]).collect();        // (meets it 60 m out)
        let y = lowered(&p, &z, &to, 15.0);
        assert!((y[0] - 4.0).abs() < 1e-12 && y[50] == 10.0 && y[10] < 10.0);
        assert!((y[15] - to[15]).abs() < 1e-9);
        assert!(y.windows(3).all(|w| (w[2] - 2.0 * w[1] + w[0]).abs() < 0.04));
        assert_eq!(lowered(&p, &z, &[11.0; 51], 15.0), z);
    }

    #[test]
    fn a_short_tunnel_is_not_tilted() {
        assert!(tilts([10.0, 10.5], [6.2, 10.5], 24.0, 0.11));
        assert!(!tilts([10.0, 10.5], [6.2, 6.8], 24.0, 0.11));      // (both ends in one cut)
        assert!(!tilts([10.0, 10.5], [6.2, 10.5], 200.0, 0.11));
        assert!(!tilts([10.0, 2.0], [6.2, 2.0], 24.0, 0.11));       // (it was steeper)
    }

    #[test]
    fn carriageways_side_by_side_are_held_together() {
        let way = |y: f64| -> Vec<[f64; 2]> { (0..8).map(|i| [-5.0 * i as f64, y]).collect() };
        let (a, b, c, e) = (way(0.0), way(12.0), way(24.0), way(60.0));
        let mut kept = vec![None, Some(vec![0.0; 8]), Some(vec![0.0; 8]), Some(vec![0.0; 8])];
        let high = [3.0; 8];
        hold_beside(&[&a, &b, &c, &e], &[&high[..]; 4], &mut kept, vec![0], 20.0);
        assert!(kept[1].is_none() && kept[2].is_none() && kept[3].is_some());
        // (the held one as low as the cut, but for the lid's edge at its portal: it holds nothing up)
        let mut kept = vec![None, Some(vec![0.0; 8])];
        let mut low = [0.5; 8];
        low[0] = 3.0;
        hold_beside(&[&a, &b], &[&low, &high], &mut kept, vec![0], 20.0);
        assert!(kept[1].is_some());
    }

    #[test]
    fn a_slope_across_the_lanes_is_told_from_a_road_over_them_and_one_beside() {
        let line = [[0.0, 0.0, 0.0], [20.0, 0.0, 0.0]];
        let q = |x: f64, y: f64| [[x, y], [x + 1.0, y], [x, y + 1.0], [x + 1.0, y + 1.0]];
        assert!(across(&line, 5.0, &q(3.0, 0.0), &[0.1, 6.4, 0.1, 6.4]), "from the floor up to a street over the tunnel");
        assert!(!across(&line, 5.0, &q(6.0, 0.0), &[6.4; 4]), "the street");
        assert!(!across(&line, 5.0, &q(3.0, 0.0), &[0.1; 4]), "the road at the mouth");
        assert!(!across(&line, 5.0, &q(3.0, 6.0), &[0.1, 6.4, 0.1, 6.4]), "beside the lanes");
        assert!(!across(&line, 5.0, &q(-3.0, 0.0), &[0.1, 6.4, 0.1, 6.4]), "in front of the portal");
    }
}
