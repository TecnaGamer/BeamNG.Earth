//! Ownership changes stay on the host. Process queries and directory
//! walks run elsewhere and return snapshots that must be checked again.
use super::{Backend, World};
use crate::Server;
use earth_world::host::sweep::{self, Candidate, Expired};
use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::time::{Duration, Instant};

pub const INTERVAL: Duration = Duration::from_secs(30);
const LEASE_GRACE: f64 = 900.;
const SESSION_GRACE: f64 = 600.;
const HEARTBEAT: f64 = 60.;

#[derive(Default)]
pub(super) struct State {
    orphans: BTreeMap<String, f64>,
    heartbeat: f64,
}

/// A negative process lookup may release these exact detached connections
/// only. An error or a game still running must preserve every pin.
pub struct GameCheck(Vec<(String, u64)>);
impl GameCheck {
    pub fn needed(&self) -> bool {
        !self.0.is_empty()
    }
}

pub struct Scan {
    heartbeat: Vec<String>,
    candidates: Vec<Candidate>,
}

pub struct Scanned<P>(Vec<Expired<P>>);

impl Scan {
    /// Execute off the host thread. A failed scan leaves ownership intact.
    pub fn run<P, E>(
        self,
        touch: impl FnMut(&str) -> Result<(), E>,
        age: impl FnMut(&str) -> Result<Option<f64>, E>,
        paths: impl FnMut(&str) -> Result<P, E>,
    ) -> Result<Scanned<P>, E> {
        sweep::scan(
            self.heartbeat,
            self.candidates,
            SESSION_GRACE,
            true,
            touch,
            age,
            paths,
        )
        .map(Scanned)
    }
}

impl<B: Backend> World<B> {
    /// Only names discovered locally by the storage backend may be adopted.
    pub fn track_session(&mut self, sid: String) {
        if sid != self.backend.description().session {
            self.maintenance
                .orphans
                .entry(sid)
                .or_insert_with(|| self.start.elapsed().as_secs_f64());
        }
    }
    pub(super) fn claim(
        &mut self,
        id: u64,
        c: &mut super::Client,
        raw: Option<&serde_json::Value>,
    ) {
        use serde_json::Value;
        let known = &mut self.maintenance.orphans;
        if known.is_empty() {
            return;
        }
        let mut next = BTreeSet::new();
        let mut accept = |v: &Value| {
            if let Some(name) = v.as_str().filter(|s| known.contains_key(*s)) {
                next.insert(name.to_owned());
            }
        };
        match raw {
            Some(Value::Array(a)) => a.iter().for_each(&mut accept),
            Some(Value::Object(m)) => m.values().for_each(&mut accept),
            _ => return,
        }
        if next == c.sessions {
            return;
        }
        let leases = &mut self.resources.leases;
        if !leases.update_sessions(id, &next) {
            return;
        }
        for name in next.difference(&c.sessions) {
            self.backend.adopted(name);
        }
        for name in c.sessions.difference(&next) {
            if !leases.claimed(name) && known.remove(name).is_some() {
                self.backend.relinquished(name);
            }
        }
        c.sessions = next;
    }

    pub fn game_check(&self, now: Instant) -> GameCheck {
        GameCheck(
            self.resources
                .leases
                .expired_pins(now.duration_since(self.start).as_secs_f64(), LEASE_GRACE),
        )
    }
}

impl<B: Backend> Server<World<B>> {
    fn claims(&self) -> HashSet<String> {
        let known = &self.service.maintenance.orphans;
        self.clients
            .values()
            .flat_map(|c| c.session.sessions.iter().map(String::as_str))
            .chain(self.service.resources.leases.detached_sessions())
            .filter(|s| known.contains_key(*s))
            .map(str::to_owned)
            .collect()
    }

    /// Once per interval, pass the original check only for a confirmed
    /// exit. None still expires ordinary leases and renews session markers.
    pub fn begin_sweep(&mut self, now: Instant, exited: Option<GameCheck>) -> Option<Scan> {
        let now = now.duration_since(self.service.start).as_secs_f64();
        let r = &mut self.service.resources;
        let mut paths = Vec::new();
        if let Some(check) = exited {
            for (token, id) in check.0 {
                if r.leases.release_pin(&token, id) {
                    paths.extend(r.terrain.close(&token));
                }
            }
        }
        let mut lost = BTreeSet::new();
        let slots = r
            .leases
            .expire_with(now, LEASE_GRACE, |mut ids| lost.append(&mut ids));
        if !paths.is_empty() || !slots.is_empty() {
            self.service.backend.released(slots, paths);
        }
        let state = &self.service.maintenance;
        let due = now - state.heartbeat >= HEARTBEAT;
        if !due && state.orphans.is_empty() {
            return None;
        }
        let claimed = self.claims();
        let state = &mut self.service.maintenance;
        for sid in lost {
            if !claimed.contains(&sid) {
                if let Some(since) = state.orphans.get_mut(&sid) {
                    *since = sweep::restart(*since, now);
                }
            }
        }
        if due {
            state.heartbeat = now;
        }
        let candidates = state
            .orphans
            .iter()
            .filter(|(_, since)| now - **since >= SESSION_GRACE)
            .map(|(key, since)| (key.clone(), *since))
            .collect();
        let (heartbeat, candidates) = sweep::snapshot(
            self.service.backend.description().session.clone(),
            claimed,
            candidates,
            now,
            due,
            SESSION_GRACE,
        );
        (!heartbeat.is_empty() || !candidates.is_empty()).then_some(Scan {
            heartbeat,
            candidates,
        })
    }

    /// Return only the inventories still safe to enqueue for deletion.
    pub fn finish_sweep<P>(&mut self, scanned: Scanned<P>) -> Vec<(String, P)> {
        if scanned.0.is_empty() {
            return Vec::new();
        }
        let claimed = self.claims();
        let orphans = &mut self.service.maintenance.orphans;
        scanned
            .0
            .into_iter()
            .filter_map(|(sid, since, paths)| {
                let paths = paths?;
                if !sweep::may_release(since, orphans.get(&sid).copied(), claimed.contains(&sid)) {
                    return None;
                }
                orphans.remove(&sid);
                Some((sid, paths))
            })
            .collect()
    }
}
