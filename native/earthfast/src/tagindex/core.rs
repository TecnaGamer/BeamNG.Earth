/// Only the ordinary decimal spelling. The Python protocol handles Unicode,
/// subclasses, arbitrary precision and the interpreter's digit limit.
pub(super) fn wa_decimal(text: &str) -> Option<i64> {
    if text.is_empty() || text.len() > 19 || !text.as_bytes().iter().all(u8::is_ascii_digit) {
        return None;
    }
    text.parse().ok()
}

// Use the same midpoint sequence as NumPy's left insertion search.
// _load_idx accepts a sidecar with non-monotonic IDs. Rust partition_point
// requires partitioned input to return a meaningful index.
fn wa_left(ids: &[i64], key: i64, mut lo: usize, mut hi: usize) -> usize {
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        if ids[mid] < key {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    lo
}

pub(super) fn wa_row(ids: &[i64], rows: &[i32], key: i64) -> Option<i32> {
    let i = wa_left(ids, key, 0, ids.len());
    if ids.get(i) == Some(&key) {
        rows.get(i).copied()
    } else {
        None
    }
}

pub(super) fn wa_many(ids: &[i64], rows: &[i32], keys: &[i64]) -> Vec<Option<i32>> {
    // In a vector search NumPy reuses the last insertion position as a
    // lower bound for increasing keys, or an inclusive upper bound otherwise.
    let mut previous = i64::MAX;
    let mut pos = ids.len();
    let mut out = Vec::with_capacity(keys.len());
    for &key in keys {
        let (lo, hi) = if previous < key {
            (pos, ids.len())
        } else {
            (0, (pos + 1).min(ids.len()))
        };
        pos = wa_left(ids, key, lo, hi);
        out.push(if ids.get(pos) == Some(&key) {
            rows.get(pos).copied()
        } else {
            None
        });
        previous = key;
    }
    out
}

#[cfg(test)]
mod wa_tests {
    use super::*;
    #[test]
    fn accepts_only_short_unsigned_decimal_ids_that_fit() {
        assert_eq!(wa_decimal("00019"), Some(19));
        assert_eq!(wa_decimal("9223372036854775807"), Some(i64::MAX));
        for exceptional in [
            "",
            "١٢",
            "1e2",
            "-2",
            "+1",
            "9223372036854775808",
            "00000000000000000000",
        ] {
            assert_eq!(wa_decimal(exceptional), None);
        }
    }
    #[test]
    fn first_duplicate_and_missing_ids() {
        let ids = [-2, 7, 7, i64::MAX];
        let rows = [2, 1, 0, 3];
        for key in [-3, -2, 0, 7, 8, i64::MAX] {
            assert_eq!(
                wa_row(&ids, &rows, key),
                ids.iter().position(|&x| x == key).map(|i| rows[i])
            );
        }
        assert_eq!(wa_row(&[], &[], 0), None);
    }
}

#[cfg(test)]
mod wa_sidecar_tests {
    use super::*;
    #[test]
    fn preserve_scalar_and_vector_searches_on_bad_sidecar_order() {
        assert_eq!(wa_row(&[1, 2, 3, 5, 4], &[0, 1, 2, 3, 4], 5), None);
        let ids = [1, 3, 2];
        let rows = [0, 1, 2];
        assert_eq!(wa_row(&ids, &rows, 3), Some(1));
        assert_eq!(wa_many(&ids, &rows, &[1, 2, 3]), [Some(0), None, None]);
        assert_eq!(
            wa_many(&ids, &rows, &[3, 1, 1]),
            [Some(1), Some(0), Some(0)]
        );
    }
}

// Delta sums have the same wraparound as a NumPy int64 cumulative sum.
pub(super) fn ru_push(rows: &mut Vec<(i64, i32)>, start: usize, value: i32, delta: i64) {
    let previous = if rows.len() == start {
        0
    } else {
        rows[rows.len() - 1].0
    };
    rows.push((previous.wrapping_add(delta), value));
}

pub(super) fn ru_order(rows: &mut [(i64, i32)]) {
    // Each source list is appended at once in value order. Sorting equal IDs by
    // value index is equivalent to a stable sort by ID. Exact ties are identical.
    rows.sort_unstable();
}

pub(super) fn ru_find(ids: &[i64], wanted: i64) -> Option<usize> {
    let i = ids.partition_point(|&id| id < wanted);
    (ids.get(i) == Some(&wanted)).then_some(i)
}

#[cfg(test)]
mod ru_tests {
    use super::*;
    #[test]
    fn ties_follow_source_order_even_when_a_list_contains_duplicates() {
        let mut rows = Vec::new();
        for (value, deltas) in [(0, [21, 0, -2]), (1, [19, 2, 0])] {
            let first = rows.len();
            for d in deltas {
                ru_push(&mut rows, first, value, d);
            }
        }
        ru_order(&mut rows);
        assert_eq!(rows, [(19, 0), (19, 1), (21, 0), (21, 0), (21, 1), (21, 1)]);
        let ids = rows.iter().map(|r| r.0).collect::<Vec<_>>();
        assert_eq!(ru_find(&ids, 21), Some(2));
        assert_eq!(ru_find(&ids, 20), None);
        assert_eq!(ru_find(&ids, 22), None);
        assert_eq!(ru_find(&[], 0), None);
    }
    #[test]
    fn sums_wrap_across_both_int64_endpoints() {
        let mut rows = Vec::new();
        for d in [i64::MAX, 1, -1] {
            ru_push(&mut rows, 0, 0, d);
        }
        assert_eq!(rows, [(i64::MAX, 0), (i64::MIN, 0), (i64::MAX, 0)]);
    }
}

// The shard table uses signed delta IDs. Match scalar searchsorted(side="left")
// even if malformed deltas leave the array out of order.
pub(super) fn xs_first(ids: &[i64], way: i64) -> Option<usize> {
    let (mut lo, mut hi) = (0, ids.len());
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        if ids[mid] < way {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    (ids.get(lo) == Some(&way)).then_some(lo)
}

#[cfg(test)]
mod xs_tests {
    use super::xs_first;

    #[test]
    fn first_duplicate_and_limits() {
        let ids = [i64::MIN, -1, -1, 0, 42, 42, i64::MAX];
        assert_eq!(xs_first(&ids, -1), Some(1));
        assert_eq!(xs_first(&ids, 42), Some(4));
        assert_eq!(xs_first(&ids, i64::MIN), Some(0));
        assert_eq!(xs_first(&ids, i64::MAX), Some(6));
        assert_eq!(xs_first(&[], 0), None);
        assert_eq!(xs_first(&ids, 43), None);
    }

    #[test]
    fn malformed_rows_are_never_resorted() {
        assert_eq!(xs_first(&[9, 8, 7, 6, 5], 7), None);
        assert_eq!(xs_first(&[42, 21, 56], 56), Some(2));
    }
}
