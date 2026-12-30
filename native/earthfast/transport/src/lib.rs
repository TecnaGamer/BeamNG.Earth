//! BeamNG.Earth TCP transport. Use Host::start with a bound listener, then wait
//! for a batch and process it in order. For each Frame, call WireCore::consumed
//! with its size including the header once the handler has finished with it.
//! A foreign event loop can install a nonblocking waker and call take instead.
//! Call shutdown before leaving to join all threads.
pub mod frame;
mod merge;
mod record;
mod wire;

pub use record::read as read_recording;
pub use wire::{os_error, End, WireCore};
use std::io::Write;
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, Weak};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// a frame waiting this long for the Python lane is logged (earthd.LAG_STALL_S)
const STALL_S: f64 = 2.0;
/// waits kept per stats interval (the percentiles of the host line)
const WAITS_MAX: usize = 100_000;

/// One connection event delivered to the handler.
pub enum Ev {
    Connect(Arc<WireCore>),
    Frame(u64, Vec<u8>, Instant),
    /// the reading ended: None at a clean EOF (or after this side closed)
    End(u64, Option<End>),
    /// the outgoing queue went below LOW for a waiting drain() (or the connection went)
    Drained(u64),
}

#[derive(Default)]
struct Stats {
    frames_in: u64,
    bytes_in: u64,
    frames_out: u64,
    bytes_out: u64,
    /// each frame's wait before Python took it, µs
    waits: Vec<u32>,
    wait_n: u64,
    wait_max_us: u64,
    connections: u64,
    /// poses merged (1b)
    merged: u64,
}

#[derive(Default)]
struct Inbox {
    abandoned: bool,
    evs: Vec<Ev>,
    /// the wake byte is written and Python has not taken the inbox since
    woken: bool,
    /// Native jobs can finish between the consumer checking its queue and sleeping.
    notified: bool,
    /// a stall logged for the frames waiting now (once per stall)
    stall_logged: bool,
}

struct Shared {
    inbox: Mutex<Inbox>,
    ready: Condvar,
    /// the watchdog's wake-ups (a thread ended, shutdown)
    cv: Condvar,
    /// this end of the wake pair (non-blocking: one byte per wake, a full buffer only means a wake is already there)
    waker: Mutex<Option<Box<dyn Write + Send>>>,
    stop: AtomicBool,
    /// accepting stopped (Host.close)
    closed: AtomicBool,
    /// the accept thread and the connections' threads still running: once closed and none is, the watchdog ends by
    /// itself (letting go of the logger) when nothing is left to take
    live: AtomicUsize,
    /// 1b: consecutive poses merged while they wait for the lane (BNGE_HOST_MERGE=off: never)
    merge: bool,
    /// 1c: BNGE_HOST_RECORD (None: nothing recorded)
    record: Option<record::Recording>,
    stats: Mutex<Stats>,
    conns: Mutex<Vec<Weak<WireCore>>>,
}

impl Shared {
    fn thread_done(&self) {
        self.live.fetch_sub(1, Ordering::SeqCst);
        let _ib = self.inbox();
        self.cv.notify_all();
    }

    fn inbox(&self) -> std::sync::MutexGuard<'_, Inbox> {
        self.inbox.lock().unwrap_or_else(|p| p.into_inner())
    }

    fn stats(&self) -> std::sync::MutexGuard<'_, Stats> {
        self.stats.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// An event for Python; the first since Python last took the inbox wakes the loop.
    pub fn push(&self, ev: Ev) {
        let wake = {
            let mut ib = self.inbox();
            if ib.abandoned {
                return;
            }
            ib.evs.push(ev);
            !std::mem::replace(&mut ib.woken, true)
        };
        if wake {
            self.wake();
        }
    }

    pub fn stopping(&self) -> bool {
        self.stop.load(Ordering::SeqCst)
    }

    /// A frame read (its bytes already counted unread): into the inbox, or, with the merge on (1b, merge.rs), into
    /// the pose before it when that is its connection's previous frame still waiting there (a drained mark is no
    /// frame) and they may merge: the merged pose keeps the earlier one's place and read time. Merging as frames
    /// come keeps a stalled lane's poses one frame (and its unread bytes small) however long the stall.
    pub fn push_frame(&self, w: &WireCore, data: Vec<u8>, at: Instant) {
        let mut merged = None;
        let wake = {
            let mut ib = self.inbox();
            if ib.abandoned {
                return;
            }
            if self.merge && merge::maybe_pose(&data) {
                let prev = ib.evs.iter_mut().rev().find(|p| ev_id(p) == w.id && !matches!(p, Ev::Drained(_)));
                if let Some(Ev::Frame(_, prev, _)) = prev {
                    if merge::maybe_pose(prev) {
                        if let Some(m) = merge::merge(prev, &data) {
                            merged = Some((prev.len() + data.len() + 2 * frame::HEADER, m.len() + frame::HEADER));
                            *prev = m;
                        }
                    }
                }
            }
            if merged.is_none() {
                ib.evs.push(Ev::Frame(w.id, data, at));
            }
            !std::mem::replace(&mut ib.woken, true)
        };
        if let Some((old, new)) = merged {
            w.merged(old, new);
            self.stats().merged += 1;
        }
        if wake {
            self.wake();
        }
    }

    fn wake(&self) {
        self.ready.notify_one();
        if let Some(w) = self.waker.lock().unwrap_or_else(|p| p.into_inner()).as_mut() {
            let _ = w.write(&[1]);
        }
    }

    pub fn count_in(&self, bytes: u64) {
        let mut s = self.stats();
        s.frames_in += 1;
        s.bytes_in += bytes;
    }

    pub fn count_out(&self, frames: u64, bytes: u64) {
        let mut s = self.stats();
        s.frames_out += frames;
        s.bytes_out += bytes;
    }
}

#[cfg(windows)]
fn raise_thread() {
    // (the event loop's treatment, earthd.LOOP_RAISE / budget.raise_thread: Windows threads start at normal priority
    // whatever their creator's)
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentThread() -> isize;
        fn SetThreadPriority(thread: isize, priority: i32) -> i32;
    }
    const THREAD_PRIORITY_ABOVE_NORMAL: i32 = 1;
    // SAFETY: GetCurrentThread's pseudo handle needs no closing
    unsafe {
        SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_ABOVE_NORMAL);
    }
}

#[cfg(not(windows))]
fn raise_thread() {
    // (Linux: threads inherit the creating thread's niceness, scheduling class and CPU set: the loop's)
}

fn spawn<F: FnOnce() + Send + 'static>(name: String, raise: bool, f: F) -> std::io::Result<JoinHandle<()>> {
    std::thread::Builder::new().name(name).spawn(move || {
        if raise {
            raise_thread();
        }
        f()
    })
}


/// The default Rust consumer sleeps on a condition variable with no polling thread.
pub struct Options {
    pub raise_threads: bool,
    pub merge: bool,
    pub record: Option<std::path::PathBuf>,
    pub record_out: bool,
    /// Optional nonblocking writer. Receives one byte per new batch.
    pub waker: Option<Box<dyn Write + Send>>,
    /// Start the watchdog only when a caller wants stall notifications.
    pub on_stall: Option<Box<dyn Fn(usize, f64) + Send>>,
}

impl Default for Options {
    fn default() -> Self {
        Self { raise_threads: false, merge: true, record: None, record_out: false, waker: None, on_stall: None }
    }
}

#[derive(Debug)]
pub enum StartError {
    Address(std::io::Error),
    Accept(std::io::Error),
    Watchdog(std::io::Error),
}

#[derive(Debug, Default, PartialEq)]
pub struct Snapshot {
    pub frames_in: u64,
    pub bytes_in: u64,
    pub frames_out: u64,
    pub bytes_out: u64,
    pub connections: u64,
    pub wait_n: u64,
    pub merged: u64,
    pub wait_p50_ms: f64,
    pub wait_p99_ms: f64,
    pub wait_max_ms: f64,
}

impl Stats {
    fn snapshot(&mut self) -> Snapshot {
        // The sample is capped by arrival order. Selection permutes only the samples
        // already retained, so later arrivals and repeated snapshots keep the same ranks.
        let mut pick = |q: f64| {
            let w = &mut self.waits;
            if w.is_empty() {
                return 0.0;
            }
            let i = ((q * w.len() as f64).ceil() as usize).clamp(1, w.len()) - 1;
            *w.select_nth_unstable(i).1 as f64 / 1000.0
        };
        Snapshot {
            frames_in: self.frames_in,
            bytes_in: self.bytes_in,
            frames_out: self.frames_out,
            bytes_out: self.bytes_out,
            connections: self.connections,
            wait_n: self.wait_n,
            merged: self.merged,
            wait_p50_ms: pick(0.5),
            wait_p99_ms: pick(0.99),
            wait_max_ms: self.wait_max_us as f64 / 1000.0,
        }
    }
}

pub struct Host {
    shared: Arc<Shared>,
    addr: SocketAddr,
    accept: Mutex<Option<JoinHandle<()>>>,
    watch: Mutex<Option<JoinHandle<()>>>,
    threads: Arc<Mutex<Vec<JoinHandle<()>>>>,
}

fn accept_loop(listener: TcpListener, shared: Arc<Shared>, raise: bool, threads: Arc<Mutex<Vec<JoinHandle<()>>>>) {
    let next = AtomicU64::new(1);
    for conn in listener.incoming() {
        if shared.closed.load(Ordering::SeqCst) || shared.stop.load(Ordering::SeqCst) {
            break;
        }
        let sock = match conn {
            Ok(s) => s,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(_) => {
                // (EMFILE and kin: asyncio logs and pauses accepting; a short wait keeps this from spinning)
                std::thread::sleep(Duration::from_millis(100));
                continue;
            }
        };
        let _ = sock.set_nodelay(true);
        let id = next.fetch_add(1, Ordering::Relaxed);
        let w = match WireCore::new(id, sock, shared.clone()) {
            Ok(w) => w,
            Err(_) => continue,
        };
        {
            let mut conns = shared.conns.lock().unwrap_or_else(|p| p.into_inner());
            if shared.stopping() {
                break;
            }
            conns.retain(|c| c.strong_count() > 0);
            conns.push(Arc::downgrade(&w));
        }
        shared.stats().connections += 1;
        shared.push(Ev::Connect(w.clone()));
        let mut t = threads.lock().unwrap_or_else(|p| p.into_inner());
        t.retain(|h| !h.is_finished());
        for (name, reads) in [(format!("bnge-wr-{id}"), false), (format!("bnge-rd-{id}"), true)] {
            let (wc, sh) = (w.clone(), shared.clone());
            shared.live.fetch_add(1, Ordering::SeqCst);
            let started = spawn(name, raise, move || {
                if reads {
                    wc.read_loop();
                } else {
                    wc.write_loop();
                }
                sh.thread_done();
            });
            match started {
                Ok(h) => t.push(h),
                Err(_) => {
                    shared.thread_done();
                    if reads {
                        // (no reader: Python hears the end at once)
                        w.abort();
                        shared.push(Ev::End(id, None));
                    }
                }
            }
        }
    }
    shared.thread_done();
}


fn watch_loop(shared: Arc<Shared>, report: Box<dyn Fn(usize, f64) + Send>) {
    loop {
        let mut ib = shared.inbox();
        if !shared.stop.load(Ordering::SeqCst) {
            ib = shared.cv.wait_timeout(ib, Duration::from_millis(500)).unwrap_or_else(|p| p.into_inner()).0;
        }
        if shared.stop.load(Ordering::SeqCst)
            || (ib.evs.is_empty() && shared.closed.load(Ordering::SeqCst) && shared.live.load(Ordering::SeqCst) == 0)
        {
            break;
        }
        let oldest = ib.evs.iter().find_map(|e| if let Ev::Frame(_, _, at) = e { Some(*at) } else { None });
        if let Some(at) = oldest {
            let waited = at.elapsed().as_secs_f64();
            if waited > STALL_S && !ib.stall_logged {
                ib.stall_logged = true;
                let n = ib.evs.iter().filter(|e| matches!(e, Ev::Frame(..))).count();
                drop(ib);
                report(n, waited);
            }
        }
    }
}

fn ev_id(e: &Ev) -> u64 {
    match e {
        Ev::Connect(w) => w.id,
        Ev::Frame(id, ..) | Ev::End(id, _) | Ev::Drained(id) => *id,
    }
}

impl Host {
    pub fn start(listener: TcpListener, options: Options) -> Result<Self, StartError> {
        let Options { raise_threads, merge, record, record_out, waker, on_stall } = options;
        let addr = listener.local_addr().map_err(StartError::Address)?;
        let shared = Arc::new(Shared {
            ready: Condvar::new(),
            inbox: Mutex::new(Inbox::default()),
            cv: Condvar::new(),
            waker: Mutex::new(waker),
            stop: AtomicBool::new(false),
            closed: AtomicBool::new(false),
            live: AtomicUsize::new(1), // (the accept thread)
            merge,
            record: record.map(|dir| record::Recording {
                dir,
                out: record_out,
                stamp: std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.as_millis())
                    .unwrap_or(0),
            }),
            stats: Mutex::new(Stats::default()),
            conns: Mutex::new(Vec::new()),
        });
        let threads = Arc::new(Mutex::new(Vec::new()));
        let (sh, th) = (shared.clone(), threads.clone());
        let accept = spawn("bnge-io".into(), raise_threads, move || accept_loop(listener, sh, raise_threads, th))
            .map_err(StartError::Accept)?;
        // Construct the owner first so a failed watchdog start also stops the listener.
        let host = Host {
            shared,
            addr,
            accept: Mutex::new(Some(accept)),
            watch: Mutex::new(None),
            threads,
        };
        if let Some(report) = on_stall {
            let sh = host.shared.clone();
            let watch = spawn("bnge-watch".into(), raise_threads, move || watch_loop(sh, report))
                .map_err(StartError::Watchdog)?;
            *host.watch.lock().unwrap_or_else(|p| p.into_inner()) = Some(watch);
        }
        Ok(host)
    }

    pub fn port(&self) -> u16 {
        self.addr.port()
    }

    /// Wake the native consumer after publishing a result to its own queue.
    /// Calls coalesce until the next wait, so check that queue after every
    /// batch, even an empty one. Does not retain the host or signal a foreign waker.
    pub fn notifier(&self) -> impl Fn() + Send + Sync + 'static {
        let weak = Arc::downgrade(&self.shared);
        move || {
            let Some(shared) = weak.upgrade() else { return };
            if !std::mem::replace(&mut shared.inbox().notified, true) {
                shared.ready.notify_one();
            }
        }
    }

    /// A single consumer waits for the next batch. Empty means timeout,
    /// shutdown or a native notification.
    pub fn wait(&self, timeout: Duration) -> Vec<Ev> {
        let (mut ib, _) = self.shared.ready.wait_timeout_while(self.shared.inbox(), timeout, |ib| {
            ib.evs.is_empty() && !ib.notified && !self.shared.stopping()
        }).unwrap_or_else(|p| p.into_inner());
        ib.notified = false;
        self.drain(ib)
    }

    pub fn take(&self) -> Vec<Ev> {
        self.drain(self.shared.inbox())
    }

    fn drain(&self, mut ib: std::sync::MutexGuard<'_, Inbox>) -> Vec<Ev> {
        ib.woken = false;
        ib.stall_logged = false;
        let evs = std::mem::take(&mut ib.evs);
        drop(ib);
        let now = Instant::now();
        let mut waits = evs.iter().filter_map(|ev| match ev {
            Ev::Frame(_, _, at) => Some(now.saturating_duration_since(*at).as_micros() as u64),
            _ => None,
        }).peekable();
        if waits.peek().is_some() {
            let mut s = self.shared.stats();
            for w in waits {
                s.wait_n += 1;
                s.wait_max_us = s.wait_max_us.max(w);
                if s.waits.len() < WAITS_MAX {
                    s.waits.push(w.min(u32::MAX as u64) as u32);
                }
            }
        }
        evs
    }

    pub fn is_serving(&self) -> bool {
        !self.shared.closed.load(Ordering::SeqCst)
    }

    /// Stop accepting while keeping existing connections alive.
    pub fn close(&self) {
        if self.shared.closed.swap(true, Ordering::SeqCst) {
            return;
        }
        let h = self.accept.lock().unwrap_or_else(|p| p.into_inner()).take();
        stop_accepting(self.addr, h);
    }

    fn abort_connections(&self) {
        let conns: Vec<Arc<WireCore>> = self
            .shared
            .conns
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .iter()
            .filter_map(|w| w.upgrade())
            .collect();
        for c in &conns {
            c.abort();
        }
    }

    pub fn shutdown(&self) {
        self.close();
        self.abort_connections();
        self.shared.stop.store(true, Ordering::SeqCst);
        {
            let _ib = self.shared.inbox();
            self.shared.ready.notify_all();
            self.shared.cv.notify_all();
        }
        let w = self.watch.lock().unwrap_or_else(|p| p.into_inner()).take();
        let ts: Vec<JoinHandle<()>> = std::mem::take(&mut *self.threads.lock().unwrap_or_else(|p| p.into_inner()));
        if let Some(w) = w {
            let _ = w.join();
        }
        for t in ts {
            let _ = t.join();
        }
        // (the wake pair's end here closes: the loop's end reads EOF)
        self.shared.waker.lock().unwrap_or_else(|p| p.into_inner()).take();
    }

    pub fn stats(&self, reset: bool) -> Snapshot {
        if reset {
            // Release the lock before selecting ranks or freeing the previous interval.
            let mut old = std::mem::take(&mut *self.shared.stats());
            old.snapshot()
        } else {
            self.shared.stats().snapshot()
        }
    }
}

/// Wakes the accept thread (its flag already set) with a connection to its own address and waits for it to end.
fn stop_accepting(addr: SocketAddr, accept: Option<JoinHandle<()>>) {
    let mut wake = addr;
    if wake.ip().is_unspecified() {
        wake.set_ip(if addr.is_ipv4() { [127, 0, 0, 1].into() } else { std::net::Ipv6Addr::LOCALHOST.into() });
    }
    // (the accept returns with this connection, sees its flag and ends; the listener closes with its thread)
    if TcpStream::connect_timeout(&wake, Duration::from_secs(2)).is_ok() {
        if let Some(h) = accept {
            let _ = h.join();
        }
    }
}

impl Drop for Host {
    fn drop(&mut self) {
        // A queued Connect owns a WireCore which points back to Shared. Break
        // that cycle even when a client connected just before the consumer left.
        self.shared.stop.store(true, Ordering::SeqCst);
        {
            let mut inbox = self.shared.inbox();
            inbox.abandoned = true;
            inbox.evs.clear();
            self.shared.cv.notify_all();
        }
        self.abort_connections();
        if !self.shared.closed.swap(true, Ordering::SeqCst) {
            let h = self.accept.get_mut().unwrap_or_else(|p| p.into_inner()).take();
            let addr = self.addr;
            std::thread::spawn(move || stop_accepting(addr, h));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TIMEOUT: Duration = Duration::from_secs(5);

    fn connected() -> (Host, TcpStream) {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let host = Host::start(listener, Options::default()).unwrap();
        assert!(host.watch.lock().unwrap().is_none());
        assert!(host.wait(Duration::ZERO).is_empty());
        let client = TcpStream::connect(("127.0.0.1", host.port())).unwrap();
        client.set_read_timeout(Some(TIMEOUT)).unwrap();
        client.set_write_timeout(Some(TIMEOUT)).unwrap();
        (host, client)
    }

    #[test]
    fn native_notifications_survive_early_completion_and_do_not_replace_events() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let host = Host::start(listener, Options::default()).unwrap();
        let weak = Arc::downgrade(&host.shared);
        let notify = host.notifier();
        notify();
        notify();
        assert!(!host.shared.inbox().woken);
        assert!(host.take().is_empty());
        let start = Instant::now();
        assert!(host.wait(TIMEOUT).is_empty());
        assert!(start.elapsed() < TIMEOUT);
        assert!(!host.shared.inbox().notified);
        notify();
        host.shared.push(Ev::Drained(3));
        assert!(host.shared.inbox().woken);
        assert!(matches!(host.wait(TIMEOUT).as_slice(), [Ev::Drained(3)]));
        assert!(!host.shared.inbox().notified);
        host.shutdown();
        drop(host);
        assert!(weak.upgrade().is_none());
        notify();
    }

    #[test]
    fn native_job_wakes_wait_without_network_traffic() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let host = Host::start(listener, Options::default()).unwrap();
        let notify = host.notifier();
        let worker = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(20));
            notify();
        });
        let start = Instant::now();
        assert!(host.wait(TIMEOUT).is_empty());
        assert!(start.elapsed() < TIMEOUT);
        worker.join().unwrap();
        host.shutdown();
    }

    #[test]
    fn standalone_round_trip_and_clean_eof() {
        let (host, mut client) = connected();
        let mut events = host.wait(TIMEOUT);
        let Some(Ev::Connect(wire)) = events.pop() else { panic!("missing connection") };
        host.close();
        assert!(!host.is_serving());
        let payload = br#"{"type":"hello","version":4}"#;
        client.write_all(&frame::frame(payload)).unwrap();
        let mut events = host.wait(TIMEOUT);
        let Some(Ev::Frame(id, data, _)) = events.pop() else { panic!("missing frame") };
        assert_eq!(wire.id, id);
        assert_eq!(data, payload);
        wire.consumed(data.len() + frame::HEADER);
        assert_eq!(wire.unread_bytes(), 0);
        wire.write(&frame::frame(b"{}"));
        assert_eq!(frame::read_frame(&mut client).unwrap().unwrap(), b"{}");
        client.shutdown(std::net::Shutdown::Write).unwrap();
        assert!(matches!(host.wait(TIMEOUT).as_slice(), [Ev::End(n, None)] if *n == id));
        host.shutdown();
        let stats = host.stats(true);
        assert_eq!((stats.connections, stats.frames_in, stats.frames_out, stats.wait_n), (1, 1, 1, 1));
        assert_eq!(host.stats(false), Snapshot::default());
        assert!(host.wait(TIMEOUT).is_empty());
    }

    #[test]
    fn shutdown_while_reader_paused_and_connect_still_queued() {
        let (host, mut client) = connected();
        let weak = Arc::downgrade(&host.shared);
        let payload = vec![0; wire::READ_HIGH + 1];
        client.write_all(&frame::frame(&payload)).unwrap();
        let until = Instant::now() + TIMEOUT;
        while host.stats(false).frames_in == 0 {
            assert!(Instant::now() < until, "reader never reached its pause");
            std::thread::yield_now();
        }
        let start = Instant::now();
        host.shutdown();
        assert!(start.elapsed() < TIMEOUT, "took {:?}", start.elapsed());
        assert!(matches!(host.shared.inbox().evs.first(), Some(Ev::Connect(_))));
        drop(host);
        assert!(weak.upgrade().is_none(), "queued connection retained the host");
    }

    /// The client keeps its end open and does nothing (a frozen game): this side must still end at once.
    #[test]
    fn a_silent_client_does_not_hold_up_the_end() {
        for (what, end) in [
            ("close", WireCore::close as fn(&WireCore)),
            ("abort", WireCore::abort),
            ("abort of a full writer", |w| {
                w.write_owned(vec![0; 64 << 20]);
                std::thread::sleep(Duration::from_millis(200));
                assert!(w.pending() > 0, "the client's buffers took everything");
                w.abort();
            }),
        ] {
            let (host, _client) = connected();
            let Some(Ev::Connect(wire)) = host.wait(TIMEOUT).pop() else { panic!("missing connection") };
            std::thread::sleep(Duration::from_millis(50)); // (the reader blocks in its read by now)
            let start = Instant::now();
            end(&wire);
            assert!(matches!(host.wait(TIMEOUT).as_slice(), [Ev::End(n, None)] if *n == wire.id), "{what}");
            host.shutdown();
            assert!(start.elapsed() < TIMEOUT, "{what} took {:?}", start.elapsed());
        }
    }

    /// close() lets a paused reader read on while the queue still goes out: that read must end with the host too.
    #[test]
    fn a_paused_reader_does_not_hold_up_the_end_after_close() {
        let (host, mut client) = connected();
        client.write_all(&frame::frame(&vec![0; wire::READ_HIGH + 1])).unwrap();
        let Some(Ev::Connect(wire)) = host.wait(TIMEOUT).into_iter().next() else { panic!("missing connection") };
        let until = Instant::now() + TIMEOUT;
        while wire.unread_bytes() == 0 {
            assert!(Instant::now() < until, "reader never reached its pause");
            std::thread::yield_now();
        }
        wire.write_owned(vec![0; 64 << 20]);
        wire.close();
        std::thread::sleep(Duration::from_millis(50)); // (the reader blocks in its next read by now)
        assert!(wire.pending() > 0, "the client's buffers took everything");
        let start = Instant::now();
        host.shutdown();
        assert!(start.elapsed() < TIMEOUT, "took {:?}", start.elapsed());
    }

    #[test]
    fn repeated_percentiles_match_sorted_samples_with_ties() {
        let mut s = Stats::default();
        assert_eq!(s.snapshot(), Snapshot::default());
        let mut original = Vec::new();
        for n in [1, 2, 3, 49, 50, 51, 99, 100, 101, 199, 200, 201, 9999, WAITS_MAX] {
            for i in original.len()..n {
                let v = if i % 10 == 9 { u32::MAX } else { (7919 * i % 173) as u32 };
                original.push(v);
                s.waits.push(v);
            }
            let mut sorted = original.clone();
            sorted.sort_unstable();
            let pick = |q: f64| sorted[(q * n as f64).ceil() as usize - 1] as f64 / 1000.0;
            for _ in 0..2 {
                let st = s.snapshot();
                assert_eq!((st.wait_p50_ms, st.wait_p99_ms), (pick(0.5), pick(0.99)));
            }
        }
    }
}
