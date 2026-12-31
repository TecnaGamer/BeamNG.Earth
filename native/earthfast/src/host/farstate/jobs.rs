//! Admission for live retexturing. A map can borrow idle capacity, but
//! queued terrain the player has yet to see takes priority over extra work.

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Admission {
    Full,
    Reserved,
    CheckTerrain,
}

pub fn admission(busy: usize, reserved: usize, boost: usize) -> Admission {
    if reserved.checked_mul(boost).is_some_and(|cap| busy >= cap) {
        Admission::Full
    } else if busy < reserved {
        Admission::Reserved
    } else {
        Admission::CheckTerrain
    }
}

pub fn room(builds: usize, busy: usize, limit: usize) -> bool {
    builds < limit.saturating_sub(busy)
}

pub fn next_start(now: f64, per_second: f64, boost: usize) -> Option<f64> {
    let rate = per_second * boost as f64;
    (rate != 0.0).then(|| now + 1.0 / rate)
}

/// Refusals count consecutively from the first failed submission.
pub fn retry_delay(failures: usize, first: f64, ceiling: f64) -> f64 {
    let shift = failures.saturating_sub(1).min(16);
    (first * (1u32 << shift) as f64).min(ceiling)
}

pub fn cancel_waiter(anchor: i64, keep: Option<i64>) -> bool {
    keep != Some(anchor)
}

#[cfg(test)]
mod tests {
    use super::{Admission::*, *};

    #[test]
    fn only_extra_map_jobs_need_a_terrain_count() {
        for boost in 1..=5 {
            for reserved in 0..=4 {
                for busy in 0..=21 {
                    let action = admission(busy, reserved, boost);
                    assert_eq!(action == Full, busy >= reserved * boost);
                    assert_eq!(action == Reserved, busy < reserved);
                    assert_eq!(
                        action == CheckTerrain,
                        busy >= reserved && busy < reserved * boost
                    );
                }
            }
        }
        assert_eq!(admission(usize::MAX, usize::MAX, 2), CheckTerrain);
    }

    #[test]
    fn no_borrowing_at_the_limit() {
        assert!(room(6, 1, 8));
        assert!(!room(7, 1, 8));
        assert!(!room(0, 8, 8));
        assert!(!room(usize::MAX, 2, 8));
    }

    #[test]
    fn interval_and_retry_limits() {
        assert_eq!(next_start(10.125, 20., 4), Some(10.1375));
        assert_eq!(next_start(0., 0., 4), None);
        assert_eq!(
            (1..=7).map(|n| retry_delay(n, 1., 30.)).collect::<Vec<_>>(),
            [1., 2., 4., 8., 16., 30., 30.]
        );
        assert_eq!(retry_delay(usize::MAX, 0.25, 1e6), 16384.);
    }

    #[test]
    fn keep_only_matching_waiters_on_commit() {
        let anchors = [1, -1, 2, 1, 3];
        assert_eq!(
            anchors
                .into_iter()
                .filter(|&a| cancel_waiter(a, Some(1)))
                .collect::<Vec<_>>(),
            [-1, 2, 3]
        );
        assert!(anchors.into_iter().all(|a| cancel_waiter(a, None)));
    }
}
