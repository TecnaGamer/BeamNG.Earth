//! Validate the chosen download directory before saving the setting.
//! Never open an existing file, even if another process chose the same name.
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

static NEXT: AtomicU64 = AtomicU64::new(0);

/// Return false only for a collision. Every other failure must be reported,
/// including a failed write after a successful exclusive open.
fn attempt(path: &Path, write: impl FnOnce(&mut File) -> io::Result<()>) -> io::Result<bool> {
    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // FILE_FLAG_DELETE_ON_CLOSE. Windows keeps deletion tied to our handle.
        opts.custom_flags(0x0400_0000);
    }
    let mut file = match opts.open(path) {
        Ok(file) => file,
        Err(e) if e.kind() == io::ErrorKind::AlreadyExists => return Ok(false),
        Err(e) => return Err(e),
    };
    // On Unix an open file remains writable after unlink. Even a failed write
    // leaves no probe file behind, and no subsequent cleanup by name is needed.
    #[cfg(not(windows))]
    fs::remove_file(path)?;
    write(&mut file)?;
    Ok(true)
}

pub fn prepare(directory: &Path) -> io::Result<()> {
    // create_dir_all("") succeeds, but we must never probe the current directory
    // for a quoted empty path.
    if directory.as_os_str().is_empty() {
        return fs::metadata(directory).map(|_| ());
    }
    fs::create_dir_all(directory)?;
    for _ in 0..64 {
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let path = directory.join(format!(".bnge-write-test-{}-{id}", std::process::id()));
        if attempt(&path, |file| file.write_all(b"ok"))? {
            return Ok(());
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "no free cache probe name",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exclusive_open_and_failed_write_cleanup() {
        let dir =
            std::env::temp_dir().join(format!("bnge-cache-probe-test-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("occupied");
        fs::write(&path, b"keep").unwrap();
        assert!(!attempt(&path, |_| panic!("occupied probe opened")).unwrap());
        assert_eq!(fs::read(&path).unwrap(), b"keep");
        #[cfg(unix)]
        {
            let link = dir.join("link");
            std::os::unix::fs::symlink(&path, &link).unwrap();
            assert!(!attempt(&link, |_| panic!("followed existing symlink")).unwrap());
            assert!(link.is_symlink());
            fs::remove_file(link).unwrap();
        }
        fs::remove_file(&path).unwrap();
        let failure = attempt(&path, |_| Err(io::ErrorKind::WriteZero.into())).unwrap_err();
        assert_eq!(failure.kind(), io::ErrorKind::WriteZero);
        assert!(!path.exists());
        fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn concurrent_probes_never_leave_files() {
        let dir =
            std::env::temp_dir().join(format!("bnge-cache-probe-race-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let cache = dir.join("new");
        std::thread::scope(|s| {
            for _ in 0..8 {
                s.spawn(|| prepare(&cache).unwrap());
            }
        });
        fs::remove_dir(cache).unwrap();
        fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn empty_path_is_an_error() {
        assert!(prepare(Path::new("")).is_err());
    }
}
