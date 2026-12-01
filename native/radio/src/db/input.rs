//! Adapt the typed directory records to a common set of matching evidence.
use super::{charge, metres, BuildError, MAX_INPUT_ROWS, MAX_INPUT_TEXT, MAX_URLS};
use crate::db::digest;
use crate::key::StationKey;
use crate::propagation::{Position, Service};
use crate::sources::{
    self, fcc, icecast, iheart, nwr, radiogarden, rb, streamtheworld, tunein, wikidata,
    Coordinates, Frequency,
};
use crate::text::{clean, NAME_CAP};
use crate::urlrule::StreamUrl;
use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet};

/// One row from BeamNG.Earth's local place-name/population data. State may
/// be empty. Coordinates disambiguate names and locate streams near a town.
#[derive(Debug, Clone, Copy)]
pub struct Town<'a> {
    pub name: &'a str,
    pub state: &'a str,
    pub coordinates: Coordinates,
    pub population: u32,
}

#[derive(Debug, Clone, Copy)]
pub struct GardenChannel<'a> {
    pub place: &'a radiogarden::Place,
    pub channel: &'a radiogarden::Channel,
}

/// The request supplies the mount and broadcast call/band. S7 supplies the
/// response. Only successful probes with a valid target contribute a stream.
#[derive(Debug, Clone, Copy)]
pub struct MountProbe<'a> {
    pub mount: &'a str,
    pub call: &'a str,
    pub band: sources::Band,
    pub probe: &'a streamtheworld::Probe,
}

#[derive(Default)]
pub struct BuildInputs<'a> {
    pub fcc: &'a [fcc::Licence],
    pub wikidata: &'a [wikidata::Station],
    pub rb: &'a [rb::Station],
    pub icecast: &'a [icecast::Station],
    pub nwr: &'a [nwr::Transmitter],
    pub garden: &'a [GardenChannel<'a>],
    pub iheart: &'a [iheart::Station],
    pub tunein: &'a [tunein::Station],
    pub mounts: &'a [MountProbe<'a>],
    pub towns: &'a [Town<'a>],
}

impl BuildInputs<'_> {
    pub(super) fn check_limits(&self) -> Result<(), BuildError> {
        let mut remaining = MAX_INPUT_ROWS;
        for n in [
            self.fcc.len(),
            self.wikidata.len(),
            self.rb.len(),
            self.icecast.len(),
            self.nwr.len(),
            self.garden.len(),
            self.iheart.len(),
            self.tunein.len(),
            self.mounts.len(),
            self.towns.len(),
        ] {
            charge(&mut remaining, n)?;
        }
        Ok(())
    }
}

#[derive(Debug, Copy, Clone, Eq, Ord, PartialEq, PartialOrd)]
pub(super) struct Site {
    pub lat: i32,
    pub lon: i32,
}
impl Site {
    pub(super) fn new(c: Coordinates) -> Option<Self> {
        if !(-90.0..=90.0).contains(&c.lat) || !(-180.0..=180.0).contains(&c.lon) {
            return None;
        }
        Some(Self {
            lat: libm::round(c.lat * 1e6) as i32,
            lon: libm::round(c.lon * 1e6) as i32,
        })
    }
    pub(super) fn position(self) -> Option<Position> {
        Position::new(f64::from(self.lat) / 1e6, f64::from(self.lon) / 1e6)
    }
    pub(super) fn distance_m(self, other: Self) -> u32 {
        self.position()
            .zip(other.position())
            .map_or(u32::MAX, |(a, b)| metres(a.distance_km(b)))
    }
}

#[derive(PartialEq, Eq, Ord, PartialOrd)]
pub(super) struct LocalTown {
    site: Site,
    pub name: String,
    state: String,
    pub population: u32,
}

pub(super) struct Towns {
    sorted: Vec<LocalTown>,
    names: BTreeMap<String, Vec<usize>>,
}

impl Towns {
    pub(super) fn new(rows: &[Town<'_>]) -> Self {
        let mut sorted: Vec<_> = rows
            .iter()
            .filter_map(|t| {
                let name = clean(t.name, NAME_CAP);
                if name.is_empty() {
                    return None;
                }
                Some(LocalTown {
                    site: Site::new(t.coordinates)?,
                    name,
                    state: clean(t.state, NAME_CAP),
                    population: t.population,
                })
            })
            .collect();
        sorted.sort_unstable();
        sorted.dedup();
        let mut names = BTreeMap::<_, Vec<_>>::new();
        for (i, t) in sorted.iter().enumerate() {
            names.entry(t.name.to_lowercase()).or_default().push(i);
        }
        Self { sorted, names }
    }

    fn named(&self, name: &str, state: &str, centre: Site) -> Option<Site> {
        let ids = self.names.get(&name.to_lowercase())?;
        // Too many towns with the same label to use it as location evidence.
        if ids.len() > super::MAX_BUCKET {
            return None;
        }
        ids.iter()
            .filter_map(|&i| self.sorted.get(i))
            .filter(|t| {
                state.is_empty() || t.state.is_empty() || t.state.eq_ignore_ascii_case(state)
            })
            .min_by_key(|t| (t.site.distance_m(centre), Reverse(t.population), t.site))
            .map(|t| t.site)
    }

    pub(super) fn near(&self, site: Site, city: &str, budget: &mut usize) -> Option<&LocalTown> {
        // 0.23 degrees latitude covers 25 km, including at the date line.
        let lo = self
            .sorted
            .partition_point(|t| t.site.lat < site.lat - 230_000);
        let hi = self
            .sorted
            .partition_point(|t| t.site.lat <= site.lat + 230_000);
        let slice = self.sorted.get(lo..hi).unwrap_or_default();
        charge(budget, slice.len()).ok()?;
        slice
            .iter()
            .map(|t| (t.site.distance_m(site), t))
            .filter(|(d, _)| *d <= 25_000)
            .min_by_key(|(d, t)| {
                (
                    !t.name.eq_ignore_ascii_case(city),
                    *d,
                    Reverse(t.population),
                    *t,
                )
            })
            .map(|(_, t)| t)
    }
}

#[derive(Clone, Copy, Eq, Ord, PartialEq, PartialOrd)]
pub(super) enum Kind {
    Fcc,
    Weather,
    Wiki,
    Directory,
}
impl Kind {
    pub(super) fn physical(self) -> bool {
        matches!(self, Self::Fcc | Self::Weather)
    }
}

// An Ord covering every retained field supplies deterministic tie breaks even
// for conflicting rows with the same source key from overlapping cells.
#[derive(Eq, Ord, PartialEq, PartialOrd)]
pub(super) struct Row {
    pub key: StationKey,
    pub kind: Kind,
    hours_rank: u8,
    pub call: String,
    pub service: Option<Service>,
    pub khz: Option<u32>,
    pub site: Option<Site>,
    pub name: String,
    pub normal: String,
    pub city: String,
    pub watts: Option<u32>,
    pub height: Option<i32>,
    pub urls: Vec<(u8, String)>,
}

fn station_key(src: &str, id: &str) -> Option<StationKey> {
    if id.len() > NAME_CAP {
        return None;
    }
    format!("{src}:{id}").parse().ok()
}

fn band(b: sources::Band) -> Service {
    match b {
        sources::Band::Fm => Service::Fm,
        sources::Band::Am => Service::Am,
    }
}

fn channel(f: Frequency) -> Option<(Service, u32)> {
    match f {
        Frequency::FmMhz(n) if (76.0..=108.0).contains(&n) => {
            Some((Service::Fm, libm::round(n * 1000.0) as u32))
        }
        Frequency::AmKhz(n) if (150.0..=1710.0).contains(&n) => {
            Some((Service::Am, libm::round(n) as u32))
        }
        _ => None,
    }
}

fn base_call(s: &str) -> String {
    if s.len() > NAME_CAP {
        return String::new();
    }
    let s = s.trim().to_ascii_uppercase();
    let base = ["-FM", "-AM", "-LP"]
        .iter()
        .find_map(|suffix| s.strip_suffix(suffix))
        .unwrap_or(&s);
    if base.starts_with(|c: char| c.is_ascii_uppercase())
        && base.bytes().all(|b| b.is_ascii_alphanumeric())
    {
        base.to_owned()
    } else {
        String::new()
    }
}

// Names such as "WBJC-FM 91.5", "Radio 104,5" and "AM 770".
// Keep numbers in brands ("Radio 1") unless they describe a broadcast frequency.
fn hints(text: &str) -> (Option<Service>, Option<u32>, String) {
    let mut words_and_numbers = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    let mut after_digit = false;
    while let Some(c) = chars.next() {
        let decimal =
            matches!(c, '.' | ',') && after_digit && chars.peek().is_some_and(char::is_ascii_digit);
        words_and_numbers.push(if decimal {
            '.'
        } else if c.is_alphanumeric() {
            c
        } else {
            ' '
        });
        after_digit = c.is_ascii_digit();
    }
    let tokens: Vec<_> = words_and_numbers.split_whitespace().collect();
    let mut service = None;
    let mut khz = None;
    let mut words = Vec::new();
    for (i, &token) in tokens.iter().enumerate() {
        let upper = token.to_ascii_uppercase();
        if matches!(upper.as_str(), "AM" | "FM" | "KHZ" | "MHZ") {
            if service.is_none() {
                service = Some(if upper == "AM" || upper == "KHZ" {
                    Service::Am
                } else {
                    Service::Fm
                });
            }
            continue;
        }
        let num = upper
            .trim_end_matches("MHZ")
            .trim_end_matches("KHZ")
            .trim_end_matches("FM")
            .trim_end_matches("AM");
        if let Ok(n) = num.parse::<f64>() {
            let marked = |labels: &[&str]| {
                labels.iter().any(|label| {
                    upper.ends_with(label)
                        || tokens
                            .get(i + 1)
                            .is_some_and(|w| w.eq_ignore_ascii_case(label))
                        || i.checked_sub(1)
                            .and_then(|j| tokens.get(j))
                            .is_some_and(|w| w.eq_ignore_ascii_case(label))
                })
            };
            let ch = if marked(&["AM", "KHZ"]) {
                channel(Frequency::AmKhz(n))
            } else if num.contains('.') || marked(&["FM", "MHZ"]) {
                if (162.4..=162.55).contains(&n) {
                    Some((Service::Wb, libm::round(n * 1000.0) as u32))
                } else {
                    channel(Frequency::FmMhz(n))
                }
            } else {
                None
            };
            if let Some((svc, f)) = ch {
                if khz.is_none() {
                    service = Some(svc);
                    khz = Some(f);
                }
                continue;
            }
        }
        words.push(token.to_lowercase());
    }
    (service, khz, words.join(" "))
}

impl Row {
    fn new(key: StationKey, kind: Kind, name: &str) -> Self {
        let name = clean(name, NAME_CAP);
        let (service, khz, normal) = hints(&name);
        Self {
            key,
            kind,
            call: String::new(),
            service,
            khz,
            name,
            normal,
            hours_rank: 0,
            city: String::new(),
            site: None,
            watts: None,
            height: None,
            urls: Vec::new(),
        }
    }

    fn completeness(&self) -> (u8, bool, bool, bool, bool) {
        (
            self.hours_rank,
            self.site.is_none(),
            self.khz.is_none(),
            self.watts.is_none(),
            self.name.is_empty(),
        )
    }

    fn merge_order(&self) -> (Kind, bool, bool, bool, &StationKey) {
        (
            self.kind,
            self.site.is_none(),
            self.call.is_empty(),
            self.khz.is_none(),
            &self.key,
        )
    }

    pub(super) fn channel(&self) -> Option<(Service, u32)> {
        self.service.zip(self.khz)
    }
    pub(super) fn fallback_fcc(&self) -> bool {
        self.kind == Kind::Fcc && self.key.as_str().contains('-')
    }

    fn set_channel(&mut self, ch: Option<(Service, u32)>) {
        if let Some((s, f)) = ch {
            self.service = Some(s);
            self.khz = Some(f);
        }
    }

    fn url(&mut self, raw: &str, rank: u8) {
        if let Ok(url) = StreamUrl::parse(raw) {
            self.urls.push((rank, url.to_string()));
        }
    }

    fn order_urls(&mut self) {
        self.urls.sort_unstable();
        let mut keep = Vec::new();
        for u in self.urls.drain(..) {
            if !keep.iter().any(|(_, s)| s == &u.1) {
                keep.push(u);
                if keep.len() == MAX_URLS {
                    break;
                }
            }
        }
        self.urls = keep;
    }

    pub(super) fn fill(&mut self, other: Self) {
        if self.call.is_empty() {
            self.call = other.call;
        }
        if self.name.is_empty() {
            self.name = other.name;
            self.normal = other.normal;
        }
        if self.city.is_empty() {
            self.city = other.city;
        }
        self.site = self.site.or(other.site);
        if self.service.is_none() || self.service == other.service {
            self.service = self.service.or(other.service);
            self.khz = self.khz.or(other.khz);
        }
        self.watts = self.watts.or(other.watts);
        self.height = self.height.or(other.height);
        self.urls.extend(other.urls);
        self.order_urls();
    }
}

fn power(kw: Option<f64>) -> Option<u32> {
    kw.filter(|n| n.is_finite() && *n > 0.0)
        .map(|n| libm::round(n * 1000.0).clamp(1.0, u32::MAX as f64) as u32)
}

fn licence(v: &fcc::Licence) -> Option<Row> {
    if !["", "LIC", "STA", "LICENSED"]
        .iter()
        .any(|s| v.status.eq_ignore_ascii_case(s))
    {
        return None;
    }
    let (svc, f) = channel(v.frequency)?;
    let call = base_call(&v.call);
    let id = match v.facility_id.filter(|&n| n > 0) {
        Some(n) => n.to_string(),
        None => format!("{}-{}", call, if svc == Service::Am { "AM" } else { "FM" }),
    };
    let mut row = Row::new(station_key("fcc", &id)?, Kind::Fcc, "");
    row.call = call;
    row.site = Some(Site::new(v.coordinates)?);
    row.set_channel(Some((svc, f)));
    row.city = clean(&v.city, NAME_CAP);
    row.watts = power(v.power_kw);
    row.height = v
        .haat_m
        .filter(|n| n.is_finite())
        .map(|n| libm::round(n.clamp(-1000.0, 10000.0)) as i32);
    // One RF entry per facility. Prefer the full-time/day record when the
    // weekly table supplies multiple operating patterns for one AM station.
    row.hours_rank =
        if v.hours.eq_ignore_ascii_case("N") || v.hours.eq_ignore_ascii_case("Nighttime") {
            2
        } else if v.hours.eq_ignore_ascii_case("D") || v.hours.eq_ignore_ascii_case("Daytime") {
            1
        } else if v.hours.eq_ignore_ascii_case("Critical Hours") {
            3
        } else {
            0
        };
    Some(row)
}

pub(super) fn collect(
    input: &BuildInputs<'_>,
    towns: &Towns,
    centre: Site,
) -> Result<Vec<Row>, BuildError> {
    let mut rows = Vec::new();
    // A directory label can contain an arbitrary brand in all caps. Look for
    // whole tokens attested by an actual call field before interpreting one
    // as a call, including lower-case spellings and non-US calls.
    let calls: BTreeSet<_> = input
        .fcc
        .iter()
        .map(|v| v.call.as_str())
        .chain(input.wikidata.iter().map(|v| v.call.as_str()))
        .chain(input.iheart.iter().map(|v| v.call.as_str()))
        .chain(input.nwr.iter().map(|v| v.call.as_str()))
        .chain(input.mounts.iter().map(|v| v.call))
        .filter(|s| s.len() <= NAME_CAP)
        .map(base_call)
        .filter(|s| !s.is_empty())
        .collect();
    let label_call = |label: &str| {
        let tokens = label.split(|c: char| !c.is_ascii_alphanumeric());
        if let Some(call) = tokens
            .clone()
            .map(str::to_ascii_uppercase)
            .find(|word| calls.contains(word))
        {
            return call;
        }
        // A spelled-out call with a service suffix is evidence even when the
        // pack lacks this licence. Avoid a frequency-only join to another call.
        label
            .split_whitespace()
            .filter_map(|piece| piece.split_once('-'))
            .find_map(|(call, suffix)| {
                (["FM", "AM", "LP"]
                    .iter()
                    .any(|s| suffix.eq_ignore_ascii_case(s))
                    && (3..=7).contains(&call.len())
                    && call.bytes().all(|b| b.is_ascii_alphanumeric()))
                .then(|| base_call(call))
            })
            .unwrap_or_default()
    };
    let mut remaining = MAX_INPUT_TEXT;
    let mut add = |mut r: Row| -> Result<(), BuildError> {
        if r.call.is_empty() {
            r.call = label_call(&r.name);
        }
        // "WTEST - Night Shift 91.5 FM" and "Night Shift" carry the same
        // brand. The call and frequency have their own evidence indices.
        let brand: String = r
            .normal
            .split_whitespace()
            .filter(|w| !w.eq_ignore_ascii_case(&r.call))
            .collect();
        if !brand.is_empty() {
            r.normal = brand;
        }
        r.order_urls();
        charge(
            &mut remaining,
            r.key.as_str().len()
                + r.name.len()
                + r.call.len()
                + r.city.len()
                + r.normal.len()
                + r.urls.iter().map(|(_, s)| s.len()).sum::<usize>(),
        )?;
        rows.push(r);
        Ok(())
    };
    for r in input.fcc.iter().filter_map(licence) {
        add(r)?;
    }
    for v in input.nwr {
        let Some(key) = station_key("nwr", &v.call) else {
            continue;
        };
        let f = libm::round(v.frequency_mhz * 1000.0) as u32;
        if !crate::region::WX_KHZ.contains(&f) {
            continue;
        }
        let mut r = Row::new(key, Kind::Weather, "");
        r.call = v.call.clone();
        r.site = Site::new(v.coordinates);
        if r.site.is_none() {
            continue;
        }
        r.city = clean(&v.site, NAME_CAP);
        r.set_channel(Some((Service::Wb, f)));
        r.watts = power(v.power_kw);
        add(r)?;
    }
    for v in input.wikidata {
        let Some(key) = station_key("wd", &v.qid) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Wiki, &v.name);
        let call = base_call(&v.call);
        if !call.is_empty() {
            r.call = call;
        }
        r.set_channel(v.frequency.and_then(channel));
        r.site = Site::new(v.coordinates);
        if let Some(url) = &v.stream {
            r.url(url, 2);
        }
        add(r)?;
    }
    for v in input.rb {
        let Some(key) = station_key("rb", &v.stationuuid) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Directory, &v.name);
        if r.khz.is_none() {
            let (svc, f, _) = hints(&clean(&v.tags, NAME_CAP));
            if f.is_some() {
                r.service = svc;
                r.khz = f;
            }
        }
        r.site = v.coordinates.and_then(Site::new);
        if let Some(url) = &v.url_resolved {
            r.url(url, 0);
        }
        if let Some(url) = &v.url {
            r.url(url, 1);
        }
        if !r.urls.is_empty() {
            add(r)?;
        }
    }
    for v in input.icecast {
        let Ok(url) = StreamUrl::parse(&v.listen_url) else {
            continue;
        };
        let name = clean(&v.server_name, NAME_CAP);
        // UTF-8 server name, NUL separator, original listen URL. Cleaned
        // names and syntactically valid URLs cannot contain the separator.
        let id = digest::prefix(format!("{name}\0{}", v.listen_url).as_bytes());
        let Some(key) = station_key("ice", &format!("{id:016x}")) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Directory, &name);
        r.urls.push((3, url.to_string()));
        add(r)?;
    }
    for v in input.garden {
        let Some(key) = station_key("rg", &v.channel.id) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Directory, &v.channel.title);
        r.city = clean(&v.place.title, NAME_CAP);
        r.site = Site::new(v.place.coordinates);
        r.url(
            &format!(
                "https://radio.garden/api/ara/content/listen/{}/channel.mp3",
                v.channel.id
            ),
            12,
        );
        add(r)?;
    }
    for v in input.iheart {
        let Some(key) = station_key("iheart", &v.id) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Directory, &v.name);
        let call = base_call(&v.call);
        if !call.is_empty() {
            r.call = call;
        }
        r.set_channel(channel(v.frequency));
        r.city = clean(&v.city, NAME_CAP);
        r.site = towns.named(&r.city, &clean(&v.state, NAME_CAP), centre);
        for (i, url) in v.streams.iter().take(MAX_URLS).enumerate() {
            r.url(url, 4 + i as u8);
        }
        if !r.urls.is_empty() {
            add(r)?;
        }
    }
    for v in input.tunein {
        let Some(key) = station_key("tunein", &v.guide_id) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Directory, &v.text);
        let hint = clean(&v.subtext, NAME_CAP);
        if let Some(site) = towns.named(&hint, "", centre) {
            r.site = Some(site);
            r.city = hint;
        } else {
            let (svc, f, _) = hints(&hint);
            if r.call.is_empty() {
                r.call = label_call(&hint);
            }
            if r.khz.is_none() {
                r.set_channel(svc.zip(f));
            }
        }
        if let Some(url) = &v.url {
            r.url(url, 10);
        }
        if !r.urls.is_empty() {
            add(r)?;
        }
    }
    let mut refused_redirects = 0usize;
    for v in input.mounts {
        if !v.probe.available() {
            continue;
        }
        let Some(key) = station_key("stw", v.mount) else {
            continue;
        };
        let mut r = Row::new(key, Kind::Directory, "");
        r.call = base_call(v.call);
        r.service = Some(band(v.band));
        let base = format!(
            "https://playerservices.streamtheworld.com/api/livestream-redirect/{}",
            v.mount
        );
        let Ok(url) = StreamUrl::parse(&base) else {
            continue;
        };
        if v.probe.status != 200 {
            match v.probe.location.as_deref().map(|s| url.join(s)) {
                Some(Ok(_)) => {}
                Some(Err(_)) => {
                    // An https -> http downgrade or an invalid target (urlrule::join).
                    refused_redirects += 1;
                    continue;
                }
                None => continue,
            }
        }
        // Keep the stable mount; the playback client checks its live redirect.
        r.urls.push((9, url.to_string()));
        add(r)?;
    }
    if refused_redirects > 0 {
        eprintln!("radio db: dropped {refused_redirects} StreamTheWorld mounts whose redirect the URL rule refuses");
    }

    // First collapse cell overlap by source identity. Copy missing fields and
    // union URL alternatives even when two bindings for one QID disagree.
    rows.sort_unstable_by(|a, b| {
        a.key
            .cmp(&b.key)
            .then_with(|| a.completeness().cmp(&b.completeness()))
            .then_with(|| a.cmp(b))
    });
    let mut unique = Vec::<Row>::new();
    for row in rows {
        if let Some(prev) = unique.last_mut().filter(|p| p.key == row.key) {
            // Conflicting directory observations of one key cannot lend their
            // location/frequency to URLs from a different observation.
            if row.kind != Kind::Directory
                || (prev.site, prev.channel(), &prev.call) == (row.site, row.channel(), &row.call)
            {
                prev.fill(row);
            }
        } else {
            unique.push(row);
        }
    }
    // Establish the authoritative sites before geographically located streams,
    // then attach directory records that have no independent transmitter location.
    unique.sort_unstable_by(|a, b| a.merge_order().cmp(&b.merge_order()));
    Ok(unique)
}
