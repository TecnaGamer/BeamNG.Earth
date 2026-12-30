//! Launcher lifetime decisions independent of the process-query and UI adapters.
#[derive(Clone, Copy)]
pub struct Timing {
    pub start: f64,
    pub gone: f64,
    pub restart_window: f64,
    pub closed: f64,
}

#[derive(Debug, PartialEq)]
pub enum Action {
    Wait,
    Remind,
    Cancelled,
    Closed,
}

pub struct Watch {
    windows: bool,
    timing: Timing,
    deadline: f64,
    reminded: bool,
    dialog_seen: bool,
    closed_since: Option<f64>,
    first_seen: Option<f64>,
    gone_since: Option<f64>,
}

impl Watch {
    pub fn new(start: f64, windows: bool, timing: Timing) -> Self {
        Self {
            windows,
            timing,
            deadline: start + timing.start,
            reminded: false,
            dialog_seen: false,
            closed_since: None,
            first_seen: None,
            gone_since: None,
        }
    }

    pub fn interval(&self) -> u8 {
        if self.windows {
            1
        } else {
            3
        }
    }

    /// A slow or failed process query says nothing about the game's lifetime.
    /// Steam can replace a running process shortly after launch on Linux.
    /// A Windows bootstrap, however, may outlive the game itself indefinitely.
    pub fn step<E>(
        &mut self,
        now: f64,
        direct: bool,
        alive: Option<bool>,
        dialog: impl FnOnce() -> Result<bool, E>,
    ) -> Result<Action, E> {
        let Some(alive) = alive else {
            return Ok(Action::Wait);
        };
        if alive || (!self.windows && direct) {
            self.first_seen.get_or_insert(now);
            self.gone_since = None;
        } else if let Some(first) = self.first_seen {
            let grace = if self.windows || now - first < self.timing.restart_window {
                self.timing.gone
            } else {
                self.timing.gone.min(self.timing.closed)
            };
            if let Some(start) = self.gone_since {
                if now - start >= grace {
                    return Ok(Action::Closed);
                }
            } else {
                self.gone_since = Some(now)
            }
        } else if dialog()? || (self.windows && direct) {
            self.dialog_seen = true;
            self.closed_since = None;
        } else if self.dialog_seen {
            if let Some(start) = self.closed_since {
                if now - start >= self.timing.gone {
                    return Ok(Action::Cancelled);
                }
            } else {
                self.closed_since = Some(now)
            }
        } else if now >= self.deadline && !self.reminded {
            self.reminded = true;
            return Ok(Action::Remind);
        }
        Ok(Action::Wait)
    }
}

pub fn cef_helper(command: &str) -> bool {
    command.match_indices("--type").any(|(i, _)| {
        let before = command[..i].chars().next_back();
        let after = command[i + 6..].chars().next();
        let space = |c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}');
        before.is_none_or(|c| c == '"' || space(c)) && after.is_some_and(|c| c == '=' || space(c))
    })
}

pub fn tasklist<'a>(text: &'a str, exe: &str) -> impl Iterator<Item = &'a str> {
    let prefix = format!("\"{exe}\"");
    text.split([
        '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
        '\u{2029}',
    ])
    .filter_map(move |line| {
        line.starts_with(&prefix)
            .then(|| line.split("\",\"").nth(1))
            .flatten()
    })
}

/// argv[0] can name Steam's container loader. Consult the executable link
/// only if needed, and keep CEF helpers out of the result: "--type=" begins
/// one of their arguments, or follows a space where the whole command line is
/// one string. In a path (a folder of that name) it says nothing. Known
/// exception: a folder name with white space right before "--type=" is still
/// taken for a helper.
pub fn game_command<E>(
    cmd: &[u8],
    names: [&str; 2],
    link: impl FnOnce() -> Result<String, E>,
) -> Result<bool, E> {
    let end = cmd.iter().position(|&b| b == 0).unwrap_or(cmd.len());
    let name = cmd[..end]
        .rsplit(|&c| c == b'/' || c == b'\\')
        .next()
        .unwrap_or_default();
    let matched = names.iter().any(|n| n.as_bytes() == name)
        || names.contains(&link()?.rsplit('/').next().unwrap_or_default());
    let helper = cmd.windows(7).enumerate().any(|(i, s)| {
        s == b"--type=" && (i == 0 || matches!(cmd[i - 1], 0 | b' ' | b'\t'..=b'\r'))
    });
    Ok(matched && !helper)
}

pub fn connected<E>(
    rows: &str,
    port: u16,
    parse: impl Fn(&str) -> Result<bool, E>,
) -> Result<bool, E> {
    for row in rows.lines().skip(1) {
        let mut columns = row.split_whitespace();
        let Some(local) = columns.nth(1) else {
            continue;
        };
        if columns.nth(1) != Some("01") {
            continue;
        }
        // The proc files use four hex digits. Preserve the platform adapter's
        // normal integer conversion and errors for malformed rows.
        if let Some((_, digits)) = local.rsplit_once(':') {
            if let Ok(value) = u16::from_str_radix(digits, 16) {
                if value == port {
                    return Ok(true);
                }
                continue;
            }
        }
        if parse(local)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    const TIMING: Timing = Timing {
        start: 180.,
        gone: 30.,
        restart_window: 120.,
        closed: 5.,
    };
    fn step(w: &mut Watch, now: f64, alive: Option<bool>, direct: bool, dialog: bool) -> Action {
        w.step(now, direct, alive, || Ok::<_, ()>(dialog)).unwrap()
    }

    #[test]
    fn timeout_is_a_single_reminder_then_wait_for_the_actual_game() {
        let mut w = Watch::new(1., false, TIMING);
        assert_eq!(step(&mut w, 181., None, true, false), Action::Wait);
        assert_eq!(
            step(&mut w, 181., Some(false), false, false),
            Action::Remind
        );
        assert_eq!(step(&mut w, 190., Some(false), false, false), Action::Wait);
        assert_eq!(step(&mut w, 211., Some(false), true, false), Action::Wait);
        assert_eq!(step(&mut w, 212., Some(false), false, false), Action::Wait);
        assert_eq!(step(&mut w, 241., Some(false), false, false), Action::Wait);
        assert_eq!(
            step(&mut w, 242., Some(false), false, false),
            Action::Closed
        );
    }

    #[test]
    fn lingering_bootstrap_is_ignored_after_game_seen() {
        let mut w = Watch::new(0., true, TIMING);
        assert_eq!(step(&mut w, 0., Some(true), true, true), Action::Wait);
        assert_eq!(step(&mut w, 1., Some(false), true, true), Action::Wait);
        assert_eq!(step(&mut w, 31., Some(false), true, true), Action::Closed);
    }

    #[test]
    fn cef_switch_requires_token_boundaries() {
        assert!(cef_helper("game \"--type=renderer\""));
        assert!(cef_helper("--type renderer"));
        assert!(!cef_helper("test--type=renderer"));
        assert!(!cef_helper("game --typeface"));
    }

    #[test]
    fn executable_link_lookup_is_lazy() {
        assert!(
            game_command::<()>(b"/game/native\0arg", ["native", "windows"], || panic!()).unwrap()
        );
        assert!(
            !game_command::<()>(b"other\0--type=something", ["native", "windows"], || Ok(
                "/game/native".into()
            ))
            .unwrap()
        );
    }

    #[test]
    fn a_helper_is_known_by_an_argument_not_by_a_path() {
        let main = |cmd: &[u8]| {
            game_command::<()>(cmd, ["native", "windows"], || Ok("/game/native".into())).unwrap()
        };
        for helper in [
            &b"/game/native\0--type=renderer\0--lang=en\0"[..],
            b"/game/native --type=renderer --lang=en",
            b"/lib/ld.so\0/game/native --type=zygote\0\0",
            b"C:\\game\\windows\0--type=gpu-process\0",
            b"--type=utility\0",
        ] {
            assert!(!main(helper), "{}", String::from_utf8_lossy(helper));
        }
        for game in [
            &b"/game/native\0-nosteam\0-userpath\0/home/player/beam--type=old\0"[..],
            b"/home/player/beam--type=old/native\0-nosteam\0",
            b"C:\\beam--type=old\\windows\0-x\0",
        ] {
            assert!(main(game), "{}", String::from_utf8_lossy(game));
        }
    }

    #[test]
    fn only_established_connection_on_server_port_counts() {
        let rows = "header\n 1: A:1234 B:4321 0A\n 2: A:ABCD B:1234 01\n";
        assert!(connected::<()>(rows, 0xabcd, |_| panic!()).unwrap());
        assert!(!connected::<()>(rows, 0x1234, |_| panic!()).unwrap());
    }
}
