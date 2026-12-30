//! Atomic publication of completed game files outside the watched folder.
use std::collections::BTreeSet;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, SystemTime};

static MADE: LazyLock<Mutex<BTreeSet<PathBuf>>> = LazyLock::new(Default::default);
static SERIAL: AtomicU64 = AtomicU64::new(0);

pub fn directory(path: &Path) -> Option<PathBuf> {
    // Python used the last /temp/ component and a case-sensitive comparison on Windows.
    let temp = path
        .ancestors()
        .skip(1)
        .find(|p| p.file_name().is_some_and(|n| n == "temp"))?;
    Some(temp.parent()?.parent()?.join("beamngEarth_staging"))
}

fn prepare(dir: &Path) -> io::Result<()> {
    let mut made = MADE.lock().unwrap();
    if !made.contains(dir) {
        fs::create_dir_all(dir)?;
        sweep(dir)?;
        made.insert(dir.to_owned());
    }
    Ok(())
}

pub fn tmp_for(path: &Path, absolute: &Path, tid: u64) -> PathBuf {
    if let Some(dir) = directory(absolute) {
        if prepare(&dir).is_ok() {
            let mut name = std::ffi::OsString::from(format!(
                "{}_{tid}_{}_",
                std::process::id(),
                SERIAL.fetch_add(1, Ordering::Relaxed)
            ));
            name.push(path.file_name().unwrap_or_default());
            name.push(".tmp");
            return dir.join(name);
        }
    }
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(".tmp");
    PathBuf::from(tmp)
}

fn sweep(dir: &Path) -> io::Result<()> {
    let now = SystemTime::now();
    for entry in dir.read_dir()?.flatten() {
        let path = entry.path();
        if path.extension().is_some_and(|ext| ext == "tmp")
            && path
                .metadata()
                .and_then(|m| m.modified())
                .ok()
                .and_then(|t| now.duration_since(t).ok())
                .is_some_and(|age| age > Duration::from_secs(3600))
        {
            let _ = fs::remove_file(path);
        }
    }
    Ok(())
}

struct Pending(Option<PathBuf>);
impl Drop for Pending {
    fn drop(&mut self) {
        if let Some(path) = &self.0 {
            let _ = fs::remove_file(path);
        }
    }
}

/// Another program, such as a virus scanner, still has the file open. A sharing
/// or lock violation of Windows is no PermissionDenied in Rust.
pub fn held(e: &io::Error) -> bool {
    e.kind() == io::ErrorKind::PermissionDenied
        || (cfg!(windows) && matches!(e.raw_os_error(), Some(32 | 33)))
}

/// Write a new file beside the game user folder, then rename it into the
/// current session. Only for trusted absolute paths supplied by the host.
/// Closing the handle before the rename is required on Windows.
pub fn publish_game(
    path: &Path,
    write: impl FnOnce(&mut fs::File) -> io::Result<()>,
) -> io::Result<()> {
    if !path.is_absolute()
        || path.file_name().is_none()
        || path
            .components()
            .any(|p| p == std::path::Component::ParentDir)
    {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let dir = directory(path).ok_or(io::ErrorKind::InvalidInput)?;
    prepare(&dir)?;
    let mut remade = false;
    let (tmp, file) = loop {
        let serial = SERIAL.fetch_add(1, Ordering::Relaxed);
        let name = dir.join(format!("worker_{}_{serial}.tmp", std::process::id()));
        match fs::File::create_new(&name) {
            Ok(file) => break (name, file),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) if e.kind() == io::ErrorKind::NotFound && !remade => {
                fs::create_dir_all(&dir)?;
                remade = true;
            }
            Err(e) => return Err(e),
        }
    };
    let mut pending = Pending(Some(tmp.clone()));
    {
        let mut file = file;
        write(&mut file)?;
        file.flush()?;
    }
    let rename = || match fs::rename(&tmp, path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound && tmp.exists() => {
            fs::create_dir_all(path.parent().ok_or(io::ErrorKind::InvalidInput)?)?;
            fs::rename(&tmp, path)
        }
        result => result,
    };
    let mut delays = [20, 50, 100, 250, 500, 1000].into_iter();
    loop {
        match rename() {
            Ok(()) => {
                pending.0 = None;
                return Ok(());
            }
            Err(e) if held(&e) => {
                let Some(ms) = delays.next() else {
                    return Err(e);
                };
                std::thread::sleep(Duration::from_millis(ms));
            }
            Err(e) => return Err(e),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::terrain::Terrain;

    #[test]
    fn failed_worker_leaves_previous_revision_and_no_temp() {
        let root = std::env::temp_dir().join(format!(
            "bne-pub-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        let path = root.join("current/temp/beamngEarth/s1/hm.ter");
        let dir = root.join("beamngEarth_staging");
        assert_eq!(directory(&path), Some(dir.clone()));
        let materials = [String::from("earth")];
        let tile = Terrain::new([[7u16; 4]; 4], None::<[[u8; 4]; 4]>, &materials, None).unwrap();
        let mut expected = Vec::new();
        tile.write(&mut expected).unwrap();
        tile.publish(&path).unwrap();
        assert_eq!(fs::read(&path).unwrap(), expected);
        let result = publish_game(&path, |f| {
            f.write_all(b"partial")?;
            assert_eq!(fs::read(&path)?, expected);
            Err(io::ErrorKind::Interrupted.into())
        });
        assert_eq!(result.unwrap_err().kind(), io::ErrorKind::Interrupted);
        assert_eq!(fs::read(&path).unwrap(), expected);
        assert!(dir.read_dir().unwrap().next().is_none());
        fs::remove_dir(&dir).unwrap();
        fs::remove_file(&path).unwrap();
        fs::remove_dir(path.parent().unwrap()).unwrap();
        tile.publish(&path).unwrap();
        assert_eq!(fs::read(&path).unwrap(), expected);
        assert!(publish_game(Path::new("temp/relative.ter"), |_| panic!()).is_err());
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn a_file_held_for_a_moment_is_still_published() {
        use std::os::windows::fs::OpenOptionsExt;
        let root = std::env::temp_dir().join(format!("bne-held-{}", std::process::id()));
        let path = root.join("current/temp/beamngEarth/s1/hm.ter");
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        publish_game(&path, |file| {
            file.write_all(b"whole")?;
            // Like a virus scanner: others may read and write, but not rename.
            let new = root
                .join("beamngEarth_staging")
                .read_dir()?
                .next()
                .unwrap()?;
            let scanner = fs::File::options()
                .read(true)
                .share_mode(3)
                .open(new.path())?;
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(100));
                drop(scanner);
            });
            Ok(())
        })
        .unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"whole");
        fs::remove_dir_all(root).unwrap();
    }
}
