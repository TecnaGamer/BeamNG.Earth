//! Radio Garden place listings and the channel page for a place.
use super::*;

#[derive(Debug, Clone, PartialEq)]
pub struct Place {
    pub id: String,
    pub title: String,
    pub country: String,
    pub coordinates: Coordinates,
    pub size: Option<u32>,
}

pub fn parse_places(input: &[u8]) -> Result<Vec<Place>> {
    let doc = json::document(input, 8 * MIB)?;
    Ok(json::rows(&doc, "/data/list", MAX_ROWS)?
        .iter()
        .filter_map(|v| {
            let geo = v.get("geo")?.as_array()?;
            let [lon, lat] = geo.as_slice() else {
                return None;
            };
            Some(Place {
                id: source_id("rg", json::string(v, "id"))?,
                title: json::name(v, "title"),
                country: json::name(v, "country"),
                coordinates: Coordinates::new(json::number(lat)?, json::number(lon)?)?,
                size: v
                    .get("size")
                    .and_then(|s| s.as_u64())
                    .and_then(|n| n.try_into().ok()),
            })
        })
        .collect())
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Channel {
    pub id: String,
    pub title: String,
    pub website: Option<String>,
}

pub fn parse_channels(input: &[u8]) -> Result<Vec<Channel>> {
    let doc = json::document(input, 4 * MIB)?;
    let mut channels = Vec::new();
    let mut count = 0;
    for section in json::rows(&doc, "/data/content", 256)? {
        if section.get("items").is_none() {
            continue;
        }
        let items = json::rows(section, "/items", MAX_ROWS)?;
        count += items.len();
        if count > MAX_ROWS {
            return Err(ParseError::Limit);
        }
        for item in items {
            let page = item.get("page");
            let field = |outer, inner| {
                let s = json::string(item, outer);
                if s.is_empty() {
                    page.map(|p| json::string(p, inner)).unwrap_or_default()
                } else {
                    s
                }
            };
            let href = field("href", "url");
            let Some(id) = href
                .trim_end_matches('/')
                .rsplit('/')
                .next()
                .and_then(|s| source_id("rg", s))
            else {
                continue;
            };
            let title = clean(field("title", "title"), NAME_CAP);
            if !title.is_empty() {
                channels.push(Channel {
                    id,
                    title,
                    website: page.and_then(|p| url(json::string(p, "website"))),
                });
            }
        }
    }
    Ok(channels)
}
