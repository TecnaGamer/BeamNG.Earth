//! Steam client and runtime selection for the Linux launcher.
//! The process and filesystem operations used here are read-only.
use std::path::{Path, PathBuf};

pub enum Source {
    PidFile,
    ProcessList,
}

pub fn running<E>(
    homes: &[PathBuf],
    mut read: impl FnMut(&Path, Source) -> Result<Option<String>, E>,
    entries: impl FnOnce() -> Result<Vec<String>, E>,
    parse: impl Fn(&str) -> Result<Option<String>, E>,
) -> Result<bool, E> {
    // A PID can have been reused. Always confirm the process name, even for
    // the client's own pidfile. Keep the container and host search order.
    for home in homes {
        for relative in [
            ".steam/steam.pid",
            ".var/app/com.valvesoftware.Steam/.steam/steam.pid",
        ] {
            let Some(text) = read(&home.join(relative), Source::PidFile)? else {
                continue;
            };
            let Some(pid) = parse(text.trim())? else {
                continue;
            };
            if read(Path::new(&format!("/proc/{pid}/comm")), Source::PidFile)?
                .is_some_and(|s| s.trim() == "steam")
            {
                return Ok(true);
            }
        }
    }
    // A Flatpak client's pidfile can be in another PID namespace. Fall back
    // only after exhausting the known homes, and stop at the first match.
    for entry in entries()? {
        if !entry.is_empty()
            && entry.bytes().all(|b| b.is_ascii_digit())
            && read(
                Path::new(&format!("/proc/{entry}/comm")),
                Source::ProcessList,
            )?
            .is_some_and(|s| s.trim() == "steam")
        {
            return Ok(true);
        }
    }
    Ok(false)
}

pub fn runtime<E>(
    exe: &Path,
    executable: impl FnOnce(&Path) -> Result<bool, E>,
) -> Result<Option<PathBuf>, E> {
    let common = exe.ancestors().take(4).last().unwrap_or(exe);
    let entry = common
        .join("SteamLinuxRuntime_sniper")
        .join("_v2-entry-point");
    Ok((entry.is_file() && executable(&entry)?).then_some(entry))
}

/// Gamescope needs the overlay from the first matching Steam library.
pub fn overlay(roots: &[PathBuf]) -> Option<PathBuf> {
    roots
        .iter()
        .map(|root| root.join("ubuntu12_64").join("gameoverlayrenderer.so"))
        .find(|p| p.is_file())
}

pub fn gamescope<E>(mut get: impl FnMut(&str) -> Result<Option<String>, E>) -> Result<bool, E> {
    Ok(
        get("GAMESCOPE_WAYLAND_DISPLAY")?.is_some_and(|v| !v.is_empty())
            || get("XDG_CURRENT_DESKTOP")?.as_deref() == Some("gamescope"),
    )
}

pub fn sandboxed<E>(
    exe: &Path,
    home: &Path,
    real: impl Fn(&Path) -> Result<PathBuf, E>,
) -> Result<bool, E> {
    let resolved = real(exe)?;
    for parent in [home.join(".var").join("app"), home.join("snap")] {
        let parent = real(&parent)?;
        if resolved != parent && resolved.starts_with(parent) {
            return Ok(true);
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn integer(text: &str) -> Result<Option<String>, ()> {
        Ok(text.parse::<i64>().ok().map(|n| n.to_string()))
    }

    #[test]
    fn client_pid_avoids_enumeration() {
        let result = running(
            &["/game".into()],
            |p, _| {
                Ok(match p {
                    p if p == Path::new("/game/.steam/steam.pid") => Some(" 42\n".into()),
                    p if p == Path::new("/proc/42/comm") => Some("steam\n".into()),
                    _ => panic!(),
                })
            },
            || panic!(),
            integer,
        );
        assert_eq!(result, Ok(true));
    }

    #[test]
    fn reused_pid_and_container_fallback() {
        let result = running(
            &["/game".into()],
            |p, _| {
                Ok(match p {
                    p if p == Path::new("/game/.steam/steam.pid") => Some("42".into()),
                    p if p == Path::new("/proc/42/comm") => Some("other".into()),
                    p if p == Path::new("/proc/77/comm") => Some("steam".into()),
                    _ => None,
                })
            },
            || Ok(vec!["self".into(), "77".into()]),
            integer,
        );
        assert_eq!(result, Ok(true));
    }

    #[test]
    fn sandbox_root_is_a_directory_boundary() {
        let check = |exe: &str| {
            sandboxed(Path::new(exe), Path::new("/home"), |p| {
                Ok::<_, ()>(p.to_owned())
            })
            .unwrap()
        };
        assert!(check("/home/.var/app/game"));
        assert!(check("/home/snap/game"));
        assert!(!check("/home/snapshots/game"));
        assert!(!check("/home/snap"));
    }

    #[test]
    fn gamescope_display_short_circuits_the_desktop_check() {
        assert_eq!(
            gamescope(|k| {
                assert_eq!(k, "GAMESCOPE_WAYLAND_DISPLAY");
                Ok::<_, ()>(Some("0".into()))
            }),
            Ok(true)
        );
    }
}
