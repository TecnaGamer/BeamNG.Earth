//! Directory response bytes to typed rows. Invalid documents and exceeded structural
//! limits return errors. Unusable records may be skipped. URLs are opaque candidates
//! until the DB and stream client apply the stream URL rule.

pub mod fcc;
pub mod icecast;
pub mod iheart;
pub mod nwr;
pub mod nws;
pub mod radiogarden;
pub mod rb;
pub mod streamtheworld;
pub mod tunein;
pub mod wikidata;

pub(crate) mod json;
mod xml;

use crate::text::{clean, NAME_CAP, URL_LIMIT};
use crate::urlrule::MAX_URL_BYTES;

const MIB: usize = 1024 * 1024;
const MAX_FIELDS: usize = 64;
const MAX_ROWS: usize = 16_384;
const MAX_FIELD_BYTES: usize = 16_384;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ParseError {
    Malformed,
    Limit,
}

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Malformed => "malformed directory response",
            Self::Limit => "directory response exceeds a parser limit",
        })
    }
}

impl std::error::Error for ParseError {}
type Result<T> = std::result::Result<T, ParseError>;

fn bounded(input: &[u8], cap: usize) -> Result<&[u8]> {
    if input.len() > cap {
        Err(ParseError::Limit)
    } else {
        Ok(input)
    }
}

fn utf8(input: &[u8], cap: usize) -> Result<&str> {
    std::str::from_utf8(bounded(input, cap)?).map_err(|_| ParseError::Malformed)
}

// Never turn a changed or truncated identifier or URL into a different target.
fn identifier(s: &str) -> Option<String> {
    if s.is_empty() || s.len() > NAME_CAP {
        return None;
    }
    let value = clean(s, NAME_CAP);
    (value == s).then_some(value)
}

fn source_id(prefix: &str, raw: &str) -> Option<String> {
    let id = identifier(raw)?;
    format!("{prefix}:{id}")
        .parse::<crate::key::StationKey>()
        .ok()?;
    Some(id)
}

fn url(raw: &str) -> Option<String> {
    if raw.is_empty() || raw.len() > MAX_URL_BYTES {
        return None;
    }
    let value = clean(raw, URL_LIMIT);
    (value == raw).then_some(value)
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Coordinates {
    pub lat: f64,
    pub lon: f64,
}

impl Coordinates {
    fn new(lat: f64, lon: f64) -> Option<Self> {
        ((-90.0..=90.0).contains(&lat) && (-180.0..=180.0).contains(&lon))
            .then_some(Self { lat, lon })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Band {
    Fm,
    Am,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Frequency {
    FmMhz(f64),
    AmKhz(f64),
}

impl Frequency {
    fn new(band: Band, value: f64) -> Option<Self> {
        match band {
            Band::Fm if (76.0..=108.05).contains(&value) => Some(Self::FmMhz(value)),
            Band::Am if (150.0..=1710.0).contains(&value) => Some(Self::AmKhz(value)),
            _ => None,
        }
    }
}
