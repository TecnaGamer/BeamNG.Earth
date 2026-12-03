//! Surveyed Norwegian Skiltplate records (NVDB type 96). Unknown placements and faces are omitted.
use pyo3::{exceptions::PyValueError, prelude::*};
use serde_json::Value;

use crate::dm::Dm;

const MAX_PAGE: usize = 250;
type Board = (u64, [f64; 4], i8, String, String, String);

fn point(geom: &Value) -> Option<[f64; 2]> {
    if geom["srid"].as_u64() != Some(4326) {
        return None;
    }
    let (kind, wkt) = geom["wkt"].as_str()?.trim().split_once('(')?;
    let dimensions = match kind.trim().to_ascii_uppercase().as_str() {
        "POINT" => 2..=3,
        "POINT Z" => 3..=3,
        _ => return None,
    };
    let parts: Vec<f64> = wkt.trim().strip_suffix(')')?.split_whitespace()
        .map(str::parse).collect::<Result<_, _>>().ok()?;
    if !dimensions.contains(&parts.len()) || !parts.iter().all(|part| part.is_finite()) {
        return None;
    }
    let (a, b) = (parts[0], parts[1]);
    if (57.5..=72.0).contains(&a) && (3.8..=32.6).contains(&b) {
        return Some([a, b]); // NVDB's EPSG:4326 WKT has latitude first
    }
    if (57.5..=72.0).contains(&b) && (3.8..=32.6).contains(&a) {
        return Some([b, a]);
    }
    None
}

fn property(obj: &Value, id: u64) -> Option<&str> {
    obj["egenskaper"].as_array()?.iter().find(|p| p["id"].as_u64() == Some(id))?
        ["verdi"].as_str().map(str::trim)
}

fn metered_side(obj: &Value) -> Option<i8> {
    let mut sides = obj["lokasjon"]["vegsystemreferanser"].as_array()?.iter().map(|reference| {
        match reference["metrertLokasjon"]["sideposisjon"].as_str() {
            Some("H") => Some(1),
            Some("V") => Some(-1),
            _ => None,
        }
    });
    let first = sides.next()??;
    sides.all(|side| side == Some(first)).then_some(first)
}

fn name_lines(text: &str) -> Option<(&str, &str)> {
    let mut parts = text.split('@').map(str::trim).filter(|line| !line.is_empty());
    let name = parts.next()?;
    let subtitle = parts.next().unwrap_or("");
    if parts.next().is_some()
        || !(1..=60).contains(&name.chars().count())
        || subtitle.chars().count() > 60
        || !name.chars().any(char::is_alphabetic)
        || [name, subtitle].iter().flat_map(|line| line.chars()).any(|ch| {
            ch.is_control() || matches!(ch, '¤' | '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
        })
    {
        return None;
    }
    Some((name, subtitle))
}

fn board(obj: &Value) -> Option<Board> {
    let id = obj["id"].as_u64().filter(|id| *id > 0)?;
    if obj["metadata"]["type"]["id"].as_u64() != Some(96) ||
        obj["geometri"]["egengeometri"].as_bool() != Some(true) {
        return None;
    }
    let code = property(obj, 5530)?.split_whitespace().next()?;
    if !matches!(code, "727.1" | "727.4") {
        return None;
    }
    let colour = match property(obj, 1294).map(str::to_lowercase).as_deref() {
        None if code == "727.4" => "blue",
        Some("hvit") | None => "white",
        Some("gul") => "yellow",
        Some("blå") => "blue",
        Some("grønn") => "green",
        Some("brun") => "brown",
        _ => return None,
    };
    let traffic = property(obj, 1894)?.to_lowercase();
    let facing = match traffic.as_str() {
        "parallelt fra veg" => 1,
        "parallelt mot veg" => -1,
        "trafikk i metreringsretning" | "trafikk mot metreringsretning" => {
            match property(obj, 1897).map(str::to_lowercase).as_deref() {
                Some("nord") => 2,
                Some("øst") => 3,
                Some("sør") => 4,
                Some("vest") => 5,
                _ => metered_side(obj)? * if traffic == "trafikk i metreringsretning" { 6 } else { -6 },
            }
        }
        _ => return None,
    };
    let (name, subtitle) = name_lines(property(obj, 1910)?)?;
    let [lat, lon] = point(&obj["geometri"])?;
    let [ref_lat, ref_lon] = point(&obj["lokasjon"]["geometri"])?;
    Some((id, [lat, lon, ref_lat, ref_lon], facing, colour.to_owned(), name.to_owned(), subtitle.to_owned()))
}

/// Decode a single bounded page. The caller owns the URL and only reuses the opaque start token.
#[pyfunction]
pub fn nvdb_sign_page(body: &[u8]) -> PyResult<(Option<String>, Vec<Board>)> {
    let data: Value = serde_json::from_slice(body).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let objects = data["objekter"].as_array()
        .filter(|rows| rows.len() <= MAX_PAGE)
        .ok_or_else(|| PyValueError::new_err("invalid NVDB sign page"))?;
    // NVDB can echo the request cursor on the terminal empty page.
    if objects.is_empty() {
        return Ok((None, Vec::new()));
    }
    let next = match &data["metadata"]["neste"] {
        Value::Null => None,
        value => Some(value["start"].as_str().filter(|s| !s.is_empty() && s.len() <= 512)
                      .ok_or_else(|| PyValueError::new_err("invalid NVDB sign cursor"))?.to_owned()),
    };
    Ok((next, objects.iter().filter_map(board).collect()))
}

/// Sign-face tangent as expected by dirsign_mesh. None means the surveyed placement is ambiguous.
#[pyfunction]
pub fn nvdb_sign_facing(point: [f64; 2], road: [f64; 2], facing: i8) -> Option<[f64; 2]> {
    let (dx, dy) = (point[0] - road[0], point[1] - road[1]);
    let distance = dx.dhypot(dy);
    if !(1.2..=20.0).contains(&distance) {
        return None;
    }
    let (x, y) = (dx / distance, dy / distance);
    let (nx, ny) = match facing {
        1 => (x, y),
        -1 => (-x, -y),
        6 => (y, -x),
        -6 => (-y, x),
        2..=5 => {
            let (east, north) = match facing {
                2 => (0.0, 1.0),
                3 => (1.0, 0.0),
                4 => (0.0, -1.0),
                _ => (-1.0, 0.0),
            };
            let agreement = y * east - x * north;
            if agreement.abs() < 0.5 {
                return None;
            }
            (y * agreement.signum(), -x * agreement.signum())
        }
        _ => return None,
    };
    Some([-nx, -ny]) // the mesh points the face opposite the tangent
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn requires_a_surveyed_plain_name_and_known_orientation() {
        let mut obj = json!({
            "id": 1, "metadata": {"type": {"id": 96}},
            "geometri": {"egengeometri": true, "srid": 4326, "wkt": "POINT Z (63.0 13.0 10.0)"},
            "lokasjon": {"geometri": {"srid": 4326, "wkt": "POINT (13.0001 63.0)"}},
            "egenskaper": [
                {"id": 5530, "verdi": "727.1 - Stedsnavnskilt"},
                {"id": 1894, "verdi": "Parallelt mot veg"},
                {"id": 1910, "verdi": "Ålesund"}
            ]
        });
        let (_, xy, facing, colour, label, _) = board(&obj).unwrap();
        assert_eq!(xy, [63.0, 13.0, 63.0, 13.0001]);
        assert_eq!((facing, colour.as_str(), label.as_str()), (-1, "white", "Ålesund"));
        obj["egenskaper"][2]["verdi"] = json!("@¤Ålesund@");
        assert!(board(&obj).is_none());
        obj["egenskaper"][2]["verdi"] = json!("Ålesund");
        obj["geometri"]["egengeometri"] = json!(false);
        assert!(board(&obj).is_none());
    }

    #[test]
    fn reads_tunnel_name_and_metered_side() {
        let mut obj = json!({
            "id": 2, "metadata": {"type": {"id": 96}},
            "geometri": {"egengeometri": true, "srid": 4326, "wkt": "POINT (60.4 7.2001)"},
            "lokasjon": {"geometri": {"srid": 4326, "wkt": "POINT (60.4 7.2)"},
                         "vegsystemreferanser": [{"metrertLokasjon": {"sideposisjon": "H"}}]},
            "egenskaper": [
                {"id": 5530, "verdi": "727.4 - Tunnelnavnskilt"},
                {"id": 1894, "verdi": "Trafikk i metreringsretning"},
                {"id": 1910, "verdi": "@Eksempeltunnelen@Lengden 2,1 km@"}
            ]
        });
        let (_, _, facing, colour, name, subtitle) = board(&obj).unwrap();
        assert_eq!((facing, colour.as_str(), name.as_str(), subtitle.as_str()),
                   (6, "blue", "Eksempeltunnelen", "Lengden 2,1 km"));
        obj["lokasjon"]["vegsystemreferanser"][0]["metrertLokasjon"]["sideposisjon"] = json!("M");
        assert!(board(&obj).is_none());
    }

    #[test]
    fn faces_recorded_compass_and_rejects_ambiguous_offsets() {
        assert_eq!(nvdb_sign_facing([0.0, 3.0], [0.0, 0.0], 3), Some([-1.0, 0.0]));
        assert_eq!(nvdb_sign_facing([0.0, 3.0], [0.0, 0.0], 5), Some([1.0, 0.0]));
        assert!(nvdb_sign_facing([0.0, 3.0], [0.0, 0.0], 2).is_none());
        assert_eq!(nvdb_sign_facing([3.0, 0.0], [0.0, 0.0], 6), Some([0.0, 1.0]));
        assert!(nvdb_sign_facing([0.0, 0.5], [0.0, 0.0], 1).is_none());
    }
}
