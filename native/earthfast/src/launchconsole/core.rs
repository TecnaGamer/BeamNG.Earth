//! Console selection and launcher.log retention. The server has a separate
//! numbered log and must never feed its output to the launcher's.
use std::ffi::OsString;

pub fn can_open(marked: bool, display: bool, wayland: bool) -> bool {
    !marked && (display || wayland)
}

/// count: the processes on this console, None when they could not be asked for.
pub fn own(marked: bool, windows: bool, count: Option<i32>) -> bool {
    marked || (windows && count.is_some_and(|n| n <= 2))
}

pub fn launcher(
    appimage: Option<OsString>,
    executable: OsString,
    script: Option<OsString>,
    args: Vec<OsString>,
) -> Vec<OsString> {
    let mut command = Vec::with_capacity(args.len() + 2);
    if let Some(image) = appimage.filter(|p| !p.is_empty()) {
        command.push(image);
    } else {
        command.push(executable);
        command.extend(script);
    }
    command.extend(args);
    command
}

pub type Terminal = (OsString, Vec<OsString>);

/// The desktop's own terminals first, else in the given order. A configured terminal gets its own -e attempt, even if
/// it also has a desktop-specific invocation further down the list.
pub fn ordered(
    desktop: &str,
    configured: Option<OsString>,
    candidates: Vec<Terminal>,
) -> Vec<Terminal> {
    let kde = desktop.contains("KDE");
    let gnome = desktop.contains("GNOME");
    let (first, rest): (Vec<Terminal>, Vec<Terminal>) =
        candidates.into_iter().partition(|(name, _)| {
            (kde && name == "konsole") || (gnome && (name == "kgx" || name == "gnome-terminal"))
        });
    configured
        .map(|name| (name, vec![OsString::from("-e")]))
        .into_iter()
        .chain(first)
        .chain(rest)
        .collect()
}

/// Keep the last half only once the previous starts exceed the byte limit.
pub fn keep_bytes(length: u64, limit: u64) -> Option<u64> {
    (length > limit).then(|| limit.div_ceil(2))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn display_and_recursion_guard() {
        assert!(can_open(false, false, true));
        assert!(can_open(false, true, false));
        assert!(!can_open(false, false, false));
        assert!(!can_open(true, true, true));
    }

    #[test]
    fn owned_console() {
        assert!(own(true, true, None));
        assert!(own(true, false, None));
        assert!(!own(false, false, Some(1)));
        for (count, expected) in [
            (None, false),
            (Some(0), true),
            (Some(2), true),
            (Some(3), false),
        ] {
            assert_eq!(own(false, true, count), expected);
        }
    }

    #[test]
    fn own_command() {
        let args = || vec![OsString::from("one arg")];
        let script = || Some(OsString::from("script.py"));
        assert_eq!(
            launcher(
                Some("/image file".into()),
                "python".into(),
                script(),
                args()
            ),
            ["/image file", "one arg"]
        );
        assert_eq!(
            launcher(Some("".into()), "python".into(), script(), args()),
            ["python", "script.py", "one arg"]
        );
        assert_eq!(
            launcher(None, "app".into(), None, args()),
            ["app", "one arg"]
        );
    }

    #[test]
    fn configured_then_desktop_then_list_order() {
        let names = |desktop: &str, configured: Option<&str>| -> Vec<OsString> {
            let list: Vec<Terminal> = ["konsole", "kgx", "gnome-terminal", "xterm"]
                .iter()
                .map(|n| (OsString::from(n), vec![OsString::from("--")]))
                .collect();
            let got = ordered(desktop, configured.map(OsString::from), list);
            if configured.is_some() {
                assert_eq!(got[0].1, ["-e"]);
            }
            got.into_iter().map(|(name, _)| name).collect()
        };
        assert_eq!(
            names("X:GNOME", Some("konsole")),
            ["konsole", "kgx", "gnome-terminal", "konsole", "xterm"]
        );
        assert_eq!(
            names("KDE", None),
            ["konsole", "kgx", "gnome-terminal", "xterm"]
        );
        assert_eq!(
            names("", None),
            ["konsole", "kgx", "gnome-terminal", "xterm"]
        );
    }

    #[test]
    fn half_the_limit_rounded_up() {
        assert_eq!(keep_bytes(5, 5), None);
        assert_eq!(keep_bytes(6, 5), Some(3));
        assert_eq!(keep_bytes(9, 4), Some(2));
    }
}
