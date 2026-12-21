//! A launcher session can serve an unbounded number of successive restarts.
//! Retain only whether the first start and concurrent readiness wait began.
use std::sync::atomic::{AtomicBool, Ordering};

#[derive(Default)]
pub struct Session {
    started: AtomicBool,
    followed: AtomicBool,
}

impl Session {
    /// Claim a generation before calling out, even if startup raises.
    pub fn first_start(&self) -> bool {
        !self.started.swap(true, Ordering::Relaxed)
    }

    /// A game watcher may invoke its callback more than once. Once it has
    /// claimed readiness, the main thread must not wait again.
    pub fn first_follow(&self) -> bool {
        !self.followed.swap(true, Ordering::Relaxed)
    }
}

pub fn concurrent(game_first: bool, manual: bool, running: bool) -> bool {
    game_first && !manual && !running
}

pub fn telemetry(enabled: bool) -> &'static str {
    if enabled {
        "anonymous, no location: as chosen on the game's welcome page, nothing before that (BNE_TELEMETRY=off turns it off)"
    } else {
        "off"
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn many_generations_take_one_read() {
        let state = Session::default();
        assert!(state.first_start());
        for _ in 0..100_000 {
            assert!(!state.first_start());
        }
        assert!(state.first_follow());
        assert!(!state.first_follow());
        assert!(Session::default().first_start());
    }
    #[test]
    fn concurrent_callbacks_claim_one_wait() {
        let state = Session::default();
        std::thread::scope(|s| {
            let jobs: Vec<_> = (0..8).map(|_| s.spawn(|| state.first_follow())).collect();
            assert_eq!(
                jobs.into_iter()
                    .map(|job| job.join().unwrap())
                    .filter(|v| *v)
                    .count(),
                1
            );
        });
        assert!(!state.first_follow());
    }
    #[test]
    fn concurrent_only_during_game_launch() {
        assert!(concurrent(true, false, false));
        assert!(!concurrent(true, true, false));
        assert!(!concurrent(true, false, true));
        assert!(!concurrent(false, false, false));
    }
    #[test]
    fn telemetry_announces_effective_choice() {
        assert_eq!(telemetry(false), "off");
        assert!(telemetry(true).starts_with("anonymous, no location"));
    }
}
