//! One decoded cache per pinned snow pack. Only manifest keys enter this
//! cache. Fetch, decode, waiting and eviction drops run outside its mutex.
use crate::snowpack::Shard;
use std::{
    collections::{BTreeMap, VecDeque},
    panic::{catch_unwind, AssertUnwindSafe},
    sync::{Arc, Mutex, MutexGuard, OnceLock},
    time::{Duration, Instant},
};

const MAX_SHARDS: usize = 48;
const MAX_BYTES: usize = 128 << 20;
const RETRY: Duration = Duration::from_secs(30);
type Key = (u16, u16);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Failure {
    /// Transport, cancellation or exhausted integrity retries.
    Transient,
    /// Verified bytes failed schema validation, or native replay failed.
    Permanent,
}

enum Status {
    Loading(Arc<OnceLock<Option<Arc<Shard>>>>),
    RetryAt(Instant),
    Permanent,
}

struct Entry {
    key: Key,
    shard: Arc<Shard>,
    bytes: usize,
}

#[derive(Default)]
struct State {
    home: Option<Key>,
    lru: VecDeque<Entry>,
    bytes: usize,
    status: BTreeMap<Key, Status>,
}

impl State {
    fn position(&self, key: Key) -> Option<usize> {
        self.lru.iter().position(|entry| entry.key == key)
    }

    fn remove(&mut self, index: usize) -> Entry {
        let entry = self.lru.remove(index).expect("resident index");
        self.bytes -= entry.bytes;
        entry
    }

    /// Return displaced allocations to drop after releasing the mutex.
    fn remember(&mut self, entry: Entry) -> Vec<Entry> {
        let mut evicted = Vec::new();
        if entry.bytes > MAX_BYTES {
            evicted.push(entry);
            return evicted;
        }
        self.bytes += entry.bytes;
        self.lru.push_back(entry);
        while self.bytes > MAX_BYTES || self.lru.len() > MAX_SHARDS {
            // At most one home shard, and it fits on its own.
            let index = usize::from(Some(self.lru[0].key) == self.home);
            evicted.push(self.remove(index));
        }
        evicted
    }
}

#[derive(Default)]
pub struct Cache(Mutex<State>);

impl Cache {
    fn state(&self) -> MutexGuard<'_, State> {
        self.0.lock().expect("snow pack cache mutex")
    }

    pub fn pin_home(&self, key: impl Into<Option<Key>>) {
        self.state().home = key.into();
    }

    /// Retained decoded allocations only. A reader may still hold an Arc
    /// after the entry has been evicted.
    pub fn decoded_bytes(&self) -> usize {
        self.state().bytes
    }

    /// A temporary cooldown still counts as retryable for pack_pending.
    pub fn retryable(&self, key: Key) -> bool {
        !matches!(self.state().status.get(&key), Some(Status::Permanent))
    }

    pub fn fail_shard(&self, key: Key) {
        let mut state = self.state();
        let removed = state.position(key).map(|i| state.remove(i));
        if let Some(Status::Loading(flight)) = state.status.insert(key, Status::Permanent) {
            let _ = flight.set(None);
        }
        drop(state);
        drop(removed);
    }

    pub fn load(
        &self,
        key: Key,
        fetch: impl FnOnce() -> Result<Shard, Failure>,
    ) -> Option<Arc<Shard>> {
        self.load_with_clock(key, fetch, Instant::now)
    }

    fn load_with_clock(
        &self,
        key: Key,
        fetch: impl FnOnce() -> Result<Shard, Failure>,
        now: impl Fn() -> Instant,
    ) -> Option<Arc<Shard>> {
        let flight = {
            let mut state = self.state();
            if let Some(i) = state.position(key) {
                let entry = state.lru.remove(i).expect("resident index");
                let shard = entry.shard.clone();
                state.lru.push_back(entry);
                return Some(shard);
            }
            match state.status.get(&key) {
                Some(Status::Permanent) => return None,
                Some(Status::RetryAt(time)) if *time > now() => return None,
                Some(Status::Loading(flight)) => {
                    let flight = flight.clone();
                    drop(state);
                    return flight.wait().clone();
                }
                _ => {}
            }
            let flight = Arc::new(OnceLock::new());
            state.status.insert(key, Status::Loading(flight.clone()));
            flight
        };

        // The fetch closure owns its work. A panic must never strand
        // another worker waiting for the same shard.
        let loaded = catch_unwind(AssertUnwindSafe(|| {
            fetch().map(|shard| Entry {
                key,
                bytes: shard.decoded_bytes(),
                shard: Arc::new(shard),
            })
        }))
        .unwrap_or(Err(Failure::Permanent));

        let mut state = self.state();
        if matches!(state.status.get(&key), Some(Status::Permanent)) {
            // fail_shard already woke all waiters and vetoed this result.
            return None;
        }
        let mut evicted = Vec::new();
        let result = match loaded {
            Ok(entry) => {
                state.status.remove(&key);
                let shard = entry.shard.clone();
                evicted = state.remember(entry);
                Some(shard)
            }
            Err(Failure::Transient) => {
                state.status.insert(key, Status::RetryAt(now() + RETRY));
                None
            }
            Err(Failure::Permanent) => {
                state.status.insert(key, Status::Permanent);
                None
            }
        };
        let _ = flight.set(result.clone());
        drop(state);
        drop(evicted);
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{sync::mpsc, thread};

    const HOME: Key = (71, 13);

    #[test]
    fn cooldown_starts_at_failure_and_retries_at_deadline() {
        let cache = Cache::default();
        let start = Instant::now();
        let at = |ms| start + Duration::from_millis(ms);
        let miss = |ms| cache.load_with_clock(HOME, || Err(Failure::Transient), || at(ms));
        let hit = |ms| cache.load_with_clock(HOME, || Ok(Shard::default()), || at(ms));
        assert!(miss(0).is_none());
        assert!(cache.retryable(HOME));
        assert!(hit(29_999).is_none());
        assert!(miss(30_000).is_none());
        assert!(hit(59_999).is_none());
        assert!(hit(60_000).is_some());
        assert!(cache.retryable(HOME));
    }

    #[test]
    fn permanent_schema_and_replay_failure_invalidate_even_the_home_shard() {
        let cache = Cache::default();
        cache.pin_home(HOME);
        let mut shard = Shard::default();
        shard.cells.push(Default::default());
        shard.cells[0].rows.push(vec![[0; 6]; 40]);
        let bytes = shard.decoded_bytes();
        let first = cache.load(HOME, || Ok(shard)).unwrap();
        assert_eq!(cache.decoded_bytes(), bytes);
        assert!(Arc::ptr_eq(
            &first,
            &cache.load(HOME, || unreachable!()).unwrap()
        ));
        cache.fail_shard(HOME);
        assert_eq!(cache.decoded_bytes(), 0);
        assert!(!cache.retryable(HOME));
        assert!(cache.load(HOME, || Ok(Shard::default())).is_none());
        assert!(cache.load((1, 1), || Err(Failure::Permanent)).is_none());
        assert!(!cache.retryable((1, 1)));
        assert!(cache.load((1, 1), || Ok(Shard::default())).is_none());
    }

    #[test]
    fn count_bytes_recency_and_repin_follow_the_same_eviction_order() {
        // Use the dev oracle's charges without allocating a 128 MiB fixture.
        let cache = Cache::default();
        let insert = |key, bytes| {
            cache.state().remember(Entry {
                key,
                shard: Arc::new(Shard::default()),
                bytes,
            });
        };
        let keys = || cache.state().lru.iter().map(|e| e.key).collect::<Vec<_>>();
        let size = 93_576;
        cache.pin_home(HOME);
        insert(HOME, size);
        for i in 0..50 {
            insert((i, 0), size);
        }
        assert_eq!(keys()[..2], [HOME, (3, 0)]);
        assert!(cache.load((3, 0), || unreachable!()).is_some());
        insert((50, 0), size);
        insert((51, 0), MAX_BYTES + 1);
        assert_eq!(keys().len(), 48);
        assert_eq!(keys()[..2], [HOME, (5, 0)]);
        assert_eq!(keys()[46..], [(3, 0), (50, 0)]);
        assert_eq!(cache.decoded_bytes(), size * 48);
        insert((52, 0), MAX_BYTES - size);
        assert_eq!(keys(), [HOME, (52, 0)]);
        assert_eq!(cache.decoded_bytes(), MAX_BYTES);
        cache.pin_home((52, 0));
        insert((53, 0), size);
        assert_eq!(keys(), [(52, 0), (53, 0)]);
        insert((54, 0), size + 1);
        assert_eq!(keys(), [(52, 0)]);
        assert_eq!(cache.decoded_bytes(), MAX_BYTES - size);
        cache.pin_home(None);
        insert((55, 0), MAX_BYTES);
        assert_eq!(keys(), [(55, 0)]);
        assert_eq!(cache.decoded_bytes(), MAX_BYTES);
    }

    #[derive(Clone, Copy)]
    enum Finish {
        Success,
        Error,
        Invalidate,
        Panic,
    }

    fn together(finish: Finish) {
        let cache = Cache::default();
        let (started, begin) = mpsc::channel();
        let (release, run) = mpsc::channel();
        let timeout = Duration::from_secs(5);
        thread::scope(|scope| {
            let cache = &cache;
            let leader = scope.spawn(move || {
                cache.load(HOME, || {
                    started.send(()).unwrap();
                    run.recv_timeout(timeout).unwrap();
                    match finish {
                        Finish::Success | Finish::Invalidate => Ok(Shard::default()),
                        Finish::Error => Err(Failure::Transient),
                        Finish::Panic => panic!("loader failed"),
                    }
                })
            });
            begin.recv_timeout(timeout).unwrap();
            let follower = scope.spawn(|| cache.load(HOME, || unreachable!()));
            let deadline = Instant::now() + timeout;
            // Owner, map and waiter must all hold the same completion cell.
            while !matches!(cache.state().status.get(&HOME),
                Some(Status::Loading(f)) if Arc::strong_count(f) == 3)
            {
                assert!(Instant::now() < deadline, "follower did not join");
                thread::yield_now();
            }
            // Other keys stay usable while a fetch blocks.
            assert!(cache.load((0, 0), || Ok(Shard::default())).is_some());
            if matches!(finish, Finish::Invalidate) {
                cache.fail_shard(HOME);
            }
            release.send(()).unwrap();
            let first = leader.join().unwrap();
            let second = follower.join().unwrap();
            if matches!(finish, Finish::Success) {
                assert!(Arc::ptr_eq(&first.unwrap(), &second.unwrap()));
            } else {
                assert!(first.is_none() && second.is_none());
            }
            assert_eq!(
                cache.retryable(HOME),
                matches!(finish, Finish::Success | Finish::Error)
            );
            assert!(!matches!(
                cache.state().status.get(&HOME),
                Some(Status::Loading(_))
            ));
        });
    }

    #[test]
    fn coalesces_concurrent_loads_and_wakes_waiters_on_all_exits() {
        for finish in [
            Finish::Success,
            Finish::Error,
            Finish::Invalidate,
            Finish::Panic,
        ] {
            together(finish);
        }
    }
}
