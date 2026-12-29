//! Steam startup is a handshake. Silence allows retry and direct start, while
//! a single launch step gives ownership to Steam for the rest of this start.
use std::{
    collections::HashSet,
    fs::{self, File},
    io::{self, Read, Seek, SeekFrom},
    path::Path,
};

const WAIT: &str = "LaunchApp waiting for user response to ";
const ANSWER: &str = "LaunchApp continues with user response ";
const TASK: &str = "LaunchApp changed task to ";

pub fn position(path: &Path) -> Option<u64> {
    fs::metadata(path).ok().map(|m| m.len())
}

pub fn read(path: &Path, pos: &mut Option<u64>) -> io::Result<Vec<String>> {
    let size = fs::metadata(path)?.len();
    let start = pos.filter(|p| *p <= size).unwrap_or(0);
    *pos = Some(start);
    if start == size {
        return Ok(Vec::new());
    }
    let mut f = File::open(path)?;
    f.seek(SeekFrom::Start(start))?;
    let mut bytes = Vec::new();
    f.read_to_end(&mut bytes)?;
    let Some(last) = bytes.iter().rposition(|&c| c == b'\n') else {
        return Ok(Vec::new());
    };
    *pos = Some(start + last as u64 + 1);
    let text = String::from_utf8_lossy(&bytes[..=last]);
    // Match str.splitlines(), keeping an incomplete last line for next time.
    let mut lines = vec![];
    let mut start = 0;
    for (i, c) in text.char_indices() {
        if matches!(
            c,
            '\r' | '\n' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
        ) {
            if !(c == '\n' && i > 0 && text.as_bytes()[i - 1] == b'\r') {
                lines.push(text[start..i].to_owned());
            }
            start = i + c.len_utf8();
        }
    }
    Ok(lines)
}

pub struct Parser {
    app: String,
    action: String,
}
impl Parser {
    pub fn new(app: &str) -> Self {
        Self {
            app: app.into(),
            action: format!("GameAction [AppID {app}, ActionID "),
        }
    }
    pub fn news<'a>(&self, line: &'a str) -> Option<(&'static str, &'a str)> {
        if !line.contains(&self.app) {
            return None;
        }
        if line.contains("ExecuteSteamURL") || line.contains("ExecCommandLine") {
            return Some((
                "asked",
                line.split_once(']').map_or(line, |(_, s)| s).trim(),
            ));
        }
        if line.contains("Game process added") {
            return Some(("started", ""));
        }
        for (i, _) in line.match_indices(&self.action) {
            let rest = &line[i + self.action.len()..];
            let step = rest.trim_start_matches(|c: char| c.is_ascii_digit());
            if step.len() < rest.len() {
                if let Some(s) = step.strip_prefix("] : ") {
                    return Some(("step", s.split('\n').next().unwrap_or("").trim()));
                }
            }
        }
        None
    }
}
fn word(s: &str) -> Option<&str> {
    let end = s
        .find(|c: char| c != '_' && !c.is_alphanumeric())
        .unwrap_or(s.len());
    (end > 0).then_some(&s[..end])
}
fn question(what: &str) -> String {
    format!("waiting for you in Steam's window ({what}): answer it there and the game starts")
}
pub fn describe(step: &str) -> Option<String> {
    if let Some(q) = step.strip_prefix(WAIT).and_then(word) {
        return Some(question(q));
    }
    if let Some(t) = step.strip_prefix(TASK).and_then(word) {
        return match t {
            "Completed" | "CreatingProcess" | "WaitingGameWindow" => None,
            "SynchronizingCloud" => Some("synchronizing your Steam Cloud saves".into()),
            "UpdatingApp" | "WaitingForUpdate" => {
                Some("updating BeamNG.drive first (Steam's Downloads page shows how far)".into())
            }
            _ => Some(t.into()),
        };
    }
    let lower = step.to_lowercase();
    ["fail", "error", "cancel"]
        .iter()
        .any(|s| lower.contains(s))
        .then(|| step.to_owned())
}

pub struct Timing {
    pub retry: f64,
    pub direct: f64,
    pub cold: f64,
    pub settle: f64,
    pub slow: f64,
}
#[derive(PartialEq, Debug)]
pub enum Action {
    Say(String),
    Retry,
    Direct,
    Started,
    Steam,
}
pub struct Watch {
    parser: Parser,
    timing: Timing,
    busy: Option<f64>,
    retried: bool,
    said: HashSet<String>,
    // Prompts expire in insertion order. Repeat questions reset their timer.
    pending: Vec<(String, f64)>,
}
impl Watch {
    pub fn new(app: &str, mut timing: Timing, cold: bool) -> Self {
        if cold {
            timing.retry += timing.cold;
            timing.direct += timing.cold;
        }
        Self {
            parser: Parser::new(app),
            timing,
            busy: None,
            retried: false,
            said: HashSet::new(),
            pending: Vec::new(),
        }
    }
    fn say(&mut self, message: String, out: &mut Vec<Action>) {
        if self.said.insert(message.clone()) {
            out.push(Action::Say(message));
        }
    }
    fn prompt(&mut self, step: &str, now: f64) -> bool {
        let opening = step.starts_with(WAIT);
        let Some(rest) = step
            .strip_prefix(WAIT)
            .or_else(|| step.strip_prefix(ANSWER))
        else {
            return false;
        };
        let Some(name) = word(rest.strip_prefix('"').unwrap_or(rest)) else {
            return false;
        };
        let old = self.pending.iter().position(|(n, _)| n == name);
        match (opening, old) {
            (true, Some(i)) => self.pending[i].1 = now,
            (true, None) => self.pending.push((name.into(), now)),
            (false, Some(i)) => {
                self.pending.remove(i);
            }
            (false, None) => {}
        }
        true
    }
    pub fn poll(&mut self, now: f64, lines: &[String], echo: bool) -> Vec<Action> {
        let mut out = vec![];
        for line in lines {
            match self.parser.news(line) {
                Some(("started", _)) => {
                    out.push(Action::Started);
                    return out;
                }
                Some(("step", step)) => {
                    if echo {
                        if step.starts_with("LaunchApp waiting") {
                            continue;
                        }
                    } else {
                        self.busy.get_or_insert(now);
                        if self.prompt(step, now) || now < self.timing.slow {
                            continue;
                        }
                    }
                    if let Some(msg) = describe(step) {
                        self.say(msg, &mut out);
                    }
                }
                _ => {}
            }
        }
        if echo {
            return out;
        }
        if let Some(start) = self.busy {
            let mut i = 0;
            while i < self.pending.len() {
                if now - self.pending[i].1 >= self.timing.settle {
                    let (name, _) = self.pending.remove(i);
                    self.say(question(&name), &mut out);
                } else {
                    i += 1;
                }
            }
            if now - start >= self.timing.settle + 1. {
                out.push(Action::Steam);
            }
        } else {
            if !self.retried && now >= self.timing.retry {
                self.retried = true;
                out.push(Action::Say(
                    "no word from Steam about the game yet: asking it again".into(),
                ));
                out.push(Action::Retry);
            }
            if now >= self.timing.direct {
                out.push(Action::Say(format!("Steam did not start the game within {:.0} s: starting BeamNG.drive directly (without Steam Input and Steam's overlay)",self.timing.direct)));
                out.push(Action::Direct);
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn watch(cold: bool) -> Watch {
        Watch::new(
            "284160",
            Timing {
                retry: 12.,
                direct: 30.,
                cold: 90.,
                settle: 3.,
                slow: 6.,
            },
            cold,
        )
    }
    #[test]
    fn never_overtake_a_late_update() {
        let mut w = watch(false);
        assert!(matches!(
            w.poll(12., &[], false)[..],
            [Action::Say(_), Action::Retry]
        ));
        let step =
            "GameAction [AppID 284160, ActionID 2] : LaunchApp changed task to UpdatingApp".into();
        assert!(matches!(w.poll(30., &[step], false)[..], [Action::Say(_)]));
        assert_eq!(w.poll(34., &[], false), [Action::Steam]);
    }
    #[test]
    fn the_echo_reports_the_started_game() {
        let mut w = watch(false);
        assert!(w.poll(900., &[], true).is_empty());
        let step =
            "GameAction [AppID 284160, ActionID 2] : LaunchApp changed task to UpdatingApp".into();
        let added = "Game process added : AppID 284160 \"x\", ProcID 1".into();
        assert!(matches!(
            w.poll(902., &[step, added], true)[..],
            [Action::Say(_), Action::Started]
        ));
    }
    #[test]
    fn a_cold_start_adds_both_grace_intervals() {
        let mut w = watch(true);
        assert!(w.poll(101.5, &[], false).is_empty());
        assert!(matches!(
            w.poll(102., &[], false)[..],
            [Action::Say(_), Action::Retry]
        ));
        assert!(w.poll(119.5, &[], false).is_empty());
        assert!(matches!(
            w.poll(120., &[], false)[..],
            [Action::Say(_), Action::Direct]
        ));
    }
}
