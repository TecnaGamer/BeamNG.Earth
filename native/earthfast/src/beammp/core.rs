//! Local BeamMP launch preferences, discovery and current-attempt logs.
//! Searching a player build is deliberately limited to one visible parent.
use std::{
    collections::HashSet,
    ffi::OsStr,
    fs::{self, File},
    io::{self, Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

pub fn mod_path(user: &Path, relative: &Path) -> PathBuf {
    let fallback = user.join(relative);
    if let (Some(parent), Some(name)) = (fallback.parent(), fallback.file_name()) {
        if let Ok(entries) = fs::read_dir(parent) {
            for entry in entries.flatten() {
                if entry.file_name().eq_ignore_ascii_case(name) {
                    return entry.path();
                }
            }
        }
    }
    fallback
}

const NAME: &str = "BeamMP-Launcher";
fn launch_dir(name: &OsStr) -> bool {
    let b = name.as_encoded_bytes();
    let Some(prefix) = b.get(..NAME.len()) else {
        return false;
    };
    let tail = &b[NAME.len()..];
    prefix.eq_ignore_ascii_case(NAME.as_bytes())
        && (tail.is_empty()
            || (tail.first() == Some(&b'-')
                && tail.get(1).is_some_and(u8::is_ascii_digit)
                && tail[2..].iter().all(|c| c.is_ascii_digit() || *c == b'.')))
}

fn inside(dir: &Path, exe: &OsStr) -> [PathBuf; 3] {
    [
        dir.join(exe),
        dir.join("bin").join(exe),
        dir.join("build").join(exe),
    ]
}

pub fn local(path: PathBuf, exe: &OsStr) -> Option<PathBuf> {
    if path.is_dir() {
        // Keep the first file even if it lacks execute permission. Do not
        // silently remember a different binary in that case.
        inside(&path, exe).into_iter().find(|p| p.is_file())
    } else {
        path.is_file().then_some(path)
    }
}

fn list(parent: &Path, mut children: Option<&mut Vec<PathBuf>>) -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(entries) = fs::read_dir(parent) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            if launch_dir(&name) {
                dirs.push(entry.path());
            } else if let Some(children) = children.as_mut() {
                if name.as_encoded_bytes().starts_with(b".") {
                    continue;
                }
                // Most entries expose their type in the directory listing.
                // Follow symlinks just as os.path.isdir did.
                let directory = match entry.file_type() {
                    Ok(t) if !t.is_symlink() => t.is_dir(),
                    _ => entry.path().is_dir(),
                };
                if directory {
                    children.push(entry.path());
                }
            }
        }
    }
    dirs.sort_unstable_by(|a, b| a.as_os_str().cmp(b.as_os_str()));
    dirs
}

pub fn automatic(
    data: &Path,
    home: &Path,
    appdata: Option<PathBuf>,
    exe: &OsStr,
    windows: bool,
) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if windows {
        let roaming = appdata.unwrap_or_else(|| home.join("AppData").join("Roaming"));
        out.push(roaming.join(NAME).join(exe));
    }
    out.push(data.join("beammp").join(exe));
    if !windows {
        out.push(home.join(exe));
        out.push(home.join(".local").join("bin").join(exe));
        // Scan home just once for both direct builds and nested parents.
        let mut children = Vec::new();
        let mut dirs = list(home, Some(&mut children));
        children.sort_unstable_by(|a, b| a.as_os_str().cmp(b.as_os_str()));
        dirs.extend(list(&home.join(".local").join("share"), None));
        for parent in children {
            dirs.extend(list(&parent, None));
        }
        for dir in dirs {
            out.extend(inside(&dir, exe));
        }
    }
    out
}

pub fn unique(paths: &mut Vec<PathBuf>) {
    // Preserve distinct spellings and symlinks, as the launcher's path list does.
    let mut seen = HashSet::with_capacity(paths.len());
    paths.retain(|p| seen.insert(p.as_os_str().to_owned()));
}

// Match os.path.getmtime's floating-point ties, including sub-microsecond
// differences on a modern filesystem.
fn seconds(time: SystemTime) -> f64 {
    let ns = match time.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    };
    ns.div_euclid(1_000_000_000) as f64 + ns.rem_euclid(1_000_000_000) as f64 * 1e-9
}

pub fn newest<E>(
    paths: Vec<PathBuf>,
    mut executable: impl FnMut(&Path) -> Result<bool, E>,
) -> Result<Option<PathBuf>, E> {
    let mut best = None;
    let mut latest = f64::NEG_INFINITY;
    for path in paths {
        let Ok(meta) = fs::metadata(&path) else {
            continue;
        };
        if !meta.is_file() || !executable(&path)? {
            continue;
        }
        let Ok(time) = meta.modified() else { continue };
        let time = seconds(time);
        if time > latest {
            latest = time;
            best = Some(path);
        }
    }
    Ok(best)
}

const TAIL: u64 = 65_536;
fn tail(path: &Path) -> io::Result<Vec<u8>> {
    let mut file = File::open(path)?;
    let end = file.seek(SeekFrom::End(0))?;
    file.seek(SeekFrom::Start(end.saturating_sub(TAIL)))?;
    let mut bytes = Vec::with_capacity(end.min(TAIL) as usize);
    file.take(TAIL).read_to_end(&mut bytes)?;
    Ok(bytes)
}

pub fn read_log(path: &Path, exe: Option<&Path>, string_path: bool) -> String {
    let native = exe
        .and_then(Path::parent)
        .map(|p| p.join("Launcher.log"))
        .filter(|p| {
            if string_path && path.as_os_str() == p.as_os_str() {
                return false;
            }
            let modified = |p: &Path| fs::metadata(p).and_then(|m| m.modified()).map(seconds);
            matches!((modified(p), modified(path)), (Ok(log),Ok(start)) if log >= start)
        });
    let mut out = String::new();
    let mut found = false;
    for input in std::iter::once(path).chain(native.as_deref()) {
        if let Ok(bytes) = tail(input) {
            if found {
                out.push('\n');
            }
            out.push_str(&String::from_utf8_lossy(&bytes));
            found = true;
        }
    }
    out
}

fn whitespace(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

pub fn version(text: &str) -> Option<&str> {
    let mut best = None;
    for prefix in ["BeamMP Launcher v", "Launcher Version"] {
        for (start, _) in text.match_indices(prefix) {
            let mut after = &text[start + prefix.len()..];
            if prefix == "Launcher Version" {
                let Some(value) = after.trim_start_matches(whitespace).strip_prefix(':') else {
                    continue;
                };
                after = value.trim_start_matches(whitespace);
            }
            if after.as_bytes().first().is_some_and(u8::is_ascii_digit) {
                let n = after
                    .bytes()
                    .take_while(|c| c.is_ascii_digit() || *c == b'.')
                    .count();
                if best.is_none_or(|(i, _)| start < i) {
                    best = Some((start, &after[..n]));
                }
                break;
            }
        }
    }
    best.map(|(_, version)| version)
}

pub fn incompatible(text: &str, error: &str, minimum: isize) -> bool {
    minimum <= 0 || text.matches(error).nth(minimum as usize - 1).is_some()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn folders() {
        for dir in [
            "BeamMP-Launcher",
            "BEAMMP-launcher-1.",
            "BeamMP-Launcher-2.8.1",
        ] {
            assert!(launch_dir(OsStr::new(dir)));
        }
        for dir in [
            "",
            "BeamMP-Launcher-",
            "BeamMP-Launcher.bak",
            "BeamMP-Launcher-.3",
            "BeamMP-Launcher-٣",
        ] {
            assert!(!launch_dir(OsStr::new(dir)));
        }
    }
    #[test]
    fn first_valid_version() {
        assert_eq!(
            version("Launcher Version:bad BeamMP Launcher v1.2..."),
            Some("1.2...")
        );
        assert_eq!(
            version("Launcher Version\u{1f}:\t3.0 BeamMP Launcher v4"),
            Some("3.0")
        );
        assert_eq!(version("BeamMP Launcher v.2"), None);
        assert!(incompatible("ababab", "ab", 3));
        assert!(!incompatible("ab", "ab", 2));
        assert!(incompatible("", "ab", 0));
    }
    #[test]
    fn windows_order_and_spelling() {
        let home = Path::new("user");
        let mut list = automatic(Path::new("app"), home, None, OsStr::new("x.exe"), true);
        assert_eq!(
            list[0],
            home.join("AppData")
                .join("Roaming")
                .join(NAME)
                .join("x.exe")
        );
        list.push(list[1].clone());
        unique(&mut list);
        assert_eq!(list.len(), 2);
    }
}
