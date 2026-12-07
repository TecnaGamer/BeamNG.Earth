//! A neighbourhood's era, materials and floors weigh a zone's archetype mix.
use crate::citypack::hash::py_sum;
use crate::citypack::tables::{Mix, Tables, ZoneProps};

/// The share of range a (inclusive) that lies inside range b.
fn overlap(a: [i64; 2], b: [i64; 2]) -> f64 {
    let (lo, hi) = (a[0].max(b[0]), a[1].min(b[1]));
    (((hi - lo + 1) as f64) / ((a[1] - a[0] + 1) as f64)).max(0.0)
}

pub fn weight(t: &Tables, name: &str, nb: &ZoneProps) -> f64 {
    let mut w = 1.0;
    if let Some(tr) = t.traits.get(name) {
        if let Some(era) = nb.era {
            w *= 0.1 + 0.9 * overlap(tr.era, era);
        }
        if let Some(mats) = nb.materials.as_ref().filter(|m| !m.is_empty()) {
            let ranks: Vec<f64> = (0..mats.len()).map(|i| 1.0 / (1u64 << i) as f64).collect();
            let fit = py_sum(ranks.iter().zip(mats).map(|(r, m)| r * tr.materials.get(m).copied().unwrap_or(0.0))) / py_sum(ranks.iter().copied());
            w *= 0.2 + 0.8 * fit;
        }
    }
    if let (Some(fl), Some(a)) = (nb.floors, t.archetypes.get(name)) {
        w *= 0.2 + 0.8 * overlap(a.floors, fl);
    }
    w
}

/// mix reweighed by the neighbourhood (a single-archetype mix stays as it is).
pub fn weigh(t: &Tables, mix: &Mix, nb: Option<&ZoneProps>) -> Mix {
    match nb {
        Some(nb) if mix.len() >= 2 => mix.iter().map(|(k, v)| (k.clone(), v * weight(t, k, nb))).collect(),
        _ => mix.clone(),
    }
}
