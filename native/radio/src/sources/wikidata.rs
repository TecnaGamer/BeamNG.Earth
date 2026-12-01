//! One row per SPARQL binding. A station can have several transmitters,
//! frequencies or streams. Merging those bindings belongs to the DB builder.
use super::*;
use serde_json::Value;

#[derive(Debug, Clone, PartialEq)]
pub struct Station {
    pub qid: String,
    pub name: String,
    pub call: String,
    pub frequency: Option<Frequency>,
    pub coordinates: Coordinates,
    pub stream: Option<String>,
}

fn entity(iri: &str) -> Option<&str> {
    iri.strip_prefix("http://www.wikidata.org/entity/")
        .or_else(|| iri.strip_prefix("https://www.wikidata.org/entity/"))
}

fn frequency(amount: &str, unit: &str) -> Option<Frequency> {
    let n = amount.parse::<f64>().ok()?;
    let hz = match entity(unit) {
        Some("Q732707") => n * 1e6,
        Some("Q2143992") => n * 1e3,
        Some("Q39369") => n,
        Some("Q3276763") => n * 1e9,
        _ if unit.is_empty() || unit == "1" => {
            return Frequency::new(Band::Fm, n).or_else(|| Frequency::new(Band::Am, n))
        }
        _ => return None,
    };
    Frequency::new(Band::Fm, hz / 1e6).or_else(|| Frequency::new(Band::Am, hz / 1e3))
}

fn binding(v: &Value) -> Option<Station> {
    let field = |k: &str| {
        v.get(k)
            .map(|v| json::string(v, "value"))
            .unwrap_or_default()
    };
    let qid = source_id("wd", entity(field("item"))?)?;
    let mut point = field("coord")
        .strip_prefix("Point(")?
        .strip_suffix(')')?
        .split_ascii_whitespace();
    let lon = point.next()?.parse().ok()?;
    let lat = point.next()?.parse().ok()?;
    if point.next().is_some() {
        return None;
    }
    Some(Station {
        qid,
        coordinates: Coordinates::new(lat, lon)?,
        name: clean(field("itemLabel"), NAME_CAP),
        call: clean(field("call"), NAME_CAP),
        frequency: frequency(field("amount"), field("unit")),
        stream: url(field("stream")),
    })
}

pub fn parse(input: &[u8]) -> Result<Vec<Station>> {
    let doc = json::document(input, 4 * MIB)?;
    Ok(json::rows(&doc, "/results/bindings", 4000)?
        .iter()
        .filter_map(binding)
        .collect())
}
