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

pub mod permission;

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

pub mod linux_question;

pub struct Command {
    pub argv: Vec<String>,
    pub env: Vec<(&'static str, String)>,
}

/// The Windows file or folder window: program is our own picker, or PowerShell with its encoded script (static; the
/// player's data reaches either one only through the environment).
pub fn windows_command(
    program: &str,
    title: &str,
    start: &str,
    name: &str,
    folder: bool,
    script: Option<String>,
) -> Command {
    let filter = if name.is_empty() {
        "All files|*.*".to_string()
    } else {
        format!("{name}|{name}|Programs (*.exe)|*.exe|All files|*.*")
    };
    let mut argv = vec![program.to_string()];
    if let Some(script) = script {
        argv.extend(["-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand"].map(String::from));
        argv.push(script);
    }
    let kind = if folder { "folder" } else { "file" };
    Command {
        argv,
        env: vec![
            ("BNGE_PICK_TITLE", title.into()),
            ("BNGE_PICK_START", start.into()),
            ("BNGE_PICK_FILTER", filter),
            ("BNGE_PICK_KIND", kind.into()),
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

/// What the player typed at the console's path question: None ends it (skipped, or nothing typed where no window can
/// open), "" asks for the system's window, anything else is the path.
pub fn path_entry(input: &str, window: bool) -> Option<&str> {
    let answer = input.trim_matches(space);
    let skip = answer.eq_ignore_ascii_case("s") || answer.eq_ignore_ascii_case("skip");
    (!skip && (window || !answer.is_empty())).then_some(answer)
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
        let ps = windows_command(
            "powershell.exe",
            "$title",
            "C:\\Games",
            "Game.exe",
            false,
            Some("static".into()),
        );
        assert_eq!(
            ps.argv,
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-STA",
                "-EncodedCommand",
                "static"
            ]
        );
        assert_eq!(
            ps.env,
            [
                ("BNGE_PICK_TITLE", "$title".to_string()),
                ("BNGE_PICK_START", "C:\\Games".into()),
                (
                    "BNGE_PICK_FILTER",
                    "Game.exe|Game.exe|Programs (*.exe)|*.exe|All files|*.*".into()
                ),
                ("BNGE_PICK_KIND", "file".into()),
            ]
        );
        let exe = r"C:\BeamNG Earth\earth-picker.exe";
        let own = windows_command(exe, "$title", "", "", true, None);
        assert_eq!(own.argv, [exe]);
        assert_eq!(own.env[2].1, "All files|*.*");
        assert_eq!(own.env[3].1, "folder");
    }
    #[test]
    fn typed_answers() {
        assert_eq!(path_entry(" /games/x \n", true), Some("/games/x"));
        assert_eq!(path_entry(" ", true), Some(""));
        assert_eq!(path_entry(" ", false), None);
        for skip in ["s", " Skip "] {
            assert_eq!(path_entry(skip, true), None);
            assert_eq!(path_entry(skip, false), None);
        }
        assert_eq!(path_entry("/x", false), Some("/x"));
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
}
