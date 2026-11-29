//! One blocking station attempt owns its request quota, rate meter and one
//! reusable connection. Use the same attempt for playlist entries, media
//! reloads and segments. Resolve relative references against [`Response::url`].
mod framing;
mod transport;

use framing::Framing;

pub use super::limits::BodyKind;
use super::limits::*;
use crate::urlrule::{CheckedAddr, CheckedTarget, Resolver, StreamUrl, SystemResolver, UrlError};
use std::io::{self, BufRead, BufReader, Read};
use std::net::IpAddr;
use std::sync::Mutex;
use std::time::{Duration, Instant};
pub use transport::{Connection, TcpTransport, Transport};

pub const USER_AGENT: &str = "BeamNG.Earth";
const BUFFER: usize = 8192;

struct Input<C> {
    conn: C,
    deadline: Instant,
    received: u64,
}
impl<C: Connection> Read for Input<C> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        let n = self.conn.read(out, self.deadline)?;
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
}
impl<C: Connection> Wire<C> {
    fn matches(&self, target: &CheckedTarget) -> bool {
        self.origin.host() == target.url().host()
            && self.origin.port() == target.url().port()
            && self.origin.tls() == target.url().tls()
            && target.addrs().contains(&self.addr)
    }
    fn position(&self) -> u64 {
        self.input
            .get_ref()
            .received
            .saturating_sub(self.input.buffer().len() as u64)
    }
}

// Limit the real resolver's caller deadline as well when a segment has less
// than three seconds remaining. Resolver deadlines use the system clock.
struct TimedResolver<'a, R>(&'a R, Option<Instant>);
impl<R: Resolver> Resolver for TimedResolver<'_, R> {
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
    idle: Option<Wire<T::Connection>>,
    slot: Slot<'g>,
    budget: RequestBudget,
    rate: Rate,
}
impl Attempt<'static, TcpTransport, SystemResolver> {
    pub fn new(request_quota: u32) -> io::Result<Self> {
        Self::with_transport(TcpTransport::new()?, SystemResolver, request_quota)
    }
}
impl<T: Transport, R: Resolver> Attempt<'static, T, R> {
    pub fn with_transport(transport: T, resolver: R, request_quota: u32) -> io::Result<Self> {
        Self::with_limits(transport, resolver, request_quota, &GLOBAL)
    }
}
impl<'g, T: Transport, R: Resolver> Attempt<'g, T, R> {
    fn with_limits(
        transport: T,
        resolver: R,
        request_quota: u32,
        limits: &'g Mutex<Limits>,
    ) -> io::Result<Self> {
        let rate = Rate::new(transport.now());
        Ok(Self {
            transport,
            resolver,
            slot: Slot::acquire(limits)?,
            idle: None,
            budget: RequestBudget(request_quota),
            rate,
        })
    }
    pub fn requests_left(&self) -> u32 {
        self.budget.0
    }

    /// S4 calls this after a decoder error or panic, using the final response URL.
    pub fn mark_decoder_failure(&mut self, url: &StreamUrl) {
        self.idle = None;
        self.slot.limits().mark_bad(url, self.transport.now());
    }
    fn deadline(&self, span: Duration, end: Option<Instant>) -> Instant {
        let local = self.transport.now() + span;
        end.map_or(local, |t| t.min(local))
    }
    fn dns(&self, end: Option<Instant>) -> io::Result<TimedResolver<'_, R>> {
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
    ) -> io::Result<Wire<T::Connection>> {
        let host = target.url().host();
        let deadline = self.deadline(CONNECT, end);
        let mut error = io::Error::other("no checked address");
        for &addr in target.addrs() {
            loop {
                let now = self.transport.now();
                before(now, deadline)?;
                let wait = self.slot.limits().reserve(host, now)?;
                let Some(next) = wait else { break };
                before(next, deadline)?;
                self.transport.wait_until(next);
            }
            let mut conn = match self.transport.connect(addr, deadline) {
                Ok(c) => c,
                Err(e) => {
                    error = e;
                    continue;
                }
            };
            before(self.transport.now(), deadline)?;
            if target.url().tls() {
                let tls_end = self.deadline(TLS, end);
                conn.start_tls(target, tls_end)?;
                before(self.transport.now(), tls_end)?;
            }
            let input = BufReader::with_capacity(
                BUFFER,
                Input {
                    conn,
                    received: 0,
                    deadline,
                },
            );
            return Ok(Wire {
                input,
                origin: target.url().clone(),
                addr,
            });
        }
        Err(error)
    }
    fn exchange(
        &mut self,
        target: &CheckedTarget,
        end: Option<Instant>,
    ) -> io::Result<(Wire<T::Connection>, framing::Head)> {
        let mut wire = match self.idle.take().filter(|w| w.matches(target)) {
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
                drop(idle);
                self.budget.charge()?;
                let fresh = target
                    .url()
                    .check(&self.dns(end)?)
                    .map_err(io::Error::other)?;
                self.dial(&fresh, end)?
            }
            None => self.dial(target, end)?,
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
        let write_end = self.deadline(CONNECT, end);
        wire.input
            .get_mut()
            .conn
            .write_request(request.as_bytes(), write_end)?;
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
        let end = kind.end(self.transport.now())?;
        self.budget.charge()?;
        self.slot.limits().check_url(url, self.transport.now())?;
        let mut target = url.check(&self.dns(end)?).map_err(io::Error::other)?;
        loop {
            let (wire, head) = self.exchange(&target, end).inspect_err(|e| {
                if e.kind() != io::ErrorKind::WouldBlock {
                    self.slot
                        .limits()
                        .failed(target.url().host(), self.transport.now());
                }
            })?;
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
                    self.idle = Some(wire);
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
            return Ok(Response {
                url: target.url().clone(),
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
                end,
                stall_left: STALL,
                progress: 0,
                delivered: 0,
                failed: false,
            });
        }
    }
}

/// Read incrementally. Only a completely consumed, delimited response can
/// return its socket to the attempt. Dropping a partial response closes it.
pub struct Response<'a, 'g, T: Transport, R> {
    url: StreamUrl,
    pub content_type: Option<String>,
    pub icy_metaint: Option<usize>,
    attempt: &'a mut Attempt<'g, T, R>,
    wire: Option<Wire<T::Connection>>,
    persistent: bool,
    framing: Framing,
    cap_left: Option<usize>,
    kind: BodyKind,
    end: Option<Instant>,
    stall_left: Duration,
    progress: usize,
    delivered: u64,
    failed: bool,
}
impl<T: Transport, R: Resolver> Response<'_, '_, T, R> {
    /// Final URL after redirects. Join S2 playlist and segment references here.
    pub fn url(&self) -> &StreamUrl {
        &self.url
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
                self.attempt.transport.wait_until(next);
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
                .success(self.url.host(), self.attempt.transport.now());
        }
        if done {
            let finished = self.wire.take();
            if self.persistent {
                self.attempt.idle = finished.filter(|w| w.input.buffer().is_empty());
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
            self.attempt
                .slot
                .limits()
                .failed(self.url.host(), self.attempt.transport.now());
        }
        result
    }
}

#[cfg(test)]
mod tests;
