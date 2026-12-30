//! Console selection and launcher.log retention. The server has a separate
//! numbered log and must never feed its output to this tee.
use std::ffi::{OsStr, OsString};
#[cfg(test)]
use std::fs::OpenOptions;
#[cfg(test)]
use std::io::{self, Read, Seek, SeekFrom, Write};
#[cfg(test)]
use std::path::Path;

pub const MARKER: &str = "BNGEARTH_TERMINAL";

pub fn can_open<E>(mut set: impl FnMut(&str) -> Result<bool, E>) -> Result<bool, E> {
    Ok(!set(MARKER)? && (set("DISPLAY")? || set("WAYLAND_DISPLAY")?))
}

pub fn own<E>(
    marked: bool,
    windows: bool,
    process_count: impl FnOnce() -> Result<Option<i32>, E>,
) -> Result<bool, E> {
    Ok(marked || (windows && process_count()?.is_some_and(|n| n <= 2)))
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

/// Stable desktop priority without sorting or cloning candidate argument lists.
pub fn ordered<'a>(
    desktop: &str,
    candidates: &'a [Terminal],
) -> impl Iterator<Item = &'a Terminal> {
    let kde = desktop.contains("KDE");
    let gnome = desktop.contains("GNOME");
    let preferred = move |name: &OsStr| {
        (kde && name == "konsole") || (gnome && (name == "kgx" || name == "gnome-terminal"))
    };
    let first = candidates.iter().filter(move |(name, _)| preferred(name));
    let rest = candidates.iter().filter(move |(name, _)| !preferred(name));
    first.chain(rest)
}

#[cfg(test)]
/// A configured terminal gets its own -e attempt, even if it also has a
/// desktop-specific invocation further down the list.
pub fn open<E, Env>(
    desktop: &str,
    configured: Option<OsString>,
    candidates: &[Terminal],
    command: &[OsString],
    mut which: impl FnMut(&OsStr) -> Result<Option<OsString>, E>,
    clean: impl FnOnce() -> Result<Env, E>,
    mut spawn: impl FnMut(&[OsString], &Env) -> Result<bool, E>,
) -> Result<bool, E> {
    let custom = match configured.filter(|s| !s.is_empty()) {
        Some(name) if which(&name)?.is_some() => Some((name, vec![OsString::from("-e")])),
        _ => None,
    };
    let env = clean()?;
    let mut argv = Vec::with_capacity(command.len() + 3);
    for (name, flags) in custom.iter().chain(ordered(desktop, candidates)) {
        if let Some(path) = which(name)? {
            argv.clear();
            argv.push(path);
            argv.extend_from_slice(flags);
            argv.extend_from_slice(command);
            if spawn(&argv, &env)? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

pub fn keep_bytes(length: u64, limit: usize) -> Option<usize> {
    (length > limit as u64).then(|| limit.div_ceil(2))
}

#[cfg(test)]
/// Keep the last half only once the previous starts exceed the byte limit.
/// Use one file handle and read a bounded snapshot before changing any bytes.
pub fn trim(path: &Path, limit: usize) -> io::Result<()> {
    let mut file = OpenOptions::new().read(true).write(true).open(path)?;
    let length = file.metadata()?.len();
    let Some(keep) = keep_bytes(length, limit) else {
        return Ok(());
    };
    file.seek(SeekFrom::Start(length - keep as u64))?;
    let mut tail = vec![0; keep];
    file.read_exact(&mut tail)?;
    if file.metadata()?.len() != length {
        // Another start has already appended to or trimmed this log.
        return Ok(());
    }
    file.rewind()?;
    file.write_all(&tail)?;
    file.set_len(keep as u64)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn display_and_recursion_guard() {
        assert_eq!(
            can_open(|key| Ok::<_, ()>(key == "WAYLAND_DISPLAY")),
            Ok(true)
        );
        assert_eq!(
            can_open(|key| {
                assert_eq!(key, MARKER);
                Ok::<_, ()>(true)
            }),
            Ok(false)
        );
        assert_eq!(can_open(|_| Ok::<_, ()>(false)), Ok(false));
    }

    #[test]
    fn process_count_only_needed_for_unmarked_windows() {
        assert_eq!(own::<()>(true, true, || panic!()), Ok(true));
        assert_eq!(own::<()>(false, false, || panic!()), Ok(false));
        for (count, expected) in [
            (None, false),
            (Some(0), true),
            (Some(2), true),
            (Some(3), false),
        ] {
            assert_eq!(own::<()>(false, true, || Ok(count)), Ok(expected));
        }
    }

    #[test]
    fn configured_failure_then_desktop_fallback() {
        let app = launcher(
            Some("/image file".into()),
            "python".into(),
            Some("script.py".into()),
            vec!["one arg".into()],
        );
        let terminals = [
            ("konsole".into(), vec!["-e".into()]),
            ("kgx".into(), vec!["--".into()]),
        ];
        let mut calls = Vec::new();
        let result = open::<(), _>(
            "X:GNOME",
            Some("preferred".into()),
            &terminals,
            &app,
            |name| Ok(Some(name.to_owned())),
            || Ok(()),
            |argv, _| {
                calls.push(argv.to_owned());
                Ok(calls.len() == 2)
            },
        );
        assert_eq!(result, Ok(true));
        assert_eq!(calls[0], ["preferred", "-e", "/image file", "one arg"]);
        assert_eq!(calls[1], ["kgx", "--", "/image file", "one arg"]);
    }

    #[test]
    fn tail_uses_bytes_and_rounds_odd_limits_up() {
        let path = std::env::temp_dir().join(format!("launcher-log-{}-test", std::process::id()));
        let mut out = OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&path)
            .unwrap();
        out.write_all(b"ab\xffcd").unwrap();
        drop(out);
        trim(&path, 5).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"ab\xffcd");
        trim(&path, 3).unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"cd");
        std::fs::remove_file(path).unwrap();
    }
}
