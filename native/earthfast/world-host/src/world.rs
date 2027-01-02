//! Common game-facing state for the native world services. Resource ownership
//! changes immediately on the host thread, prior to the next service call.
pub mod anchors;
mod beside;
pub mod first;
pub mod first_pool;
mod follow;
pub mod gravity;
pub mod winter;
pub mod handoff;
pub mod maintenance;
pub mod materials;
mod notices;
pub mod pair;
mod pose;
pub mod preparations;
pub mod prepare;
mod progress;
pub mod provisional;
pub mod revision;
mod view;
mod welcome;
use crate::{
    leases::Registry,
    streams::{Available, Changes, Streams},
    Action, Message, Reply, Service,
};
use earth_transport::End;
use earth_world::host::{
    blockfiles::{ticket, BlockFiles},
    requests::Route,
};
use serde_json::{value::RawValue, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    time::Instant,
};

pub struct Description {
    pub session: String,
    pub version: String,
    pub app_version: String,
    pub privacy_region: String,
    pub release: String,
    pub far_format: String,
    pub near_visual: String,
    pub attribution: String,
    pub format: u32,
    pub cells: u32,
    pub block: u32,
    pub square: f64,
    pub available: Available,
    pub clouds: bool,
    pub sea: bool,
    /// Encoded provider snapshots. Only known optional fields are emitted.
    pub extra: BTreeMap<&'static str, Box<RawValue>>,
}

#[derive(Default)]
pub struct Client {
    gravity: Option<earth_world::gravity::Reading>,
    pub(crate) wet_job: Option<std::sync::Arc<()>>,
    pub(crate) snow: Option<Box<crate::weather::snow_tracker::Tracker<Box<serde_json::value::RawValue>>>>,
    gravity_job: Option<std::sync::Arc<()>>,
    lease: Option<String>,
    pub streams: Streams,
    pub cloud_control: bool,
    pub waterguard_ok: bool,
    pub terrain_files: bool,
    pub unloaded: bool,
    /// State sampled by the backend for status messages, including a
    /// repeated hello while a world is already streaming.
    pub backlog: usize,
    pub radius: Option<f64>,
    pub network_note: String,
    pub last_status: String,
    pub active: Option<u64>,
    /// Last frame replaced on this connection. A delayed pose can still
    /// arrive in its coordinates while the game applies the new frame.
    pub previous: Option<u64>,
    pub player_z: f64,
    blocks: follow::Blocks,
    pub view: handoff::View,
    pub preparations: preparations::Preparations,
    loading: progress::Loading,
    sessions: BTreeSet<String>,
}

impl Client {
    pub fn lease(&self) -> Option<&str> {
        self.lease.as_deref()
    }
}

#[derive(Default)]
pub struct Resources {
    pub slots_created: usize,
    pub anchors: anchors::Anchors,
    pub leases: Registry,
    pub terrain: BlockFiles,
}

/// The application owns workers and storage. The host owns protocol state.
/// Callbacks run on the event loop; schedule expensive jobs on workers.
pub trait Backend {
    fn description(&self) -> &Description;
    /// Announce only the API handlers present in the running backend.
    fn api_caps(&self) -> &[&str] {
        &["placeDetails"]
    }
    fn released(&mut self, slots: Vec<usize>, paths: Vec<String>);
    fn negotiated(
        &mut self,
        id: u64,
        client: &mut Client,
        msg: &Message,
        changes: Changes,
        reply: Reply<'_>,
    );
    /// Queue a marker renewal for a known directory adopted by the game.
    fn adopted(&mut self, session: &str);
    /// Queue an inventory and removal after the final explicit release.
    fn relinquished(&mut self, session: &str);
    fn reset_traffic(&mut self, id: u64);
    fn request(&mut self, request: Request<'_>);
    /// The game has released all terrain, even if this socket remains open.
    fn unloaded(&mut self, _id: u64) {}
    fn disconnected(&mut self, id: u64, error: Option<End>);
}

pub struct Request<'a> {
    pub(crate) winter: Option<&'a mut crate::weather::worker::Winter>,
    pub id: u64,
    pub client: &'a mut Client,
    pub resources: &'a mut Resources,
    pub kind: &'a str,
    pub route: Option<Route>,
    pub msg: &'a Message,
    pub reply: Reply<'a>,
}

pub struct World<B> {
    pub(crate) weather: Option<crate::weather::worker::Worker>,
    pub backend: B,
    pub resources: Resources,
    start: Instant,
    maintenance: maintenance::State,
}

fn fresh() -> std::io::Result<[u8; 16]> {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes)?;
    Ok(bytes)
}
fn one(v: Option<&Value>) -> bool {
    v.is_some_and(|v| v.as_bool() == Some(true) || v.as_f64() == Some(1.))
}
fn tickets(raw: Option<&Value>) -> Option<Vec<u64>> {
    match raw? {
        Value::Object(m) if m.is_empty() => Some(vec![]),
        Value::Array(a) => a.iter().map(|v| ticket(v.as_f64()?)).collect(),
        _ => None,
    }
}

impl<B: Backend> World<B> {
    pub fn new(backend: B, resources: Resources) -> Self {
        Self {
            weather: None,
            backend,
            resources,
            start: Instant::now(),
            maintenance: Default::default(),
        }
    }

    fn attach(&mut self, id: u64, c: &mut Client, msg: &Message) -> std::io::Result<Option<u64>> {
        if c.lease.is_some() {
            return Ok(None);
        }
        let r = &mut self.resources;
        let transfer = r.leases.attach(
            id,
            msg,
            &self.backend.description().session,
            r.slots_created,
            |key| r.anchors.get(key).is_some(),
            fresh,
        )?;
        let mut paths = Vec::new();
        c.terrain_files = one(msg.get("terrainFiles")) && one(msg.get("streamLease"));
        if c.terrain_files && msg.get("leaseId").and_then(Value::as_str) == Some(&transfer.token) {
            if let Some(held) = tickets(msg.get("terrainHeld")) {
                paths = r.terrain.resume(&transfer.token, held);
            }
        }
        if let Some(saved) = r.leases.saved_sessions(id) {
            c.sessions.clone_from(saved);
        }
        c.lease = Some(transfer.token);
        self.backend.released(transfer.released, paths);
        Ok(transfer.replaced)
    }
}

impl<B: Backend> Service for World<B> {
    type Session = Client;
    fn connected(&mut self, _: u64) -> Client {
        Client {
            waterguard_ok: !self.backend.description().sea,
            ..Client::default()
        }
    }

    fn dispatch(
        &mut self,
        id: u64,
        c: &mut Client,
        kind: &str,
        route: Option<Route>,
        msg: &Message,
        reply: Reply<'_>,
    ) -> Action {
        match kind {
            "hello" => {
                let Ok(old) = self.attach(id, c, msg) else {
                    return Action::Abort(None);
                };
                self.claim(id, c, msg.get("sessions"));
                let w = self.backend.description();
                c.cloud_control = one(msg.get("cloudCtl"));
                let waterguard = one(msg.get("waterguard"));
                c.waterguard_ok = !w.sea || waterguard;
                if let Some(text) = notices::compatibility(msg, w.format) {
                    if c.status(text, reply).is_err() {
                        return Action::Abort(old);
                    }
                }
                let changes = c.streams.hello(msg, w.available);
                self.backend.negotiated(id, c, msg, changes, reply);
                let welcome = welcome::Welcome {
                    world: self.backend.description(),
                    caps: self.backend.api_caps(),
                    client: c,
                    lease: c.lease().unwrap(),
                    waterguard,
                };
                if reply.encode(&welcome).is_err() {
                    // The lease already moved. The previous socket must
                    // still be retired if the new greeting is too large.
                    return Action::Abort(old);
                }
                if let Some(text) = notices::version(
                    msg,
                    &self.backend.description().app_version,
                    c.waterguard_ok,
                ) {
                    if c.status(text, reply).is_err() {
                        return Action::Abort(old);
                    }
                }
                if let Some(w) = &mut self.weather {
                    w.replay(id, reply);
                }
                c.replay_gravity(reply);
                if let Some(snow) = c.snow.as_ref().and_then(|tracker| tracker.replay()) {
                    let _ = reply.send(snow);
                }
                return old.map_or(Action::Continue, Action::Replace);
            }
            "traffic_visuals" => {
                if c.streams.traffic_visuals(msg) {
                    self.backend.reset_traffic(id);
                }
            }
            "terrain_release" => {
                if c.terrain_files {
                    let token = c.lease().unwrap();
                    let paths = if msg.get("unloaded") == Some(&Value::Bool(true)) {
                        let paths = self.resources.terrain.close(token);
                        c.unloaded = true;
                        c.gravity_job = None;
                        c.gravity = None;
                        c.snow = None;
                        c.wet_job = None;
                        c.active = None;
                        c.previous = None;
                        c.blocks.reset(None);
                        c.preparations.close();
                        if let Some(w) = &mut self.weather {
                            w.disconnect(id);
                        }
                        self.backend.unloaded(id);
                        paths
                    } else if let Some(batch) = tickets(msg.get("tickets")) {
                        self.resources.terrain.release(token, batch)
                    } else {
                        return Action::Continue;
                    };
                    self.backend.released(Vec::new(), paths);
                }
            }
            _ => {
                // Old tools may send poses or terrain requests without a
                // greeting. Give each its own non-resumable stream.
                if c.lease.is_none()
                    && matches!(
                        kind,
                        "pose"
                            | "prepare_anchor"
                            | "commit_anchor"
                            | "prepare_terrain"
                            | "commit_terrain"
                    )
                    && self.attach(id, c, &Message::new()).is_err()
                {
                    return Action::Abort(None);
                }
                if kind == "pose" {
                    if !c.unloaded {
                        if let Some(w) = &mut self.weather {
                            w.pose(id, msg, reply);
                        }
                    }
                    self.claim(id, c, msg.get("sessions"));
                    if let Some(gone) = msg.get("slotsGone") {
                        let slots = self.resources.leases.gone(id, gone);
                        if !slots.is_empty() {
                            self.backend.released(slots, Vec::new());
                        }
                    }
                    if let Some(raw) = msg.get("held") {
                        let anchor = |v: &Value| {
                            v.as_f64()
                                .filter(|n| *n >= 0. && *n < (1u64 << 53) as f64)
                                .map(|n| n as u64)
                        };
                        let held = match raw {
                            Value::Array(a) => Some(a.iter().filter_map(anchor).collect()),
                            Value::Object(o) => Some(o.values().filter_map(anchor).collect()),
                            _ => None,
                        };
                        if let Some(held) = held {
                            self.resources.leases.set_anchors(id, held);
                        }
                    }
                }
                self.backend.request(Request {
                    winter: self.weather.as_mut().and_then(|w| w.winter.as_deref_mut()),
                    id,
                    client: c,
                    resources: &mut self.resources,
                    kind,
                    route,
                    msg,
                    reply,
                });
            }
        }
        Action::Continue
    }

    fn disconnected(&mut self, id: u64, c: Client, error: Option<End>) {
        let pinned = c.lease().is_some_and(|t| self.resources.terrain.holds(t));
        self.resources.leases.disconnect(
            id,
            self.start.elapsed().as_secs_f64(),
            c.active,
            c.sessions,
            pinned,
        );
        if let Some(w) = &mut self.weather {
            w.disconnect(id);
        }
        self.backend.disconnected(id, error);
    }
}
