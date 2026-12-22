//! Open-Meteo request parameters and weather.v1 responses. Fetching and
//! request coalescing belong to the service. No network or clock is used here.
#[path = "core.rs"]
mod core;

pub use self::core::{distance_m, due, Point};
use self::core::{py_round, Atmosphere, Current, History, Requests};
use serde_json::{json, Value};
use std::sync::LazyLock;

pub const CREDIT: &str = "Weather data by Open-Meteo.com";
const CLOUDS: Atmosphere = Atmosphere {
    lapse: 0.0065,
    lcl: 125.,
    mid_base: 3000.,
    base_min: 200.,
    base_max: 6000.,
    fog_visibility: 800.,
};
static REQUEST: LazyLock<Requests> = LazyLock::new(|| Requests {
    api: "https://api.open-meteo.com/v1/forecast".into(),
    current: concat!(
        "temperature_2m,dew_point_2m,relative_humidity_2m,is_day,precipitation,rain,",
        "showers,snowfall,weather_code,cloud_cover,cloud_cover_low,cloud_cover_mid,",
        "cloud_cover_high,surface_pressure,wind_speed_10m,wind_direction_10m,wind_gusts_10m,",
        "visibility,cape,lightning_potential"
    )
    .into(),
    hourly: "wind_speed_700hPa,wind_direction_700hPa".into(),
    hist: "rain,showers,et0_fao_evapotranspiration".into(),
    snow: concat!(
        "temperature_2m,dew_point_2m,wet_bulb_temperature_2m,precipitation,",
        "snowfall_water_equivalent,wind_speed_10m,shortwave_radiation,soil_temperature_0cm,",
        "freezing_level_height,snow_depth,relative_humidity_2m,cloud_cover"
    )
    .into(),
    hours: 24,
});

pub fn cell(lat: f64, lon: f64) -> Point {
    core::cell((lat, lon), 0.1)
}

pub fn url(lat: f64, lon: f64, history: bool) -> String {
    REQUEST.current_url((lat, lon), history)
}

pub fn hourly_url(lat: f64, lon: f64, past_hours: i64, forecast_hours: i64) -> String {
    REQUEST.hourly_url((lat, lon), past_hours, forecast_hours)
}

pub fn cloud_base(t: f64, td: f64, low: f64, mid: f64, elev: f64) -> Point {
    CLOUDS.cloud_base(t, td, low, mid, elev)
}

// Only wind aloft, the next-hour test and UTC offsets use Python's
// isinstance(value, int) convention, under which bool counts as an integer.
pub(super) fn numeric(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .or_else(|| value.as_bool().map(|b| u8::from(b) as f64))
}

pub(super) fn integer(value: f64) -> Result<i64, String> {
    if !(-9223372036854775808.0..9223372036854775808.0).contains(&value) {
        return Err("weather integer out of range".into());
    }
    Ok(value as i64)
}

fn amount(value: &Value) -> Result<f64, String> {
    let mm = value.as_f64().unwrap_or_default();
    if !(mm * 1000.).is_finite() {
        return Err("weather amount out of range".into());
    }
    Ok(mm)
}

#[derive(Default)]
struct Hours {
    wind_index: usize,
    completed: History,
    next_et0: Option<f64>,
}

impl Hours {
    // Scan once. Hourly amounts describe the hour *before* each timestamp.
    // Wind uses the last eligible row and current ET0 the first future row.
    fn read(hourly: &Value, now: f64, include: bool) -> Result<Self, String> {
        let mut out = Self::default();
        let Some(times) = hourly["time"].as_array() else {
            return Ok(out);
        };
        let rain = &hourly["rain"];
        let showers = &hourly["showers"];
        let et0 = &hourly["et0_fao_evapotranspiration"];
        let collect = include && rain.is_array();
        let mut next = None;
        for (i, t) in times.iter().enumerate() {
            if let Some(stamp) = t.as_f64().filter(|&stamp| stamp <= now) {
                out.wind_index = i;
                if collect {
                    if out.completed.t0.is_none() {
                        integer(stamp)?
                            .checked_sub(3600)
                            .ok_or("weather time out of range")?;
                    }
                    out.completed.add(
                        stamp,
                        amount(&rain[i])?,
                        amount(&showers[i])?,
                        amount(&et0[i])?,
                    );
                }
            } else if collect && next.is_none() && numeric(t).is_some_and(|stamp| stamp > now) {
                next = Some(i);
            }
        }
        if out.completed.t0.is_some() {
            if let Some(i) = next.filter(|&i| numeric(&et0[i]).is_some()) {
                out.next_et0 = Some(amount(&et0[i])?);
            }
        }
        Ok(out)
    }

    fn history(&self) -> Option<Value> {
        self.completed.t0.map(|t0| {
            json!({
                "t0": t0, "rain": self.completed.rain, "et0": self.completed.et0,
            })
        })
    }
}

pub fn history(hourly: &Value, now: f64) -> Result<Option<Value>, String> {
    Ok(Hours::read(hourly, now, true)?.history())
}

fn block<'a>(response: &'a Value, key: &str) -> Result<&'a Value, String> {
    match &response[key] {
        v @ Value::Object(_) => Ok(v),
        Value::Null | Value::Bool(false) => Ok(&Value::Null),
        Value::String(s) if s.is_empty() => Ok(&Value::Null),
        Value::Array(a) if a.is_empty() => Ok(&Value::Null),
        v if v.as_f64() == Some(0.) => Ok(&Value::Null),
        _ => Err(format!("invalid weather {key} block")),
    }
}

/// Report the requested cache cell, falling back to the response grid point
/// independently for each omitted coordinate.
pub fn derive(om: &Value, lat: Option<f64>, lon: Option<f64>) -> Result<Value, String> {
    if !om.is_object() {
        return Err("invalid weather response".into());
    }
    let cur = block(om, "current")?;
    let hourly = block(om, "hourly")?;
    let value = |k: &str| cur[k].as_f64().unwrap_or_default();
    let wind = value("wind_speed_10m");
    let c = Current {
        interval: value("interval"),
        rain: value("rain"),
        showers: value("showers"),
        snowfall: value("snowfall"),
        precipitation: value("precipitation"),
        temperature: cur["temperature_2m"].as_f64().unwrap_or(15.),
        dew: cur["dew_point_2m"].as_f64().unwrap_or(15.),
        low: value("cloud_cover_low"),
        mid: value("cloud_cover_mid"),
        elev: om["elevation"].as_f64().unwrap_or_default(),
        visibility: cur["visibility"].as_f64(),
        wind,
        gust: cur["wind_gusts_10m"].as_f64().unwrap_or(wind),
    };
    let code = integer(value("weather_code"))?;
    let floor = match code {
        51..=57 => Some((0.3, 0.)),
        61..=67 | 80..=82 => Some((1., 0.)),
        71..=77 | 85..=86 => Some((0., 0.5)),
        95..=99 => Some((4., 0.)),
        _ => None,
    };
    let fog = matches!(code, 45 | 48);
    let d = CLOUDS.derive(&c, floor, fog);
    let lat = lat.or_else(|| om["latitude"].as_f64()).unwrap_or_default();
    let lon = lon.or_else(|| om["longitude"].as_f64()).unwrap_or_default();
    if ![lat, lon, d.rain, d.snow, d.sl_temp, d.base, d.agl]
        .iter()
        .all(|x| x.is_finite())
    {
        return Err("non-finite weather result".into());
    }
    let t = integer(value("time"))?;
    let mut msg = json!({
        "type": "weather", "v": 1, "t": t, "lat": lat, "lon": lon,
        "code": code, "isDay": cur["is_day"].as_f64().unwrap_or(1.) != 0.,
        "cover": {"total": value("cloud_cover"), "low": c.low, "mid": c.mid, "high": value("cloud_cover_high")},
        "baseM": d.base, "baseAglM": d.agl,
        "rainMmH": d.rain, "snowCmH": d.snow,
        "visM": d.visibility, "fog": fog, "thunder": code >= 95,
        "wind": {"ms": wind, "fromDeg": value("wind_direction_10m"), "gustMs": d.gust},
        "tempC": c.temperature, "dewC": c.dew, "elevM": c.elev, "slTempC": d.sl_temp,
        "pressureHpa": cur["surface_pressure"].as_f64().unwrap_or(1013.25),
        "capeJkg": py_round(value("cape"), 1), "credit": CREDIT
    });
    if let Some(lpi) = cur["lightning_potential"].as_f64() {
        msg["lpi"] = py_round(lpi, 2).into();
    }
    let hours = Hours::read(hourly, t as f64, t != 0)?;
    let k = hours.wind_index;
    if let (Some(speed), Some(direction)) = (
        numeric(&hourly["wind_speed_700hPa"][k]),
        numeric(&hourly["wind_direction_700hPa"][k]),
    ) {
        msg["aloft"] = json!({"ms": speed, "fromDeg": direction});
    }
    if let Some(hist) = hours.history() {
        msg["hist"] = hist;
        msg["et0Umh"] = hours.completed.current_et0(hours.next_et0).into();
    }
    let offset = &om["utc_offset_seconds"];
    if offset.is_i64() || offset.is_u64() || offset.is_boolean() {
        msg["utcOffsetS"] = offset.clone();
    }
    if let Some(tz) = om["timezone"].as_str() {
        msg["tz"] = tz.into();
    }
    Ok(msg)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hourly_wind_uses_last_observation_and_et0_uses_next() {
        let hourly = json!({
            "time": [true, 3600, 7200, 10800],
            "rain": [1, 0.0005, 600],
            "showers": [0, 0.0005, 1],
            "et0_fao_evapotranspiration": [0, -1, 0.0015, 0.31],
            "wind_speed_700hPa": [3, 2, 1],
            "wind_direction_700hPa": [50, 70, 90]
        });
        let mut om = json!({"hourly": hourly, "current":{"time":7200}});
        let msg = derive(&om, None, None).unwrap();
        assert_eq!(msg["hist"], json!({"t0":0, "rain":[0,500000], "et0":[0,2]}));
        assert_eq!(msg["aloft"], json!({"ms":1.0, "fromDeg":90.0}));
        assert_eq!(msg["et0Umh"], 310);
        om["hourly"]["et0_fao_evapotranspiration"][3] = Value::Null;
        assert_eq!(derive(&om, None, None).unwrap()["et0Umh"], 2);
        assert!(history(&hourly, 3599.).unwrap().is_none());
    }

    #[test]
    fn grid_override_precipitation_and_optional_fields() {
        let om = json!({
            "latitude": 3.25, "longitude": -21.5, "utc_offset_seconds": -3600,
            "timezone": "Atlantic/Azores", "elevation": 200,
            "current": {
                "weather_code": 95, "cape": 20.25, "lightning_potential": 2.625,
                "interval": 0, "precipitation": 1.5, "wind_speed_10m": 5,
                "wind_gusts_10m": 2, "temperature_2m": 20, "dew_point_2m": 18,
                "cloud_cover_mid": 75, "cloud_cover_low": 10
            }
        });
        let msg = derive(&om, Some(3.1), None).unwrap();
        assert_eq!(
            (msg["lat"].as_f64(), msg["lon"].as_f64()),
            (Some(3.1), Some(-21.5))
        );
        assert_eq!(msg["baseM"], 3000.);
        assert_eq!(msg["slTempC"], 21.3);
        assert_eq!(msg["rainMmH"], 6.);
        assert_eq!(msg["wind"]["gustMs"], 5.);
        assert_eq!(msg["capeJkg"], 20.2);
        assert_eq!(msg["lpi"], 2.62);
        assert_eq!(msg["utcOffsetS"], -3600);
        assert_eq!(msg["tz"], om["timezone"]);
        assert_eq!(msg["credit"], CREDIT);
    }

    #[test]
    fn fog_and_missing_observations() {
        let msg = derive(
            &json!({"current":{"weather_code":48, "temperature_2m": false}}),
            None,
            None,
        )
        .unwrap();
        assert_eq!(msg["visM"], 800.);
        assert_eq!(msg["tempC"], 15.);
        for key in ["hist", "et0Umh", "lpi", "tz", "aloft"] {
            assert!(msg.get(key).is_none());
        }
        let msg = derive(&json!({}), None, None).unwrap();
        assert_eq!(msg.get("visM"), Some(&Value::Null));
        assert!(derive(&json!({"current": "bad"}), None, None).is_err());
        assert!(derive(&json!({"current": {"rain": 1e308}}), None, None).is_err());
    }

    #[test]
    fn current_history_and_snow_are_distinct_requests() {
        assert!(url(0., -3.125, false).starts_with(
            "https://api.open-meteo.com/v1/forecast?latitude=0.0000&longitude=-3.1250&current="
        ));
        assert!(!url(0., 0., false).contains("past_hours="));
        let puddles = url(0., 0., true);
        assert!(puddles.contains(
            "wind_direction_700hPa,rain,showers,et0_fao_evapotranspiration&forecast_hours=1"
        ));
        assert!(puddles.ends_with("&past_hours=24"));
        let snow = hourly_url(0., 0., 240, 6);
        assert!(snow.contains(",snowfall_water_equivalent,"));
        assert!(snow.contains("&past_hours=240&forecast_hours=6&wind_speed_unit=ms"));
        assert!(!snow.contains("&current="));
    }
}
