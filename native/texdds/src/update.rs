//! Manage the unpacked BeamNG.Earth mod. Build a complete candidate under
//! the user directory, outside the game's mod scan. Never clear the live
//! directory to make space for a new installation.
use crate::{activation, stage, tree};
use std::{
    collections::HashMap,
    fs, io,
    path::{Path, PathBuf},
};

#[derive(Debug, serde::Serialize)]
pub struct Status {
    pub status: &'static str,
    pub enabled: bool,
    pub settings_changed: bool,
    pub textures: Option<stage::Summary>,
    pub packed_copy: bool,
}

struct Candidate(PathBuf);

impl Drop for Candidate {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

impl Candidate {
    fn new(work: &Path) -> io::Result<Self> {
        for index in 0..64 {
            let dir = work.join(format!("candidate-{}-{index}", std::process::id()));
            match fs::create_dir(&dir) {
                Ok(()) => return Ok(Self(dir)),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            }
        }
        Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "No free staging directory",
        ))
    }
}

fn replace(candidate: &Path, dest: &Path, previous: &Path, existing: bool) -> io::Result<()> {
    if existing {
        if previous.try_exists()? {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "Previous mod backup needs recovery",
            ));
        }
        fs::rename(dest, previous)?;
    }
    if let Err(e) = fs::rename(candidate, dest) {
        if existing {
            fs::rename(previous,dest).map_err(|restore|io::Error::other(format!("Could not activate mod ({e}) or restore it ({restore}). The previous mod is at {}",previous.display())))?;
        }
        return Err(e);
    }
    if existing {
        fs::remove_dir_all(previous).map_err(|e| {
            io::Error::new(
                e.kind(),
                format!(
                    "Mod installed. Could not remove backup at {} ({e})",
                    previous.display()
                ),
            )
        })?;
    }
    Ok(())
}

fn folder(path: &Path) -> io::Result<()> {
    stage::check(path, true)?;
    fs::create_dir_all(path)
}

/// Install a trusted bundle containing beamng_earth and texture_sources.
/// The caller supplies the chosen game user directory, game state, frozen
/// preferences and any independently verified optional texture sources.
/// This is the noninteractive confirmed replacement path of install.py.
pub fn install_mod(
    bundle: &Path,
    user: &Path,
    game_running: bool,
    env: &HashMap<String, String>,
    overrides: HashMap<String, PathBuf>,
) -> io::Result<Status> {
    install_while(bundle, user, game_running, env, overrides, || true)
}

/// A supervising process may disappear during encoding. Recheck before
/// each batch and immediately before changing the live directory. Finish
/// the swap or rollback once it has begun.
pub fn install_while(
    bundle: &Path,
    user: &Path,
    game_running: bool,
    env: &HashMap<String, String>,
    overrides: HashMap<String, PathBuf>,
    active: impl Fn() -> bool,
) -> io::Result<Status> {
    let check = || {
        if active() {
            Ok(())
        } else {
            Err(io::Error::new(
                io::ErrorKind::Interrupted,
                "Installation cancelled",
            ))
        }
    };
    check()?;
    stage::check(bundle, true)?;
    let source = bundle.join("beamng_earth");
    stage::check(&source, true)?;
    if !source.is_dir() || fs::read_dir(&source)?.next().is_none() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "Missing or empty mod source",
        ));
    }
    let sources = bundle.join("texture_sources");
    folder(user)?;
    let user = fs::canonicalize(user)?;
    let bundle = fs::canonicalize(bundle)?;
    let mods = user.join("mods");
    let unpacked = mods.join("unpacked");
    let dest = unpacked.join("beamng_earth");
    let work = user.join(".bnge-mod-update");
    for path in [&dest, &work] {
        if bundle.starts_with(path) || path.starts_with(&bundle) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "The mod source overlaps the installation",
            ));
        }
    }
    stage::check(&mods, true)?;
    stage::check(&unpacked, true)?;
    folder(&work)?;
    let lock_path = work.join("lock");
    stage::check(&lock_path, false)?;
    let lock = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(lock_path)?;
    lock.try_lock().map_err(io::Error::from)?;
    let previous = work.join("previous");
    stage::check(&previous, true)?;
    if previous.try_exists()? {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!(
                "Inspect the previous mod backup at {} before installing",
                previous.display()
            ),
        ));
    }
    stage::check(&dest, true)?;
    let exists = dest.try_exists()?;
    let textures = stage::inspect(&sources, &dest, None, env, overrides)?;
    let files = tree::plan(
        &source,
        exists.then_some(dest.as_path()),
        &textures.generated(),
    )?;
    let current = exists && files.current() && textures.current;
    check()?;
    let prepared = if current {
        None
    } else {
        let candidate = Candidate::new(&work)?;
        files.copy(&candidate.0)?;
        let summary = textures
            .relocate(&candidate.0)?
            .finish(&candidate.0, None, 0, &check)?;
        check()?;
        folder(&unpacked)?;
        replace(&candidate.0, &dest, &previous, exists)?;
        Some(summary)
    };
    let (enabled, settings_changed) = activation::enable(&user, game_running)?;
    let status = match (current, enabled, exists) {
        (true, true, _) => "enabled",
        (true, false, _) => "current",
        (false, _, true) => "updated",
        _ => "installed",
    };
    Ok(Status {
        status,
        enabled,
        settings_changed,
        textures: prepared,
        packed_copy: mods.join("beamng_earth.zip").is_file(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn failed_second_rename_restores_previous_install() {
        let dir = std::env::temp_dir().join(format!("bnge-swap-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let live = dir.join("live");
        fs::create_dir(&live).unwrap();
        fs::write(live.join("old"), b"keep").unwrap();
        let previous = dir.join("previous");
        assert!(replace(&dir.join("missing"), &live, &previous, true).is_err());
        assert_eq!(fs::read(live.join("old")).unwrap(), b"keep");
        assert!(!previous.exists());
        fs::create_dir(&previous).unwrap();
        let candidate = Candidate::new(&dir).unwrap();
        assert!(replace(&candidate.0, &live, &previous, true).is_err());
        assert!(live.join("old").exists() && previous.is_dir());
        drop(candidate);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn update_lock_and_previous_backup_block_writes() {
        let dir = std::env::temp_dir().join(format!("mod-lock-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let user = dir.join("user");
        let bundle = dir.join("bundle");
        let source = bundle.join("beamng_earth");
        let live = user.join("mods/unpacked/beamng_earth");
        let work = user.join(".bnge-mod-update");
        fs::create_dir_all(&source).unwrap();
        fs::write(source.join("file"), b"old").unwrap();
        let run = || install_mod(&bundle, &user, false, &HashMap::new(), HashMap::new());
        assert_eq!(run().unwrap().status, "installed");
        let lock = fs::File::options()
            .read(true)
            .write(true)
            .open(work.join("lock"))
            .unwrap();
        lock.try_lock().unwrap();
        fs::write(source.join("file"), b"new").unwrap();
        assert!(run().is_err());
        assert_eq!(fs::read(live.join("file")).unwrap(), b"old");
        drop(lock);
        fs::create_dir(work.join("previous")).unwrap();
        assert!(run().is_err());
        assert_eq!(fs::read(live.join("file")).unwrap(), b"old");
        fs::remove_dir(work.join("previous")).unwrap();
        let calls = std::cell::Cell::new(0);
        let error = install_while(
            &bundle,
            &user,
            false,
            &HashMap::new(),
            HashMap::new(),
            || {
                calls.set(calls.get() + 1);
                calls.get() <= 2
            },
        )
        .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::Interrupted);
        assert_eq!(fs::read(live.join("file")).unwrap(), b"old");
        assert_eq!(run().unwrap().status, "updated");
        assert_eq!(fs::read(live.join("file")).unwrap(), b"new");
        assert_eq!(run().unwrap().status, "current");
        fs::remove_dir_all(dir).unwrap();
    }
}
