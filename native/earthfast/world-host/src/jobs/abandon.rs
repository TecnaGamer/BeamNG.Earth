//! The list of left anchors that running block jobs look at (blockworker.abandoned): one JSON file
//! in the session's folder. One list for all workers of a session.
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::{Mutex, MutexGuard},
    time::{Duration, SystemTime},
};

const FILE: &str = "abandoned_anchors.json";

#[derive(Default)]
struct State {
    /// Anchor to its running jobs: all, cancelled.
    running: BTreeMap<u64, (usize, usize)>,
    /// What the file holds. None: not known, write it again.
    written: Option<BTreeSet<u64>>,
    stamp: Option<SystemTime>,
    serial: u64,
}

pub struct Abandoned {
    path: PathBuf,
    state: Mutex<State>,
}

impl Abandoned {
    pub fn new(session: &Path) -> Self {
        let state = State {
            written: Some(BTreeSet::new()),
            ..Default::default()
        };
        Self {
            path: session.join(FILE),
            state: Mutex::new(state),
        }
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Count a job of this anchor. Send it only once clear says that its anchor is off the list.
    pub fn enter(&self, anchor: u64) -> Running<'_> {
        let mut state = self.lock();
        state.running.entry(anchor).or_default().0 += 1;
        let _ = self.publish(&mut state);
        Running {
            list: self,
            anchor,
            cancelled: false,
        }
    }

    /// Write the list again with a new time, even if it has not changed.
    pub fn renew(&self) {
        self.lock().written = None;
    }

    fn publish(&self, state: &mut State) -> io::Result<()> {
        // An anchor two players share stays wanted until both have left it.
        let left: BTreeSet<_> = state
            .running
            .iter()
            .filter(|(_, (all, cancelled))| all == cancelled)
            .map(|(&anchor, _)| anchor)
            .collect();
        if state.written.as_ref() == Some(&left) {
            return Ok(());
        }
        let done = if left.is_empty() {
            match fs::remove_file(&self.path) {
                Err(e) if e.kind() != io::ErrorKind::NotFound => Err(e),
                _ => Ok(()),
            }
        } else {
            self.write(state, &left)
        };
        if done.is_ok() {
            state.written = Some(left);
        }
        done
    }

    fn write(&self, state: &mut State, left: &BTreeSet<u64>) -> io::Result<()> {
        state.serial += 1;
        let tmp = self.path.with_file_name(format!(
            "{FILE}.{}-{}.tmp",
            std::process::id(),
            state.serial
        ));
        // The workers read the list again only when its time changes, and two writes can fall into
        // one step of the file system's clock.
        let now = SystemTime::now();
        let stamp = state
            .stamp
            .map_or(now, |last| now.max(last + Duration::from_millis(1)));
        let done = (|| {
            let mut file = File::create(&tmp)?;
            file.write_all(serde_json::to_string(left)?.as_bytes())?;
            file.set_modified(stamp)?;
            drop(file);
            fs::rename(&tmp, &self.path)
        })();
        match done {
            Ok(()) => state.stamp = Some(stamp),
            Err(_) => {
                let _ = fs::remove_file(&tmp);
            }
        }
        done
    }
}

impl Drop for Abandoned {
    fn drop(&mut self) {
        let state = self.state.get_mut().unwrap_or_else(|e| e.into_inner());
        if state.written.as_ref().is_none_or(|w| !w.is_empty()) {
            let _ = fs::remove_file(&self.path);
        }
    }
}

/// One counted job, from before it is sent until its answer is in or its process is gone.
#[must_use]
pub struct Running<'a> {
    list: &'a Abandoned,
    anchor: u64,
    cancelled: bool,
}

impl Running<'_> {
    /// Is the anchor off the list on disk? A worker that reads the file can hold a write off on
    /// Windows: ask again.
    pub fn clear(&self) -> io::Result<()> {
        let mut state = self.list.lock();
        let done = self.list.publish(&mut state);
        match &state.written {
            Some(written) if !written.contains(&self.anchor) => Ok(()),
            _ => done,
        }
    }

    /// May be called again: a failed write is repeated then.
    pub fn cancel(&mut self) {
        let mut state = self.list.lock();
        if !self.cancelled {
            self.cancelled = true;
            state.running.get_mut(&self.anchor).unwrap().1 += 1;
        }
        let _ = self.list.publish(&mut state);
    }
}

impl Drop for Running<'_> {
    fn drop(&mut self) {
        let mut state = self.list.lock();
        let jobs = state.running.get_mut(&self.anchor).unwrap();
        jobs.0 -= 1;
        jobs.1 -= usize::from(self.cancelled);
        if jobs.0 == 0 {
            state.running.remove(&self.anchor);
        }
        let _ = self.list.publish(&mut state);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_anchor_is_listed_while_all_its_running_jobs_are_cancelled() {
        let dir = std::env::temp_dir().join(format!("earth-left-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let read = || fs::read_to_string(dir.join(FILE)).ok();
        let time = || fs::metadata(dir.join(FILE)).unwrap().modified().unwrap();
        let list = Abandoned::new(&dir);
        let mut first = list.enter(9);
        let mut second = list.enter(9);
        let mut other = list.enter(10);
        first.cancel();
        first.cancel();
        assert_eq!(read(), None);
        second.cancel();
        assert_eq!(read().unwrap(), "[9]");
        let before = time();
        other.cancel();
        assert_eq!(read().unwrap(), "[9,10]");
        assert!(time() >= before + Duration::from_millis(1));
        // The next job of the anchor goes out only after the list was written without it.
        let back = list.enter(9);
        back.clear().unwrap();
        assert_eq!(read().unwrap(), "[10]");
        drop((first, second, other));
        assert_eq!(read(), None);
        drop(back);
        assert!(list.lock().running.is_empty());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 0);

        // A cancelled job that has ended counts no more: the other one is still wanted.
        let mut gone = list.enter(9);
        let wanted = list.enter(9);
        gone.cancel();
        drop(gone);
        assert_eq!(read(), None);
        drop(wanted);

        // A write that fails is repeated: a folder that is not empty stands in for a file in use.
        let blocker = dir.join(FILE).join("x");
        fs::create_dir_all(&blocker).unwrap();
        let mut held = list.enter(3);
        held.cancel();
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        fs::remove_dir_all(dir.join(FILE)).unwrap();
        held.cancel();
        assert_eq!(read().unwrap(), "[3]");
        fs::remove_file(dir.join(FILE)).unwrap();
        fs::create_dir_all(&blocker).unwrap();
        drop(held);
        let wanted = list.enter(3);
        assert!(wanted.clear().is_err());
        list.enter(4).clear().unwrap();
        fs::remove_dir_all(dir.join(FILE)).unwrap();
        wanted.clear().unwrap();
        // The same list again gets a new time; the end of the session removes it.
        let mut held = list.enter(5);
        held.cancel();
        let before = time();
        list.renew();
        held.cancel();
        assert!(time() > before);
        std::mem::forget(held);
        drop(wanted);
        drop(list);
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 0);
        fs::remove_dir(&dir).unwrap();
    }
}
