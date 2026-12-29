//! Radio controls and command ordering. All time values are supplied by
//! the event loop so this logic never depends on clocks or background work.

pub const DUCKS: usize = 8;
pub const SLOTS: usize = 3;
pub const COMMANDS: usize = 16;

pub fn id_valid(id: i64, previous: i64) -> bool {
    previous < id && id < 1 << 53
}
pub fn ignition(ign: &str) -> &str {
    match ign {
        "on" | "acc" | "crank" => ign,
        _ => "off",
    }
}
pub fn powered(live: bool, power: bool, in_vehicle: bool, ign: &str) -> bool {
    live && power && in_vehicle && matches!(ign, "on" | "acc")
}
pub fn duck_value(n: f64) -> bool {
    -1e12 < n && n < 1e12
}
pub fn status(failed: bool, capable: bool, ready: bool) -> &'static str {
    if failed {
        "failed"
    } else if !capable {
        "starting"
    } else if ready {
        "ready"
    } else {
        "loading"
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Command {
    Manual,
    Station,
}
impl Command {
    pub fn parse(cmd: &str) -> Option<Self> {
        match cmd {
            "seek" | "scan" | "autostore" => Some(Self::Station),
            "tune" | "step" | "band" => Some(Self::Manual),
            _ => None,
        }
    }
}
pub struct Catalogue {
    pub ready_since: Option<f64>,
    pub failed: bool,
    pub now: f64,
}

#[derive(Debug, PartialEq)]
pub enum Action {
    Wait,
    Unavailable,
    Run,
    UpdateThenRun,
}

impl Catalogue {
    // A waiting seek cannot stall a later manual dial change. A new
    // catalogue arriving after expiry cannot revive an old request.
    pub fn action(&self, cmd: Command, deadline: f64, pose: bool) -> Action {
        if cmd == Command::Manual {
            return Action::Run;
        }
        match self.ready_since {
            None if !self.failed && self.now < deadline => Action::Wait,
            None => Action::Unavailable,
            Some(when) if when > deadline => Action::Unavailable,
            Some(_) if pose => Action::UpdateThenRun,
            Some(_) => Action::Run,
        }
    }
}

pub fn prefix(text: &str, length: usize) -> &str {
    if text.len() <= length {
        return text;
    }
    if text.is_ascii() {
        return &text[..length];
    }
    match text.char_indices().nth(length) {
        Some((i, _)) => &text[..i],
        None => text,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn command_deadlines() {
        let mut c = Catalogue {
            ready_since: None,
            failed: false,
            now: 1.,
        };
        assert_eq!(c.action(Command::Station, 2., false), Action::Wait);
        assert_eq!(c.action(Command::Manual, 2., true), Action::Run);
        assert_eq!(c.action(Command::Station, 1., true), Action::Unavailable);
        c.failed = true;
        assert_eq!(c.action(Command::Station, 2., true), Action::Unavailable);
        c.ready_since = Some(2.);
        assert_eq!(c.action(Command::Station, 2., true), Action::UpdateThenRun);
        assert_eq!(c.action(Command::Station, 1., true), Action::Unavailable);
    }
    #[test]
    fn bounded_input() {
        assert!(id_valid(0, -1));
        assert!(!id_valid(1, 1));
        assert!(!id_valid(1 << 53, 0));
        assert!(duck_value(0.));
        assert!(!duck_value(1e12));
        assert!(!duck_value(f64::NAN));
        assert_eq!(prefix("Ä🕓番組", 2), "Ä🕓");
    }
    #[test]
    fn power_and_status() {
        assert!(!powered(true, true, true, ignition("crank")));
        assert!(!powered(false, true, true, "on"));
        assert!(powered(true, true, true, "acc"));
        assert_eq!(status(true, false, true), "failed");
        assert_eq!(status(false, false, true), "starting");
        assert_eq!(status(false, true, false), "loading");
    }
}
