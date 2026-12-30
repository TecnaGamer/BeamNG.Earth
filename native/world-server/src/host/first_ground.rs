//! Admission while the first graded block is pending. The caller owns the
//! clock, current players, sampled CPU counters and the queue lock.
use std::collections::HashSet;

pub const GROUND_MAX_S: f64 = 45.0;
pub const FAR_AFTER_S: f64 = 15.0;
pub const POLL_S: f64 = 0.25;
pub const SAMPLE_S: f64 = 0.5;
pub const IDLE_GROW: f64 = 0.75;
pub const IDLE_SHRINK: f64 = 0.25;
pub const RESERVE: usize = 3;
pub const COARSE_SLOTS: usize = 1;

pub fn enabled(value: &str) -> bool {
    !matches!(value, "off" | "0" | "no" | "false")
}
pub fn wanted(on: bool, provisional: bool, purpose: Option<&str>) -> bool {
    on && provisional && purpose != Some("resync")
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Free,
    Waiting,
    Tail,
}
impl Phase {
    /// None retires this hold before querying whether its player is alone.
    /// Commit the returned phase only for an applicable hold. An ungraded
    /// block takes precedence over any number of post-ground tails.
    pub fn including(self, start: f64, ground: Option<f64>, now: f64, near: bool) -> Option<Self> {
        let limit = start + GROUND_MAX_S;
        let end = ground.map_or(limit, |t| if t > limit { limit } else { t });
        if now >= end + FAR_AFTER_S {
            None
        } else if ground.is_none() && now < end {
            Some(Self::Waiting)
        } else if !near && self == Self::Free {
            Some(Self::Tail)
        } else {
            Some(self)
        }
    }
}

pub fn idle_threads(now: f64, last: f64, total: f64, previous: f64) -> Option<f64> {
    let elapsed = now - last;
    if elapsed <= 0.05 {
        None
    } else {
        Some(((total - previous) / elapsed).max(0.0))
    }
}

pub fn sample_due(now: f64, last: Option<f64>) -> bool {
    !last.is_some_and(|t| now - t < SAMPLE_S)
}

/// Only growth needs a fresh thread count. Do not read it speculatively.
pub fn adjustment(idle: f64, bonus: usize) -> (usize, bool) {
    if idle >= IDLE_GROW {
        (bonus.saturating_add((idle + 0.25) as usize), true)
    } else if idle < IDLE_SHRINK {
        (bonus.saturating_sub(1), false)
    } else {
        (bonus, false)
    }
}
pub fn capacity(threads: i64) -> usize {
    threads.max(1) as usize
}

pub struct Slots {
    pub near: usize,
    pub far: usize,
    pub coarse: usize,
    pub waiting_near: usize,
    pub bonus: usize,
}
impl Slots {
    pub fn admits(&self, phase: Phase, kind: &str, threads: i64) -> bool {
        if phase == Phase::Free || (kind == "coarse" && self.coarse < COARSE_SLOTS) {
            return true;
        }
        let n = capacity(threads);
        let distant = self.far.saturating_add(self.coarse);
        if phase == Phase::Waiting {
            let slots = n.saturating_sub(RESERVE).max(1).saturating_add(self.bonus);
            // Already running distant jobs never displace a near job.
            if kind == "near" {
                self.near < slots
            } else {
                self.waiting_near == 0 && self.near.saturating_add(distant) < slots
            }
        } else {
            // Near jobs still waking when the ground arrived count too.
            let remaining = n
                .saturating_sub(1)
                .saturating_sub(self.near)
                .saturating_sub(self.waiting_near);
            distant < remaining.max(1).saturating_add(self.bonus)
        }
    }
}

/// Positions, so the host can forward original keys (including duplicates).
pub fn warm_indices(cells: &[Vec<i64>], keys: &[Vec<i64>]) -> Vec<usize> {
    let allowed: HashSet<_> = cells.iter().collect();
    keys.iter()
        .enumerate()
        .filter_map(|(i, k)| allowed.contains(k).then_some(i))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::{Phase::*, *};
    #[test]
    fn resync_never_waits() {
        assert!(wanted(enabled("on"), true, None));
        assert!(!wanted(true, true, Some("resync")));
        assert!(!wanted(enabled("no"), true, None));
    }
    #[test]
    fn timeout_and_late_ground() {
        assert_eq!(Free.including(1., None, 45.99, true), Some(Waiting));
        assert_eq!(Free.including(1., None, 46., true), Some(Free));
        assert_eq!(Free.including(1., None, 46., false), Some(Tail));
        assert_eq!(Free.including(1., Some(52.), 61., false), None);
        assert_eq!(Free.including(1., Some(2.), 17., false), None);
    }
    #[test]
    fn overlapping_requests() {
        assert_eq!(Tail.including(1., None, 5., false), Some(Waiting));
        assert_eq!(Waiting.including(1., Some(4.), 5., false), Some(Waiting));
    }
    #[test]
    fn idle_boundaries() {
        assert_eq!(idle_threads(0.05, 0., 3., 2.), None);
        assert_eq!(idle_threads(1., 0., 1., 2.), Some(0.));
        assert!(sample_due(1., Some(0.5)));
        assert_eq!(adjustment(0.25, 1), (1, false));
        assert_eq!(adjustment(0.24, 1), (0, false));
        assert_eq!(adjustment(1.75, 1), (3, true));
    }
    #[test]
    fn jobs_do_not_starve_the_cover() {
        let mut s = Slots {
            near: 0,
            far: 4,
            coarse: 0,
            waiting_near: 1,
            bonus: 0,
        };
        assert!(s.admits(Waiting, "near", 0));
        assert!(!s.admits(Waiting, "far", 16));
        assert!(s.admits(Waiting, "coarse", 1));
        s.coarse = 1;
        assert!(!s.admits(Waiting, "coarse", 1));
    }
    #[test]
    fn leave_room_for_waking_jobs() {
        let mut s = Slots {
            near: 1,
            far: 1,
            coarse: 0,
            waiting_near: 1,
            bonus: 0,
        };
        assert!(!s.admits(Tail, "far", 4));
        s.bonus = 1;
        assert!(s.admits(Tail, "far", 4));
    }
    #[test]
    fn preserve_key_order() {
        assert_eq!(
            warm_indices(&[vec![1], vec![2]], &[vec![2], vec![], vec![1], vec![2]]),
            vec![0, 2, 3]
        );
    }
}
