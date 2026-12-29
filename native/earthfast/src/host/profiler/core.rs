//! Protocol 4 runtime-profiler subscriptions. All times use the server's
//! monotonic clock. An essential subscriber must never enable full tracing.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Essential,
    Full,
}

impl Mode {
    pub fn name(self) -> &'static str {
        match self {
            Self::Essential => "essential",
            Self::Full => "full",
        }
    }

    pub fn interval(self, publish: f64) -> f64 {
        match self {
            Self::Essential => publish.max(1.),
            Self::Full => publish,
        }
    }
}

#[derive(Debug, PartialEq)]
pub struct Subscription {
    pub mode: Mode,
    pub enabled: bool,
    pub pong: Option<i32>,
}

impl Subscription {
    // Only exact JSON integers with a nonnegative signed 32-bit value
    // participate in the round-trip probe.
    pub fn parse(
        mode: Option<&str>,
        enabled: bool,
        probe: Option<i32>,
    ) -> Result<Self, &'static str> {
        let mode = match mode {
            None | Some("full") => Mode::Full,
            Some("essential") => Mode::Essential,
            _ => return Err("invalid profiler mode"),
        };
        Ok(Self {
            mode,
            enabled,
            pong: probe.filter(|&n| enabled && n >= 0),
        })
    }

    pub fn deadline(&self, now: f64) -> f64 {
        if self.enabled {
            now + 3.0
        } else {
            0.0
        }
    }
}

pub fn writable(buffered: usize) -> bool {
    buffered < 256 * 1024
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn probe_and_expiry() {
        let s = Subscription::parse(None, true, Some(i32::MAX)).unwrap();
        assert_eq!(s.pong, Some(i32::MAX));
        assert_eq!(s.mode, Mode::Full);
        assert_eq!(s.deadline(2.), 5.);
        let off = Subscription::parse(Some("essential"), false, Some(0)).unwrap();
        assert_eq!(off.deadline(2.), 0.);
        assert_eq!(off.pong, None);
        assert_eq!(
            Subscription::parse(None, true, Some(-1)).unwrap().pong,
            None
        );
        assert!(Subscription::parse(Some(""), false, None).is_err());
    }

    #[test]
    fn cadence_and_pressure() {
        assert_eq!(Mode::Essential.interval(0.5), 1.);
        assert_eq!(Mode::Essential.interval(2.), 2.);
        assert_eq!(Mode::Full.interval(0.5), 0.5);
        assert!(writable(262143));
        assert!(!writable(262144));
    }
}
