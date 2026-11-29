//! Parse the HTTP response head returned by a mount probe. The caller knows
//! the requested mount. Redirect locations are untrusted, including relative ones.
use super::*;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Probe {
    pub status: u16,
    pub location: Option<String>,
}

impl Probe {
    pub fn available(&self) -> bool {
        matches!(self.status, 200 | 301 | 302 | 303 | 307 | 308)
    }
}

pub fn parse(input: &[u8]) -> Result<Probe> {
    let head = utf8(input, 16 * 1024)?
        .strip_suffix("\r\n\r\n")
        .ok_or(ParseError::Malformed)?;
    let mut lines = head.split("\r\n");
    let first = lines.next().ok_or(ParseError::Malformed)?;
    if first.len() > 4096 {
        return Err(ParseError::Limit);
    }
    let mut status = first.splitn(3, ' ');
    if !matches!(status.next(), Some("HTTP/1.0" | "HTTP/1.1")) {
        return Err(ParseError::Malformed);
    }
    let code = status
        .next()
        .filter(|s| s.len() == 3 && s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse::<u16>().ok())
        .filter(|n| (100..600).contains(n))
        .ok_or(ParseError::Malformed)?;
    if status
        .next()
        .is_some_and(|s| s.chars().any(char::is_control))
    {
        return Err(ParseError::Malformed);
    }
    let mut location = None;
    for (i, line) in lines.enumerate() {
        if i >= MAX_FIELDS || line.len() > 4096 {
            return Err(ParseError::Limit);
        }
        let (key, value) = line.split_once(':').ok_or(ParseError::Malformed)?;
        if key.is_empty()
            || !key
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b))
            || value.chars().any(|c| c != '\t' && c.is_control())
        {
            return Err(ParseError::Malformed);
        }
        if key.eq_ignore_ascii_case("location") {
            if location.is_some() {
                return Err(ParseError::Malformed);
            }
            location = Some(url(value.trim_matches([' ', '\t'])).ok_or(ParseError::Malformed)?);
        }
    }
    if matches!(code, 301 | 302 | 303 | 307 | 308) && location.is_none() {
        return Err(ParseError::Malformed);
    }
    Ok(Probe {
        status: code,
        location,
    })
}
