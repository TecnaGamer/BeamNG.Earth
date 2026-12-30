//! Read an Open-Meteo response once, build the weather message in key
//! order, and leave transport and shared fetches to the server.
mod core;
use crate::roadnet::pyfloat::py_round;
use core::{Atmosphere, Current, History, Point, Requests};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn field<'py>(py: Python<'py>, key: &str) -> Bound<'py, PyString> {
    macro_rules! names{
        ($($name:literal),+) => {match key{$($name=>intern!(py,$name).clone(),)+ _=>PyString::new(py,key)}}
    }
    names!(
        "interval",
        "time",
        "rain",
        "showers",
        "snowfall",
        "precipitation",
        "temperature_2m",
        "dew_point_2m",
        "weather_code",
        "visibility",
        "cloud_cover",
        "cloud_cover_low",
        "cloud_cover_mid",
        "cloud_cover_high",
        "wind_speed_10m",
        "wind_direction_10m",
        "wind_gusts_10m",
        "elevation",
        "lightning_potential",
        "surface_pressure",
        "cape",
        "current",
        "hourly",
        "is_day",
        "latitude",
        "longitude",
        "wind_speed_700hPa",
        "wind_direction_700hPa",
        "et0_fao_evapotranspiration"
    )
}

fn block<'py>(d: &Dict<'py>, k: &str) -> PyResult<Dict<'py>> {
    if let Some(v) = d.get_item(field(d.py(), k))? {
        if v.is_truthy()? {
            return Ok(v.cast_into::<PyDict>()?);
        }
    }
    Ok(PyDict::new(d.py()))
}
fn series<'py>(d: &Dict<'py>, key: &str) -> PyResult<Option<List<'py>>> {
    Ok(d.get_item(field(d.py(), key))?
        .and_then(|v| v.cast_into::<PyList>().ok()))
}

fn number(v: &Obj<'_>, allow_bool: bool) -> PyResult<Option<f64>> {
    if v.is_instance_of::<PyFloat>()
        || (v.is_instance_of::<PyInt>() && (allow_bool || !v.is_instance_of::<PyBool>()))
    {
        Ok(Some(v.extract()?))
    } else {
        Ok(None)
    }
}
fn finite(n: Option<f64>) -> Option<f64> {
    n.filter(|v| v.is_finite())
}
fn read(d: &Dict<'_>, key: &str) -> PyResult<Option<f64>> {
    match d.get_item(field(d.py(), key))? {
        Some(v) => number(&v, false),
        None => Ok(None),
    }
}
fn sample(values: &Option<List<'_>>, k: usize, allow_bool: bool) -> PyResult<Option<f64>> {
    match values {
        Some(row) if k < row.len() => number(&row.get_item(k)?, allow_bool),
        _ => Ok(None),
    }
}
fn coordinate(given: Option<&Obj<'_>>, d: &Dict<'_>, key: &str) -> PyResult<f64> {
    match given {
        Some(v) => v.py().get_type::<PyFloat>().call1((v,))?.extract(),
        None => Ok(finite(read(d, key)?).unwrap_or(0.)),
    }
}
fn history_row<'py>(py: Python<'py>, h: History) -> PyResult<Option<Dict<'py>>> {
    let Some(first) = h.t0 else { return Ok(None) };
    let d = PyDict::new(py);
    d.set_item(intern!(py, "t0"), first)?;
    d.set_item(intern!(py, "rain"), h.rain)?;
    d.set_item(intern!(py, "et0"), h.et0)?;
    Ok(Some(d))
}

#[derive(Default)]
struct Hours {
    index: usize,
    history: History,
    next_et0: Option<f64>,
}

fn hours(d: &Dict<'_>, now: f64, include_history: bool) -> PyResult<Hours> {
    let mut out = Hours::default();
    let Some(times) = series(d, "time")? else {
        return Ok(out);
    };
    let rain = series(d, "rain")?;
    let collect = include_history && rain.is_some();
    let showers = series(d, "showers")?;
    let et0 = series(d, "et0_fao_evapotranspiration")?;
    let mut next = None;
    for (k, t) in times.iter().enumerate() {
        let Some(stamp) = number(&t, true)? else {
            continue;
        };
        if stamp <= now && !t.is_instance_of::<PyBool>() {
            out.index = k;
            if collect {
                if !stamp.is_finite() {
                    return Err(PyOverflowError::new_err(
                        "cannot convert float infinity to integer",
                    ));
                }
                let value = |v: &Option<List<'_>>| -> PyResult<f64> {
                    let n = finite(sample(v, k, false)?).unwrap_or(0.);
                    if !(n * 1000.).is_finite() {
                        return Err(PyOverflowError::new_err(
                            "cannot convert float infinity to integer",
                        ));
                    }
                    Ok(n)
                };
                out.history
                    .add(stamp, value(&rain)?, value(&showers)?, value(&et0)?);
            }
        }
        if next.is_none() && stamp > now {
            next = Some(k);
        }
    }
    if collect && out.history.t0.is_some() {
        if let Some(k) = next {
            if sample(&et0, k, true)?.is_some() {
                out.next_et0 = Some(finite(sample(&et0, k, false)?).unwrap_or(0.));
            }
        }
    }
    Ok(out)
}

#[pyclass(frozen, module = "earthfast")]
struct WeatherDerive {
    model: Atmosphere,
    requests: Requests,
    credit: String,
    version: i64,
    step: f64,
    floors: Vec<(Vec<i64>, f64, f64)>,
    fog: Vec<i64>,
}

#[pymethods]
impl WeatherDerive {
    #[new]
    fn new(
        api: String,
        current: String,
        hourly: String,
        hist: String,
        snow: String,
        hours: i64,
        version: i64,
        credit: String,
        step: f64,
        atmosphere: (f64, f64, f64, f64, f64, f64),
        fog: Vec<i64>,
        floors: Vec<(Vec<i64>, f64, f64)>,
    ) -> Self {
        let (lapse, lcl, mid_base, base_min, base_max, fog_visibility) = atmosphere;
        let model = Atmosphere {
            lapse,
            lcl,
            mid_base,
            base_min,
            base_max,
            fog_visibility,
        };
        let requests = Requests {
            api,
            current,
            hourly,
            hist,
            snow,
            hours,
        };
        Self {
            model,
            requests,
            credit,
            version,
            step,
            floors,
            fog,
        }
    }
    fn url(&self, lat: f64, lon: f64, history: bool) -> String {
        self.requests.current_url((lat, lon), history)
    }
    fn hourly_url(&self, lat: f64, lon: f64, past_hours: i64, forecast_hours: i64) -> String {
        self.requests
            .hourly_url((lat, lon), past_hours, forecast_hours)
    }
    fn cell(&self, lat: f64, lon: f64) -> PyResult<Point> {
        if lat.is_nan() || lon.is_nan() {
            return Err(PyValueError::new_err("cannot convert float NaN to integer"));
        }
        if !lat.is_finite() || !lon.is_finite() {
            return Err(PyOverflowError::new_err(
                "cannot convert float infinity to integer",
            ));
        }
        Ok(core::cell((lat, lon), self.step))
    }
    fn distance_m(&self, lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
        core::distance_m((lat1, lon1), (lat2, lon2))
    }
    fn due(
        &self,
        inflight: bool,
        retry_at: f64,
        last: Option<(f64, f64, f64)>,
        lat: f64,
        lon: f64,
        now: f64,
        refresh: f64,
        refetch: f64,
    ) -> bool {
        core::due(inflight, retry_at, last, (lat, lon), now, refresh, refetch)
    }
    fn cloud_base(&self, t: f64, td: f64, low: f64, mid: f64, elev: f64) -> Point {
        self.model.cloud_base(t, td, low, mid, elev)
    }

    fn history<'py>(&self, hourly: &Obj<'py>, now: f64) -> PyResult<Option<Dict<'py>>> {
        let Ok(d) = hourly.cast::<PyDict>() else {
            return Ok(None);
        };
        history_row(d.py(), hours(d, now, true)?.history)
    }

    #[pyo3(signature=(om,lat=None,lon=None))]
    fn derive<'py>(
        &self,
        om: &Dict<'py>,
        lat: Option<&Obj<'py>>,
        lon: Option<&Obj<'py>>,
    ) -> PyResult<Dict<'py>> {
        let py = om.py();
        let cur = block(om, "current")?;
        let f = |key: &str, default: f64| -> PyResult<f64> {
            Ok(finite(read(&cur, key)?).unwrap_or(default))
        };
        let wind = f("wind_speed_10m", 0.)?;
        let c = Current {
            interval: f("interval", 900.)?,
            rain: f("rain", 0.)?,
            showers: f("showers", 0.)?,
            snowfall: f("snowfall", 0.)?,
            precipitation: f("precipitation", 0.)?,
            temperature: f("temperature_2m", 15.)?,
            dew: f("dew_point_2m", 15.)?,
            low: f("cloud_cover_low", 0.)?,
            mid: f("cloud_cover_mid", 0.)?,
            elev: finite(read(om, "elevation")?).unwrap_or(0.),
            visibility: read(&cur, "visibility")?.map(|v| if v.is_finite() { v } else { 0. }),
            wind,
            gust: f("wind_gusts_10m", wind)?,
        };
        let code = f("weather_code", 0.)? as i64;
        let now = f("time", 0.)? as i64;
        let fog = self.fog.contains(&code);
        let floor = self
            .floors
            .iter()
            .find(|(codes, _, _)| codes.contains(&code))
            .map(|(_, r, s)| (*r, *s));
        let derived = self.model.derive(&c, floor, fog);
        let cover = PyDict::new(py);
        cover.set_item(intern!(py, "total"), f("cloud_cover", 0.)?)?;
        cover.set_item(intern!(py, "low"), c.low)?;
        cover.set_item(intern!(py, "mid"), c.mid)?;
        cover.set_item(intern!(py, "high"), f("cloud_cover_high", 0.)?)?;
        let wind = PyDict::new(py);
        wind.set_item(intern!(py, "ms"), c.wind)?;
        wind.set_item(intern!(py, "fromDeg"), f("wind_direction_10m", 0.)?)?;
        wind.set_item(intern!(py, "gustMs"), derived.gust)?;
        let msg = PyDict::new(py);
        msg.set_item(intern!(py, "type"), "weather")?;
        msg.set_item(intern!(py, "v"), self.version)?;
        msg.set_item(intern!(py, "t"), now)?;
        msg.set_item(intern!(py, "lat"), coordinate(lat, om, "latitude")?)?;
        msg.set_item(intern!(py, "lon"), coordinate(lon, om, "longitude")?)?;
        msg.set_item(intern!(py, "code"), code)?;
        msg.set_item(intern!(py, "isDay"), f("is_day", 1.)? != 0.)?;
        msg.set_item(intern!(py, "cover"), cover)?;
        msg.set_item(intern!(py, "baseM"), derived.base)?;
        msg.set_item(intern!(py, "baseAglM"), derived.agl)?;
        msg.set_item(intern!(py, "rainMmH"), derived.rain)?;
        msg.set_item(intern!(py, "snowCmH"), derived.snow)?;
        msg.set_item(intern!(py, "visM"), derived.visibility)?;
        msg.set_item(intern!(py, "fog"), fog)?;
        msg.set_item(intern!(py, "thunder"), code >= 95)?;
        msg.set_item(intern!(py, "wind"), wind)?;
        msg.set_item(intern!(py, "tempC"), c.temperature)?;
        msg.set_item(intern!(py, "dewC"), c.dew)?;
        msg.set_item(intern!(py, "elevM"), c.elev)?;
        msg.set_item(intern!(py, "slTempC"), derived.sl_temp)?;
        msg.set_item(intern!(py, "pressureHpa"), f("surface_pressure", 1013.25)?)?;
        msg.set_item(intern!(py, "capeJkg"), py_round(f("cape", 0.)?, 1))?;
        msg.set_item(intern!(py, "credit"), &self.credit)?;
        if let Some(v) = finite(read(&cur, "lightning_potential")?) {
            msg.set_item(intern!(py, "lpi"), py_round(v, 2))?;
        }
        let hourly = block(om, "hourly")?;
        let h = hours(&hourly, now as f64, now != 0)?;
        if let (Some(speed), Some(bearing)) = (
            sample(&series(&hourly, "wind_speed_700hPa")?, h.index, true)?,
            sample(&series(&hourly, "wind_direction_700hPa")?, h.index, true)?,
        ) {
            let aloft = PyDict::new(py);
            aloft.set_item(intern!(py, "ms"), speed)?;
            aloft.set_item(intern!(py, "fromDeg"), bearing)?;
            msg.set_item(intern!(py, "aloft"), aloft)?;
        }
        let et0 = h.history.current_et0(h.next_et0);
        if let Some(hist) = history_row(py, h.history)? {
            msg.set_item(intern!(py, "hist"), hist)?;
            msg.set_item(intern!(py, "et0Umh"), et0)?;
        }
        if let Some(offset) = om
            .get_item("utc_offset_seconds")?
            .filter(|x| x.is_instance_of::<PyInt>())
        {
            msg.set_item(intern!(py, "utcOffsetS"), offset)?;
        }
        if let Some(tz) = om
            .get_item("timezone")?
            .filter(|x| x.is_instance_of::<PyString>())
        {
            msg.set_item(intern!(py, "tz"), tz)?;
        }
        Ok(msg)
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WEATHER_DERIVE_ABI", 1)?;
    m.add_class::<WeatherDerive>()
}
