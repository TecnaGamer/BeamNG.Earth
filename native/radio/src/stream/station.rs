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
use super::limits::invalid;
use super::slot::SlotWorker;
use super::{hls, icy, playlist, sniff, ts};
use crate::urlrule::{Resolver, StreamUrl, UrlError};
use std::collections::VecDeque;
use std::io::{self, Read};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// URLs tried per open (the voice line's cap).
pub const MAX_URLS: usize = 4;
/// Requests one open may make before audio plays: redirects, playlists and playlist entries, the HLS master and
/// media playlists (each nested open shares it).
pub const OPEN_REQUESTS: u32 = 48;
/// During HLS playback: every reload or segment fetch may use this many requests (redirects, a replayed idle
/// connection), and at most HLS_REQUESTS_PER_MIN fetches start in any rolling minute (more wait; a 1 s target duration
/// needs about 60 segments and 120 reloads a minute at most). No lifetime cap: a healthy live stream plays for hours.
pub const HLS_FETCH_REQUESTS: u32 = 8;
pub const HLS_REQUESTS_PER_MIN: usize = 120;
/// Audio bytes read before the sniffer decides (more after a leading ID3 tag, up to the sniffer's 64 KiB).
pub const PREFIX_BYTES: usize = 8 * 1024;
/// The HLS variant floor (bit/s): the lowest variant at or above it, else the highest below.
pub const HLS_MIN_BPS: u64 = 64_000;
/// Consecutive failed HLS segment fetches skipped before the stream counts as failed.
const SEGMENT_SKIPS: u32 = 3;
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
    {
        let mut r = lock(report);
        r.url = Some(index);
        r.hls = true;
        r.reason = None;
    }
    let w = worker.take().ok_or_else(|| invalid("slot already used"))?;
    Ok(w.run(HlsReader {
        attempt,
        media_url,
        media,
        depth,
        last: None,
        segment: Vec::new(),
        pos: 0,
        skipped: 0,
        recent: VecDeque::with_capacity(HLS_REQUESTS_PER_MIN),
    }))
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
struct HlsReader<'a, T: Transport, R> {
    attempt: &'a mut Attempt<'static, T, R>,
    media_url: StreamUrl,
    media: hls::Media,
    depth: usize,
    last: Option<hls::Segment>,
    segment: Vec<u8>,
    pos: usize,
    skipped: u32,
    /// the start times of the fetches in the last minute (the rolling rate)
    recent: VecDeque<Instant>,
}

impl<T: Transport, R: Resolver> HlsReader<'_, T, R> {
    /// Before each reload or segment fetch: wait while HLS_REQUESTS_PER_MIN fetches started in the last minute, then
    /// give this fetch its requests.
    fn pace(&mut self) -> io::Result<()> {
        let minute = Duration::from_secs(60);
        loop {
            let now = self.attempt.now();
            while self.recent.front().is_some_and(|t| now.saturating_duration_since(*t) >= minute) {
                self.recent.pop_front();
            }
            if self.recent.len() < HLS_REQUESTS_PER_MIN {
                self.recent.push_back(now);
                self.attempt.ensure_requests(HLS_FETCH_REQUESTS);
                return Ok(());
            }
            let oldest = self.recent[0];
            self.attempt.pause((oldest + minute).saturating_duration_since(now).max(Duration::from_millis(10)))?;
        }
    }
}

fn reload_wait(target: Duration) -> Duration {
    (target / 2).clamp(Duration::from_millis(500), Duration::from_secs(10))
}

impl<T: Transport, R: Resolver> Read for HlsReader<'_, T, R> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        loop {
            if self.pos < self.segment.len() {
                let n = out.len().min(self.segment.len() - self.pos);
                out[..n].copy_from_slice(&self.segment[self.pos..self.pos + n]);
                self.pos += n;
                return Ok(n);
            }
            let next = match self.media.next(self.last.as_ref()) {
                hls::Next::Play { segment, .. } => Some((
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
                Some((uri, duration, mark)) => {
                    self.last = Some(mark);
                    self.pace()?;
                    let fetched = self.media_url.join(&uri).map_err(io::Error::other).and_then(|url| {
                        let kind = BodyKind::Segment {
                            duration,
                            target_duration: self.media.target_duration,
                        };
                        self.attempt.get(&url, kind)?.into_bytes()
                    });
                    match fetched.and_then(segment_audio) {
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
                    self.attempt.pause(reload_wait(self.media.target_duration))?;
                    self.pace()?;
                    let body = self.attempt.get(&self.media_url, BodyKind::M3u8)?.into_bytes()?;
                    match hls::parse(&body, self.depth).map_err(hls_error)? {
                        hls::Playlist::Media(m) => self.media = m,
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
    use crate::stream::slot::{Slot, State};
    use std::time::Instant;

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

    #[test]
    fn a_two_hour_live_hls_session_keeps_playing() {
        // a healthy live HLS station (6 s target, a five-segment window) on a virtual clock: two hours of reloads and
        // segments, far more requests than the open's budget, never a failure, the rolling rate kept
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        // (a short segment: the first 10 ADTS frames, 0.46 s, keeps the decoding cheap)
        let mut cut = 0;
        for _ in 0..10 {
            cut += crate::stream::sniff::adts(&AAC[cut..]).unwrap().len;
        }
        let fx = FixtureTransport::simulated_live_hls("live.m3u8", AAC[..cut].to_vec(), 6);
        let mut slot = Slot::default();
        let worker = slot.connect();
        let tap = slot.tap().unwrap();
        let report = std::sync::Arc::new(Mutex::new(Report::default()));
        let (fx2, r2) = (fx.clone(), report.clone());
        let h = std::thread::spawn(move || {
            play(worker, &[url("http://hls.fixture.example/live.m3u8")], fx2, FixtureResolver, &r2)
        });
        let t0 = Instant::now();
        let mut block = vec![[0.0f32; 2]; 8192];
        let mut frames = 0usize;
        let mut minute = (Duration::ZERO, 0u64);
        let mut busiest = 0u64;
        while fx.elapsed() < Duration::from_secs(2 * 3600) {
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
        assert!(fx.requests() > 3 * OPEN_REQUESTS as u64 && fx.requests() > 1500, "{} requests", fx.requests());
        assert!(busiest <= HLS_REQUESTS_PER_MIN as u64 + 2, "{busiest} requests in a minute");
        assert!(frames > 44_100 * 60 * 5, "{frames} frames (1200 segments of 0.46 s)");
        assert!(lock(&report).hls);
        slot.stop();
        assert_eq!(h.join().unwrap(), Err(Failure::Cancelled));
    }

    #[test]
    fn segment_audio_strips_id3_and_refuses_other_bytes() {
        let mut seg = b"ID3\x04\x00\x00\x00\x00\x00\x02ab".to_vec();
        seg.extend_from_slice(AAC);
        assert_eq!(segment_audio(seg).unwrap(), AAC);
        assert!(segment_audio(b"<html>".to_vec()).is_err());
    }
}
