//! Broadcast stations from the liveStations hits array.
use super::*;
use serde_json::Value;

#[derive(Debug, Clone, PartialEq)]
pub struct Station {
    pub id: String,
    pub call: String,
    pub name: String,
    pub frequency: Frequency,
    pub city: String,
    pub state: String,
    /// In playback preference order, at most four distinct candidates.
    pub streams: Vec<String>,
}

fn row(v: &Value) -> Option<Station> {
    let id = v.get("id")?;
    let id = match id.as_u64() {
        Some(n) => source_id("iheart", &n.to_string())?,
        None => source_id("iheart", id.as_str()?)?,
    };
    let band = match json::string(v, "band").to_ascii_uppercase().as_str() {
        "AM" => Band::Am,
        "FM" => Band::Fm,
        _ => return None,
    };
    let freq = ["freq", "frequency"]
        .iter()
        .find_map(|k| json::number(v.get(*k)?))?;
    let links = v.get("streams")?.as_object()?;
    let preferred = [
        "secure_shoutcast_stream",
        "shoutcast_stream",
        "secure_hls_stream",
        "hls_stream",
        "secure_pls_stream",
        "pls_stream",
        "pivot_hls_stream",
        "stw_stream",
    ];
    let mut streams = Vec::new();
    for value in preferred
        .iter()
        .filter_map(|key| links.get(*key))
        .chain(links.values())
    {
        if let Some(candidate) = value.as_str().and_then(url) {
            if !streams.contains(&candidate) {
                streams.push(candidate);
            }
            if streams.len() == 4 {
                break;
            }
        }
    }
    if streams.is_empty() {
        return None;
    }
    let market = v.pointer("/markets/0");
    let place = |key, fallback| {
        market
            .map(|m| json::name(m, key))
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| json::name(v, fallback))
    };
    let mut call = json::name(v, "callLetters");
    if call.is_empty() {
        call = json::name(v, "callLetter");
    }
    let mut name = json::name(v, "name");
    if name.is_empty() {
        name.clone_from(&call);
    }
    if name.is_empty() {
        return None;
    }
    Some(Station {
        id,
        name,
        call,
        frequency: Frequency::new(band, freq)?,
        city: place("city", "city"),
        state: place("stateAbbreviation", "state"),
        streams,
    })
}

pub fn parse(input: &[u8]) -> Result<Vec<Station>> {
    let doc = json::document(input, 8 * MIB)?;
    Ok(json::rows(&doc, "/hits", MAX_ROWS)?
        .iter()
        .filter_map(row)
        .collect())
}
