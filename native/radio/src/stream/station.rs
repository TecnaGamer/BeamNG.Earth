//! One station open on its slot thread (R1_PLAN 3.1 steps 1-8; slice S6). The voice's URLs are tried in order. Each
//! request goes through [`Attempt::get`], which checks the URL and every redirect hop with `urlrule` before any
//! connect. Then:
//! - the first bytes are sniffed (ICY metadata removed first);
//! - pls / m3u playlists: every entry joined to the final URL and opened the same way (S2's depth and entry caps);
//! - HLS: master to media playlist, the live edge, segments in order (MPEG-TS demuxed to ADTS, packed audio's ID3
//!   tag dropped), reloads paced at half the target duration;
//! - audio: the decoder (S4) into the slot's PCM ring until the stream ends, fails or the slot is stopped.
//!
//! A URL that never reaches the decoder (refused, HTTP error, not audio, an unsupported codec) moves on to the next.
//! Once a decoder runs, its result is the slot's: the synth (radiolive) decides about retries. ICY titles are cleaned
//! by `icy` (text::clean, TITLE_CAP) before they are stored here. Failure reasons are fixed words, never station text.

use super::decode::Failure;
use super::http::{Attempt, BodyKind, Response, Transport};
use super::limits::{before, invalid, timeout, MAX_REQUESTS_PER_MIN};
use super::slot::SlotWorker;
use super::{hls, icy, playlist, sniff, ts};
use crate::urlrule::{Resolver, StreamUrl, UrlError};
use std::io::{self, Read};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// URLs tried per open (the voice line's cap).
pub const MAX_URLS: usize = 4;
/// Requests one open may make before audio plays: redirects, playlists and playlist entries, the HLS master and
/// media playlists (each nested open shares it).
pub const OPEN_REQUESTS: u32 = 48;
/// During HLS playback every reload or segment fetch may use this many wire requests (redirect hops, a replayed idle
/// connection). There is no lifetime cap: a healthy live stream plays for hours. What bounds the traffic is the
/// shared per-host rolling budget (limits.rs: every wire request to a checked destination host, all slots, kept across
/// reopens), its ceiling set from the stream's own cadence by [`hls_ceiling`], never above MAX_REQUESTS_PER_MIN.
pub const HLS_FETCH_REQUESTS: u32 = 8;
/// The shortest segment the cadence is reckoned with (shorter ones are counted as this).
const MIN_SEGMENT: Duration = Duration::from_millis(250);
/// Audio bytes read before the sniffer decides (more after a leading ID3 tag, up to the sniffer's 64 KiB).
pub const PREFIX_BYTES: usize = 8 * 1024;
/// The HLS variant floor (bit/s): the lowest variant at or above it, else the highest below.
pub const HLS_MIN_BPS: u64 = 64_000;
/// Consecutive failed HLS segment fetches skipped before the stream counts as failed.
const SEGMENT_SKIPS: u32 = 3;
/// Limit reloads and elapsed time while a read is waiting for segment audio.
const HLS_IDLE_RELOADS: u32 = 8;
const HLS_IDLE_TIME: Duration = Duration::from_secs(75);
const ICY_READ: usize = 8 * 1024;

/// What the synth reports about one open (the state line's slot entry).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Report {
    /// The URL (an index into the voice's list) that reached the decoder.
    pub url: Option<usize>,
    pub hls: bool,
    /// The ICY StreamTitle, cleaned; None when there is none or it was cleared.
    pub title: Option<String>,
    /// Why the last URL tried did not play.
    pub reason: Option<Reason>,
    /// HLS segments that left the live window before they were fetched (a reader falling behind)
    pub missed: u64,
}

/// Why a URL did not reach the decoder: a fixed vocabulary for logs and the state line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Reason {
    Refused(UrlError),
    Http(u16),
    Timeout,
    Connect,
    Tls,
    /// A connect, slot or host budget said wait (`WouldBlock`).
    Busy,
    Budget,
    /// Marked bad for an hour after a decoder failure.
    BadUrl,
    NotAudio,
    Unsupported,
    Playlist,
    Hls,
    Stopped,
    Protocol,
    Io,
}

impl Reason {
    pub fn word(self) -> String {
        match self {
            Self::Refused(e) => format!("refused {e:?}").to_lowercase(),
            Self::Http(n) => format!("http {n}"),
            Self::Timeout => "timeout".into(),
            Self::Connect => "connect".into(),
            Self::Tls => "tls".into(),
            Self::Busy => "busy".into(),
            Self::Budget => "budget".into(),
            Self::BadUrl => "bad url".into(),
            Self::NotAudio => "not audio".into(),
            Self::Unsupported => "unsupported".into(),
            Self::Playlist => "playlist".into(),
            Self::Hls => "hls".into(),
            Self::Stopped => "stopped".into(),
            Self::Protocol => "protocol".into(),
            Self::Io => "io".into(),
        }
    }

    fn failure(self) -> Failure {
        match self {
            Self::NotAudio | Self::Unsupported => Failure::Unsupported,
            Self::Stopped => Failure::Cancelled,
            _ => Failure::Connection,
        }
    }
}

fn tagged(kind: io::ErrorKind, reason: Reason) -> io::Error {
    io::Error::new(kind, Tagged(reason))
}

#[derive(Debug)]
struct Tagged(Reason);
impl std::fmt::Display for Tagged {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0.word())
    }
}
impl std::error::Error for Tagged {}

/// Map an open's error to a reason. Only our own error values and messages are read, never a peer's text.
pub fn classify(e: &io::Error) -> Reason {
    if let Some(inner) = e.get_ref() {
        if let Some(Tagged(r)) = inner.downcast_ref::<Tagged>() {
            return *r;
        }
        if let Some(u) = inner.downcast_ref::<UrlError>() {
            return Reason::Refused(*u);
        }
        if inner.downcast_ref::<rustls::Error>().is_some() {
            return Reason::Tls;
        }
        let msg = inner.to_string();
        if let Some(n) = msg.strip_prefix("station HTTP status ") {
            return Reason::Http(n.parse().unwrap_or(0));
        }
        match msg.as_str() {
            "radio slot stopped" => return Reason::Stopped,
            "station request budget exhausted" => return Reason::Budget,
            "recent decoder failure" => return Reason::BadUrl,
            _ => {}
        }
    }
    match e.kind() {
        io::ErrorKind::TimedOut => Reason::Timeout,
        io::ErrorKind::WouldBlock => Reason::Busy,
        io::ErrorKind::ConnectionAborted => Reason::Stopped,
        io::ErrorKind::ConnectionRefused
        | io::ErrorKind::ConnectionReset
        | io::ErrorKind::NotConnected
        | io::ErrorKind::BrokenPipe
        | io::ErrorKind::AddrNotAvailable
        | io::ErrorKind::UnexpectedEof => Reason::Connect,
        io::ErrorKind::InvalidData => Reason::Protocol,
        _ => Reason::Io,
    }
}

fn lock(report: &Mutex<Report>) -> MutexGuard<'_, Report> {
    report.lock().unwrap_or_else(|e| e.into_inner())
}

/// Open the first of `urls` that reaches the decoder and play it into `worker`'s ring. Returns the decoder's result,
/// or the last URL's failure when none did (the slot is then Failed with it).
pub fn play<T, R>(
    worker: SlotWorker,
    urls: &[StreamUrl],
    transport: T,
    resolver: R,
    report: &Mutex<Report>,
) -> Result<(), Failure>
where
    T: Transport + Send,
    T::Connection: Send,
    R: Resolver + Send + Sync,
{
    let mut attempt = match worker.http_attempt_with(transport, resolver, OPEN_REQUESTS) {
        Ok(a) => a,
        Err(e) => {
            let r = classify(&e);
            lock(report).reason = Some(r);
            worker.fail(r.failure());
            return Err(r.failure());
        }
    };
    attempt.start_discovery();
    let mut worker = Some(worker);
    let mut last = Reason::Connect;
    for (index, url) in urls.iter().take(MAX_URLS).enumerate() {
        match open(&mut attempt, url, 0, &mut worker, report, index) {
            Ok(result) => {
                if let Err(f) = result {
                    if f.bad_url_for().is_some() {
                        attempt.mark_decoder_failure(url);
                    }
                }
                return result;
            }
            Err(e) => {
                last = classify(&e);
                lock(report).reason = Some(last);
                if matches!(last, Reason::NotAudio | Reason::Unsupported) {
                    attempt.mark_decoder_failure(url);
                }
                if last == Reason::Stopped {
                    break;
                }
            }
        }
    }
    let failure = last.failure();
    if let Some(w) = worker.take() {
        w.fail(failure);
    }
    Err(failure)
}

type Played = io::Result<Result<(), Failure>>;

fn open<T, R>(
    attempt: &mut Attempt<'static, T, R>,
    url: &StreamUrl,
    depth: usize,
    worker: &mut Option<SlotWorker>,
    report: &Mutex<Report>,
    index: usize,
) -> Played
where
    T: Transport + Send,
    T::Connection: Send,
    R: Resolver + Send + Sync,
{
    use sniff::Format::*;
    let resp = attempt.get(url, BodyKind::Stream)?;
    let icy = match resp.icy_metaint {
        Some(n) => Some(icy::Icy::new(n).map_err(|_| invalid("invalid ICY interval"))?),
        None => None,
    };
    let has_icy = icy.is_some();
    let mut body = Body {
        resp,
        icy,
        raw: Vec::new(),
        pending: Vec::new(),
        pos: 0,
        report,
    };
    let prefix = body.prefix()?;
    let format = sniff::sniff(&prefix);
    match format {
        Mp3 | Id3Only | AacLc | HeAac | OggVorbis | OggFlac | Flac => {
            body.resp.start_audio()?;
            {
                let mut r = lock(report);
                r.url = Some(index);
                r.hls = false;
                r.reason = None;
            }
            let w = worker.take().ok_or_else(|| invalid("slot already used"))?;
            Ok(w.run(Prefixed { prefix, pos: 0, inner: body }))
        }
        Pls | M3u | Hls if has_icy => Err(tagged(io::ErrorKind::InvalidData, Reason::NotAudio)),
        Pls | M3u => {
            let format = if format == Pls { playlist::Format::Pls } else { playlist::Format::M3u };
            let base = body.resp.url().clone();
            let text = body.resp.into_playlist(format, prefix)?;
            let entries = match playlist::parse(&text, format, depth) {
                Ok(e) => e,
                Err(playlist::Error::RequiresHlsParser) => {
                    return hls_open(attempt, base, &text, depth, worker, report, index)
                }
                Err(_) => return Err(tagged(io::ErrorKind::InvalidData, Reason::Playlist)),
            };
            let mut last = tagged(io::ErrorKind::InvalidData, Reason::Playlist);
            for entry in entries {
                let next = match base.join(&entry) {
                    Ok(u) => u,
                    Err(e) => {
                        last = io::Error::other(e);
                        continue;
                    }
                };
                match open(attempt, &next, depth + 1, worker, report, index) {
                    Ok(played) => return Ok(played),
                    Err(e) if classify(&e) == Reason::Stopped => return Err(e),
                    Err(e) => last = e,
                }
            }
            Err(last)
        }
        Hls => {
            let base = body.resp.url().clone();
            let text = body.resp.into_playlist(playlist::Format::M3u8, prefix)?;
            hls_open(attempt, base, &text, depth, worker, report, index)
        }
        Latm | OggOpus | MpegTs => Err(tagged(io::ErrorKind::InvalidData, Reason::Unsupported)),
        Html | Unknown => Err(tagged(io::ErrorKind::InvalidData, Reason::NotAudio)),
    }
}

fn hls_error(_: hls::Error) -> io::Error {
    tagged(io::ErrorKind::InvalidData, Reason::Hls)
}

fn hls_open<T, R>(
    attempt: &mut Attempt<'static, T, R>,
    base: StreamUrl,
    text: &[u8],
    depth: usize,
    worker: &mut Option<SlotWorker>,
    report: &Mutex<Report>,
    index: usize,
) -> Played
where
    T: Transport + Send,
    T::Connection: Send,
    R: Resolver + Send + Sync,
{
    let (media_url, media, depth) = match hls::parse(text, depth).map_err(hls_error)? {
        hls::Playlist::Media(m) => (base, m, depth),
        hls::Playlist::Master(master) => {
            let uri = master.choose(HLS_MIN_BPS).ok_or_else(|| hls_error(hls::Error::MissingHeader))?;
            let url = base.join(uri).map_err(io::Error::other)?;
            let resp = attempt.get(&url, BodyKind::M3u8)?;
            let final_url = resp.url().clone();
            let body = resp.into_bytes()?;
            match hls::parse(&body, depth + 1).map_err(hls_error)? {
                hls::Playlist::Media(m) => (final_url, m, depth + 1),
                hls::Playlist::Master(_) => return Err(hls_error(hls::Error::MissingHeader)),
            }
        }
    };
    attempt.finish_discovery()?;
    {
        let mut r = lock(report);
        r.url = Some(index);
        r.hls = true;
        r.reason = None;
    }
    let w = worker.take().ok_or_else(|| invalid("slot already used"))?;
    attempt.set_request_ceiling(hls_ceiling(&media));
    Ok(w.run(HlsReader::new(
        attempt,
        media_url,
        media,
        depth,
        report,
    )))
}

/// The response body with ICY metadata taken out (titles go to the report).
struct Body<'r, 'a, T: Transport, R> {
    resp: Response<'a, 'static, T, R>,
    icy: Option<icy::Icy>,
    raw: Vec<u8>,
    pending: Vec<u8>,
    pos: usize,
    report: &'r Mutex<Report>,
}

impl<T: Transport, R: Resolver> Body<'_, '_, T, R> {
    /// The first audio bytes for the sniffer: PREFIX_BYTES, or past a leading ID3 tag, or to the end of the body.
    fn prefix(&mut self) -> io::Result<Vec<u8>> {
        let mut prefix = Vec::with_capacity(PREFIX_BYTES);
        let mut want = PREFIX_BYTES;
        let mut block = [0u8; 4096];
        while prefix.len() < want {
            let n = self.read(&mut block[..(want - prefix.len()).min(4096)])?;
            if n == 0 {
                break;
            }
            prefix.extend_from_slice(&block[..n]);
            if prefix.len() >= 10 && want == PREFIX_BYTES {
                want = id3_end(&prefix).map_or(PREFIX_BYTES, |end| (end + PREFIX_BYTES).min(sniff::SNIFF_BYTES));
            }
        }
        Ok(prefix)
    }
}

impl<T: Transport, R: Resolver> Read for Body<'_, '_, T, R> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        loop {
            if self.pos < self.pending.len() {
                let n = out.len().min(self.pending.len() - self.pos);
                out[..n].copy_from_slice(&self.pending[self.pos..self.pos + n]);
                self.pos += n;
                return Ok(n);
            }
            let Some(icy) = self.icy.as_mut() else {
                return self.resp.read(out);
            };
            if self.raw.is_empty() {
                self.raw.resize(ICY_READ, 0);
                self.pending.reserve(ICY_READ);
            }
            let n = self.resp.read(&mut self.raw)?;
            if n == 0 {
                // (a body cut inside a metadata block ends the stream like any other EOF)
                return Ok(0);
            }
            self.pending.clear();
            self.pos = 0;
            for event in icy.events(&self.raw[..n]) {
                match event {
                    icy::Event::Audio(a) => self.pending.extend_from_slice(a),
                    icy::Event::Title(t) => lock(self.report).title = (!t.is_empty()).then_some(t),
                }
            }
        }
    }
}

/// The sniffed prefix, then the rest of the body.
struct Prefixed<B> {
    prefix: Vec<u8>,
    pos: usize,
    inner: B,
}

impl<B: Read> Read for Prefixed<B> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if self.pos < self.prefix.len() {
            let n = out.len().min(self.prefix.len() - self.pos);
            out[..n].copy_from_slice(&self.prefix[self.pos..self.pos + n]);
            self.pos += n;
            return Ok(n);
        }
        self.inner.read(out)
    }
}

/// The end of a complete leading ID3v2 tag (its footer included), if the bytes start with one.
fn id3_end(bytes: &[u8]) -> Option<usize> {
    if !bytes.starts_with(b"ID3") {
        return None;
    }
    let size = bytes.get(6..10).filter(|s| s.iter().all(|b| *b < 128))?;
    let n = size.iter().fold(0usize, |n, &b| (n << 7) | usize::from(b));
    let footer = if bytes.get(3) == Some(&4) && bytes.get(5).is_some_and(|b| b & 16 != 0) { 10 } else { 0 };
    Some(10 + n + footer)
}

/// One HLS segment's audio for the decoder: TS demuxed to ADTS; packed ADTS or MP3 without its ID3 timestamp tag.
pub fn segment_audio(mut bytes: Vec<u8>) -> io::Result<Vec<u8>> {
    match sniff::sniff(&bytes) {
        sniff::Format::MpegTs => ts::demux_adts(&bytes).map_err(|_| tagged(io::ErrorKind::InvalidData, Reason::Hls)),
        sniff::Format::AacLc | sniff::Format::HeAac | sniff::Format::Mp3 => {
            if let Some(end) = id3_end(&bytes) {
                bytes.drain(..end.min(bytes.len()));
            }
            Ok(bytes)
        }
        _ => Err(tagged(io::ErrorKind::InvalidData, Reason::Unsupported)),
    }
}

/// The media playlist played as one byte stream: segments in order from the live edge, reloads when they run out.
/// A decoder reset at a discontinuity is not done in R1: ADTS and MPEG audio resynchronise on their own.
struct HlsReader<'a, 'g, 'r, T: Transport, R> {
    attempt: &'a mut Attempt<'g, T, R>,
    reload_url: StreamUrl,
    media_url: StreamUrl,
    media: hls::Media,
    depth: usize,
    last: Option<hls::Segment>,
    segment: Vec<u8>,
    pos: usize,
    skipped: u32,
    idle_until: Option<Instant>,
    idle_reloads: u32,
    report: &'r Mutex<Report>,
}

impl<'a, 'g, 'r, T: Transport, R> HlsReader<'a, 'g, 'r, T, R> {
    fn new(
        attempt: &'a mut Attempt<'g, T, R>,
        media_url: StreamUrl,
        media: hls::Media,
        depth: usize,
        report: &'r Mutex<Report>,
    ) -> Self {
        Self {
            attempt,
            reload_url: media_url.clone(),
            media_url,
            media,
            depth,
            last: None,
            segment: Vec::new(),
            pos: 0,
            skipped: 0,
            idle_until: None,
            idle_reloads: 0,
            report,
        }
    }
}

/// The per-host rolling ceiling for a live media playlist: its segments a minute (the shortest segment, at least
/// MIN_SEGMENT) plus its reloads a minute (reload_wait), twice that for redirect hops and a second slot on the same
/// host, plus 30, at most MAX_REQUESTS_PER_MIN. A 1 s target with 0.5 s segments: 2 x (120 + 120) + 30 = 510; 6 s
/// segments: 2 x (10 + 20) + 30 = 90.
pub fn hls_ceiling(media: &hls::Media) -> usize {
    let seg = media
        .segments
        .iter()
        .map(|s| s.duration)
        .min()
        .unwrap_or(media.target_duration)
        .max(MIN_SEGMENT);
    let per_min = |d: Duration| 60.0 / d.as_secs_f64();
    let need = per_min(seg) + per_min(reload_wait(media.target_duration));
    ((2.0 * need) as usize + 30).min(MAX_REQUESTS_PER_MIN)
}

fn reload_wait(target: Duration) -> Duration {
    (target / 2).clamp(Duration::from_millis(500), Duration::from_secs(10))
}

impl<T: Transport, R: Resolver> Read for HlsReader<'_, '_, '_, T, R> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if out.is_empty() {
            return Ok(0);
        }
        loop {
            if self.pos < self.segment.len() {
                let n = out.len().min(self.segment.len() - self.pos);
                out[..n].copy_from_slice(&self.segment[self.pos..self.pos + n]);
                self.pos += n;
                self.idle_until = None;
                self.idle_reloads = 0;
                return Ok(n);
            }
            let end = if self.media.end_list {
                None
            } else {
                let now = self.attempt.now();
                let end = *self.idle_until.get_or_insert(now + HLS_IDLE_TIME);
                before(now, end)?;
                Some(end)
            };
            let next = match self.media.next(self.last.as_ref()) {
                hls::Next::Play { segment, missed, .. } => Some((
                    missed,
                    segment.uri.clone(),
                    segment.duration,
                    hls::Segment {
                        uri: String::new(),
                        duration: segment.duration,
                        sequence: segment.sequence,
                        discontinuity_sequence: segment.discontinuity_sequence,
                        discontinuity: segment.discontinuity,
                        gap: segment.gap,
                    },
                )),
                hls::Next::Reload => None,
                hls::Next::End => return Ok(0),
            };
            match next {
                Some((missed, uri, duration, mark)) => {
                    self.last = Some(mark);
                    if missed > 0 {
                        let mut report = lock(self.report);
                        report.missed = report.missed.saturating_add(missed);
                    }
                    self.attempt.budget_fetch(HLS_FETCH_REQUESTS);
                    let fetched = self.media_url.join(&uri).map_err(io::Error::other).and_then(|url| {
                        let kind = BodyKind::Segment {
                            duration,
                            target_duration: self.media.target_duration,
                        };
                        self.attempt.get_before(&url, kind, end)?.into_bytes()
                    });
                    let audio = fetched.and_then(segment_audio).and_then(|audio| {
                        if audio.is_empty() {
                            Err(invalid("empty HLS segment"))
                        } else {
                            Ok(audio)
                        }
                    });
                    match audio {
                        Ok(audio) => {
                            self.segment = audio;
                            self.pos = 0;
                            self.skipped = 0;
                        }
                        Err(e) if classify(&e) == Reason::Stopped => return Err(e),
                        Err(e) => {
                            self.skipped += 1;
                            if self.skipped > SEGMENT_SKIPS {
                                return Err(e);
                            }
                        }
                    }
                }
                None => {
                    if self.idle_reloads >= HLS_IDLE_RELOADS {
                        return Err(timeout());
                    }
                    self.attempt.pause(reload_wait(self.media.target_duration), end)?;
                    self.attempt.budget_fetch(HLS_FETCH_REQUESTS);
                    let response = self.attempt.get_before(&self.reload_url, BodyKind::M3u8, end)?;
                    let final_url = response.url().clone();
                    let body = response.into_bytes()?;
                    self.idle_reloads += 1;
                    match hls::parse(&body, self.depth).map_err(hls_error)? {
                        hls::Playlist::Media(m) => {
                            self.attempt.set_request_ceiling(hls_ceiling(&m));
                            self.media_url = final_url;
                            self.media = m;
                        }
                        hls::Playlist::Master(_) => return Err(hls_error(hls::Error::MissingHeader)),
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::stream::fixture::{FixtureResolver, FixtureTransport};
    use crate::stream::http::tests::{ok, redirect, Script};
    use crate::stream::slot::{Slot, State};

    fn url(s: &str) -> StreamUrl {
        StreamUrl::parse(s).unwrap()
    }

    // (the global slot permits (3) and host spacing are process-wide: these opens run one at a time)
    static SERIAL: Mutex<()> = Mutex::new(());

    /// Play `urls` from the files on a slot thread while this thread drains the ring (faster than real time), until
    /// the open ends or `stop` says so (then the slot is stopped, as a retune would).
    fn run_until(
        files: Vec<(&str, Vec<u8>)>,
        urls: &[&str],
        looped: bool,
        stop: fn(&Report, usize) -> bool,
    ) -> (Result<(), Failure>, Report, State, usize) {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let fx = FixtureTransport::from_files(files.into_iter().map(|(n, b)| (n.to_owned(), b)), looped);
        let mut slot = Slot::default();
        let worker = slot.connect();
        let tap = slot.tap().unwrap();
        let report = std::sync::Arc::new(Mutex::new(Report::default()));
        let urls: Vec<StreamUrl> = urls.iter().map(|u| url(u)).collect();
        let r2 = report.clone();
        let h = std::thread::spawn(move || play(worker, &urls, fx, FixtureResolver, &r2));
        let t0 = std::time::Instant::now();
        let mut block = vec![[0.0f32; 2]; 4096];
        let mut frames = 0;
        let mut last = State::Idle;
        while !h.is_finished() && t0.elapsed() < Duration::from_secs(20) {
            if let Some(n) = tap.try_pull(&mut block) {
                frames += n;
            }
            if let Some(s) = tap.try_status() {
                last = s.state;
            }
            if stop(&lock(&report), frames) {
                slot.stop();
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        assert!(h.is_finished(), "the open did not end");
        let r = h.join().unwrap();
        // (drain what is left of a clean end)
        while let Some(n) = tap.try_pull(&mut block) {
            if n == 0 {
                break;
            }
            frames += n;
        }
        if let Some(s) = tap.try_status() {
            last = s.state;
        }
        let rep = lock(&report).clone();
        (r, rep, last, frames)
    }

    fn run(files: Vec<(&str, Vec<u8>)>, urls: &[&str]) -> (Result<(), Failure>, Report, State, usize) {
        run_until(files, urls, false, |_, _| false)
    }

    const MP3: &[u8] = include_bytes!("../../tests/fixtures/tone.mp3");
    const AAC: &[u8] = include_bytes!("../../tests/fixtures/tone.aac");

    #[test]
    fn https_m3u_and_pls_entries_cannot_downgrade() {
        for (host, name, text) in [
            ("m3u.fixture.example", "list.m3u", "#EXTM3U\nhttp://cdn.example/tone.mp3\n"),
            ("pls.fixture.example", "list.pls", "[playlist]\nFile1=http://cdn.example/tone.mp3\n"),
        ] {
            let (result, report, _, _) = run(
                vec![(name, text.as_bytes().to_vec()), ("tone.mp3", [MP3, MP3, MP3].concat())],
                &[&format!("https://{host}/{name}")],
            );
            assert_eq!(result, Err(Failure::Connection));
            assert_eq!(report.reason, Some(Reason::Refused(UrlError::Downgrade)));
        }
    }

    #[test]
    fn https_hls_variant_cannot_downgrade() {
        let master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=64000,CODECS=\"mp4a.40.2\"\nhttp://cdn.example/live.m3u8\n";
        let (result, report, _, _) = run(
            vec![("master.m3u8", master.to_vec())],
            &["https://variant.fixture.example/master.m3u8"],
        );
        assert_eq!(result, Err(Failure::Connection));
        assert_eq!(report.reason, Some(Reason::Refused(UrlError::Downgrade)));
    }

    fn manifest(sequence: u64, target: u64, segment: &str) -> String {
        format!("#EXTM3U\n#EXT-X-TARGETDURATION:{target}\n#EXT-X-MEDIA-SEQUENCE:{sequence}\n#EXTINF:2,\n{segment}\n")
    }

    fn media(text: &str) -> hls::Media {
        let hls::Playlist::Media(media) = hls::parse(text.as_bytes(), 0).unwrap() else {
            panic!("expected a media playlist");
        };
        media
    }

    #[test]
    fn https_hls_segment_cannot_downgrade() {
        let s = Script::new([ok(AAC)]);
        let limits = Mutex::default();
        let mut attempt = s.attempt(&limits, 10);
        let report = Mutex::default();
        let mut reader = HlsReader::new(
            &mut attempt,
            url("https://radio.example/a/live.m3u8"),
            media(&(manifest(0, 2, "http://cdn.example/seg.aac") + "#EXT-X-ENDLIST\n")),
            0,
            &report,
        );
        assert_eq!(reader.read(&mut [0; 1]).unwrap(), 0);
        assert!(s.requests().is_empty());
    }

    #[test]
    fn unchanged_live_hls_stalls_after_reload_or_time_budget() {
        for (target, reloads, elapsed) in [
            (2, HLS_IDLE_RELOADS, Duration::from_secs(u64::from(HLS_IDLE_RELOADS))),
            (60, 7, HLS_IDLE_TIME),
        ] {
            let text = manifest(1, target, "one.aac");
            let s = Script::new(
                [ok(AAC)].into_iter().chain((0..reloads).map(|_| ok(text.as_bytes()))),
            );
            let limits = Mutex::default();
            let mut attempt = s.attempt(&limits, 10);
            let report = Mutex::default();
            let mut reader = HlsReader::new(
                &mut attempt, url("https://radio.example/live.m3u8"), media(&text), 0, &report,
            );
            let mut audio = vec![0; AAC.len()];
            reader.read_exact(&mut audio).unwrap();
            assert_eq!(audio, AAC);
            let start = s.now();
            let error = reader.read(&mut [0; 1]).unwrap_err();
            assert_eq!(error.kind(), io::ErrorKind::TimedOut);
            assert_eq!(s.now() - start, elapsed);
            assert_eq!(s.requests().len(), reloads as usize + 1);
        }
    }

    #[test]
    fn hls_segments_use_each_reloads_final_url() {
        let s = Script::new([
            ok(AAC),
            redirect("https://cdn.example/b/live.m3u8"),
            ok(manifest(1, 2, "next.aac").as_bytes()),
            ok(AAC),
            redirect("https://other.example/c/live.m3u8"),
            ok((manifest(2, 2, "next.aac") + "#EXT-X-ENDLIST\n").as_bytes()),
            ok(AAC),
        ]);
        let limits = Mutex::default();
        let mut attempt = s.attempt(&limits, 10);
        let report = Mutex::default();
        let mut reader = HlsReader::new(
            &mut attempt, url("https://radio.example/a/live.m3u8"),
            media(&manifest(0, 2, "first.aac")), 0, &report,
        );
        let mut audio = Vec::new();
        reader.read_to_end(&mut audio).unwrap();
        assert_eq!(audio, [AAC, AAC, AAC].concat());
        let requests = s.requests();
        assert!(requests[1].starts_with("GET /a/live.m3u8 HTTP/1.1\r\nHost: radio.example\r\n"));
        assert!(requests[3].starts_with("GET /b/next.aac HTTP/1.1\r\nHost: cdn.example\r\n"));
        assert!(requests[4].starts_with("GET /a/live.m3u8 HTTP/1.1\r\nHost: radio.example\r\n"));
        assert!(requests[6].starts_with("GET /c/next.aac HTTP/1.1\r\nHost: other.example\r\n"));
    }

    #[test]
    fn missed_hls_segments_saturate_across_sequence_resets() {
        let s = Script::new([ok(AAC)].into_iter().chain(
            [u64::MAX, 0, u64::MAX].into_iter().flat_map(|seq| {
                [ok(manifest(seq, 2, "seg.aac").as_bytes()), ok(AAC)]
            }),
        ));
        let limits = Mutex::default();
        let mut attempt = s.attempt(&limits, 10);
        let report = Mutex::default();
        let mut reader = HlsReader::new(
            &mut attempt, url("https://radio.example/live.m3u8"),
            media(&manifest(0, 2, "seg.aac")), 0, &report,
        );
        let mut audio = vec![0; AAC.len()];
        for expected in [0, u64::MAX - 1, u64::MAX - 1, u64::MAX] {
            reader.read_exact(&mut audio).unwrap();
            assert_eq!(audio, AAC);
            assert_eq!(lock(&report).missed, expected);
        }
    }

    #[test]
    fn a_playlist_entry_that_is_refused_is_skipped_for_the_next() {
        let pls = b"[playlist]\nFile1=http://127.0.0.1/x.mp3\nFile2=file:///etc/passwd\nFile3=tone.mp3\n".to_vec();
        let (r, rep, st, frames) = run(
            vec![("tone.mp3", [MP3, MP3, MP3].concat()), ("list.pls", pls)],
            &["http://s1.fixture.example/list.pls"],
        );
        assert_eq!(r, Ok(()));
        assert_eq!(rep.url, Some(0));
        assert!(!rep.hls);
        assert_eq!(st, State::Failed(Failure::EndOfStream), "played to the end");
        // (drained faster than real time, a rebuffer at the end can drop the last ring of under 1.5 s: S4's rule)
        assert!(frames > 44_100 * 3, "{frames} frames of 4.8 s");
    }

    #[test]
    fn urls_fall_through_to_the_first_that_plays_and_reasons_are_fixed_words() {
        // (alternates on other hosts: a host that just failed is in backoff, as a real one would be)
        let (r, rep, _, _) = run(
            vec![("tone.aac", [AAC, AAC, AAC].concat()), ("page.html", b"<html><body>hi</body></html>".to_vec())],
            &[
                "http://s2a.fixture.example/missing.mp3",
                "http://s2b.fixture.example/page.html",
                "http://s2c.fixture.example/tone.aac",
            ],
        );
        assert_eq!(r, Ok(()));
        assert_eq!(rep.url, Some(2));
        let (r, rep, st, _) = run(vec![], &["http://s3.fixture.example/missing.mp3"]);
        assert_eq!(r, Err(Failure::Connection));
        assert_eq!(rep.reason, Some(Reason::Http(404)));
        assert_eq!(rep.reason.unwrap().word(), "http 404");
        assert_eq!(st, State::Failed(Failure::Connection));
        let (r, rep, _, _) = run(vec![("page.html", b"<!doctype html><p>x".to_vec())], &["http://s4.fixture.example/page.html"]);
        assert_eq!((r, rep.reason), (Err(Failure::Unsupported), Some(Reason::NotAudio)));
    }

    #[test]
    fn icy_titles_are_cleaned_and_removed_from_the_audio() {
        // the fixture inserts StreamTitle='<file name>' blocks every 8192 bytes when asked for ICY (http.rs always asks)
        // (looped: an endless live stream; the stop once a title arrived ends it as a retune would)
        let (r, rep, _, frames) =
            run_until(vec![("tone.mp3", MP3.to_vec())], &["http://s5.fixture.example/tone.mp3"], true, |r, frames| {
                r.title.is_some() && frames > 44_100
            });
        assert_eq!(r, Err(Failure::Cancelled));
        assert_eq!(rep.title.as_deref(), Some("tone.mp3"));
        assert!(frames > 44_100, "the metadata blocks never reached the decoder: it played");
    }

    #[test]
    fn hls_media_playlist_plays_ts_and_packed_segments() {
        let media = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:7\n#EXTINF:1.6,\nseg7.aac\n#EXTINF:1.6,\nseg8.aac\n#EXTINF:1.6,\nseg9.aac\n#EXT-X-ENDLIST\n".to_vec();
        let mut tagged_seg = b"ID3\x04\x00\x00\x00\x00\x00\x0a".to_vec();
        tagged_seg.extend_from_slice(&[0u8; 10]);
        tagged_seg.extend_from_slice(AAC);
        let (r, rep, _, frames) = run(
            vec![
                ("live.m3u8", media),
                ("seg7.aac", AAC.to_vec()),
                ("seg8.aac", tagged_seg),
                ("seg9.aac", AAC.to_vec()),
            ],
            &["http://s6.fixture.example/live.m3u8"],
        );
        assert_eq!(r, Ok(()));
        assert!(rep.hls && rep.url == Some(0));
        assert!(frames > 44_100 * 3, "three 1.6 s segments (less a final rebuffer): {frames}");
    }

    #[test]
    fn encrypted_hls_is_refused() {
        let media = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-KEY:METHOD=AES-128,URI=\"k\"\n#EXTINF:1.6,\nseg.aac\n".to_vec();
        let (r, rep, _, _) = run(vec![("enc.m3u8", media)], &["http://s7.fixture.example/enc.m3u8"]);
        assert_eq!((r, rep.reason), (Err(Failure::Connection), Some(Reason::Hls)));
    }

    /// Play a simulated live HLS station on its virtual clock for `span`, draining the ring as fast as it fills.
    /// Returns the frames, the report, the requests answered and the busiest virtual minute's requests.
    fn simulate_live(host: &str, frames_per_segment: usize, target_s: u64, segment_ms: u64, span: Duration) -> (usize, Report, u64, u64) {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let mut cut = 0;
        for _ in 0..frames_per_segment {
            cut += crate::stream::sniff::adts(&AAC[cut..]).unwrap().len;
        }
        let fx = FixtureTransport::simulated_live_hls("live.m3u8", AAC[..cut].to_vec(), target_s, segment_ms);
        let mut slot = Slot::default();
        let worker = slot.connect();
        let tap = slot.tap().unwrap();
        let report = std::sync::Arc::new(Mutex::new(Report::default()));
        let (fx2, r2) = (fx.clone(), report.clone());
        let u = url(&format!("http://{host}/live.m3u8"));
        let h = std::thread::spawn(move || play(worker, &[u], fx2, FixtureResolver, &r2));
        let t0 = Instant::now();
        let mut block = vec![[0.0f32; 2]; 8192];
        let mut frames = 0usize;
        let mut minute = (Duration::ZERO, 0u64);
        let mut busiest = 0u64;
        while fx.elapsed() < span {
            assert!(t0.elapsed() < Duration::from_secs(120), "slow: {:?} simulated", fx.elapsed());
            assert!(!h.is_finished(), "the stream ended at {:?}: {:?}", fx.elapsed(), lock(&report));
            if let Some(n) = tap.try_pull(&mut block) {
                frames += n;
            }
            let e = fx.elapsed();
            if e >= minute.0 + Duration::from_secs(60) {
                busiest = busiest.max(fx.requests() - minute.1);
                minute = (e, fx.requests());
            }
            std::thread::yield_now();
        }
        slot.stop();
        assert_eq!(h.join().unwrap(), Err(Failure::Cancelled));
        let rep = lock(&report).clone();
        (frames, rep, fx.requests(), busiest)
    }

    #[test]
    fn a_two_hour_live_hls_session_keeps_playing() {
        // a healthy live HLS station (6 s target and segments) on a virtual clock: two hours of reloads and segments,
        // far more requests than the open's budget, never a failure, never behind the live edge, the rate bounded
        // (the first 10 ADTS frames, 0.46 s, keep the decoding cheap)
        let (frames, rep, requests, busiest) =
            simulate_live("hls.fixture.example", 10, 6, 6000, Duration::from_secs(2 * 3600));
        assert!(requests > 1500, "{requests} requests");
        assert_eq!(rep.missed, 0, "fell behind the live edge");
        let ceiling = 2 * (10 + 20) + 30;
        assert!(busiest <= ceiling as u64 + 1, "{busiest} requests in a minute (ceiling {ceiling})");
        assert!(frames > 44_100 * 60 * 5, "{frames} frames (1200 segments of 0.46 s)");
        assert!(rep.hls);
    }

    #[test]
    fn half_second_segments_play_continuously_at_a_bounded_rate() {
        // a 1 s target with 0.5 s segments (the shortest cadence a live stream uses): 120 segments and up to 120
        // reloads a minute. Ten virtual minutes: no segment missed (continuous), every segment fetched, the wire rate
        // under the cadence ceiling and the hard maximum
        let span = Duration::from_secs(600);
        let (frames, rep, requests, busiest) = simulate_live("short.fixture.example", 11, 1, 500, span);
        assert_eq!(rep.missed, 0, "segments left the window before they were fetched");
        let segments = span.as_millis() as u64 / 500;
        assert!(requests >= segments, "{requests} requests for {segments} segments");
        assert!((120..=511).contains(&busiest), "{busiest} wire requests in the busiest minute");
        assert!(busiest as usize <= crate::stream::limits::MAX_REQUESTS_PER_MIN);
        // (11 ADTS frames at 22.05 kHz: 0.51 s of audio a segment)
        assert!(frames > (segments as usize - 20) * 22_000, "{frames} frames");
    }

    #[test]
    fn the_cadence_ceiling() {
        let media = |target: u64, seg_ms: u64| hls::Media {
            media_sequence: 0,
            target_duration: Duration::from_secs(target),
            end_list: false,
            segments: (0..3)
                .map(|k| hls::Segment {
                    uri: format!("s{k}"),
                    duration: Duration::from_millis(seg_ms),
                    sequence: k,
                    discontinuity_sequence: 0,
                    discontinuity: false,
                    gap: false,
                })
                .collect(),
        };
        assert_eq!(hls_ceiling(&media(1, 500)), 510);
        assert_eq!(hls_ceiling(&media(6, 6000)), 90);
        assert_eq!(hls_ceiling(&media(1, 1)), MAX_REQUESTS_PER_MIN, "a tiny segment: the hard maximum");
    }

    #[test]
    fn segment_audio_strips_id3_and_refuses_other_bytes() {
        let mut seg = b"ID3\x04\x00\x00\x00\x00\x00\x02ab".to_vec();
        seg.extend_from_slice(AAC);
        assert_eq!(segment_audio(seg).unwrap(), AAC);
        assert!(segment_audio(b"<html>".to_vec()).is_err());
    }
}
