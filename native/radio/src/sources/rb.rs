//! radio-browser station search and byuuid responses. Request pages of at most
//! 5,000 rows. The parser also accepts larger cached batches within its caps.
use super::*;
use serde_json::Value;

#[derive(Debug, Clone, PartialEq)]
pub struct Station {
    pub stationuuid: String,
    pub name: String,
    pub url: Option<String>,
    pub url_resolved: Option<String>,
    pub coordinates: Option<Coordinates>,
    pub country: String,
    pub countrycode: String,
    pub state: String,
    pub tags: String,
    pub codec: String,
    pub bitrate_kbps: Option<u32>,
}

fn station(v: &Value) -> Option<Station> {
    let stationuuid = source_id("rb", json::string(v, "stationuuid"))?;
    let name = json::name(v, "name");
    let raw = url(json::string(v, "url"));
    let resolved = url(json::string(v, "url_resolved"));
    if name.is_empty() || (raw.is_none() && resolved.is_none()) {
        return None;
    }
    let coordinates = v
        .get("geo_lat")
        .and_then(json::number)
        .and_then(|lat| Coordinates::new(lat, json::number(v.get("geo_long")?)?));
    Some(Station {
        stationuuid,
        name,
        url: raw,
        url_resolved: resolved,
        coordinates,
        country: json::name(v, "country"),
        countrycode: json::name(v, "countrycode"),
        state: json::name(v, "state"),
        tags: clean(json::string(v, "tags"), crate::text::TITLE_CAP),
        codec: json::name(v, "codec"),
        bitrate_kbps: v
            .get("bitrate")
            .and_then(Value::as_u64)
            .and_then(|n| n.try_into().ok()),
    })
}

pub fn parse(input: &[u8]) -> Result<Vec<Station>> {
    let doc = json::document(input, 8 * MIB)?;
    Ok(json::rows(&doc, "", MAX_ROWS)?
        .iter()
        .filter_map(station)
        .collect())
}
