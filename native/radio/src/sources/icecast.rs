//! Icecast yp.xml. Only directory/entry/scalar is accepted.
use super::*;
use xml::Event;

// YP is a global directory, fetched as one document.
const MAX_ENTRIES: usize = 65_536;

#[derive(Default, Debug, Clone, PartialEq, Eq)]
pub struct Station {
    pub server_name: String,
    pub listen_url: String,
    pub genre: String,
    pub server_type: String,
    pub bitrate_kbps: Option<u32>,
}

pub fn parse(input: &[u8]) -> Result<Vec<Station>> {
    let mut rows = Vec::new();
    let mut entries = 0;
    let mut fields = Vec::new();
    let mut station = Station::default();
    let mut text = String::new();
    xml::walk(input, 32 * MIB, |path, event| {
        match (path, event) {
            (_, Event::Start(attrs)) if !attrs.is_empty() => return Err(ParseError::Malformed),
            (["directory"], Event::Start(_) | Event::End) => {}
            (["directory", "entry"], Event::Start(_)) => {
                entries += 1;
                if entries > MAX_ENTRIES {
                    return Err(ParseError::Limit);
                }
                fields.clear();
            }
            (["directory", "entry"], Event::End) => {
                let record = std::mem::take(&mut station);
                if !record.server_name.is_empty() && !record.listen_url.is_empty() {
                    rows.push(record);
                }
            }
            (["directory", "entry", tag], Event::Start(_)) => {
                if fields.len() == MAX_FIELDS {
                    return Err(ParseError::Limit);
                }
                if fields.contains(tag) {
                    return Err(ParseError::Malformed);
                }
                fields.push(*tag);
                text.clear();
            }
            (["directory", "entry", _], Event::Text(value)) => {
                if text.len() + value.len() > MAX_FIELD_BYTES {
                    return Err(ParseError::Limit);
                }
                text.push_str(&value);
            }
            (["directory", "entry", tag], Event::End) => match *tag {
                "server_name" => station.server_name = clean(&text, NAME_CAP),
                "genre" => station.genre = clean(&text, NAME_CAP),
                "server_type" => station.server_type = clean(&text, NAME_CAP),
                "listen_url" => station.listen_url = url(text.trim()).unwrap_or_default(),
                "bitrate" => station.bitrate_kbps = text.trim().parse().ok(),
                _ => {}
            },
            (_, Event::Text(value)) if value.trim().is_empty() => {}
            _ => return Err(ParseError::Malformed),
        }
        Ok(())
    })?;
    Ok(rows)
}
