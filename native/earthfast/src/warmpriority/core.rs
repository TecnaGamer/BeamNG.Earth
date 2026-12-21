//! Cell order for physics-block and bridge-lane prefetch. Keep input order
//! in every tie. The hash tables provide membership or rank only.
use std::collections::{HashMap, HashSet};
pub type Key = (i64, i64, i64);

pub fn promote(keys: &[Key], own: usize, first: &[Key]) -> Option<Vec<usize>> {
    let mut rank = HashMap::new();
    for &cell in first {
        let n = rank.len();
        rank.entry(cell).or_insert(n);
    }
    let mut front = Vec::new();
    let mut remaining = Vec::new();
    for (i, key) in keys.iter().enumerate().skip(own) {
        if let Some(&r) = rank.get(key) {
            front.push((r, i))
        } else {
            remaining.push(i)
        }
    }
    if front.is_empty() {
        return None;
    }
    front.sort_unstable();
    Some(
        (0..own)
            .chain(front.into_iter().map(|(_, i)| i))
            .chain(remaining)
            .collect(),
    )
}

pub fn steps(speed: f64, seconds: &[f64], minimum: &[f64]) -> Vec<f64> {
    seconds
        .iter()
        .zip(minimum)
        .map(|(&t, &d)| if speed > 1.0 { t.max(d / speed) } else { t })
        .collect()
}

pub fn gather<E>(
    points: &[(f64, f64)],
    xy: (f64, f64),
    reach: f64,
    around: f64,
    mut cells: impl FnMut(f64, f64, f64) -> Result<Vec<Key>, E>,
    mut distance: impl FnMut(Key) -> Result<f64, E>,
) -> Result<(Vec<Key>, usize), E> {
    let mut seen = HashSet::new();
    let mut keys = Vec::new();
    let mut own = 0;
    for (i, (x, y, r)) in points
        .iter()
        .map(|&(x, y)| (x, y, reach))
        .chain([(xy.0, xy.1, around)])
        .enumerate()
    {
        let mut near = cells(x, y, r)?;
        if r == around {
            let mut ring = Vec::with_capacity(near.len());
            for key in near {
                ring.push((distance(key)?, key));
            }
            ring.sort_by(|a, b| a.0.total_cmp(&b.0));
            near = ring.into_iter().map(|(_, k)| k).collect();
        }
        for k in near {
            if seen.insert(k) {
                keys.push(k);
            }
        }
        if i == 0 {
            own = keys.len()
        }
    }
    Ok((keys, own))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn keep_owned_and_preserve_duplicates() {
        let (a, b, c) = ((14, 1, 2), (14, 2, 2), (14, 3, 2));
        assert_eq!(
            promote(&[a, b, c, b, c], 1, &[c, c, a]),
            Some(vec![0, 2, 4, 1, 3])
        );
        assert_eq!(promote(&[a, b, c], 1, &[a]), None);
    }
    #[test]
    fn ring_ties_keep_input_order() {
        let (a, b, c) = ((14, 1, 2), (14, 2, 2), (14, 3, 2));
        let got = gather(
            &[(0., 1.)],
            (0., 1.),
            1.,
            2.,
            |_, _, r| Ok::<_, ()>(if r == 1. { vec![a, a] } else { vec![c, b, a] }),
            |_| Ok(2.),
        )
        .unwrap();
        assert_eq!(got, (vec![a, c, b], 1));
        assert_eq!(steps(1., &[1., 2.], &[4., 6.]), vec![1., 2.]);
    }
}
