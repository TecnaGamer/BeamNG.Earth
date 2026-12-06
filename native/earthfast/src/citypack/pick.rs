//! Hashed picks: one of a list, a weighted one, and which variant each floor takes.
use crate::citypack::hash::{h01, py_sum, Key};

pub fn pick<'a, T>(items: &'a [T], seed: f64, key: &str) -> &'a T {
    &items[((h01(seed, &[Key::S(key)]) * items.len() as f64) as usize).min(items.len() - 1)]
}

/// `pairs` in the caller's order (a mix's in key order).
pub fn weighted<'a, T>(pairs: &'a [(T, f64)], seed: f64, key: &str) -> &'a T {
    let mut x = h01(seed, &[Key::S(key)]) * py_sum(pairs.iter().map(|p| p.1));
    for (v, w) in pairs {
        x -= w;
        if x < 0.0 {
            return v;
        }
    }
    &pairs[pairs.len() - 1].0
}

/// Which of n variants each floor 0..floors-1 takes: never the same on more than 2 consecutive floors (from `start`).
pub fn floor_variants(seed: f64, n: usize, floors: usize, key: &str, start: usize) -> Vec<usize> {
    let mut out = vec![0usize; floors];
    if n < 2 {
        return out;
    }
    for f in start..floors {
        let fk = Key::I(f as i64);
        let mut i = ((h01(seed, &[Key::S(key), fk]) * n as f64) as usize).min(n - 1);
        if f - start >= 2 && out[f - 1] == i && out[f - 2] == i {
            let others: Vec<usize> = (0..n).filter(|j| *j != i).collect();
            let r = h01(seed, &[Key::S(key), fk, Key::S("again")]);
            i = others[((r * others.len() as f64) as usize).min(others.len() - 1)];
        }
        out[f] = i;
    }
    out
}
