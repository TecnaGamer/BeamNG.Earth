//! Decisions between pose service calls. A service can change the next snapshot.
#[path = "trackers/pose.rs"]
pub mod trackers;

pub fn fast(speed: f64, now: f64, last: f64, threshold: f64, keep: f64) -> (bool, bool) {
    let record = speed > threshold;
    let previous = if record { now } else { last };
    (record, now - previous < keep)
}

pub fn hold(holding: bool, split: bool, elapsed: f64, calm: f64) -> Option<bool> {
    if holding && !split {
        Some(true)
    } else if !holding && split && elapsed > calm {
        Some(false)
    } else {
        None
    }
}

/// An answered block awaits the player's commit distance, not more CPU time.
pub fn behind(request_age: Option<f64>, after: f64, map: bool) -> Option<bool> {
    if request_age.is_some_and(|t| t > after) {
        Some(true)
    } else if map {
        None
    }
    // sample nearby road progress
    else {
        Some(false)
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Check {
    Disabled,
    Restart,
    InUse,
    Moving,
    Quiet,
}

pub fn check(
    share: f64,
    below: bool,
    normal: bool,
    boost: bool,
    catching: bool,
    speed: f64,
    min: f64,
) -> Check {
    if share <= 0. || !(below || normal) {
        Check::Disabled
    } else if catching && !boost {
        Check::Restart
    } else if boost && !catching {
        Check::InUse
    } else if speed > min {
        Check::Moving
    } else {
        Check::Quiet
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Priority {
    Stay,
    Start,
    Extend,
    Mark,
    Stop,
}

pub struct CatchUp {
    pub active: bool,
    pub since: f64,
    pub extended: bool,
    pub calm_since: Option<f64>,
}
impl CatchUp {
    pub fn priority(&self, behind: bool, now: f64, more: f64, calm: f64) -> Priority {
        if behind {
            if !self.active {
                return Priority::Start;
            }
            if !self.extended && now - self.since > more {
                return Priority::Extend;
            }
        } else if self.active {
            match self.calm_since {
                None => return Priority::Mark,
                Some(t) if now - t > calm => return Priority::Stop,
                _ => (),
            }
        }
        Priority::Stay
    }
}

pub fn moving(speed: f64, age: f64, minimum: f64, grace: f64) -> bool {
    speed > minimum && age > grace
}

pub fn release(
    full: bool,
    moving: bool,
    done: bool,
    loaded: bool,
    age: f64,
    limits: (f64, f64),
) -> Option<&'static str> {
    match full {
        true if age > limits.1 => Some("timeout"),
        true if loaded && done => Some("loaded"),
        false if moving => Some("moving"),
        false if age > limits.0 => Some("timeout"),
        _ => None,
    }
}

pub fn map_split(open: bool, split: bool, now: f64, retry: f64) -> (Option<bool>, f64) {
    let action = if open && !split && now >= retry {
        Some(true)
    } else if !open && split {
        Some(false)
    } else {
        None
    };
    (action, 2.)
}
pub fn zoom(eye: f64, reference: Option<f64>, factor: f64, ramp: f64) -> (bool, Option<f64>) {
    match reference {
        Some(r) if eye <= r => {
            if eye < r / factor && ramp >= 1. {
                (true, Some(r / eye))
            } else {
                (false, None)
            }
        }
        _ => (true, None),
    }
}
pub fn pause(age: f64, max: f64) -> bool {
    age <= max
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn speed_edges() {
        assert_eq!(fast(40., 100., 80., 40., 20.), (false, false));
        assert_eq!(fast(41., 100., 0., 40., 20.), (true, true));
        assert!(!moving(9., 5., 3., 5.));
        assert!(moving(9., 5.1, 3., 5.));
    }
    #[test]
    fn priority_ownership() {
        assert_eq!(check(0., true, true, false, true, 20., 8.), Check::Disabled);
        assert_eq!(
            check(1., false, false, false, true, 20., 8.),
            Check::Disabled
        );
        assert_eq!(check(1., true, false, false, true, 20., 8.), Check::Restart);
        assert_eq!(check(1., true, false, true, false, 20., 8.), Check::InUse);
        assert_eq!(check(1., true, false, false, false, 8., 8.), Check::Quiet);
        assert_eq!(check(1., true, false, true, true, 9., 8.), Check::Moving);
    }
    #[test]
    fn elapsed_and_road_sampling() {
        assert_eq!(behind(None, 1.5, false), Some(false));
        assert_eq!(behind(Some(1.5), 1.5, true), None);
        assert_eq!(behind(Some(1.6), 1.5, true), Some(true));
        assert_eq!(hold(true, false, 0., 2.), Some(true));
        assert_eq!(hold(false, true, 2., 2.), None);
        assert_eq!(hold(false, true, 2.1, 2.), Some(false));
    }
    #[test]
    fn reset_and_lend() {
        let mut state = CatchUp {
            active: false,
            since: 0.,
            extended: false,
            calm_since: None,
        };
        assert_eq!(state.priority(true, 1., 10., 3.), Priority::Start);
        state.active = true;
        assert_eq!(state.priority(true, 10., 10., 3.), Priority::Stay);
        assert_eq!(state.priority(true, 11., 10., 3.), Priority::Extend);
        state.extended = true;
        assert_eq!(state.priority(true, 12., 10., 3.), Priority::Stay);
        assert_eq!(state.priority(false, 13., 10., 3.), Priority::Mark);
        state.calm_since = Some(13.);
        assert_eq!(state.priority(false, 16., 10., 3.), Priority::Stay);
        assert_eq!(state.priority(false, 17., 10., 3.), Priority::Stop);
    }
    #[test]
    fn reason_precedence() {
        let reason = |full, t| release(full, true, true, true, t, (120., 300.));
        assert_eq!(reason(true, 300.), Some("loaded"));
        assert_eq!(reason(true, 301.), Some("timeout"));
        assert_eq!(reason(false, 301.), Some("moving"));
        assert!(pause(120., 120.));
        assert!(!pause(121., 120.));
    }
    #[test]
    fn map_retry_and_ramp() {
        assert_eq!(map_split(true, false, 1., 2.).0, None);
        assert_eq!(map_split(true, false, 2., 2.), (Some(true), 2.));
        assert_eq!(map_split(false, true, 1., 2.).0, Some(false));
        assert_eq!(zoom(100., Some(800.), 8., 1.), (false, None));
        assert_eq!(zoom(100., Some(900.), 8., 0.5), (false, None));
        assert_eq!(zoom(100., Some(900.), 8., 1.), (true, Some(9.)));
    }
}
