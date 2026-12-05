//! Earth Radio in live-serve (R1_PLAN 1.1, 2.3, 3.1-3.4; slice S6): the `{"radio": ...}` line, up to [`SLOTS`]
//! stream slots (native/radio `stream`: slot.rs S4, station.rs), the receiver (native/radio dsp.rs, S5), and the mix
//! into the ONE output stream the weather plays on (audio.rs: a [`BusSource`] on the stereo bus).
//!
//! Threads:
//! - **stdin / main loop** (serve.rs): parses each radio line ([`parse`]), [`RadioLive::apply`] starts or stops slots,
//!   [`RadioLive::tick`] runs the heartbeat, closes and retries, and publishes the controls to the worker.
//! - **one thread per slot** (normal priority): urlrule-checked connects, playlists / HLS, the decoder into the slot's
//!   2 s PCM ring (station.rs). Blocking I/O with deadlines; a stop interrupts it.
//! - **the audio worker** (audio.rs, raised priority): [`Mixer::render`] per 512-frame block. It only TRIES the one
//!   lock it shares with the main loop and each slot's PCM lock (bounded spins, then silence for that block), never
//!   allocates, and never drops a slot handle (old ones are dropped by the main loop). While the radio is off it does
//!   one atomic load per block and nothing else.
//!
//! The line is a full snapshot, every field each time (the server's coalescing slot may drop any older one):
//! `on`, `quiet` (paused / unfocused), `music` (master x Music, the player's setting: 0..1), `vol` (head unit x
//! radioVolume: 0..2), `tone` {bass, treble} (dB, +-12), `ducks` [{flash, t0, depth (dB)}] on the UTC clock,
//! `voices` [{slot 0..2, key (the station key grammar), urls [<= 4], gain 0..1, warm}], `rf` {band FM/FM1/FM2/AM/WB,
//! present, q, stereo, night, het, hetHz, speed, mute, burst, alert}. A tune is a voice with a new key or URL list,
//! a stop is a voice left out (or `on: false`), the volume and tone are their fields, and a tick is the rf part.
//! Unknown fields are ignored; numbers are clamped; a voice with a bad key, a bad slot or no URL that passes urlrule's
//! syntax check is dropped. Every URL becomes a `StreamUrl` here (urlrule), and the slot thread checks it again
//! with DNS (every address public) before any connect: a line never turns into a connect any other way.
//!
//! Timing (R1_PLAN 3.4): the radio fades over HANG_FADE_S once no radio line came for HEARTBEAT_S (a hung game or
//! server), its slots close after HANG_CLOSE_S without lines and reopen on the next line. Quiet fades in QUIET_FADE_S;
//! slots stay open QUIET_CLOSE_S for a fast resume. A voice's gain ramps over VOICE_RAMP_S (the handoff crossfade;
//! both decoders keep running). A stream underrun ramps that voice out in 1.5 ms and back in over 10 ms; the
//! receiver's noise at the station's q keeps playing under it (a weak-signal sound, not a gap).

use crate::audio::{BusSource, SourceFactory};
use crate::proto::Json;
use crate::thunderlive::{duck_envelope, Duck};
use radio::dsp::{Controls as Rf, Receiver};
use radio::key::StationKey;
use radio::propagation::Service;
use radio::stream::decode::{Codec, Failure, OUTPUT_RATE};
#[cfg(feature = "radio-fixture")]
use radio::stream::fixture::{FixtureResolver, FixtureTransport};
use radio::stream::http::TcpTransport;
use radio::stream::slot::{Slot, State, Tap};
use radio::stream::station::{self, Report};
use radio::urlrule::{StreamUrl, SystemResolver};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, TryLockError};
use std::time::{Duration, Instant};

pub const SLOTS: usize = 3;
pub const MAX_URLS: usize = station::MAX_URLS;
pub const MAX_URL_BYTES: usize = radio::urlrule::MAX_URL_BYTES;
pub const MAX_DUCKS: usize = 8;
/// No radio line for this long: the radio fades (RADIO_HEARTBEAT_S; longer than the weather's 1 s so a world-gen
/// hitch does not chop the music).
pub const HEARTBEAT_S: f64 = 2.0;
pub const HANG_FADE_S: f64 = 0.5;
/// ... and its slots close (no bandwidth while hung); the next line reopens them.
pub const HANG_CLOSE_S: f64 = 30.0;
pub const QUIET_FADE_S: f64 = 0.3;
pub const QUIET_CLOSE_S: f64 = 60.0;
pub const OFF_FADE_S: f64 = 0.15;
pub const VOICE_RAMP_S: f64 = 0.15;
pub const LEVEL_SMOOTH_S: f64 = 0.05;
/// A failed slot (its voice still wanted) is opened again after these waits, the next URL first; then it stays failed
/// until its key or URLs change.
pub const RETRY_S: [f64; 5] = [2.0, 5.0, 15.0, 30.0, 60.0];
/// A slot playing this long without a failure has its retries back (a healthy station is never given up on for
/// failures hours apart).
pub const HEALTHY_S: f64 = 60.0;
pub const BLOCK: usize = 512;
const FS: f32 = OUTPUT_RATE as f32;
const SPINS: usize = 64;
const RISE: usize = 441; // 10 ms back in after an underrun
const FALL: usize = 64; // 1.5 ms out before the ring ran dry

const _: () = assert!(OUTPUT_RATE == 44_100, "the slots' rate is the engine rate (live.rs FS)");
// a line can hold 3 voices x 4 URLs x 2 KB (plus the rest) within MAX_LINE
const _: () = assert!(SLOTS * MAX_URLS * (MAX_URL_BYTES + 3) + 4096 < crate::proto::MAX_LINE);

// ---------------------------------------------------------------- the line

#[derive(Clone, Debug, PartialEq)]
pub struct VoiceLine {
    pub key: StationKey,
    pub urls: Vec<StreamUrl>,
    pub gain: f64,
    pub warm: bool,
}

#[derive(Clone, Debug)]
pub struct RadioLine {
    pub on: bool,
    pub quiet: bool,
    pub music: f64,
    pub vol: f64,
    pub ducks: Vec<Duck>,
    pub voices: [Option<VoiceLine>; SLOTS],
    pub rf: Rf,
    /// how many voices or URLs were dropped (bad key, slot, URL), for the state line
    pub dropped: u32,
}

fn c01(j: &Json, k: &str, d: f64) -> f64 {
    j.num(k).unwrap_or(d).clamp(0.0, 1.0)
}

/// The value of a line's `radio` field, validated (module doc).
pub fn parse(j: &Json) -> Result<RadioLine, String> {
    if !matches!(j, Json::Obj(_)) {
        return Err("radio: not an object".into());
    }
    let mut dropped = 0u32;
    let mut ducks = Vec::new();
    if let Some(Json::Arr(a)) = j.get("ducks") {
        for d in a.iter().take(MAX_DUCKS) {
            match (d.num("flash"), d.num("t0")) {
                (Some(from), Some(t0)) => ducks.push(Duck {
                    from,
                    t0,
                    depth_db: d.num("depth").unwrap_or(0.0).clamp(-40.0, 0.0),
                }),
                _ => dropped += 1,
            }
        }
    }
    let mut voices: [Option<VoiceLine>; SLOTS] = Default::default();
    if let Some(Json::Arr(a)) = j.get("voices") {
        for v in a.iter().take(SLOTS * 2) {
            let slot = v.num("slot").filter(|s| s.fract() == 0.0 && (0.0..SLOTS as f64).contains(s));
            let key = v.str("key").and_then(|k| k.parse::<StationKey>().ok());
            let (Some(slot), Some(key)) = (slot, key) else {
                dropped += 1;
                continue;
            };
            let slot = slot as usize;
            if voices[slot].is_some() {
                dropped += 1;
                continue;
            }
            let mut urls = Vec::new();
            if let Some(Json::Arr(us)) = v.get("urls") {
                for u in us.iter().take(MAX_URLS) {
                    match u {
                        Json::Str(s) if s.len() <= MAX_URL_BYTES => match StreamUrl::parse(s) {
                            Ok(url) => urls.push(url),
                            Err(_) => dropped += 1,
                        },
                        _ => dropped += 1,
                    }
                }
            }
            if urls.is_empty() {
                dropped += 1;
                continue;
            }
            voices[slot] = Some(VoiceLine { key, urls, gain: c01(v, "gain", 0.0), warm: v.bool("warm").unwrap_or(false) });
        }
    }
    let rf_j = j.get("rf").cloned().unwrap_or(Json::Obj(Vec::new()));
    let tone = j.get("tone").cloned().unwrap_or(Json::Obj(Vec::new()));
    let band = match rf_j.str("band") {
        Some("AM") => Service::Am,
        Some("WB") => Service::Wb,
        _ => Service::Fm,
    };
    let rf = Rf {
        band,
        present: rf_j.bool("present").unwrap_or(false),
        q: c01(&rf_j, "q", 0.0) as f32,
        stereo: c01(&rf_j, "stereo", 0.0) as f32,
        night: c01(&rf_j, "night", 0.0) as f32,
        het: c01(&rf_j, "het", 0.0) as f32,
        het_hz: rf_j.num("hetHz").unwrap_or(0.0).clamp(0.0, 5000.0) as f32,
        speed_mps: rf_j.num("speed").unwrap_or(0.0).clamp(0.0, 150.0) as f32,
        muted: rf_j.bool("mute").unwrap_or(false),
        burst: rf_j.bool("burst").unwrap_or(false),
        alert: rf_j.bool("alert").unwrap_or(false),
        bass_db: tone.num("bass").unwrap_or(0.0).clamp(-12.0, 12.0) as f32,
        treble_db: tone.num("treble").unwrap_or(0.0).clamp(-12.0, 12.0) as f32,
    };
    Ok(RadioLine {
        on: j.bool("on").unwrap_or(false),
        quiet: j.bool("quiet").unwrap_or(false),
        music: c01(j, "music", 1.0),
        vol: j.num("vol").unwrap_or(1.0).clamp(0.0, 2.0),
        ducks,
        voices,
        rf,
        dropped,
    })
}

// ---------------------------------------------------------------- shared with the worker

/// The worker's controls (all Copy: copied out under the lock, used after it).
#[derive(Clone, Copy, Debug)]
struct Ctl {
    /// music x vol
    level: f32,
    /// the fade's target, 0 or 1, and its length
    env_target: f32,
    fade_s: f32,
    gains: [f32; SLOTS],
    rf: Rf,
    ducks: [Option<Duck>; MAX_DUCKS],
}

impl Default for Ctl {
    fn default() -> Self {
        Ctl { level: 0.0, env_target: 0.0, fade_s: OFF_FADE_S as f32, gains: [0.0; SLOTS], rf: Rf::default(), ducks: [None; MAX_DUCKS] }
    }
}

#[derive(Default)]
struct MixState {
    ctl: Ctl,
    taps: [Option<Tap>; SLOTS],
}

/// What the main loop and the worker share.
#[derive(Default)]
pub struct Shared {
    mix: Mutex<MixState>,
    /// the radio is on: the worker renders (off and faded out: one load per block, nothing else)
    wanted: AtomicBool,
    pub underruns: AtomicU64,
    pub contended: AtomicU64,
    pub blocks: AtomicU64,
}

fn try_lock_spin<T>(m: &Mutex<T>) -> Option<MutexGuard<'_, T>> {
    for _ in 0..SPINS {
        match m.try_lock() {
            Ok(g) => return Some(g),
            Err(TryLockError::Poisoned(e)) => return Some(e.into_inner()),
            Err(TryLockError::WouldBlock) => std::hint::spin_loop(),
        }
    }
    None
}

/// The worker's side: the receiver and the gains, one block at a time.
pub struct Mixer {
    shared: Arc<Shared>,
    ctl: Ctl,
    rx: Receiver,
    sum: Vec<[f32; 2]>,
    scratch: Vec<[f32; 2]>,
    gain: [f32; SLOTS],
    aenv: [f32; SLOTS],
    full: [bool; SLOTS],
    env: f32,
    level: f32,
    level_a: f32,
    duck_prev: f32,
}

impl Mixer {
    pub fn new(shared: Arc<Shared>, seed: u32) -> Mixer {
        Mixer {
            shared,
            ctl: Ctl::default(),
            rx: Receiver::new(seed),
            sum: vec![[0.0; 2]; BLOCK],
            scratch: vec![[0.0; 2]; BLOCK],
            gain: [0.0; SLOTS],
            aenv: [0.0; SLOTS],
            full: [false; SLOTS],
            env: 0.0,
            level: 0.0,
            level_a: (1.0 - crate::m::exp(-1.0 / (LEVEL_SMOOTH_S * FS as f64))) as f32,
            duck_prev: 1.0,
        }
    }

    fn duck(&self, t: f64) -> f32 {
        let mut g = 1.0f64;
        for k in self.ctl.ducks.iter().flatten() {
            let (e, _) = duck_envelope(k, t);
            if e > 0.0 {
                g = g.min(crate::m::undb(k.depth_db * e));
            }
        }
        g as f32
    }

    /// Add voice `i`'s pulled `count` frames (of `n`) into the sum at its ramped gain, ramping its audio out just
    /// before the ring ran dry and back in after.
    fn add_voice(&mut self, i: usize, count: usize, n: usize) {
        let target = self.ctl.gains[i];
        let step = 1.0 / (VOICE_RAMP_S as f32 * FS);
        let fall = if count < n { count.min(FALL) } else { 0 };
        for k in 0..n {
            self.gain[i] += (target - self.gain[i]).clamp(-step, step);
            if k < count {
                self.aenv[i] = (self.aenv[i] + 1.0 / RISE as f32).min(1.0);
                let mut a = self.aenv[i];
                if fall > 0 && k + fall >= count {
                    a *= (count - k) as f32 / fall as f32;
                }
                let g = a * self.gain[i];
                let [l, r] = self.scratch[k];
                self.sum[k][0] += l * g;
                self.sum[k][1] += r * g;
            } else {
                self.aenv[i] = 0.0;
            }
        }
    }
}

impl BusSource for Mixer {
    fn render(&mut self, out: &mut [[f32; 2]], t_out: f64) -> bool {
        let n = out.len().min(BLOCK);
        if !self.shared.wanted.load(Ordering::Acquire) && self.env == 0.0 {
            return false;
        }
        for s in self.sum[..n].iter_mut() {
            *s = [0.0; 2];
        }
        let shared = self.shared.clone();
        match try_lock_spin(&shared.mix) {
            Some(st) => {
                self.ctl = st.ctl;
                if self.env == 0.0 && self.ctl.env_target == 0.0 {
                    return false;
                }
                for i in 0..SLOTS {
                    let count = match &st.taps[i] {
                        Some(tap) => match tap.try_pull(&mut self.scratch[..n]) {
                            Some(c) => {
                                // (an underrun: the ring ran dry while the stream goes on; not its end or a failure)
                                if c < n
                                    && self.full[i]
                                    && tap.try_status().is_some_and(|s| s.state == State::Rebuffering)
                                {
                                    self.shared.underruns.fetch_add(1, Ordering::Relaxed);
                                }
                                self.full[i] = c == n;
                                c
                            }
                            None => {
                                self.shared.contended.fetch_add(1, Ordering::Relaxed);
                                0
                            }
                        },
                        None => {
                            self.full[i] = false;
                            0
                        }
                    };
                    self.add_voice(i, count, n);
                }
            }
            None => {
                self.shared.contended.fetch_add(1, Ordering::Relaxed);
                for i in 0..SLOTS {
                    self.add_voice(i, 0, n);
                }
            }
        }
        self.rx.process(&mut self.sum[..n], &self.ctl.rf);
        let step = 1.0 / (self.ctl.fade_s.max(0.01) * FS);
        let d1 = self.duck(t_out + n as f64 / FS as f64);
        for (k, (o, s)) in out[..n].iter_mut().zip(&self.sum[..n]).enumerate() {
            self.env += (self.ctl.env_target - self.env).clamp(-step, step);
            self.level += (self.ctl.level - self.level) * self.level_a;
            let duck = self.duck_prev + (d1 - self.duck_prev) * (k as f32 / n as f32);
            let g = self.env * self.level * duck;
            *o = [s[0] * g, s[1] * g];
        }
        self.duck_prev = d1;
        self.shared.blocks.fetch_add(1, Ordering::Relaxed);
        true
    }
}

// ---------------------------------------------------------------- the main loop's side

/// Where the slots connect: the network (urlrule's system resolver, TCP + rustls), or (feature `radio-fixture`,
/// never in a release build) the offline fixture files.
#[derive(Clone)]
pub enum Net {
    System,
    #[cfg(feature = "radio-fixture")]
    Fixture(FixtureTransport),
}


impl Net {
    fn spawn(&self, slot: &mut Slot, name: String, urls: Vec<StreamUrl>, report: Arc<Mutex<Report>>) -> std::io::Result<()> {
        let net = self.clone();
        slot.spawn(name, move |worker| {
            let _ = match net {
                Net::System => match TcpTransport::new() {
                    Ok(t) => station::play(worker, &urls, t, SystemResolver, &report),
                    Err(_) => {
                        worker.fail(Failure::Connection);
                        Err(Failure::Connection)
                    }
                },
                #[cfg(feature = "radio-fixture")]
                Net::Fixture(fx) => station::play(worker, &urls, fx, FixtureResolver, &report),
            };
        })
    }
}

#[derive(Default)]
struct SlotCtl {
    slot: Slot,
    want: Option<VoiceLine>,
    report: Arc<Mutex<Report>>,
    tries: usize,
    rotate: usize,
    retry_at: Option<Instant>,
    /// closed by a hang or a long quiet: reopened by the next good line
    parked: bool,
    connects: u64,
    /// when the main loop first saw it playing since its last failure or open
    playing_since: Option<Instant>,
}

pub struct RadioLive {
    shared: Arc<Shared>,
    slots: [SlotCtl; SLOTS],
    net: Net,
    seed: u32,
    line: Option<RadioLine>,
    last_line: Option<Instant>,
    quiet_since: Option<Instant>,
    stale: bool,
    pub lines: u64,
    pub bad_lines: u64,
    pub dropped: u64,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn secs(a: Instant, b: Instant) -> f64 {
    b.saturating_duration_since(a).as_secs_f64()
}

impl RadioLive {
    pub fn new(net: Net, seed: u32) -> RadioLive {
        RadioLive {
            shared: Arc::new(Shared::default()),
            slots: Default::default(),
            net,
            seed,
            line: None,
            last_line: None,
            quiet_since: None,
            stale: true,
            lines: 0,
            bad_lines: 0,
            dropped: 0,
        }
    }

    /// The worker's source for audio::open (a fresh mixer at each device open).
    pub fn factory(&self) -> SourceFactory {
        let (shared, seed) = (self.shared.clone(), self.seed);
        Arc::new(move || Box::new(Mixer::new(shared.clone(), seed)) as Box<dyn BusSource>)
    }

    #[cfg_attr(not(test), allow(dead_code))]
    pub fn shared(&self) -> &Arc<Shared> {
        &self.shared
    }

    pub fn is_on(&self) -> bool {
        self.line.as_ref().is_some_and(|l| l.on)
    }

    fn connect(&mut self, i: usize) -> bool {
        let s = &mut self.slots[i];
        let Some(want) = s.want.as_ref() else { return false };
        let mut urls = want.urls.clone();
        let len = urls.len();
        let retrying = s.retry_at.is_some();
        if len > 0 {
            urls.rotate_left((s.rotate + usize::from(retrying)) % len);
        }
        let report = Arc::new(Mutex::new(Report::default()));
        match self.net.spawn(&mut s.slot, format!("radio-slot{i}"), urls, report.clone()) {
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => return false,
            Err(e) => {
                elog!("live-serve: radio: no slot thread: {e}");
            }
            Ok(()) => {}
        }
        if retrying {
            s.tries += 1;
            s.rotate += 1;
        }
        s.report = report;
        s.retry_at = None;
        s.parked = false;
        s.connects += 1;
        s.playing_since = None;
        elog!("live-serve: radio: slot {i} opens {:?} ({} URLs, try {})", want.key.as_str(), len, s.tries + 1);
        true
    }

    /// A radio line: start, stop or keep each slot, then publish the controls.
    pub fn apply(&mut self, line: RadioLine, now: Instant) {
        self.lines += 1;
        self.dropped += line.dropped as u64;
        self.last_line = Some(now);
        self.stale = false;
        self.quiet_since = if line.on && line.quiet { Some(self.quiet_since.unwrap_or(now)) } else { None };
        for i in 0..SLOTS {
            let desired = if line.on { line.voices[i].clone() } else { None };
            let s = &mut self.slots[i];
            let same = match (&s.want, &desired) {
                (Some(a), Some(b)) => a.key == b.key && a.urls == b.urls,
                (None, None) => true,
                _ => false,
            };
            if !same {
                s.slot.stop();
                s.report = Arc::default();
                s.want = desired;
                s.tries = 0;
                s.rotate = 0;
                s.retry_at = None;
                s.parked = false;
                if s.want.is_some() {
                    self.connect(i);
                }
            } else {
                s.want = desired;
                if s.parked && s.want.is_some() && !line.quiet {
                    s.parked = false;
                    s.retry_at = None;
                    self.connect(i);
                }
            }
        }
        self.line = Some(line);
        self.publish(now);
    }

    /// Every pass of the main loop (about 20 Hz): the heartbeat, closes and retries.
    pub fn tick(&mut self, now: Instant) {
        if !self.is_on() {
            return;
        }
        let since = self.last_line.map_or(f64::INFINITY, |t| secs(t, now));
        let stale = since > HEARTBEAT_S;
        let quiet_for = self.quiet_since.map_or(0.0, |t| secs(t, now));
        let park = since > HANG_CLOSE_S || quiet_for > QUIET_CLOSE_S;
        let mut changed = stale != self.stale;
        self.stale = stale;
        for i in 0..SLOTS {
            let s = &mut self.slots[i];
            if s.want.is_none() {
                continue;
            }
            if park {
                if !s.parked {
                    s.slot.stop();
                    s.parked = true;
                    changed = true;
                    elog!("live-serve: radio: slot {i} closed ({})", if since > HANG_CLOSE_S { "no radio line" } else { "quiet" });
                }
                continue;
            }
            if s.parked {
                continue;
            }
            let state = s.slot.status().state;
            if state == State::Idle {
                changed |= self.connect(i);
                continue;
            }
            match state {
                State::Playing | State::Rebuffering => {
                    let since = *s.playing_since.get_or_insert(now);
                    if s.tries > 0 && secs(since, now) >= HEALTHY_S && state == State::Playing {
                        elog!("live-serve: radio: slot {i} healthy for {HEALTHY_S:.0} s; its retries are back");
                        s.tries = 0;
                    }
                }
                _ => s.playing_since = None,
            }
            if let State::Failed(f) = state {
                match s.retry_at {
                    None if s.tries < RETRY_S.len() => {
                        let why = lock(&s.report).reason.map(|r| r.word()).unwrap_or_else(|| failure_word(f));
                        elog!("live-serve: radio: slot {i} failed ({why}); again in {:.0} s", RETRY_S[s.tries]);
                        s.retry_at = Some(now + Duration::from_secs_f64(RETRY_S[s.tries]));
                    }
                    Some(t) if now >= t => {
                        changed |= self.connect(i);
                    }
                    _ => {}
                }
            }
        }
        if changed {
            self.publish(now);
        }
    }

    /// Everything stops (EOF, the process ending): slots closed, the radio faded.
    pub fn stop_all(&mut self, now: Instant) {
        for s in self.slots.iter_mut() {
            s.slot.stop();
            s.want = None;
        }
        if let Some(l) = self.line.as_mut() {
            l.on = false;
        }
        self.publish(now);
    }

    fn publish(&mut self, now: Instant) {
        let (ctl, on) = match &self.line {
            None => (Ctl::default(), false),
            Some(l) => {
                let quiet = l.on && l.quiet;
                let stale = self.last_line.is_none_or(|t| secs(t, now) > HEARTBEAT_S);
                let fade = if !l.on {
                    OFF_FADE_S
                } else if stale {
                    HANG_FADE_S
                } else {
                    QUIET_FADE_S
                };
                let mut gains = [0.0f32; SLOTS];
                for (g, v) in gains.iter_mut().zip(&l.voices) {
                    if let Some(v) = v {
                        *g = if v.warm { 0.0 } else { v.gain as f32 };
                    }
                }
                let mut ducks = [None; MAX_DUCKS];
                for (d, k) in ducks.iter_mut().zip(&l.ducks) {
                    *d = Some(*k);
                }
                let ctl = Ctl {
                    level: (l.music * l.vol) as f32,
                    env_target: if l.on && !quiet && !stale { 1.0 } else { 0.0 },
                    fade_s: fade as f32,
                    gains,
                    rf: l.rf,
                    ducks,
                };
                (ctl, l.on)
            }
        };
        let mut taps: [Option<Tap>; SLOTS] = Default::default();
        for (t, s) in taps.iter_mut().zip(&self.slots) {
            if s.want.is_some() && !s.parked {
                *t = s.slot.tap();
            }
        }
        let old = {
            let mut st = lock(&self.shared.mix);
            st.ctl = ctl;
            std::mem::replace(&mut st.taps, taps)
        };
        // (the old taps are dropped here, never on the worker)
        drop(old);
        self.shared.wanted.store(on, Ordering::Release);
    }

    /// The state line's `radio` part (a JSON object). Keys are ASCII (validated); titles are cleaned and quoted.
    pub fn state_json(&self) -> String {
        let mut slots = Vec::new();
        // (one title per key: two slots can carry the same station, e.g. a voice and its warm twin; the lowest slot's)
        let mut rt: std::collections::BTreeMap<&str, String> = std::collections::BTreeMap::new();
        for (i, s) in self.slots.iter().enumerate() {
            let Some(want) = &s.want else { continue };
            let status = s.slot.status();
            let report = lock(&s.report).clone();
            let st = if s.parked {
                "closed"
            } else {
                match status.state {
                    State::Idle => "idle",
                    State::Connecting => "connecting",
                    State::Prebuffering => "buffering",
                    State::Playing => "playing",
                    State::Rebuffering => "rebuffering",
                    State::Failed(_) => "failed",
                }
            };
            let mut e = format!("{{\"slot\":{i},\"key\":{},\"st\":\"{st}\"", crate::proto::quote(want.key.as_str()));
            if let Some(a) = status.audio {
                let codec = match a.codec {
                    Codec::Mp3 => "mp3",
                    Codec::Aac => "aac",
                    Codec::Vorbis => "vorbis",
                    Codec::Flac => "flac",
                };
                e.push_str(&format!(",\"codec\":\"{codec}\",\"sr\":{},\"ch\":{}", a.sample_rate, a.channels));
            }
            e.push_str(&format!(",\"buf\":{:.2}", status.buffered_frames as f64 / OUTPUT_RATE as f64));
            if let Some(u) = report.url {
                e.push_str(&format!(",\"url\":{u},\"hls\":{}", report.hls));
            }
            e.push_str(&format!(",\"tries\":{}", s.tries));
            if let State::Failed(f) = status.state {
                let why = report.reason.map(|r| r.word()).unwrap_or_else(|| failure_word(f));
                e.push_str(&format!(",\"reason\":{}", crate::proto::quote(&why)));
            } else if let Some(r) = report.reason {
                e.push_str(&format!(",\"lastReason\":{}", crate::proto::quote(&r.word())));
            }
            e.push('}');
            slots.push(e);
            if let Some(t) = &report.title {
                rt.entry(want.key.as_str()).or_insert_with(|| t.clone());
            }
        }
        let ld = |a: &AtomicU64| a.load(Ordering::Relaxed);
        format!(
            "{{\"on\":{},\"slots\":[{}],\"rt\":{{{}}},\"underruns\":{},\"contended\":{},\"lines\":{},\"badLines\":{},\"dropped\":{}}}",
            self.is_on(),
            slots.join(","),
            rt.iter().map(|(k, t)| format!("{}:{}", crate::proto::quote(k), crate::proto::quote(t))).collect::<Vec<_>>().join(","),
            ld(&self.shared.underruns),
            ld(&self.shared.contended),
            self.lines,
            self.bad_lines,
            self.dropped
        )
    }
}

fn failure_word(f: Failure) -> String {
    match f {
        Failure::Connection => "connection".into(),
        Failure::Input(k) => format!("input {k:?}").to_lowercase(),
        Failure::EndOfStream => "ended".into(),
        Failure::Unsupported => "unsupported".into(),
        Failure::InvalidAudio => "invalid audio".into(),
        Failure::Limit => "limit".into(),
        Failure::DecoderPanic => "decoder panic".into(),
        Failure::Cancelled => "cancelled".into(),
    }
}

/// (tests) A worker's shared state playing one tap at full gain and quality.
#[cfg(test)]
pub(crate) fn shared_with_tap(tap: Tap) -> Arc<Shared> {
    let shared = Arc::new(Shared::default());
    {
        let mut st = lock(&shared.mix);
        st.taps[0] = Some(tap);
        st.ctl = Ctl {
            level: 1.0,
            env_target: 1.0,
            fade_s: QUIET_FADE_S as f32,
            gains: [1.0, 0.0, 0.0],
            rf: Rf { band: Service::Fm, present: true, q: 0.6, stereo: 1.0, ..Rf::default() },
            ducks: [Some(Duck { from: 0.0, t0: 0.5, depth_db: -6.0 }), None, None, None, None, None, None, None],
        };
    }
    shared.wanted.store(true, Ordering::Release);
    shared
}

// ---------------------------------------------------------------- radio-probe

/// Process CPU seconds so far (Linux /proc/self/stat: utime + stime at 100 ticks a second); None elsewhere.
fn cpu_s() -> Option<f64> {
    let s = std::fs::read_to_string("/proc/self/stat").ok()?;
    let rest = &s[s.rfind(')')? + 2..];
    let f: Vec<&str> = rest.split_whitespace().collect();
    let ut: f64 = f.get(11)?.parse().ok()?;
    let st: f64 = f.get(12)?.parse().ok()?;
    Some((ut + st) / 100.0)
}

/// `weathersynth radio-probe [--seconds N] [--gap S] (--fixture DIR [--loop] | URL ...)`: each station in turn for N s
/// (default 10) through the whole radio path the live process uses (urlrule, the stream client or the fixture files,
/// the decoder, the receiver at full quality, the mixer pulled in real time), with no device: nothing is heard. One
/// JSON line per station (state, codec, first audio, underruns, the process CPU share), then a summary. Opens are
/// at least --gap s apart (default 3.1: the stream client allows 20 connects a minute).
pub fn probe(args: &[String]) -> Result<(), String> {
    let get = |k: &str| args.iter().position(|a| a == k).and_then(|i| args.get(i + 1)).cloned();
    let seconds: f64 = get("--seconds").map(|s| s.parse().map_err(|_| "bad --seconds")).transpose()?.unwrap_or(10.0);
    let gap: f64 = get("--gap").map(|s| s.parse().map_err(|_| "bad --gap")).transpose()?.unwrap_or(3.1);
    let looped = args.iter().any(|a| a == "--loop");
    let (net, targets): (Net, Vec<(String, String)>) = match get("--fixture") {
        #[cfg(not(feature = "radio-fixture"))]
        Some(_) => {
            let _ = looped;
            return Err(crate::serve::NO_FIXTURE.into());
        }
        #[cfg(feature = "radio-fixture")]
        Some(dir) => {
            let fx = FixtureTransport::load(std::path::Path::new(&dir), looped).map_err(|e| format!("--fixture {dir}: {e}"))?;
            let names: Vec<(String, String)> = fx
                .names()
                .into_iter()
                .filter(|n| {
                    let ext = n.rsplit_once('.').map_or("", |(_, e)| e);
                    matches!(ext, "mp3" | "aac" | "ogg" | "flac" | "bin" | "es" | "pls" | "m3u" | "m3u8")
                })
                .map(|n| (n.clone(), format!("http://fixture.example/{n}")))
                .collect();
            (Net::Fixture(fx), names)
        }
        None => {
            let mut skip = false;
            let mut t = Vec::new();
            for a in args.iter().skip(1) {
                if skip {
                    skip = false;
                    continue;
                }
                if a.starts_with("--") {
                    skip = a != "--loop";
                    continue;
                }
                t.push((a.clone(), a.clone()));
            }
            (Net::System, t)
        }
    };
    if targets.is_empty() {
        return Err("radio-probe: no stations (URL ... or --fixture DIR)".into());
    }
    let mut played = 0;
    let mut failed = 0;
    let mut total_underruns = 0u64;
    let mut cpu_sum = 0.0;
    let mut cpu_n = 0;
    let mut last_open: Option<Instant> = None;
    for (name, url) in &targets {
        if let Some(t) = last_open {
            let wait = gap - t.elapsed().as_secs_f64();
            if wait > 0.0 {
                std::thread::sleep(Duration::from_secs_f64(wait));
            }
        }
        last_open = Some(Instant::now());
        let r = probe_one(&net, url, seconds);
        let line = match r {
            Err(e) => {
                failed += 1;
                format!("{{\"station\":{},\"st\":\"refused\",\"reason\":{}}}", crate::proto::quote(name), crate::proto::quote(&e))
            }
            Ok(p) => {
                if p.first_audio_s.is_some() {
                    played += 1;
                } else {
                    failed += 1;
                }
                total_underruns += p.underruns;
                if let Some(c) = p.cpu_pct {
                    cpu_sum += c;
                    cpu_n += 1;
                }
                p.json(name)
            }
        };
        println!("{line}");
    }
    println!(
        "{{\"probe\":\"summary\",\"stations\":{},\"played\":{played},\"failed\":{failed},\"underruns\":{total_underruns},\"cpuPctMean\":{}}}",
        targets.len(),
        if cpu_n > 0 { format!("{:.2}", cpu_sum / cpu_n as f64) } else { "null".into() }
    );
    Ok(())
}

struct Probed {
    st: &'static str,
    reason: Option<String>,
    codec: Option<String>,
    first_audio_s: Option<f64>,
    played_s: f64,
    underruns: u64,
    cpu_pct: Option<f64>,
    title: Option<String>,
    hls: bool,
}

impl Probed {
    fn json(&self, name: &str) -> String {
        let opt = |v: &Option<String>| v.as_deref().map_or("null".into(), crate::proto::quote);
        format!(
            "{{\"station\":{},\"st\":\"{}\",\"reason\":{},\"codec\":{},\"hls\":{},\"firstAudioS\":{},\"playedS\":{:.2},\"underruns\":{},\"cpuPct\":{},\"title\":{}}}",
            crate::proto::quote(name),
            self.st,
            opt(&self.reason),
            opt(&self.codec),
            self.hls,
            self.first_audio_s.map_or("null".into(), |v| format!("{v:.2}")),
            self.played_s,
            self.underruns,
            self.cpu_pct.map_or("null".into(), |v| format!("{v:.2}")),
            opt(&self.title)
        )
    }
}

fn probe_one(net: &Net, url: &str, seconds: f64) -> Result<Probed, String> {
    let url = StreamUrl::parse(url).map_err(|e| e.to_string())?;
    let mut slot = Slot::default();
    let report = Arc::new(Mutex::new(Report::default()));
    net.spawn(&mut slot, "radio-probe".into(), vec![url], report.clone())
        .map_err(|e| e.to_string())?;
    let shared = Arc::new(Shared::default());
    {
        let mut st = lock(&shared.mix);
        st.taps[0] = slot.tap();
        st.ctl = Ctl {
            level: 1.0,
            env_target: 1.0,
            fade_s: QUIET_FADE_S as f32,
            gains: [1.0, 0.0, 0.0],
            rf: Rf { band: Service::Fm, present: true, q: 1.0, stereo: 1.0, ..Rf::default() },
            ducks: [None; MAX_DUCKS],
        };
    }
    shared.wanted.store(true, Ordering::Release);
    let mut mixer = Mixer::new(shared.clone(), 1);
    let mut out = vec![[0.0f32; 2]; BLOCK];
    let block_s = BLOCK as f64 / FS as f64;
    let t0 = Instant::now();
    let cpu0 = cpu_s();
    let mut first_audio_s = None;
    let mut played_blocks = 0u64;
    let mut n_blocks = 0u64;
    let mut ended = None;
    while t0.elapsed().as_secs_f64() < seconds {
        let due = (t0.elapsed().as_secs_f64() / block_s) as u64;
        while n_blocks < due {
            mixer.render(&mut out, crate::thunderlive::utc_now());
            n_blocks += 1;
            let status = slot.status();
            if status.state == State::Playing {
                played_blocks += 1;
                first_audio_s.get_or_insert(t0.elapsed().as_secs_f64());
            }
            if let State::Failed(f) = status.state {
                ended = Some(f);
            }
        }
        if ended.is_some() {
            break;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    let wall = t0.elapsed().as_secs_f64();
    let cpu_pct = cpu0.zip(cpu_s()).map(|(a, b)| (b - a) / wall.max(1e-3) * 100.0);
    let status = slot.status();
    let rep = lock(&report).clone();
    slot.stop();
    let st = match (ended, first_audio_s) {
        (Some(Failure::EndOfStream), Some(_)) => "ended",
        (Some(_), _) => "failed",
        (None, Some(_)) => "playing",
        (None, None) => "buffering",
    };
    let reason = match ended {
        Some(Failure::EndOfStream) if first_audio_s.is_some() => None,
        Some(f) => Some(rep.reason.map(|r| r.word()).unwrap_or_else(|| failure_word(f))),
        None => rep.reason.map(|r| r.word()),
    };
    Ok(Probed {
        st,
        reason,
        codec: status.audio.map(|a| format!("{:?} {} Hz x{}", a.codec, a.sample_rate, a.channels).to_lowercase()),
        first_audio_s,
        played_s: played_blocks as f64 * block_s,
        underruns: shared.underruns.load(Ordering::Relaxed),
        cpu_pct,
        title: rep.title,
        hls: rep.hls,
    })
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    fn line(s: &str) -> RadioLine {
        let j = crate::proto::parse(s).unwrap();
        parse(j.get("radio").unwrap()).unwrap()
    }

    #[cfg(feature = "radio-fixture")]
    pub(crate) const MP3: &[u8] = include_bytes!("../../radio/tests/fixtures/tone.mp3");
    #[cfg(feature = "radio-fixture")]
    pub(crate) const OGG: &[u8] = include_bytes!("../../radio/tests/fixtures/tone.ogg");

    #[cfg(feature = "radio-fixture")]
    // (the stream client's slot permits (3) and host spacing are process-wide: tests that open slots run one at a time)
    pub(crate) static SERIAL: Mutex<()> = Mutex::new(());

    #[cfg(feature = "radio-fixture")]
    pub(crate) fn fixture() -> Net {
        Net::Fixture(FixtureTransport::from_files(
            [("a.mp3".to_string(), MP3.to_vec()), ("b.ogg".to_string(), OGG.to_vec())],
            true,
        ))
    }

    #[test]
    fn the_line_is_validated_capped_and_unknown_fields_ignored() {
        let l = line(
            r#"{"radio":{"on":true,"quiet":false,"music":0.8,"vol":3,"extra":{"x":[1]},
            "tone":{"bass":20,"treble":-3},
            "ducks":[{"flash":10,"t0":10.5,"depth":-9},{"flash":"x"},{"flash":1,"t0":2,"depth":-99}],
            "voices":[
              {"slot":0,"key":"rb:9617a958-0601-11e8-ae97-52543be04c81","urls":["https://a.example/s","file:///etc/passwd","http://127.0.0.1/x","http://u:p@b.example/","http://c.example:25/","https://d.example/1","https://e.example/2"],"gain":1.5,"warm":false},
              {"slot":0,"key":"wd:Q1","urls":["https://x.example/"]},
              {"slot":1,"key":"not a key","urls":["https://x.example/"]},
              {"slot":2.5,"key":"wd:Q2","urls":["https://x.example/"]},
              {"slot":2,"key":"wd:Q3","urls":["ftp://x.example/","http://10.1/"]},
              {"slot":1,"key":"fcc:25076","urls":["http://ok.example:8000/live"],"gain":0.4,"warm":true}
            ],
            "rf":{"band":"AM","present":true,"q":1.7,"stereo":-1,"hetHz":9000,"speed":1e9,"mute":true,"unknown":1}}}"#,
        );
        assert!(l.on && !l.quiet);
        assert_eq!((l.music, l.vol), (0.8, 2.0), "vol clamped to 200 %");
        assert_eq!((l.rf.bass_db, l.rf.treble_db), (12.0, -3.0));
        assert_eq!(l.ducks.len(), 2);
        assert_eq!(l.ducks[1].depth_db, -40.0);
        let v0 = l.voices[0].as_ref().unwrap();
        assert_eq!(v0.key.as_str(), "rb:9617a958-0601-11e8-ae97-52543be04c81");
        // (only the first 4 URLs are read: 1 good, 3 refused by urlrule's syntax rules)
        assert_eq!(v0.urls.len(), 1);
        assert_eq!(v0.urls[0].to_string(), "https://a.example/s");
        assert_eq!(v0.gain, 1.0);
        let v1 = l.voices[1].as_ref().unwrap();
        assert!(v1.warm && v1.key.as_str() == "fcc:25076" && v1.gain == 0.4);
        assert!(l.voices[2].is_none(), "slot 2: a fraction, then no URL that passes the rule");
        assert_eq!(l.rf.band, Service::Am);
        assert!(l.rf.present && l.rf.muted && l.rf.q == 1.0 && l.rf.stereo == 0.0);
        assert_eq!((l.rf.het_hz, l.rf.speed_mps), (5000.0, 150.0));
        assert!(l.dropped >= 7, "{}", l.dropped);
        // defaults: off, full volumes, no voices
        let d = line(r#"{"radio":{}}"#);
        assert!(!d.on && d.music == 1.0 && d.vol == 1.0 && d.voices.iter().all(Option::is_none));
        assert!(parse(&crate::proto::parse("[1]").unwrap()).is_err());
    }

    pub(crate) fn on_line(voices: &str, extra: &str) -> RadioLine {
        line(&format!(
            r#"{{"radio":{{"on":true,"music":1,"vol":1,"voices":[{voices}],"rf":{{"band":"FM","present":true,"q":1,"stereo":1}}{extra}}}}}"#
        ))
    }

    fn render_s(m: &mut Mixer, s: f64) -> Vec<[f32; 2]> {
        let mut out = Vec::new();
        let mut b = vec![[0.0f32; 2]; BLOCK];
        for _ in 0..((s * FS as f64) as usize).div_ceil(BLOCK) {
            if m.render(&mut b, 0.0) {
                out.extend_from_slice(&b);
            } else {
                out.extend(std::iter::repeat_n([0.0f32; 2], BLOCK));
            }
        }
        out
    }

    fn rms(x: &[[f32; 2]]) -> f64 {
        (x.iter().map(|v| (v[0] as f64).powi(2)).sum::<f64>() / x.len().max(1) as f64).sqrt()
    }

    #[test]
    fn music_volume_scales_the_radio_and_off_costs_nothing() {
        // the receiver's noise is deterministic for a seed: two mixers, two volumes, the same samples scaled
        let mut outs = Vec::new();
        for music in [1.0, 0.5] {
            let mut r = RadioLive::new(Net::System, 7);
            let mut l = on_line("", "");
            l.rf.present = false; // (no station: the receiver's hiss only)
            l.music = music;
            r.apply(l, Instant::now());
            let mut m = Mixer::new(r.shared().clone(), 7);
            outs.push(render_s(&mut m, 1.0));
        }
        let tail = 20000..44000;
        let (a, b) = (&outs[0][tail.clone()], &outs[1][tail]);
        assert!(rms(a) > 0.01);
        for (x, y) in a.iter().zip(b) {
            assert!((y[0] - 0.5 * x[0]).abs() <= 1e-6 + 1e-4 * x[0].abs(), "{x:?} {y:?}");
        }
        // off: nothing rendered, nothing locked
        let r = RadioLive::new(Net::System, 7);
        let mut m = Mixer::new(r.shared().clone(), 7);
        let mut b = vec![[1.0f32; 2]; BLOCK];
        assert!(!m.render(&mut b, 0.0));
        assert_eq!(r.shared().blocks.load(Ordering::Relaxed), 0);
    }

    #[cfg(feature = "radio-fixture")]
    #[test]
    fn a_hung_game_fades_the_radio_then_closes_and_reopens_the_slots() {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let mut r = RadioLive::new(fixture(), 3);
        let t0 = Instant::now();
        let voice = r#"{"slot":0,"key":"rg:tone_a","urls":["http://h1.fixture.example/a.mp3"],"gain":1}"#;
        r.apply(on_line(voice, ""), t0);
        let t = Instant::now();
        while !r.state_json().contains("\"rt\":{\"rg:tone_a\":\"a.mp3\"}") {
            assert!(t.elapsed() < Duration::from_secs(10), "the ICY title: {}", r.state_json());
            std::thread::sleep(Duration::from_millis(5));
        }
        let mut m = Mixer::new(r.shared().clone(), 3);
        // (the fade-in and prebuffer can take a while on a slow CI runner: render until the receiver is heard, at most 10 s)
        let t = Instant::now();
        loop {
            let before = render_s(&mut m, 0.3);
            if rms(&before[8000..]) > 0.0 {
                break;
            }
            assert!(t.elapsed() < Duration::from_secs(10), "the receiver plays (hiss or the stream)");
        }
        // no line for HEARTBEAT_S: the fade (HANG_FADE_S) to exact silence, then nothing rendered at all
        r.tick(t0 + Duration::from_secs_f64(HEARTBEAT_S + 0.1));
        let fade = render_s(&mut m, HANG_FADE_S + 0.05);
        assert!(fade.last().unwrap() == &[0.0, 0.0]);
        let n0 = r.shared().blocks.load(Ordering::Relaxed);
        let mut b = vec![[0.0f32; 2]; BLOCK];
        assert!(!m.render(&mut b, 0.0), "faded out: the bus runs weather-only");
        assert_eq!(r.shared().blocks.load(Ordering::Relaxed), n0);
        // the slot stays open until HANG_CLOSE_S, then closes; the next line reopens it
        assert!(!r.slots[0].parked);
        r.tick(t0 + Duration::from_secs_f64(HANG_CLOSE_S + 1.0));
        assert!(r.slots[0].parked && r.slots[0].slot.status().state == State::Idle);
        assert!(r.state_json().contains("\"st\":\"closed\""));
        let c = r.slots[0].connects;
        let reopen = t0 + Duration::from_secs_f64(HANG_CLOSE_S + 2.0);
        r.apply(on_line(voice, ""), reopen);
        wait_for_connect(&mut r, 0, c + 1, reopen);
        assert!(!r.slots[0].parked && r.slots[0].connects == c + 1);
        r.stop_all(t0 + Duration::from_secs_f64(HANG_CLOSE_S + 3.0));
        assert_eq!(r.slots[0].slot.status().state, State::Idle);
    }

    #[cfg(feature = "radio-fixture")]
    fn wait_for_connect(r: &mut RadioLive, slot: usize, count: u64, now: Instant) {
        let t = Instant::now();
        while r.slots[slot].connects < count {
            assert!(t.elapsed() < Duration::from_secs(10), "{}", r.state_json());
            r.tick(now);
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    #[cfg(feature = "radio-fixture")]
    fn wait_playing(r: &mut RadioLive, slots: &[usize]) {
        let t = Instant::now();
        let now = r.last_line.unwrap();
        while !slots.iter().all(|&i| r.slots[i].slot.status().state == State::Playing) {
            assert!(t.elapsed() < Duration::from_secs(10), "{}", r.state_json());
            r.tick(now);
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    #[cfg(feature = "radio-fixture")]
    fn render_on(m: &mut Mixer, s: f64, out: &mut Vec<[f32; 2]>) {
        let mut b = vec![[0.0f32; 2]; BLOCK];
        for _ in 0..((s * FS as f64) as usize).div_ceil(BLOCK) {
            assert!(m.render(&mut b, 0.0));
            out.extend_from_slice(&b);
        }
    }

    #[cfg(feature = "radio-fixture")]
    #[test]
    fn slot_lifecycle_and_a_handoff_crossfade_without_a_click() {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        // (served once, not looped: a 1.6 s file fits the 2 s ring whole, so the render can run faster than real
        // time without an underrun, and no loop seam falls in the window)
        let fx = Net::Fixture(FixtureTransport::from_files(
            [("a.mp3".to_string(), MP3.to_vec()), ("b.ogg".to_string(), OGG.to_vec())],
            false,
        ));
        let mut r = RadioLive::new(fx, 5);
        let t0 = Instant::now();
        let a = r#"{"slot":0,"key":"rg:tone_a","urls":["http://h2.fixture.example/a.mp3"],"gain":1}"#;
        let b_warm = r#"{"slot":1,"key":"rg:tone_b","urls":["http://h3.fixture.example/b.ogg"],"gain":0,"warm":true}"#;
        r.apply(on_line(&format!("{a},{b_warm}"), ""), t0);
        wait_playing(&mut r, &[0, 1]);
        let s = r.state_json();
        assert!(s.contains("\"key\":\"rg:tone_a\",\"st\":\"playing\",\"codec\":\"mp3\",\"sr\":44100,\"ch\":1"), "{s}");
        assert!(s.contains("\"key\":\"rg:tone_b\",\"st\":\"playing\",\"codec\":\"vorbis\",\"sr\":48000,\"ch\":2"), "{s}");
        let mut m = Mixer::new(r.shared().clone(), 5);
        let mut out = Vec::new();
        render_on(&mut m, 0.6, &mut out);
        // the handoff: a's gain to 0, b (warm: decoded and pulled all along, at gain 0) to 1, ramped over VOICE_RAMP_S
        let a0 = r#"{"slot":0,"key":"rg:tone_a","urls":["http://h2.fixture.example/a.mp3"],"gain":0}"#;
        let b1 = r#"{"slot":1,"key":"rg:tone_b","urls":["http://h3.fixture.example/b.ogg"],"gain":1}"#;
        let c0 = r.slots[0].connects + r.slots[1].connects;
        r.apply(on_line(&format!("{a0},{b1}"), ""), t0 + Duration::from_millis(600));
        assert_eq!(r.slots[0].connects + r.slots[1].connects, c0, "a gain change opens nothing");
        let at = out.len();
        render_on(&mut m, 0.7, &mut out);
        assert_eq!(r.shared().underruns.load(Ordering::Relaxed), 0);
        // around the handoff, in the right channel (a: 440 Hz, b: 880 Hz, so the two never line up): the click metrics
        // (clickcheck.rs), and no sample step over 1.5x an 880 Hz tone's largest
        let mono: Vec<f64> = out.iter().map(|v| v[1] as f64).collect();
        let w = &mono[at - 4410..at + 13230];
        let met = crate::clickcheck::metrics(w, FS as f64);
        assert_eq!(met.jumps_per_min, 0.0, "a click in the handoff: max jump {:.1}x", met.max_jump);
        assert_eq!(met.clip, 0);
        let step = w.windows(2).map(|p| (p[1] - p[0]).abs()).fold(0.0f64, f64::max);
        let tone_step = 0.13 * std::f64::consts::TAU * 880.0 / FS as f64;
        assert!(step < 1.5 * tone_step, "step {step} vs a tone's {tone_step}");
        let before = rms(&out[at - 8000..at]);
        let after = rms(&out[out.len() - 8000..]);
        assert!(before > 0.05 && after > 0.05, "a before ({before}) and b after ({after}) both heard");
        // retune slot 0: the old stream stops, a new one opens; a voice left out stops; off stops all
        let c = r.slots[0].connects;
        let retune = t0 + Duration::from_secs(2);
        r.apply(on_line(r#"{"slot":0,"key":"rg:tone_c","urls":["http://h4.fixture.example/b.ogg"],"gain":1}"#, ""), retune);
        wait_for_connect(&mut r, 0, c + 1, retune);
        assert_eq!(r.slots[0].connects, c + 1);
        assert!(r.slots[1].want.is_none() && r.slots[1].slot.status().state == State::Idle);
        r.apply(line(r#"{"radio":{"on":false}}"#), t0 + Duration::from_secs(3));
        assert!(r.slots.iter().all(|s| s.want.is_none() && s.slot.status().state == State::Idle));
        assert!(!r.shared().wanted.load(Ordering::Relaxed));
    }

    #[cfg(feature = "radio-fixture")]
    #[test]
    fn two_slots_with_one_station_give_one_title() {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let mut r = RadioLive::new(fixture(), 6);
        let t0 = Instant::now();
        let v = r#"{"slot":0,"key":"rg:twin","urls":["http://h9.fixture.example/a.mp3"],"gain":1},
                   {"slot":2,"key":"rg:twin","urls":["http://h10.fixture.example/b.ogg"],"gain":0,"warm":true}"#;
        r.apply(on_line(v, ""), t0);
        let t = Instant::now();
        while !(r.state_json().contains("a.mp3") && lock(&r.slots[2].report).title.is_some()) {
            assert!(t.elapsed() < Duration::from_secs(10), "{}", r.state_json());
            r.tick(t0);
            std::thread::sleep(Duration::from_millis(5));
        }
        let s = r.state_json();
        let j = crate::proto::parse(&s).unwrap();
        match j.get("rt") {
            Some(Json::Obj(kv)) => assert_eq!(kv, &vec![("rg:twin".to_string(), Json::Str("a.mp3".into()))], "{s}"),
            other => panic!("{other:?}"),
        }
        r.stop_all(t0 + Duration::from_secs(1));
    }

    #[cfg(feature = "radio-fixture")]
    #[test]
    fn retries_come_back_after_a_minute_of_healthy_playback() {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let mut r = RadioLive::new(fixture(), 4);
        let t0 = Instant::now();
        let v = r#"{"slot":0,"key":"rg:healthy","urls":["http://h7.fixture.example/a.mp3"],"gain":1}"#;
        r.apply(on_line(v, ""), t0);
        wait_playing(&mut r, &[0]);
        r.slots[0].tries = 4; // (as after four failures in a row)
        r.tick(t0 + Duration::from_secs(1));
        assert_eq!(r.slots[0].tries, 4);
        r.apply(on_line(v, ""), t0 + Duration::from_secs(59));
        r.tick(t0 + Duration::from_secs(59));
        assert_eq!(r.slots[0].tries, 4, "not yet: 58 s");
        r.apply(on_line(v, ""), t0 + Duration::from_secs(62));
        r.tick(t0 + Duration::from_secs(62));
        assert_eq!(r.slots[0].tries, 0, "a minute of healthy audio gives the retries back");
        r.stop_all(t0 + Duration::from_secs(63));
    }

    #[cfg(feature = "radio-fixture")]
    #[test]
    fn a_failed_slot_is_retried_with_the_next_url_then_given_up() {
        let _g = SERIAL.lock().unwrap_or_else(|e| e.into_inner());
        let mut r = RadioLive::new(fixture(), 9);
        let t0 = Instant::now();
        let v = r#"{"slot":0,"key":"rg:nothing","urls":["http://h5.fixture.example/missing.mp3","http://h6.fixture.example/gone.mp3"],"gain":1}"#;
        r.apply(on_line(v, ""), t0);
        let t = Instant::now();
        while !matches!(r.slots[0].slot.status().state, State::Failed(_)) {
            assert!(t.elapsed() < Duration::from_secs(10));
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(r.state_json().contains("\"reason\":\"http 404\""), "{}", r.state_json());
        let mut now = t0;
        for k in 0..RETRY_S.len() {
            now += Duration::from_millis(100);
            r.tick(now);
            assert!(r.slots[0].retry_at.is_some(), "try {k}: a retry is scheduled");
            now += Duration::from_secs_f64(RETRY_S[k]);
            r.apply(on_line(v, ""), now); // (the lines keep coming: not a hang)
            r.tick(now);
            let connects = k as u64 + 2;
            wait_for_connect(&mut r, 0, connects, now);
            assert_eq!(r.slots[0].tries, k + 1);
            let t = Instant::now();
            while !matches!(r.slots[0].slot.status().state, State::Failed(_)) {
                assert!(t.elapsed() < Duration::from_secs(10));
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        now += Duration::from_secs(600);
        r.apply(on_line(v, ""), now);
        r.tick(now);
        assert!(!r.slots[0].parked && r.slots[0].retry_at.is_none(), "given up after {} tries", RETRY_S.len());
        assert_eq!(r.slots[0].tries, RETRY_S.len());
    }
}
