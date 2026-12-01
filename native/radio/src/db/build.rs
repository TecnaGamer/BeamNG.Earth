//! Build a receiver catalogue from the enabled directories and the weekly FCC
//! pack. The caller supplies rows from the cells around the refresh centre.
//! No station URL is opened during a build.

use super::digest;
use crate::key::{canonical, StationKey};
use crate::propagation::{reach_km, Service};
use crate::sources::Coordinates;
use crate::{region::Region, tuner};
use serde::{ser::SerializeStruct, Serialize, Serializer};
use std::collections::{BTreeMap, BTreeSet};

#[path = "input.rs"]
mod input;
use input::{collect, Kind, Row, Site, Towns};
pub use input::{BuildInputs, GardenChannel, MountProbe, Town};

pub const RADIO_DB_FORMAT: u32 = 1;
pub const MAX_INPUT_ROWS: usize = 65_536;
pub const MAX_STATIONS: usize = 1024;
pub const MAX_URLS: usize = 4;
/// Maximum physical transmitters on a tuned channel, nearest to the refresh centre first.
pub const MAX_COCHANNEL: usize = 8;
const MAX_BUCKET: usize = 64;
const MAX_INPUT_TEXT: usize = 32 * 1024 * 1024;
// Bound work even for adversarial directories with thousands of identical
// names and frequencies. Each source has its own matching allowance.
const MAX_COMPARISONS: usize = 2_000_000;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BuildError {
    InvalidCentre,
    Limit,
}

impl std::fmt::Display for BuildError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::InvalidCentre => "invalid station DB centre",
            Self::Limit => "station DB input exceeds build limits",
        })
    }
}
impl std::error::Error for BuildError {}

fn charge(budget: &mut usize, count: usize) -> Result<(), BuildError> {
    *budget = budget.checked_sub(count).ok_or(BuildError::Limit)?;
    Ok(())
}

#[derive(Debug)]
pub struct RadioDb {
    pub stations: Vec<Station>,
}

#[derive(Debug)]
pub struct Station {
    pub key: StationKey,
    pub aliases: Vec<StationKey>,
    pub name: String,
    pub call: String,
    pub city: String,
    pub urls: Vec<String>,
    pub reach_m: u32,
    site: Site,
    pub rf: tuner::Station,
}

// Compact positional records for the local cache. Format 1 uses key, other
// keys, display name, call, city, band, kHz, latitude/longitude in millionths
// of a degree, kW, HAAT metres, reach metres, and ordered URL candidates.
// The tuner id and playable flag are derived from the key and URL list.
impl Serialize for Station {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let band = match self.rf.service {
            Service::Am => "AM",
            Service::Fm => "FM",
            Service::Wb => "WB",
        };
        (
            &self.key,
            &self.aliases,
            &self.name,
            &self.call,
            &self.city,
            band,
            self.rf.khz,
            self.site.lat,
            self.site.lon,
            self.rf.kw,
            self.rf.haat_m,
            self.reach_m,
            &self.urls,
        )
            .serialize(s)
    }
}

impl Serialize for RadioDb {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut s = serializer.serialize_struct("RadioDb", 2)?;
        s.serialize_field("format", &RADIO_DB_FORMAT)?;
        s.serialize_field("stations", &self.stations)?;
        s.end()
    }
}

impl RadioDb {
    /// Reopen the compact local cache. Treat disk contents like directory input.
    pub fn from_cache(bytes: &[u8]) -> Option<Self> {
        let doc = crate::sources::json::document(bytes, 16 << 20).ok()?;
        if doc.get("format")?.as_u64()? != u64::from(RADIO_DB_FORMAT) {
            return None;
        }
        let rows = doc.get("stations")?.as_array()?;
        if rows.len() > MAX_STATIONS {
            return None;
        }
        let mut stations = Vec::with_capacity(rows.len());
        let mut ids = BTreeSet::new();
        for row in rows {
            let [key, aliases, name, call, city, band, khz, lat, lon, kw, haat, reach, urls] =
                row.as_array()?.as_slice()
            else {
                return None;
            };
            let key: StationKey = key.as_str()?.parse().ok()?;
            let id = digest::prefix(key.as_str().as_bytes());
            if !ids.insert(id) {
                return None;
            }
            let service = match band.as_str()? {
                "FM" => Service::Fm,
                "AM" => Service::Am,
                "WB" => Service::Wb,
                _ => return None,
            };
            let aliases = aliases
                .as_array()?
                .iter()
                .map(|x| x.as_str()?.parse().ok())
                .collect::<Option<Vec<_>>>()?;
            let urls = urls.as_array()?;
            if urls.len() > MAX_URLS {
                return None;
            }
            let urls = urls
                .iter()
                .map(|x| {
                    crate::urlrule::StreamUrl::parse(x.as_str()?)
                        .ok()
                        .map(|u| u.to_string())
                })
                .collect::<Option<Vec<_>>>()?;
            let site = Site {
                lat: lat.as_i64()?.try_into().ok()?,
                lon: lon.as_i64()?.try_into().ok()?,
            };
            let rf = tuner::Station {
                id,
                service,
                khz: khz.as_u64()?.try_into().ok()?,
                position: site.position()?,
                kw: kw.as_f64()?,
                haat_m: haat.as_f64()?,
                playable: !urls.is_empty(),
            };
            stations.push(Station {
                key,
                aliases,
                name: crate::text::clean(name.as_str()?, 64),
                call: crate::text::clean(call.as_str()?, 64),
                city: crate::text::clean(city.as_str()?, 64),
                urls,
                reach_m: reach.as_u64()?.try_into().ok()?,
                site,
                rf,
            });
        }
        Some(Self { stations })
    }
}

struct Group {
    tx: Row,
    reach_m: u32,
    keys: Vec<StationKey>,
}

impl Group {
    fn new(tx: Row) -> Self {
        Self {
            keys: vec![tx.key.clone()],
            reach_m: Self::licensed_reach(&tx),
            tx,
        }
    }

    fn licensed_reach(tx: &Row) -> u32 {
        let (Kind::Fcc, Some((svc, khz))) = (tx.kind, tx.channel()) else {
            return 0;
        };
        // Without measured engineering fields use a conservative estimate
        // for admitting directory URLs.
        let (kw, height) = estimate(svc, 0);
        metres(reach_km(
            svc,
            tx.watts.map_or(kw, |w| f64::from(w) / 1000.0),
            tx.height.map_or(height, f64::from),
            khz,
        ))
    }

    fn merge(&mut self, row: Row) {
        let update_reach = row.kind == Kind::Fcc;
        self.keys.push(row.key.clone());
        self.tx.fill(row);
        if update_reach {
            self.reach_m = Self::licensed_reach(&self.tx);
        }
    }
}

// Once an evidence bucket overflows, its members cannot be distinguished
// within the work bound. Discard that evidence rather than select a prefix.
#[derive(Default)]
struct Bucket {
    hits: BTreeSet<usize>,
    crowded: bool,
}

impl Bucket {
    fn add(&mut self, i: usize) {
        if !self.crowded {
            self.hits.insert(i);
            if self.hits.len() > MAX_BUCKET {
                self.hits.clear();
                self.crowded = true;
            }
        }
    }
}

#[derive(Default)]
struct Index {
    calls: BTreeMap<String, Bucket>,
    names: BTreeMap<String, Bucket>,
    towers: BTreeMap<((Service, u32), [i16; 3]), Bucket>,
    urls: BTreeMap<String, Bucket>,
    // Keep P963 provenance even if playback priority evicts a URL.
    p963: BTreeMap<usize, BTreeSet<String>>,
}

enum Match {
    Join(usize),
    // The call locates a separate estimated entry. Never use this location
    // as evidence in subsequent matching passes.
    Separate(Option<Site>),
}

impl Index {
    fn add(&mut self, i: usize, row: &Row) {
        if !row.call.is_empty() {
            self.calls.entry(row.call.clone()).or_default().add(i);
        }
        if !row.normal.is_empty() {
            self.names.entry(row.normal.clone()).or_default().add(i);
        }
        if row.kind.physical() {
            if let (Some(ch), Some(pos)) = (row.channel(), row.site.and_then(Site::position)) {
                self.towers
                    .entry((ch, pos.match_cell()))
                    .or_default()
                    .add(i);
            }
        }
        for (_, url) in &row.urls {
            self.urls.entry(url.clone()).or_default().add(i);
            if row.kind == Kind::Wiki {
                self.p963.entry(i).or_default().insert(url.clone());
            }
        }
    }

    // None signals that this source spent its matching allowance.
    fn find(&self, groups: &[Group], row: &mut Row, budget: &mut usize) -> Option<Match> {
        if row.kind.physical() && !row.fallback_fcc() {
            return Some(Match::Separate(None));
        }
        charge(budget, 1).ok()?;
        let mut candidates = BTreeMap::<usize, u8>::new();
        let mut evidence = |bucket: Option<&Bucket>, score| -> Option<()> {
            if let Some(bucket) = bucket {
                charge(budget, bucket.hits.len()).ok()?;
                for &i in &bucket.hits {
                    *candidates.entry(i).or_default() |= score;
                }
            }
            Some(())
        };
        const FREQ: u8 = 1;
        const NAME: u8 = 2;
        const URL: u8 = 4;
        const CALL: u8 = 8;
        evidence(self.calls.get(&row.call), CALL)?;
        evidence(self.names.get(&row.normal), NAME)?;
        for (_, url) in &row.urls {
            evidence(self.urls.get(url), URL)?;
        }
        if row.call.is_empty() {
            if let (Some(ch), Some(pos)) = (row.channel(), row.site.and_then(Site::position)) {
                let [x, y, z] = pos.match_cell();
                let mut crowded = false;
                for dx in -1..=1 {
                    for dy in -1..=1 {
                        for dz in -1..=1 {
                            let bucket = self.towers.get(&(ch, [x + dx, y + dy, z + dz]));
                            crowded |= bucket.is_some_and(|b| b.crowded);
                            evidence(bucket, FREQ)?;
                        }
                    }
                }
                if crowded {
                    candidates.retain(|_, score| *score != FREQ);
                }
            }
        }

        let mut best = None;
        let mut matched = None;
        let mut call_sites = Vec::new();
        for (i, mut score) in candidates {
            let Some(group) = groups.get(i) else { continue };
            let tx = &group.tx;
            if tx.service.zip(row.service).is_some_and(|(a, b)| a != b)
                || tx.khz.zip(row.khz).is_some_and(|(a, b)| a != b)
                || (!row.call.is_empty() && !tx.call.is_empty() && row.call != tx.call)
            {
                continue;
            }
            let same_channel = row.channel().is_some() && row.channel() == tx.channel();
            if same_channel {
                score |= FREQ;
            }
            if row.kind.physical()
                && tx.kind.physical()
                && !(row.fallback_fcc()
                    && tx.kind == Kind::Fcc
                    && !tx.fallback_fcc()
                    && score & CALL != 0
                    && same_channel)
            {
                continue;
            }
            let distance = tx.site.zip(row.site).map(|(a, b)| a.distance_m(b));
            let mut only_p963 = false;
            if tx.kind == Kind::Fcc && !row.kind.physical() {
                if row.site.is_none() && score & CALL != 0 {
                    call_sites.push(tx.site);
                }
                let in_reach = distance.is_some_and(|d| d <= group.reach_m);
                if !(in_reach && (same_channel || row.kind == Kind::Wiki && score & CALL != 0)) {
                    if !row
                        .urls
                        .iter()
                        .any(|(_, u)| self.p963.get(&i).is_some_and(|links| links.contains(u)))
                    {
                        continue;
                    }
                    only_p963 = true;
                }
            }
            let max_m = if score & CALL != 0 {
                300_000
            } else if score & (URL | NAME) != 0 {
                80_000
            } else {
                60_000
            };
            if distance.is_some_and(|d| d > max_m)
                || (score == FREQ
                    && (distance.is_none() || !row.call.is_empty() || !tx.kind.physical()))
            {
                continue;
            }
            let rank = (score, std::cmp::Reverse(distance.unwrap_or(u32::MAX)));
            if best.is_none_or(|b| rank > b) {
                best = Some(rank);
                matched = Some((i, only_p963));
            } else if best == Some(rank) {
                matched = None;
            }
        }
        if let Some((i, only_p963)) = matched {
            if only_p963 {
                row.urls
                    .retain(|(_, u)| self.p963.get(&i).is_some_and(|links| links.contains(u)));
            }
            Some(Match::Join(i))
        } else {
            Some(Match::Separate(match call_sites.as_slice() {
                [site] => *site,
                _ => None,
            }))
        }
    }
}

fn match_rows(mut pending: Vec<Row>, source_budget: usize) -> Vec<Group> {
    let mut groups = Vec::<Group>::new();
    let mut index = Index::default();
    let mut budgets = BTreeMap::new();
    loop {
        let count = pending.len();
        let mut unresolved = Vec::new();
        for mut row in pending {
            let budget = budgets.entry(row.key.source()).or_insert(source_budget);
            let found = index.find(&groups, &mut row, budget).unwrap_or_else(|| {
                *budget = 0;
                Match::Separate(None)
            });
            match found {
                Match::Join(i) => {
                    if let Some(g) = groups.get_mut(i) {
                        index.add(i, &row);
                        g.merge(row);
                    }
                }
                Match::Separate(_) if row.site.is_some() => {
                    index.add(groups.len(), &row);
                    groups.push(Group::new(row));
                }
                Match::Separate(estimated) if *budget > 0 || estimated.is_some() => {
                    unresolved.push((row, estimated))
                }
                Match::Separate(_) => (),
            }
        }
        if unresolved.is_empty() || unresolved.len() == count {
            for (mut row, site) in unresolved {
                if site.is_some() {
                    row.site = site;
                    groups.push(Group::new(row));
                }
            }
            break;
        }
        pending = unresolved.into_iter().map(|(row, _)| row).collect();
    }
    groups
}

fn estimate(service: Service, population: u32) -> (f64, f64) {
    // Representative ERP (kW) and HAAT (m) for local, town and metro service.
    match (service, population) {
        (Service::Wb, _) => (1.0, 150.0),
        (Service::Am, 0..10_000) => (1.0, 0.0),
        (Service::Am, 10_000..100_000) => (5.0, 0.0),
        (Service::Am, _) => (50.0, 0.0),
        (Service::Fm, 0..10_000) => (0.1, 30.0),
        (Service::Fm, 10_000..100_000) => (6.0, 100.0),
        (Service::Fm, _) => (50.0, 150.0),
    }
}

struct Candidate {
    station: Station,
    fixed: bool,
    preferred: Option<u32>,
    distance_m: u32,
}

fn candidate(
    group: Group,
    towns: &Towns,
    centre: Site,
    region: Region,
    budget: &mut usize,
) -> Option<Candidate> {
    let Group { tx, mut keys, .. } = group;
    let site = tx.site?;
    let position = site.position()?;
    let fixed = tx.kind.physical();
    if !fixed && tx.urls.is_empty() {
        return None;
    }
    let service = tx.service.unwrap_or(Service::Fm);
    let grid = region.grid(service);
    let preferred = if fixed {
        tx.khz
    } else {
        tx.khz.filter(|&f| grid.in_band(f)).map(|f| grid.snap(f))
    };
    keys.sort_unstable();
    keys.dedup();
    let key = canonical(&keys)?.clone();
    keys.retain(|k| k != &key);
    keys.sort_unstable_by(|a, b| a.as_str().cmp(b.as_str()));
    let town = towns.near(site, &tx.city, budget);
    let (kw, haat_m) = estimate(service, town.map_or(0, |t| t.population));
    let kw = tx.watts.map_or(kw, |w| f64::from(w) / 1000.0);
    let haat_m = tx.height.map_or(haat_m, f64::from);
    // For a synthetic AM frequency, the bottom of the dial gives the largest
    // possible groundwave reach. Recheck with the assigned frequency below.
    let khz = preferred.unwrap_or(grid.first());
    let reach_m = metres(reach_km(service, kw, haat_m, khz));
    let distance_m = site.distance_m(centre);
    if distance_m > reach_m.saturating_add(REFRESH_MARGIN_M) {
        return None;
    }
    let rf = tuner::Station {
        id: digest::prefix(key.as_str().as_bytes()),
        service,
        khz,
        position,
        kw,
        haat_m,
        playable: !tx.urls.is_empty(),
    };
    Some(Candidate {
        station: Station {
            key,
            aliases: keys,
            name: if tx.name.is_empty() {
                tx.call.clone()
            } else {
                tx.name
            },
            call: tx.call,
            city: if tx.city.is_empty() {
                town.map_or_else(String::new, |t| t.name.clone())
            } else {
                tx.city
            },
            urls: tx.urls.into_iter().map(|(_, s)| s).collect(),
            site,
            rf,
            reach_m,
        },
        fixed,
        preferred,
        distance_m,
    })
}

const REFRESH_MARGIN_M: u32 = 25_000;
fn metres(km: f64) -> u32 {
    libm::round(km * 1000.0) as u32
}

/// The union of S7 rows, the map's population table, and the receiver region
/// are explicit inputs. Missing or disabled directories are empty slices.
/// A lower station limit is useful for smaller catalogues. A saturated grid
/// drops the excess estimated stations. Real co-channel carriers coexist.
pub fn build_db(
    input: &BuildInputs<'_>,
    centre: Coordinates,
    region: Region,
    limit: usize,
) -> Result<RadioDb, BuildError> {
    let centre = Site::new(centre).ok_or(BuildError::InvalidCentre)?;
    input.check_limits()?;
    let towns = Towns::new(input.towns);
    let pending = collect(input, &towns, centre)?;
    let groups = match_rows(pending, MAX_COMPARISONS);
    let mut candidates = Vec::new();
    // Town enrichment has independent allowances. Spending one directory's
    // comparisons must never suppress licensed transmitters or other sources.
    let mut budgets = BTreeMap::new();
    for g in groups {
        let budget = budgets.entry(g.tx.key.source()).or_insert(MAX_COMPARISONS);
        if let Some(c) = candidate(g, &towns, centre, region, budget) {
            candidates.push(c);
        }
    }
    // Reserve every measured transmitter first, then the reported dial
    // positions, then the synthetic ones. Nearest wins contention within a tier.
    candidates.sort_unstable_by(|a, b| {
        (
            !a.fixed,
            a.preferred.is_none(),
            a.distance_m,
            a.station.key.as_str(),
        )
            .cmp(&(
                !b.fixed,
                b.preferred.is_none(),
                b.distance_m,
                b.station.key.as_str(),
            ))
    });
    let mut free: BTreeMap<Service, BTreeSet<u32>> = [Service::Fm, Service::Am, Service::Wb]
        .into_iter()
        .map(|service| (service, region.grid(service).frequencies().collect()))
        .collect();
    let mut stations = Vec::new();
    let mut unassigned = Vec::new();
    let mut cochannel = BTreeMap::new();
    for c in candidates {
        let rf = &c.station.rf;
        if c.fixed {
            let count = cochannel.entry((rf.service, rf.khz)).or_insert(0);
            if *count == MAX_COCHANNEL {
                continue;
            }
            *count += 1;
        }
        let reserved = c.preferred.is_some_and(|khz| {
            free.get_mut(&rf.service)
                .is_some_and(|channels| channels.remove(&khz))
        });
        if c.fixed || reserved {
            stations.push(((!c.fixed, c.distance_m), c.station));
        } else {
            unassigned.push(c);
        }
    }
    for c in unassigned {
        let mut st = c.station;
        let rf = &mut st.rf;
        let grid = region.grid(rf.service);
        let start = grid.step(grid.first(), (rf.id % u64::from(grid.channels())) as i32);
        let Some(channels) = free.get_mut(&rf.service) else {
            continue;
        };
        let Some(&khz) = channels.range(start..).next().or_else(|| channels.first()) else {
            continue;
        };
        if rf.service == Service::Am {
            st.reach_m = metres(reach_km(rf.service, rf.kw, rf.haat_m, khz));
            if c.distance_m > st.reach_m.saturating_add(REFRESH_MARGIN_M) {
                continue;
            }
        }
        channels.remove(&khz);
        rf.khz = khz;
        stations.push(((true, c.distance_m), st));
    }
    stations.sort_unstable_by(|(d, a), (e, b)| (d, a.key.as_str()).cmp(&(e, b.key.as_str())));
    stations.truncate(limit.min(MAX_STATIONS));
    stations.sort_unstable_by(|(_, a), (_, b)| a.key.as_str().cmp(b.key.as_str()));
    Ok(RadioDb {
        stations: stations.into_iter().map(|(_, s)| s).collect(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sources::{fcc, radiogarden, rb, Band};

    #[test]
    fn exhausted_source_leaves_carriers_and_other_sources_available() {
        let fcc = fcc::parse(
            include_bytes!("../../tests/fixtures/sources/fmq.txt"),
            Band::Fm,
        )
        .unwrap();
        let first = &fcc[0];
        let mut rb = rb::parse(include_bytes!("../../tests/fixtures/sources/rb.json")).unwrap();
        for row in &mut rb {
            row.name = "KVOD 88.1".into();
            row.coordinates = Some(first.coordinates);
        }
        let place = radiogarden::Place {
            id: "p".into(),
            title: first.city.clone(),
            coordinates: first.coordinates,
            country: "US".into(),
            size: None,
        };
        let channel = radiogarden::Channel {
            id: "channel".into(),
            title: "Local 88.1".into(),
            website: None,
        };
        let garden = [GardenChannel {
            place: &place,
            channel: &channel,
        }];
        let input = BuildInputs {
            fcc: &fcc,
            rb: &rb,
            garden: &garden,
            ..Default::default()
        };
        let centre = Site::new(first.coordinates).unwrap();
        let rows = collect(&input, &Towns::new(&[]), centre).unwrap();
        let groups = match_rows(rows, 2);
        let group = groups
            .iter()
            .find(|g| g.tx.call == "KVOD" && g.tx.kind == Kind::Fcc)
            .unwrap();
        assert!(group.keys.iter().any(|k| k.as_str() == "rg:channel"));
        assert_eq!(
            group
                .keys
                .iter()
                .filter(|k| k.as_str().starts_with("rb:"))
                .count(),
            1
        );
        assert_eq!(groups.iter().filter(|g| g.tx.kind == Kind::Fcc).count(), 3);
    }
}
