//! Bounded HTTP/1 framing. Keep only fields used for routing, framing or playback.
use super::super::{icy, limits::*};
use std::io::{self, BufRead};

fn line(input: &mut impl BufRead, max: usize) -> io::Result<Vec<u8>> {
    let mut line = Vec::new();
    loop {
        let buf = input.fill_buf()?;
        if buf.is_empty() {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        let end = buf.iter().position(|&b| b == b'\n');
        let count = end.map_or(buf.len(), |i| i + 1);
        if line.len() + count > max + 2 {
            return Err(invalid("HTTP line too long"));
        }
        line.extend_from_slice(
            buf.get(..count)
                .ok_or_else(|| invalid("HTTP line length"))?,
        );
        input.consume(count);
        if end.is_some() {
            if !line.ends_with(b"\r\n") {
                return Err(invalid("missing HTTP CRLF"));
            }
            line.truncate(line.len() - 2);
            return Ok(line);
        }
    }
}

fn token(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b)
}
fn field(bytes: &[u8]) -> io::Result<(&[u8], &[u8])> {
    let sep = bytes
        .iter()
        .position(|&b| b == b':')
        .ok_or_else(|| invalid("missing header colon"))?;
    let (name, rest) = bytes.split_at(sep);
    if name.is_empty() || !name.iter().copied().all(token) {
        return Err(invalid("invalid header name"));
    }
    let value = rest
        .strip_prefix(b":")
        .ok_or_else(|| invalid("invalid header"))?;
    if value.iter().any(|&b| b != b'\t' && b.is_ascii_control()) {
        return Err(invalid("invalid header value"));
    }
    Ok((name, value.trim_ascii()))
}
fn fields(
    input: &mut impl BufRead,
    mut total: usize,
    mut apply: impl FnMut(&[u8], &[u8]) -> io::Result<()>,
) -> io::Result<()> {
    for count in 0..=HEADER_COUNT {
        let left = HEAD_BYTES
            .checked_sub(total + 2)
            .ok_or_else(|| invalid("HTTP headers too large"))?;
        let bytes = line(input, HEADER_LINE.min(left))?;
        total += bytes.len() + 2;
        if bytes.is_empty() {
            return Ok(());
        }
        if count == HEADER_COUNT {
            break;
        }
        let (key, value) = field(&bytes)?;
        apply(key, value)?;
    }
    Err(invalid("too many HTTP fields"))
}
fn decimal(bytes: &[u8]) -> io::Result<u64> {
    if bytes.is_empty() || !bytes.iter().all(u8::is_ascii_digit) {
        return Err(invalid("invalid decimal header"));
    }
    std::str::from_utf8(bytes)
        .ok()
        .and_then(|v| v.parse().ok())
        .ok_or_else(|| invalid("decimal header overflow"))
}
fn once<T>(slot: &mut Option<T>, value: T) -> io::Result<()> {
    if slot.replace(value).is_some() {
        Err(invalid("duplicate HTTP field"))
    } else {
        Ok(())
    }
}

#[derive(Default)]
pub(super) struct Head {
    pub status: u16,
    pub persistent: bool,
    pub location: Option<String>,
    pub length: Option<u64>,
    pub chunked: bool,
    pub content_type: Option<String>,
    pub icy: Option<usize>,
}
pub(super) fn head(input: &mut impl BufRead) -> io::Result<Head> {
    let status = line(input, HEADER_LINE)?;
    let mut words = status.splitn(3, |&b| b == b' ');
    let version = words
        .next()
        .ok_or_else(|| invalid("missing HTTP version"))?;
    let code = words
        .next()
        .filter(|s| s.len() == 3)
        .ok_or_else(|| invalid("invalid HTTP status"))?;
    let mut h = Head {
        status: decimal(code)? as u16,
        persistent: version == b"HTTP/1.1",
        ..Head::default()
    };
    if !(matches!(version, b"HTTP/1.1" | b"HTTP/1.0") || version == b"ICY" && h.status == 200)
        || words
            .next()
            .is_some_and(|s| s.iter().any(|b| b.is_ascii_control() && *b != b'\t'))
    {
        return Err(invalid("invalid status line"));
    }
    let mut close = false;
    fields(input, status.len() + 2, |key, value| {
        if key.eq_ignore_ascii_case(b"location") {
            once(
                &mut h.location,
                std::str::from_utf8(value)
                    .map_err(|_| invalid("invalid Location"))?
                    .to_owned(),
            )?;
        } else if key.eq_ignore_ascii_case(b"content-length") {
            once(&mut h.length, decimal(value)?)?;
        } else if key.eq_ignore_ascii_case(b"transfer-encoding") {
            if h.chunked || !value.eq_ignore_ascii_case(b"chunked") {
                return Err(invalid("unsupported transfer encoding"));
            }
            h.chunked = true;
        } else if key.eq_ignore_ascii_case(b"content-encoding") {
            if !value.eq_ignore_ascii_case(b"identity") {
                return Err(invalid("unsupported content encoding"));
            }
        } else if key.eq_ignore_ascii_case(b"connection") {
            for option in value.split(|&b| b == b',').map(<[u8]>::trim_ascii) {
                close |= option.eq_ignore_ascii_case(b"close");
                h.persistent |=
                    version == b"HTTP/1.0" && option.eq_ignore_ascii_case(b"keep-alive");
            }
        } else if key.eq_ignore_ascii_case(b"content-type") {
            once(
                &mut h.content_type,
                String::from_utf8_lossy(value).into_owned(),
            )?;
        } else if key.eq_ignore_ascii_case(b"icy-metaint") {
            let n = decimal(value)?;
            if !(1..=icy::MAX_METAINT as u64).contains(&n) {
                return Err(invalid("invalid ICY interval"));
            }
            once(&mut h.icy, n as usize)?;
        }
        Ok(())
    })?;
    if h.chunked && h.length.is_some() {
        return Err(invalid("ambiguous HTTP body framing"));
    }
    h.persistent &= !close && (h.chunked || h.length.is_some());
    Ok(h)
}
fn chunk_length(input: &mut impl BufRead) -> io::Result<usize> {
    let bytes = line(input, CHUNK_LINE)?;
    let hex = bytes.split(|&b| b == b';').next().unwrap_or_default();
    if hex.is_empty()
        || !hex.iter().all(u8::is_ascii_hexdigit)
        || bytes.iter().any(|b| b.is_ascii_control())
    {
        return Err(invalid("invalid chunk size"));
    }
    usize::from_str_radix(
        std::str::from_utf8(hex).map_err(|_| invalid("invalid chunk size"))?,
        16,
    )
    .ok()
    .filter(|n| *n <= CHUNK_BYTES)
    .ok_or_else(|| invalid("chunk too large"))
}
fn trailers(input: &mut impl BufRead) -> io::Result<()> {
    fields(input, 0, |key, _| {
        if [
            b"transfer-encoding".as_slice(),
            b"content-length",
            b"connection",
            b"host",
            b"location",
        ]
        .iter()
        .any(|k| key.eq_ignore_ascii_case(k))
        {
            return Err(invalid("forbidden trailer"));
        }
        Ok(())
    })
}

pub(super) enum Framing {
    Length(u64),
    Chunk { left: usize, needs_crlf: bool },
    Eof,
}
impl Framing {
    /// Return payload bytes and whether the message boundary has been consumed.
    pub(super) fn read(
        &mut self,
        input: &mut impl BufRead,
        out: &mut [u8],
        cap_left: Option<usize>,
    ) -> io::Result<(usize, bool)> {
        let mut max = out.len();
        let mut done = false;
        match self {
            Framing::Length(left) => {
                max = (*left).min(max as u64) as usize;
            }
            Framing::Chunk { left, needs_crlf } => {
                if *left == 0 {
                    if *needs_crlf {
                        // The line cap of zero permits only the CRLF after chunk data.
                        line(input, 0)?;
                    }
                    *left = chunk_length(input)?;
                    if cap_left.is_some_and(|cap| *left > cap) {
                        return Err(invalid("chunk exceeds body limit"));
                    }
                    if *left == 0 {
                        trailers(input)?;
                        done = true;
                    }
                    *needs_crlf = true;
                }
                max = max.min(*left);
            }
            Framing::Eof => {
                if let Some(cap) = cap_left {
                    max = max.min(cap + 1);
                }
            }
        }
        let n = if max == 0 {
            0
        } else {
            input.read(
                out.get_mut(..max)
                    .ok_or_else(|| invalid("invalid body length"))?,
            )?
        };
        if max > 0 && n == 0 && !matches!(self, Framing::Eof) {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        match self {
            Framing::Length(left) => {
                *left -= n as u64;
                done = *left == 0;
            }
            Framing::Chunk { left, .. } => *left -= n,
            Framing::Eof => done = n == 0,
        }
        Ok((n, done))
    }
}
