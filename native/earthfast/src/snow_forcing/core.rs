//! Open-Meteo forcing and snow-state presentation. Keep kernel units integer
//! until building the final message and preserve the raw rows for terrain.
use crate::{
    snow::{self, Site, F_HOUR, F_MONTH, NF},
    snowpack::civil_from_days,
};

pub const FIELDS: [(&str, usize, i32); 12] = [
    ("temperature_2m", snow::F_T2M, 100),
    ("dew_point_2m", snow::F_TD, 100),
    ("wet_bulb_temperature_2m", snow::F_TW, 100),
    ("precipitation", snow::F_PRECIP, 100),
    ("snowfall_water_equivalent", snow::F_SNOWWE, 100),
    ("wind_speed_10m", snow::F_WIND, 10),
    ("shortwave_radiation", snow::F_SW, 1),
    ("soil_temperature_0cm", snow::F_TSURF, 100),
    ("freezing_level_height", snow::F_ZFREEZE, 1),
    ("snow_depth", snow::F_DEPTH, 1000),
    ("relative_humidity_2m", snow::F_RH, 1),
    ("cloud_cover", snow::F_CLOUD, 1),
];

pub fn scaled(v: f64, scale: i32) -> Result<i32, f64> {
    if !v.is_finite() {
        return Ok(snow::MISSING);
    }
    let n = (v * f64::from(scale)).round_ties_even();
    if (f64::from(i32::MIN)..=f64::from(i32::MAX)).contains(&n) {
        Ok(n as i32)
    } else {
        Err(n)
    }
}

pub fn calendar(out: &mut [i32], times: &[i64], offset: i64) {
    // The traffic hour uses local time. The month used by the solar model
    // is UTC even when the local offset crosses the month boundary.
    let mut last = None;
    let mut month = 0;
    for (row, &stamp) in out.as_chunks_mut::<NF>().0.iter_mut().zip(times) {
        let day = stamp.div_euclid(86400);
        if last != Some(day) {
            month = civil_from_days(day).1 as i32;
            last = Some(day);
        }
        row[F_MONTH] = month;
        row[F_HOUR] = ((stamp.rem_euclid(86400) + offset.rem_euclid(86400)) / 3600 % 24) as i32;
    }
}

pub fn hour_index(times: &[i64], now: f64) -> usize {
    let hour = (now / 3600.).floor() * 3600.;
    times.iter().rposition(|&t| t as f64 <= hour).unwrap_or(0)
}

pub const INCOMPLETE: &str = "snow: incomplete forcing window for requested UTC hour";

/// Select the rows for the hour captured before the fetch. The provider's
/// forecast count includes the current hour. The paired view needs one
/// earlier row to evaluate the previous state.
pub fn forcing_window(
    times: &[i64],
    slot: i64,
    local: bool,
    past: usize,
    ahead: usize,
    elevation: bool,
    missing: impl Fn(usize) -> bool,
) -> Result<(usize, usize), &'static str> {
    // (one that only starts later says nothing of now)
    if times.first().is_none_or(|&t| t > slot.saturating_mul(3600)) {
        return Err("snow: no hourly data for this hour");
    }
    let (start, end) = if local {
        let utc = slot.checked_mul(3600).ok_or(INCOMPLETE)?;
        let row = hour_index(times, utc as f64);
        let start = row
            .checked_sub(past.checked_add(1).ok_or(INCOMPLETE)?)
            .ok_or(INCOMPLETE)?;
        let end = row.checked_add(ahead).ok_or(INCOMPLETE)?;
        let elapsed = utc.checked_sub(times[row]).ok_or(INCOMPLETE)?;
        if !(0..3600).contains(&elapsed) || end > times.len() {
            return Err(INCOMPLETE);
        }
        // Validate the complete paired window even if this caller
        // only needs the single-hour view. Both share one cache entry.
        if times[start..end]
            .windows(2)
            .any(|w| w[1].checked_sub(w[0]) != Some(3600))
            || (start..end).any(missing)
        {
            return Err("snow: missing hourly temperature or precipitation");
        }
        if !elevation {
            return Err("snow: missing forcing elevation");
        }
        (start, end)
    } else {
        (0, times.len())
    };

    Ok((start, end))
}

pub struct Parts {
    pub ground: Vec<i64>,
    pub roads: Vec<Vec<i64>>,
    pub bands: Vec<Vec<i64>>,
    pub lake: Vec<i64>,
}
impl Parts {
    pub fn compute(values: &[i32], upto: usize, site: &Site, regime: i64, prev_bin: i64) -> Self {
        let (g, roads, bands, lake) = snow::state(values, upto, site, regime.clamp(0, 4), prev_bin);
        let roads = Self::road_rows(&roads);
        let bands = bands
            .iter()
            .enumerate()
            .map(|(i, b)| {
                vec![
                    i64::from(site.z_cell) + i64::from(snow::BAND_DZ[i]),
                    b[0],
                    b[1],
                    b[2],
                    b[3],
                ]
            })
            .collect();
        Self {
            ground: g.to_vec(),
            roads,
            bands,
            lake: lake.to_vec(),
        }
    }
    pub(crate) fn road_rows(roads: &[snow::RoadOut]) -> Vec<Vec<i64>> {
        roads
            .iter()
            .map(|r| {
                vec![
                    i64::from(r.cond),
                    r.depth,
                    r.tp,
                    i64::from(r.edge_cond),
                    r.edge_depth,
                    i64::from(r.grit),
                    r.track,
                    r.banks,
                ]
            })
            .collect()
    }

    /// With winter off, only the road simulation and final air and
    /// surface temperatures survive. Never build the 24 band histories,
    /// ground trajectory or lake ice that wet_only would discard.
    pub fn wet(values: &[i32], upto: usize, site: &Site, regime: i64) -> Self {
        let rows = values.as_chunks::<NF>().0;
        let (roads, hour) = if rows.is_empty() {
            (
                [snow::RoadOut::default(); 2 * snow::CLASSES],
                snow::Hour::default(),
            )
        } else {
            snow::roads_through(rows, upto, site, regime.clamp(0, 4))
        };
        let mut ground = vec![0; snow::GROUND_OUT];
        ground[10] = hour.t;
        ground[11] = hour.tsurf;
        let mut result = Self {
            ground,
            roads: Self::road_rows(&roads),
            bands: Vec::new(),
            lake: Vec::new(),
        };
        result.wet_only();
        result
    }

    pub fn valid(&self) -> bool {
        self.ground.len() >= 12
            && self.roads.iter().all(|r| r.len() >= 7)
            && self.bands.iter().all(|b| b.len() >= 5)
            && (self.lake.is_empty() || self.lake.len() >= 3)
    }
    pub fn wet_only(&mut self) {
        self.ground[..10].fill(0);
        self.bands.clear();
        self.lake.clear();
        for r in &mut self.roads {
            r[0] = i64::from(snow::wet_only(r[0] as u8));
            r[3] = i64::from(snow::wet_only(r[3] as u8));
            r[4] = 0;
            r[5] = 0;
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rounded_and_missing() {
        assert_eq!(scaled(-1.25, 10), Ok(-12));
        assert_eq!(scaled(0.005, 100), Ok(0));
        assert_eq!(scaled(f64::NAN, 10), Ok(snow::MISSING));
        assert!(scaled(1e10, 1).is_err());
    }
    #[test]
    fn hour_and_month() {
        let mut out = [0; 3 * NF];
        calendar(&mut out, &[-1, 0, 31 * 86400], -3600);
        assert_eq!(
            [out[F_MONTH], out[NF + F_MONTH], out[2 * NF + F_MONTH]],
            [12, 1, 2]
        );
        assert_eq!(
            [out[F_HOUR], out[NF + F_HOUR], out[2 * NF + F_HOUR]],
            [22, 23, 23]
        );
        assert_eq!(hour_index(&[0, 3600, 7200], 7199.), 1);
    }
    #[test]
    fn wet_path_keeps_every_road_field_and_the_six_forecast_hours() {
        for n in [0, 1, 6, 7, 8, 30, 246] {
            let values = snow::random_records(87, n);
            for upto in [0, n.saturating_sub(7), n, usize::MAX] {
                for regime in -1..=5 {
                    let site = Site {
                        z: 321,
                        z_cell: 100,
                        lat_e2: -4800,
                        ..Site::default()
                    };
                    let mut expected = Parts::compute(&values, upto, &site, regime, 2);
                    expected.wet_only();
                    let got = Parts::wet(&values, upto, &site, regime);
                    assert_eq!(got.ground, expected.ground);
                    assert_eq!(got.roads, expected.roads);
                    assert!(got.bands.is_empty() && got.lake.is_empty());
                }
            }
        }
    }
    #[test]
    fn wet_only_keeps_temperature() {
        let (values, regime, z, lat_e2) = snow::preset("heavy").unwrap();
        let mut p = Parts::compute(
            &values,
            values.len() / NF - 1,
            &Site {
                z,
                z_cell: z,
                lat_e2,
                ..Site::default()
            },
            regime,
            -1,
        );
        let ground = p.ground.clone();
        p.wet_only();
        assert_eq!(p.ground[..10], [0; 10]);
        assert_eq!(p.ground[10..], ground[10..]);
        assert!(p.bands.is_empty() && p.lake.is_empty());
    }
}
