//! tq334's session answer ledger (server/demledger.py): in an endpoint session with a start's token, one answer per
//! Mapterhorn tile for the whole start, whoever reads it first. The answer is a 32-byte digest of the raw body (the
//! caller's blake2b-256; zeros: no tile), held in the memory of the process that minted the token (earthd): set once,
//! never changed, never removed, gone with that process.
//!
//! Server (dem_ledger_start, once in earthd): a loopback listener (127.0.0.1, an ephemeral port) on Rust threads that
//! never take the GIL: one accept thread and one small-stack thread per connection, at most max_conn at once (past it a
//! connection is closed at once and counted). Two operations in fixed-size binary frames, the prototype's wire:
//!   request 74 bytes = body >cBII32s (op b"Q" / b"B", z, x, y, digest; Q: zeros) + MAC;
//!   reply   65 bytes = body >B32s (status, digest; UNBOUND / FULL: zeros) + MAC;
//!   MAC = HMAC-SHA256(secret, tag + token + b"\0" + parts), tag b"req" over the request body, b"rep" over the request
//!   body then the reply body.
//! A frame of the wrong size, MAC (compared in constant time, before any meaning), op, zoom or range closes its
//! connection and changes nothing; a connection that sends no frame within FIRST_S, or not the rest of one within
//! FRAME_S, or nothing for IDLE_S after an answer, is closed. A panic in a connection thread ends that connection only
//! (caught there); a poisoned map lock answers nothing (the connection is closed: the client faults).
//!
//! Client (dem_ledger_ask): the starter's own pid and token use the map directly (a forked child has another pid: the
//! socket); every other caller uses the process's one connection, taken in turn behind a timed busy flag, the whole
//! exchange outside the GIL with every connect / write / read timeout the time left of the caller's one deadline,
//! and one reconnect when a reused connection turns out dead. Every failure is a status (ERROR / TIMEOUT), never an
//! answer. The secret is never logged or put in a detail string.

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::io::{self, ErrorKind, Read, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpListener, TcpStream};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

/// The interface, by name (fast.py checks it with the VERSION counter: branches renumber the counter).
pub const DEM_LEDGER_ABI: i64 = 1;
pub const BOUND: u8 = 0;
pub const UNBOUND: u8 = 1;
pub const FULL: u8 = 2;
pub const ERROR: u8 = 3;
pub const TIMEOUT: u8 = 4;
const MAX_Z: u8 = 24; // (Mapterhorn's deepest is 17)
const REQ_BODY: usize = 42;
const REQ_SIZE: usize = REQ_BODY + 32;
const REP_BODY: usize = 33;
const REP_SIZE: usize = REP_BODY + 32;
const ZERO: [u8; 32] = [0; 32];
const CONN_STACK: usize = 128 << 10; // a connection thread's stack (it holds two frames and a SHA-256 state)
const ACCEPT_STACK: usize = 256 << 10;
const WAIT_MAX_S: f64 = 3600.0;
const DEFAULT_TIMEOUTS: Timeouts = Timeouts {
    first: Duration::from_secs(5),   // FIRST_S: a new connection's first frame
    frame: Duration::from_secs(5),   // FRAME_S: the rest of a frame once its first byte came
    idle: Duration::from_secs(600),  // IDLE_S: between frames once one was answered (the client then reconnects)
};
// service / round-trip time histogram bounds (microseconds); the last bucket is everything above
const HIST_US: [u64; 5] = [10, 100, 1_000, 10_000, 100_000];

type Key = (u8, u32, u32);
type Answer = (u8, [u8; 32], String);

#[derive(Clone, Copy)]
struct Timeouts {
    first: Duration,
    frame: Duration,
    idle: Duration,
}

#[derive(Default)]
struct Hist([AtomicU64; 6]);

impl Hist {
    fn add(&self, d: Duration) {
        let us = d.as_micros().min(u64::MAX as u128) as u64;
        let i = HIST_US.iter().position(|&b| us < b).unwrap_or(HIST_US.len());
        self.0[i].fetch_add(1, Ordering::Relaxed);
    }
    fn get(&self) -> Vec<u64> {
        self.0.iter().map(|a| a.load(Ordering::Relaxed)).collect()
    }
}

#[derive(Default)]
struct ServerStats {
    accepted: AtomicU64,
    refused: AtomicU64,   // connections closed at once at the connection cap
    requests: AtomicU64,  // frames answered (socket and direct)
    binds: AtomicU64,     // keys newly bound
    full: AtomicU64,
    bad_frames: AtomicU64, // wrong size / MAC / op / key: the connection closed
    panics: AtomicU64,
    poisoned: AtomicU64,
    accept_errors: AtomicU64,
    service: Hist,
}

#[derive(Default)]
struct ClientStats {
    requests: AtomicU64,
    errors: AtomicU64,
    timeouts: AtomicU64,
    reconnects: AtomicU64,
    connects: AtomicU64,
    roundtrip: Hist,
}

static CSTATS: ClientStats = ClientStats {
    requests: AtomicU64::new(0),
    errors: AtomicU64::new(0),
    timeouts: AtomicU64::new(0),
    reconnects: AtomicU64::new(0),
    connects: AtomicU64::new(0),
    roundtrip: Hist([AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
                     AtomicU64::new(0), AtomicU64::new(0)]),
};

struct Ledger {
    token: String,
    secret: [u8; 32],
    pid: u32,
    port: u16,
    cap: usize,
    max_conn: usize,
    t: Timeouts,
    map: Mutex<HashMap<Key, [u8; 32]>>,
    conns: AtomicUsize,
    closed: AtomicBool,
    accept_alive: AtomicBool,
    streams: Mutex<HashMap<u64, TcpStream>>, // the live connections (clones), so stop can end them
    next_id: AtomicU64,
    accept_done: Mutex<Option<mpsc::Receiver<()>>>,
    st: ServerStats,
}

#[derive(Debug, PartialEq)]
struct Req {
    op: u8,
    z: u8,
    x: u32,
    y: u32,
    digest: [u8; 32],
}

/// HMAC-SHA256 (RFC 2104) of the concatenated parts.
fn hmac_sha256(key: &[u8], parts: &[&[u8]]) -> [u8; 32] {
    let mut k = [0u8; 64];
    if key.len() > 64 {
        k[..32].copy_from_slice(&Sha256::digest(key));
    } else {
        k[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5cu8; 64];
    for i in 0..64 {
        ipad[i] ^= k[i];
        opad[i] ^= k[i];
    }
    let mut h = Sha256::new();
    h.update(ipad);
    for p in parts {
        h.update(p);
    }
    let inner = h.finalize();
    let mut h = Sha256::new();
    h.update(opad);
    h.update(inner);
    h.finalize().into()
}

fn mac(secret: &[u8], token: &str, tag: &[u8], parts: &[&[u8]]) -> [u8; 32] {
    let mut all: Vec<&[u8]> = Vec::with_capacity(3 + parts.len());
    all.extend_from_slice(&[tag, token.as_bytes(), b"\0"]);
    all.extend_from_slice(parts);
    hmac_sha256(secret, &all)
}

/// Equal bytes, in time that depends on the length only.
fn ct_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut d = 0u8;
    for (x, y) in a.iter().zip(b) {
        d |= x ^ y;
    }
    std::hint::black_box(d) == 0
}

fn key_ok(z: u8, x: u32, y: u32) -> bool {
    z <= MAX_Z && (x as u64) < (1u64 << z) && (y as u64) < (1u64 << z)
}

fn encode_req(secret: &[u8], token: &str, op: u8, key: Key, dg: &[u8; 32]) -> [u8; REQ_SIZE] {
    let mut f = [0u8; REQ_SIZE];
    f[0] = op;
    f[1] = key.0;
    f[2..6].copy_from_slice(&key.1.to_be_bytes());
    f[6..10].copy_from_slice(&key.2.to_be_bytes());
    f[10..42].copy_from_slice(dg);
    let m = mac(secret, token, b"req", &[&f[..REQ_BODY]]);
    f[REQ_BODY..].copy_from_slice(&m);
    f
}

/// The request in frame, or None (the connection is closed): the size, then the MAC, then the meaning.
fn parse_req(secret: &[u8], token: &str, frame: &[u8]) -> Option<Req> {
    if frame.len() != REQ_SIZE {
        return None;
    }
    let (body, m) = frame.split_at(REQ_BODY);
    if !ct_eq(m, &mac(secret, token, b"req", &[body])) {
        return None;
    }
    let r = Req {
        op: body[0],
        z: body[1],
        x: u32::from_be_bytes(body[2..6].try_into().ok()?),
        y: u32::from_be_bytes(body[6..10].try_into().ok()?),
        digest: body[10..42].try_into().ok()?,
    };
    let op_ok = (r.op == b'Q' && r.digest == ZERO) || r.op == b'B';
    (op_ok && key_ok(r.z, r.x, r.y)).then_some(r)
}

fn encode_rep(secret: &[u8], token: &str, body: &[u8], status: u8, dg: &[u8; 32]) -> [u8; REP_SIZE] {
    let mut f = [0u8; REP_SIZE];
    f[0] = status;
    f[1..33].copy_from_slice(dg);
    let m = mac(secret, token, b"rep", &[body, &f[..REP_BODY]]);
    f[REP_BODY..].copy_from_slice(&m);
    f
}

/// The (status, digest) of a reply to the request body, or None (wrong size, MAC or status).
fn parse_rep(secret: &[u8], token: &str, body: &[u8], frame: &[u8]) -> Option<(u8, [u8; 32])> {
    if frame.len() != REP_SIZE {
        return None;
    }
    let (rb, m) = frame.split_at(REP_BODY);
    if !ct_eq(m, &mac(secret, token, b"rep", &[body, rb])) {
        return None;
    }
    (rb[0] <= FULL).then(|| (rb[0], rb[1..33].try_into().unwrap_or(ZERO)))
}

impl Ledger {
    /// The answer to op on key, or None when the map's lock is poisoned (nothing is answered then).
    fn answer(&self, op: u8, key: Key, dg: &[u8; 32]) -> Option<(u8, [u8; 32])> {
        let t0 = Instant::now();
        let Ok(mut m) = self.map.lock() else {
            self.st.poisoned.fetch_add(1, Ordering::Relaxed);
            return None;
        };
        let out = if op == b'Q' {
            match m.get(&key) {
                Some(d) => (BOUND, *d),
                None => (UNBOUND, ZERO),
            }
        } else if let Some(d) = m.get(&key) {
            (BOUND, *d)
        } else if m.len() >= self.cap {
            self.st.full.fetch_add(1, Ordering::Relaxed);
            (FULL, ZERO)
        } else {
            m.insert(key, *dg);
            self.st.binds.fetch_add(1, Ordering::Relaxed);
            (BOUND, *dg)
        };
        drop(m);
        self.st.requests.fetch_add(1, Ordering::Relaxed);
        self.st.service.add(t0.elapsed());
        Some(out)
    }

    fn keys(&self) -> usize {
        self.map.lock().map(|m| m.len()).unwrap_or(0)
    }

    #[cfg(test)]
    fn conns(&self) -> usize {
        self.conns.load(Ordering::SeqCst)
    }

    #[cfg(test)]
    fn refused(&self) -> u64 {
        self.st.refused.load(Ordering::SeqCst)
    }

    #[cfg(test)]
    fn poison_for_test(&self) {
        let _ = std::thread::scope(|s| {
            s.spawn(|| {
                let _g = self.map.lock();
                panic!("poisoning the ledger's map for a test");
            })
            .join()
        });
    }

    /// The listener and every connection ended (the map is kept: the direct path still answers).
    fn close(&self) {
        if self.closed.swap(true, Ordering::SeqCst) {
            return;
        }
        // wake the accept thread (it checks closed after each accept) and wait for it to drop the listener
        let _ = TcpStream::connect_timeout(&SocketAddr::from((Ipv4Addr::LOCALHOST, self.port)),
                                           Duration::from_millis(500));
        let rx = self.accept_done.lock().ok().and_then(|mut g| g.take());
        if let Some(rx) = rx {
            let _ = rx.recv_timeout(Duration::from_secs(1));
        }
        if let Ok(mut s) = self.streams.lock() {
            for (_, c) in s.drain() {
                let _ = c.shutdown(Shutdown::Both);
            }
        }
    }

    fn accept_loop(self: Arc<Self>, listener: TcpListener, done: mpsc::Sender<()>) {
        for conn in listener.incoming() {
            if self.closed.load(Ordering::SeqCst) {
                break;
            }
            let s = match conn {
                Ok(s) => s,
                Err(_) => {
                    // (out of descriptors and the like: not a spin)
                    self.st.accept_errors.fetch_add(1, Ordering::Relaxed);
                    std::thread::sleep(Duration::from_millis(50));
                    continue;
                }
            };
            self.st.accepted.fetch_add(1, Ordering::Relaxed);
            if self.conns.fetch_add(1, Ordering::SeqCst) >= self.max_conn {
                self.conns.fetch_sub(1, Ordering::SeqCst);
                self.st.refused.fetch_add(1, Ordering::Relaxed);
                continue; // (dropped: closed)
            }
            let id = self.next_id.fetch_add(1, Ordering::Relaxed);
            if let (Ok(c), Ok(mut reg)) = (s.try_clone(), self.streams.lock()) {
                reg.insert(id, c);
            }
            let me = Arc::clone(&self);
            let spawned = std::thread::Builder::new()
                .name("dem-ledger-conn".into())
                .stack_size(CONN_STACK)
                .spawn(move || {
                    let _g = ConnGuard(&me, id);
                    if catch_unwind(AssertUnwindSafe(|| me.serve(s))).is_err() {
                        me.st.panics.fetch_add(1, Ordering::Relaxed);
                    }
                });
            if spawned.is_err() {
                // the closure (and its guard) never ran: undo by hand
                self.conns.fetch_sub(1, Ordering::SeqCst);
                if let Ok(mut reg) = self.streams.lock() {
                    reg.remove(&id);
                }
            }
        }
        self.accept_alive.store(false, Ordering::SeqCst);
        drop(listener);
        let _ = done.send(());
    }

    fn serve(&self, mut s: TcpStream) {
        let _ = s.set_nodelay(true);
        let _ = s.set_write_timeout(Some(self.t.frame));
        let mut idle = self.t.first;
        let mut buf = [0u8; REQ_SIZE];
        loop {
            match recv_frame(&mut s, &mut buf, idle, self.t.frame) {
                Ok(true) => {}
                _ => return,
            }
            let Some(r) = parse_req(&self.secret, &self.token, &buf) else {
                self.st.bad_frames.fetch_add(1, Ordering::Relaxed);
                return;
            };
            let Some((status, dg)) = self.answer(r.op, (r.z, r.x, r.y), &r.digest) else { return };
            let rep = encode_rep(&self.secret, &self.token, &buf[..REQ_BODY], status, &dg);
            if s.write_all(&rep).is_err() {
                return;
            }
            idle = self.t.idle;
        }
    }
}

/// Decrements the connection count and leaves the registry when its connection thread ends (a panic included).
struct ConnGuard<'a>(&'a Arc<Ledger>, u64);

impl Drop for ConnGuard<'_> {
    fn drop(&mut self) {
        if let Ok(mut reg) = self.0.streams.lock() {
            reg.remove(&self.1);
        }
        self.0.conns.fetch_sub(1, Ordering::SeqCst);
    }
}

/// buf filled from s: the first byte within idle, the rest within frame. Ok(false): a clean end before any byte.
fn recv_frame(s: &mut TcpStream, buf: &mut [u8], idle: Duration, frame: Duration) -> io::Result<bool> {
    s.set_read_timeout(Some(idle))?;
    let mut n = 0;
    while n < buf.len() {
        match s.read(&mut buf[n..]) {
            Ok(0) if n == 0 => return Ok(false),
            Ok(0) => return Err(ErrorKind::UnexpectedEof.into()),
            Ok(k) => {
                if n == 0 {
                    s.set_read_timeout(Some(frame))?;
                }
                n += k;
            }
            Err(e) if e.kind() == ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
    }
    Ok(true)
}

fn start_ledger(token: &str, secret: [u8; 32], cap: usize, max_conn: usize, t: Timeouts) -> io::Result<Arc<Ledger>> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
    let port = listener.local_addr()?.port();
    let (tx, rx) = mpsc::channel();
    let l = Arc::new(Ledger {
        token: token.to_owned(),
        secret,
        pid: std::process::id(),
        port,
        cap,
        max_conn,
        t,
        map: Mutex::new(HashMap::new()),
        conns: AtomicUsize::new(0),
        closed: AtomicBool::new(false),
        accept_alive: AtomicBool::new(true),
        streams: Mutex::new(HashMap::new()),
        next_id: AtomicU64::new(0),
        accept_done: Mutex::new(Some(rx)),
        st: ServerStats::default(),
    });
    let me = Arc::clone(&l);
    std::thread::Builder::new()
        .name("dem-ledger".into())
        .stack_size(ACCEPT_STACK)
        .spawn(move || me.accept_loop(listener, tx))?;
    Ok(l)
}

#[cfg(test)]
fn stop_ledger(l: &Ledger) {
    l.close();
}

// ---- the process's one ledger (the server's) and its one client connection ----

static LEDGER: Mutex<Option<Arc<Ledger>>> = Mutex::new(None);

struct Client {
    pid: u32,
    port: u16,
    secret: [u8; 32],
    stream: Option<TcpStream>,
}

/// The client slot: busy holds the pid of the caller using the connection (taken out of `client` meanwhile), so a
/// forked child, which inherits a busy flag no thread of its own holds, takes it as free.
struct ClientSlot {
    busy: Option<u32>,
    client: Option<Client>,
}

static SLOT: Mutex<ClientSlot> = Mutex::new(ClientSlot { busy: None, client: None });
static SLOT_FREE: Condvar = Condvar::new();

fn live_ledger() -> Option<Arc<Ledger>> {
    LEDGER.lock().ok().and_then(|g| g.clone())
}

fn start_static(token: &str, secret: [u8; 32], cap: usize, max_conn: usize, t: Timeouts) -> io::Result<u16> {
    stop_static(false);
    let l = start_ledger(token, secret, cap, max_conn, t)?;
    let port = l.port;
    match LEDGER.lock() {
        Ok(mut g) => *g = Some(l),
        Err(_) => {
            l.close();
            return Err(io::Error::other("the ledger's slot is poisoned"));
        }
    }
    Ok(port)
}

fn stop_static(keep_map: bool) {
    let l = live_ledger();
    if let Some(l) = &l {
        l.close();
    }
    if !keep_map {
        if let Ok(mut g) = LEDGER.lock() {
            *g = None;
        }
    }
    // the process's client connection is dropped too (tests start the next ledger on another port)
    let mut g = SLOT.lock().unwrap_or_else(|e| e.into_inner());
    if g.busy.is_none() {
        g.client = None;
    }
}

fn status_err(detail: impl Into<String>) -> Answer {
    CSTATS.errors.fetch_add(1, Ordering::Relaxed);
    (ERROR, ZERO, detail.into())
}

fn status_timeout(detail: impl Into<String>) -> Answer {
    CSTATS.timeouts.fetch_add(1, Ordering::Relaxed);
    (TIMEOUT, ZERO, detail.into())
}

fn is_timeout(e: &io::Error) -> bool {
    matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut)
}

/// The time left before deadline, never zero (None: none left).
fn left(deadline: Instant) -> Option<Duration> {
    let d = deadline.saturating_duration_since(Instant::now());
    (!d.is_zero()).then_some(d)
}

/// One request's answer over the client's connection: one reconnect when a reused connection turns out dead.
fn exchange(c: &mut Client, token: &str, req: &[u8; REQ_SIZE], deadline: Instant) -> Answer {
    for _ in 0..2 {
        let reused = c.stream.is_some();
        let Some(t) = left(deadline) else { return status_timeout("ledger: no time left") };
        if c.stream.is_none() {
            CSTATS.connects.fetch_add(1, Ordering::Relaxed);
            match TcpStream::connect_timeout(&SocketAddr::from((Ipv4Addr::LOCALHOST, c.port)), t) {
                Ok(s) => {
                    let _ = s.set_nodelay(true);
                    c.stream = Some(s);
                }
                Err(e) if is_timeout(&e) => return status_timeout("ledger: connect timed out"),
                Err(e) => return status_err(format!("ledger: connect: {:?}", e.kind())),
            }
        }
        let Some(s) = c.stream.as_mut() else { return status_err("ledger: no connection") };
        let got = (|| -> io::Result<[u8; REP_SIZE]> {
            s.set_write_timeout(Some(left(deadline).ok_or(ErrorKind::TimedOut)?))?;
            s.write_all(req)?;
            let mut rep = [0u8; REP_SIZE];
            let mut n = 0;
            while n < REP_SIZE {
                s.set_read_timeout(Some(left(deadline).ok_or(ErrorKind::TimedOut)?))?;
                match s.read(&mut rep[n..]) {
                    Ok(0) => return Err(ErrorKind::UnexpectedEof.into()),
                    Ok(k) => n += k,
                    Err(e) if e.kind() == ErrorKind::Interrupted => {}
                    Err(e) => return Err(e),
                }
            }
            Ok(rep)
        })();
        match got {
            Ok(rep) => {
                return match parse_rep(&c.secret, token, &req[..REQ_BODY], &rep) {
                    Some((st, dg)) => (st, dg, String::new()),
                    None => {
                        c.stream = None;
                        status_err("ledger: a reply with a wrong MAC or status")
                    }
                };
            }
            Err(e) => {
                c.stream = None;
                if is_timeout(&e) {
                    return status_timeout("ledger: timed out");
                }
                if reused {
                    // (an idle connection the server closed: once more, new)
                    CSTATS.reconnects.fetch_add(1, Ordering::Relaxed);
                    continue;
                }
                return status_err(format!("ledger: {:?}", e.kind()));
            }
        }
    }
    status_err("ledger: the connection was closed twice")
}

/// The socket path: the process's one connection, taken in turn by the deadline.
fn socket_ask(port: u16, secret: [u8; 32], token: &str, req: &[u8; REQ_SIZE], deadline: Instant) -> Answer {
    let me = std::process::id();
    let mut client = {
        let Ok(mut g) = SLOT.lock() else { return status_err("ledger: client slot poisoned") };
        while g.busy.is_some_and(|p| p == me) {
            let Some(t) = left(deadline) else { return status_timeout("ledger: client busy") };
            g = match SLOT_FREE.wait_timeout(g, t) {
                Ok((g, _)) => g,
                Err(_) => return status_err("ledger: client slot poisoned"),
            };
        }
        g.busy = Some(me);
        g.client.take()
    };
    struct Release;
    impl Drop for Release {
        fn drop(&mut self) {
            let mut g = SLOT.lock().unwrap_or_else(|e| e.into_inner());
            g.busy = None;
            drop(g);
            SLOT_FREE.notify_one();
        }
    }
    let _release = Release;
    // a connection of another process (inherited by fork), port or secret is never used: this one's, new
    if !client.as_ref().is_some_and(|c| c.pid == me && c.port == port && c.secret == secret) {
        client = Some(Client { pid: me, port, secret, stream: None });
    }
    let Some(mut c) = client else { return status_err("ledger: no client") };
    let t0 = Instant::now();
    let out = exchange(&mut c, token, req, deadline);
    CSTATS.roundtrip.add(t0.elapsed());
    if let Ok(mut g) = SLOT.lock() {
        g.client = Some(c);
    }
    out
}

/// Arguments checked, then the direct path or the socket. Every failure is a status.
#[allow(clippy::too_many_arguments)]
fn ask_inner(port: u16, secret: &[u8], token: &str, op: &[u8], z: u8, x: u32, y: u32, dg: &[u8], wait_s: f64,
             direct: bool) -> Answer {
    CSTATS.requests.fetch_add(1, Ordering::Relaxed);
    let op = match op {
        [b'Q'] => b'Q',
        [b'B'] => b'B',
        _ => return status_err("ledger: op is b\"Q\" or b\"B\""),
    };
    let Ok(dg) = <[u8; 32]>::try_from(dg) else { return status_err("ledger: a digest is 32 bytes") };
    if op == b'Q' && dg != ZERO {
        return status_err("ledger: Q carries no digest");
    }
    if !key_ok(z, x, y) {
        return status_err(format!("ledger: no key ({z}, {x}, {y})"));
    }
    if !(wait_s > 0.0) {
        return status_timeout("ledger: no time to wait");
    }
    let deadline = Instant::now() + Duration::from_secs_f64(wait_s.min(WAIT_MAX_S));
    if direct {
        if let Some(l) = live_ledger() {
            if l.pid == std::process::id() && l.token == token {
                return match l.answer(op, (z, x, y), &dg) {
                    Some((st, d)) => (st, d, String::new()),
                    None => status_err("ledger: the map's lock is poisoned"),
                };
            }
        }
    }
    let Ok(secret) = <[u8; 32]>::try_from(secret) else { return status_err("ledger: a secret is 32 bytes") };
    if port == 0 {
        return status_err("ledger: no port");
    }
    let req = encode_req(&secret, token, op, (z, x, y), &dg);
    socket_ask(port, secret, token, &req, deadline)
}

// ---- Python ----

/// Start this process's ledger for token (a running one is stopped first): the listener's port. secret: 32 random
/// bytes (Python's secrets.token_bytes(32)); cap: keys at most (past it B answers FULL); max_conn: connections at once.
#[pyfunction]
pub fn dem_ledger_start(token: &str, secret: &[u8], cap: usize, max_conn: usize) -> PyResult<u16> {
    let secret: [u8; 32] = secret.try_into()
        .map_err(|_| pyo3::exceptions::PyValueError::new_err("dem_ledger_start: the secret is 32 bytes"))?;
    if token.is_empty() || !token.is_ascii() {
        return Err(pyo3::exceptions::PyValueError::new_err("dem_ledger_start: an ASCII token"));
    }
    Ok(start_static(token, secret, cap, max_conn, DEFAULT_TIMEOUTS)?)
}

/// (status, digest, detail) of op (b"Q" or b"B") on (z, x, y) under token within wait_s seconds. status: 0 BOUND
/// (digest: the bound one), 1 UNBOUND, 2 FULL, 3 ERROR, 4 TIMEOUT (digest zeros; detail says why, never the secret).
/// direct: the map itself when this is the starter's process and token; else (and with direct=False) the socket.
#[pyfunction]
#[pyo3(signature = (port, secret, token, op, z, x, y, digest, wait_s, direct=true))]
#[allow(clippy::too_many_arguments)]
pub fn dem_ledger_ask<'py>(py: Python<'py>, port: u16, secret: &[u8], token: &str, op: &[u8], z: u8, x: u32, y: u32,
                           digest: &[u8], wait_s: f64, direct: bool) -> (u8, Bound<'py, PyBytes>, String) {
    let (secret, token, op, digest) = (secret.to_vec(), token.to_owned(), op.to_vec(), digest.to_vec());
    let (st, dg, detail) = py.detach(|| ask_inner(port, &secret, &token, &op, z, x, y, &digest, wait_s, direct));
    (st, PyBytes::new(py, &dg), detail)
}

/// The server's and this process's client counters (no secret, no token).
#[pyfunction]
pub fn dem_ledger_stats(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let d = PyDict::new(py);
    let l = live_ledger();
    d.set_item("running", l.is_some())?;
    if let Some(l) = &l {
        let s = &l.st;
        d.set_item("port", l.port)?;
        d.set_item("starter", l.pid == std::process::id())?;
        d.set_item("accept_alive", l.accept_alive.load(Ordering::SeqCst) && !l.closed.load(Ordering::SeqCst))?;
        d.set_item("keys", l.keys())?;
        d.set_item("cap", l.cap)?;
        d.set_item("conns", l.conns.load(Ordering::SeqCst))?;
        d.set_item("max_conn", l.max_conn)?;
        for (k, a) in [("accepted", &s.accepted), ("refused", &s.refused), ("requests", &s.requests),
                       ("binds", &s.binds), ("full", &s.full), ("bad_frames", &s.bad_frames),
                       ("panics", &s.panics), ("poisoned", &s.poisoned), ("accept_errors", &s.accept_errors)] {
            d.set_item(k, a.load(Ordering::Relaxed))?;
        }
        d.set_item("service_hist", s.service.get())?;
    }
    for (k, a) in [("client_requests", &CSTATS.requests), ("client_errors", &CSTATS.errors),
                   ("client_timeouts", &CSTATS.timeouts), ("client_reconnects", &CSTATS.reconnects),
                   ("client_connects", &CSTATS.connects)] {
        d.set_item(k, a.load(Ordering::Relaxed))?;
    }
    d.set_item("client_roundtrip_hist", CSTATS.roundtrip.get())?;
    d.set_item("hist_bounds_us", HIST_US.to_vec())?;
    Ok(d)
}

/// The listener and its connections closed (tests). keep_map: the map stays for the direct path (the accept side
/// stopped under a live map); else the ledger is gone.
#[pyfunction]
#[pyo3(signature = (keep_map=false))]
pub fn dem_ledger_stop(py: Python<'_>, keep_map: bool) {
    py.detach(|| stop_static(keep_map));
}

/// HMAC-SHA256(key, data) (the tests compare it with Python's hmac).
#[pyfunction]
pub fn dem_ledger_hmac<'py>(py: Python<'py>, key: &[u8], data: &[u8]) -> Bound<'py, PyBytes> {
    PyBytes::new(py, &hmac_sha256(key, &[data]))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DEM_LEDGER_ABI", DEM_LEDGER_ABI)?;
    m.add_function(wrap_pyfunction!(dem_ledger_start, m)?)?;
    m.add_function(wrap_pyfunction!(dem_ledger_ask, m)?)?;
    m.add_function(wrap_pyfunction!(dem_ledger_stats, m)?)?;
    m.add_function(wrap_pyfunction!(dem_ledger_stop, m)?)?;
    m.add_function(wrap_pyfunction!(dem_ledger_hmac, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::{Shutdown, TcpStream};
    use std::sync::Mutex;

    const TOKEN: &str = "s0123456789abcdef";
    const SECRET: [u8; 32] = {
        let mut s = [0u8; 32];
        let mut i = 0;
        while i < 32 {
            s[i] = i as u8;
            i += 1;
        }
        s
    };
    // ask_inner shares both the direct ledger and a single socket client across tests.
    // Keep a silent server or a reconnect on another port from consuming a test's deadline.
    static STATIC_LEDGER: Mutex<()> = Mutex::new(());

    fn hex(s: &str) -> Vec<u8> {
        (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
    }

    fn quick() -> Timeouts {
        Timeouts { first: Duration::from_millis(300), frame: Duration::from_millis(300), idle: Duration::from_secs(5) }
    }

    fn ledger(cap: usize, max_conn: usize) -> Arc<Ledger> {
        start_ledger(TOKEN, SECRET, cap, max_conn, quick()).expect("a loopback ledger")
    }

    fn connect(l: &Ledger) -> TcpStream {
        let s = TcpStream::connect(("127.0.0.1", l.port)).unwrap();
        s.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        s
    }

    /// One request on s; Some(reply) or None when the server closed the connection.
    fn roundtrip(s: &mut TcpStream, frame: &[u8]) -> Option<Vec<u8>> {
        let _ = s.write_all(frame);
        let mut buf = vec![0u8; REP_SIZE];
        let mut n = 0;
        while n < REP_SIZE {
            match s.read(&mut buf[n..]) {
                Ok(0) => return None,
                Ok(k) => n += k,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock || e.kind() == io::ErrorKind::TimedOut => {
                    panic!("the server neither answered nor closed")
                }
                Err(_) => return None,
            }
        }
        Some(buf)
    }

    /// The server closes s (EOF or reset) within 3 s.
    fn closed(s: &mut TcpStream) -> bool {
        let mut b = [0u8; 8];
        loop {
            match s.read(&mut b) {
                Ok(0) => return true,
                Ok(_) => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock || e.kind() == io::ErrorKind::TimedOut => return false,
                Err(_) => return true,
            }
        }
    }

    fn wait_until(mut f: impl FnMut() -> bool) -> bool {
        let end = Instant::now() + Duration::from_secs(3);
        while Instant::now() < end {
            if f() {
                return true;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        f()
    }

    #[test]
    fn rfc4231_hmac_sha256() {
        let cases: [(Vec<u8>, Vec<u8>, &str); 7] = [
            (vec![0x0b; 20], b"Hi There".to_vec(),
             "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
            (b"Jefe".to_vec(), b"what do ya want for nothing?".to_vec(),
             "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
            (vec![0xaa; 20], vec![0xdd; 50],
             "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"),
            (hex("0102030405060708090a0b0c0d0e0f10111213141516171819"), vec![0xcd; 50],
             "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b"),
            // case 5: the output truncated to 128 bits
            (vec![0x0c; 20], b"Test With Truncation".to_vec(), "a3b6167473100ee06e0c796c2955552b"),
            (vec![0xaa; 131], b"Test Using Larger Than Block-Size Key - Hash Key First".to_vec(),
             "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"),
            (vec![0xaa; 131],
             b"This is a test using a larger than block-size key and a larger than block-size data. The key needs to be hashed before being used by the HMAC algorithm.".to_vec(),
             "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2"),
        ];
        for (i, (key, data, want)) in cases.iter().enumerate() {
            let want = hex(want);
            let got = hmac_sha256(key, &[data]);
            assert_eq!(&got[..want.len()], &want[..], "RFC 4231 case {}", i + 1);
            // the parts are one message: split anywhere, the same MAC
            let (a, b) = data.split_at(data.len() / 3);
            assert_eq!(hmac_sha256(key, &[a, &[], b]), got, "case {} in parts", i + 1);
        }
    }

    #[test]
    fn constant_time_compare() {
        let a = [7u8; 32];
        let mut b = a;
        assert!(ct_eq(&a, &b));
        b[31] ^= 1;
        assert!(!ct_eq(&a, &b));
        b = a;
        b[0] ^= 0x80;
        assert!(!ct_eq(&a, &b));
        assert!(!ct_eq(&a, &a[..31]));
        assert!(!ct_eq(&[], &a));
        assert!(ct_eq(&[], &[]));
    }

    #[test]
    fn key_range() {
        assert!(key_ok(0, 0, 0));
        assert!(!key_ok(0, 1, 0));
        assert!(!key_ok(0, 0, 1));
        assert!(key_ok(15, 32767, 32767));
        assert!(!key_ok(15, 32768, 0));
        assert!(!key_ok(15, 0, 32768));
        assert!(key_ok(24, (1 << 24) - 1, (1 << 24) - 1));
        assert!(!key_ok(24, 1 << 24, 0));
        assert!(!key_ok(25, 0, 0));
        assert!(!key_ok(255, u32::MAX, u32::MAX));
    }

    #[test]
    fn frames_match_the_python_prototype() {
        // struct ">cBII32s" + HMAC-SHA256(secret, b"req" + token + b"\0" + body), from the prototype's own _mac
        let dg = [0xab; 32];
        let req = encode_req(&SECRET, TOKEN, b'B', (15, 9001, 12345), &dg);
        assert_eq!(req.len(), 74);
        assert_eq!(req.to_vec(), hex("420f0000232900003039abababababababababababababababababababababababababababababababab\
            5dc71629547f5d7b48a5359381cda5bed63cb2e717c9f327e70d2569d3220e8d"));
        let rep = encode_rep(&SECRET, TOKEN, &req[..REQ_BODY], BOUND, &dg);
        assert_eq!(rep.len(), 65);
        assert_eq!(rep.to_vec(), hex("00abababababababababababababababababababababababababababababababab\
            3967e6150e7459b978321e3ef0d473bfaad4f388f5c77c90aad508519e916c47"));
        assert_eq!(parse_req(&SECRET, TOKEN, &req),
                   Some(Req { op: b'B', z: 15, x: 9001, y: 12345, digest: dg }));
        assert_eq!(parse_rep(&SECRET, TOKEN, &req[..REQ_BODY], &rep), Some((BOUND, dg)));
    }

    #[test]
    fn frame_parse_refuses() {
        let dg = [0x11; 32];
        let q = encode_req(&SECRET, TOKEN, b'Q', (12, 1194, 1550), &ZERO);
        assert!(parse_req(&SECRET, TOKEN, &q).is_some());
        // wrong size either way
        assert!(parse_req(&SECRET, TOKEN, &q[..73]).is_none());
        let mut long = q.to_vec();
        long.push(0);
        assert!(parse_req(&SECRET, TOKEN, &long).is_none());
        // another secret, another token, any flipped bit
        assert!(parse_req(&[9; 32], TOKEN, &q).is_none());
        assert!(parse_req(&SECRET, "s0123456789abcdee", &q).is_none());
        for i in 0..REQ_SIZE {
            let mut f = q;
            f[i] ^= 0x04;
            assert!(parse_req(&SECRET, TOKEN, &f).is_none(), "bit flip at {i}");
        }
        // MACed but meaningless: an unknown op, Q with a digest, a key out of range
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'X', (12, 1, 1), &ZERO)).is_none());
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'Q', (12, 1, 1), &dg)).is_none());
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'B', (25, 0, 0), &dg)).is_none());
        assert!(parse_req(&SECRET, TOKEN, &encode_req(&SECRET, TOKEN, b'B', (12, 4096, 0), &dg)).is_none());
        // a reply: its MAC covers the request it answers, and only the three statuses are replies
        let rep = encode_rep(&SECRET, TOKEN, &q[..REQ_BODY], UNBOUND, &ZERO);
        assert_eq!(parse_rep(&SECRET, TOKEN, &q[..REQ_BODY], &rep), Some((UNBOUND, ZERO)));
        let other = encode_req(&SECRET, TOKEN, b'Q', (12, 1194, 1551), &ZERO);
        assert!(parse_rep(&SECRET, TOKEN, &other[..REQ_BODY], &rep).is_none());
        assert!(parse_rep(&SECRET, TOKEN, &q[..REQ_BODY], &rep[..64]).is_none());
        assert!(parse_rep(&[9; 32], TOKEN, &q[..REQ_BODY], &rep).is_none());
        for st in [ERROR, TIMEOUT, 255] {
            let bad = encode_rep(&SECRET, TOKEN, &q[..REQ_BODY], st, &ZERO);
            assert!(parse_rep(&SECRET, TOKEN, &q[..REQ_BODY], &bad).is_none(), "status {st}");
        }
    }

    #[test]
    fn first_writer_wins() {
        let l = ledger(16, 8);
        let k = (12, 1194, 1550);
        let (a, b) = ([1u8; 32], [2u8; 32]);
        assert_eq!(l.answer(b'Q', k, &ZERO), Some((UNBOUND, ZERO)));
        assert_eq!(l.answer(b'B', k, &a), Some((BOUND, a)));
        assert_eq!(l.answer(b'B', k, &b), Some((BOUND, a)));
        assert_eq!(l.answer(b'Q', k, &ZERO), Some((BOUND, a)));
        // ABSENT (zeros) is an answer like any other
        assert_eq!(l.answer(b'B', (12, 0, 0), &ZERO), Some((BOUND, ZERO)));
        assert_eq!(l.answer(b'B', (12, 0, 0), &b), Some((BOUND, ZERO)));
        assert_eq!(l.keys(), 2);
        // and over the socket, two connections racing on one key: one answer for both
        let k2 = (14, 100, 200);
        let mut s1 = connect(&l);
        let mut s2 = connect(&l);
        let r1 = roundtrip(&mut s1, &encode_req(&SECRET, TOKEN, b'B', k2, &a)).unwrap();
        let req2 = encode_req(&SECRET, TOKEN, b'B', k2, &b);
        let r2 = roundtrip(&mut s2, &req2).unwrap();
        assert_eq!(parse_rep(&SECRET, TOKEN, &req2[..REQ_BODY], &r2), Some((BOUND, a)));
        assert_eq!(&r1[1..33], &a);
        stop_ledger(&l);
    }

    #[test]
    fn cap_answers_full() {
        let l = ledger(2, 8);
        let d = [5u8; 32];
        assert_eq!(l.answer(b'B', (10, 1, 1), &d), Some((BOUND, d)));
        assert_eq!(l.answer(b'B', (10, 1, 2), &d), Some((BOUND, d)));
        assert_eq!(l.answer(b'B', (10, 1, 3), &d), Some((FULL, ZERO)));
        assert_eq!(l.answer(b'Q', (10, 1, 3), &ZERO), Some((UNBOUND, ZERO)));
        // a key bound already still answers at the cap
        assert_eq!(l.answer(b'B', (10, 1, 1), &[6; 32]), Some((BOUND, d)));
        let mut s = connect(&l);
        let req = encode_req(&SECRET, TOKEN, b'B', (10, 1, 4), &d);
        let r = roundtrip(&mut s, &req).unwrap();
        assert_eq!(parse_rep(&SECRET, TOKEN, &req[..REQ_BODY], &r), Some((FULL, ZERO)));
        assert_eq!(l.keys(), 2);
        stop_ledger(&l);
    }

    #[test]
    fn hostile_input_closes_and_changes_nothing() {
        let l = ledger(16, 32);
        let k = (12, 7, 9);
        let d = [3u8; 32];
        let good = encode_req(&SECRET, TOKEN, b'B', k, &d);
        let mut bad_mac = good;
        bad_mac[60] ^= 1;
        let mut wrong_secret = encode_req(&[1; 32], TOKEN, b'B', k, &d).to_vec();
        wrong_secret.truncate(REQ_SIZE);
        // a 43-byte body MACed as such: 75 bytes, the server reads 74 and their MAC is wrong
        let mut over = good[..REQ_BODY].to_vec();
        over.push(0);
        over.extend_from_slice(&hmac_sha256(&SECRET, &[b"req", TOKEN.as_bytes(), b"\0", &over]));
        let frames: Vec<Vec<u8>> = vec![
            bad_mac.to_vec(),
            wrong_secret,
            over,
            vec![0u8; REQ_SIZE],
            vec![0xff; 4096],
            encode_req(&SECRET, TOKEN, b'X', k, &d).to_vec(),
            encode_req(&SECRET, TOKEN, b'Q', k, &d).to_vec(),
            encode_req(&SECRET, TOKEN, b'B', (30, 0, 0), &d).to_vec(),
            encode_req(&SECRET, TOKEN, b'B', (12, 0, 5000), &d).to_vec(),
        ];
        for (i, f) in frames.iter().enumerate() {
            let mut s = connect(&l);
            assert!(roundtrip(&mut s, f).is_none(), "frame {i} got a reply");
            assert_eq!(l.keys(), 0, "frame {i} bound something");
        }
        // short: half a frame, then the client stops writing
        let mut s = connect(&l);
        s.write_all(&good[..50]).unwrap();
        s.shutdown(Shutdown::Write).unwrap();
        assert!(closed(&mut s), "a short frame left open");
        // short: half a frame, then silence past the frame timeout
        let mut s = connect(&l);
        s.write_all(&good[..50]).unwrap();
        assert!(closed(&mut s), "a stalled frame left open");
        assert_eq!(l.keys(), 0);
        assert_eq!(l.answer(b'Q', k, &ZERO), Some((UNBOUND, ZERO)));
        // a good frame after a bad one on the same connection is never read
        let mut s = connect(&l);
        let mut two = bad_mac.to_vec();
        two.extend_from_slice(&good);
        assert!(roundtrip(&mut s, &two).is_none());
        assert_eq!(l.keys(), 0);
        // the server still serves
        let mut s = connect(&l);
        let r = roundtrip(&mut s, &good).unwrap();
        assert_eq!(parse_rep(&SECRET, TOKEN, &good[..REQ_BODY], &r), Some((BOUND, d)));
        assert!(wait_until(|| l.conns() == 1), "connection threads left behind: {}", l.conns());
        stop_ledger(&l);
    }

    #[test]
    fn silent_client_times_out() {
        let l = ledger(16, 8);
        let t0 = Instant::now();
        let mut s = connect(&l);
        assert!(closed(&mut s), "a silent client kept its connection");
        let took = t0.elapsed();
        assert!(took >= Duration::from_millis(250) && took < Duration::from_secs(2), "{took:?}");
        assert!(wait_until(|| l.conns() == 0));
        stop_ledger(&l);
    }

    #[test]
    fn connection_cap() {
        let l = ledger(16, 2);
        let q = encode_req(&SECRET, TOKEN, b'Q', (3, 1, 1), &ZERO);
        let mut a = connect(&l);
        let mut b = connect(&l);
        assert!(roundtrip(&mut a, &q).is_some());
        assert!(roundtrip(&mut b, &q).is_some());
        let mut c = connect(&l);
        assert!(roundtrip(&mut c, &q).is_none(), "a third connection was served at cap 2");
        assert_eq!(l.refused(), 1);
        drop(a);
        assert!(wait_until(|| l.conns() == 1));
        let mut d = connect(&l);
        assert!(roundtrip(&mut d, &q).is_some(), "a freed slot was not reused");
        assert!(roundtrip(&mut b, &q).is_some());
        stop_ledger(&l);
    }

    #[test]
    fn poisoned_lock_closes() {
        let l = ledger(16, 8);
        l.poison_for_test();
        assert_eq!(l.answer(b'Q', (3, 1, 1), &ZERO), None);
        let mut s = connect(&l);
        assert!(roundtrip(&mut s, &encode_req(&SECRET, TOKEN, b'Q', (3, 1, 1), &ZERO)).is_none());
        stop_ledger(&l);
    }

    #[test]
    fn client_socket_path() {
        let _g = STATIC_LEDGER.lock().unwrap_or_else(|e| e.into_inner());
        let l = ledger(16, 8);
        let k = (12, 1194, 1550);
        let (a, b) = ([1u8; 32], [2u8; 32]);
        let ask = |op: &[u8], dg: &[u8]| ask_inner(l.port, &SECRET, TOKEN, op, k.0, k.1, k.2, dg, 2.0, false);
        assert_eq!(ask(b"Q", &ZERO).0, UNBOUND);
        let r = ask(b"B", &a);
        assert_eq!((r.0, r.1), (BOUND, a));
        let r = ask(b"B", &b);
        assert_eq!((r.0, r.1), (BOUND, a));
        assert_eq!((ask(b"Q", &ZERO).0, ask(b"Q", &ZERO).1), (BOUND, a));
        // a wrong secret or token: the server closes, the client faults (never an answer)
        let r = ask_inner(l.port, &[9; 32], TOKEN, b"Q", 12, 1194, 1550, &ZERO, 2.0, false);
        assert_eq!(r.0, ERROR, "{}", r.2);
        let r = ask_inner(l.port, &SECRET, "s0000000000000000", b"Q", 12, 1194, 1550, &ZERO, 2.0, false);
        assert_eq!(r.0, ERROR, "{}", r.2);
        // refused at the client: bad op, Q with a digest, a key out of range, a short digest, no time
        for (op, dg, z, x) in [(&b"X"[..], &ZERO[..], 12u8, 1u32), (b"Q", &a[..], 12, 1), (b"B", &a[..], 25, 1),
                               (b"B", &a[..], 12, 4096), (b"B", &a[..16], 12, 1), (b"QQ", &ZERO[..], 12, 1)] {
            assert_eq!(ask_inner(l.port, &SECRET, TOKEN, op, z, x, 1, dg, 2.0, false).0, ERROR);
        }
        assert_eq!(ask_inner(l.port, &SECRET, TOKEN, b"Q", 12, 1, 1, &ZERO, 0.0, false).0, TIMEOUT);
        assert_eq!(ask_inner(l.port, &SECRET, TOKEN, b"Q", 12, 1, 1, &ZERO, f64::NAN, false).0, TIMEOUT);
        // the server gone: the reused stream fails, the one reconnect is refused, the read faults
        stop_ledger(&l);
        assert_eq!(ask(b"Q", &ZERO).0, ERROR);
    }

    #[test]
    fn client_reconnects_once() {
        let _g = STATIC_LEDGER.lock().unwrap_or_else(|e| e.into_inner());
        let l = start_ledger(TOKEN, SECRET, 16, 8,
                             Timeouts { first: Duration::from_millis(300), frame: Duration::from_millis(300),
                                        idle: Duration::from_millis(200) }).unwrap();
        let ask = || ask_inner(l.port, &SECRET, TOKEN, b"Q", 5, 1, 1, &ZERO, 2.0, false);
        assert_eq!(ask().0, UNBOUND);
        std::thread::sleep(Duration::from_millis(500)); // past idle: the server closed the client's connection
        let r = ask();
        assert_eq!(r.0, UNBOUND, "{}", r.2);
        stop_ledger(&l);
    }

    #[test]
    fn client_times_out_on_a_silent_server() {
        let _g = STATIC_LEDGER.lock().unwrap_or_else(|e| e.into_inner());
        // a listener that accepts and never answers
        let silent = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = silent.local_addr().unwrap().port();
        let t0 = Instant::now();
        let r = ask_inner(port, &SECRET, TOKEN, b"Q", 5, 1, 1, &ZERO, 0.3, false);
        let took = t0.elapsed();
        assert_eq!(r.0, TIMEOUT, "{}", r.2);
        assert!(took >= Duration::from_millis(250) && took < Duration::from_secs(2), "{took:?}");
        drop(silent);
    }

    #[test]
    fn direct_path_and_stop() {
        let _g = STATIC_LEDGER.lock().unwrap_or_else(|e| e.into_inner());
        let port = start_static(TOKEN, SECRET, 4, 8, quick()).unwrap();
        let d = [8u8; 32];
        // the starter's process and token: the map itself, port and secret unused
        assert_eq!(ask_inner(0, &[0; 32], TOKEN, b"B", 9, 1, 1, &d, 1.0, true).0, BOUND);
        assert_eq!(ask_inner(0, &[0; 32], TOKEN, b"Q", 9, 1, 1, &ZERO, 1.0, true).1, d);
        // another token is never the starter's: the socket, where this port is wrong
        assert_eq!(ask_inner(0, &SECRET, "s1111111111111111", b"Q", 9, 1, 1, &ZERO, 0.5, true).0, ERROR);
        // the socket path sees the same map
        let r = ask_inner(port, &SECRET, TOKEN, b"Q", 9, 1, 1, &ZERO, 1.0, false);
        assert_eq!((r.0, r.1), (BOUND, d));
        // accept side stopped, map kept: socket clients fault, the direct caller still binds
        stop_static(true);
        assert_eq!(ask_inner(port, &SECRET, TOKEN, b"Q", 9, 1, 1, &ZERO, 0.5, false).0, ERROR);
        assert_eq!(ask_inner(0, &[0; 32], TOKEN, b"B", 9, 1, 2, &d, 1.0, true).0, BOUND);
        stop_static(false);
        assert_eq!(ask_inner(port, &SECRET, TOKEN, b"Q", 9, 1, 1, &ZERO, 0.5, true).0, ERROR);
    }
}
