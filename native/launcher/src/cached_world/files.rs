//! A single file owner for the new session. Do not traverse another
//! session directory or interpret any filenames supplied by the game.
use std::{
    fs::{self, File},
    io,
    path::{Path, PathBuf},
    sync::mpsc::{self, RecvTimeoutError, SyncSender},
    thread::{self, JoinHandle},
    time::{Duration, Instant, SystemTime},
};

pub(super) struct Files {
    tx: Option<SyncSender<Vec<String>>>,
    worker: Option<JoinHandle<()>>,
}

fn remove(dir: &Path, name: &str) {
    let path = Path::new(name);
    if path.parent() != Some(dir)
        || !path
            .file_name()
            .is_some_and(|n| n.to_string_lossy().starts_with("hm_"))
        || !matches!(
            path.extension().and_then(|e| e.to_str()),
            Some("ter" | "png")
        )
    {
        return;
    }
    for ms in [0, 20, 50, 100, 250] {
        if ms != 0 {
            thread::sleep(Duration::from_millis(ms));
        }
        match fs::remove_file(path) {
            Ok(()) => return,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return,
            Err(e) if e.kind() == io::ErrorKind::PermissionDenied => continue,
            Err(_) => break,
        }
    }
    eprintln!("earthd: could not release terrain file {}", path.display());
}

impl Files {
    pub(super) fn start(dir: PathBuf, marker: File) -> io::Result<Self> {
        let (tx, rx) = mpsc::sync_channel::<Vec<String>>(64);
        let worker = thread::Builder::new()
            .name("bnge-files".into())
            .spawn(move || {
                let period = Duration::from_secs(60);
                let mut due = Instant::now() + period;
                loop {
                    match rx.recv_timeout(due.saturating_duration_since(Instant::now())) {
                        Ok(paths) => {
                            for name in paths {
                                remove(&dir, &name);
                            }
                        }
                        Err(RecvTimeoutError::Disconnected) => break,
                        Err(RecvTimeoutError::Timeout) => {}
                    }
                    if Instant::now() >= due {
                        if let Err(e) = marker.set_modified(SystemTime::now()) {
                            eprintln!("earthd: session marker update failed: {e}");
                        }
                        due = Instant::now() + period;
                    }
                }
            })?;
        Ok(Self {
            tx: Some(tx),
            worker: Some(worker),
        })
    }

    pub(super) fn release(&self, paths: Vec<String>) {
        if !paths.is_empty() && self.tx.as_ref().unwrap().try_send(paths).is_err() {
            // Keep the private files for session cleanup on overload. A
            // blocked disk must never freeze the socket loop.
            eprintln!("earthd: terrain removal deferred to session cleanup");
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
