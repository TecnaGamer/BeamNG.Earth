//! Pick the BeamNG user folder without starting Steam or the game.
use std::{
    fs,
    path::{Path, PathBuf},
};

fn space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

// Steam writes this mapping on exit. Stop at its four-tab closing brace
// rather than treating an unrelated app ID elsewhere in config.vdf as a match.
fn section<'a>(text: &'a str, key: &str) -> Option<&'a str> {
    text.match_indices(key).find_map(|(i, _)| {
        text[i + key.len()..]
            .trim_start_matches(space)
            .strip_prefix('{')
    })
}

fn mapping<'a>(text: &'a str, appid: &str) -> Option<&'a str> {
    let block = section(text, "\"CompatToolMapping\"")?
        .split_once("\n\t\t\t\t}")?
        .0;
    let id = format!("\"{appid}\"");
    let mut tail = block;
    while let Some(body) = section(tail, &id) {
        let end = body.find('}').unwrap_or(body.len());
        for (i, _) in body[..end].match_indices("\"name\"") {
            if let Some(value) = body[i + 6..].trim_start_matches(space).strip_prefix('"') {
                if let Some((name, _)) = value.split_once('"') {
                    return Some(name);
                }
            }
        }
        tail = &body[end..];
    }
    Some("")
}

pub fn compat(roots: &[PathBuf], appid: &str) -> Option<String> {
    for root in roots {
        let Ok(mut raw) = fs::read(root.join("config").join("config.vdf")) else {
            continue;
        };
        // Match text-mode universal newlines without making a second copy
        // of the entire VDF for each replacement.
        if raw.contains(&b'\r') {
            let mut dst = 0;
            for i in 0..raw.len() {
                let mut b = raw[i];
                if b == b'\r' {
                    if raw.get(i + 1) == Some(&b'\n') {
                        continue;
                    }
                    b = b'\n';
                }
                raw[dst] = b;
                dst += 1;
            }
            raw.truncate(dst);
        }
        let input = String::from_utf8_lossy(&raw);
        if let Some(name) = mapping(&input, appid) {
            return Some(name.to_owned());
        }
    }
    None
}

pub fn proton(tool: Option<&str>) -> bool {
    tool.is_some_and(|s| {
        s.as_bytes()
            .windows(6)
            .any(|b| b.eq_ignore_ascii_case(b"proton"))
    })
}

// Keep the first directory on equal timestamps. A timestamp is read only
// once per candidate so a tie cannot flip between comparison and selection.
fn newest<'a, E>(
    dirs: impl Iterator<Item = &'a PathBuf>,
    written: &mut impl FnMut(&Path) -> Result<f64, E>,
) -> Result<Option<(&'a PathBuf, f64)>, E> {
    let mut best = None;
    for dir in dirs {
        let time = written(dir)?;
        if best.is_none_or(|(_, old)| time > old) {
            best = Some((dir, time))
        }
    }
    Ok(best)
}

pub fn native<E>(
    dirs: &[PathBuf],
    host_steam: &Path,
    flatpak: impl FnOnce() -> Result<bool, E>,
    mut written: impl FnMut(&Path) -> Result<f64, E>,
) -> Result<Option<PathBuf>, E> {
    let found = dirs.iter().filter(|p| p.is_dir()).collect::<Vec<_>>();
    if let Some((path, t)) = newest(found.iter().copied(), &mut written)? {
        if t > 0. {
            return Ok(Some(path.clone()));
        }
    }
    if flatpak()? && !host_steam.is_dir() {
        return Ok(dirs.get(1).cloned());
    }
    Ok(found.first().copied().or_else(|| dirs.first()).cloned())
}

pub struct Choice {
    pub build: &'static str,
    pub folder: PathBuf,
    pub missing_prefix: bool,
}

pub fn linux<E>(
    native: PathBuf,
    native_dirs: &[PathBuf],
    candidates: &[PathBuf],
    force: Option<&str>,
    tool: Option<&str>,
    mut written: impl FnMut(&Path) -> Result<f64, E>,
) -> Result<Choice, E> {
    let explicit = force
        .map(|value| value == "proton")
        .or_else(|| tool.filter(|s| !s.is_empty()).map(|s| proton(Some(s))));
    let fallback = Choice {
        build: "native",
        folder: native,
        missing_prefix: false,
    };
    if explicit == Some(false)
        || (explicit.is_none() && tool == Some("") && fallback.folder.is_dir())
    {
        return Ok(fallback);
    }
    // Exclude aliases of a native folder, including Flatpak and snap paths.
    let real = |d: &PathBuf| d.canonicalize().unwrap_or_else(|_| d.clone());
    let hosts = native_dirs.iter().map(real).collect::<Vec<_>>();
    let prefixes = candidates.iter().filter(|p| !hosts.contains(&real(p)));
    let best = newest(prefixes, &mut written)?;
    if explicit.is_none() {
        let Some((_, time)) = best else {
            return Ok(fallback);
        };
        if time <= written(&fallback.folder)? {
            return Ok(fallback);
        }
    }
    Ok(Choice {
        build: "proton",
        folder: best.map(|(dir, _)| dir.clone()).unwrap_or(fallback.folder),
        missing_prefix: best.is_none(),
    })
}

pub fn user_folder<E>(
    windows: bool,
    home: &Path,
    local: Option<PathBuf>,
    saved: Option<PathBuf>,
    ini: impl FnOnce() -> Result<Option<PathBuf>, E>,
    find: impl FnOnce() -> Result<Vec<PathBuf>, E>,
) -> Result<(PathBuf, bool), E> {
    if let Some(path) = saved.filter(|p| !p.as_os_str().is_empty() && p.join("mods").is_dir()) {
        return Ok((path, false));
    }
    if windows {
        if let Some(path) = ini()?.filter(|p| p.is_dir()) {
            let current = path.join("current");
            return Ok((if current.is_dir() { current } else { path }, false));
        }
    }
    if let Some(path) = find()?.into_iter().next() {
        return Ok((path, false));
    }
    let base = if windows {
        local
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or_else(|| home.join("AppData").join("Local"))
    } else {
        home.join(".local").join("share")
    };
    Ok((
        base.join("BeamNG").join("BeamNG.drive").join("current"),
        true,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compatibility_mapping_distinguishes_absence_and_unset() {
        assert_eq!(mapping("\"236\" {\"name\" \"proton\"}", "236"), None);
        let config="\"CompatToolMapping\" {\n\"12\" {\"name\" \"foo\"}\n\"236\" {\"name\" \"GE-Proton9\"}\n\t\t\t\t}\n";
        assert_eq!(mapping(config, "11"), Some(""));
        assert_eq!(mapping(config, "236"), Some("GE-Proton9"));
        assert!(proton(Some("GE-Proton9")));
        assert!(!proton(Some("steamlinuxruntime_4")));
    }
    #[test]
    fn prefer_first_tie_and_read_once() {
        let dirs = [PathBuf::from("a"), PathBuf::from("b"), PathBuf::from("c")];
        let mut calls = 0;
        let win = newest(dirs.iter(), &mut |_| {
            calls += 1;
            Ok::<_, ()>(42.)
        })
        .unwrap()
        .unwrap();
        assert_eq!(win.0, &dirs[0]);
        assert_eq!(calls, 3);
    }
    #[test]
    fn explicit_build_skips_unused_logs() {
        let native = PathBuf::from("host");
        let pick =
            linux::<()>(native.clone(), &[], &[], Some("proton"), None, |_| panic!()).unwrap();
        assert!(pick.missing_prefix);
        assert_eq!(pick.folder, native);
        let pick = linux::<()>(
            native,
            &[],
            &[PathBuf::from("wine")],
            None,
            Some("steamlinuxruntime_4"),
            |_| panic!(),
        )
        .unwrap();
        assert_eq!(pick.build, "native");
    }
    #[test]
    fn direct_default_after_empty_discovery() {
        let (d, new) = user_folder::<()>(
            false,
            Path::new("home"),
            None,
            None,
            || panic!(),
            || Ok(vec![]),
        )
        .unwrap();
        assert!(new && d.ends_with(Path::new("BeamNG.drive/current")));
    }
}
