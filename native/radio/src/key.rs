//! Validated ASCII station identifiers (at most 64 bytes) for directory joins
//! and R2 exchange. Decimal FCC facility IDs have a `CALL-FM` / `CALL-AM`
//! fallback. Wikidata uses Q and digits, radio-browser a lowercase UUID,
//! Icecast 16 lowercase hex digits, and NOAA an uppercase alphanumeric call.
//! Third-party forms are `rg:<channel ID>` (case-sensitive base64url alphabet),
//! `tunein:s<digits>`, `iheart:<digits>`, and `stw:<uppercase mount>`.
//! Decimal IDs have no leading zeros. Parsing and display preserve the wire spelling.
use std::{fmt, str::FromStr};

/// Declaration order is canonical-source precedence. At equal precedence
/// prefer the lexically first key, so ingestion order cannot change a merge.
#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd, Hash)]
pub(crate) enum Source {
    FccFacility,
    FccCall,
    Wikidata,
    RadioBrowser,
    Icecast,
    Nwr,
    RadioGarden,
    TuneIn,
    IHeart,
    StreamTheWorld,
}

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd, Hash)]
pub struct StationKey {
    source: Source,
    wire: String,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct InvalidKey;

impl fmt::Display for InvalidKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("invalid station key")
    }
}
impl std::error::Error for InvalidKey {}

fn decimal_id(s: &str) -> bool {
    !s.is_empty() && (s == "0" || !s.starts_with('0')) && s.bytes().all(|b| b.is_ascii_digit())
}
fn lower_hex(b: u8) -> bool {
    b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
}
fn call(s: &str) -> bool {
    s.starts_with(|c: char| c.is_ascii_uppercase())
        && s.bytes()
            .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
}
fn uuid(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                b == b'-'
            } else {
                lower_hex(b)
            }
        })
}

impl FromStr for StationKey {
    type Err = InvalidKey;

    fn from_str(wire: &str) -> Result<Self, InvalidKey> {
        if wire.len() > 64 || !wire.is_ascii() {
            return Err(InvalidKey);
        }
        let (prefix, id) = wire.split_once(':').ok_or(InvalidKey)?;
        let source = match prefix {
            "fcc" if decimal_id(id) => Source::FccFacility,
            "fcc"
                if id
                    .rsplit_once('-')
                    .is_some_and(|(c, band)| call(c) && matches!(band, "FM" | "AM")) =>
            {
                Source::FccCall
            }
            "wd" if id.strip_prefix('Q').is_some_and(decimal_id) => Source::Wikidata,
            "rb" if uuid(id) => Source::RadioBrowser,
            "ice" if id.len() == 16 && id.bytes().all(lower_hex) => Source::Icecast,
            "nwr" if call(id) => Source::Nwr,
            "rg" if !id.is_empty()
                && id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')) =>
            {
                Source::RadioGarden
            }
            "tunein" if id.strip_prefix('s').is_some_and(decimal_id) => Source::TuneIn,
            "iheart" if decimal_id(id) => Source::IHeart,
            "stw" if call(id) => Source::StreamTheWorld,
            _ => return Err(InvalidKey),
        };
        Ok(Self {
            source,
            wire: wire.to_owned(),
        })
    }
}

impl StationKey {
    #[cfg(feature = "db")]
    pub(crate) fn source(&self) -> Source {
        self.source
    }

    pub fn as_str(&self) -> &str {
        &self.wire
    }
}
impl fmt::Display for StationKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[cfg(feature = "db")]
impl serde::Serialize for StationKey {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(self.as_str())
    }
}

/// FCC facility, FCC call fallback, Wikidata, radio-browser, Icecast, NOAA,
/// Radio Garden, TuneIn, iHeart, StreamTheWorld; ASCII lexical ties.
pub fn canonical<'a>(aliases: impl IntoIterator<Item = &'a StationKey>) -> Option<&'a StationKey> {
    aliases.into_iter().min()
}
