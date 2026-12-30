//! Policy shared by the game settings page and the console launcher.
//! File-chooser discovery never starts a program or reads an environment here.
use std::path::{Path, PathBuf};

pub mod confirmation;

fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub fn typed(input: &str) -> &str {
    input
        .trim_matches(space)
        .trim_matches('"')
        .trim_matches('\'')
        .trim_matches(space)
}

// The original reset command accepts double quotes only. In particular,
// 'default' can still denote an actual folder.
pub fn reset(input: &str, cache: bool) -> bool {
    let value = input.trim_matches(space).trim_matches('"');
    (cache && value.is_empty()) || value.eq_ignore_ascii_case("default")
}

pub fn drive_relative(path: &str, letter: impl FnOnce(char) -> bool) -> bool {
    let mut chars = typed(path).chars();
    let Some(first) = chars.next() else {
        return false;
    };
    chars.next() == Some(':') && !matches!(chars.next(), Some('\\' | '/')) && letter(first)
}

pub fn drive_message(input: &str) -> String {
    let p = typed(input);
    let drive = &p[..p.find(':').unwrap_or_default()];
    format!("{p} has no \\ or / after the drive letter, so Windows would put it in the current folder (were the backslashes removed by the terminal?). Write it with / (e.g. {drive}:/games/beamng-cache) or in quotes")
}

pub fn game_folder(path: &Path, windows: bool) -> Option<PathBuf> {
    if path.as_os_str().is_empty() {
        return None;
    }
    let dir = if path.is_file() { path.parent()? } else { path };
    let exe = if windows {
        "BeamNG.drive.exe"
    } else {
        "BinLinux/BeamNG.drive.x64"
    };
    [Some(dir), dir.parent()]
        .into_iter()
        .flatten()
        .find(|p| p.join(exe).is_file())
        .map(Path::to_owned)
}

pub fn steam_library(normalized: &Path) -> bool {
    normalized
        .components()
        .any(|p| p.as_os_str().eq_ignore_ascii_case("steamapps"))
}

pub fn launch_mode(raw: &str) -> Option<&'static str> {
    match raw {
        "steam" => Some("steam"),
        "direct" => Some("direct"),
        "auto" => Some("auto"),
        _ => None,
    }
}

pub fn tools(display: bool, gamescope: bool, desktop: &str) -> &'static [&'static str] {
    let desktop = desktop.to_lowercase();
    if !display || gamescope || desktop.contains("gamescope") {
        &[]
    } else if desktop.contains("kde") {
        &["kdialog", "zenity"]
    } else {
        &["zenity", "kdialog"]
    }
}

/// The dialog programs to try, first to last: order when the caller names one (the yes / no window), else the
/// desktop's own first. None without a desktop or in Steam's Game Mode, whatever the order.
pub fn tools_in_order(
    display: bool,
    gamescope: bool,
    desktop: &str,
    order: Option<Vec<String>>,
) -> Vec<String> {
    let own = tools(display, gamescope, desktop);
    match order {
        Some(_) if own.is_empty() => Vec::new(),
        Some(names) if !names.is_empty() => names,
        _ => own.iter().map(|&name| name.to_string()).collect(),
    }
}

pub struct Command {
    pub argv: Vec<String>,
    pub env: Vec<(&'static str, String)>,
}

pub fn windows_command(
    helper: &str,
    title: &str,
    start: &str,
    name: &str,
    kind: String,
) -> Command {
    let filter = if name.is_empty() {
        "All files|*.*".to_string()
    } else {
        format!("{name}|{name}|Programs (*.exe)|*.exe|All files|*.*")
    };
    // The helper receives only data. Keep user strings off the command line.
    Command {
        argv: vec![helper.into()],
        env: vec![
            ("BNGE_PICK_TITLE", title.into()),
            ("BNGE_PICK_START", start.into()),
            ("BNGE_PICK_FILTER", filter),
            ("BNGE_PICK_KIND", kind),
        ],
    }
}

pub fn linux_command(tool: &str, folder: bool, title: &str, start: &str) -> Option<Command> {
    let argv = match tool {
        "zenity" => {
            let mut args = vec![
                tool.into(),
                "--file-selection".into(),
                "--title".into(),
                title.into(),
                "--filename".into(),
                format!("{}/", start.trim_end_matches('/')),
            ];
            if folder {
                args.push("--directory".into())
            }
            args
        }
        "kdialog" => {
            let flag = if folder {
                "--getexistingdirectory"
            } else {
                "--getopenfilename"
            };
            vec![
                tool.into(),
                flag.into(),
                start.into(),
                "--title".into(),
                title.into(),
            ]
        }
        _ => return None,
    };
    Some(Command {
        argv,
        env: Vec::new(),
    })
}

pub fn result(code: i64, output: &str) -> (&'static str, Option<&str>) {
    if code == 0 {
        let last = output
            .trim_matches(space)
            .rsplit([
                '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                '\u{2029}',
            ])
            .next()
            .unwrap_or("")
            .trim_matches(space);
        if !last.is_empty() {
            return ("ok", Some(last));
        }
    }
    if code <= 1 {
        ("cancel", None)
    } else {
        ("none", None)
    }
}

/// A skipped question, missing window and cancelled window are distinct.
/// Only a missing window switches subsequent attempts to text entry.
pub trait Console {
    type Error;
    type Value;
    fn read(&mut self, window: bool) -> Result<Option<String>, Self::Error>;
    fn browse(&mut self) -> Result<(String, Option<String>), Self::Error>;
    fn notice(&mut self, index: usize, path: Option<&str>) -> Result<(), Self::Error>;
    fn accept(&mut self, path: &str) -> Result<Option<Self::Value>, Self::Error>;
}

// Without a picker, Windows may receive a rooted path with no drive (e.g.
// /Games). Supply the current volume, but leave expansion and validation
// to the caller. In particular, "default" is a command for the game folder.
fn rooted_tail(answer: &str) -> Option<&str> {
    let tail = answer.strip_prefix(['/', '\\'])?;
    if tail.starts_with(['/', '\\']) {
        return None; // UNC and device paths already specify their root.
    }
    Some(tail)
}

fn text_path(answer: &str, root: impl FnOnce() -> Option<String>) -> Option<String> {
    let tail = rooted_tail(answer)?;
    let mut path = root()?;
    path.push_str(tail);
    Some(path)
}

/// None ends the question. An empty answer requests the picker.
/// A rooted path needs the current drive only in text-only mode.
pub fn path_entry(input: &str, window: bool) -> Option<(&str, bool)> {
    let answer = input.trim_matches(space);
    if answer.eq_ignore_ascii_case("s")
        || answer.eq_ignore_ascii_case("skip")
        || (answer.is_empty() && !window)
    {
        return None;
    }
    Some((answer, !window && rooted_tail(answer).is_some()))
}

pub fn prompt<C: Console>(ui: &mut C, tries: i64) -> Result<Option<C::Value>, C::Error> {
    prompt_with_root(ui, tries, || {
        if cfg!(windows) {
            std::path::absolute(r"\")
                .ok()?
                .into_os_string()
                .into_string()
                .ok()
        } else {
            None
        }
    })
}

fn prompt_with_root<C: Console>(
    ui: &mut C,
    tries: i64,
    root: impl Fn() -> Option<String>,
) -> Result<Option<C::Value>, C::Error> {
    let mut window = true;
    for _ in 0..tries {
        let Some(input) = ui.read(window)? else { break };
        let Some((answer, rooted)) = path_entry(&input, window) else {
            break;
        };
        let picked;
        let path = if answer.is_empty() {
            let (state, value) = ui.browse()?;
            if state == "none" {
                ui.notice(0, None)?;
                window = false;
                continue;
            }
            if state == "cancel" {
                ui.notice(1, None)?;
                continue;
            }
            picked = value.unwrap_or_default();
            &picked
        } else {
            answer
        };
        let resolved = if rooted { text_path(path, &root) } else { None };
        if let Some(value) = ui.accept(resolved.as_deref().unwrap_or(path))? {
            return Ok(Some(value));
        }
        ui.notice(2, Some(path))?;
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn paths() {
        assert!(drive_relative(" \"D:cache\" ", char::is_alphabetic));
        assert!(!drive_relative(r"D:\cache", char::is_alphabetic));
        assert!(!drive_relative("D:/cache", char::is_alphabetic));
        assert!(!reset("'default'", false));
        assert!(reset("\"DEFAULT\"", true));
        assert_eq!(typed(" \"' a b '\" "), "a b");
        assert_eq!(launch_mode("Steam"), None);
    }
    #[test]
    fn windows_title_is_never_code() {
        let cmd = windows_command(
            "powershell.exe",
            "$title",
            "C:\\Games",
            "Game.exe",
            "static".into(),
        );
        assert!(!cmd.argv.iter().any(|a| a.contains("$title")));
        assert_eq!(cmd.env[0], ("BNGE_PICK_TITLE", "$title".into()));
    }
    #[test]
    fn isolated_windows_picker() {
        let exe = r"C:\BeamNG Earth\earth-picker.exe";
        let file = windows_command(exe, "$title", "D:\\", "Game.exe", "file".into());
        assert_eq!(file.argv, [exe]);
        assert_eq!(
            file.env,
            [
                ("BNGE_PICK_TITLE", "$title".into()),
                ("BNGE_PICK_START", "D:\\".into()),
                (
                    "BNGE_PICK_FILTER",
                    "Game.exe|Game.exe|Programs (*.exe)|*.exe|All files|*.*".into()
                ),
                ("BNGE_PICK_KIND", "file".into()),
            ]
        );
        let folder = windows_command(exe, "", "", "", "folder".into());
        assert_eq!(folder.env[2].1, "All files|*.*");
        assert_eq!(folder.env[3].1, "folder");
    }
    #[test]
    fn no_desktop_or_cancel() {
        assert!(tools(true, false, "KDE:gamescope").is_empty());
        assert_eq!(tools(true, false, "KDE")[0], "kdialog");
        assert!(tools(false, false, "").is_empty());
        let zenity_first = || Some(vec!["zenity".to_string(), "kdialog".to_string()]);
        assert_eq!(tools_in_order(true, false, "KDE", None)[0], "kdialog");
        assert_eq!(
            tools_in_order(true, false, "KDE", zenity_first())[0],
            "zenity"
        );
        assert!(tools_in_order(true, true, "KDE", zenity_first()).is_empty());
        assert!(tools_in_order(false, false, "KDE", zenity_first()).is_empty());
        assert_eq!(result(-1, "old data"), ("cancel", None));
        assert_eq!(result(0, "warn\r\n /tmp/雪 \r\n"), ("ok", Some("/tmp/雪")));
        assert_eq!(result(2, ""), ("none", None));
        assert_eq!(
            linux_command("zenity", true, "T", "/tmp///").unwrap().argv[5],
            "/tmp/"
        );
    }

    #[test]
    fn text_mode_respects_commands_and_explicit_volumes() {
        for input in [
            "default",
            "\"default\"",
            "'default'",
            "C:relative",
            r"C:\Games",
            "//share/games",
            r"\\server\share",
            r"\\?\D:\Games",
            "~/games",
            "folder",
            "$HOME/games",
            "%TEMP%",
            "\"/quoted\"",
        ] {
            assert_eq!(
                text_path(input, || panic!("unexpected lookup for {input}")),
                None
            );
        }
        assert_eq!(text_path("/typed", || None), None);
        assert_eq!(
            text_path(r"\雪", || Some(r"D:\".into())).as_deref(),
            Some(r"D:\雪")
        );
    }

    #[test]
    fn resolve_only_text_entered_after_no_window() {
        struct Entry {
            state: &'static str,
            answers: std::collections::VecDeque<&'static str>,
            notices: Vec<(usize, Option<String>)>,
        }
        impl Console for Entry {
            type Error = ();
            type Value = String;

            fn read(&mut self, _window: bool) -> Result<Option<String>, ()> {
                Ok(self.answers.pop_front().map(String::from))
            }
            fn browse(&mut self) -> Result<(String, Option<String>), ()> {
                Ok((
                    self.state.into(),
                    (self.state == "ok").then(|| "/picked".into()),
                ))
            }
            fn notice(&mut self, i: usize, value: Option<&str>) -> Result<(), ()> {
                self.notices.push((i, value.map(String::from)));
                Ok(())
            }
            fn accept(&mut self, value: &str) -> Result<Option<String>, ()> {
                Ok((!value.ends_with("missing")).then(|| value.into()))
            }
        }
        for (state, answers, expected) in [
            ("none", vec!["", "/missing", "/typed"], r"D:\typed"),
            ("none", vec!["", "default"], "default"),
            ("none", vec!["/typed"], "/typed"),
            ("cancel", vec!["", "/typed"], "/typed"),
            ("ok", vec![""], "/picked"),
        ] {
            let mut ui = Entry {
                state,
                answers: answers.into(),
                notices: vec![],
            };
            let result = prompt_with_root(&mut ui, 3, || Some(r"D:\".into())).unwrap();
            assert_eq!(result.as_deref(), Some(expected));
            if expected == r"D:\typed" {
                assert_eq!(ui.notices, [(0, None), (2, Some("/missing".into()))]);
            }
        }
    }
}
