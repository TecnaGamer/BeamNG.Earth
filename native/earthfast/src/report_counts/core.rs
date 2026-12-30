//! One process instance at a time. Missing counters are zero. A reset can
//! reduce a lifetime total, but must never subtract from another process.
use std::cmp::Ordering;

/// Output order is part of the saved preview and the compact HTTP body.
pub const FIELDS: [(&str, &str); 14] = [
    ("req", "requests"),
    ("mb", "bytes"),
    ("ok", "s2xx"),
    ("e4xx", "s4xx"),
    ("e404", "s404"),
    ("e429", "s429"),
    ("e5xx", "s5xx"),
    ("err", "errors"),
    ("retry", "retries"),
    ("deferred", "deferred"),
    ("waited", "waited"),
    ("waitMs", "wait_ms"),
    ("limitFail", "limit_fail"),
    ("budget", "budget"),
];

/// Most counters fit in i64, including a damaged negative reading. Return
/// the unsigned difference so the full interval from MIN to MAX fits.
pub fn gain(now: i64, last: i64) -> u64 {
    if now > last {
        now.abs_diff(last)
    } else {
        0
    }
}

/// Keep the input order when everything fits. Otherwise reserve the last
/// slot for the remainder, breaking ties by ascending key. Only the visible
/// prefix needs to be sorted. No two keys in a snapshot are equal.
pub fn partition<T>(
    rows: &mut [T],
    limit: usize,
    mut compare: impl FnMut(&T, &T) -> Ordering,
) -> usize {
    if rows.len() <= limit {
        return rows.len();
    }
    let keep = limit.saturating_sub(1);
    rows.select_nth_unstable_by(keep, &mut compare);
    rows[..keep].sort_unstable_by(compare);
    keep
}

/// Keys are unique. Even usize::MAX counts of u64::MAX fit in u128.
pub fn rank(rows: &mut [(String, u64)], limit: usize) -> (usize, u128) {
    let keep = partition(rows, limit, |a, b| {
        b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0))
    });
    (keep, rows[keep..].iter().map(|row| u128::from(row.1)).sum())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn equal_counts_and_wide_tail() {
        let mut rows = ["雪", "a", "á", "e"].map(|key| (key.to_owned(), u64::MAX));
        assert_eq!(rank(&mut rows, 3), (2, 2 * u128::from(u64::MAX)));
        assert_eq!((&*rows[0].0, &*rows[1].0), ("a", "e"));
    }

    #[test]
    fn resets_and_overlapping_processes() {
        assert_eq!(gain(3, 7) + gain(22, 15), 7);
        assert_eq!(gain(0, 0), 0);
        assert_eq!(gain(i64::MAX, i64::MIN), u64::MAX);
    }

    #[test]
    fn wire_names_are_unique() {
        for (i, (key, source)) in FIELDS.iter().enumerate() {
            assert!(!FIELDS[..i].iter().any(|(k, s)| k == key || s == source));
        }
    }

    #[test]
    fn prefix_agrees_with_full_sort_even_at_the_cut() {
        let order =
            |a: &(usize, usize), b: &(usize, usize)| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0));
        for n in [0, 1, 2, 63, 64, 65, 99, 512, 4097] {
            for limit in [1, 2, 64] {
                let mut rows: Vec<_> = (0..n).rev().map(|k| (k, (k * 13 + 5) % 17)).collect();
                let mut expected = rows.clone();
                let keep = partition(&mut rows, limit, order);
                if n > limit {
                    expected.sort_by(order);
                    assert_eq!(keep, limit - 1);
                } else {
                    assert_eq!(keep, n);
                }
                assert_eq!(rows[..keep], expected[..keep]);
                let sum = |v: &[(usize, usize)]| v.iter().map(|r| r.1).sum::<usize>();
                assert_eq!(sum(&rows[keep..]), sum(&expected[keep..]));
            }
        }
    }
}
