//! One blocking station attempt owns its request quota, rate meter and up to
//! four reusable connections. Use the same attempt for playlist entries, media
//! reloads and segments. Resolve relative references against [`Response::url`].
mod framing;
mod transport;

use framing::Framing;

pub use super::limits::BodyKind;
use super::limits::*;
use super::{icy, sniff};
use crate::urlrule::{CheckedAddr, CheckedTarget, Resolver, StreamUrl, SystemResolver, UrlError};
use std::collections::VecDeque;
use std::io::{self, BufRead, BufReader, Read};
use std::net::{IpAddr, TcpStream};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
pub use transport::{Connection, TcpTransport, Transport};

pub const USER_AGENT: &str = "BeamNG.Earth";
const BUFFER: usize = 8192;

struct Input<C> {
    conn: C,
    deadline: Instant,
    received: u64,
    cancel: Arc<Cancel>,
}
impl<C: Connection> Read for Input<C> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        self.cancel.check()?;
        let result = self.conn.read(out, self.deadline);
        self.cancel.check()?;
        let n = result?;
        if n > out.len() {
            return Err(invalid("invalid transport byte count"));
        }
        self.received = self.received.saturating_add(n as u64);
        Ok(n)
    }
}
struct Wire<C> {
    input: BufReader<Input<C>>,
    origin: StreamUrl,
    addr: CheckedAddr,
    _shutdown_socket: Option<Arc<TcpStream>>,
}
impl<C: Connection> Wire<C> {
    fn same_origin(&self, url: &StreamUrl) -> bool {
        self.origin.host() == url.host()
            && self.origin.port() == url.port()
            && self.origin.tls() == url.tls()
    }
    fn position(&self) -> u64 {
        self.input
            .get_ref()
            .received
            .saturating_sub(self.input.buffer().len() as u64)
    }
}

// Resolver deadlines use the system clock, including during bounded fetches.
struct TimedResolver<'a, R>(&'a R, Option<Instant>);
impl<R: Resolver> Resolver for TimedResolver<'_, R> {
    fn local_addresses(&self, report: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
        self.0.local_addresses(report)
    }

    fn resolve(
        &self,
        name: &str,
        deadline: Instant,
        report: &mut dyn FnMut(IpAddr),
    ) -> Result<(), UrlError> {
        self.0
            .resolve(name, self.1.map_or(deadline, |t| t.min(deadline)), report)
    }
}

pub struct Attempt<'g, T: Transport = TcpTransport, R = SystemResolver> {
    transport: T,
    resolver: R,
    idle: VecDeque<Wire<T::Connection>>,
    slot: Arc<Slot<'g>>,
    budget: RequestBudget,
    rate: Rate,
    last_response: Option<Arc<ResponseUrls>>,
    discovery_end: Option<Instant>,
    /// the rolling wire requests a minute this attempt may bring a destination host to (shared over all slots)
    request_ceiling: usize,
}
impl Attempt<'static, TcpTransport, SystemResolver> {
    pub fn new(request_quota: u32) -> io::Result<Self> {
        Self::with_transport(TcpTransport::new()?, SystemResolver, request_quota)
    }
}
impl<T: Transport, R: Resolver> Attempt<'static, T, R> {
    pub fn with_transport(transport: T, resolver: R, request_quota: u32) -> io::Result<Self> {
        Self::with_limits(transport, resolver, request_quota, &GLOBAL, Arc::default())
    }
}
impl<'g, T: Transport, R: Resolver> Attempt<'g, T, R> {
    pub(super) fn with_limits(
        transport: T,
        resolver: R,
        request_quota: u32,
        limits: &'g Mutex<Limits>,
        cancel: Arc<Cancel>,
    ) -> io::Result<Self> {
        Ok(Self::with_permit(
            transport,
            resolver,
            request_quota,
            Arc::new(Slot::acquire(limits, cancel)?),
        ))
    }

    pub(super) fn with_permit(
        transport: T,
        resolver: R,
        request_quota: u32,
        slot: Arc<Slot<'g>>,
    ) -> Self {
        let rate = Rate::new(transport.now());
        Self {
            transport,
            resolver,
            slot,
            idle: VecDeque::new(),
            budget: RequestBudget(request_quota),
            rate,
            last_response: None,
            discovery_end: None,
            request_ceiling: OPEN_REQUESTS_PER_MIN,
        }
    }
    pub fn requests_left(&self) -> u32 {
        self.budget.0
    }

    /// Mark the failed response after S4 has dropped its reader. Either URL
    /// identifies the last response. A separately reported URL bans itself.
    pub fn mark_decoder_failure(&mut self, url: &StreamUrl) {
        self.idle.clear();
        let (requested, final_url) = self
            .last_response
            .as_deref()
            .filter(|urls| url == &urls.requested || url == &urls.final_url)
            .map_or((url, url), |urls| (&urls.requested, &urls.final_url));
        self.slot
            .limits()
            .mark_bad(requested, final_url, self.transport.now());
    }
    fn park(&mut self, wire: Wire<T::Connection>) {
        if self.idle.len() == 4 {
            self.idle.pop_front();
        }
        self.idle.push_back(wire);
    }
    /// Set the request budget to `n` (each HLS fetch during playback gets its own: the open's budget bounds the
    /// traversal, the shared per-host rolling rate bounds the playback).
    pub(super) fn budget_fetch(&mut self, n: u32) {
        self.budget.0 = n;
    }
    /// The rolling per-host ceiling for this attempt's wire requests (HLS: from the stream's cadence).
    pub(super) fn set_request_ceiling(&mut self, n: usize) {
        self.request_ceiling = n;
    }

    pub(super) fn now(&self) -> Instant {
        self.transport.now()
    }

    /// One budget across every candidate, nested playlist and redirect in this open.
    pub(super) fn start_discovery(&mut self) {
        self.discovery_end = Some(self.now() + PLAYLIST_TIME);
    }

    pub(super) fn finish_discovery(&mut self) -> io::Result<()> {
        self.check_end(self.discovery_end)?;
        self.discovery_end = None;
        Ok(())
    }

    fn check_end(&self, end: Option<Instant>) -> io::Result<()> {
        self.slot.cancel.check()?;
        if let Some(end) = end {
            before(self.now(), end)?;
        }
        Ok(())
    }
    /// Charge one wire request to the destination host's shared rolling budget, waiting (on the transport's clock,
    /// within the request's deadline, waking on stop) while it is full.
    fn charge_wire(&self, url: &StreamUrl, end: Option<Instant>) -> io::Result<()> {
        loop {
            self.check_end(end)?;
            let now = self.transport.now();
            let wait = self.slot.limits().charge_request(url.host(), now, self.request_ceiling);
            let Some(t) = wait else { return Ok(()) };
            if let Some(end) = end {
                before(t, end)?;
            }
            self.wait_until(t)?;
        }
    }
    /// Wait on the transport's clock (an HLS reload), waking early on stop.
    pub(super) fn pause(&self, span: Duration, end: Option<Instant>) -> io::Result<()> {
        let next = self.now() + span;
        let wake = end.map_or(next, |end| end.min(next));
        self.wait_until(wake)?;
        self.check_end(end)
    }
    fn wait_until(&self, until: Instant) -> io::Result<()> {
        loop {
            self.slot.cancel.check()?;
            let now = self.transport.now();
            if now >= until {
                return Ok(());
            }
            self.transport
                .wait_until(until.min(now + Duration::from_millis(50)));
        }
    }
    fn deadline(&self, span: Duration, end: Option<Instant>) -> Instant {
        let local = self.transport.now() + span;
        end.map_or(local, |t| t.min(local))
    }
    fn dns(&self, end: Option<Instant>) -> io::Result<TimedResolver<'_, R>> {
        self.slot.cancel.check()?;
        let left = end.map(|t| before(self.transport.now(), t)).transpose()?;
        Ok(TimedResolver(
            &self.resolver,
            left.map(|d| Instant::now() + d),
        ))
    }
    fn dial(
        &self,
        target: &CheckedTarget,
        end: Option<Instant>,
        hls: bool,
    ) -> io::Result<Wire<T::Connection>> {
        let host = target.url().host();
        let deadline = self.deadline(CONNECT, end);
        let mut error = io::Error::other("no checked address");
        for &addr in target.addrs() {
            loop {
                let now = self.transport.now();
                before(now, deadline)?;
                let wait = self
                    .slot
                    .limits()
                    .reserve(host, now, &self.slot.cancel, hls)?;
                let Some(next) = wait else { break };
                before(next, deadline)?;
                self.wait_until(next)?;
            }
            // Not cancellable: a retune waits for the rest of this connect (README, retune wait).
            let connected = self.transport.connect(addr, deadline);
            self.slot.cancel.check()?;
            let mut conn = match connected {
                Ok(c) => c,
                Err(e) => {
                    error = e;
                    continue;
                }
            };
            before(self.transport.now(), deadline)?;
            let shutdown_socket = self.slot.cancel.watch(conn.shutdown_socket()?)?;
            if target.url().tls() {
                let tls_end = self.deadline(TLS, end);
                let result = conn.start_tls(target, tls_end);
                self.slot.cancel.check()?;
                result?;
                before(self.transport.now(), tls_end)?;
            }
            let input = BufReader::with_capacity(
                BUFFER,
                Input {
                    conn,
                    received: 0,
                    cancel: self.slot.cancel.clone(),
                    deadline,
                },
            );
            return Ok(Wire {
                input,
                origin: target.url().clone(),
                _shutdown_socket: shutdown_socket,
                addr,
            });
        }
        Err(error)
    }
    fn exchange(
        &mut self,
        target: &CheckedTarget,
        end: Option<Instant>,
        hls: bool,
    ) -> io::Result<(Wire<T::Connection>, framing::Head)> {
        self.slot.cancel.check()?;
        let idle = self
            .idle
            .iter()
            .position(|w| w.same_origin(target.url()))
            .and_then(|i| self.idle.remove(i))
            .filter(|w| target.addrs().contains(&w.addr));
        let mut wire = match idle {
            Some(mut idle) => {
                let received = idle.input.get_ref().received;
                match self.request(&mut idle, target.url(), end) {
                    Ok(head) => return Ok((idle, head)),
                    Err(e)
                        if idle.input.get_ref().received == received
                            && matches!(
                                e.kind(),
                                io::ErrorKind::BrokenPipe
                                    | io::ErrorKind::ConnectionReset
                                    | io::ErrorKind::ConnectionAborted
                                    | io::ErrorKind::UnexpectedEof
                            ) => {}
                    Err(e) => return Err(e),
                }
                // The peer closed the idle socket before the next response.
                // A single replay of this GET costs another request and DNS check.
                self.slot.cancel.check()?;
                drop(idle);
                self.budget.charge()?;
                let fresh = target
                    .url()
                    .check(&self.dns(end)?)
                    .map_err(io::Error::other)?;
                self.check_end(end)?;
                self.dial(&fresh, end, hls)?
            }
            None => self.dial(target, end, hls)?,
        };
        let head = self.request(&mut wire, target.url(), end)?;
        Ok((wire, head))
    }
    fn request(
        &self,
        wire: &mut Wire<T::Connection>,
        url: &StreamUrl,
        end: Option<Instant>,
    ) -> io::Result<framing::Head> {
        let request = format!(
            "GET {} HTTP/1.1\r\nHost: {}\r\nUser-Agent: {USER_AGENT}\r\nIcy-MetaData: 1\r\n\r\n",
            url.request_target(),
            url.authority()
        );
        self.charge_wire(url, end)?;
        let write_end = self.deadline(CONNECT, end);
        self.slot.cancel.check()?;
        let result = wire
            .input
            .get_mut()
            .conn
            .write_request(request.as_bytes(), write_end);
        self.slot.cancel.check()?;
        result?;
        before(self.transport.now(), write_end)?;
        let first = self.deadline(FIRST_BYTE, end);
        wire.input.get_mut().deadline = first;
        if wire.input.fill_buf()?.is_empty() {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        before(self.transport.now(), first)?;
        let head_end = self.deadline(STALL, end);
        wire.input.get_mut().deadline = head_end;
        let head = framing::head(&mut wire.input)?;
        before(self.transport.now(), head_end)?;
        Ok(head)
    }
    pub fn get(&mut self, url: &StreamUrl, kind: BodyKind) -> io::Result<Response<'_, 'g, T, R>> {
        self.get_before(url, kind, None)
    }

    pub(super) fn get_before(
        &mut self,
        url: &StreamUrl,
        kind: BodyKind,
        end: Option<Instant>,
    ) -> io::Result<Response<'_, 'g, T, R>> {
        let hls = matches!(kind, BodyKind::M3u8 | BodyKind::Segment { .. });
        let started = self.now();
        let end = earlier(earlier(end, self.discovery_end), kind.end(started)?);
        self.check_end(end)?;
        self.budget.charge()?;
        self.slot.limits().check_url(url, self.transport.now())?;
        let mut target = url.check(&self.dns(end)?).map_err(io::Error::other)?;
        loop {
            self.check_end(end)?;
            let (wire, head) = self.exchange(&target, end, hls).inspect_err(|e| {
                if !self.slot.cancel.stopped() && e.kind() != io::ErrorKind::WouldBlock {
                    self.slot
                        .limits()
                        .failed(target.url().host(), self.transport.now());
                }
            })?;
            self.slot.cancel.check()?;
            if matches!(head.status, 301 | 302 | 303 | 307 | 308) {
                let location = head
                    .location
                    .as_deref()
                    .ok_or_else(|| invalid("missing Location"))?;
                self.budget.charge()?;
                target = target
                    .redirect(location, &self.dns(end)?)
                    .map_err(io::Error::other)?;
                self.slot
                    .limits()
                    .check_url(target.url(), self.transport.now())?;
                if head.persistent && head.length == Some(0) && wire.input.buffer().is_empty() {
                    self.park(wire);
                }
                continue;
            }
            if head.status != 200 {
                self.slot
                    .limits()
                    .failed(target.url().host(), self.transport.now());
                return Err(io::Error::other(format!(
                    "station HTTP status {}",
                    head.status
                )));
            }
            let cap = kind.cap();
            if head.length.zip(cap).is_some_and(|(n, max)| n > max as u64) {
                return Err(invalid("declared body exceeds limit"));
            }
            self.rate.set_flac(false, self.transport.now());
            let urls = Arc::new(ResponseUrls {
                requested: url.clone(),
                final_url: target.url().clone(),
            });
            self.last_response = Some(urls.clone());
            return Ok(Response {
                urls,
                rate_probe: matches!(kind, BodyKind::Stream).then(|| RateProbe::new(head.icy)),
                content_type: head.content_type,
                icy_metaint: head.icy,
                attempt: self,
                wire: Some(wire),
                persistent: head.persistent,
                framing: if head.chunked {
                    Framing::Chunk {
                        left: 0,
                        needs_crlf: false,
                    }
                } else if let Some(n) = head.length {
                    Framing::Length(n)
                } else {
                    Framing::Eof
                },
                cap_left: cap,
                kind,
                started,
                end,
                stall_left: STALL,
                progress: 0,
                delivered: 0,
                failed: false,
            });
        }
    }
}

/// Keep only the audio prefix, across HTTP reads and ICY metadata boundaries.
struct RateProbe {
    prefix: Vec<u8>,
    icy: Option<icy::Icy>,
}
impl RateProbe {
    fn new(interval: Option<usize>) -> Self {
        Self {
            prefix: Vec::new(),
            icy: interval.and_then(|n| icy::Icy::new(n).ok()),
        }
    }
    fn flac(&mut self, bytes: &[u8]) -> Option<bool> {
        let mut append = |audio: &[u8]| {
            self.prefix
                .extend(audio.iter().take(sniff::SNIFF_BYTES - self.prefix.len()));
        };
        if let Some(icy) = &mut self.icy {
            for event in icy.events(bytes) {
                if let icy::Event::Audio(audio) = event {
                    append(audio);
                }
            }
        } else {
            append(bytes);
        }
        let magic = self.prefix.get(..4)?;
        // Native FLAC is identifiable in four bytes. An ID3 tag or Ogg
        // lacing can push the codec signature farther into the sniff window.
        if (magic.starts_with(b"ID3") || magic == b"OggS") && self.prefix.len() < sniff::SNIFF_BYTES
        {
            return None;
        }
        Some(matches!(
            sniff::sniff(&self.prefix),
            sniff::Format::Flac | sniff::Format::OggFlac
        ))
    }
}

struct ResponseUrls {
    requested: StreamUrl,
    final_url: StreamUrl,
}

/// Read incrementally. Only a completely consumed, delimited response can
/// return its socket to the attempt. Dropping a partial response closes it.
pub struct Response<'a, 'g, T: Transport, R> {
    urls: Arc<ResponseUrls>,
    rate_probe: Option<RateProbe>,
    pub content_type: Option<String>,
    pub icy_metaint: Option<usize>,
    attempt: &'a mut Attempt<'g, T, R>,
    wire: Option<Wire<T::Connection>>,
    persistent: bool,
    framing: Framing,
    cap_left: Option<usize>,
    kind: BodyKind,
    started: Instant,
    end: Option<Instant>,
    stall_left: Duration,
    progress: usize,
    delivered: u64,
    failed: bool,
}
impl<T: Transport, R: Resolver> Response<'_, '_, T, R> {
    pub fn requested_url(&self) -> &StreamUrl {
        &self.urls.requested
    }

    /// Final URL after redirects. Join S2 playlist and segment references here.
    pub fn url(&self) -> &StreamUrl {
        &self.urls.final_url
    }

    pub(super) fn start_audio(&mut self) -> io::Result<()> {
        self.attempt.finish_discovery()?;
        self.end = None;
        Ok(())
    }

    /// Finish a live response identified as a playlist by the S2 sniffer.
    /// Supply the entire sniffed prefix. It counts toward the same body cap.
    pub fn into_playlist(
        mut self,
        format: super::playlist::Format,
        prefix: Vec<u8>,
    ) -> io::Result<Vec<u8>> {
        use super::playlist::Format;
        if !matches!(self.kind, BodyKind::Stream) || prefix.len() as u64 != self.delivered {
            return Err(invalid("invalid playlist prefix"));
        }
        self.kind = match format {
            Format::M3u | Format::Pls => BodyKind::Playlist,
            Format::M3u8 => BodyKind::M3u8,
        };
        self.end = earlier(self.end, self.kind.end(self.started)?);
        self.attempt.check_end(self.end)?;
        let cap = self
            .kind
            .cap()
            .ok_or_else(|| invalid("missing playlist cap"))?;
        let left = cap
            .checked_sub(prefix.len())
            .ok_or_else(|| invalid("playlist prefix exceeds limit"))?;
        if matches!(self.framing, Framing::Length(n) if n > left as u64)
            || matches!(self.framing, Framing::Chunk {left: n, ..} if n > left)
        {
            return Err(invalid("playlist exceeds limit"));
        }
        self.cap_left = Some(left);
        self.rate_probe = None;
        self.collect_bytes(prefix, cap)
    }

    /// Collect the remaining bytes of a bounded playlist or segment for the S2 parsers.
    pub fn into_bytes(self) -> io::Result<Vec<u8>> {
        let cap = self
            .cap_left
            .ok_or_else(|| invalid("live audio requires incremental reads"))?;
        self.collect_bytes(Vec::new(), cap)
    }
    fn collect_bytes(mut self, mut bytes: Vec<u8>, cap: usize) -> io::Result<Vec<u8>> {
        let mut block = [0; BUFFER];
        loop {
            let n = self.read(&mut block)?;
            if n == 0 {
                return Ok(bytes);
            }
            let needed = bytes.len() + n;
            if needed > bytes.capacity() {
                let capacity = needed.max(bytes.capacity() * 2).min(cap);
                bytes.reserve_exact(capacity - bytes.len());
            }
            bytes.extend_from_slice(
                block
                    .get(..n)
                    .ok_or_else(|| invalid("invalid body length"))?,
            );
        }
    }
    fn read_body(&mut self, out: &mut [u8]) -> io::Result<usize> {
        self.attempt.slot.cancel.check()?;
        let start = self.attempt.transport.now();
        let deadline = self.attempt.deadline(self.stall_left, self.end);
        let Some(wire) = self.wire.as_mut() else {
            return Ok(0);
        };
        before(start, deadline)?;
        wire.input.get_mut().deadline = deadline;
        let position = wire.position();
        let max = out.len().min(BUFFER);
        let (n, done) = self.framing.read(
            &mut wire.input,
            out.get_mut(..max)
                .ok_or_else(|| invalid("invalid buffer length"))?,
            self.cap_left,
        )?;
        if let Some(left) = &mut self.cap_left {
            *left = left
                .checked_sub(n)
                .ok_or_else(|| invalid("body exceeds limit"))?;
        }
        let now = self.attempt.transport.now();
        if let Some(probe) = &mut self.rate_probe {
            let bytes = out.get(..n).ok_or_else(|| invalid("invalid body length"))?;
            if let Some(flac) = probe.flac(bytes) {
                self.attempt.rate.set_flac(flac, now);
                self.rate_probe = None;
            }
        }
        self.stall_left = before(now, deadline)?;
        // Ignore application pauses. One trickled byte cannot renew the stall deadline.
        self.progress += n;
        if self.progress >= 1024 {
            self.stall_left = STALL;
            self.progress = 0;
        }
        let consumed = wire.position().saturating_sub(position) as usize;
        if matches!(self.kind, BodyKind::Segment { .. }) {
            // HLS servers send finite files at disk speed. Pace delivery across
            // reloads/segments, and also reject excessive encoded bitrate via cap().
            let wait = self.attempt.rate.wait_for(consumed, now);
            if !wait.is_zero() {
                let next = now + wait;
                if let Some(end) = self.end {
                    before(next, end)?;
                }
                self.attempt.wait_until(next)?;
            }
        }
        if matches!(self.kind, BodyKind::Stream | BodyKind::Segment { .. }) {
            self.attempt
                .rate
                .charge(consumed, self.attempt.transport.now())?;
        }
        if let Some(end) = self.end {
            before(self.attempt.transport.now(), end)?;
        }
        let previous = self.delivered;
        self.delivered = self.delivered.saturating_add(n as u64);
        // Reset backoff once a live stream has delivered sustained data, even
        // if the station never sends a message boundary.
        if done || (previous < BYTES_PER_SEC as u64 && self.delivered >= BYTES_PER_SEC as u64) {
            self.attempt
                .slot
                .limits()
                .success(self.urls.final_url.host(), self.attempt.transport.now());
        }
        if done {
            let finished = self.wire.take();
            if self.persistent {
                if let Some(w) = finished.filter(|w| w.input.buffer().is_empty()) {
                    self.attempt.park(w);
                }
            }
        }
        Ok(n)
    }
}

impl<T: Transport, R: Resolver> Read for Response<'_, '_, T, R> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if self.failed {
            return Err(invalid("response already failed"));
        }
        if out.is_empty() {
            return Ok(0);
        }
        let result = self.read_body(out);
        if result.is_err() {
            self.failed = true;
            self.wire = None;
            if !self.attempt.slot.cancel.stopped() {
                self.attempt
                    .slot
                    .limits()
                    .failed(self.urls.final_url.host(), self.attempt.transport.now());
            }
        }
        result
    }
}

#[cfg(test)]
pub(super) mod tests;
