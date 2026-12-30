//! Shared launcher and world-server approval file and prompt policy.
//! File transactions are short; a player can take as long as the UI allows.
use std::fs::{self, File, OpenOptions, TryLockError};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

const MAX_REFUSALS: usize = 4;
const TIMEOUTS: usize = 2;
static WINDOW: Mutex<()> = Mutex::new(());

fn sibling(path: &Path, suffix: &str) -> PathBuf {
    let mut p = path.as_os_str().to_owned();
    p.push(suffix);
    p.into()
}

fn ensure_parent(path: &Path) -> io::Result<()> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    Ok(())
}

/// Cooperate with the existing .lock file. Preserve best-effort reads when
/// the directory is read-only or another process holds it for ten seconds.
pub fn lock(path: &Path) -> Option<File> {
    ensure_parent(path).ok()?;
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o644);
    let file = options
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(sibling(path, ".lock"))
        .ok()?;
    let start = Instant::now();
    loop {
        match file.try_lock() {
            Ok(()) => return Some(file),
            Err(TryLockError::WouldBlock) => {}
            Err(TryLockError::Error(e)) if e.kind() == io::ErrorKind::PermissionDenied => {}
            Err(_) => return None,
        }
        if start.elapsed() >= Duration::from_secs(10) {
            return None;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

pub fn read(path: &Path) -> Option<String> {
    fs::read_to_string(path).ok()
}

/// Revocation must report unreadable files, unlike an ordinary lookup.
pub fn check_readable(path: &Path) -> io::Result<()> {
    match File::open(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
        Ok(file) => {
            #[cfg(unix)]
            if file.metadata()?.is_dir() {
                // Obtain EISDIR from the OS without depending on a libc crate.
                use std::io::Read;
                (&file).read_exact(&mut [0])?;
            }
            drop(file);
            Ok(())
        }
    }
}

#[derive(Debug)]
pub struct FileError {
    pub cause: io::Error,
    pub path: PathBuf,
    pub destination: Option<PathBuf>,
}

impl FileError {
    pub fn at(path: &Path, cause: io::Error) -> Self {
        Self {
            cause,
            path: path.to_owned(),
            destination: None,
        }
    }
}

pub fn publish(path: &Path, pid: u32, document: &str) -> Result<(), FileError> {
    ensure_parent(path).map_err(|e| FileError::at(path.parent().unwrap_or(path), e))?;
    let tmp = sibling(path, &format!(".{pid}.tmp"));
    // Match text-mode newlines on Windows. JSON string contents are escaped.
    #[cfg(windows)]
    let document = document.replace('\n', "\r\n");
    fs::write(&tmp, document).map_err(|e| FileError::at(&tmp, e))?;
    fs::rename(&tmp, path).map_err(|cause| FileError {
        cause,
        path: tmp,
        destination: Some(path.to_owned()),
    })
}

pub struct History {
    pub allowed: bool,
    pub refused: bool,
    pub attempts: usize,
    pub total: usize,
}

impl History {
    /// The host has rechecked the permission after acquiring its window.
    /// A missing decision means it may proceed to the revocation check.
    pub fn decision(&self) -> Option<&'static str> {
        if self.allowed {
            Some("yes")
        } else if self.refused {
            Some("no")
        } else if self.attempts >= TIMEOUTS || self.total >= MAX_REFUSALS {
            Some("limit")
        } else {
            None
        }
    }
}

pub fn timeout_limit(previous: usize) -> bool {
    previous >= TIMEOUTS - 1
}

pub trait Question {
    type Error;
    fn allowed(&self) -> Result<bool, Self::Error>;
    fn history(&self) -> Result<History, Self::Error>;
    fn removed(&self) -> Result<bool, Self::Error>;
    fn prompt(&self) -> Result<String, Self::Error>;
    fn remember(&self) -> Result<Save, Self::Error>;
    fn refuse(&self, answer: &str) -> Result<(), Self::Error>;
}
pub enum Save {
    Saved,
    Removed,
    Unsaved,
}

pub fn ask<Q: Question>(q: &Q, keep: bool) -> Result<String, Q::Error> {
    if keep && q.allowed()? {
        return Ok("yes".into());
    }
    let Ok(_window) = WINDOW.try_lock() else {
        return Ok("busy".into());
    };
    // Recheck after acquiring the window: the launcher may have allowed it.
    let mut h = q.history()?;
    h.allowed &= keep;
    if let Some(answer) = h.decision() {
        return Ok(answer.into());
    }
    if keep && q.removed()? {
        return Ok("removed".into());
    }
    let answer = q.prompt()?;
    match answer.as_str() {
        "yes" if keep => match q.remember()? {
            Save::Removed => return Ok("removed".into()),
            Save::Unsaved => return Ok("unsaved".into()),
            Save::Saved => {}
        },
        "no" | "timeout" => {
            q.refuse(&answer)?;
            if answer == "timeout" && timeout_limit(h.attempts) {
                return Ok("limit".into());
            }
        }
        _ => {}
    }
    Ok(answer)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    struct Dialog {
        total: usize,
        answer: &'static str,
        asked: Cell<usize>,
    }
    impl Question for Dialog {
        type Error = ();
        fn allowed(&self) -> Result<bool, ()> {
            Ok(false)
        }
        fn history(&self) -> Result<History, ()> {
            Ok(History {
                allowed: false,
                refused: false,
                attempts: 1,
                total: self.total,
            })
        }
        fn removed(&self) -> Result<bool, ()> {
            Ok(false)
        }
        fn prompt(&self) -> Result<String, ()> {
            self.asked.set(self.asked.get() + 1);
            assert_eq!(ask(self, true).unwrap(), "busy");
            if self.answer == "err" {
                return Err(());
            }
            Ok(self.answer.into())
        }
        fn remember(&self) -> Result<Save, ()> {
            Ok(Save::Removed)
        }
        fn refuse(&self, s: &str) -> Result<(), ()> {
            assert_eq!(s, "timeout");
            Ok(())
        }
    }
    #[test]
    fn one_window_and_late_revocation() {
        let mut q = Dialog {
            total: 4,
            answer: "yes",
            asked: Cell::new(0),
        };
        assert_eq!(ask(&q, true).unwrap(), "limit");
        assert_eq!(q.asked.get(), 0);
        q.total = 1;
        q.answer = "err";
        assert!(ask(&q, true).is_err());
        q.answer = "yes";
        assert_eq!(ask(&q, true).unwrap(), "removed");
        assert_eq!(ask(&q, false).unwrap(), "yes");
        q.answer = "timeout";
        assert_eq!(ask(&q, true).unwrap(), "limit");
        assert_eq!(q.asked.get(), 4);
    }
    #[test]
    fn lock_and_replace() {
        let pid = std::process::id();
        let dir = std::env::temp_dir().join(format!("earth-approvals-{pid}"));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("approvals.json");
        let guard = lock(&path).unwrap();
        let other = OpenOptions::new()
            .read(true)
            .write(true)
            .open(sibling(&path, ".lock"))
            .unwrap();
        assert!(matches!(other.try_lock(), Err(TryLockError::WouldBlock)));
        drop(guard);
        other.try_lock().unwrap();
        assert_eq!(read(&path), None);
        publish(&path, pid, "{}").unwrap();
        publish(&path, pid, "{\"allowed\":{}}").unwrap();
        assert_eq!(read(&path).unwrap(), "{\"allowed\":{}}");
        drop(other);
        fs::remove_file(path).unwrap();
        fs::remove_file(dir.join("approvals.json.lock")).unwrap();
        fs::remove_dir(dir).unwrap();
    }
}
