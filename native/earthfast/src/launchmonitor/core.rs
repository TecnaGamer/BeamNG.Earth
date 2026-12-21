//! World server startup and log policy, shared by the launcher and its Python bridge.
use std::fs;
use std::path::{Path, PathBuf};

pub const TAIL_BYTES: usize = 65536;
const PHASE: &str = " INFO earthd: startup: ";
const LISTENER: &[u8] = b"earthd listening on 127.0.0.1:";

fn line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

pub fn phase(text: &str) -> Option<String> {
    // Search from the end. Startup may have a long traceback after the last phase.
    let last = text.rfind(PHASE)?;
    let start = text[..last]
        .rsplit_once(line_break)
        .map_or(0, |(_, prefix)| last - prefix.len());
    let (_, step) = text[start..].split_once(PHASE)?;
    Some(
        step.chars()
            .take_while(|&c| !line_break(c))
            .take(180)
            .collect(),
    )
}

fn exception(line: &str) -> bool {
    let Some((name, _)) = line.split_once(':') else {
        return false;
    };
    name.strip_suffix("Error")
        .or_else(|| name.strip_suffix("Exception"))
        .is_some_and(|prefix| {
            !prefix.is_empty()
                && prefix
                    .chars()
                    .all(|c| c == '.' || c == '_' || c.is_alphanumeric())
        })
}

pub fn diagnostic(tail: &[u8], code: Option<i64>) -> String {
    let mut out = match code {
        Some(code) => format!("The companion stopped before it was ready (exit code {code})."),
        None => {
            "The companion is still running but did not become ready before the startup deadline."
                .to_owned()
        }
    };
    let text = String::from_utf8_lossy(tail);
    if let Some(step) = phase(&text).filter(|s| !s.is_empty()) {
        out.push_str(" Last startup step: ");
        out.push_str(&step);
        out.push('.');
    }
    let error = text.rsplit(line_break).find_map(|line| {
        if line.contains(" ERROR ") || line.contains(" CRITICAL ") {
            Some(line.split_once(": ").map_or(line, |(_, s)| s))
        } else {
            exception(line).then_some(line)
        }
    });
    if let Some(error) = error.filter(|s| !s.is_empty()) {
        out.push_str(" Last error: ");
        out.extend(
            error
                .chars()
                .take(400)
                .map(|c| if c.is_control() { ' ' } else { c }),
        );
    }
    out
}

// Keep marker matching on raw bytes. Only CR and LF delimit a bytes.splitlines()
// record. The space following the port prevents matching an unfinished prefix.
pub fn listening(tail: &[u8], port: i64) -> bool {
    tail.split(|&b| b == b'\n' || b == b'\r').any(|line| {
        let Some(rest) = line.strip_prefix(LISTENER) else {
            return false;
        };
        let Some(end) = rest.iter().position(|&b| b == b' ') else {
            return false;
        };
        let mut number = 0;
        for &digit in &rest[..end] {
            if !digit.is_ascii_digit() {
                return false;
            }
            number = number * 10 + i64::from(digit - b'0');
            if number > 65535 {
                return false;
            }
        }
        number != 0 && (port == 0 || number == port)
    })
}

pub struct Watch {
    deadline: f64,
    port: i64,
    last_phase: String,
}

impl Watch {
    pub fn new(start: f64, timeout: f64, port: i64) -> Self {
        Self {
            deadline: start + timeout,
            port,
            last_phase: String::new(),
        }
    }

    pub fn pending(&self, now: f64) -> bool {
        now < self.deadline
    }

    /// Do not probe the game protocol. A connection would create a synthetic game session.
    /// Remember only announcements the console actually accepted.
    pub fn inspect<E>(
        &mut self,
        tail: &[u8],
        report: impl FnOnce(&str) -> Result<(), E>,
    ) -> Result<bool, E> {
        if let Some(step) = phase(&String::from_utf8_lossy(tail)) {
            if !step.is_empty() && step != self.last_phase {
                report(&step)?;
                self.last_phase = step;
            }
        }
        Ok(listening(tail, self.port))
    }
}

fn numbered(path: &Path, n: i64) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    name.push(format!(".{n}"));
    name.into()
}

/// Best effort, in descending order so a previous crash log survives a new launch.
pub fn rotate(path: &Path, keep: i64) -> std::io::Result<()> {
    let meta = fs::metadata(path)?;
    if !meta.is_file() || meta.len() == 0 {
        return Ok(());
    }
    for n in (2..=keep).rev() {
        let older = numbered(path, n - 1);
        if older.is_file() {
            fs::rename(&older, numbered(path, n))?;
        }
    }
    fs::rename(path, numbered(path, 1))
}

#[derive(Default)]
pub struct Echo {
    pub traceback: Option<bool>,
    pub connected: bool,
}

impl Echo {
    /// A fresh record closes an open traceback. Emit the first connection
    /// without echoing any address from the original log entry.
    pub fn line(&mut self, line: &str, record: bool) -> Option<String> {
        let line = line.trim_end_matches('\n');
        if record || line.starts_with("earthd listening") {
            self.traceback = Some(false);
        }
        if line.starts_with("Traceback") {
            self.traceback = Some(true);
        }
        if !self.connected && line.contains("client connected") {
            self.connected = true;
            return Some("  Game          connected to the world server".to_owned());
        }
        if self.traceback == Some(true)
            || (record
                && [" WARNING ", " ERROR ", " CRITICAL "]
                    .iter()
                    .any(|s| line.contains(s)))
        {
            let message = if record {
                line.char_indices().nth(11).map_or("", |(i, _)| &line[i..])
            } else {
                line
            };
            return Some(format!("  server: {message}"));
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn marker_requires_a_port_and_space_at_the_start_of_a_line() {
        let ready = b"earthd listening on 127.0.0.1:00065535 session";
        assert!(listening(ready, 0));
        assert!(listening(ready, 65535));
        assert!(!listening(ready, 6553));
        assert!(!listening(b"earthd listening on 127.0.0.1:47613", 47613));
        assert!(!listening(b"earthd listening on 127.0.0.1:0 ", 0));
        assert!(!listening(b"earthd listening on 127.0.0.1:65536 ", 0));
        assert!(!listening(b"xearthd listening on 127.0.0.1:47613 ", 0));
    }

    #[test]
    fn phase_and_deadline() {
        let mut watch = Watch::new(10., 2., 47613);
        assert!(watch.pending(11.99));
        assert!(!watch.pending(12.));
        let tail = b"x INFO earthd: startup: a\r\ny INFO earthd: startup: b\n";
        assert_eq!(watch.inspect(tail, |_| Err(())), Err(()));
        assert_eq!(
            watch.inspect(tail, |step| {
                assert_eq!(step, "b");
                Ok(())
            }),
            Ok::<_, ()>(false)
        );
        assert_eq!(watch.inspect(tail, |_| panic!()), Ok::<_, ()>(false));
    }

    #[test]
    fn last_error_sanitized() {
        let d = diagnostic(
            b"server ERROR earthd: old\nfoo.Exception: bad\x01message\r\n",
            Some(-9),
        );
        assert!(d.ends_with("Last error: foo.Exception: bad message"));
        assert!(d.contains("exit code -9"));
    }

    #[test]
    fn echo_hides_repeated_connection_messages() {
        let mut state = Echo::default();
        assert!(state.line("client connected", false).is_some());
        assert!(state.line("client connected", false).is_none());
        assert!(state.line("Traceback", false).is_some());
        assert!(state.line("  details", false).is_some());
        assert!(state.line("2026-12-21 INFO done", true).is_none());
    }
}
