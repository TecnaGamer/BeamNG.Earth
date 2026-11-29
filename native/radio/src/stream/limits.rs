//! Resource limits for a station attempt and for all live radio slots together.
use std::collections::{HashMap, VecDeque};
use std::io;
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant};

use super::playlist::{MAX_M3U8_BYTES, MAX_PLAYLIST_BYTES};
use crate::urlrule::StreamUrl;

pub const CONNECT: Duration = Duration::from_secs(5);
pub const TLS: Duration = Duration::from_secs(5);
pub const FIRST_BYTE: Duration = Duration::from_secs(8);
pub const STALL: Duration = Duration::from_secs(10);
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
    slots: usize,
    connects: VecDeque<Instant>,
    hosts: HashMap<String, Host>,
    bad_urls: HashMap<String, Instant>,
}
pub(super) static GLOBAL: LazyLock<Mutex<Limits>> = LazyLock::new(Default::default);

pub(super) struct Slot<'a>(&'a Mutex<Limits>);
impl<'a> Slot<'a> {
    pub(super) fn acquire(shared: &'a Mutex<Limits>) -> io::Result<Self> {
        let mut limits = shared
            .lock()
            .map_err(|_| io::Error::other("radio limits unavailable"))?;
        if limits.slots >= 3 {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "radio slots busy",
            ));
        }
        limits.slots += 1;
        Ok(Self(shared))
    }
    pub(super) fn limits(&self) -> std::sync::MutexGuard<'_, Limits> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }
}
impl Drop for Slot<'_> {
    fn drop(&mut self) {
        self.limits().slots -= 1;
    }
}

impl Limits {
    /// Atomically reserve a dial, or return the earliest normal host-spacing retry.
    pub(super) fn reserve(&mut self, host: &str, now: Instant) -> io::Result<Option<Instant>> {
        self.connects
            .retain(|t| now.saturating_duration_since(*t) < MINUTE);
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
        self.connects.push_back(now);
        Ok(None)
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
    pub(super) fn mark_bad(&mut self, url: &StreamUrl, now: Instant) {
        self.bad_urls.retain(|_, until| *until > now);
        // Bound decoder-failure memory independently of directory size.
        if self.bad_urls.len() >= 1200 {
            if let Some(oldest) = self
                .bad_urls
                .iter()
                .min_by_key(|(_, t)| **t)
                .map(|(k, _)| k.clone())
            {
                self.bad_urls.remove(&oldest);
            }
        }
        self.bad_urls.insert(url.to_string(), now + BAD_URL_TTL);
    }
}

/// Token bucket in byte-nanoseconds. One second of burst credit covers packet
/// boundaries. Idle time cannot build up a larger burst.
pub(super) struct Rate {
    credit: u64,
    updated: Instant,
}
impl Rate {
    const SCALE: u64 = 1_000_000_000;
    const FULL: u64 = BYTES_PER_SEC as u64 * Self::SCALE;
    pub(super) fn new(now: Instant) -> Self {
        Self {
            credit: Self::FULL,
            updated: now,
        }
    }
    fn refill(&mut self, now: Instant) {
        let elapsed = now
            .saturating_duration_since(self.updated)
            .as_nanos()
            .min(Self::SCALE as u128) as u64;
        self.credit = (self.credit + elapsed * BYTES_PER_SEC as u64).min(Self::FULL);
        self.updated = now;
    }
    pub(super) fn wait_for(&mut self, bytes: usize, now: Instant) -> Duration {
        self.refill(now);
        let needed = (bytes as u64 * Self::SCALE).saturating_sub(self.credit);
        Duration::from_nanos(needed.div_ceil(BYTES_PER_SEC as u64))
    }
    pub(super) fn charge(&mut self, bytes: usize, now: Instant) -> io::Result<()> {
        self.refill(now);
        self.credit = self
            .credit
            .checked_sub(bytes as u64 * Self::SCALE)
            .ok_or_else(|| invalid("stream exceeds 64 KiB/s"))?;
        Ok(())
    }
}
