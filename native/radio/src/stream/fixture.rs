//! Offline stations for tests and measurements (R1_PLAN 6: `BNE_RADIO_TEST=fixture`; weathersynth
//! `live-serve --radio-fixture DIR` and `radio-probe --fixture DIR`). A [`Transport`] that answers every request from
//! files read into memory once, at start, and a resolver that answers every name with one public address. No socket
//! is opened and the address is never dialled, but every URL still goes through `urlrule` and [`Attempt::get`]
//! exactly as a real station's would (redirect and playlist checks included).
//!
//! - A request's path names a file: `/<name>` (any query ignored), the name matching `[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}`
//!   and present in the set. Anything else is a 404. A file is never opened after the start, so no path from a line
//!   can reach the disk.
//! - Audio files (`.mp3 .aac .ogg .flac .bin .es`) are served as a live stream when `looped`: no length, repeated
//!   without end. With `Icy-MetaData: 1` (the stream client always asks) a `StreamTitle='<name>'` block follows
//!   every [`ICY_INTERVAL`] audio bytes. Other files (playlists, HLS segments), and audio when not looped, are served
//!   once with their length, keep-alive.
//! - For long simulated sessions (tests): a virtual clock that waits advance at once, and a live HLS playlist made
//!   from the clock (a sliding window of segments that all serve one file).
//!
//! Feature `fixture` only: never in a release build.
//!
//! [`Attempt::get`]: super::http::Attempt::get

use super::http::{Connection, Transport};
use crate::urlrule::{CheckedAddr, CheckedTarget, Resolver, UrlError};
use std::collections::BTreeMap;
use std::io;
use std::net::{IpAddr, Ipv4Addr};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub const MAX_FILES: usize = 256;
pub const MAX_FILE_BYTES: u64 = 16 * 1024 * 1024;
pub const ICY_INTERVAL: usize = 8192;
/// Every fixture name resolves to this public unicast address (outside every refused range). It is never dialled.
pub const FIXTURE_ADDR: IpAddr = IpAddr::V4(Ipv4Addr::new(192, 0, 31, 1));

fn valid_name(n: &str) -> bool {
    (1..=64).contains(&n.len())
        && !n.starts_with('.')
        && n.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
}

fn is_audio(name: &str) -> bool {
    let ext = name.rsplit_once('.').map_or("", |(_, e)| e);
    matches!(ext.to_ascii_lowercase().as_str(), "mp3" | "aac" | "ogg" | "flac" | "bin" | "es")
}

fn content_type(name: &str) -> &'static str {
    let ext = name.rsplit_once('.').map_or("", |(_, e)| e);
    match ext.to_ascii_lowercase().as_str() {
        "mp3" => "audio/mpeg",
        "aac" | "es" => "audio/aac",
        "ogg" => "audio/ogg",
        "flac" => "audio/flac",
        "pls" => "audio/x-scpls",
        "m3u" => "audio/x-mpegurl",
        "m3u8" => "application/vnd.apple.mpegurl",
        "ts" => "video/mp2t",
        _ => "application/octet-stream",
    }
}

struct Live {
    name: String,
    segment: Arc<[u8]>,
    target_s: u64,
    segment_ms: u64,
}

struct Files {
    files: BTreeMap<String, Arc<[u8]>>,
    looped: bool,
    /// a virtual clock: its start and how far waits have moved it
    clock: Option<(Instant, Mutex<Duration>)>,
    live: Option<Live>,
    requests: AtomicU64,
}

#[derive(Clone)]
pub struct FixtureTransport(Arc<Files>);

impl FixtureTransport {
    /// Read the regular files of `dir` (not recursive; names as above, at most MAX_FILE_BYTES each, the first
    /// MAX_FILES by name).
    pub fn load(dir: &Path, looped: bool) -> io::Result<Self> {
        let mut names = Vec::new();
        for entry in std::fs::read_dir(dir)? {
            let entry = entry?;
            let Some(name) = entry.file_name().to_str().map(str::to_owned) else { continue };
            let meta = entry.metadata()?;
            if valid_name(&name) && meta.is_file() && meta.len() <= MAX_FILE_BYTES {
                names.push(name);
            }
        }
        names.sort();
        names.truncate(MAX_FILES);
        let mut files = Vec::with_capacity(names.len());
        for name in names {
            let bytes = std::fs::read(dir.join(&name))?;
            files.push((name, bytes));
        }
        Ok(Self::from_files(files, looped))
    }

    pub fn from_files(files: impl IntoIterator<Item = (String, Vec<u8>)>, looped: bool) -> Self {
        let files = files
            .into_iter()
            .filter(|(n, b)| valid_name(n) && b.len() as u64 <= MAX_FILE_BYTES)
            .take(MAX_FILES)
            .map(|(n, b)| (n, Arc::from(b)))
            .collect();
        Self(Arc::new(Files { files, looped, clock: None, live: None, requests: AtomicU64::new(0) }))
    }

    /// A simulated session: a virtual clock (every wait returns at once and moves it), and `name` a live HLS media
    /// playlist (target duration `target_s`) of the clock's last ten segments of `segment_ms` each,
    /// `lseg<sequence>.aac`, each serving `segment`.
    pub fn simulated_live_hls(name: &str, segment: Vec<u8>, target_s: u64, segment_ms: u64) -> Self {
        Self(Arc::new(Files {
            files: BTreeMap::new(),
            looped: false,
            clock: Some((Instant::now(), Mutex::new(Duration::ZERO))),
            live: Some(Live {
                name: name.to_owned(),
                segment: Arc::from(segment),
                target_s: target_s.max(1),
                segment_ms: segment_ms.clamp(1, target_s.max(1) * 1000),
            }),
            requests: AtomicU64::new(0),
        }))
    }

    /// The virtual time passed (zero without a virtual clock).
    pub fn elapsed(&self) -> Duration {
        self.0.clock.as_ref().map_or(Duration::ZERO, |(_, d)| *d.lock().unwrap_or_else(|e| e.into_inner()))
    }

    /// The requests answered so far.
    pub fn requests(&self) -> u64 {
        self.0.requests.load(Ordering::Relaxed)
    }

    /// The file names, sorted.
    pub fn names(&self) -> Vec<String> {
        self.0.files.keys().cloned().collect()
    }
}

/// Answers every name with [`FIXTURE_ADDR`].
#[derive(Clone, Copy)]
pub struct FixtureResolver;

impl Resolver for FixtureResolver {
    fn local_addresses(&self, _: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
        Ok(())
    }

    fn resolve(&self, _: &str, _: Instant, report: &mut dyn FnMut(IpAddr)) -> Result<(), UrlError> {
        report(FIXTURE_ADDR);
        Ok(())
    }
}

impl Transport for FixtureTransport {
    type Connection = FixtureConnection;
    fn connect(&self, _: CheckedAddr, _: Instant) -> io::Result<FixtureConnection> {
        Ok(FixtureConnection { files: self.0.clone(), reply: None })
    }
    fn now(&self) -> Instant {
        match &self.0.clock {
            Some((start, d)) => *start + *d.lock().unwrap_or_else(|e| e.into_inner()),
            None => Instant::now(),
        }
    }
    fn wait_until(&self, until: Instant) {
        match &self.0.clock {
            Some((start, d)) => {
                let mut d = d.lock().unwrap_or_else(|e| e.into_inner());
                *d = (*d).max(until.saturating_duration_since(*start));
            }
            None => std::thread::sleep(until.saturating_duration_since(Instant::now())),
        }
    }
}

impl Files {
    fn now_ms(&self) -> u64 {
        self.clock.as_ref().map_or(0, |(_, d)| d.lock().unwrap_or_else(|e| e.into_inner()).as_millis() as u64)
    }

    /// The live playlist or one of its segments.
    fn live(&self, name: &str) -> Option<(Arc<[u8]>, &'static str)> {
        let live = self.live.as_ref()?;
        if name == live.name {
            let newest = self.now_ms() / live.segment_ms;
            let first = newest.saturating_sub(9);
            let mut m = format!(
                "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:{}\n#EXT-X-MEDIA-SEQUENCE:{first}\n",
                live.target_s
            );
            for k in first..=newest {
                m.push_str(&format!("#EXTINF:{:.3},\nlseg{k}.aac\n", live.segment_ms as f64 / 1000.0));
            }
            return Some((Arc::from(m.into_bytes()), "application/vnd.apple.mpegurl"));
        }
        let k: u64 = name.strip_prefix("lseg")?.strip_suffix(".aac")?.parse().ok()?;
        // (a segment that left the window is gone: a reader that fell behind misses it)
        let newest = self.now_ms() / live.segment_ms;
        (k <= newest && k + 9 >= newest).then(|| (live.segment.clone(), "audio/aac"))
    }
}

enum Part {
    Head(usize),
    Audio { left: usize },
    Meta(usize),
}

struct Reply {
    head: Vec<u8>,
    body: Arc<[u8]>,
    /// the next body byte (mod the length when looped)
    at: usize,
    looped: bool,
    meta: Option<Vec<u8>>,
    part: Part,
}

pub struct FixtureConnection {
    files: Arc<Files>,
    reply: Option<Reply>,
}

fn icy_block(name: &str) -> Vec<u8> {
    let text = format!("StreamTitle='{name}';");
    let blocks = text.len().div_ceil(16);
    let mut b = vec![blocks as u8];
    b.extend_from_slice(text.as_bytes());
    b.resize(1 + blocks * 16, 0);
    b
}

impl Connection for FixtureConnection {
    fn start_tls(&mut self, _: &CheckedTarget, _: Instant) -> io::Result<()> {
        Ok(())
    }

    fn write_request(&mut self, bytes: &[u8], _: Instant) -> io::Result<()> {
        let text = std::str::from_utf8(bytes).map_err(|_| io::Error::other("fixture: request not UTF-8"))?;
        let target = text
            .strip_prefix("GET ")
            .and_then(|r| r.split(' ').next())
            .ok_or_else(|| io::Error::other("fixture: not a GET"))?;
        let path = target.split('?').next().unwrap_or("");
        let name = path.strip_prefix('/').unwrap_or("");
        let icy_asked = text.contains("\r\nIcy-MetaData: 1\r\n");
        self.files.requests.fetch_add(1, Ordering::Relaxed);
        if let Some((body, ctype)) = valid_name(name).then(|| self.files.live(name)).flatten() {
            self.reply = Some(Reply {
                head: format!("HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\n\r\n", body.len())
                    .into_bytes(),
                body,
                at: 0,
                looped: false,
                meta: None,
                part: Part::Head(0),
            });
            return Ok(());
        }
        let found = valid_name(name).then(|| self.files.files.get(name)).flatten();
        self.reply = Some(match found {
            None => Reply {
                head: b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n".to_vec(),
                body: Arc::from(Vec::new()),
                at: 0,
                looped: false,
                meta: None,
                part: Part::Head(0),
            },
            Some(body) => {
                let live = self.files.looped && is_audio(name) && !body.is_empty();
                let icy = live && icy_asked;
                let mut head = format!("HTTP/1.1 200 OK\r\nContent-Type: {}\r\n", content_type(name));
                if live {
                    head.push_str("Connection: close\r\n");
                    if icy {
                        head.push_str(&format!("icy-metaint: {ICY_INTERVAL}\r\n"));
                    }
                } else {
                    head.push_str(&format!("Content-Length: {}\r\n", body.len()));
                }
                head.push_str("\r\n");
                Reply {
                    head: head.into_bytes(),
                    body: body.clone(),
                    at: 0,
                    looped: live,
                    meta: icy.then(|| icy_block(name)),
                    part: Part::Head(0),
                }
            }
        });
        Ok(())
    }

    fn read(&mut self, out: &mut [u8], _: Instant) -> io::Result<usize> {
        let Some(r) = self.reply.as_mut() else {
            return Ok(0);
        };
        if out.is_empty() {
            return Ok(0);
        }
        loop {
            match r.part {
                Part::Head(i) if i < r.head.len() => {
                    let n = out.len().min(r.head.len() - i);
                    out[..n].copy_from_slice(&r.head[i..i + n]);
                    r.part = Part::Head(i + n);
                    return Ok(n);
                }
                Part::Head(_) => r.part = Part::Audio { left: ICY_INTERVAL },
                Part::Audio { left } => {
                    if r.meta.is_some() && left == 0 {
                        r.part = Part::Meta(0);
                        continue;
                    }
                    let len = r.body.len();
                    if !r.looped && r.at >= len {
                        return Ok(0);
                    }
                    let pos = if r.looped { r.at % len } else { r.at };
                    let mut n = out.len().min(len - pos);
                    if r.meta.is_some() {
                        n = n.min(left);
                    }
                    out[..n].copy_from_slice(&r.body[pos..pos + n]);
                    r.at += n;
                    r.part = Part::Audio { left: left.saturating_sub(n) };
                    return Ok(n);
                }
                Part::Meta(i) => {
                    let meta = r.meta.as_deref().unwrap_or_default();
                    if i >= meta.len() {
                        r.part = Part::Audio { left: ICY_INTERVAL };
                        continue;
                    }
                    let n = out.len().min(meta.len() - i);
                    out[..n].copy_from_slice(&meta[i..i + n]);
                    r.part = Part::Meta(i + n);
                    return Ok(n);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_strict_and_unknown_paths_are_404() {
        for bad in ["", ".hidden", "a/b", "..", "a b", "x\\y", &"a".repeat(65)] {
            assert!(!valid_name(bad), "{bad:?}");
        }
        assert!(valid_name("tone.mp3") && valid_name("000.bin") && valid_name("seg-7_a.ts"));
        let fx = FixtureTransport::from_files([("tone.mp3".to_owned(), vec![1, 2, 3])], false);
        let mut c = FixtureConnection { files: fx.0.clone(), reply: None };
        for req in ["GET /../etc/passwd HTTP/1.1\r\n\r\n", "GET /etc/passwd HTTP/1.1\r\n\r\n", "GET /nope.mp3 HTTP/1.1\r\n\r\n"] {
            c.write_request(req.as_bytes(), Instant::now()).unwrap();
            let mut buf = [0u8; 256];
            let n = c.read(&mut buf, Instant::now()).unwrap();
            assert!(buf[..n].starts_with(b"HTTP/1.1 404"), "{req}");
        }
        c.write_request(b"GET /tone.mp3?x=1 HTTP/1.1\r\n\r\n", Instant::now()).unwrap();
        let mut all = Vec::new();
        let mut buf = [0u8; 7];
        loop {
            let n = c.read(&mut buf, Instant::now()).unwrap();
            if n == 0 {
                break;
            }
            all.extend_from_slice(&buf[..n]);
        }
        assert!(all.ends_with(b"Content-Length: 3\r\n\r\n\x01\x02\x03"));
    }

    #[test]
    fn a_looped_file_streams_with_icy_blocks() {
        let fx = FixtureTransport::from_files([("a.mp3".to_owned(), vec![7u8; 5000])], true);
        let mut c = FixtureConnection { files: fx.0.clone(), reply: None };
        c.write_request(b"GET /a.mp3 HTTP/1.1\r\nIcy-MetaData: 1\r\n\r\n", Instant::now()).unwrap();
        let mut got = Vec::new();
        let mut buf = [0u8; 1000];
        while got.len() < 40_000 {
            let n = c.read(&mut buf, Instant::now()).unwrap();
            assert!(n > 0, "a live stream does not end");
            got.extend_from_slice(&buf[..n]);
        }
        let head_end = got.windows(4).position(|w| w == b"\r\n\r\n").unwrap() + 4;
        assert!(std::str::from_utf8(&got[..head_end]).unwrap().contains("icy-metaint: 8192"));
        let body = &got[head_end..];
        let meta = icy_block("a.mp3");
        assert!(body[..ICY_INTERVAL].iter().all(|&b| b == 7));
        assert_eq!(&body[ICY_INTERVAL..ICY_INTERVAL + meta.len()], meta.as_slice());
        assert_eq!(crate::stream::icy::parse_title(&meta[1..]).unwrap().as_deref(), Some("a.mp3"));
    }
}
