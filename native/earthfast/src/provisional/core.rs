//! Provisional terrain policy. All time values use seconds.
pub fn remaining(grace: bool, delay: f64, elapsed: f64) -> f64 {
    if grace {
        (delay - elapsed).max(0.)
    } else {
        0.
    }
}

pub fn stages(sent: f64, started: f64, finished: f64, received: f64) -> (f64, f64, f64) {
    (
        (started - sent).max(0.),
        (finished - started).max(0.),
        (received - finished).max(0.),
    )
}

pub fn early_photo(detail: bool, imagery: bool, speed_limit: Option<(f64, f64)>) -> bool {
    detail && imagery && speed_limit.is_none_or(|(speed, limit)| speed < limit)
}

pub fn cache_photo(nonempty: bool, size: usize, keep: usize) -> (bool, bool) {
    (nonempty, nonempty && size >= keep)
}

pub fn needs_refresh(roads_missing: bool, surface_missing: bool) -> bool {
    roads_missing || surface_missing
}

pub fn retire(other_anchor: bool, age: f64, max_age: f64) -> bool {
    other_anchor || age > max_age
}

pub fn candidate(refreshed: bool, current: bool, last: bool) -> bool {
    !refreshed && (current || last)
}

// Repainting can replace a private revision while a cached stand-in is
// still available for another request. Only retire the unreferenced files.
pub fn obsolete(mut files: Vec<String>, cached: &[String]) -> Vec<String> {
    files.retain(|name| !cached.contains(name));
    files.sort_unstable();
    files
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn charge_elapsed_once() {
        assert_eq!(remaining(false, 7., 1.), 0.);
        assert_eq!(remaining(true, 7., 1.), 6.);
        assert_eq!(remaining(true, 7., 8.), 0.);
        assert_eq!(stages(7., 6., 9., 8.), (0., 3., 0.));
    }
    #[test]
    fn photo_limits() {
        assert!(early_photo(true, true, None));
        assert!(!early_photo(true, true, Some((150., 150.))));
        assert!(!early_photo(false, true, None));
        assert_eq!(cache_photo(false, 256, 256), (false, false));
        assert_eq!(cache_photo(true, 256, 256), (true, true));
        assert_eq!(cache_photo(true, 255, 256), (true, false));
    }
    #[test]
    fn repaint_once_at_deadline() {
        assert!(needs_refresh(false, true));
        assert!(!retire(false, 600., 600.));
        assert!(retire(true, 0., 600.));
        assert!(candidate(false, true, false));
        assert!(candidate(false, false, true));
        assert!(!candidate(true, true, true));
        assert_eq!(
            obsolete(vec!["b".into(), "c".into(), "a".into()], &["b".into()]),
            ["a", "c"]
        );
    }
}
