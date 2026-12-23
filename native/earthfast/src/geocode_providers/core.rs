//! Query strings are also cache keys. Keep parameter order, exact decimal
//! precision and form encoding, including '+' for a space.
use std::fmt::Write;

pub fn locale(name: &str) -> String {
    let mut chars = name.chars();
    let two: String = chars.by_ref().take(2).collect();
    if !two.is_empty()
        && two.chars().all(char::is_alphabetic)
        && matches!(chars.next(), None | Some('_' | '-'))
    {
        return two.to_lowercase();
    }
    match name.split('_').next().unwrap_or("").to_lowercase().as_str() {
        "german" => "de",
        "french" => "fr",
        "italian" => "it",
        "spanish" => "es",
        "dutch" => "nl",
        "polish" => "pl",
        "portuguese" => "pt",
        "swedish" => "sv",
        "czech" => "cs",
        "japanese" => "ja",
        _ => "",
    }
    .to_owned()
}

pub fn wiki_langs<'a>(country: &'a str, user: &'a str, allowed: &[String]) -> Vec<&'a str> {
    let mut out = Vec::with_capacity(3);
    for lang in [country, user, "en"] {
        if allowed.iter().any(|item| item == lang) && !out.contains(&lang) {
            out.push(lang)
        }
    }
    out
}

fn encode(out: &mut String, text: &str) {
    const HEX: &[u8] = b"0123456789ABCDEF";
    for b in text.bytes() {
        match b {
            b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' => {
                out.push(b as char)
            }
            b' ' => out.push('+'),
            _ => {
                out.push('%');
                out.push(HEX[(b >> 4) as usize] as char);
                out.push(HEX[(b & 15) as usize] as char);
            }
        }
    }
}

fn query(base: &str, params: &[(&str, &str)]) -> String {
    let mut s = String::with_capacity(
        base.len()
            + params
                .iter()
                .map(|(k, v)| k.len() + v.len() + 2)
                .sum::<usize>(),
    );
    s.push_str(base);
    for (i, (k, v)) in params.iter().enumerate() {
        s.push(if i == 0 { '?' } else { '&' });
        s.push_str(k);
        s.push('=');
        encode(&mut s, v);
    }
    s
}

fn fixed(v: f64, n: usize) -> String {
    if v.is_nan() {
        "nan".to_owned()
    } else {
        format!("{v:.n$}")
    }
}

pub fn photon(base: &str, q: &str, limit: &str, lang: &str, bias: Option<(f64, f64)>) -> String {
    let mut s = query(base, &[("q", trim(q)), ("limit", limit), ("lang", lang)]);
    if let Some((lat, lon)) = bias {
        let _ = write!(s, "&lat={}&lon={}", fixed(lat, 4), fixed(lon, 4));
    }
    s
}

pub fn nominatim(
    base: &str,
    q: &str,
    limit: &str,
    lang: &str,
    bias: Option<(f64, f64)>,
    near: Option<f64>,
) -> String {
    let mut s = query(
        base,
        &[
            ("q", q),
            ("format", "jsonv2"),
            ("limit", limit),
            ("addressdetails", "1"),
            ("accept-language", lang),
        ],
    );
    if let Some((lat, lon)) = bias {
        let half = near.unwrap_or(2.);
        s.push_str("&viewbox=");
        for (i, v) in [lon - half, lat + half, lon + half, lat - half]
            .into_iter()
            .enumerate()
        {
            if i != 0 {
                s.push_str("%2C")
            }
            s.push_str(&fixed(v, 3));
        }
        if near.is_some() {
            s.push_str("&bounded=1")
        }
    }
    s
}

pub fn wikipedia(q: &str, lang: &str, limit: &str) -> String {
    query(
        &format!("https://{lang}.wikipedia.org/w/api.php"),
        &[
            ("action", "query"),
            ("generator", "search"),
            ("gsrsearch", q),
            ("gsrlimit", limit),
            ("gsrnamespace", "0"),
            ("prop", "coordinates|description"),
            ("coprimary", "primary"),
            ("colimit", "max"),
            ("format", "json"),
            ("formatversion", "2"),
        ],
    )
}

pub fn wikidata_search(base: &str, q: &str, lang: &str) -> String {
    query(
        base,
        &[
            ("action", "wbsearchentities"),
            ("search", q),
            ("language", lang),
            ("uselang", lang),
            ("type", "item"),
            ("limit", "6"),
            ("format", "json"),
        ],
    )
}
pub fn wikidata_items(base: &str, ids: &[String], lang: &str) -> String {
    let languages = if lang == "en" {
        lang.to_owned()
    } else {
        format!("{lang}|en")
    };
    query(
        base,
        &[
            ("action", "wbgetentities"),
            ("ids", &ids.join("|")),
            ("props", "claims|labels|descriptions"),
            ("languages", &languages),
            ("format", "json"),
        ],
    )
}

// Preserve caller formatting of the optional Nominatim bounds. The four
// coordinates come in south, north, west, east order.
pub type Bounds = [String; 4];
pub fn overpass(
    base: &str,
    osm: &[String],
    radius: &str,
    lat: f64,
    lon: f64,
    bbox: Option<Bounds>,
) -> String {
    let mut scope = format!("(around:{radius},{},{})", fixed(lat, 2), fixed(lon, 2));
    if let Some([south, north, west, east]) = bbox {
        let _ = write!(scope, "({south},{west},{north},{east})");
    }
    let mut q = "[out:json][timeout:5][maxsize:8388608];(".to_owned();
    for tags in osm {
        let _ = write!(q, "nwr{tags}{scope};");
    }
    q.push_str(");out center tags 200;");
    query(base, &[("data", &q)])
}

pub fn sparql(base: &str, classes: &[String], exclude: &[String], bbox: Option<Bounds>) -> String {
    let names = |ids: &[String]| {
        ids.iter()
            .map(|id| format!("wd:{id}"))
            .collect::<Vec<_>>()
            .join(" ")
    };
    let classes = names(classes);
    let excluded = names(exclude);
    let exclusion = if excluded.is_empty() {
        String::new()
    } else {
        format!("FILTER NOT EXISTS {{ VALUES ?excludedClass {{ {excluded} }} ?item wdt:P31/wdt:P279* ?excludedClass. }}")
    };
    let region = if let Some([south, north, west, east]) = bbox {
        format!("FILTER(geof:latitude(?coord) >= {south} && geof:latitude(?coord) <= {north} && geof:longitude(?coord) >= {west} && geof:longitude(?coord) <= {east})")
    } else {
        String::new()
    };
    let q = format!(
        r#"PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX bd: <http://www.bigdata.com/rdf#>
PREFIX geof: <http://www.opengis.net/def/function/geosparql/>
SELECT ?item ?itemLabel ?coord ?countryLabel ?links WHERE {{
 {{ SELECT DISTINCT ?item ?coord ?links WHERE {{
 VALUES ?class {{ {classes} }}
 ?item wdt:P31/wdt:P279* ?class; wdt:P625 ?coord; wikibase:sitelinks ?links.
 FILTER(?links >= 20) {region} {exclusion}
 }} ORDER BY DESC(?links) ?item LIMIT 24 }}
 OPTIONAL {{ ?item wdt:P17 ?country. }}
 SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}} ORDER BY DESC(?links) ?item LIMIT 24"#
    );
    query(base, &[("query", &q), ("format", "json")])
}

pub fn trim(s: &str) -> &str {
    s.trim_matches(|ch: char| ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}'))
}

pub fn on_earth(lat: f64, lon: f64) -> bool {
    (-90.0..=90.).contains(&lat) && (-180.0..=180.).contains(&lon)
}

pub fn point(s: &str) -> Option<(&str, &str)> {
    let (lon, lat) = s
        .strip_prefix("Point(")?
        .strip_suffix(')')?
        .split_once(' ')?;
    for n in [lon, lat] {
        if n.is_empty()
            || !n
                .chars()
                .all(|c| matches!(c, '+' | '-' | '.' | 'e' | 'E') || c.is_numeric())
        {
            return None;
        }
    }
    Some((lat, lon))
}

fn street(a: &str, b: &str) -> String {
    match (a, b) {
        ("", s) | (s, "") => s.to_owned(),
        _ => format!("{a} {b}"),
    }
}

fn detail(name: &str, fields: &[&str], unique: bool) -> String {
    let mut parts = Vec::with_capacity(3);
    for field in fields {
        if !field.is_empty() && *field != name && (!unique || !parts.contains(field)) {
            parts.push(*field);
            if parts.len() == 3 {
                break;
            }
        }
    }
    parts.join(", ")
}

pub fn photon_label(name: &str, street_parts: [&str; 2], place: [&str; 5]) -> (String, String) {
    let street = street(street_parts[0], street_parts[1]);
    let [city, district, county, state, country] = place;
    let name = [name, &street, city, state, country]
        .into_iter()
        .find(|s| !s.is_empty())
        .unwrap_or("?");
    let detail = detail(
        name,
        &[&street, city, district, county, state, country],
        true,
    );
    (name.to_owned(), detail)
}

pub fn nominatim_label(
    name: &str,
    display: &str,
    street_parts: [&str; 2],
    place: [&str; 3],
) -> (String, String) {
    let street = street(street_parts[0], street_parts[1]);
    let name = if !name.is_empty() {
        name
    } else if !street.is_empty() {
        &street
    } else if display.is_empty() {
        "?"
    } else {
        display.split(',').next().unwrap_or("")
    };
    let [town, state, country] = place;
    let detail = detail(name, &[&street, town, state, country], false);
    (name.to_owned(), detail)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cache_keys() {
        assert_eq!(
            photon("x", "  À+/~ ", "7", "de", Some((1.125, -0.))),
            "x?q=%C3%80%2B%2F~&limit=7&lang=de&lat=1.1250&lon=-0.0000"
        );
        assert!(nominatim("x", " Q ", "6", "en", Some((1., 2.)), Some(0.75))
            .ends_with("&viewbox=1.250%2C1.750%2C2.750%2C0.250&bounded=1"));
        assert!(!nominatim("x", "Q", "6", "en", None, Some(0.75)).contains("bounded"));
        assert!(
            wikidata_items("x", &["Q1".into(), "Q2".into()], "it").contains("languages=it%7Cen")
        );
    }
    #[test]
    fn address_order() {
        assert_eq!(
            photon_label(
                "Cafe",
                ["17", "Main"],
                ["City", "City", "County", "Region", "US"]
            ),
            ("Cafe".into(), "17 Main, City, County".into())
        );
        assert_eq!(
            nominatim_label("", "Town, US", ["Main", "17"], ["City", "City", "US"]),
            ("Main 17".into(), "City, City, US".into())
        );
    }
    #[test]
    fn service_language() {
        let allowed = vec!["fr".into(), "de".into(), "en".into()];
        assert_eq!(
            wiki_langs("fr", &locale("German_Germany"), &allowed),
            ["fr", "de", "en"]
        );
        assert_eq!(wiki_langs("de", &locale("de_AT"), &allowed), ["de", "en"]);
        assert_eq!(wiki_langs("xx", "zz", &allowed), ["en"]);
    }
    #[test]
    fn category_geometry() {
        assert_eq!(point("Point(-1.3e1 +3.1)"), Some(("+3.1", "-1.3e1")));
        assert_eq!(point("Point(3.1  12)"), None);
        assert_eq!(point("Point(NaN 3.1)"), None);
        assert!(on_earth(-90., 180.));
        assert!(!on_earth(f64::NAN, 179.9));
    }
}
