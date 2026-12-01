//! Resource limits for a station attempt and for all live radio slots together.
use std::collections::{HashMap, VecDeque};
use std::io;
use std::net::{Shutdown, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex, Weak};
use std::time::{Duration, Instant};

use super::playlist::{MAX_M3U8_BYTES, MAX_PLAYLIST_BYTES};
use crate::urlrule::StreamUrl;

pub const CONNECT: Duration = Duration::from_secs(5);
pub const TLS: Duration = Duration::from_secs(5);
pub const FIRST_BYTE: Duration = Duration::from_secs(8);
pub const STALL: Duration = Duration::from_secs(10);
pub(super) const PLAYLIST_TIME: Duration = Duration::from_secs(30);
pub const HEAD_BYTES: usize = 16 * 1024;
pub const HEADER_COUNT: usize = 64;
pub const HEADER_LINE: usize = 4096;
pub const CHUNK_LINE: usize = 32;
pub const CHUNK_BYTES: usize = 1024 * 1024;
pub const SEGMENT_BYTES: usize = 4 * 1024 * 1024;
pub const BYTES_PER_SEC: usize = 64 * 1024;
const HOST_SPACING: Duration = Duration::from_secs(2);
const MAX_BACKOFF: Duration = Duration::from_secs(300);
const MINUTE: Duration = Duration::from_secs(60);
// The rolling connect cap admits 200 hosts in ten minutes. Leave room for
// failures from long-lived slots whose original host record has expired.
const MAX_HOSTS: usize = 256;
const BAD_URL_TTL: Duration = Duration::from_secs(3600);
/// Every wire request (each GET, redirect hops and idle-connection replays included) to one checked destination host,
/// over all slots and kept across reopens, in any rolling minute: the ceiling a caller asks for, never above this.
pub const MAX_REQUESTS_PER_MIN: usize = 600;
/// The ceiling outside HLS playback (station opens, playlists): per destination host.
pub const OPEN_REQUESTS_PER_MIN: usize = 60;

pub(super) fn invalid(msg: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg)
}
pub(super) fn timeout() -> io::Error {
    io::ErrorKind::TimedOut.into()
}
pub(super) fn before(now: Instant, deadline: Instant) -> io::Result<Duration> {
    if now >= deadline {
        Err(timeout())
    } else {
        Ok(deadline - now)
    }
}

pub(super) fn earlier(a: Option<Instant>, b: Option<Instant>) -> Option<Instant> {
    match (a, b) {
        (Some(a), Some(b)) => Some(a.min(b)),
        _ => a.or(b),
    }
}

#[derive(Clone, Copy, Debug)]
pub enum BodyKind {
    /// Incremental, potentially endless, compressed audio.
    Stream,
    Playlist,
    M3u8,
    /// Use the EXTINF and EXT-X-TARGETDURATION from the checked media playlist.
    Segment {
        duration: Duration,
        target_duration: Duration,
    },
}
impl BodyKind {
    pub(super) fn cap(self) -> Option<usize> {
        match self {
            Self::Stream => None,
            Self::Playlist => Some(MAX_PLAYLIST_BYTES),
            Self::M3u8 => Some(MAX_M3U8_BYTES),
            Self::Segment { duration, .. } => {
                let media_bytes =
                    duration.as_nanos().saturating_mul(BYTES_PER_SEC as u128) / 1_000_000_000;
                Some(media_bytes.min(SEGMENT_BYTES as u128) as usize)
            }
        }
    }
    pub(super) fn end(self, now: Instant) -> io::Result<Option<Instant>> {
        match self {
            Self::Playlist | Self::M3u8 => Ok(Some(now + PLAYLIST_TIME)),
            Self::Segment {
                target_duration, ..
            } => {
                if target_duration.is_zero() || target_duration > MINUTE {
                    return Err(invalid("invalid HLS target duration"));
                }
                Ok(Some(now + target_duration * 2))
            }
            _ => Ok(None),
        }
    }
}

/// Check decoded packet metadata before S4 sizes its PCM buffers.
pub fn check_decoder_format(sample_rate: u32, channels: usize) -> io::Result<()> {
    if !(8_000..=96_000).contains(&sample_rate) || !(1..=8).contains(&channels) {
        return Err(invalid("unsupported radio sample rate or channel count"));
    }
    Ok(())
}

pub(super) struct RequestBudget(pub(super) u32);
impl RequestBudget {
    pub(super) fn charge(&mut self) -> io::Result<()> {
        self.0 = self
            .0
            .checked_sub(1)
            .ok_or_else(|| invalid("station request budget exhausted"))?;
        Ok(())
    }
}

#[derive(Default)]
struct Host {
    next: Option<Instant>,
    backoff: Duration,
}
#[derive(Default)]
pub(super) struct Limits {
    /// Acquired permits, including stopped generations still unwinding.
    slots: usize,
    connects: VecDeque<(Instant, Arc<()>)>,
    hosts: HashMap<String, Host>,
    bad_urls: HashMap<String, Instant>,
    /// the start times of the wire requests in the last minute, per destination host (each at most
    /// MAX_REQUESTS_PER_MIN long, at most MAX_HOSTS hosts)
    requests: HashMap<String, VecDeque<Instant>>,
}
pub(super) static GLOBAL: LazyLock<Mutex<Limits>> = LazyLock::new(Default::default);

/// One tuning generation. Stop prevents further I/O and shuts down established sockets.
#[derive(Default)]
pub(super) struct Cancel {
    slot_id: Arc<()>,
    stopped: AtomicBool,
    sockets: Mutex<Vec<Weak<TcpStream>>>,
}
impl Cancel {
    pub(super) fn for_slot(slot_id: Arc<()>) -> Self {
        Self {
            slot_id,
            ..Self::default()
        }
    }

    pub(super) fn stopped(&self) -> bool {
        self.stopped.load(Ordering::Acquire)
    }
    pub(super) fn check(&self) -> io::Result<()> {
        if self.stopped() {
            Err(io::Error::new(
                io::ErrorKind::ConnectionAborted,
                "radio slot stopped",
            ))
        } else {
            Ok(())
        }
    }
    pub(super) fn watch(&self, socket: Option<TcpStream>) -> io::Result<Option<Arc<TcpStream>>> {
        let mut sockets = self.sockets.lock().unwrap_or_else(|e| e.into_inner());
        self.check()?;
        let socket = socket.map(Arc::new);
        if let Some(socket) = &socket {
            sockets.retain(|s| s.strong_count() != 0);
            sockets.push(Arc::downgrade(socket));
        }
        Ok(socket)
    }
    pub(super) fn stop(&self) {
        self.stopped.store(true, Ordering::Release);
        let mut sockets = self.sockets.lock().unwrap_or_else(|e| e.into_inner());
        for socket in sockets.drain(..).filter_map(|s| s.upgrade()) {
            let _ = socket.shutdown(Shutdown::Both);
        }
    }
}

pub(super) struct Slot<'a> {
    shared: &'a Mutex<Limits>,
    pub(super) cancel: Arc<Cancel>,
}
impl<'a> Slot<'a> {
    pub(super) fn acquire(shared: &'a Mutex<Limits>, cancel: Arc<Cancel>) -> io::Result<Self> {
        let mut limits = shared.lock().unwrap_or_else(|e| e.into_inner());
        cancel.check()?;
        if limits.slots >= 3 {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "radio slots busy",
            ));
        }
        limits.slots += 1;
        Ok(Self { shared, cancel })
    }
    pub(super) fn limits(&self) -> std::sync::MutexGuard<'_, Limits> {
        self.shared.lock().unwrap_or_else(|e| e.into_inner())
    }
}
impl Drop for Slot<'_> {
    fn drop(&mut self) {
        self.limits().slots -= 1;
    }
}

impl Limits {
    /// Atomically reserve a dial, or return the earliest normal host-spacing retry.
    pub(super) fn reserve(
        &mut self,
        host: &str,
        now: Instant,
        cancel: &Cancel,
        hls: bool,
    ) -> io::Result<Option<Instant>> {
        cancel.check()?;
        self.connects
            .retain(|(t, _)| now.saturating_duration_since(*t) < MINUTE);
        // Six of the twenty rolling-minute dials leave room for two other slots.
        if hls
            && self
                .connects
                .iter()
                .filter(|(_, s)| Arc::ptr_eq(s, &cancel.slot_id))
                .count()
                >= 6
        {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "HLS slot connect budget",
            ));
        }
        self.hosts
            .retain(|_, h| h.next.is_some_and(|t| t + MAX_BACKOFF > now));
        if self.connects.len() >= 20 {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "global connect budget",
            ));
        }
        if self.hosts.len() >= MAX_HOSTS && !self.hosts.contains_key(host) {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "host history full",
            ));
        }
        let h = self.hosts.entry(host.to_owned()).or_default();
        if let Some(next) = h.next.filter(|t| *t > now) {
            if !h.backoff.is_zero() {
                return Err(io::Error::new(io::ErrorKind::WouldBlock, "host in backoff"));
            }
            return Ok(Some(next));
        }
        h.next = Some(now + HOST_SPACING);
        self.connects.push_back((now, cancel.slot_id.clone()));
        Ok(None)
    }
    /// Charge one wire request to `host` under the rolling `ceiling` (clamped to 1..=MAX_REQUESTS_PER_MIN), or return
    /// when to try again (nothing charged).
    pub(super) fn charge_request(&mut self, host: &str, now: Instant, ceiling: usize) -> Option<Instant> {
        let ceiling = ceiling.clamp(1, MAX_REQUESTS_PER_MIN);
        let fresh = |t: &Instant| now.saturating_duration_since(*t) < MINUTE;
        if !self.requests.contains_key(host) && self.requests.len() >= MAX_HOSTS {
            self.requests.retain(|_, q| q.back().is_some_and(fresh));
            if self.requests.len() >= MAX_HOSTS {
                return Some(now + Duration::from_secs(1));
            }
        }
        let q = self.requests.entry(host.to_owned()).or_default();
        while q.front().is_some_and(|t| !fresh(t)) {
            q.pop_front();
        }
        if q.len() >= ceiling {
            // (the count drops under the ceiling when the entry `ceiling` from the newest leaves the minute)
            return Some(q[q.len() - ceiling] + MINUTE);
        }
        q.push_back(now);
        None
    }
    pub(super) fn failed(&mut self, host: &str, now: Instant) {
        // A long-running stream may outlive its original spacing record.
        if self.hosts.len() >= MAX_HOSTS && !self.hosts.contains_key(host) {
            return;
        }
        let h = self.hosts.entry(host.to_owned()).or_default();
        h.backoff = (h.backoff * 2).clamp(HOST_SPACING, MAX_BACKOFF);
        h.next = Some(now + h.backoff);
    }
    pub(super) fn success(&mut self, host: &str, now: Instant) {
        if let Some(h) = self.hosts.get_mut(host) {
            h.backoff = Duration::ZERO;
            h.next = h.next.map(|t| t.min(now + HOST_SPACING));
        }
    }
    pub(super) fn check_url(&mut self, url: &StreamUrl, now: Instant) -> io::Result<()> {
        self.bad_urls.retain(|_, until| *until > now);
        if self.bad_urls.contains_key(&url.to_string()) {
            return Err(invalid("recent decoder failure"));
        }
        Ok(())
    }
    pub(super) fn mark_bad(&mut self, requested: &StreamUrl, final_url: &StreamUrl, now: Instant) {
        let requested = requested.to_string();
        let final_url = final_url.to_string();
        self.bad_urls.retain(|_, until| *until > now);
        self.bad_urls.remove(&requested);
        self.bad_urls.remove(&final_url);
        let needed = 1 + usize::from(requested != final_url);
        while self.bad_urls.len() + needed > 1200 {
            let oldest = self
                .bad_urls
                .iter()
                .min_by_key(|(_, t)| **t)
                .map(|(k, _)| k.clone());
            let Some(oldest) = oldest else { break };
            self.bad_urls.remove(&oldest);
        }
        let until = now + BAD_URL_TTL;
        if requested != final_url {
            self.bad_urls.insert(final_url, until);
        }
        self.bad_urls.insert(requested, until);
    }
}

/// Token bucket in byte-nanoseconds. Eight seconds at the base rate covers fast-start bursts.
pub(super) struct Rate {
    credit: u64,
    updated: Instant,
    per_sec: u64,
}
impl Rate {
    const SCALE: u64 = 1_000_000_000;
    const FULL: u64 = 8 * BYTES_PER_SEC as u64 * Self::SCALE;
    pub(super) fn new(now: Instant) -> Self {
        Self {
            credit: Self::FULL,
            updated: now,
            per_sec: BYTES_PER_SEC as u64,
        }
    }
    pub(super) fn set_flac(&mut self, flac: bool, now: Instant) {
        self.refill(now);
        self.per_sec = (if flac {
            3 * BYTES_PER_SEC
        } else {
            BYTES_PER_SEC
        }) as u64;
    }
    fn refill(&mut self, now: Instant) {
        let elapsed = now
            .saturating_duration_since(self.updated)
            .as_nanos()
            .min(8 * Self::SCALE as u128) as u64;
        self.credit = (self.credit + elapsed * self.per_sec).min(Self::FULL);
        self.updated = now;
    }
    pub(super) fn wait_for(&mut self, bytes: usize, now: Instant) -> Duration {
        self.refill(now);
        let needed = (bytes as u64 * Self::SCALE).saturating_sub(self.credit);
        Duration::from_nanos(needed.div_ceil(self.per_sec))
    }
    pub(super) fn charge(&mut self, bytes: usize, now: Instant) -> io::Result<()> {
        self.refill(now);
        self.credit = self
            .credit
            .checked_sub(bytes as u64 * Self::SCALE)
            .ok_or_else(|| invalid("stream exceeds average byte rate"))?;
        Ok(())
    }
}

#[cfg(test)]
mod request_rate_tests {
    use super::*;

    #[test]
    fn the_rolling_request_budget_is_per_host_shared_and_bounded() {
        let mut l = Limits::default();
        let t0 = Instant::now();
        for k in 0..10 {
            assert_eq!(l.charge_request("a.example", t0 + Duration::from_millis(k), 10), None);
        }
        // the 11th waits until the first leaves the minute; another host is not affected
        assert_eq!(l.charge_request("a.example", t0 + Duration::from_secs(1), 10), Some(t0 + MINUTE));
        assert_eq!(l.charge_request("b.example", t0 + Duration::from_secs(1), 10), None);
        assert_eq!(l.charge_request("a.example", t0 + MINUTE, 10), None);
        // a caller asking more than the hard ceiling gets the hard ceiling
        for k in 0..MAX_REQUESTS_PER_MIN {
            assert_eq!(l.charge_request("c.example", t0 + Duration::from_micros(k as u64), 10_000), None);
        }
        assert!(l.charge_request("c.example", t0 + Duration::from_secs(2), 10_000).is_some());
        assert!(l.requests.values().all(|q| q.len() <= MAX_REQUESTS_PER_MIN));
    }
}
