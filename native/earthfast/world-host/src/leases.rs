//! Stream holds belong to the game across socket failures. The event loop
//! applies each complete snapshot atomically. A stale connection may neither
//! acknowledge a newer send nor remove another connection's holds.
use crate::Message;
use earth_world::host::sweep::past_grace;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

type Slots = BTreeMap<usize, u64>;
const MAX_SERIAL: u64 = (1 << 53) - 1;

#[derive(Default)]
struct Lease {
    owner: Option<u64>,
    last_owner: u64,
    resumable: bool,
    detached_at: Option<f64>,
    slots: Slots,
    anchors: BTreeSet<u64>,
    pinned: bool,
    sessions: BTreeSet<String>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Attachment {
    pub token: String,
    pub replaced: Option<u64>,
    /// The pool may reuse these slots immediately. All other owners,
    /// including disconnected ones, have already been checked.
    pub released: Vec<usize>,
    pub invalid_snapshot: bool,
}

#[derive(Default)]
pub struct Registry {
    entries: BTreeMap<String, Lease>,
    current: BTreeMap<u64, String>,
    // The old path scanned all leases on every material pool query.
    holds: BTreeMap<usize, usize>,
}

fn number(value: &Value) -> Option<u64> {
    let n = value.as_f64()?;
    (n.fract() == 0. && (0.0..=MAX_SERIAL as f64).contains(&n)).then_some(n as u64)
}

fn array(v: &Value) -> Option<&[Value]> {
    match v {
        Value::Object(m) if m.is_empty() => Some(&[]),
        Value::Array(a) => Some(a),
        _ => None,
    }
}

fn snapshot(
    msg: &Message,
    made: usize,
    known: impl Fn(u64) -> bool,
) -> Option<(Slots, BTreeSet<u64>)> {
    let mut slots = Slots::new();
    for v in array(msg.get("slotsHeld")?)? {
        let [index, serial] = v.as_array()?.as_slice() else {
            return None;
        };
        let index = usize::try_from(number(index)?).ok()?;
        let serial = number(serial)?;
        if index >= made || serial == 0 {
            return None;
        }
        let previous = slots.entry(index).or_default();
        *previous = (*previous).max(serial);
    }
    let mut anchors = BTreeSet::new();
    if let Some(held) = msg.get("held") {
        for v in array(held)? {
            // Ignore unknown integral IDs, including negative or very
            // large values, but reject a corrupt array as one unit.
            if v.as_f64()?.fract() != 0. {
                return None;
            }
            if let Some(id) = number(v).filter(|a| known(*a)) {
                anchors.insert(id);
            }
        }
    }
    Some((slots, anchors))
}

impl Registry {
    /// The trusted host supplies a fresh, unpredictable 128-bit token only
    /// when a new lease is needed. Never accept a client-selected token for
    /// a new entry. Failure or collision leaves the registry unchanged.
    pub fn attach(
        &mut self,
        id: u64,
        msg: &Message,
        sid: &str,
        made: usize,
        known: impl Fn(u64) -> bool,
        fresh: impl FnOnce() -> std::io::Result<[u8; 16]>,
    ) -> std::io::Result<Attachment> {
        if let Some(token) = self.current.get(&id) {
            return Ok(Attachment {
                token: token.clone(),
                replaced: None,
                released: vec![],
                invalid_snapshot: false,
            });
        }
        let resumable = msg
            .get("streamLease")
            .is_some_and(|v| v.as_f64() == Some(1.) || v.as_bool() == Some(true));
        let field = |key: &str| msg.get(key).and_then(Value::as_str);
        let previous = field("leaseId").filter(|t| {
            resumable && field("leaseSession") == Some(sid) && self.entries.contains_key(*t)
        });
        let state = if field("slotSession") == Some(sid) {
            snapshot(msg, made, known)
        } else if previous.is_some() {
            None
        } else {
            Some(Default::default())
        };
        let invalid_snapshot = state.is_none();
        let (slots, anchors) = state.unwrap_or_default();
        let token = match previous.filter(|t| !invalid_snapshot && self.entries[*t].resumable) {
            Some(t) => t.to_owned(),
            None => {
                let token = format!("{:032x}", u128::from_be_bytes(fresh()?));
                if self.entries.contains_key(&token) {
                    return Err(std::io::ErrorKind::AlreadyExists.into());
                }
                token
            }
        };
        let lease = self.entries.entry(token.clone()).or_default();
        let replaced = lease.owner.replace(id);
        if let Some(old) = replaced {
            self.current.remove(&old);
        }
        self.current.insert(id, token.clone());
        lease.resumable = resumable;
        lease.detached_at = None;
        lease.anchors = anchors;
        // Count only the difference. A changed serial retains the pooled file.
        for n in slots.keys().filter(|n| !lease.slots.contains_key(n)) {
            *self.holds.entry(*n).or_default() += 1;
        }
        let old = std::mem::replace(&mut lease.slots, slots);
        let mut released = Vec::new();
        for n in old.into_keys().filter(|n| !lease.slots.contains_key(n)) {
            if unhold(&mut self.holds, n) {
                released.push(n);
            }
        }
        Ok(Attachment {
            token,
            replaced,
            released,
            invalid_snapshot,
        })
    }

    pub fn held(&self, n: usize) -> bool {
        self.holds.contains_key(&n)
    }

    pub fn sent(&mut self, id: u64, n: usize, serial: u64) -> bool {
        if !(1..=MAX_SERIAL).contains(&serial) {
            return false;
        }
        let Some(l) = self.current.get(&id).and_then(|t| self.entries.get_mut(t)) else {
            return false;
        };
        if l.slots.insert(n, serial).is_none() {
            *self.holds.entry(n).or_default() += 1;
        }
        true
    }

    /// A Lua sparse table may arrive as a JSON object. Ignore individual
    /// malformed entries. Only an exact (slot, serial) acknowledges a send.
    pub fn gone(&mut self, id: u64, raw: &Value) -> Vec<usize> {
        let mut released = Vec::new();
        let Some(l) = self.current.get(&id).and_then(|t| self.entries.get_mut(t)) else {
            return released;
        };
        let mut accept = |v: &Value| {
            let (a, b) = match v {
                Value::Array(pair) if pair.len() == 2 => (&pair[0], &pair[1]),
                Value::Object(o) => match (o.get("1"), o.get("2")) {
                    (Some(a), Some(b)) => (a, b),
                    _ => return,
                },
                _ => return,
            };
            let Some(n) = number(a).and_then(|n| usize::try_from(n).ok()) else {
                return;
            };
            if l.slots.get(&n).is_some_and(|s| Some(*s) == number(b)) {
                l.slots.remove(&n);
                if unhold(&mut self.holds, n) {
                    released.push(n);
                }
            }
        };
        match raw {
            Value::Array(a) => a.iter().for_each(&mut accept),
            Value::Object(m) => m.values().for_each(&mut accept),
            _ => (),
        }
        released
    }

    /// Replace the last complete anchor set after a pose from the current owner.
    pub fn set_anchors(&mut self, id: u64, held: BTreeSet<u64>) {
        if let Some(l) = self.current.get(&id).and_then(|t| self.entries.get_mut(t)) {
            l.anchors = held;
        }
    }

    pub fn held_anchors(&self) -> impl Iterator<Item = u64> + '_ {
        self.entries
            .values()
            .flat_map(|l| l.anchors.iter().copied())
    }

    pub fn saved_sessions(&self, id: u64) -> Option<&BTreeSet<String>> {
        self.entries
            .get(self.current.get(&id)?)
            .map(|l| &l.sessions)
    }

    pub(crate) fn update_sessions(&mut self, id: u64, next: &BTreeSet<String>) -> bool {
        let Some(lease) = self.current.get(&id).and_then(|t| self.entries.get_mut(t)) else {
            return false;
        };
        lease.sessions.clone_from(next);
        true
    }

    pub(crate) fn claimed(&self, sid: &str) -> bool {
        self.entries
            .values()
            .any(|lease| lease.sessions.contains(sid))
    }

    pub fn detached_sessions(&self) -> impl Iterator<Item = &str> {
        self.entries
            .values()
            .filter(|l| l.owner.is_none())
            .flat_map(|l| l.sessions.iter().map(String::as_str))
    }

    /// Only a confirmed game exit permits releasing a terrain pin. Match
    /// the socket generation that detached, even after another reconnect.
    pub fn release_pin(&mut self, token: &str, disconnected_id: u64) -> bool {
        let Some(l) = self.entries.get_mut(token) else {
            return false;
        };
        if l.owner.is_some() || l.last_owner != disconnected_id || !l.pinned {
            return false;
        }
        l.pinned = false;
        true
    }

    pub fn disconnect(
        &mut self,
        id: u64,
        now: f64,
        active: Option<u64>,
        sessions: BTreeSet<String>,
        terrain_pinned: bool,
    ) {
        let Some(token) = self.current.remove(&id) else {
            return;
        };
        let l = self.entries.get_mut(&token).unwrap();
        l.owner = None;
        l.last_owner = id;
        l.detached_at = Some(now);
        l.sessions = sessions;
        l.anchors.extend(active);
        l.pinned = terrain_pinned;
        if !l.pinned && l.slots.is_empty() && l.anchors.is_empty() && l.sessions.is_empty() {
            self.entries.remove(&token);
        }
    }

    pub(crate) fn expired_pins(&self, now: f64, grace: f64) -> Vec<(String, u64)> {
        self.entries
            .iter()
            .filter(|(_, l)| l.owner.is_none() && l.pinned && past_grace(l.detached_at, now, grace))
            .map(|(token, l)| (token.clone(), l.last_owner))
            .collect()
    }

    pub fn expire(&mut self, now: f64, grace: f64) -> Vec<usize> {
        self.expire_with(now, grace, |_| {})
    }

    pub(crate) fn expire_with(
        &mut self,
        now: f64,
        grace: f64,
        mut dropped: impl FnMut(BTreeSet<String>),
    ) -> Vec<usize> {
        let mut released = Vec::new();
        self.entries.retain(|_, lease| {
            if lease.owner.is_some() || lease.pinned || !past_grace(lease.detached_at, now, grace) {
                return true;
            }
            dropped(std::mem::take(&mut lease.sessions));
            for &n in lease.slots.keys() {
                if unhold(&mut self.holds, n) {
                    released.push(n);
                }
            }
            false
        });
        released
    }
}

fn unhold(holds: &mut BTreeMap<usize, usize>, n: usize) -> bool {
    let count = holds.get_mut(&n).expect("registered slot");
    *count -= 1;
    if *count != 0 {
        return false;
    }
    holds.remove(&n);
    true
}
