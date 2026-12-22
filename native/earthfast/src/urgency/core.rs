//! Hold new background jobs while a requested block still needs its photo.
//! In-flight work is unaffected. Every waiter gets its own deadline, even
//! when urgent jobs overlap continuously.
use std::sync::{Condvar, Mutex};
use std::time::{Duration, Instant};

pub const MAX_HOLD_S: f64 = 3.0;

#[derive(Default)]
struct State {
    active: usize,
    held_s: f64,
}

pub struct Gate {
    pub enabled: bool,
    state: Mutex<State>,
    idle: Condvar,
}

impl Gate {
    pub fn new(enabled: bool) -> Self {
        Self {
            enabled,
            state: Mutex::default(),
            idle: Condvar::new(),
        }
    }

    pub fn busy(&self) -> bool {
        self.state.lock().unwrap().active > 0
    }

    pub fn held_s(&self) -> f64 {
        self.state.lock().unwrap().held_s
    }

    pub(super) fn enter(&self) {
        self.state.lock().unwrap().active += 1;
    }

    pub(super) fn leave(&self) {
        let mut state = self.state.lock().unwrap();
        if state.active > 0 {
            state.active -= 1;
            if state.active == 0 {
                drop(state);
                self.idle.notify_all();
            }
        }
    }

    pub fn wait_turn(&self, limit: Duration) -> f64 {
        if !self.enabled {
            return 0.0;
        }
        let mut state = self.state.lock().unwrap();
        if state.active == 0 {
            return 0.0;
        }
        let start = Instant::now();
        while state.active != 0 {
            let remaining = limit.saturating_sub(start.elapsed());
            if remaining.is_zero() {
                break;
            }
            state = self.idle.wait_timeout(state, remaining).unwrap().0;
        }
        let elapsed = start.elapsed().as_secs_f64();
        state.held_s += elapsed;
        elapsed
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{sync::mpsc, thread};

    #[test]
    fn disabled_still_tracks_urgent_work() {
        let gate = Gate::new(false);
        gate.enter();
        assert!(gate.busy());
        assert_eq!(gate.wait_turn(Duration::from_secs(2)), 0.);
        assert_eq!(gate.held_s(), 0.);
        gate.leave();
        assert!(!gate.busy());
    }

    #[test]
    fn only_last_exit_releases_waiters() {
        let gate = Gate::new(true);
        gate.enter();
        gate.enter();
        thread::scope(|scope| {
            let (tx, rx) = mpsc::channel();
            for _ in 0..4 {
                let tx = tx.clone();
                let g = &gate;
                scope.spawn(move || {
                    tx.send(None).unwrap();
                    tx.send(Some(g.wait_turn(Duration::from_secs(5)))).unwrap();
                });
            }
            for _ in 0..4 {
                assert_eq!(rx.recv().unwrap(), None);
            }
            gate.leave();
            assert!(gate.busy());
            assert!(rx.recv_timeout(Duration::from_millis(25)).is_err());
            gate.leave();
            let mut total = 0.;
            for _ in 0..4 {
                total += rx.recv_timeout(Duration::from_secs(2)).unwrap().unwrap();
            }
            assert!((gate.held_s() - total).abs() < 1e-9);
        });
        assert_eq!(gate.wait_turn(Duration::from_secs(1)), 0.);
    }

    #[test]
    fn timeout_does_not_release_urgent_work() {
        let gate = Gate::new(true);
        gate.enter();
        let limit = Duration::from_millis(10);
        let elapsed = gate.wait_turn(limit);
        assert!(elapsed >= limit.as_secs_f64());
        assert_eq!(gate.held_s(), elapsed);
        assert!(gate.busy());
        gate.leave();
        assert!(!gate.busy());
    }
}
