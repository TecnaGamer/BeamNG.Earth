//! Convert integer snow kernels to the snowstate.v1 wire representation.
//! Keep the original integer bands and road look available to the terrain
//! and road consumers without building or parsing a second JSON tree.
use super::{derive::CREDIT, hourly::core::Parts};
use crate::{
    snow::{self, RoadOut, Site, CLASSES, F_DEPTH, NF},
    snowroad::{self, Look},
};
use serde_json::{json, Value};

#[derive(Clone, Copy)]
pub struct Output<'a> {
    pub t: i64,
    pub lat: f64,
    pub lon: f64,
    pub z_site: i32,
    pub z_cell: i32,
    pub regime: i64,
    pub src: &'a str,
    pub winter: bool,
    pub look: bool,
    pub prev_banks: Option<&'a [i64]>,
}

pub struct State {
    pub message: Value,
    pub parts: Parts,
    pub look: Option<Look>,
}

pub fn message(
    rows: &[[i32; NF]],
    upto: usize,
    prev_bin: i64,
    built: i32,
    output: Output<'_>,
) -> Result<State, &'static str> {
    let scaled = (output.lat * 100.).round_ties_even();
    if !(f64::from(i32::MIN)..=f64::from(i32::MAX)).contains(&scaled) {
        return Err("snow: invalid latitude");
    }
    let site = Site {
        z: output.z_site,
        z_cell: output.z_cell,
        lat_e2: scaled as i32,
        built: built.clamp(0, 1000),
        ..Site::default()
    };
    let parts = if output.winter {
        Parts::compute(rows.as_flattened(), upto, &site, output.regime, prev_bin)
    } else {
        // Snow from before the window belongs to winter. The water
        // film starts on clean roads.
        let mut rows = rows.to_vec();
        if let Some(first) = rows.first_mut() {
            first[F_DEPTH] = 0;
        }
        Parts::wet(rows.as_flattened(), upto, &site, output.regime)
    };
    encode(parts, output)
}

pub fn preset_message(
    name: &str,
    lat: f64,
    lon: f64,
    prev_bin: i64,
    prev_banks: Option<&[i64]>,
    look: bool,
) -> Result<State, &'static str> {
    let (rows, regime, z, lat_e2) = snow::preset(name).ok_or("snow: unknown preset")?;
    // Solar and altitude effects use the preset's fixed site. Only the
    // wire message carries the player's coordinates.
    let site = Site {
        z,
        z_cell: z,
        lat_e2,
        ..Site::default()
    };
    let parts = Parts::compute(&rows, rows.len() / NF - 1, &site, regime, prev_bin);
    encode(
        parts,
        Output {
            t: 0,
            lat,
            lon,
            z_site: z,
            z_cell: z,
            regime,
            src: name,
            winter: true,
            look,
            prev_banks,
        },
    )
}

/// Also accepts precomputed states from a snow pack, without recomputing
/// their physics. A wet-only view discards the snow before serialization.
pub fn render(mut parts: Parts, output: Output<'_>) -> Result<State, &'static str> {
    if !parts.valid() {
        return Err("snow: incomplete state rows");
    }
    if !output.winter {
        parts.wet_only();
    }
    encode(parts, output)
}

fn road_look(parts: &Parts, output: Output<'_>) -> Look {
    let mut roads = [RoadOut::default(); 2 * CLASSES];
    for (dst, row) in roads.iter_mut().zip(&parts.roads) {
        *dst = RoadOut {
            cond: row[0] as u8,
            depth: row[1],
            tp: row[2],
            edge_cond: row[3] as u8,
            edge_depth: row[4],
            grit: row[5] != 0,
            track: row[6],
            banks: row.get(7).copied().unwrap_or_default(),
        };
    }
    let g = &parts.ground;
    snowroad::look(
        &roads[..parts.roads.len().min(roads.len())],
        g[0],
        g[9],
        g[5],
        g[6] != 0,
        g[10],
        output.regime.clamp(0, 4),
        output.prev_banks.unwrap_or_default(),
    )
}

// The kernel's units already have the wire precision (0.1 mm, 0.01 C,
// 0.001 of a full track). Convert once, only at the transport boundary.
fn mm(n: i64) -> f64 {
    n as f64 / 10.
}
fn hundredths(n: i64) -> f64 {
    n as f64 / 100.
}
fn permille(n: i64) -> f64 {
    n as f64 / 1000.
}

fn road_rows(rows: &[Vec<i64>]) -> Result<Value, &'static str> {
    let condition = |v: i64| {
        snow::CONDITION_NAMES
            .get(v as usize)
            .ok_or("snow: invalid road condition")
    };
    let mut result = Vec::with_capacity(rows.len());
    for r in rows {
        result.push(json!([
            condition(r[0])?,
            mm(r[1]),
            hundredths(r[2]),
            condition(r[3])?,
            mm(r[4]),
            r[5],
            permille(r[6])
        ]));
    }
    Ok(Value::Array(result))
}

pub(crate) fn encode(parts: Parts, output: Output<'_>) -> Result<State, &'static str> {
    if !output.lat.is_finite() || !output.lon.is_finite() {
        return Err("snow: invalid location");
    }
    let g = &parts.ground;
    let mut message = json!({
        "type": "snowstate", "v": 1, "t": output.t, "src": output.src,
        "winter": output.winter, "lat": output.lat, "lon": output.lon,
        "elevM": output.z_site, "cellElevM": output.z_cell, "regime": output.regime,
        "airC": hundredths(g[10]), "surfC": hundredths(g[11]),
        "ground": [mm(g[0]), g[8], g[9], g[7], g[6], hundredths(g[1]), g[5]],
        "credit": if output.src == "real" { CREDIT } else { "" }
    });
    let (roads, bridges) = parts.roads.split_at(parts.roads.len().min(CLASSES));
    message["roads"] = road_rows(roads)?;
    message["bridges"] = road_rows(bridges)?;
    message["bands"] = Value::Array(
        parts
            .bands
            .iter()
            .map(|b| json!([b[0], mm(b[1]), mm(b[2]), mm(b[3]), b[4]]))
            .collect(),
    );
    message["lake"] = match parts.lake.as_slice() {
        [days, thickness, cold, ..] => json!([hundredths(*days), thickness, cold]),
        _ => json!([]),
    };
    let look = (output.winter && output.look).then(|| road_look(&parts, output));
    if let Some(l) = &look {
        message["look"] = json!({
            "marking": l.marking.map(permille), "deck": l.deck_cover.map(permille),
            "banks": l.bank_bin, "dirt": l.dirt, "walks": l.walks
        });
    }
    Ok(State {
        message,
        parts,
        look,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::snow::{F_HOUR, F_MONTH, F_PRECIP, F_T2M, MISSING};

    #[test]
    fn fixed_preset_preserves_player_coordinates_and_raw_look() {
        let first = preset_message("heavy", 41., 12., -1, None, true).unwrap();
        let second = preset_message("heavy", -23., 51., -1, None, false).unwrap();
        assert_eq!(first.parts.ground, second.parts.ground);
        assert_eq!(first.message["lat"], 41.);
        assert_eq!(second.message["lon"], 51.);
        assert_eq!(first.message["credit"], "");
        assert_eq!(
            first.message["look"]["banks"],
            json!(first.look.unwrap().bank_bin)
        );
        assert!(second.message.get("look").is_none());
        assert!(second.look.is_none());
        assert!(preset_message("unknown", 0., 0., -1, None, false).is_err());
    }

    #[test]
    fn lying_snow_from_before_the_window_is_left_out_of_wet_roads() {
        let mut dry = [[MISSING; NF]; 25];
        for (i, row) in dry.iter_mut().enumerate() {
            row[F_T2M] = -600;
            row[F_PRECIP] = 0;
            row[F_HOUR] = (i % 24) as i32;
            row[F_MONTH] = 1;
        }
        let mut lying = dry;
        lying[0][F_DEPTH] = 400;
        let roads = |rows: &[[i32; NF]], winter| {
            let output = Output {
                t: 3600,
                lat: 47.,
                lon: 11.,
                z_site: 500,
                z_cell: 500,
                regime: 2,
                src: "real",
                winter,
                look: false,
                prev_banks: None,
            };
            message(rows, rows.len() - 1, -1, 0, output)
                .unwrap()
                .message
        };
        assert_eq!(roads(&lying, false), roads(&dry, false));
        assert_ne!(roads(&lying, true)["roads"], roads(&dry, true)["roads"]);
    }

    #[test]
    fn wet_only_matches_full_state_filtered_afterwards() {
        let (rows, regime, z, lat_e2) = snow::preset("heavy").unwrap();
        let output = Output {
            t: 3600,
            lat: f64::from(lat_e2) / 100.,
            lon: 0.,
            z_site: z,
            z_cell: z,
            regime,
            src: "real",
            winter: false,
            look: true,
            prev_banks: None,
        };
        let rows = rows.as_chunks::<NF>().0;
        let wet = message(rows, rows.len() - 1, -1, 0, output).unwrap();
        let full = message(
            rows,
            rows.len() - 1,
            -1,
            0,
            Output {
                winter: true,
                ..output
            },
        )
        .unwrap();
        let filtered = render(full.parts, output).unwrap();
        assert_eq!(wet.message, filtered.message);
        assert_eq!(wet.message["credit"], CREDIT);
        assert_eq!(wet.message["lake"], json!([]));
        assert_eq!(wet.message["bands"], json!([]));
        assert!(wet.look.is_none());
        let mut malformed = filtered.parts;
        malformed.roads[0].clear();
        assert!(render(malformed, output).is_err());
    }
}
