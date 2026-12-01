//! A receiver driven by explicit pose, game UTC and elapsed time. Frequencies
//! are integer kHz on every band. Only replacing the station catalogue allocates.

use crate::{
    horizon::{Cover, Horizon},
    propagation::{
        am_field_dbu, fm_field_dbu, mix, quality, shadow_db, unit, Position, Service, Sun,
    },
};
use libm::{cos, exp, expm1, log, sqrt};

pub const HOLD_S: f64 = 1.5;
pub const SCAN_DWELL_S: f64 = 4.5;
pub const HANDOFF_S: f64 = 0.15;
pub const MAX_STATIONS: usize = 16_384;
const STALE_S: f64 = 3.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Band {
    Fm1,
    Fm2,
    Am,
    Wb,
}

impl Band {
    pub fn service(self) -> Service {
        match self {
            Self::Fm1 | Self::Fm2 => Service::Fm,
            Self::Am => Service::Am,
            Self::Wb => Service::Wb,
        }
    }
}

pub use crate::region::Region;

#[derive(Clone, Copy, Debug)]
pub struct Station {
    /// Stable handle supplied by the catalogue (first 64 bits of station-key SHA-256,
    /// big endian). It also seeds this transmitter's spatial and temporal fading.
    pub id: u64,
    pub service: Service,
    pub khz: u32,
    pub position: Position,
    pub kw: f64,
    pub haat_m: f64,
    pub playable: bool,
}

#[derive(Clone, Copy, Debug)]
pub struct Pose {
    pub position: Position,
    pub speed_mps: f64,
}

pub struct Tick<'a> {
    pub dt_s: f64,
    pub utc_seconds: i64,
    /// Milliseconds within this game UTC second (0–999).
    pub utc_millis: u16,
    /// None means no new position fix. The previous fix expires after 3 s.
    pub pose: Option<Pose>,
    pub cover_fraction: f64,
    /// A new DEM profile for this location, when available.
    pub horizon: Option<&'a Horizon>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Voice {
    pub id: u64,
    /// Linear audio gains at this tick and at the end of the handoff ramp.
    pub gain: f64,
    pub target_gain: f64,
    pub warm: bool,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Reception {
    pub band: Band,
    pub khz: u32,
    pub primary: Option<u64>,
    /// Normalized field quality for S5's signal soft mute, hiss and high-cut.
    pub q: f64,
    /// Fraction of the stereo difference channel to retain (FM only).
    pub stereo: f64,
    pub night: f64,
    pub het: f64,
    pub het_hz: u16,
    pub burst: bool,
    pub muted: bool,
    pub scanning: bool,
    pub teleported: bool,
    pub tunnel_m: f64,
    pub handoff_remaining_s: f64,
    /// Audible primary, co-channel or outgoing station, then muted warm station.
    /// A carrier without a stream can be primary with no first voice.
    pub voices: [Option<Voice>; 3],
}

#[derive(Clone, Copy)]
struct Fading {
    seed: u64,
    step: Option<i64>,
    db: f64,
}

impl Fading {
    fn new(seed: u64) -> Self {
        Self {
            seed,
            step: None,
            db: 0.0,
        }
    }

    fn gaussian(&self, step: i64) -> f64 {
        let key = self.seed ^ mix(step as u64);
        let uniform = |bits: u64| ((mix(bits) >> 12) as f64 + 0.5) / (1_u64 << 52) as f64;
        sqrt(-2.0 * log(uniform(key))) * cos(std::f64::consts::TAU * uniform(!key))
    }

    fn advance(&mut self, step: i64) -> f64 {
        if self.step == Some(step) {
            return self.db;
        }
        // Reconstruct from the previous 64 s block on first tune, rewind or
        // block change. Residual history there decays by at least exp(-64/5).
        // The same absolute step gives the same bits on every receiver.
        const BLOCK: i64 = 256;
        let block = step.div_euclid(BLOCK);
        let start = match self.step {
            Some(old) if old < step && old.div_euclid(BLOCK) == block => old + 1,
            _ => {
                self.db = 0.0;
                (block * BLOCK).saturating_sub(BLOCK)
            }
        };
        // Exact quarter-second OU transition (5 s correlation time, 6 dB RMS).
        let decay = exp(-0.25 / 5.0);
        let sigma = 6.0 * sqrt(-expm1(-0.5 / 5.0));
        for n in start..=step {
            self.db = decay * self.db + sigma * self.gaussian(n);
        }
        self.step = Some(step);
        self.db
    }
}

struct Entry {
    station: Station,
    sky: Fading,
    last_db: f64,
    warming: bool,
}

impl Station {
    fn order(self) -> (Service, u32, u64) {
        (self.service, self.khz, self.id)
    }
}

#[derive(Clone, Copy)]
struct Environment {
    rx: Position,
    sun: Sun,
    horizon: Horizon,
    cover: Cover,
}

#[derive(Clone, Copy)]
struct Signal {
    id: u64,
    db: f64,
    q: f64,
    night: f64,
    playable: bool,
}

impl Environment {
    fn signal(&self, st: Station, fading: Option<(&mut Fading, i64)>) -> Signal {
        let km = self.rx.distance_km(st.position);
        let mut night = 0.0;
        let field = match st.service {
            Service::Am => {
                night = self.sun.path_night(self.rx, st.position);
                let mut fade = 0.0;
                if km > 150.0 && night > 0.2 && st.kw >= 0.5 {
                    if let Some((sky, step)) = fading {
                        fade = sky.advance(step) * night;
                    }
                }
                am_field_dbu(st.kw, st.khz, km, night, fade)
            }
            _ => fm_field_dbu(st.kw, st.haat_m, km),
        };
        let loss =
            self.horizon
                .loss_db(st.service, self.rx.bearing_deg(st.position), km, st.haat_m);
        let db = field + shadow_db(st.id, self.rx, km) - loss - self.cover.loss_db(st.service);
        Signal {
            id: st.id,
            db,
            q: quality(st.service, db, night),
            night,
            playable: st.playable,
        }
    }
}

#[derive(Default)]
struct Channel {
    first: Option<Signal>,
    second: Option<Signal>,
    incumbent: Option<Signal>,
}

impl Channel {
    fn add(&mut self, signal: Signal, locked: Option<u64>) {
        if signal.q <= 0.0 {
            return;
        }
        if locked == Some(signal.id) {
            self.incumbent = Some(signal);
        }
        // Entries are ordered by ascending ID within a channel, including exact ties.
        if self.first.is_none_or(|s| signal.db > s.db) {
            self.second = self.first;
            self.first = Some(signal);
        } else if self.second.is_none_or(|s| signal.db > s.db) {
            self.second = Some(signal);
        }
    }
}

#[derive(Clone, Copy)]
struct Handoff {
    from: u64,
    from_gain: f64,
    to_gain: f64,
    elapsed: f64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum CatalogueError {
    TooManyStations,
    DuplicateId,
}

pub type Presets = [[Option<u32>; 6]; 4];

pub struct Tuner {
    seed: u64,
    entries: Vec<Entry>,
    band: Band,
    region: Region,
    dial: [u32; 3],
    presets: Presets,
    pose: Option<Pose>,
    age: f64,
    env: Option<Environment>,
    target: Horizon,
    locked: Option<u64>,
    leader: Option<u64>,
    lead_s: f64,
    handoff: Option<Handoff>,
    previous_voices: [Option<Voice>; 3],
    burst_pending: bool,
    settle_s: f64,
    scan: Option<bool>, // true seeks up
    dwell_s: f64,
    scan_warm: Option<u64>,
}

impl Tuner {
    pub fn new(seed: u64, region: Region) -> Self {
        Self {
            seed,
            entries: Vec::new(),
            band: Band::Fm1,
            region,
            dial: [
                region.grid(Service::Fm).snap(97100),
                region.grid(Service::Am).snap(1000),
                162550,
            ],
            presets: [[None; 6]; 4],
            pose: None,
            age: 0.0,
            env: None,
            target: Horizon::default(),
            locked: None,
            leader: None,
            lead_s: 0.0,
            handoff: None,
            previous_voices: [None; 3],
            burst_pending: false,
            settle_s: 0.0,
            scan: None,
            dwell_s: 0.0,
            scan_warm: None,
        }
    }

    /// Rebuild the channel index outside tick. A rejected catalogue leaves
    /// the current dial and its stations intact. Retained stations keep their OU histories.
    pub fn set_stations(&mut self, stations: &[Station]) -> Result<(), CatalogueError> {
        if stations.len() > MAX_STATIONS {
            return Err(CatalogueError::TooManyStations);
        }
        let mut entries: Vec<_> = stations
            .iter()
            .map(|&station| {
                let old = self
                    .entries
                    .binary_search_by_key(&station.order(), |e| e.station.order())
                    .ok()
                    .and_then(|i| self.entries.get(i));
                Entry {
                    station,
                    sky: old.map_or(Fading::new(self.seed ^ station.id), |e| e.sky),
                    last_db: old.map_or(f64::NAN, |e| e.last_db),
                    warming: false,
                }
            })
            .collect();
        entries.sort_unstable_by_key(|e| e.station.id);
        if entries
            .windows(2)
            .any(|pair| pair[0].station.id == pair[1].station.id)
        {
            return Err(CatalogueError::DuplicateId);
        }
        entries.sort_unstable_by_key(|e| e.station.order());
        let dial = (self.band.service(), self.frequency_khz());
        let on_dial = |id| {
            entries
                .binary_search_by_key(&(dial.0, dial.1, id), |e| e.station.order())
                .ok()
                .and_then(|i| entries.get(i))
        };
        if self.locked.is_some_and(|id| on_dial(id).is_none()) {
            self.reset_capture();
        } else {
            for voice in &mut self.previous_voices {
                if voice.is_some_and(|v| !on_dial(v.id).is_some_and(|e| e.station.playable)) {
                    *voice = None;
                }
            }
            if self
                .handoff
                .is_some_and(|h| !on_dial(h.from).is_some_and(|e| e.station.playable))
            {
                self.handoff = None;
            }
        }
        self.entries = entries;
        self.scan_warm = None;
        Ok(())
    }

    pub fn band(&self) -> Band {
        self.band
    }
    pub fn frequency_khz(&self) -> u32 {
        self.dial[self.band.service() as usize]
    }
    /// The station list samples the same receiver environment without advancing its fade or capture.
    pub fn station_quality(&self, station: Station) -> f64 {
        self.env.map_or(0.0, |env| env.signal(station, None).q)
    }

    pub fn presets(&self) -> &Presets {
        &self.presets
    }

    fn reset_capture(&mut self) {
        self.locked = None;
        self.leader = None;
        self.lead_s = 0.0;
        self.handoff = None;
        self.previous_voices = [None; 3];
    }

    pub fn set_region(&mut self, region: Region) {
        if self.region == region {
            return;
        }
        self.region = region;
        for service in [Service::Fm, Service::Am, Service::Wb] {
            let dial = &mut self.dial[service as usize];
            *dial = region.grid(service).snap(*dial);
        }
        self.stop_scan();
        self.reset_capture();
    }

    pub fn set_band(&mut self, band: Band) {
        if self.band == band {
            return;
        }
        self.band = band;
        self.tune(self.frequency_khz());
    }

    fn set_frequency(&mut self, khz: u32) {
        let service = self.band.service();
        self.dial[service as usize] = self.region.grid(service).snap(khz);
        self.reset_capture();
        self.burst_pending = true;
        self.settle_s = 0.0;
    }
    pub fn tune(&mut self, khz: u32) {
        self.stop_scan();
        self.set_frequency(khz);
    }
    pub fn step(&mut self, count: i32) {
        let f = self
            .region
            .grid(self.band.service())
            .step(self.frequency_khz(), count);
        self.tune(f);
        self.settle_s = 0.4;
    }

    /// Preset buttons are numbered 1–6. FM banks share a dial and have separate memories.
    pub fn store(&mut self, button: usize) -> bool {
        let f = self.frequency_khz();
        if let Some(slot) = button
            .checked_sub(1)
            .and_then(|i| self.presets[self.band as usize].get_mut(i))
        {
            *slot = Some(f);
            true
        } else {
            false
        }
    }
    pub fn recall(&mut self, button: usize) -> bool {
        if let Some(&Some(f)) = button
            .checked_sub(1)
            .and_then(|i| self.presets[self.band as usize].get(i))
        {
            if self.region.grid(self.band.service()).snap(f) == f {
                self.tune(f);
                return true;
            }
        }
        false
    }

    // Measure one median field per transmitter on command. A channel counts only
    // when its strongest carrier has audio. Skip off-grid entries rather than aliasing them.
    fn stations_on_dial(&self, service: Service) -> impl Iterator<Item = (u32, Signal)> + '_ {
        let range = service_entries(&self.entries, service);
        let grid = self.region.grid(service);
        let threshold = match service {
            Service::Fm => 0.40,
            Service::Am => 0.33,
            Service::Wb => 0.30,
        };
        range
            .chunk_by(|a, b| a.station.khz == b.station.khz)
            .filter_map(move |group| {
                let env = self.env.as_ref()?;
                let f = group.first()?.station.khz;
                if !self.fresh() || grid.snap(f) != f {
                    return None;
                }
                let mut best: Option<Signal> = None;
                for entry in group {
                    let signal = env.signal(entry.station, None);
                    if best.is_none_or(|old| signal.db > old.db) {
                        best = Some(signal);
                    }
                }
                best.filter(|s| s.q >= threshold && s.playable)
                    .map(|s| (f, s))
            })
    }

    fn next(&self, up: bool) -> Option<(u32, u64)> {
        let dial = self.frequency_khz();
        self.stations_on_dial(self.band.service())
            .min_by_key(|(f, _)| {
                if up {
                    (*f <= dial, *f)
                } else {
                    (*f >= dial, u32::MAX - *f)
                }
            })
            .map(|(f, s)| (f, s.id))
    }

    pub fn seek(&mut self, up: bool) -> bool {
        self.stop_scan();
        if let Some((f, _)) = self.next(up) {
            self.set_frequency(f);
            true
        } else {
            false
        }
    }

    pub fn start_scan(&mut self, up: bool) -> bool {
        if !self.seek(up) {
            return false;
        }
        self.scan = Some(up);
        self.dwell_s = 0.0;
        self.scan_warm = self.next(up).map(|(_, id)| id);
        true
    }
    pub fn stop_scan(&mut self) {
        self.scan = None;
        self.scan_warm = None;
    }

    /// Choose distinct playable channels by field strength, breaking ties by
    /// lower frequency. Order the chosen six numerically within each bank.
    pub fn auto_store(&mut self) -> bool {
        self.stop_scan();
        let mut stored = false;
        for (service, banks) in [
            (Service::Fm, &[Band::Fm1, Band::Fm2][..]),
            (Service::Am, &[Band::Am][..]),
            (Service::Wb, &[Band::Wb][..]),
        ] {
            let mut best = [(f64::NEG_INFINITY, 0u32); 12];
            let slots = &mut best[..6 * banks.len()];
            for (f, s) in self.stations_on_dial(service) {
                if let Some(i) = slots.iter().position(|&(db, _)| s.db > db) {
                    slots[i..].rotate_right(1);
                    slots[i] = (s.db, f);
                }
            }
            if slots[0].1 == 0 {
                continue;
            }
            stored = true;
            for (bank, picks) in banks.iter().zip(slots.chunks_exact_mut(6)) {
                picks.sort_unstable_by_key(|&(_, f)| if f == 0 { u32::MAX } else { f });
                for (preset, &(_, f)) in self.presets[*bank as usize].iter_mut().zip(picks.iter()) {
                    *preset = (f != 0).then_some(f);
                }
            }
        }
        stored
    }

    fn fresh(&self) -> bool {
        self.pose.is_some() && self.age <= STALE_S
    }

    fn capture(&mut self, channel: &Channel, dt: f64) -> Option<Signal> {
        let Some(top) = channel.first else {
            self.reset_capture();
            return None;
        };
        let mut chosen = top;
        if let Some(cur) = channel.incumbent {
            if top.id != cur.id && top.db > cur.db + 3.0 {
                if self.leader != Some(top.id) {
                    self.leader = Some(top.id);
                    self.lead_s = 0.0;
                } else {
                    self.lead_s += dt;
                }
                if self.lead_s < HOLD_S {
                    chosen = cur;
                }
            } else {
                self.leader = None;
                self.lead_s = 0.0;
                chosen = cur;
            }
        }
        if self.locked != Some(chosen.id) {
            let previous_gain = |id| {
                self.previous_voices
                    .iter()
                    .flatten()
                    .find(|v| v.id == id)
                    .map_or(0.0, |v| v.target_gain)
            };
            self.handoff = self
                .locked
                .filter(|&old| previous_gain(old) > 0.0 && chosen.playable)
                .map(|old| Handoff {
                    from: old,
                    from_gain: previous_gain(old),
                    to_gain: previous_gain(chosen.id),
                    elapsed: 0.0,
                });
            self.leader = None;
            self.lead_s = 0.0;
        }
        self.locked = Some(chosen.id);
        Some(chosen)
    }

    // Advance the receiver clock and apply the latest fix and cached DEM.
    // A discontinuous pose cannot contribute time to capture or fading.
    fn advance(&mut self, input: Tick<'_>) -> (bool, f64) {
        let dt = if input.dt_s.is_finite() {
            input.dt_s.max(0.0)
        } else {
            0.0
        };
        let teleported = self
            .pose
            .zip(input.pose)
            .is_some_and(|(old, new)| old.position.distance_km(new.position) > 2.0);
        let resume = self.age > STALE_S || dt > STALE_S;
        let elapsed = if teleported || resume || self.pose.is_none() {
            0.0
        } else {
            dt
        };
        self.age = if input.pose.is_some() {
            0.0
        } else {
            self.age + dt
        };
        self.pose = input.pose.or(self.pose);
        self.settle_s = (self.settle_s - dt).max(0.0);
        if let Some(h) = &mut self.handoff {
            h.elapsed += dt;
            if h.elapsed >= HANDOFF_S {
                self.handoff = None;
            }
        }
        if teleported {
            self.env = None;
            self.target = Horizon::default();
            self.scan_warm = None;
            self.reset_capture();
            for e in &mut self.entries {
                e.sky = Fading::new(self.seed ^ e.station.id);
                e.last_db = f64::NAN;
                e.warming = false;
            }
            self.burst_pending = true;
        } else if resume {
            self.leader = None;
            self.lead_s = 0.0;
        }

        if let Some(pose) = self.pose.filter(|_| self.fresh()) {
            let sun = Sun::at_utc(input.utc_seconds);
            let env = self.env.get_or_insert(Environment {
                rx: pose.position,
                sun,
                horizon: Horizon::default(),
                cover: Cover::default(),
            });
            env.rx = pose.position;
            env.sun = sun;
            if let Some(h) = input.horizon {
                self.target = *h;
            }
            env.horizon.follow(&self.target, elapsed);
            env.cover
                .update(input.cover_fraction, pose.speed_mps, elapsed);
            if let Some(up) = self.scan {
                self.dwell_s += dt;
                if self.dwell_s >= SCAN_DWELL_S {
                    self.start_scan(up);
                }
            }
        } else {
            self.reset_capture();
        }
        (teleported, elapsed)
    }

    /// Updates only the tuned channel on ordinary ticks. A scan dwell boundary
    /// also walks the band's sorted channel groups. All work buffers are fixed size.
    pub fn tick(&mut self, input: Tick<'_>) -> Reception {
        let step = input
            .utc_seconds
            .saturating_mul(4)
            .saturating_add(i64::from(input.utc_millis.min(999) / 250));
        let (teleported, elapsed) = self.advance(input);
        let service = self.band.service();
        let mut out = Reception {
            band: self.band,
            khz: self.frequency_khz(),
            primary: None,
            q: 0.0,
            stereo: 0.0,
            night: 0.0,
            het: 0.0,
            het_hz: 0,
            burst: std::mem::take(&mut self.burst_pending) || self.settle_s > 0.0,
            muted: !self.fresh() || self.settle_s > 0.0,
            scanning: self.scan.is_some(),
            teleported,
            tunnel_m: 0.0,
            handoff_remaining_s: 0.0,
            voices: [None; 3],
        };
        let Some(env) = self.env.filter(|_| self.fresh()) else {
            return out;
        };
        out.tunnel_m = env.cover.tunnel_m();
        out.night = unit(-env.sun.elevation_deg(env.rx) / 12.0);
        let dial = (service, out.khz);
        let start = self
            .entries
            .partition_point(|e| (e.station.service, e.station.khz) < dial);
        let end = self
            .entries
            .partition_point(|e| (e.station.service, e.station.khz) <= dial);
        let mut channel = Channel::default();
        for e in &mut self.entries[start..end] {
            let s = env.signal(e.station, Some((&mut e.sky, step)));
            e.warming = s.playable && s.q > 0.0 && s.db > e.last_db;
            e.last_db = s.db;
            channel.add(s, self.locked);
        }
        let primary = self.capture(&channel, elapsed);
        if let Some(p) = primary {
            out.primary = Some(p.id);
            out.q = p.q;
            if service == Service::Am {
                out.night = p.night;
            }
            let second = channel
                .first
                .filter(|s| s.id != p.id)
                .or(channel.second.filter(|s| s.id != p.id));
            out.mix(p, second, self.handoff);
            if !out.muted {
                let audible = |id| out.voices.iter().flatten().any(|v| v.id == id);
                let rising = self.entries[start..end]
                    .iter()
                    .filter(|e| {
                        e.warming && (e.last_db - p.db).abs() <= 15.0 && !audible(e.station.id)
                    })
                    .max_by(|a, b| a.last_db.total_cmp(&b.last_db))
                    .map(|e| e.station.id);
                if let Some(id) = rising.or(self.scan_warm.filter(|&id| !audible(id))) {
                    out.voices[2] = Some(Voice {
                        id,
                        gain: 0.0,
                        target_gain: 0.0,
                        warm: true,
                    });
                }
            }
        }
        self.previous_voices = out.voices;
        out
    }
}

fn service_entries(entries: &[Entry], service: Service) -> &[Entry] {
    let lo = entries.partition_point(|e| e.station.service < service);
    let hi = entries.partition_point(|e| e.station.service <= service);
    &entries[lo..hi]
}

impl Reception {
    fn mix(&mut self, p: Signal, second: Option<Signal>, handoff: Option<Handoff>) {
        let service = self.band.service();
        let voice = |id, gain| Voice {
            id,
            gain,
            target_gain: gain,
            warm: false,
        };
        if p.playable {
            self.voices[0] = Some(voice(p.id, 1.0));
        }
        if let Some(s) = second {
            let delta = (p.db - s.db).abs();
            let am = service == Service::Am;
            let window = if am { 15.0 } else { 10.0 };
            let overlap = unit(1.0 - delta / window);
            if overlap > 0.0 {
                if am {
                    self.het = overlap * (0.5 + 0.5 * p.night);
                    self.het_hz = 300 + ((p.id ^ s.id) % 900) as u16;
                } else {
                    self.q *= 1.0 - 0.25 * overlap;
                }
                if s.playable {
                    self.voices[1] = Some(voice(s.id, s.q * overlap * if am { 0.55 } else { 0.4 }));
                }
            }
        }
        if service == Service::Fm {
            self.stereo = unit((self.q - 0.55) / 0.3);
        }
        if self.muted {
            self.voices = [None; 3];
            return;
        }
        if let Some(h) = handoff {
            let remaining = 1.0 - h.elapsed / HANDOFF_S;
            self.handoff_remaining_s = HANDOFF_S - h.elapsed;
            if let Some(v) = &mut self.voices[0] {
                v.gain = v.target_gain + remaining * (h.to_gain - v.target_gain);
            }
            let target = self.voices[1]
                .filter(|v| v.id == h.from)
                .map_or(0.0, |v| v.target_gain);
            self.voices[1] = Some(Voice {
                id: h.from,
                gain: target + remaining * (h.from_gain - target),
                target_gain: target,
                warm: false,
            });
        }
    }
}
