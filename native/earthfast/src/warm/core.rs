//! Scheduling for background imagery. Indices refer to one insertion-ordered
//! snapshot. Frames, fetches, cache lookups and notifications stay with the host.

use std::cmp::Ordering;

pub fn nearest_first(priorities: &[f64]) -> Vec<usize> {
    let mut indices: Vec<_> = (0..priorities.len()).collect();
    if priorities.iter().any(|v| v.is_nan()) {
        // A non-comparable distance wins only when first in the remaining
        // snapshot, matching successive first-minimum selections.
        let mut order = Vec::with_capacity(indices.len());
        while !indices.is_empty() {
            let mut best = 0;
            for i in 1..indices.len() {
                if priorities[indices[i]] < priorities[indices[best]] {
                    best = i;
                }
            }
            order.push(indices.remove(best));
        }
        return order;
    }
    indices.sort_unstable_by(|&a, &b| {
        priorities[a]
            .partial_cmp(&priorities[b])
            .unwrap()
            .then(a.cmp(&b))
    });
    indices
}

pub fn evict(priorities: &[f64], keep: usize) -> Vec<usize> {
    if priorities.len() <= keep {
        return Vec::new();
    }
    // A single insertion into a full queue discards the last equal maximum.
    if priorities.len() - keep == 1 {
        return priorities
            .iter()
            .enumerate()
            .max_by(|(_, a), (_, b)| a.partial_cmp(b).unwrap_or(Ordering::Equal))
            .map(|(i, _)| i)
            .into_iter()
            .collect();
    }
    nearest_first(priorities).split_off(keep)
}

pub type Failure = (usize, f64);

pub fn failed(
    now: f64,
    previous: usize,
    deferred: bool,
    unavailable: bool,
    delays: &[f64],
    defer: f64,
    host_retry: f64,
) -> (Option<f64>, Option<Failure>) {
    if deferred {
        return (Some(now + defer), None);
    }
    let host = unavailable.then_some(now + host_retry);
    let count = previous.saturating_add(1);
    let delay = delays.get(previous).or_else(|| delays.last());
    (host, delay.map(|d| (count, now + d)))
}

pub fn not_before(now: f64, host: f64, failure: Option<Failure>, limit: usize) -> Option<f64> {
    let mut at = host;
    if let Some((count, until)) = failure {
        if count >= limit && until > now {
            return Some(f64::INFINITY);
        }
        if until > at {
            at = until;
        }
    }
    (at > now).then_some(at)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn equal_distances_keep_insertion_order() {
        let p = [4., 0., -0., 4., 1.];
        assert_eq!(nearest_first(&p), [1, 2, 4, 0, 3]);
        assert_eq!(evict(&p, 4), [3]);
        assert_eq!(evict(&p, 2), [4, 0, 3]);
        assert!(evict(&[], 0).is_empty());
        assert_eq!(nearest_first(&[4., f64::NAN, 1.]), [2, 0, 1]);
    }

    #[test]
    fn single_insert_matches_full_sort() {
        for n in 1..=401 {
            let p: Vec<_> = (0..n).map(|i| (i * 17 % 31) as f64).collect();
            assert_eq!(evict(&p, n - 1), nearest_first(&p)[n - 1..]);
        }
    }

    #[test]
    fn deferral_does_not_consume_a_retry() {
        let fail = |n, d, u| failed(7., n, d, u, &[30., 120., 600.], 5., 120.);
        assert_eq!(fail(2, true, true), (Some(12.), None));
        assert_eq!(fail(0, false, true), (Some(127.), Some((1, 37.))));
        assert_eq!(fail(4, false, false), (None, Some((5, 607.))));
    }

    #[test]
    fn exhaustion_is_temporary_and_expires_at_equality() {
        assert_eq!(not_before(2., 4., Some((3, 3.)), 3), Some(f64::INFINITY));
        assert_eq!(not_before(3., 4., Some((3, 3.)), 3), Some(4.));
        assert_eq!(not_before(4., 4., Some((3, 3.)), 3), None);
        assert_eq!(not_before(4., 3., Some((2, 5.)), 3), Some(5.));
        assert_eq!(not_before(4., 0., None, 3), None);
    }
}
