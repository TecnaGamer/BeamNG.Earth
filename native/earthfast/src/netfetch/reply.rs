//! Response decisions shared with native imagery. The caller owns the body,
//! clocks, Retry-After date parser, counters and breaker.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Reply {
    Data,
    SlowData,
    NotModified,
    Missing,
    Html { missing: bool },
    Pause(f64),
    Redirect,
    Throttled,
    Failed,
}

pub fn counter(status: i64) -> &'static str {
    match status {
        200..=299 => "s2xx",
        300..=399 => "s3xx",
        400..=499 => "s4xx",
        500..=599 => "s5xx",
        _ => "errors",
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Policy {
    pub binary: bool,
    pub redirect_limited: bool,
    pub slow_ms: Option<f64>,
}

fn is_html(bytes: &[u8]) -> bool {
    // Strip after limiting the prefix. Python bytes.lstrip includes vertical tab.
    let mut head = &bytes[..bytes.len().min(64)];
    while matches!(head.first(), Some(b' ' | b'\t'..=b'\r')) {
        head = &head[1..];
    }
    [b"<!doctype html".as_slice(), b"<html"]
        .iter()
        .any(|prefix| {
            head.get(..prefix.len())
                .is_some_and(|s| s.eq_ignore_ascii_case(prefix))
        })
}

impl Policy {
    /// Only consult the clock and parse Retry-After for 429 and 503.
    pub fn classify<E>(
        self,
        status: i64,
        content_type: &str,
        body: &[u8],
        elapsed: f64,
        html_missing: bool,
        retry_after: impl FnOnce() -> Result<Option<f64>, E>,
    ) -> Result<Reply, E> {
        Ok(match status {
            200..=299 if self.binary && (content_type.contains("text/html") || is_html(body)) => {
                Reply::Html {
                    missing: html_missing,
                }
            }
            200..=299 if self.slow_ms.is_some_and(|limit| elapsed * 1000.0 > limit) => {
                Reply::SlowData
            }
            200..=299 => Reply::Data,
            304 => Reply::NotModified,
            404 | 410 => Reply::Missing,
            429 | 503 => match retry_after()? {
                Some(seconds) => Reply::Pause(seconds),
                None if status == 429 => Reply::Throttled,
                None => Reply::Failed,
            },
            300..=399 if self.redirect_limited => Reply::Redirect,
            _ => Reply::Failed,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Health {
    Success,
    Failure,
    Pause(f64),
}
impl Reply {
    pub fn health(self) -> Health {
        match self {
            Self::Data | Self::NotModified | Self::Missing | Self::Html { missing: true } => {
                Health::Success
            }
            Self::Pause(delay) => Health::Pause(delay),
            _ => Health::Failure,
        }
    }

    pub fn count_as_missing(self) -> bool {
        matches!(self, Self::Missing | Self::Html { missing: true })
    }
}
