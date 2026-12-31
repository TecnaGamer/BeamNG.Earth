//! Weather scheduling owned by the host thread. The worker receives a
//! rounded cell and an opaque token. No I/O or blocking waits occur here.
use super::derive::{cell, due};
use serde_json::value::RawValue;
use std::{
    collections::{BTreeMap, VecDeque},
    sync::Arc,
};

const SLOT_S: f64 = 900.;
const CACHE_MAX: usize = 256;
const REFRESH_S: f64 = 600.;
const REFETCH_M: f64 = 25_000.;
const RETRY_S: f64 = 120.;
/// The worker's network deadline is ten seconds. As in Service.get,
/// allow twice that before abandoning a shared result.
const SHARED_TIMEOUT_S: f64 = 20.;

type Message = Arc<RawValue>;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd)]
struct Key {
    lat: u64,
    lon: u64,
    slot: i64,
}

impl Key {
    fn new(lat: f64, lon: f64, now: f64) -> Self {
        // Python's tuple keys treat both signs of zero as equal.
        let bits = |v: f64| if v == 0. { 0 } else { v.to_bits() };
        Self {
            lat: bits(lat),
            lon: bits(lon),
            slot: (now / SLOT_S).floor() as i64,
        }
    }
}

/// Pass this value through the worker unchanged, including after an error.
/// The sequence distinguishes delayed replies for the same cell and slot.
#[derive(Clone, Copy, Debug)]
pub struct Job {
    pub lat: f64,
    pub lon: f64,
    key: Key,
    sequence: u64,
}

#[derive(Debug)]
pub enum Action {
    /// No work is due, or another client's worker will supply the reply.
    Idle,
    Cached(Message),
    Fetch(Job),
}

#[derive(Default)]
struct Tracker {
    last: Option<(f64, f64, f64)>,
    retry_at: f64,
    pending: Option<Key>,
    msg: Option<Message>,
}

impl Tracker {
    fn due(&self, lat: f64, lon: f64, now: f64) -> bool {
        due(
            self.pending.is_some(),
            self.retry_at,
            self.last,
            (lat, lon),
            now,
            REFRESH_S,
            REFETCH_M,
        )
    }
    fn done(&mut self, lat: f64, lon: f64, now: f64, result: Result<&Message, f64>) {
        self.pending = None;
        match result {
            Ok(msg) => {
                self.last = Some((lat, lon, now));
                self.msg = Some(msg.clone());
            }
            Err(retry) => self.retry_at = now + RETRY_S.max(retry),
        }
    }
}

// Record the actual pose for the movement threshold. Even when clients
// share a cell their last successful positions need not coincide.
struct Waiter {
    lat: f64,
    lon: f64,
    owner: bool,
}

struct Flight {
    sequence: u64,
    deadline: f64,
    waiters: BTreeMap<u64, Waiter>,
}

#[derive(Default)]
pub struct Service {
    sequence: u64,
    clients: BTreeMap<u64, Tracker>,
    flights: BTreeMap<Key, Flight>,
    // Up to 256 successful cells in insertion order. Hits do not promote
    // an entry. Only look up the cache when the client's pose is due.
    cache: VecDeque<(Key, Message)>,
}

impl Service {
    pub(super) fn pending(&self, job: Job) -> bool {
        self.flights
            .get(&job.key)
            .is_some_and(|f| f.sequence == job.sequence)
    }

    /// Use Unix seconds for both the 15-minute cache slot and tracker.
    /// Enqueue Fetch without waiting. Report queue refusal as an error via
    /// complete so the connection can retry without waiting for expiration.
    pub fn begin(&mut self, id: u64, lat: f64, lon: f64, now: f64) -> Action {
        if !lat.is_finite() || !lon.is_finite() || !now.is_finite() {
            return Action::Idle;
        }
        let tracker = self.clients.entry(id).or_default();
        if !tracker.due(lat, lon, now) {
            return Action::Idle;
        }
        let (clat, clon) = cell(lat, lon);
        let key = Key::new(clat, clon, now);
        if let Some((_, msg)) = self.cache.iter().find(|(k, _)| *k == key) {
            tracker.done(lat, lon, now, Ok(msg));
            return Action::Cached(msg.clone());
        }
        tracker.pending = Some(key);
        if let Some(flight) = self.flights.get_mut(&key) {
            flight.waiters.insert(
                id,
                Waiter {
                    lat,
                    lon,
                    owner: false,
                },
            );
            return Action::Idle;
        }
        self.sequence = self.sequence.wrapping_add(1);
        let sequence = self.sequence;
        self.flights.insert(
            key,
            Flight {
                sequence,
                deadline: now + SHARED_TIMEOUT_S,
                waiters: BTreeMap::from([(
                    id,
                    Waiter {
                        lat,
                        lon,
                        owner: true,
                    },
                )]),
            },
        );
        Action::Fetch(Job {
            lat: clat,
            lon: clon,
            key,
            sequence,
        })
    }

    /// Success hands every waiting connection a reference to the same
    /// serialized message. On failure only the fetch owner saw Retry-After
    /// in weather.py. Other waiters got an ordinary shared-fetch error.
    pub fn complete(
        &mut self,
        job: Job,
        now: f64,
        result: Result<Message, f64>,
    ) -> Vec<(u64, Message)> {
        let Some(flight) = self.flights.get(&job.key) else {
            return Vec::new();
        };
        if flight.sequence != job.sequence || !now.is_finite() {
            return Vec::new();
        }
        let flight = self.flights.remove(&job.key).unwrap();
        let result = if now >= flight.deadline {
            Err(0.)
        } else {
            result
        };
        if let Ok(msg) = &result {
            if self.cache.len() >= CACHE_MAX {
                self.cache.pop_front();
            }
            self.cache.push_back((job.key, msg.clone()));
        }
        let mut replies = Vec::new();
        for (id, w) in flight.waiters {
            let Some(tracker) = self.clients.get_mut(&id) else {
                continue;
            };
            let reply = result
                .as_ref()
                .map_err(|&retry| if w.owner { retry } else { 0. });
            tracker.done(w.lat, w.lon, now, reply);
            if let Ok(msg) = reply {
                replies.push((id, msg.clone()));
            }
        }
        replies
    }

    /// Bound the lifetime of a dropped or stalled worker request. Late
    /// completions cannot refresh the cache or wake a replacement request.
    pub fn expire(&mut self, now: f64) {
        if !now.is_finite() {
            return;
        }
        self.flights.retain(|_, flight| {
            if now < flight.deadline {
                return true;
            }
            for (&id, w) in &flight.waiters {
                if let Some(tracker) = self.clients.get_mut(&id) {
                    tracker.done(w.lat, w.lon, now, Err(0.));
                }
            }
            false
        });
    }

    /// A failed fetch does not erase the last message sent on this socket.
    pub fn replay(&self, id: u64) -> Option<Message> {
        self.clients.get(&id)?.msg.clone()
    }

    /// Called on unload and disconnect. Each remaining flight has at
    /// least one live client. One client can own at most one waiter.
    pub fn disconnect(&mut self, id: u64) {
        let Some(key) = self.clients.remove(&id).and_then(|t| t.pending) else {
            return;
        };
        if let Some(flight) = self.flights.get_mut(&key) {
            flight.waiters.remove(&id);
            if flight.waiters.is_empty() {
                self.flights.remove(&key);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::value::to_raw_value;
    fn value(n: u64) -> Message {
        Arc::from(to_raw_value(&n).unwrap())
    }
    fn fetch(action: Action) -> Job {
        let Action::Fetch(job) = action else {
            panic!("expected a fetch, got {action:?}")
        };
        job
    }
    fn idle(action: Action) {
        assert!(matches!(action, Action::Idle));
    }
    #[test]
    fn share_one_fetch_but_track_real_positions_and_completion_time() {
        let mut s = Service::default();
        let job = fetch(s.begin(1, 0., -0.049, 1.));
        assert_eq!((job.lat, job.lon), (0., 0.));
        idle(s.begin(1, 42., 1., 2.)); // still in flight
        idle(s.begin(2, 0., 0.049, 3.));
        let msg = value(3);
        let replies = s.complete(job, 5., Ok(msg.clone()));
        assert_eq!(
            replies.iter().map(|(id, _)| *id).collect::<Vec<_>>(),
            [1, 2]
        );
        for (id, data) in replies {
            assert!(Arc::ptr_eq(&msg, &data));
            assert!(Arc::ptr_eq(&msg, &s.replay(id).unwrap()));
        }
        // At this longitude the first driver moved over 25 km but the second did not.
        fetch(s.begin(1, 0., 0.2, 6.));
        idle(s.begin(2, 0., 0.2, 6.));
        idle(s.begin(2, 0., 0.049, 604.999));
        let Action::Cached(hit) = s.begin(2, 0., 0.049, 605.) else {
            panic!("cache miss")
        };
        assert!(Arc::ptr_eq(&hit, &msg));
        assert_eq!(s.clients[&2].last, Some((0., 0.049, 605.)));
    }
    #[test]
    fn failure_preserves_weather_and_only_owner_receives_provider_backoff() {
        let mut s = Service::default();
        let a = fetch(s.begin(1, 45., 3., 1000.));
        s.complete(a, 1002., Ok(value(7)));
        let b = fetch(s.begin(1, 46., 3., 1003.));
        idle(s.begin(2, 46., 3., 1004.));
        assert!(s.complete(b, 1005., Err(300.)).is_empty());
        assert_eq!(s.cache.len(), 1);
        assert_eq!(s.replay(1).unwrap().get(), "7");
        assert!(s.replay(2).is_none());
        idle(s.begin(2, 46., 3., 1124.999));
        let c = fetch(s.begin(2, 46., 3., 1125.));
        s.complete(c, 1126., Ok(value(8)));
        idle(s.begin(1, 46., 3., 1304.999));
        assert!(matches!(s.begin(1, 46., 3., 1305.), Action::Cached(_)));
        assert_eq!(s.replay(1).unwrap().get(), "8");
    }
    #[test]
    fn late_results_never_replace_newer_jobs_or_wake_reused_connections() {
        let mut s = Service::default();
        let a = fetch(s.begin(1, 10., 20., 0.));
        idle(s.begin(2, 10., 20., 1.));
        s.disconnect(1);
        assert_eq!(s.complete(a, 2., Ok(value(1))).len(), 1);
        assert!(s.replay(1).is_none());
        s.disconnect(2);
        let old = fetch(s.begin(2, 10., 22., 3.));
        s.disconnect(2);
        assert!(s.flights.is_empty());
        let new = fetch(s.begin(2, 10., 22., 4.));
        assert!(s.complete(old, 5., Ok(value(2))).is_empty());
        assert!(s.replay(2).is_none());
        assert_eq!(s.complete(new, 6., Ok(value(3))).len(), 1);
        assert!(s.complete(new, 7., Ok(value(4))).is_empty());
        assert_eq!(s.replay(2).unwrap().get(), "3");
    }
    #[test]
    fn stalled_fetch_expires_and_has_no_cache_entry() {
        let mut s = Service::default();
        let a = fetch(s.begin(1, 5., 6., 0.));
        idle(s.begin(2, 5., 6., 1.));
        s.expire(19.999);
        assert_eq!(s.flights.len(), 1);
        s.expire(20.);
        assert!(s.flights.is_empty());
        idle(s.begin(1, 5., 6., 139.999));
        let b = fetch(s.begin(1, 5., 6., 140.));
        idle(s.begin(2, 5., 6., 140.));
        assert!(s.complete(a, 141., Ok(value(1))).is_empty());
        assert!(s.complete(b, 160., Ok(value(2))).is_empty());
        assert!(s.cache.is_empty());
        assert_eq!(s.clients[&2].retry_at, 280.);
    }
    #[test]
    fn hits_do_not_change_fifo_order_and_old_slots_are_distinct() {
        let mut s = Service::default();
        for i in 0..CACHE_MAX as u64 {
            let job = fetch(s.begin(i, 0., i as f64 - 120., 899.));
            s.complete(job, 899., Ok(value(i)));
            s.disconnect(i);
        }
        assert_eq!(s.cache.len(), CACHE_MAX);
        assert!(matches!(s.begin(1, 0., -120., 899.999), Action::Cached(_)));
        let job = fetch(s.begin(2, 0., -120., 900.));
        s.complete(job, 901., Ok(value(999)));
        fetch(s.begin(3, 0., -120., 899.));
        assert_eq!(s.cache.len(), CACHE_MAX);
        assert_eq!(s.replay(1).unwrap().get(), "0");
        assert_eq!(s.replay(2).unwrap().get(), "999");
    }
}
