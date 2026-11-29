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
const MAX_INPUT_TEXT: usize = 32 * 1024 * 1024;
// Bound work even for adversarial directories with thousands of identical
// names and frequencies. Reject the whole refresh on overflow.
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

struct Group {
    tx: Row,
    keys: Vec<StationKey>,
}

#[derive(Default)]
struct Index {
    calls: BTreeMap<String, BTreeSet<usize>>,
    names: BTreeMap<String, BTreeSet<usize>>,
    channels: BTreeMap<(Service, u32), BTreeSet<usize>>,
    urls: BTreeMap<String, BTreeSet<usize>>,
}

impl Index {
    fn add(&mut self, i: usize, row: &Row) {
        if !row.call.is_empty() {
            self.calls.entry(row.call.clone()).or_default().insert(i);
        }
        if !row.normal.is_empty() {
            self.names.entry(row.normal.clone()).or_default().insert(i);
        }
        if let Some(ch) = row.channel() {
            self.channels.entry(ch).or_default().insert(i);
        }
        for (_, url) in &row.urls {
            self.urls.entry(url.clone()).or_default().insert(i);
        }
    }

    fn find(
        &self,
        groups: &[Group],
        row: &Row,
        budget: &mut usize,
    ) -> Result<Option<usize>, BuildError> {
        if row.kind.physical() && !row.fallback_fcc() {
            return Ok(None);
        }
        let mut candidates = BTreeMap::<usize, u8>::new();
        let mut evidence = |hits: Option<&BTreeSet<usize>>, score| -> Result<(), BuildError> {
            if let Some(hits) = hits {
                charge(budget, hits.len())?;
                for &i in hits {
                    *candidates.entry(i).or_default() |= score;
                }
            }
            Ok(())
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
        if let Some(ch) = row.channel() {
            evidence(self.channels.get(&ch), FREQ)?;
        }

        let mut best = None;
        let mut matched = None;
        for (i, score) in candidates {
            let Some(tx) = groups.get(i).map(|g| &g.tx) else {
                continue;
            };
            if tx.service.zip(row.service).is_some_and(|(a, b)| a != b)
                || tx.khz.zip(row.khz).is_some_and(|(a, b)| a != b)
                || (!row.call.is_empty() && !tx.call.is_empty() && row.call != tx.call)
            {
                continue;
            }
            // Distinct licensed facilities can simulcast on the same channel.
            // Only reconcile an FCC call fallback with its facility record.
            if row.kind.physical()
                && tx.kind.physical()
                && !(row.kind == Kind::Fcc
                    && tx.kind == Kind::Fcc
                    && row.fallback_fcc()
                    && !tx.fallback_fcc()
                    && score & (CALL | FREQ) == (CALL | FREQ))
            {
                continue;
            }
            let distance = tx.site.zip(row.site).map(|(a, b)| a.distance_m(b));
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
            // Without location require an unambiguous best identity. An exact
            // tie between indistinguishable transmitters is not a match.
            let rank = (score, std::cmp::Reverse(distance.unwrap_or(u32::MAX)));
            if best.is_none_or(|b| rank > b) {
                best = Some(rank);
                matched = Some(i);
            } else if best == Some(rank) {
                matched = None;
            }
        }
        Ok(matched)
    }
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
) -> Result<Option<Candidate>, BuildError> {
    let Group { tx, mut keys } = group;
    let Some(site) = tx.site else { return Ok(None) };
    let Some(position) = site.position() else {
        return Ok(None);
    };
    let fixed = tx.kind.physical();
    if !fixed && tx.urls.is_empty() {
        return Ok(None);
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
    let Some(key) = canonical(&keys).cloned() else {
        return Ok(None);
    };
    keys.retain(|k| k != &key);
    keys.sort_unstable_by(|a, b| a.as_str().cmp(b.as_str()));
    let town = towns.near(site, &tx.city, budget)?;
    let (kw, haat_m) = estimate(service, town.map_or(0, |t| t.population));
    let kw = tx.watts.map_or(kw, |w| f64::from(w) / 1000.0);
    let haat_m = tx.height.map_or(haat_m, f64::from);
    // For a synthetic AM frequency, the bottom of the dial gives the largest
    // possible groundwave reach. Recheck with the assigned frequency below.
    let khz = preferred.unwrap_or(grid.first());
    let reach_m = metres(reach_km(service, kw, haat_m, khz));
    let distance_m = site.distance_m(centre);
    if distance_m > reach_m.saturating_add(REFRESH_MARGIN_M) {
        return Ok(None);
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
    Ok(Some(Candidate {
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
    }))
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
    let mut budget = MAX_COMPARISONS;
    let towns = Towns::new(input.towns);
    let mut pending = collect(input, &towns, centre, &mut budget)?;
    let mut groups = Vec::<Group>::new();
    let mut index = Index::default();
    loop {
        let count = pending.len();
        charge(&mut budget, count)?;
        let mut unresolved = Vec::new();
        for row in pending {
            if let Some(i) = index.find(&groups, &row, &mut budget)? {
                if let Some(g) = groups.get_mut(i) {
                    index.add(i, &row);
                    g.keys.push(row.key.clone());
                    g.tx.fill(row);
                }
            } else if row.site.is_some() {
                index.add(groups.len(), &row);
                groups.push(Group {
                    keys: vec![row.key.clone()],
                    tx: row,
                });
            } else {
                // A later directory may supply a name or URL that locates
                // this row. Never place an unlocated stream at the listener.
                unresolved.push(row);
            }
        }
        if unresolved.is_empty() || unresolved.len() == count {
            break;
        }
        pending = unresolved;
    }
    drop(index);
    let mut candidates = Vec::new();
    for g in groups {
        if let Some(c) = candidate(g, &towns, centre, region, &mut budget)? {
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
    for c in candidates {
        let rf = &c.station.rf;
        let reserved = c.preferred.is_some_and(|khz| {
            free.get_mut(&rf.service)
                .is_some_and(|channels| channels.remove(&khz))
        });
        if c.fixed || reserved {
            stations.push((c.distance_m, c.station));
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
        stations.push((c.distance_m, st));
    }
    stations.sort_unstable_by(|(d, a), (e, b)| (d, a.key.as_str()).cmp(&(e, b.key.as_str())));
    stations.truncate(limit.min(MAX_STATIONS));
    stations.sort_unstable_by(|(_, a), (_, b)| a.key.as_str().cmp(b.key.as_str()));
    Ok(RadioDb {
        stations: stations.into_iter().map(|(_, s)| s).collect(),
    })
}
