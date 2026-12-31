//! Per-pass resource decisions for the far terrain stream. A completed
//! cache hit consumes no worker, even if its future is still tracked.

#[derive(Debug, Copy, Clone, PartialEq, Eq)]
pub enum Pick {
    Full,
    Any,
    PreferUngraded,
}

pub struct Workers {
    free: usize,
    graded: usize,
}

impl Workers {
    pub fn new(workers: usize, graded_limit: usize) -> Self {
        Self {
            free: workers,
            graded: graded_limit,
        }
    }

    pub fn observe(&mut self, graded: bool, done: bool) {
        if !done {
            self.free = self.free.saturating_sub(1);
            if graded {
                self.graded = self.graded.saturating_sub(1);
            }
        }
    }

    /// When only graded tiles remain they can fill otherwise idle slots.
    pub fn pick(&self) -> Pick {
        if self.free == 0 {
            Pick::Full
        } else if self.graded == 0 {
            Pick::PreferUngraded
        } else {
            Pick::Any
        }
    }
}

pub struct Lookahead {
    soon: usize,
    spare: i64,
    soon_delay: f64,
    spare_delay: f64,
}

impl Lookahead {
    pub fn new(soon: usize, spare: i64, soon_delay: f64, spare_delay: f64) -> Self {
        Self {
            soon,
            spare,
            soon_delay,
            spare_delay,
        }
    }

    /// Positions count even cached tiles. Only actual speculative requests
    /// use the per-pass allowance.
    pub fn priority(&self, index: usize) -> Option<bool> {
        if index < self.soon {
            Some(true)
        } else if self.spare > 0 {
            Some(false)
        } else {
            None
        }
    }

    pub fn claim(&mut self, index: usize, now: f64, last: Option<f64>) -> Option<bool> {
        let soon = self.priority(index)?;
        let delay = if soon {
            self.soon_delay
        } else {
            self.spare_delay
        };
        if now - last.unwrap_or(-1e9) >= delay {
            if !soon {
                self.spare -= 1;
            }
            Some(soon)
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ready_and_ungraded_work() {
        let mut w = Workers::new(3, 1);
        w.observe(true, true);
        w.observe(false, false);
        assert_eq!(w.pick(), Pick::Any);
        w.observe(true, false);
        assert_eq!(w.pick(), Pick::PreferUngraded);
        w.observe(true, false);
        assert_eq!(w.pick(), Pick::Full);
    }

    #[test]
    fn lowered_limits_can_already_be_exceeded() {
        let mut w = Workers::new(1, 0);
        assert_eq!(w.pick(), Pick::PreferUngraded);
        for _ in 0..3 {
            w.observe(true, false);
        }
        assert_eq!(w.pick(), Pick::Full);
        assert_eq!(Workers::new(0, 0).pick(), Pick::Full);
    }

    #[test]
    fn spare_is_spent_only_after_a_claim() {
        let mut p = Lookahead::new(2, 1, 3., 5.);
        assert_eq!(p.claim(1, 10., Some(7.)), Some(true));
        assert_eq!(p.claim(2, 10., Some(6.)), None);
        assert_eq!(p.claim(3, 10., Some(5.)), Some(false));
        assert_eq!(p.priority(4), None);
        assert_eq!(p.claim(4, 10., None), None);
    }

    #[test]
    fn invalid_clock_and_disabled_spares() {
        let mut p = Lookahead::new(2, -1, 0., 0.);
        assert_eq!(p.claim(0, f64::NAN, None), None);
        assert_eq!(p.claim(1, 1., None), Some(true));
        assert_eq!(p.priority(2), None);
    }
}
