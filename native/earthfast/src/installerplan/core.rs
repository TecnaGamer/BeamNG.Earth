//! BeamNG user folder discovery and the installer's selection policy.
//! Home and library order is significant. When several Linux folders have
//! logs with the same time, the first of those spellings still wins.
use std::{
    collections::HashSet,
    fs,
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

fn join(root: &Path, parts: &str) -> PathBuf {
    let mut out = root.to_owned();
    out.extend(parts.split('/'));
    out
}

fn unique(paths: &mut Vec<PathBuf>) {
    let mut seen = HashSet::new();
    paths.retain(|path| seen.insert(fs::canonicalize(path).unwrap_or_else(|_| path.clone())));
}

/// A distrobox home can be nested in the home Steam sees.
pub fn homes(home: PathBuf, absolute: &Path) -> Vec<PathBuf> {
    let markers = [
        ".local/share/BeamNG",
        ".local/share/Steam",
        ".steam",
        ".var/app/com.valvesoftware.Steam",
    ];
    let mut found = vec![home];
    for dir in absolute.ancestors().skip(1) {
        if markers.iter().any(|marker| join(dir, marker).is_dir()) {
            found.push(dir.to_owned());
        }
    }
    unique(&mut found);
    found
}

const CURRENT: &str = "BeamNG/BeamNG.drive/current";
pub fn native_dirs(homes: &[PathBuf]) -> Vec<PathBuf> {
    let mut out = Vec::with_capacity(homes.len() * 4);
    for home in homes {
        for prefix in [
            ".local/share",
            ".var/app/com.valvesoftware.Steam/.local/share",
            ".var/app/com.valvesoftware.Steam/data",
            "snap/steam/common/.local/share",
        ] {
            out.push(join(&join(home, prefix), CURRENT));
        }
    }
    out
}

pub fn flatpak(homes: &[PathBuf]) -> bool {
    homes
        .iter()
        .any(|h| join(h, ".var/app/com.valvesoftware.Steam/.local/share/Steam").is_dir())
}

/// Before 0.32 each version had its own folder. Only the basename
/// participates in the digit match. Treat the library's own name literally.
fn windows_dirs(local: &Path, out: &mut Vec<PathBuf>) {
    out.push(join(local, CURRENT));
    let start = out.len();
    if let Ok(items) = fs::read_dir(local.join("BeamNG.drive")) {
        for item in items.flatten() {
            if item
                .file_name()
                .as_encoded_bytes()
                .first()
                .is_some_and(u8::is_ascii_digit)
            {
                out.push(item.path());
            }
        }
    }
    out[start..].sort_unstable_by(|a, b| b.cmp(a));
}

fn log_time(dir: &Path) -> f64 {
    let Ok(t) = fs::metadata(dir.join("beamng.log")).and_then(|s| s.modified()) else {
        return -1.;
    };
    let ns = match t.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    };
    // Match the installer's float getmtime, including sub-microsecond ties.
    ns.div_euclid(1_000_000_000) as f64 + ns.rem_euclid(1_000_000_000) as f64 * 1e-9
}

pub fn candidates(
    local: Option<&Path>,
    mut native: Vec<PathBuf>,
    libraries: &[PathBuf],
    app_id: &str,
) -> Vec<PathBuf> {
    if let Some(local) = local {
        windows_dirs(local, &mut native);
    } else {
        for lib in libraries {
            let prefix = join(lib, "steamapps/compatdata").join(app_id);
            windows_dirs(
                &join(&prefix, "pfx/drive_c/users/steamuser/AppData/Local"),
                &mut native,
            );
        }
    }
    native.retain(|d| d.is_dir());
    unique(&mut native);
    if local.is_none() && native.len() > 1 {
        // Read metadata once per candidate. A comparison sort that calls
        // stat could observe different log times during the same sort.
        let mut ranked: Vec<_> = native.into_iter().map(|d| (log_time(&d), d)).collect();
        ranked.sort_by(|a, b| b.0.total_cmp(&a.0));
        return ranked.into_iter().map(|(_, d)| d).collect();
    }
    native
}

pub trait Console {
    type Error;
    fn say(&self, message: &str) -> Result<(), Self::Error>;
    fn fail(&self, message: &str) -> Result<(), Self::Error>;
    fn confirm(&self, message: &str, yes: bool) -> Result<bool, Self::Error>;
    fn create(&self, path: &Path) -> Result<(), Self::Error>;
    fn number(&self, prompt: &str) -> Result<usize, Self::Error>;
}

pub struct Selection<'a> {
    pub given: Option<PathBuf>,
    pub candidates: Vec<PathBuf>,
    pub windows: bool,
    pub app_id: &'a str,
    pub yes: bool,
    pub dry_run: bool,
}

impl Selection<'_> {
    pub fn choose<C: Console>(self, ui: &C) -> Result<Option<PathBuf>, C::Error> {
        if let Some(dir) = self.given {
            if !dir.is_dir() {
                if self.dry_run {
                    ui.say(&format!(
                        "(dry run) the folder {} does not exist yet; it would be created.",
                        dir.display()
                    ))?;
                } else if ui.confirm(
                    &format!("The folder {} does not exist. Create it?", dir.display()),
                    self.yes,
                )? {
                    ui.create(&dir)?;
                } else {
                    ui.fail("no BeamNG.drive user folder.")?;
                    return Ok(None);
                }
            }
            return Ok(Some(dir));
        }
        let found = self.candidates;
        if found.is_empty() {
            let usual = if self.windows {
                r"%LOCALAPPDATA%\BeamNG\BeamNG.drive\current".to_owned()
            } else {
                format!("~/.local/share/BeamNG/BeamNG.drive/current (native) or Steam's compatdata/{}/pfx/.../AppData/Local/BeamNG/BeamNG.drive/current (Proton)",self.app_id)
            };
            ui.fail(&format!("could not find your BeamNG.drive user folder.\n  Start BeamNG.drive once (it creates the folder), then run this again.\n  It is usually {usual}.\n  In the game: Options > Other > 'User folder' shows where it is; or pass it with\n  python install.py --user-dir \"<that folder>\""))?;
            return Ok(None);
        }
        if found.len() == 1 {
            ui.say(&format!("BeamNG.drive user folder: {}", found[0].display()))?;
            return Ok(found.into_iter().next());
        }
        ui.say("Found more than one BeamNG.drive user folder:")?;
        for (i, d) in found.iter().enumerate() {
            ui.say(&format!("  {}. {}", i + 1, d.display()))?;
        }
        if self.yes {
            ui.say(&format!(
                "Using the first one (--yes): {}",
                found[0].display()
            ))?;
            return Ok(found.into_iter().next());
        }
        let prompt = format!(
            "Which one does your game use? [1-{}, Enter = 1] ",
            found.len()
        );
        loop {
            let n = ui.number(&prompt)?;
            if (1..=found.len()).contains(&n) {
                return Ok(found.into_iter().nth(n - 1));
            }
            ui.say("Please type one of the numbers.")?;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn current_then_legacy_names() {
        let root =
            std::env::temp_dir().join(format!("earth-installer-plan-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let current = join(&root, CURRENT);
        fs::create_dir_all(&current).unwrap();
        let old = root.join("BeamNG.drive");
        fs::create_dir(&old).unwrap();
        for name in ["0.20", "1", "ignore"] {
            fs::create_dir(old.join(name)).unwrap();
        }
        fs::write(old.join("2"), b"file").unwrap();
        assert_eq!(
            candidates(Some(&root), Vec::new(), &[], "1"),
            [current, old.join("1"), old.join("0.20")]
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn tied_and_missing_logs_preserve_preference() {
        let root =
            std::env::temp_dir().join(format!("earth-installer-logs-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let dirs = native_dirs(std::slice::from_ref(&root));
        for d in &dirs {
            fs::create_dir_all(d).unwrap();
        }
        let log = dirs[2].join("beamng.log");
        fs::write(&log, b"").unwrap();
        fs::hard_link(log, dirs[3].join("beamng.log")).unwrap();
        let mut input = dirs.clone();
        input.push(dirs[1].clone());
        let selected = candidates(None, input, &[], "1");
        assert_eq!(
            selected,
            [
                dirs[2].clone(),
                dirs[3].clone(),
                dirs[0].clone(),
                dirs[1].clone()
            ]
        );
        fs::remove_dir_all(root).unwrap();
    }
}
