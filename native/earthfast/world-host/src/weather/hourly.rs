//! Open-Meteo hourly snow and wet-road forcing. The request owns its UTC
//! slot so a slow response cannot accidentally advance the simulation.
#[path = "../../../src/snow_forcing/core.rs"]
pub mod core;

pub use self::core::hour_index;
use super::derive::{cell, hourly_url, integer, numeric, Point};
use crate::snow::{F_PRECIP, F_T2M, MISSING, NF};
use serde_json::Value;

const INCOMPLETE: &str = "snow: incomplete forcing window for requested UTC hour";
// Open-Meteo accepts at most 92 past and 16 forecast days. Bound the
// expansion from a provider time array to fourteen i32 fields per hour.
const MAX_HOURS: usize = (92 + 16) * 24;

#[derive(Debug)]
pub struct Records {
    pub rows: Vec<[i32; NF]>,
    pub times: Vec<i64>,
    pub z_cell: i32,
    pub off: i64,
}

pub fn records(om: &Value) -> Result<Records, &'static str> {
    let hourly = &om["hourly"];
    let series = |name: &str| hourly[name].as_array().map_or(&[][..], Vec::as_slice);
    let stamps = series("time");
    if stamps.len() > MAX_HOURS {
        return Err("snow: too many hourly rows");
    }
    let mut times = Vec::with_capacity(stamps.len());
    for stamp in stamps {
        if let Some(t) = stamp.as_i64() {
            times.push(t);
        } else if let Some(t) = numeric(stamp) {
            times.push(integer(t).map_err(|_| "snow: timestamp out of range")?);
        }
    }
    // Filtering times only sets the number of rows. Each measurement
    // column still starts at its own first element, even after a bad time.
    let mut rows = vec![[MISSING; NF]; times.len()];
    for (key, col, scale) in core::FIELDS {
        for (row, v) in rows.iter_mut().zip(series(key)) {
            if let Some(v) = v.as_f64() {
                row[col] = core::scaled(v, scale).map_err(|_| "snow: hourly value out of range")?;
            }
        }
    }
    // Unlike measurements, the source API accepts bool as an integer
    // timestamp, offset or elevation. A floating-point offset is ignored.
    let offset = &om["utc_offset_seconds"];
    let off = if offset.is_u64() {
        offset.as_i64().ok_or("snow: offset out of range")?
    } else {
        offset
            .as_i64()
            .or_else(|| offset.as_bool().map(i64::from))
            .unwrap_or(0)
    };
    core::calendar(rows.as_flattened_mut(), &times, off);
    let z = numeric(&om["elevation"])
        .unwrap_or_default()
        .round_ties_even();
    if !(f64::from(i32::MIN)..=f64::from(i32::MAX)).contains(&z) {
        return Err("snow: elevation out of range");
    }
    Ok(Records {
        rows,
        times,
        z_cell: z as i32,
        off,
    })
}

#[derive(Clone, Copy, Debug)]
pub struct Request {
    pub cell: Point,
    pub slot: i64,
    past: usize,
    local: bool,
}

#[derive(Debug)]
pub struct Forcing {
    request: Request,
    records: Records,
    start: usize,
    end: usize,
}

#[derive(Debug)]
pub struct Window<'a> {
    pub rows: &'a [[i32; NF]],
    pub times: &'a [i64],
    pub z_cell: i32,
    pub cell: Point,
}

// Open-Meteo counts forecast hours from the current one: it, and the 6 that the road crews look ahead.
pub(super) const AHEAD: usize = 7;

impl Request {
    pub fn new(lat: f64, lon: f64, now: f64, winter: bool, local: bool) -> Self {
        Self {
            cell: cell(lat, lon),
            slot: (now / 3600.).floor() as i64,
            past: if winter { 240 } else { 24 },
            local,
        }
    }

    pub fn hours(&self) -> (i64, i64) {
        let pad = i64::from(self.local);
        (self.past as i64 + 2 * pad, AHEAD as i64 + pad)
    }

    pub fn url(&self) -> String {
        let (past, ahead) = self.hours();
        hourly_url(self.cell.0, self.cell.1, past, ahead)
    }

    pub fn parse(&self, om: &Value) -> Result<Forcing, &'static str> {
        let records = records(om)?;
        let times = &records.times;
        // (one that only starts later says nothing of now)
        if times.first().is_none_or(|&t| t > self.slot.saturating_mul(3600)) {
            return Err("snow: no hourly data for this hour");
        }
        let (start, end) = if self.local {
            let utc = self.slot.checked_mul(3600).ok_or(INCOMPLETE)?;
            let row = hour_index(times, utc as f64);
            let start = row.checked_sub(self.past + 1).ok_or(INCOMPLETE)?;
            let end = row + AHEAD;
            let elapsed = utc.checked_sub(times[row]).ok_or(INCOMPLETE)?;
            if !(0..3600).contains(&elapsed) || end > times.len() {
                return Err(INCOMPLETE);
            }
            // Validate the complete paired window even if this caller
            // only needs the single-hour view. Both share one cache entry.
            if times[start..end]
                .windows(2)
                .any(|w| w[1].checked_sub(w[0]) != Some(3600))
                || records.rows[start..end]
                    .iter()
                    .any(|row| row[F_T2M] == MISSING || row[F_PRECIP] == MISSING)
            {
                return Err("snow: missing hourly temperature or precipitation");
            }
            if numeric(&om["elevation"]).is_none() {
                return Err("snow: missing forcing elevation");
            }
            (start, end)
        } else {
            (0, times.len())
        };
        Ok(Forcing {
            request: *self,
            records,
            start,
            end,
        })
    }
}

impl Forcing {
    pub fn window(&self, paired: bool) -> Window<'_> {
        let start = self.start + usize::from(self.request.local && !paired);
        Window {
            rows: &self.records.rows[start..self.end],
            times: &self.records.times[start..self.end],
            z_cell: self.records.z_cell,
            cell: self.request.cell,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::snow::{F_HOUR, F_MONTH};
    use serde_json::json;

    #[test]
    fn partial_columns_and_mixed_time_types() {
        let rec = records(&json!({"hourly":{
            "time":[null, -1, true, 3600.5, "x"],
            "temperature_2m":[0.005, -0.015, true, 5],
            "precipitation":[1.25]
        }, "elevation": -2.5, "utc_offset_seconds": 3600}))
        .unwrap();
        assert_eq!(rec.times, [-1, 1, 3600]);
        assert_eq!((rec.z_cell, rec.off), (-2, 3600));
        let first = rec.rows[0];
        assert_eq!((first[F_HOUR], first[F_MONTH]), (0, 12));
        assert_eq!((first[F_T2M], first[F_PRECIP]), (0, 125));
        assert_eq!(rec.rows[1][F_T2M], -2);
        assert_eq!(rec.rows[2][F_T2M], MISSING);
        assert_eq!(rec.rows[1][F_PRECIP], MISSING);
        assert_eq!(hour_index(&[0, 3600, 0], 3599.5), 2);
    }

    #[test]
    fn local_windows_share_the_captured_hour() {
        let request = Request::new(1.01, 2.01, 3599.5, false, true);
        assert_eq!(request.hours(), (26, 8));
        assert_eq!(request.url(), hourly_url(1., 2., 26, 8));
        let stamps: Vec<_> = (-25..8).map(|h| h * 3600).collect();
        let mut om = json!({"elevation":0, "hourly":{
            "time":stamps, "temperature_2m": vec![5;33], "precipitation": vec![0;33]
        }});
        let data = request.parse(&om).unwrap();
        let both = data.window(true);
        let single = data.window(false);
        assert_eq!(both.times, &stamps[..32]);
        assert_eq!(single.times, &stamps[1..32]);
        assert_eq!(single.rows.as_ptr(), both.rows[1..].as_ptr());
        om["hourly"]["precipitation"][0] = Value::Null;
        assert_eq!(
            request.parse(&om).unwrap_err(),
            "snow: missing hourly temperature or precipitation"
        );
        om["hourly"]["time"][25] = json!(-3600);
        assert_eq!(request.parse(&om).unwrap_err(), INCOMPLETE);
    }

    #[test]
    fn a_response_that_starts_after_the_requested_hour_is_refused() {
        let request = Request::new(1., 2., 7200., false, false);
        let from = |first: i64| {
            json!({"elevation":0, "hourly":{"time":[first, first + 3600], "temperature_2m":[5, 5]}})
        };
        assert!(request.parse(&from(7200)).is_ok());
        for om in [from(10800), json!({"hourly":{"time":[]}})] {
            assert_eq!(request.parse(&om).unwrap_err(), "snow: no hourly data for this hour");
        }
    }

    #[test]
    fn reject_unrepresentable_or_oversized_hourly_data() {
        assert!(records(&json!({"hourly":{"time":[0],"temperature_2m":[1e100]}})).is_err());
        assert!(records(&json!({"hourly":{"time":[1e100]}})).is_err());
        assert!(records(&json!({"hourly":{"time":vec![0;MAX_HOURS+1]}})).is_err());
    }
}
