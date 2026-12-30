//! A single file owner for the new session. Do not traverse another
//! session directory or interpret any filenames supplied by the game.
use std::{
    fs::{self, File},
    io,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicUsize, Ordering},
        mpsc::{self, RecvTimeoutError, Sender},
        Arc,
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant, SystemTime},
};

// Each job reserves all names until its result is delivered. Keep
// released names charged until deletion succeeds, even after a rollback.
pub(super) const PATH_LIMIT: usize = 256;
// The finished blocks of a Python worker have more files each, and need room
// for as many blocks: those the players hold and all jobs.
const BLOCKS: usize = 17;

fn available(held: usize, jobs: usize, removing: usize, per_job: usize) -> bool {
    held.saturating_add(removing)
        .saturating_add(jobs.saturating_add(1).saturating_mul(per_job))
        <= PATH_LIMIT.max(BLOCKS.saturating_mul(per_job))
}

pub(super) struct Files {
    per_job: usize,
    tx: Option<Sender<Vec<String>>>,
    removing: Arc<AtomicUsize>,
    worker: Option<JoinHandle<()>>,
}

fn ours(dir: &Path, name: &str) -> bool {
    let path = Path::new(name);
    path.parent() == Some(dir)
        && path
            .file_name()
            .is_some_and(|n| n.to_string_lossy().starts_with("hm_"))
        && matches!(
            path.extension().and_then(|e| e.to_str()),
            Some("ter" | "png")
        )
}

fn remove(dir: &Path, name: &str) -> bool {
    let path = Path::new(name);
    if !ours(dir, name) {
        return false;
    }
    for ms in [0, 20, 50, 100, 250] {
        if ms != 0 {
            thread::sleep(Duration::from_millis(ms));
        }
        match fs::remove_file(path) {
            Ok(()) => return true,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return true,
            Err(e) if earth_world::staging::held(&e) => continue,
            Err(_) => break,
        }
    }
    eprintln!("earthd: could not release terrain file {}", path.display());
    false
}

/// Try the files that could not be removed once more, without waiting. A file
/// that stays charged for good would in the end leave no room for new terrain.
fn retry(stuck: &mut Vec<String>, outstanding: &AtomicUsize) {
    stuck.retain(|name| {
        let gone = match fs::remove_file(name) {
            Ok(()) => true,
            Err(e) => e.kind() == io::ErrorKind::NotFound,
        };
        if gone {
            outstanding.fetch_sub(1, Ordering::Relaxed);
        }
        !gone
    });
}

impl Files {
    pub(super) fn start(dir: PathBuf, marker: File, per_job: usize) -> io::Result<Self> {
        // Admission bounds the number of outstanding paths. Never discard
        // ownership of a released filename when a slow disk delays this worker.
        let (tx, rx) = mpsc::channel::<Vec<String>>();
        let removing = Arc::new(AtomicUsize::new(0));
        let outstanding = removing.clone();
        let worker = thread::Builder::new()
            .name("bnge-files".into())
            .spawn(move || {
                let period = Duration::from_secs(60);
                let mut due = Instant::now() + period;
                let mut stuck = Vec::new();
                loop {
                    match rx.recv_timeout(due.saturating_duration_since(Instant::now())) {
                        Ok(paths) => {
                            for name in paths {
                                if remove(&dir, &name) {
                                    outstanding.fetch_sub(1, Ordering::Relaxed);
                                } else if ours(&dir, &name) {
                                    stuck.push(name);
                                }
                            }
                        }
                        Err(RecvTimeoutError::Disconnected) => break,
                        Err(RecvTimeoutError::Timeout) => {}
                    }
                    if Instant::now() >= due {
                        retry(&mut stuck, &outstanding);
                        if let Err(e) = marker.set_modified(SystemTime::now()) {
                            eprintln!("earthd: session marker update failed: {e}");
                        }
                        due = Instant::now() + period;
                    }
                }
            })?;
        Ok(Self {
            per_job,
            tx: Some(tx),
            removing,
            worker: Some(worker),
        })
    }

    pub(super) fn can_build(&self, held: usize, jobs: usize) -> bool {
        !self.worker.as_ref().unwrap().is_finished()
            && available(
                held,
                jobs,
                self.removing.load(Ordering::Relaxed),
                self.per_job,
            )
    }

    pub(super) fn release(&self, paths: Vec<String>) {
        if !paths.is_empty() {
            self.removing.fetch_add(paths.len(), Ordering::Relaxed);
            // The worker is the only receiver. A failed send means it
            // has stopped. Leave those paths charged against the limit.
            let _ = self.tx.as_ref().unwrap().send(paths);
        }
    }
}

impl Drop for Files {
    fn drop(&mut self) {
        self.tx.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn job_delivery_release_and_removal_transfer_the_same_budget() {
        assert!(available(0, 16, 0, 15));
        assert!(!available(2, 16, 0, 15));
        assert!(available(0, 63, 0, 4));
        assert!(!available(0, 64, 0, 4));
        assert!(!available(0, 63, 1, 4));
        assert!(!available(3, 62, 2, 4));
        let available = |a, b, c| available(a, b, c, 2);
        assert!(available(0, 127, 0));
        assert!(!available(0, 128, 0));
        assert!(!available(2, 127, 0));
        assert!(!available(0, 127, 2));
        assert!(!available(0, 127, 1));
        assert!(!available(PATH_LIMIT, 0, 0));
        assert!(available(40, 60, 94));
        assert!(!available(40, 60, 95));
        assert!(!available(0, usize::MAX, 0));
        // A block with 23 paths. The other modes, up to 15, keep the limit.
        assert!(super::available(9 * 23, 7, 0, 23));
        assert!(!super::available(9 * 23, 7, 1, 23));
    }

    #[test]
    fn burst_of_releases_drains_before_exit_without_traversing_other_files() {
        let dir = std::env::temp_dir().join(format!("earth-file-burst-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let marker = dir.join(".earthd-session");
        let files = Files::start(dir.clone(), File::create_new(&marker).unwrap(), 2).unwrap();
        let removing = files.removing.clone();
        let paths: Vec<_> = (0..PATH_LIMIT)
            .map(|i| {
                let name = dir.join(format!("hm_{i}.ter"));
                fs::write(&name, b"fixture").unwrap();
                name.into_os_string().into_string().unwrap()
            })
            .collect();
        for path in paths {
            files.release(vec![path]);
        }
        drop(files);
        assert_eq!(removing.load(Ordering::Relaxed), 0);
        assert!(marker.is_file());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        fs::remove_file(marker).unwrap();
        fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn a_file_held_for_long_is_tried_again() {
        let dir = std::env::temp_dir().join(format!("earth-file-stuck-{}", std::process::id()));
        // (a folder cannot be removed as a file, on any system)
        let path = dir.join("hm_1.ter");
        fs::create_dir_all(&path).unwrap();
        let name = path.to_str().unwrap().to_owned();
        assert!(ours(&dir, &name) && !remove(&dir, &name));
        let mut stuck = vec![name];
        let charged = AtomicUsize::new(1);
        retry(&mut stuck, &charged);
        assert_eq!((stuck.len(), charged.load(Ordering::Relaxed)), (1, 1));
        fs::remove_dir(&path).unwrap();
        fs::write(&path, b"fixture").unwrap();
        retry(&mut stuck, &charged);
        assert_eq!((stuck.len(), charged.load(Ordering::Relaxed)), (0, 0));
        assert!(!path.exists());
        fs::remove_dir(dir).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn a_file_held_for_a_moment_is_still_removed() {
        use std::os::windows::fs::OpenOptionsExt;
        let dir = std::env::temp_dir().join(format!("earth-file-held-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("hm_1.ter");
        fs::write(&path, b"fixture").unwrap();
        // Like a virus scanner: others may read and write, but not delete.
        let scanner = File::options().read(true).share_mode(3).open(&path);
        let scanner = scanner.unwrap();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(60));
            drop(scanner);
        });
        assert!(remove(&dir, path.to_str().unwrap()));
        assert!(!path.exists());
        fs::remove_dir(dir).unwrap();
    }
}
