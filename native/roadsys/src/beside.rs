//! (GitHub #514) The decks of one bridge chain that run side by side take their lifts onto the abutments together: each
//! part's lift was its own (endmatch.rs), so where a ramp leaves the bridge the two decks stood up to half a metre apart
//! along the line where traffic changes from one to the other. couple() moves the lifts, not the profile: decks the
//! profile has at two heights stay so.
use crate::geom::*;

/// One deck part: its line, its heights as solved (before the lifts), its half width, the lift at each vertex, and the
/// stations of the floors it holds over other roads.
pub struct Deck { pub pts: Vec<P2>, pub z: Vec<f64>, pub half: f64, pub lift: Vec<f64>, pub holds: Vec<f64> }

const GAP_M: f64 = 0.5;         // m between two decks' edges that still are one surface
const DZ_M: f64 = 0.5;          // m apart in the solve: more, and they are two levels
const COS_MIN: f64 = 0.95;      // parallel (18 degrees)
const JOIN_M: f64 = 0.75;       // two parts' ends that are one point (endmatch.rs)
const STIFF: f64 = 400.0;       // the pull along a deck against the pull between decks: a change spreads over 20 m where they touch
const HIGH_W: f64 = 4.0;        // the higher of two decks stays: brought down to the other between two floors over other
                                // roads it rose and fell at every one of them
const KEEP: f64 = STIFF / 3600.0;   // the pull back to its own lift: gone 60 m on where they do not
const HOLD_W: f64 = 1.0e4;      // at a floor over another road and at a free end the lift stays as it is
const ITER_MAX: usize = 2000;
const TOL: f64 = 1e-14;

fn arcs(p: &[P2]) -> Vec<f64> {
    let mut s = vec![0.0; p.len()];
    for i in 1..p.len() { s[i] = s[i - 1] + norm(sub(p[i], p[i - 1])); }
    s
}

fn tangent(p: &[P2], i: usize) -> Option<P2> {
    let n = p.len();
    unit(sub(p[(i + 1).min(n - 1)], p[i.saturating_sub(1)]))
}

/// The foot of q on the line p between its ends (segment, share along it, distance): None where it lies past an end.
fn foot(p: &[P2], q: P2) -> Option<(usize, f64, f64)> {
    let mut best: Option<(usize, f64, f64)> = None;
    for k in 0..p.len().saturating_sub(1) {
        let e = sub(p[k + 1], p[k]);
        let l2 = dot(e, e);
        if l2 <= 1e-12 { continue; }
        let u = clampf(dot(sub(q, p[k]), e) / l2, 0.0, 1.0);
        let d = norm(sub(q, lerp(p[k], p[k + 1], u)));
        if best.is_none_or(|b| d < b.2) { best = Some((k, u, d)); }
    }
    let (k, u, d) = best?;
    let off = dot(sub(q, lerp(p[k], p[k + 1], u)), unit(sub(p[k + 1], p[k]))?);
    if (k == 0 && u <= 0.0 && off < -0.1) || (k + 2 == p.len() && u >= 1.0 && off > 0.1) { return None; }
    Some((k, u, d))
}

/// The lifts with the parts side by side brought together, per part and vertex. free: per part whether its first and its
/// last end stand on an abutment, where the lift is the ground's. The least of: the lifts' difference across every touch,
/// the change's slope along each deck, the change itself; solved by conjugate gradients in the parts' order.
pub fn couple(parts: &[Deck], free: &[(bool, bool)]) -> Vec<Vec<f64>> {
    let own: Vec<Vec<f64>> = parts.iter().map(|d| d.lift.clone()).collect();
    let ok = |d: &Deck| d.pts.len() >= 2 && d.z.len() == d.pts.len() && d.lift.len() == d.pts.len() && d.lift.iter().chain(&d.z).all(|v| v.is_finite());
    if free.len() != parts.len() || !parts.iter().all(ok) { return own; }
    let mut at = Vec::with_capacity(parts.len());
    let mut n = 0usize;
    for d in parts { at.push(n); n += d.pts.len(); }
    let l0: Vec<f64> = own.iter().flatten().copied().collect();
    let bbox: Vec<[f64; 4]> = parts.iter().map(|d| {
        let m = d.half + GAP_M;
        d.pts.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                          |b, p| [b[0].min(p[0] - m), b[1].min(p[1] - m), b[2].max(p[0] + m), b[3].max(p[1] + m)])
    }).collect();
    // the touches: (weight, vertex, the other deck's two vertices, the share between them)
    let mut touch: Vec<(f64, usize, usize, usize, f64)> = Vec::new();
    let s: Vec<Vec<f64>> = parts.iter().map(|d| arcs(&d.pts)).collect();
    let run = |i: usize, k: usize| { let a = &s[i]; 0.5 * (a[(k + 1).min(a.len() - 1)] - a[k.saturating_sub(1)]) };
    for (i, a) in parts.iter().enumerate() {
        for (j, b) in parts.iter().enumerate() {
            if i == j || bbox[i][0] > bbox[j][2] || bbox[j][0] > bbox[i][2] || bbox[i][1] > bbox[j][3] || bbox[j][1] > bbox[i][3] { continue; }
            for (k, &q) in a.pts.iter().enumerate() {
                let Some((m, u, d)) = foot(&b.pts, q) else { continue };
                if d > a.half + b.half + GAP_M || d <= 1e-6 { continue; }
                let (Some(ta), Some(tb)) = (tangent(&a.pts, k), unit(sub(b.pts[m + 1], b.pts[m]))) else { continue };
                if absf(dot(ta, tb)) < COS_MIN || absf(b.z[m] + (b.z[m + 1] - b.z[m]) * u - a.z[k]) > DZ_M { continue; }
                touch.push((run(i, k), at[i] + k, at[j] + m, at[j] + m + 1, u));
            }
        }
    }
    if touch.iter().all(|&(_, v, a, b, u)| absf(l0[v] - (l0[a] + (l0[b] - l0[a]) * u)) <= 1e-3) { return own; }
    // the slopes along each deck, and through the joints (two parts' ends at one point)
    let mut edge: Vec<(f64, usize, usize)> = Vec::new();
    let mut keep = vec![0.0f64; n];
    for (i, d) in parts.iter().enumerate() {
        let m = d.pts.len();
        for k in 0..m {
            keep[at[i] + k] += KEEP * run(i, k).max(1e-3);
            if k + 1 < m { edge.push((STIFF / (s[i][k + 1] - s[i][k]).max(0.05), at[i] + k, at[i] + k + 1)); }
        }
        if free[i].0 { keep[at[i]] += HOLD_W; }
        if free[i].1 { keep[at[i] + m - 1] += HOLD_W; }
        for &h in &d.holds {
            if !(h >= 0.0 && h <= s[i][m - 1]) { continue; }
            let k = s[i].partition_point(|&v| v <= h).clamp(1, m - 1);
            keep[at[i] + k - 1] += HOLD_W;
            keep[at[i] + k] += HOLD_W;
        }
        for (j, e) in parts.iter().enumerate().take(i) {
            let me = e.pts.len();
            for (a, p) in [(at[i], d.pts[0]), (at[i] + m - 1, d.pts[m - 1])] {
                for (b, q) in [(at[j], e.pts[0]), (at[j] + me - 1, e.pts[me - 1])] {
                    if norm(sub(p, q)) <= JOIN_M { edge.push((STIFF / 0.05, a, b)); }
                }
            }
        }
    }
    for &(w, v, a, b, u) in &touch {
        let d = l0[v] - (l0[a] + (l0[b] - l0[a]) * u);
        if d >= 0.0 { keep[v] += HIGH_W * w; }
        if d <= 0.0 { keep[a] += HIGH_W * w * (1.0 - u); keep[b] += HIGH_W * w * u; }
    }
    // A x = r, x the change of the lifts
    let apply = |x: &[f64], y: &mut [f64]| {
        for (v, (&k, &a)) in y.iter_mut().zip(keep.iter().zip(x)) { *v = k * a; }
        for &(w, a, b) in &edge { let d = w * (x[a] - x[b]); y[a] += d; y[b] -= d; }
        for &(w, v, a, b, u) in &touch {
            let d = w * (x[v] - (x[a] + (x[b] - x[a]) * u));
            y[v] += d; y[a] -= d * (1.0 - u); y[b] -= d * u;
        }
    };
    let mut diag = keep.clone();
    for &(w, a, b) in &edge { diag[a] += w; diag[b] += w; }
    let mut r = vec![0.0f64; n];
    for &(w, v, a, b, u) in &touch {
        diag[v] += w; diag[a] += w * (1.0 - u) * (1.0 - u); diag[b] += w * u * u;
        let d = -w * (l0[v] - (l0[a] + (l0[b] - l0[a]) * u));
        r[v] += d; r[a] -= d * (1.0 - u); r[b] -= d * u;
    }
    let sum = |a: &[f64], b: &[f64]| { let mut t = 0.0; for (x, y) in a.iter().zip(b) { t += x * y; } t };
    let mut x = vec![0.0f64; n];
    let mut z: Vec<f64> = r.iter().zip(&diag).map(|(a, d)| a / d).collect();
    let mut p = z.clone();
    let mut q = vec![0.0f64; n];
    let mut rz = sum(&r, &z);
    let stop = rz * TOL;
    for _ in 0..ITER_MAX {
        if !(rz > stop) { break; }
        apply(&p, &mut q);
        let pq = sum(&p, &q);
        if !(pq > 0.0) { break; }
        let a = rz / pq;
        for k in 0..n { x[k] += a * p[k]; r[k] -= a * q[k]; z[k] = r[k] / diag[k]; }
        let rn = sum(&r, &z);
        let b = rn / rz;
        rz = rn;
        for k in 0..n { p[k] = z[k] + b * p[k]; }
    }
    if x.iter().any(|v| !v.is_finite()) { return own; }
    own.iter().zip(&at).map(|(v, &o)| v.iter().enumerate().map(|(k, a)| a + x[o + k]).collect()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(y: f64, a: usize, b: usize) -> Vec<P2> { (a..=b).map(|i| [i as f64 * 5.0, y]).collect() }
    fn deck(y: f64, z: f64, lift: &dyn Fn(f64) -> f64) -> Deck {
        let pts = line(y, 0, 40);
        Deck { z: vec![z; pts.len()], half: 4.0, lift: pts.iter().map(|p| lift(p[0])).collect(), holds: vec![], pts }
    }

    #[test]
    fn decks_that_touch_share_their_lift() {
        let p = [deck(0.0, 10.0, &|_| 0.0), deck(8.2, 10.1, &|x| 0.6 * x / 200.0)];
        let got = couple(&p, &[(true, false), (true, false)]);
        for k in 2..41 { assert!(absf(got[0][k] - got[1][k]) < 0.07, "{k}: {} {}", got[0][k], got[1][k]); }
        assert!(got[0][40] > 0.45 && got[1][40] > 0.5, "the lower one rises, the higher one hardly moves");
        assert!(absf(got[0][0]) < 1e-3 && absf(got[1][0]) < 1e-3);
        for g in &got { for w in g.windows(2) { assert!(absf(w[1] - w[0]) < 0.05); } }
    }

    #[test]
    fn decks_apart_or_at_two_levels_or_crossing_keep_their_own() {
        let own = |y: f64, z: f64| {
            let p = [deck(0.0, 10.0, &|_| 0.0), deck(y, z, &|_| 0.4)];
            couple(&p, &[(false, false); 2]) == vec![p[0].lift.clone(), p[1].lift.clone()]
        };
        assert!(own(9.0, 10.0) && own(8.0, 11.0) && !own(8.0, 10.0));
        let mut x = deck(0.0, 10.0, &|_| 0.4);
        x.pts = (0..41).map(|i| [100.0, i as f64 * 5.0 - 100.0]).collect();
        let p = [deck(0.0, 10.0, &|_| 0.0), x];
        assert_eq!(couple(&p, &[(false, false); 2])[0], p[0].lift);
    }

    #[test]
    fn a_floor_stays_met() {
        let mut p = [deck(0.0, 10.0, &|_| 0.0), deck(8.2, 10.0, &|_| -0.5)];
        p[0].holds = vec![100.0];
        let got = couple(&p, &[(false, false); 2]);
        assert!(absf(got[0][20]) < 1e-3 && absf(got[1][20]) < 0.1, "{} {}", got[0][20], got[1][20]);
    }

    #[test]
    fn the_change_runs_on_through_a_joint() {
        let mut a = deck(0.0, 10.0, &|_| 0.0);
        let b = deck(8.2, 10.0, &|_| 0.4);
        a.pts.truncate(21); a.z.truncate(21); a.lift.truncate(21);
        let c = Deck { pts: line(0.0, 20, 60), z: vec![10.0; 41], half: 4.0, lift: vec![0.0; 41], holds: vec![] };
        let got = couple(&[a, b, c], &[(false, false); 3]);
        assert!(absf(got[0][20] - got[2][0]) < 1e-3 && got[0][20] > 0.1);
        assert!(got[2][40] < 0.5 * got[2][20] && got[2][40] >= 0.0, "it fades past the other deck");
    }
}
