//! Windows-only, single-question desktop client. The caller owns the permission store.
#![cfg_attr(windows, windows_subsystem = "windows")]
#![cfg_attr(not(any(windows, test)), allow(dead_code))]

#[cfg(windows)]
mod dialog;

use std::time::Duration;

struct Question {
    title: String,
    text: String,
    sure: String,
    no: String,
    yes: String,
    server: u32,
    hold: Duration,
    limit: Duration,
}

impl Question {
    fn read(get: impl Fn(&str) -> Option<String>) -> Option<Self> {
        let label = |name| get(name).filter(|s| !s.trim().is_empty() && !s.contains('\0'));
        let server = get("BNGE_ASK_SERVER")?.parse().ok()?;
        let hold = Duration::from_secs(get("BNGE_ASK_HOLD")?.parse().ok()?);
        let limit = Duration::from_secs(get("BNGE_ASK_LIMIT")?.parse().ok()?);
        if server == 0 || hold.is_zero() || hold >= limit {
            return None;
        }
        Some(Self {
            title: label("BNGE_ASK_TITLE")?,
            text: label("BNGE_ASK_TEXT")?,
            sure: label("BNGE_ASK_SURE")?,
            no: label("BNGE_ASK_NO")?,
            yes: label("BNGE_ASK_YES")?,
            server,
            hold,
            limit,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Event {
    Tick,
    Close,
    Check(bool),
    Allow(bool),
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum State {
    Locked,
    Ready,
    Checked,
    Done(&'static str),
}

impl State {
    fn next(self, q: &Question, elapsed: Duration, alive: bool, event: Event) -> Self {
        use Event::*;
        use State::*;
        match (self, event) {
            (Done(_), _) => self,
            _ if !alive || elapsed >= q.limit => Done("Timeout"),
            (Locked, Tick) if elapsed >= q.hold => Ready,
            (Locked, Close) => Done("Timeout"),
            (Locked, _) => Locked,
            (_, Close) => Done("No"),
            (_, Check(true)) => Checked,
            (_, Check(false) | Allow(false)) => Ready,
            (Checked, Allow(true)) => Done("Yes"),
            _ => self,
        }
    }
}

fn main() -> std::process::ExitCode {
    #[cfg(windows)]
    if let Some(answer) = Question::read(|name| std::env::var(name).ok()).and_then(dialog::ask) {
        print!("{answer}");
        return std::process::ExitCode::SUCCESS;
    }
    std::process::ExitCode::FAILURE
}

#[cfg(test)]
mod tests {
    use super::{Event::*, State::*, *};

    fn field(name: &str) -> Option<String> {
        Some(
            match name {
                "BNGE_ASK_SERVER" => "123",
                "BNGE_ASK_HOLD" => "3",
                "BNGE_ASK_LIMIT" => "75",
                _ => "Å & 東京",
            }
            .into(),
        )
    }

    #[test]
    fn protocol() {
        let q = Question::read(field).unwrap();
        assert_eq!(q.server, 123);
        for s in [q.title, q.text, q.sure, q.no, q.yes] {
            assert_eq!(s, "Å & 東京");
        }
        for (key, bad) in [
            ("SERVER", "-1"),
            ("SERVER", "0"),
            ("HOLD", ""),
            ("HOLD", "0"),
            ("LIMIT", "3"),
            ("LIMIT", "2"),
            ("TITLE", " "),
            ("NO", "x\0y"),
        ] {
            assert!(Question::read(|k| if k.ends_with(key) {
                Some(bad.into())
            } else {
                field(k)
            })
            .is_none());
        }
        assert!(Question::read(|_| None).is_none());
    }

    #[test]
    fn only_a_fresh_check_and_an_explicit_click_can_grant() {
        let q = Question::read(field).unwrap();
        let step = |s: State, e| s.next(&q, q.hold, true, e);
        assert_eq!(
            Locked.next(&q, q.hold - Duration::from_millis(1), true, Tick),
            Locked
        );
        assert_eq!(step(Locked, Close), Done("Timeout"));
        assert_eq!(step(Locked, Check(true)), Locked);
        assert_eq!(step(Locked, Allow(true)), Locked);
        let open = step(Locked, Tick);
        assert_eq!(open, Ready);
        assert_eq!(step(open, Allow(true)), Ready);
        let checked = step(open, Check(true));
        assert_eq!(checked, Checked);
        assert_eq!(step(checked, Close), Done("No"));
        assert_eq!(step(checked, Allow(false)), Ready);
        assert_eq!(step(step(checked, Check(false)), Allow(true)), Ready);
        assert_eq!(step(checked, Allow(true)), Done("Yes"));
    }

    #[test]
    fn expiry_and_server_exit_win_even_between_ticks() {
        let q = Question::read(field).unwrap();
        for state in [Locked, Ready, Checked] {
            for event in [
                Tick,
                Close,
                Check(true),
                Check(false),
                Allow(true),
                Allow(false),
            ] {
                assert_eq!(state.next(&q, q.limit, true, event), Done("Timeout"));
                assert_eq!(state.next(&q, q.hold, false, event), Done("Timeout"));
            }
        }
        for s in [Done("No"), Done("Timeout")] {
            assert_eq!(s.next(&q, q.hold, true, Allow(true)), s);
        }
    }
}
