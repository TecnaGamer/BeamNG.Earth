//! Offline map layer only. The point index is built from the bundled
//! power_plants.npz, independently of the weekly feed and 3D plant stream.
use earth_world_host::{Message, Reply};
use serde::Serialize;
use serde_json::{value::to_raw_value, Value};

const ROWS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/plant-index.bin"));
const NAMES: &str = include_str!(concat!(env!("OUT_DIR"), "/plant-names.txt"));
const LIMIT: usize = 300;
const SCALE: f64 = 1e6;

#[derive(Serialize)]
struct ResultFrame<'a> {
    #[serde(rename = "type")]
    kind: &'static str,
    id: Option<&'a Value>,
    items: Vec<Plant>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Plant {
    id: String,
    lat: f64,
    lon: f64,
    name: &'static str,
    fuel: char,
    mw: Option<i16>,
    closed: bool,
    closed_year: i16,
    km: f64,
}

fn number(v: &Value) -> Result<f64, String> {
    let ty = match v {
        Value::Number(n) => {
            return n
                .as_f64()
                .ok_or_else(|| "ValueError: invalid number".into())
        }
        Value::Bool(b) => return Ok(if *b { 1. } else { 0. }),
        Value::String(s) => {
            return s
                .trim()
                .parse::<f64>()
                .ok()
                .filter(|v| v.is_finite())
                .ok_or_else(|| {
                    let sample: String = s.chars().take(160).collect();
                    format!("ValueError: could not convert string to float: '{sample}'")
                })
        }
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
        Value::Null => "NoneType",
    };
    Err(format!(
        "TypeError: float() argument must be a string or a real number, not '{ty}'"
    ))
}

fn query(msg: &Message) -> Result<Vec<Plant>, String> {
    let coord = |k: &str| number(msg.get(k).ok_or_else(|| format!("KeyError: '{k}'"))?);
    let lat = coord("lat")?;
    let lon = coord("lon")?;
    let radius = match msg.get("r_km") {
        None | Some(Value::Null | Value::Bool(false)) => 50.,
        Some(Value::String(s)) if s.is_empty() => 50.,
        Some(v) if v.as_f64() == Some(0.) => 50.,
        Some(v) => number(v)?,
    };
    Ok(nearby(lat, lon, radius.clamp(0.1, 2500.)))
}

pub(super) fn respond(msg: &Message, reply: Reply<'_>) {
    let (items, error) = match query(msg) {
        Ok(items) => (items, None),
        Err(e) => (Vec::new(), Some(e)),
    };
    let frame = ResultFrame {
        kind: "plants_result",
        id: msg.get("id"),
        items,
        error,
    };
    let _ = reply.send(&to_raw_value(&frame).expect("plant map JSON"));
}

fn distance(lat: f64, lon: f64, y: f64, x: f64) -> f64 {
    let rad = std::f64::consts::PI / 180.;
    let a = libm::sin((y - lat) * rad / 2.);
    let b = libm::sin((x - lon) * rad / 2.);
    let h = a * a + libm::cos(lat * rad) * libm::cos(y * rad) * b * b;
    2. * 6371.0088 * libm::asin(h.sqrt().min(1.))
}

// Python round(km, 2) rounds the original float, not a product that
// might itself round to a half. Recover that product's low bits at ties.
fn hundredths(km: f64) -> f64 {
    let scaled = km * 100.;
    let n = if scaled.fract() == 0.5 {
        let remainder = libm::fma(km, 100., -scaled);
        if remainder < 0. {
            scaled.floor()
        } else if remainder > 0. {
            scaled.ceil()
        } else {
            scaled.round_ties_even()
        }
    } else {
        scaled.round()
    };
    n / 100.
}

fn nearby(lat: f64, lon: f64, radius: f64) -> Vec<Plant> {
    let meters = radius * 1000.;
    let dy = meters / 110540.;
    let dx = meters / (111320. * libm::cos(lat.abs().min(89.).to_radians()).max(0.05));
    let south = ((lat - dy).max(-90.) * SCALE).floor() as i32;
    let north = ((lat + dy).min(90.) * SCALE).ceil() as i32;
    let wrap = |x: f64| (x + 180.).rem_euclid(360.) - 180.;
    let (west, east) = if (lon + dx) - (lon - dx) >= 360. {
        (-180., 180.)
    } else {
        let west = wrap(lon - dx);
        let east = wrap(lon + dx);
        (
            west,
            if east == -180. && west > -180. {
                180.
            } else {
                east
            },
        )
    };
    let west = (west * SCALE).floor() as i32;
    let east = (east * SCALE).ceil() as i32;

    // The immutable rows are already in pp_box rank order. Limit box
    // candidates before the exact radius test, as in map_items.
    let mut items = Vec::new();
    let mut candidates = 0;
    for row in ROWS.as_chunks::<32>().0 {
        let y = i32::from_le_bytes(row[0..4].try_into().unwrap());
        if y < south || y > north {
            continue;
        }
        let x = i32::from_le_bytes(row[4..8].try_into().unwrap());
        let inside = if west > east {
            x >= west || x <= east
        } else {
            x >= west && x <= east
        };
        if !inside {
            continue;
        }
        candidates += 1;
        if candidates > 4 * LIMIT {
            break;
        }
        let py = f64::from(y) / SCALE;
        let px = f64::from(x) / SCALE;
        let km = distance(lat, lon, py, px);
        if km > radius {
            continue;
        }
        let osm = i64::from_le_bytes(row[8..16].try_into().unwrap());
        let start = u32::from_le_bytes(row[16..20].try_into().unwrap()) as usize;
        let end = u32::from_le_bytes(row[20..24].try_into().unwrap()) as usize;
        let power = i16::from_le_bytes(row[24..26].try_into().unwrap());
        let id = if osm == 0 {
            format!("pp:{y}:{x}")
        } else {
            format!("osm:{}{osm}", row[29] as char)
        };
        items.push(Plant {
            id,
            lat: py,
            lon: px,
            name: &NAMES[start..end],
            fuel: row[28] as char,
            mw: (power >= 0).then_some(power),
            closed: row[30] != 0,
            closed_year: i16::from_le_bytes(row[26..28].try_into().unwrap()),
            km: hundredths(km),
        });
        if items.len() == LIMIT {
            break;
        }
    }
    items
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn radius_and_limit_preserve_rank() {
        let rows = nearby(51., 10., 2500.);
        assert_eq!(rows.len(), LIMIT);
        assert_eq!(rows[0].id, "osm:w23652365");
        assert_eq!(rows[0].km, 1397.2);
        assert!(rows.windows(2).all(|w| w[0].mw >= w[1].mw));
        assert!(nearby(53.737, -0.997, 0.2).is_empty());
    }

    #[test]
    fn names_are_decoded_individually() {
        for (lat, lon) in [(24.050869, 89.017956), (47.894915, 106.805038)] {
            let rows = nearby(lat, lon, 0.1);
            assert!(rows
                .iter()
                .any(|p| p.name.ends_with(char::REPLACEMENT_CHARACTER) && p.km == 0.));
        }
    }

    #[test]
    fn round_the_unscaled_distance() {
        assert_eq!(hundredths(2.675), 2.67);
        assert_eq!(hundredths(0.125), 0.12);
        assert_eq!(hundredths(0.375), 0.38);
    }
}
