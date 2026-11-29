//! Output that never blocks live-serve's main loop (the loop that runs the weather's heartbeat, the radio's fades,
//! slot closes and retries, and the EOF exit). A stalled stdout or stderr reader (a parent alive but no longer
//! draining its pipes) can then hold up only these writer threads:
//! - [`Latest`]: the state line. A one-line slot: the newest line replaces one not yet written (each is a full
//!   snapshot), so it is bounded at one line.
//! - [`Logger`] / [`elog!`]: log lines through a bounded queue to stderr; a full queue drops the line (counted).
//!   Before [`init_log`] (tests, the offline commands) `elog!` writes to stderr directly.

use std::io::Write;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{sync_channel, SyncSender, TrySendError};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::{Duration, Instant};

#[derive(Default)]
pub struct Latest {
    slot: Mutex<Option<String>>,
    cv: Condvar,
    /// the writer is not in a write (nothing pending: the last offer was written)
    idle: Mutex<bool>,
    idle_cv: Condvar,
    gone: AtomicBool,
    pub written: AtomicU64,
    pub replaced: AtomicU64,
}

impl Latest {
    /// Start the writer thread over `w` (one line per offer, flushed).
    pub fn spawn<W: Write + Send + 'static>(mut w: W, name: &str) -> Arc<Latest> {
        let l = Arc::new(Latest { idle: Mutex::new(true), ..Default::default() });
        let l2 = l.clone();
        let r = std::thread::Builder::new().name(name.into()).spawn(move || loop {
            let line = {
                let mut s = l2.slot.lock().unwrap_or_else(|e| e.into_inner());
                while s.is_none() {
                    s = l2.cv.wait(s).unwrap_or_else(|e| e.into_inner());
                }
                *l2.idle.lock().unwrap_or_else(|e| e.into_inner()) = false;
                s.take()
            };
            let Some(line) = line else { continue };
            if writeln!(w, "{line}").and_then(|_| w.flush()).is_err() {
                l2.gone.store(true, Ordering::Relaxed);
                *l2.idle.lock().unwrap_or_else(|e| e.into_inner()) = true;
                l2.idle_cv.notify_all();
                return;
            }
            l2.written.fetch_add(1, Ordering::Relaxed);
            {
                // (under the slot's lock, as offer sets it: a line offered meanwhile is never reported written)
                let s = l2.slot.lock().unwrap_or_else(|e| e.into_inner());
                *l2.idle.lock().unwrap_or_else(|e| e.into_inner()) = s.is_none();
            }
            l2.idle_cv.notify_all();
        });
        if r.is_err() {
            l.gone.store(true, Ordering::Relaxed);
        }
        l
    }

    /// Hand a line to the writer; never waits for the write.
    pub fn offer(&self, line: String) {
        let mut s = self.slot.lock().unwrap_or_else(|e| e.into_inner());
        if s.replace(line).is_some() {
            self.replaced.fetch_add(1, Ordering::Relaxed);
        }
        *self.idle.lock().unwrap_or_else(|e| e.into_inner()) = false;
        drop(s);
        self.cv.notify_one();
    }

    /// The reader went away (a write failed).
    pub fn gone(&self) -> bool {
        self.gone.load(Ordering::Relaxed)
    }

    /// Wait at most `d` for everything offered to be written (a last line before exiting); false on time out.
    pub fn flush_for(&self, d: Duration) -> bool {
        let end = Instant::now() + d;
        let mut idle = self.idle.lock().unwrap_or_else(|e| e.into_inner());
        while !*idle && !self.gone() {
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            idle = self.idle_cv.wait_timeout(idle, left).unwrap_or_else(|e| e.into_inner()).0;
        }
        *idle
    }
}

/// Before a non-zero exit: the reason to stderr and the failed line to stdout, each given at most a second (a reader
/// that stopped cannot keep the process from exiting).
pub fn last_words(why: &str, out: &Latest, failed: &str) {
    let (tx, rx) = std::sync::mpsc::channel();
    let why = why.to_owned();
    let _ = std::thread::Builder::new().name("last-words".into()).spawn(move || {
        eprintln!("{why}");
        let _ = tx.send(());
    });
    out.offer(failed.to_owned());
    out.flush_for(Duration::from_secs(1));
    let _ = rx.recv_timeout(Duration::from_secs(1));
}

pub const LOG_QUEUE: usize = 256;

pub struct Logger {
    tx: SyncSender<String>,
    pub dropped: Arc<AtomicU64>,
}

impl Logger {
    /// Start the log writer over `w`.
    pub fn spawn<W: Write + Send + 'static>(mut w: W) -> Logger {
        let (tx, rx) = sync_channel::<String>(LOG_QUEUE);
        let dropped = Arc::new(AtomicU64::new(0));
        let d2 = dropped.clone();
        let _ = std::thread::Builder::new().name("log".into()).spawn(move || {
            let mut said = 0u64;
            for line in rx {
                let d = d2.load(Ordering::Relaxed);
                if d > said {
                    let _ = writeln!(w, "live-serve: {} log lines dropped (stderr was not read)", d - said);
                    said = d;
                }
                if writeln!(w, "{line}").and_then(|_| w.flush()).is_err() {
                    return;
                }
            }
        });
        Logger { tx, dropped }
    }

    /// Queue a line; never waits (a full queue drops it).
    pub fn log(&self, line: String) {
        match self.tx.try_send(line) {
            Ok(()) => {}
            Err(TrySendError::Full(_)) | Err(TrySendError::Disconnected(_)) => {
                self.dropped.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

static LOG: OnceLock<Logger> = OnceLock::new();

/// live-serve: from here on `elog!` queues to the stderr writer thread.
pub fn init_log() {
    let _ = LOG.set(Logger::spawn(std::io::stderr()));
}

pub fn log(line: String) {
    match LOG.get() {
        Some(l) => l.log(line),
        None => eprintln!("{line}"),
    }
}

/// `eprintln!` that never blocks live-serve's main loop (outlet.rs).
macro_rules! elog {
    ($($t:tt)*) => {
        $crate::outlet::log(format!($($t)*))
    };
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// A reader that never reads: the first write blocks until the test ends.
    pub(crate) struct Stalled(pub std::sync::mpsc::Receiver<()>);
    impl Write for Stalled {
        fn write(&mut self, _: &[u8]) -> std::io::Result<usize> {
            let _ = self.0.recv();
            Err(std::io::ErrorKind::BrokenPipe.into())
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    #[test]
    fn a_stalled_reader_never_blocks_the_caller() {
        let (_hold, rx) = std::sync::mpsc::channel();
        let l = Latest::spawn(Stalled(rx), "stalled-out");
        let t = Instant::now();
        for i in 0..10_000 {
            l.offer(format!("line {i}"));
        }
        assert!(t.elapsed() < Duration::from_secs(1));
        assert!(l.replaced.load(Ordering::Relaxed) >= 9_990, "one line kept, the rest replaced");
        assert!(!l.flush_for(Duration::from_millis(50)), "the stalled write never finishes");
        let (_hold2, rx2) = std::sync::mpsc::channel();
        let g = Logger::spawn(Stalled(rx2));
        for i in 0..10_000 {
            g.log(format!("log {i}"));
        }
        assert!(t.elapsed() < Duration::from_secs(2));
        assert!(g.dropped.load(Ordering::Relaxed) >= 10_000 - LOG_QUEUE as u64 - 1);
    }

    #[test]
    fn lines_are_written_in_order_and_flushed_before_exit() {
        #[derive(Clone, Default)]
        struct Buf(Arc<Mutex<Vec<u8>>>);
        impl Write for Buf {
            fn write(&mut self, b: &[u8]) -> std::io::Result<usize> {
                self.0.lock().unwrap().extend_from_slice(b);
                Ok(b.len())
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }
        let b = Buf::default();
        let l = Latest::spawn(b.clone(), "buf-out");
        l.offer("a".into());
        assert!(l.flush_for(Duration::from_secs(2)));
        l.offer("b".into());
        assert!(l.flush_for(Duration::from_secs(2)));
        assert_eq!(String::from_utf8(b.0.lock().unwrap().clone()).unwrap(), "a\nb\n");
    }
}
