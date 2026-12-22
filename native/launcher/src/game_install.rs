//! Local BeamNG discovery. Inspect only the store records provided by the
//! caller. Never run a command or select between different installations.
use std::{
    collections::HashSet,
    fs,
    io::Read,
    path::{Component, Path, PathBuf},
};
pub const WIN_LAUNCHER: &str = "BeamNG.drive.exe";
pub const WIN_GAME: &str = "Bin64/BeamNG.drive.x64.exe";
pub const LINUX_GAME: &str = "BinLinux/BeamNG.drive.x64";
pub const MANIFEST_MAX: u64 = 1 << 20;

pub fn normalized(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    #[cfg(unix)]
    let double = {
        use std::os::unix::ffi::OsStrExt;
        let s = path.as_os_str().as_bytes();
        s.starts_with(b"//") && !s.starts_with(b"///")
    };
    for part in path.components() {
        match part {
            Component::CurDir => (),
            Component::ParentDir if out.file_name().is_some() => {
                out.pop();
            }
            Component::ParentDir if out.has_root() => (),
            #[cfg(unix)]
            Component::RootDir if double => out.push("//"),
            _ => out.push(part.as_os_str()),
        }
    }
    if out.as_os_str().is_empty() {
        out.push(".");
    }
    out
}

fn key(path: &Path) -> PathBuf {
    let p = normalized(path);
    let p = fs::canonicalize(&p).unwrap_or(p);
    #[cfg(windows)]
    let p = PathBuf::from(p.to_string_lossy().to_lowercase());
    p
}

pub fn executable(root: &Path, windows: bool, direct: bool) -> PathBuf {
    let file = if !windows {
        LINUX_GAME
    } else if direct {
        WIN_GAME
    } else {
        WIN_LAUNCHER
    };
    root.join(Path::new(file).components().collect::<PathBuf>())
}

fn valid(root: &Path, windows: bool) -> bool {
    !root.as_os_str().is_empty() && executable(root, windows, false).is_file()
}

fn library_paths(text: &str) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    let mut rest = text;
    while let Some((_, after)) = rest.split_once("\"path\"") {
        rest = after;
        let tail = after
            .trim_start_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
        if tail.len() == after.len() {
            continue;
        }
        if let Some((s, suffix)) = tail.strip_prefix('"').and_then(|s| s.split_once('"')) {
            if !s.is_empty() {
                paths.push(PathBuf::from(s.replace("\\\\", "\\")));
                rest = suffix;
            }
        }
    }
    paths
}

fn steam_libraries(root: &Path) -> Vec<PathBuf> {
    let mut paths = vec![root.to_owned()];
    if let Ok(bytes) = fs::read(root.join("steamapps/libraryfolders.vdf")) {
        paths.extend(library_paths(&String::from_utf8_lossy(&bytes)));
    }
    paths
}

/// Search each home in the installer's existing order, expanding a root's
/// library list before moving on to the next one. Links keep their first spelling.
pub fn steam_roots(homes: &[PathBuf]) -> Vec<PathBuf> {
    let mut seen = HashSet::new();
    let mut out = vec![];
    for home in homes {
        for suffix in [
            ".steam/steam",
            ".steam/root",
            ".local/share/Steam",
            ".var/app/com.valvesoftware.Steam/.local/share/Steam",
            "snap/steam/common/.local/share/Steam",
        ] {
            let root = home.join(Path::new(suffix).components().collect::<PathBuf>());
            if !root.is_dir() {
                continue;
            }
            for lib in steam_libraries(&root) {
                if lib.is_dir() && seen.insert(key(&lib)) {
                    out.push(lib);
                }
            }
        }
    }
    out
}

fn epic_root(path: &Path) -> Option<PathBuf> {
    let meta = fs::metadata(path).ok()?;
    if !meta.is_file() || meta.len() > MANIFEST_MAX {
        return None;
    }
    // Enforce the cap even if the manifest changes after metadata().
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    fs::File::open(path)
        .ok()?
        .take(MANIFEST_MAX + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    if bytes.len() > MANIFEST_MAX as usize {
        return None;
    }
    let text = String::from_utf8_lossy(&bytes);
    let m: serde_json::Value =
        serde_json::from_str(text.strip_prefix('\u{feff}').unwrap_or(&text)).ok()?;
    if m["bIsIncompleteInstall"].as_bool() == Some(true)
        || ![
            "DisplayName",
            "AppName",
            "MainGameAppName",
            "LaunchExecutable",
        ]
        .iter()
        .any(|&k| {
            m[k].as_str()
                .is_some_and(|name| name.to_ascii_lowercase().contains("beamng"))
        })
    {
        return None;
    }
    let root = Path::new(m["InstallLocation"].as_str()?);
    valid(root, true).then(|| normalized(root))
}

pub fn epic_installs(dir: &Path) -> Vec<PathBuf> {
    let Ok(files) = fs::read_dir(dir) else {
        return vec![];
    };
    let mut paths: Vec<_> = files
        .flatten()
        .filter(|entry| {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            !name.starts_with('.')
                && if cfg!(windows) {
                    name.to_ascii_lowercase().ends_with(".item")
                } else {
                    name.ends_with(".item")
                }
        })
        .map(|e| e.path())
        .collect();
    paths.sort();
    paths.iter().filter_map(|p| epic_root(p)).collect()
}

#[derive(Default)]
pub struct Search {
    pub saved: Option<PathBuf>,
    pub ini: Option<PathBuf>,
    pub registry: Vec<(String, PathBuf)>,
    pub steam: Option<PathBuf>,
    pub manifests: Option<PathBuf>,
    pub linux_libraries: Vec<PathBuf>,
}

pub type Install = (PathBuf, &'static str, &'static str);

impl Search {
    pub fn find(self, windows: bool) -> Vec<Install> {
        let mut candidates = vec![];
        if let Some(root) = self.saved {
            candidates.push((root, "saved"));
        }
        if let Some(root) = self.ini {
            candidates.push((root, "ini"));
        }
        let (first, others): (Vec<_>, Vec<_>) = self
            .registry
            .into_iter()
            .partition(|(name, _)| name.eq_ignore_ascii_case("rootpath"));
        candidates.extend(
            first
                .into_iter()
                .chain(others)
                .map(|(_, root)| (root, "registry")),
        );
        let libs = if windows {
            self.steam
                .as_deref()
                .map(steam_libraries)
                .unwrap_or_default()
        } else {
            self.linux_libraries
        };
        let steam: Vec<_> = libs
            .iter()
            .map(|p| p.join("steamapps").join("common").join("BeamNG.drive"))
            .collect();
        let epic = self
            .manifests
            .as_deref()
            .map(epic_installs)
            .unwrap_or_default();
        let steam_keys: HashSet<_> = steam.iter().map(|p| key(p)).collect();
        let epic_keys: HashSet<_> = epic.iter().map(|p| key(p)).collect();
        candidates.extend(steam.into_iter().map(|p| (p, "steam")));
        candidates.extend(epic.into_iter().map(|p| (p, "epic")));
        let mut seen = HashSet::new();
        let mut out = vec![];
        for (root, source) in candidates {
            if !valid(&root, windows) {
                continue;
            }
            let k = key(&root);
            let root = normalized(&root);
            let store = if epic_keys.contains(&k) {
                "epic"
            } else if steam_keys.contains(&k)
                || root
                    .to_string_lossy()
                    .split(['/', '\\'])
                    .any(|p| p.eq_ignore_ascii_case("steamapps"))
            {
                "steam"
            } else {
                "other"
            };
            if seen.insert(k) {
                out.push((root, store, source));
            }
        }
        out
    }
}

pub fn resolve(
    chosen: &str,
    store: Option<&str>,
    build: &str,
    gamescope: bool,
) -> (&'static str, &'static str) {
    let auto = match store {
        Some("epic") => "direct",
        Some("other") => "folder",
        _ => "steam",
    };
    if build == "proton" {
        return (
            "steam",
            if chosen == "direct" {
                "the Windows build on Linux starts through Steam (a start without Steam is for the native build)"
            } else {
                ""
            },
        );
    }
    match (chosen,store) {
        ("direct",_) if gamescope => (auto,"Steam Deck Game Mode: the game starts as before (the start without Steam applies on the desktop)"),
        ("direct",None) => ("direct","BeamNG.drive's folder is not known: a start without Steam needs it (--game-dir PATH, or --launch steam)"),
        ("direct",_) => ("direct",""),
        ("steam",Some("epic")) => (auto,"this copy is not Steam's (Epic Games): started directly"),
        ("steam",Some("other")) => (auto,"this copy is not Steam's (a folder of your own): started from its folder"),
        _ => (auto,""),
    }
}

/// Python callers supply their Unicode digit predicate for old version
/// folders. A custom folder without a version suffix is already the base.
pub fn user_base(path: &Path, digits: impl FnOnce(&str) -> bool) -> PathBuf {
    let d = normalized(path);
    if let Some(base) = d.file_name().and_then(|s| s.to_str()) {
        if base == "current" || digits(&base.replace('.', "")) {
            return d.parent().unwrap_or(&d).to_owned();
        }
    }
    d
}

pub fn direct_args(
    base: Option<std::ffi::OsString>,
    args: Vec<std::ffi::OsString>,
) -> Vec<std::ffi::OsString> {
    let mut out = Vec::with_capacity(args.len() + 3);
    out.push("-nosteam".into());
    if let Some(path) = base.filter(|v| !v.is_empty()) {
        out.push("-userpath".into());
        out.push(path);
    }
    out.extend(args);
    out
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn paths_keep_order_and_unescape_backslashes() {
        let text = "\"path\" \"A\\\\B\" \"path\"\"invalid\" \"path\"\t\"second dir\"";
        assert_eq!(
            library_paths(text),
            [PathBuf::from("A\\B"), PathBuf::from("second dir")]
        );
    }
    #[test]
    fn explicit_direct_never_starts_steam_on_a_desktop() {
        for store in [None, Some("other"), Some("epic"), Some("steam")] {
            assert_eq!(resolve("direct", store, "windows", false).0, "direct");
            assert_eq!(resolve("direct", store, "proton", false).0, "steam");
        }
    }
}
