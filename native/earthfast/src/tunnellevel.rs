//! (BNE_ROADSYS=surface) Dry tunnel bores side by side in one tube at one floor (GitHub #1535: the Milchbucktunnel's two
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

#[cfg(test)]
mod tests {
    use super::*;

    /// Straight bores along x: (x0, x1, y, its flat floor), samples 4 m apart; the levelled floors per bore.
    fn run(bores: &[(f64, f64, f64, f64)]) -> Vec<Vec<f64>> {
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
        let out = level(&r, &z);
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
}
