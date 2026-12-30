//! Resolve the level's destination in the same order as core.lua. The game's
//! files may be missing or still being written. Nothing here updates them.
use serde_json::value::RawValue;
use std::{borrow::Cow, collections::BTreeMap};

type Object<'a> = BTreeMap<String, &'a RawValue>;
pub type Start = (f64, f64, &'static str);

// Python's JSON reader accepts three extra numeric constants. They cannot
// be coordinates, place IDs, or spawn names, but an unrelated nonfinite
// sibling must not hide a valid place. Mask only bare values with a JSON
// value of the wrong type (not null, which can match a missing ID). Leave
// quoted text and all structural validation to serde_json.
fn mask_nonfinite(data: &mut [u8]) {
    if !data.contains(&b'N') && !data.contains(&b'I') {
        return;
    }
    let mut quoted = false;
    let mut i = 0;
    while i < data.len() {
        let n = match data[i] {
            b'"' => {
                quoted = !quoted;
                1
            }
            b'\\' if quoted => 2,
            _ if quoted => 1,
            b'N' if data[i..].starts_with(b"NaN") => 3,
            b'I' if data[i..].starts_with(b"Infinity") => 8,
            b'-' if data[i..].starts_with(b"-Infinity") => 9,
            _ => 1,
        };
        if n > 2 {
            data[i..i + 2].copy_from_slice(b"[]");
            data[i + 2..i + n].fill(b' ');
        }
        i += n;
    }
}

fn object(text: &str) -> Option<Object<'_>> {
    serde_json::from_str(text).ok()
}

fn entries<'a>(obj: &Object<'a>, key: &str) -> Option<Vec<&'a RawValue>> {
    serde_json::from_str(obj.get(key)?.get()).ok()
}

fn spawn(data: &str) -> Option<String> {
    let game = object(data)?;
    let levels = object(game.get("levels")?.get())?;
    let level = object(levels.get("beamng_earth")?.get())?;
    serde_json::from_str(level.get("defaultSpawnPointName")?.get()).ok()
}

// Python accepts separators between digits in string coordinates and IDs.
fn number_text(text: &str) -> Option<Cow<'_, str>> {
    let text = text.trim();
    if !text.contains('_') {
        return Some(Cow::Borrowed(text));
    }
    let bytes = text.as_bytes();
    for (i, &v) in bytes.iter().enumerate() {
        if v == b'_'
            && (i == 0
                || !bytes[i - 1].is_ascii_digit()
                || !bytes.get(i + 1).is_some_and(u8::is_ascii_digit))
        {
            return None;
        }
    }
    Some(Cow::Owned(text.replace('_', "")))
}

fn coordinate(v: &RawValue) -> Option<f64> {
    // Keep the source spelling until rounding to f64. serde_json's default
    // intermediate number parser can differ from Python by one bit.
    match v.get() {
        "true" => Some(1.),
        "false" | "-0" => Some(0.), // integer -0 becomes zero before float()
        raw if raw.starts_with('"') => {
            let s: String = serde_json::from_str(raw).ok()?;
            number_text(&s)?.parse().ok()
        }
        raw => raw.parse().ok(),
    }
}

fn point(obj: &Object<'_>, source: &'static str) -> Option<Start> {
    let lat = coordinate(obj.get("lat")?)?;
    let lon = coordinate(obj.get("lon")?)?;
    ((-90.0..=90.0).contains(&lat) && (-180.0..=180.0).contains(&lon)).then_some((lat, lon, source))
}

// Keep decimal IDs exact, including integers too large for f64. An invalid
// suffix used to match a null or absent id (the int conversion failed).
fn identifier(suffix: &str) -> Option<String> {
    let text = number_text(suffix)?;
    let digits = text.strip_prefix(['-', '+']).unwrap_or(&text);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let digits = digits.trim_start_matches('0');
    Some(if digits.is_empty() {
        "0".into()
    } else if text.starts_with('-') {
        format!("-{digits}")
    } else {
        digits.to_owned()
    })
}

fn matches_id(value: Option<&&RawValue>, want: Option<&str>) -> bool {
    let raw = value.map_or("null", |v| v.get());
    match raw {
        "null" => want.is_none(),
        "true" => want == Some("1"),
        "false" | "-0" => want == Some("0"),
        _ if raw.contains(['e', 'E', '.']) => raw.parse::<f64>().is_ok_and(|n| {
            n.is_finite()
                && n.fract() == 0.0
                && want.is_some_and(|id| {
                    if n == 0.0 {
                        id == "0"
                    } else {
                        format!("{n:.0}") == id
                    }
                })
        }),
        _ => want == Some(raw),
    }
}

fn selected(data: &str, suffix: &str) -> Option<Start> {
    let want = identifier(suffix);
    for raw in entries(&object(data)?, "places")? {
        let Some(place) = object(raw.get()) else {
            continue;
        };
        if matches_id(place.get("id"), want.as_deref()) {
            if let Some(p) = point(&place, "the level select's place") {
                return Some(p);
            }
        }
    }
    None
}

// Keep the common path borrowed. Only bare, nonstandard JSON numbers
// require rewriting. No input buffer is kept between file reads.
fn text(data: &[u8]) -> Option<Cow<'_, str>> {
    let src = std::str::from_utf8(data).ok()?;
    if (data.contains(&b'N') && src.contains("NaN"))
        || (data.contains(&b'I') && src.contains("Infinity"))
    {
        let mut buf = data.to_vec();
        mask_nonfinite(&mut buf);
        String::from_utf8(buf).ok().map(Cow::Owned)
    } else {
        Some(Cow::Borrowed(src))
    }
}

fn recent(data: &str) -> Option<Start> {
    let rows = entries(&object(data)?, "recent")?;
    point(&object(rows.first()?.get())?, "the newest recent place")
}

// A random start must remain distinct from an empty profile. Keep that
// decision even if the level select changes while another file is read.
#[derive(Debug)]
pub enum Plan {
    Random,
    Pick(String),
    Last,
    LastOrRecent(Option<Start>),
    Recent,
    Done(Option<Start>),
}

impl Plan {
    pub fn new(game: &[u8]) -> Self {
        let name = text(game).and_then(|s| spawn(&s));
        const PREFIX: &str = "bne_place_";
        match name.as_deref() {
            Some("bne_random") => Self::Random,
            Some(s) if s.starts_with(PREFIX) => Self::Pick(s[PREFIX.len()..].into()),
            _ => Self::Last,
        }
    }

    pub fn input(&self) -> Option<&'static str> {
        match self {
            Self::Pick(_) | Self::Recent => Some("places"),
            Self::Last | Self::LastOrRecent(_) => Some("last"),
            Self::Random | Self::Done(_) => None,
        }
    }

    pub fn accept(&mut self, data: &[u8]) {
        let data = text(data);
        let src = data.as_deref().unwrap_or("");
        *self = match self {
            Self::Pick(id) => match selected(src, id) {
                Some(p) => Self::Done(Some(p)),
                None => Self::LastOrRecent(recent(src)),
            },
            Self::Last | Self::LastOrRecent(_) => {
                let last = object(src).and_then(|d| point(&d, "where the car was last"));
                match (last, &*self) {
                    (Some(p), _) => Self::Done(Some(p)),
                    (None, Self::LastOrRecent(p)) => Self::Done(*p),
                    _ => Self::Recent,
                }
            }
            Self::Recent => Self::Done(recent(src)),
            Self::Random | Self::Done(_) => return,
        }
    }

    pub fn result(&self, default: Option<(f64, f64)>) -> Option<Start> {
        match self {
            Self::Done(None) => default.map(|(lat, lon)| (lat, lon, "the mod's default start")),
            Self::Done(p) => *p,
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn nonfinite_siblings_do_not_hide_a_place_or_change_quoted_text() {
        let mut data = br#"{"places":[{"id":1,"lat":-Infinity,"lon":2},
            {"id":1,"lat":3,"lon":4,"other":[NaN,Infinity]}],"name":"a\" NaN -Infinity"}"#
            .to_vec();
        mask_nonfinite(&mut data);
        let json = std::str::from_utf8(&data).unwrap();
        assert_eq!(
            selected(json, "1"),
            Some((3., 4., "the level select's place"))
        );
        assert_eq!(
            object(json).unwrap()["name"].get(),
            r#""a\" NaN -Infinity""#
        );
    }

    #[test]
    fn matching_rejects_invalid_coordinates_before_trying_the_next_id() {
        let data = r#"{"places":[{"id":7,"lat":9,"lon":-181},{"id":"7","lat":1,"lon":1},
                                 {"id":7,"lat":"-9_0","lon":180}]}"#;
        assert_eq!(
            selected(data, "  +07 "),
            Some((-90., 180., "the level select's place"))
        );
    }
    #[test]
    fn decimal_matching_keeps_large_ids_and_signed_zeros_exact() {
        let data = r#"{"places":[{"id":9007199254740992,"lat":1,"lon":1},
                                 {"id":9007199254740993,"lat":-0,"lon":-0.0}]}"#;
        let (lat, lon, _) = selected(data, "9007199254740993").unwrap();
        assert_eq!(lat.to_bits(), 0);
        assert_eq!(lon.to_bits(), (-0.0f64).to_bits());
    }
}
