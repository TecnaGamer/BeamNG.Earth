//! Dry tunnel bores side by side in one tube at one floor (GitHub #1535: the Milchbucktunnel's two
//! one-way roads, one bore in Zurich, lay up to 2.8 m apart): tunnelchain::twin_hold, only where it leaves no two bores
//! further apart than they were. Comparisons, IEEE products, sums and sqrt only, no hash order.
use crate::tunnelchain::{bores_beside, twin_hold};
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// The bores and how they are held (twin_hold's own arguments), and worse_m: how much further apart two bores side by
/// side may come to lie than before, and let_grade: how steeply a held floor goes back to its own where the bores part.
pub struct Row<'a> {
    pub xy: &'a [f64],
    pub s: &'a [f64],
    pub starts: &'a [usize],
    pub half: &'a [f64],
    pub gap: f64,
    pub cos_par: f64,
    pub dz_full: f64,
    pub dz_off: f64,
    pub ease_m: f64,
    pub worse_m: f64,
    pub let_grade: f64,
}

/// The floors z of the bores of r, each held to the lower one beside it. A bore reaches its neighbour's floor only some
/// way in from its own ends, so in a row of three a short one could leave the one it was level with; of two bores that
/// come to lie more than worse_m further apart than they were, the one that moved more (the first of two alike) keeps
/// its own floor, and the others are held again without it.
pub fn level(r: &Row, z: &[f64]) -> Vec<f64> {
    let nb = r.half.len();
    let np = z.len();
    if nb < 2 || r.starts.len() != nb + 1 || r.xy.len() != 2 * np || r.s.len() != np || r.starts[nb] != np
        || r.starts.windows(2).any(|w| w[1] < w[0]) {
        return z.to_vec();
    }
    let near = bores_beside(r.xy, r.starts, r.half, r.gap, r.cos_par);
    let mut bore = vec![0usize; np];
    for b in 0..nb {
        bore[r.starts[b]..r.starts[b + 1]].fill(b);
    }
    let mut free = vec![true; nb];
    loop {
        let out = spread(r, z, &hold(r, z, &free));
        // per pair of bores (in order): the largest distance between their floors before and after, and how far each moved
        // where it is largest after
        let mut pairs: std::collections::BTreeMap<(usize, usize), [f64; 4]> = std::collections::BTreeMap::new();
        for g in 0..np {
            for &(k, t) in &near[g] {
                let at = |v: &[f64]| v[k] + t * (v[k + 1] - v[k]);
                let (was, now) = ((z[g] - at(z)).abs(), (out[g] - at(&out)).abs());
                let (a, b) = (bore[g], bore[k]);
                let (mine, theirs) = ((out[g] - z[g]).abs(), (at(&out) - at(z)).abs());
                let e = pairs.entry((a.min(b), a.max(b))).or_insert([0.0, -1.0, 0.0, 0.0]);
                e[0] = e[0].max(was);
                if now > e[1] {
                    let m = if a < b { [mine, theirs] } else { [theirs, mine] };
                    *e = [e[0], now, m[0], m[1]];
                }
            }
        }
        let mut worst: Option<(f64, usize)> = None;
        for (&(a, b), e) in &pairs {
            let more = e[1] - e[0];
            if more > r.worse_m && worst.is_none_or(|w| more > w.0) {
                worst = Some((more, if e[2] >= e[3] { a } else { b }));
            }
        }
        match worst {
            Some((_, b)) if free[b] => free[b] = false,
            _ => return out,
        }
    }
}

/// level, with the joints two or more bores share (joint: per bore the number of the one at its start and at its end, -1
/// a portal) lowered to the bore beside them first: each bore's own ends kept their height, so where two arms join
/// beside the other carriageway (I-395's 3rd Street Tunnel in Washington, 38.8937,-77.0142) the joint stayed 1.4 m over
/// it and the wall of the one tube stood in the other's lanes. A joint comes down no further than each bore that ends on
/// it can follow at let_grade over its length or ease_m. Where that leaves two bores further apart, or a bore steeper than
/// STEEP_MAX and than it was, the joints of those bores stay and the others are tried again.
pub fn level_joined(r: &Row, z: &[f64], joint: &[[i64; 2]]) -> Vec<f64> {
    let nb = r.half.len();
    let np = z.len();
    let plain = level(r, z);
    if nb < 2 || joint.len() != nb || plain.len() != np || r.starts.len() != nb + 1 || r.starts[nb] != np
        || r.starts.windows(2).any(|w| w[1] < w[0] + 2) || r.xy.len() != 2 * np || r.s.len() != np {
        return plain;
    }
    // the floors held right up to every end: how far each joint would come down
    let full = twin_hold(r.xy, z, r.s, r.starts, r.half, r.gap, r.cos_par, r.dz_full, r.dz_off, 0.0, 0.0, 0.0, None);
    let end = |b: usize, e: usize| if e == 0 { r.starts[b] } else { r.starts[b + 1] - 1 };
    let len = |b: usize| (r.s[end(b, 1)] - r.s[end(b, 0)]).min(r.ease_m);
    let mut nodes: std::collections::BTreeMap<i64, (usize, f64, f64)> = std::collections::BTreeMap::new();
    for b in 0..nb {
        for e in 0..2 {
            if joint[b][e] >= 0 {
                let n = nodes.entry(joint[b][e]).or_insert((0, 0.0, f64::INFINITY));
                let g = end(b, e);
                *n = (n.0 + 1, n.1.max(z[g] - full[g]), n.2.min(r.let_grade * len(b) / 1.5));
            }
        }
    }
    let near = bores_beside(r.xy, r.starts, r.half, r.gap, r.cos_par);
    let apart = |v: &[f64]| {
        (0..np).flat_map(|g| near[g].iter().map(move |&(k, t)| (g, k, t)))
            .map(|(g, k, t)| (g, k, (v[g] - v[k] - t * (v[k + 1] - v[k])).abs())).collect::<Vec<(usize, usize, f64)>>()
    };
    let was = apart(z);
    let bore = |g: usize| r.starts.partition_point(|&s| s <= g) - 1;
    let steepest = |v: &[f64], b: usize| {
        (r.starts[b]..r.starts[b + 1] - 1).map(|g| (v[g + 1] - v[g]).abs() / (r.s[g + 1] - r.s[g]).max(1e-9))
            .fold(0.0, f64::max)
    };
    let most: Vec<f64> = (0..nb).map(|b| steepest(z, b).max(steepest(&plain, b)).max(STEEP_MAX) + 1e-9).collect();
    loop {
        let low = lowered(r, z, &full, joint, &nodes);
        if low == z {
            return plain;
        }
        let out = level(r, &low);
        let mut bad: Vec<usize> = (0..nb).filter(|&b| steepest(&out, b) > most[b]).collect();
        for (a, b) in was.iter().zip(&apart(&out)) {
            if b.2 - a.2 > r.worse_m {
                bad.extend([bore(a.0), bore(a.1)]);
            }
        }
        if bad.is_empty() {
            return out;
        }
        let some = nodes.len();
        for b in bad {
            nodes.remove(&joint[b][0]);
            nodes.remove(&joint[b][1]);
        }
        if nodes.len() == some {
            return plain;
        }
    }
}

/// The steepest a floor may get by the joints' lowering (a tunnel's ramp, roads.BURY_GRADE), unless it was steeper.
const STEEP_MAX: f64 = 0.06;

/// The floors z with each joint of nodes (its number: how many bores end on it, how far down the floors beside it lie,
/// how far the bores can follow) brought down, and each bore between held to full from there.
fn lowered(r: &Row, z: &[f64], full: &[f64], joint: &[[i64; 2]],
           nodes: &std::collections::BTreeMap<i64, (usize, f64, f64)>) -> Vec<f64> {
    let end = |b: usize, e: usize| if e == 0 { r.starts[b] } else { r.starts[b + 1] - 1 };
    let len = |b: usize| (r.s[end(b, 1)] - r.s[end(b, 0)]).min(r.ease_m);
    let smooth = |x: f64| { let x = x.clamp(0.0, 1.0); x * x * (3.0 - 2.0 * x) };
    let mut low = z.to_vec();
    for b in 0..joint.len() {
        // how far each end's joint comes down, and its share of the way to the floor beside it
        let mut share = [0.0f64; 2];
        for e in 0..2 {
            let (drop, all) = match nodes.get(&joint[b][e]) {
                Some(&(n, d, most)) if joint[b][e] >= 0 && n >= 2 => (d.min(most), d),
                _ => (0.0, 0.0),
            };
            if drop <= 1e-3 {
                continue;
            }
            share[e] = drop / all;
            let (at, l) = (end(b, e), len(b).max(1e-9));
            for g in r.starts[b]..r.starts[b + 1] {
                low[g] = low[g].min(z[g] - drop * smooth(1.0 - (r.s[g] - r.s[at]).abs() / l));
            }
        }
        if share == [0.0; 2] {
            continue;
        }
        // from a lowered joint on the bore keeps to the floor beside it: the way down from the joint's old height and
        // level's own ease from the end left a hump of a quarter of the drop between them
        for g in r.starts[b]..r.starts[b + 1] {
            let held = |e: usize| share[e] + (1.0 - share[e]) * smooth((r.s[g] - r.s[end(b, e)]).abs() / r.ease_m);
            low[g] = low[g].min(z[g] - (z[g] - full[g]) * held(0) * held(1));
        }
    }
    spread(r, z, &low)
}

/// The held floors with each bore's change from z let out along it, no steeper than let_grade: where two bores part (a
/// fork in the hill) the hold ended from one sample to the next, a step of up to 3 m in the road. Never at a bore's own
/// ends (its portal, or the joint it shares).
fn spread(r: &Row, z: &[f64], held: &[f64]) -> Vec<f64> {
    let smooth = |x: f64| { let x = x.clamp(0.0, 1.0); x * x * (3.0 - 2.0 * x) };
    let mut out = held.to_vec();
    for w in r.starts.windows(2) {
        let (i0, i1) = (w[0], w[1]);
        for h in i0..i1 {
            let drop = z[h] - held[h];
            if drop <= 1e-6 {
                continue;
            }
            let from_end = |g: usize| smooth((r.s[g] - r.s[i0]).min(r.s[i1 - 1] - r.s[g]) / r.ease_m);
            let at_h = from_end(h).max(1e-9);
            let reach = 1.5 * drop / r.let_grade;       // (the smooth step's steepest is 1.5 of its mean)
            let mut put = |g: usize| -> bool {
                let ds = (r.s[g] - r.s[h]).abs();
                if ds >= reach {
                    return false;
                }
                // (toward the bore's end no faster than the hold itself comes in from it)
                let back = (from_end(g) / at_h).min(1.0);
                out[g] = out[g].min(z[g] - drop * smooth(1.0 - ds / reach).min(back));
                true
            };
            let _ = (h + 1..i1).all(&mut put);
            let _ = (i0..h).rev().all(&mut put);
        }
    }
    out
}

/// twin_hold over the free bores alone; the others keep z.
fn hold(r: &Row, z: &[f64], free: &[bool]) -> Vec<f64> {
    let (mut xy, mut zs, mut s, mut starts, mut half) = (Vec::new(), Vec::new(), Vec::new(), vec![0usize], Vec::new());
    for b in (0..free.len()).filter(|&b| free[b]) {
        let (i0, i1) = (r.starts[b], r.starts[b + 1]);
        xy.extend_from_slice(&r.xy[2 * i0..2 * i1]);
        zs.extend_from_slice(&z[i0..i1]);
        s.extend_from_slice(&r.s[i0..i1]);
        starts.push(zs.len());
        half.push(r.half[b]);
    }
    let held = twin_hold(&xy, &zs, &s, &starts, &half, r.gap, r.cos_par, r.dz_full, r.dz_off, r.ease_m, 0.0, 0.0,
                         None);
    let mut out = z.to_vec();
    for (n, b) in (0..free.len()).filter(|&b| free[b]).enumerate() {
        out[r.starts[b]..r.starts[b + 1]].copy_from_slice(&held[starts[n]..starts[n + 1]]);
    }
    out
}

/// level: xy flat [x0, y0, ...] of every bore's samples, z their floors, s their arcs, starts n + 1 offsets, half per
/// bore; prm: [gap, cos_par, dz_full, dz_off, ease_m, worse_m, let_grade].
#[pyfunction]
pub fn tunnel_level_bores<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                               s: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                               half: PyReadonlyArray1<'py, f64>, prm: [f64; 7]) -> Bound<'py, PyArray1<f64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let [gap, cos_par, dz_full, dz_off, ease_m, worse_m, let_grade] = prm;
    let r = Row { xy: xy.as_slice().unwrap(), s: s.as_slice().unwrap(), starts: &st, half: half.as_slice().unwrap(), gap,
                  cos_par, dz_full, dz_off, ease_m, worse_m, let_grade };
    level(&r, z.as_slice().unwrap()).into_pyarray(py)
}

/// level_joined: tunnel_level_bores' arguments and joint (n, 2) flat, per bore the number of the joint at its start and end.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_level_joined<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                                s: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                                half: PyReadonlyArray1<'py, f64>, joint: PyReadonlyArray1<'py, i64>, prm: [f64; 7])
                                -> Bound<'py, PyArray1<f64>> {
    let st: Vec<usize> = starts.as_slice().unwrap().iter().map(|&v| v.max(0) as usize).collect();
    let jo: Vec<[i64; 2]> = joint.as_slice().unwrap().chunks_exact(2).map(|c| [c[0], c[1]]).collect();
    let [gap, cos_par, dz_full, dz_off, ease_m, worse_m, let_grade] = prm;
    let r = Row { xy: xy.as_slice().unwrap(), s: s.as_slice().unwrap(), starts: &st, half: half.as_slice().unwrap(), gap,
                  cos_par, dz_full, dz_off, ease_m, worse_m, let_grade };
    level_joined(&r, z.as_slice().unwrap(), &jo).into_pyarray(py)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Straight bores along x: (x0, x1, y, its flat floor), samples 4 m apart; the levelled floors per bore.
    fn run(bores: &[(f64, f64, f64, f64)]) -> Vec<Vec<f64>> {
        run_joined(bores, &vec![[-1, -1]; bores.len()])
    }

    fn run_joined(bores: &[(f64, f64, f64, f64)], joint: &[[i64; 2]]) -> Vec<Vec<f64>> {
        let (mut xy, mut z, mut s, mut starts) = (Vec::new(), Vec::new(), Vec::new(), vec![0usize]);
        for &(x0, x1, y, floor) in bores {
            for i in 0..=((x1 - x0) / 4.0) as usize {
                xy.extend([x0 + 4.0 * i as f64, y]);
                z.push(floor);
                s.push(4.0 * i as f64);
            }
            starts.push(z.len());
        }
        let half = vec![4.0; bores.len()];
        let r = Row { xy: &xy, s: &s, starts: &starts, half: &half, gap: 3.4, cos_par: 0.9063077870366499, dz_full: 3.0,
                      dz_off: 4.0, ease_m: 120.0, worse_m: 0.3, let_grade: 0.03 };
        let out = level_joined(&r, &z, joint);
        starts.windows(2).map(|w| out[w[0]..w[1]].to_vec()).collect()
    }

    #[test]
    fn two_bores_take_the_lower_floor() {
        let z = run(&[(0.0, 1000.0, 0.0, 100.0), (0.0, 1000.0, 9.0, 98.0)]);
        assert_eq!((z[0][0], z[0][250]), (100.0, 100.0));
        assert!((z[0][125] - 98.0).abs() < 1e-9);
        assert!(z[1].iter().all(|&v| v == 98.0));
        assert!(z[0].windows(2).all(|w| (w[1] - w[0]).abs() <= 0.04 * 4.0));
    }

    #[test]
    fn a_bore_never_leaves_the_one_it_was_level_with() {
        // a long bore level with a short one, that one beside a third 2 m lower: the short one's own ends keep it up,
        // the long one is pulled down at the short one's ends
        let bores = [(0.0, 1000.0, 0.0, 100.0), (400.0, 500.0, 9.0, 100.0), (0.0, 1000.0, -9.0, 98.0)];
        let z = run(&bores);
        let apart = z[1].iter().zip(&z[0][100..]).map(|(a, b)| (a - b).abs()).fold(0.0, f64::max);
        assert!(apart <= 0.3, "{apart}");
    }

    #[test]
    fn no_step_where_two_bores_part() {
        // the lower one ends (or turns away) 600 m in
        let z = run(&[(0.0, 1000.0, 0.0, 100.0), (0.0, 600.0, 9.0, 98.0)]);
        assert!((z[0][100] - 98.0).abs() < 1e-9 && z[0][200] == 100.0);
        let steepest = z[0].windows(2).map(|w| (w[1] - w[0]).abs() / 4.0).fold(0.0, f64::max);
        assert!(steepest <= 0.04, "{steepest}");
    }

    #[test]
    fn no_step_where_the_neighbour_begins_near_a_portal() {
        // (San Francisco's Yerba Buena Tunnel, #534: one bore starts 50 m into the other)
        let z = run(&[(0.0, 1000.0, 0.0, 100.0), (52.0, 1000.0, 9.0, 97.0)]);
        assert_eq!(z[0][0], 100.0);
        assert!((z[0][125] - 97.0).abs() < 1e-9);
        let steepest = z[0].windows(2).map(|w| (w[1] - w[0]).abs() / 4.0).fold(0.0, f64::max);
        assert!(steepest <= 0.05, "{steepest}");
    }

    #[test]
    fn levels_and_bores_apart_stay() {
        for bores in [[(0.0, 400.0, 0.0, 100.0), (0.0, 400.0, 9.0, 95.0)], [(0.0, 400.0, 0.0, 100.0), (0.0, 400.0, 30.0, 98.0)]] {
            let z = run(&bores);
            assert!(z[0].iter().all(|&v| v == bores[0].3) && z[1].iter().all(|&v| v == bores[1].3));
        }
    }
    #[test]
    fn a_joint_beside_the_other_carriageway_comes_down() {
        // (Washington's 3rd Street Tunnel: an arm from the portal meets the main bore 112 m in, 1.4 m over the other
        // carriageway's floor)
        let bores = [(0.0, 112.0, 0.0, 100.0), (112.0, 600.0, 0.0, 100.0), (0.0, 600.0, 9.0, 98.6)];
        let kept = run(&bores);
        assert_eq!(kept[0].last(), Some(&100.0));
        let z = run_joined(&bores, &[[-1, 0], [0, -1], [-1, -1]]);
        assert_eq!(z[0][0], 100.0);                                     // its portal stays
        assert!((z[0].last().unwrap() - 98.6).abs() < 1e-6 && (z[1][0] - 98.6).abs() < 1e-6, "{:?}", z[1][0]);
        assert!(z[1][..60].iter().all(|v| (v - 98.6).abs() < 0.05));
        let steepest = z.iter().flat_map(|b| b.windows(2).map(|w| (w[1] - w[0]).abs() / 4.0)).fold(0.0, f64::max);
        assert!(steepest <= 0.04, "{steepest}");
    }

    #[test]
    fn a_joint_that_would_make_a_ramp_too_steep_stays() {
        // (two bores that part 2 % each and lie 3.4 to 3.8 m apart at the joint: only part held before it comes down)
        for dj in [3.0, 3.4, 3.6, 3.8, 3.95] {
            let (mut xy, mut z, mut s, mut starts) = (Vec::new(), Vec::new(), Vec::new(), vec![0usize]);
            for (x0, x1, y, at, g) in [(0.0, 160.0, 0.0, 100.0, -0.02), (160.0, 500.0, 0.0, 100.0, -0.02), (0.0, 500.0, 9.0, 100.0 - dj, 0.02)] {
                for i in 0..=((x1 - x0) / 4.0) as usize {
                    let x = x0 + 4.0 * i as f64;
                    xy.extend([x, y]);
                    z.push(at + g * (x - 160.0));
                    s.push(x - x0);
                }
                starts.push(z.len());
            }
            let half = [4.0; 3];
            let r = Row { xy: &xy, s: &s, starts: &starts, half: &half, gap: 3.4, cos_par: 0.9063077870366499, dz_full: 3.0,
                          dz_off: 4.0, ease_m: 120.0, worse_m: 0.3, let_grade: 0.03 };
            let steep = |v: &[f64]| starts.windows(2).flat_map(|w| (w[0]..w[1] - 1).collect::<Vec<_>>())
                .map(|g| (v[g + 1] - v[g]).abs() / 4.0).fold(0.0, f64::max);
            let out = level_joined(&r, &z, &[[-1, 0], [0, -1], [-1, -1]]);
            assert!(steep(&out) <= steep(&level(&r, &z)).max(0.06) + 1e-6, "{dj}: {}", steep(&out));
        }
    }

    #[test]
    fn a_joint_comes_no_further_down_than_a_short_arm_can_follow() {
        let bores = [(0.0, 40.0, 0.0, 100.0), (40.0, 600.0, 0.0, 100.0), (0.0, 600.0, 9.0, 98.0)];
        let z = run_joined(&bores, &[[-1, 0], [0, -1], [-1, -1]]);
        assert!((z[0].last().unwrap() - z[1][0]).abs() < 1e-9);         // one height where they meet
        assert!(z[1][0] >= 100.0 - 0.03 * 40.0 / 1.5 - 1e-9 && z[1][0] < 100.0);
    }
}
