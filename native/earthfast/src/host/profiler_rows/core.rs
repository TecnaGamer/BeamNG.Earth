//! No assumptions about monotonic clock alignment across processes.
pub fn millis(later: f64, earlier: f64) -> f64 {
    (later - earlier) * 1000.0
}

pub fn live(now: f64, submitted: f64, start: Option<f64>) -> (f64, Option<f64>, f64) {
    let queue_end = start.filter(|&s| s != 0.0).unwrap_or(now);
    (
        millis(now, submitted),
        start.map(|s| millis(now, s)),
        millis(queue_end, submitted),
    )
}

pub fn lost(now: f64, observed: f64) -> Option<f64> {
    (now - observed > 3.0).then_some(now - 2.0)
}

pub fn expired(now: f64, done: f64) -> bool {
    now - done > 1.0
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn deadlines_are_strict() {
        assert!(!expired(3., 2.));
        assert_eq!(lost(4., 1.), None);
        assert_eq!(lost(4.5, 1.), Some(2.5));
        assert!(expired(4.5, 2.5));
    }
    #[test]
    fn start_zero_is_still_a_running_job() {
        assert_eq!(live(2., 1., Some(0.)), (1000., Some(2000.), 1000.));
        assert_eq!(live(2., 1., None), (1000., None, 1000.));
    }
}
