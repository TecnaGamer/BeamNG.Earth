//! Typed directory batches live in Rust from ingest through the atomic catalogue swap.
use ::radio::{
    db::{
        self,
        build::{GardenChannel, MountProbe, Town},
    },
    horizon::Horizon,
    propagation::{Position, Sun},
    region::Region,
    sources::{
        self, fcc, icecast, iheart, nwr, nws, radiogarden, rb, streamtheworld, tunein, wikidata,
        Coordinates,
    },
    text::clean,
    tuner::{Band, Pose, Tick, Tuner},
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use serde_json::{json, Value};
use std::{collections::BTreeMap, sync::Arc};

fn invalid(e: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(e.to_string())
}
fn pos(lat: f64, lon: f64) -> PyResult<Position> {
    Position::new(lat, lon).ok_or_else(|| invalid("invalid position"))
}
fn region(name: &str) -> PyResult<Region> {
    match name {
        "americas" => Ok(Region::Americas),
        "world" => Ok(Region::World),
        "japan" => Ok(Region::Japan),
        _ => Err(invalid("invalid region")),
    }
}
fn band(name: &str) -> PyResult<Band> {
    match name {
        "FM1" => Ok(Band::Fm1),
        "FM2" => Ok(Band::Fm2),
        "AM" => Ok(Band::Am),
        "WB" => Ok(Band::Wb),
        _ => Err(invalid("invalid band")),
    }
}
const BANDS: [Band; 4] = [Band::Fm1, Band::Fm2, Band::Am, Band::Wb];
fn name(b: Band) -> &'static str {
    match b {
        Band::Fm1 => "FM1",
        Band::Fm2 => "FM2",
        Band::Am => "AM",
        Band::Wb => "WB",
    }
}
// The wire uses MHz for FM/WB and kHz for AM.
fn scale(b: Band) -> f64 {
    if b == Band::Am {
        1.0
    } else {
        1000.0
    }
}

enum Rows {
    Rb(Vec<rb::Station>),
    Fcc(Vec<fcc::Licence>),
    Wd(Vec<wikidata::Station>),
    Yp(Vec<icecast::Station>),
    Nwr(Vec<nwr::Transmitter>),
    Iheart(Vec<iheart::Station>),
    Tunein(Vec<tunein::Station>),
    Places(Vec<radiogarden::Place>),
    Channels(String, Vec<radiogarden::Channel>),
    Mount(String, String, sources::Band, streamtheworld::Probe),
}
#[pyclass(frozen)]
struct RadioRows(Rows);

macro_rules! parser {
    ($name:ident, $kind:ident, $parse:path) => {
        #[pyfunction]
        fn $name(py: Python<'_>, body: &[u8]) -> PyResult<RadioRows> {
            py.detach(|| $parse(body))
                .map(|v| RadioRows(Rows::$kind(v)))
                .map_err(invalid)
        }
    };
}
parser!(radio_parse_rb, Rb, rb::parse);
parser!(radio_parse_wd, Wd, wikidata::parse);
parser!(radio_parse_yp, Yp, icecast::parse);
parser!(radio_parse_nwr, Nwr, nwr::parse);
parser!(radio_parse_iheart, Iheart, iheart::parse);
parser!(radio_parse_tunein, Tunein, tunein::parse);
parser!(radio_parse_places, Places, radiogarden::parse_places);
#[pyfunction]
fn radio_parse_fcc(py: Python<'_>, body: &[u8], am: bool) -> PyResult<RadioRows> {
    py.detach(|| {
        fcc::parse(
            body,
            if am {
                sources::Band::Am
            } else {
                sources::Band::Fm
            },
        )
    })
    .map(|v| RadioRows(Rows::Fcc(v)))
    .map_err(invalid)
}
#[pyfunction]
fn radio_parse_channels(body: &[u8], place: String) -> PyResult<RadioRows> {
    Ok(RadioRows(Rows::Channels(
        place,
        radiogarden::parse_channels(body).map_err(invalid)?,
    )))
}
#[pyfunction]
fn radio_parse_mount(body: &[u8], mount: String, call: String, am: bool) -> PyResult<RadioRows> {
    Ok(RadioRows(Rows::Mount(
        mount,
        call,
        if am {
            sources::Band::Am
        } else {
            sources::Band::Fm
        },
        streamtheworld::parse(body).map_err(invalid)?,
    )))
}
#[pyfunction]
fn radio_load_yp_index(py: Python<'_>, body: &[u8]) -> PyResult<RadioRows> {
    type Record = (String, String, String, String, Option<u32>);
    if body.len() > 32 << 20 {
        return Err(invalid("oversize Icecast index"));
    }
    py.detach(|| {
        let rows: Vec<Record> = serde_json::from_slice(body).map_err(invalid)?;
        if rows.len() > db::build::MAX_INPUT_ROWS {
            return Err(invalid("too many Icecast rows"));
        }
        Ok(RadioRows(Rows::Yp(
            rows.into_iter()
                .filter_map(|(name, url, genre, mime, rate)| {
                    Some(icecast::Station {
                        server_name: clean(&name, 64),
                        listen_url: ::radio::urlrule::StreamUrl::parse(&url).ok()?.to_string(),
                        genre: clean(&genre, 64),
                        server_type: clean(&mime, 64),
                        bitrate_kbps: rate,
                    })
                })
                .collect(),
        )))
    })
}

#[pyfunction]
fn radio_parse_nws(body: &[u8], forecast: bool) -> PyResult<String> {
    let v: Vec<_> = if forecast {
        nws::parse_forecast(body)
            .map_err(invalid)?
            .into_iter()
            .map(|p| json!({"name":p.name,"forecast":p.forecast}))
            .collect()
    } else {
        nws::parse_alerts(body).map_err(invalid)?.into_iter()
            .map(|a| json!({"event":a.event,"severity":a.severity,"headline":a.headline,"description":a.description})).collect()
    };
    Ok(json!(v).to_string())
}
#[pymethods]
impl RadioRows {
    /// A compact parsed YP index. Keep the fields S8 uses; the raw XML stays in a separate cache.
    fn yp_index<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let Rows::Yp(rows) = &self.0 else {
            return Err(invalid("not Icecast rows"));
        };
        let bytes = py
            .detach(|| {
                let fields: Vec<_> = rows
                    .iter()
                    .map(|r| {
                        (
                            &r.server_name,
                            &r.listen_url,
                            &r.genre,
                            &r.server_type,
                            r.bitrate_kbps,
                        )
                    })
                    .collect();
                serde_json::to_vec(&fields)
            })
            .map_err(invalid)?;
        Ok(PyBytes::new(py, &bytes))
    }

    fn has_local_rb(&self, lat: f64, lon: f64) -> PyResult<bool> {
        let centre = pos(lat, lon)?;
        Ok(
            matches!(&self.0, Rows::Rb(rows) if rows.iter().any(|r|r.coordinates
            .and_then(|c|Position::new(c.lat,c.lon)).is_some_and(|p|centre.distance_km(p)<=230.0))),
        )
    }

    fn nearby(&self, lat: f64, lon: f64) -> PyResult<Vec<(String, String)>> {
        let centre = pos(lat, lon)?;
        let mut out = Vec::new();
        let mut add = |c: Coordinates, id: &str, label: &str| {
            if let Some(p) = Position::new(c.lat, c.lon) {
                let km = centre.distance_km(p);
                if km <= 230.0 {
                    out.push((km, id.to_owned(), label.to_owned()));
                }
            }
        };
        match &self.0 {
            Rows::Places(rows) => {
                for p in rows {
                    add(p.coordinates, &p.id, &p.title);
                }
            }
            Rows::Fcc(rows) => {
                for p in rows {
                    add(p.coordinates, &p.call, &p.city);
                }
            }
            _ => (),
        }
        out.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
        Ok(out
            .into_iter()
            .take(8)
            .map(|(_, id, label)| (id, label))
            .collect())
    }
}

#[pyclass(frozen)]
struct RadioDb(Arc<db::RadioDb>, Region);
#[pymethods]
impl RadioDb {
    fn dump<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let bytes = py
            .detach(|| serde_json::to_vec(self.0.as_ref()))
            .map_err(invalid)?;
        Ok(PyBytes::new(py, &bytes))
    }
}
#[pyfunction]
fn radio_load_db(py: Python<'_>, body: &[u8], area: &str) -> PyResult<RadioDb> {
    Ok(RadioDb(
        Arc::new(
            py.detach(|| db::RadioDb::from_cache(body))
                .ok_or_else(|| invalid("invalid cached radio DB"))?,
        ),
        region(area)?,
    ))
}

type TownRow = (String, f64, f64, u32);
#[pyfunction]
fn radio_build_db(
    py: Python<'_>,
    batches: Vec<Py<RadioRows>>,
    lat: f64,
    lon: f64,
    area: &str,
    towns: Vec<TownRow>,
    night: bool,
) -> PyResult<RadioDb> {
    let region = region(area)?;
    if batches.len() > 64 || towns.len() > 400 {
        return Err(invalid("too many radio inputs"));
    }
    let refs: Vec<_> = batches.iter().map(|b| &b.get().0).collect();
    py.detach(|| {
        let (mut rb, mut fcc, mut wd, mut yp, mut nwr, mut ih, mut ti) = (
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
        );
        let mut garden = Vec::new();
        let mut mounts = Vec::new();
        let places: BTreeMap<_, _> = refs
            .iter()
            .filter_map(|r| match r {
                Rows::Places(v) => Some(v),
                _ => None,
            })
            .flatten()
            .map(|p| (p.id.as_str(), p))
            .collect();
        let centre = pos(lat, lon)?;
        let within = |c: Coordinates, km: f64| {
            Position::new(c.lat, c.lon).is_some_and(|p| centre.distance_km(p) <= km)
        };
        let mut remaining = db::build::MAX_INPUT_ROWS - towns.len();
        macro_rules! local {
            ($dest:ident, $rows:expr, $keep:expr) => {{
                for item in $rows.iter().filter($keep) {
                    remaining = remaining
                        .checked_sub(1)
                        .ok_or_else(|| invalid("too many local rows"))?;
                    $dest.push(item.clone());
                }
            }};
        }
        macro_rules! append {
            ($dest:ident,$v:expr) => {{
                remaining = remaining
                    .checked_sub($v.len())
                    .ok_or_else(|| invalid("too many directory rows"))?;
                $dest.extend_from_slice($v);
            }};
        }
        for r in refs {
            match r {
                Rows::Rb(v) => local!(rb, v, |s| s.coordinates.is_none_or(|c| within(c, 230.0))),
                Rows::Fcc(v) => local!(fcc, v, |s| within(
                    s.coordinates,
                    if night && matches!(s.frequency, sources::Frequency::AmKhz(_)) {
                        1400.0
                    } else {
                        230.0
                    }
                )),
                Rows::Wd(v) => local!(wd, v, |s| within(s.coordinates, 230.0)),
                Rows::Yp(v) => append!(yp, v),
                Rows::Nwr(v) => local!(nwr, v, |s| within(s.coordinates, 230.0)),
                Rows::Iheart(v) => append!(ih, v),
                Rows::Tunein(v) => append!(ti, v),
                Rows::Channels(id, rows) => {
                    if let Some(&place) = places.get(id.as_str()) {
                        remaining = remaining
                            .checked_sub(rows.len())
                            .ok_or_else(|| invalid("too many channels"))?;
                        garden.extend(rows.iter().map(|channel| GardenChannel { place, channel }));
                    }
                }
                Rows::Mount(mount, call, band, probe) => mounts.push(MountProbe {
                    mount,
                    call,
                    band: *band,
                    probe,
                }),
                Rows::Places(_) => (),
            }
        }
        let towns: Vec<_> = towns
            .iter()
            .map(|(name, lat, lon, population)| Town {
                name,
                state: "",
                coordinates: Coordinates {
                    lat: *lat,
                    lon: *lon,
                },
                population: *population,
            })
            .collect();
        let input = db::BuildInputs {
            rb: &rb,
            fcc: &fcc,
            wikidata: &wd,
            icecast: &yp,
            nwr: &nwr,
            iheart: &ih,
            tunein: &ti,
            garden: &garden,
            mounts: &mounts,
            towns: &towns,
        };
        db::build_db(
            &input,
            Coordinates { lat, lon },
            region,
            db::build::MAX_STATIONS,
        )
        .map(|d| RadioDb(Arc::new(d), region))
        .map_err(invalid)
    })
}

#[pyclass(frozen)]
struct RadioHorizon(Horizon);
#[pyfunction]
fn radio_horizon(heights: Vec<f64>, dists: Vec<f64>, ant_m: f64) -> RadioHorizon {
    RadioHorizon(Horizon::from_dem(ant_m, &dists, &heights).unwrap_or_default())
}
/// Great-circle sample locations, with the receiver first and then 16 radial profiles.
#[pyfunction]
fn radio_horizon_points(lat: f64, lon: f64) -> PyResult<(Vec<f64>, Vec<f64>, Vec<f64>)> {
    pos(lat, lon)?;
    let phi = lat.to_radians();
    let (s, c) = (libm::sin(phi), libm::cos(phi));
    let distances: Vec<_> = (0..40)
        .map(|i| 100.0 * libm::pow(400.0, i as f64 / 39.0))
        .collect();
    let (mut lats, mut lons) = (vec![lat], vec![lon]);
    for dir in 0..16 {
        let bearing = dir as f64 * std::f64::consts::TAU / 16.0;
        for d in &distances {
            let (sd, cd) = (libm::sin(d / 6371008.8), libm::cos(d / 6371008.8));
            let y = libm::asin((s * cd + c * sd * libm::cos(bearing)).clamp(-1.0, 1.0));
            let x = libm::atan2(libm::sin(bearing) * sd * c, cd - s * libm::sin(y));
            lats.push(y.to_degrees());
            lons.push((lon + x.to_degrees() + 180.0).rem_euclid(360.0) - 180.0);
        }
    }
    Ok((lats, lons, distances))
}

#[pyfunction]
fn radio_distance(a: (f64, f64), b: (f64, f64)) -> PyResult<f64> {
    Ok(pos(a.0, a.1)?.distance_km(pos(b.0, b.1)?))
}
#[pyfunction]
fn radio_night(lat: f64, lon: f64, utc: i64) -> PyResult<bool> {
    Ok(Sun::at_utc(utc).elevation_deg(pos(lat, lon)?) < 0.0)
}

#[pyclass]
struct RadioTuner {
    tuner: Tuner,
    db: Arc<db::RadioDb>,
    index: BTreeMap<u64, usize>,
    streams: BTreeMap<String, (String, String)>,
    slots: [Option<u64>; 3],
    speed: f64,
}
#[pymethods]
impl RadioTuner {
    #[new]
    fn new() -> Self {
        Self {
            tuner: Tuner::new(0, Region::World),
            db: Arc::new(db::RadioDb { stations: vec![] }),
            index: BTreeMap::new(),
            streams: BTreeMap::new(),
            slots: [None; 3],
            speed: 0.0,
        }
    }
    fn set_db(&mut self, db: &RadioDb) -> PyResult<()> {
        let rf: Vec<_> = db.0.stations.iter().map(|s| s.rf).collect();
        self.tuner
            .set_stations(&rf)
            .map_err(|_| invalid("invalid station catalogue"))?;
        self.tuner.set_region(db.1);
        self.index = rf.iter().enumerate().map(|(i, r)| (r.id, i)).collect();
        self.db = db.0.clone();
        Ok(())
    }
    fn set_band(&mut self, value: &str) -> PyResult<()> {
        self.tuner.set_band(band(value)?);
        Ok(())
    }
    fn command(&mut self, cmd: &str, arg: f64) -> PyResult<String> {
        let t = &mut self.tuner;
        let mut reply = json!({});
        if !arg.is_finite() {
            return Err(invalid("invalid argument"));
        }
        match cmd {
            "tune" => t.tune((arg * scale(t.band())).round() as u32),
            "step" => t.step(arg.clamp(-1000.0, 1000.0) as i32),
            "band" => t.set_band(BANDS[arg.clamp(0.0, 3.0) as usize]),
            "seek" => {
                if !t.seek(arg >= 0.0) {
                    reply["msg"] = json!("NO STATION");
                }
            }
            "scan" => {
                if arg == 0.0 {
                    t.stop_scan();
                } else {
                    t.start_scan(arg > 0.0);
                }
            }
            "autostore" => {
                t.auto_store();
                for (b, p) in BANDS.iter().zip(t.presets()) {
                    reply["presets"][name(*b)] =
                        json!(p.map(|f| f.map(|k| f64::from(k) / scale(*b))));
                }
                reply["msg"] = json!("AUTO STORE");
            }
            _ => return Err(invalid("unknown radio command")),
        }
        Ok(reply.to_string())
    }
    fn list(&self, value: &str) -> PyResult<String> {
        let b = band(value)?;
        let mut rows: Vec<_> = self
            .db
            .stations
            .iter()
            .filter(|s| s.rf.service == b.service())
            .map(|s| (self.tuner.station_quality(s.rf), s))
            .collect();
        rows.sort_by(|a, b| {
            b.0.total_cmp(&a.0)
                .then(a.1.rf.khz.cmp(&b.1.rf.khz))
                .then(a.1.key.cmp(&b.1.key))
        });
        let items: Vec<_> = rows
            .into_iter()
            .take(60)
            .map(|(q, s)| {
                json!({"key":s.key,"name":s.name,
            "city":s.city,"f":f64::from(s.rf.khz)/scale(b),"q":q,"src":source(s)})
            })
            .collect();
        Ok(json!(items).to_string())
    }
    fn stream_status(&mut self, slots: Vec<(String, String, String)>) {
        self.streams.clear();
        for (key, st, rt) in slots.into_iter().take(3) {
            let audio = match st.as_str() {
                "connecting" | "playing" | "failed" | "buffering" => st.as_str(),
                "rebuffering" => "buffering",
                _ => "none",
            };
            self.streams
                .insert(key, (audio.to_owned(), clean(&rt, 128)));
        }
    }
    #[pyo3(signature=(pose, dt, utc_ms, tunnel, horizon, clean_mode))]
    fn update(
        &mut self,
        pose: Option<(f64, f64, f64)>,
        dt: f64,
        utc_ms: i64,
        tunnel: bool,
        horizon: Option<&RadioHorizon>,
        clean_mode: bool,
    ) -> (String, String, Option<String>) {
        let pose = pose.and_then(|(a, b, s)| {
            Some(Pose {
                position: Position::new(a, b)?,
                speed_mps: s,
            })
        });
        if let Some(p) = pose {
            self.speed = p.speed_mps;
        }
        let r = self.tuner.tick(Tick {
            dt_s: dt,
            utc_seconds: utc_ms.div_euclid(1000),
            utc_millis: utc_ms.rem_euclid(1000) as u16,
            pose,
            cover_fraction: if tunnel { 1.0 } else { 0.0 },
            horizon: horizon.map(|h| &h.0),
        });
        let find = |id| self.index.get(&id).and_then(|i| self.db.stations.get(*i));
        let mut state = json!({"band":name(r.band),"freq":f64::from(r.khz)/scale(r.band),"q":r.q,"stereo":r.stereo,
            "present":r.primary.is_some(),"scan":r.scanning,"audio":"none"});
        let mut rb = None;
        if let Some(s) = r.primary.and_then(find) {
            let key = s.key.as_str();
            let st = self.streams.get(key);
            state["key"] = json!(key);
            state["name"] = json!(s.name);
            state["call"] = json!(s.call);
            state["city"] = json!(s.city);
            state["credit"] = json!(source(s));
            state["audio"] = json!(st.map(|v| v.0.as_str()).unwrap_or(if s.urls.is_empty() {
                "nostream"
            } else {
                "connecting"
            }));
            if let Some((_, rt)) = st {
                state["rt"] = json!(rt);
            }
            rb = std::iter::once(&s.key)
                .chain(&s.aliases)
                .find_map(|k| k.as_str().strip_prefix("rb:"))
                .map(str::to_owned);
        }
        // A warm or secondary voice that becomes primary must retain its open decoder.
        let mut slots = self
            .slots
            .map(|id| id.filter(|id| r.voices.iter().flatten().any(|v| v.id == *id)));
        let mut voices = Vec::<Value>::new();
        for voice in r.voices.iter().flatten() {
            let Some(station) = find(voice.id) else {
                continue;
            };
            let Some(slot) = slots
                .iter()
                .position(|id| *id == Some(voice.id))
                .or_else(|| slots.iter().position(Option::is_none))
            else {
                continue;
            };
            slots[slot] = Some(voice.id);
            voices.push(json!({"slot":slot,"key":station.key,"urls":station.urls,"gain":voice.target_gain,"warm":voice.warm}));
        }
        self.slots = slots;
        let clean = clean_mode && r.primary.is_some();
        let rf = json!({"band":if r.band.service()==::radio::propagation::Service::Fm {"FM"} else {name(r.band)},
            "present":r.primary.is_some(),"q":if clean {1.0} else {r.q},"stereo":if clean {1.0} else {r.stereo},
            "burst":r.burst,"mute":r.muted,"het":if clean {0.0} else {r.het},"hetHz":r.het_hz,
            "speed":self.speed,"night":r.night,"alert":false});
        (
            state.to_string(),
            json!({"rf":rf,"voices":voices}).to_string(),
            rb,
        )
    }
}
fn source(s: &db::build::Station) -> &str {
    match s.key.as_str().split(':').next().unwrap_or("") {
        "rb" => "radio-browser.info",
        "fcc" => "FCC",
        "wd" => "Wikidata",
        "ice" => "Icecast",
        "nwr" => "NOAA",
        "rg" => "Radio Garden",
        "tunein" => "TuneIn",
        "iheart" => "iHeart",
        "stw" => "StreamTheWorld",
        _ => "Radio",
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    macro_rules! add { ($($f:ident),*) => {$(m.add_function(wrap_pyfunction!($f,m)?)?;)*}; }
    add!(
        radio_parse_rb,
        radio_parse_fcc,
        radio_parse_wd,
        radio_parse_yp,
        radio_load_yp_index,
        radio_parse_nwr,
        radio_parse_nws,
        radio_parse_iheart,
        radio_parse_tunein,
        radio_parse_places,
        radio_parse_channels,
        radio_parse_mount,
        radio_build_db,
        radio_load_db,
        radio_horizon_points,
        radio_distance,
        radio_night,
        radio_horizon
    );
    m.add("RADIO_DB_FORMAT", db::RADIO_DB_FORMAT)?;
    m.add(
        "RADIO_REGION_VERSION",
        ::radio::region::REGION_RULES_VERSION,
    )?;
    m.add_class::<RadioTuner>()?;
    Ok(())
}
