//! Places for ground questions. A question holds one while it reads and samples
//! tiles, so the places bound the memory. A wait for a download gives the place
//! back: then the question holds no decoded tile, and the others go on.
use super::mirror::{Key, Refused, Supply};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};

/// The supply of a session, for ground questions only.
pub struct Aside {
    supply: Arc<dyn Supply>,
    state: Mutex<State>,
    changed: Condvar,
}

struct State {
    free: usize,
    waiting: usize,
}

/// Given back when it is dropped.
pub struct Place<'a>(&'a Aside);

/// A wait outside. At its end the question takes a place again.
struct Wait<'a>(&'a Aside);

impl Aside {
    /// Questions that may wait at once, four players with all of theirs. So
    /// many threads are needed beside the places. One more waits for nothing
    /// and has no answer, or a hanging host could hold every thread.
    pub const WAITING: usize = 16;

    pub fn new(supply: Arc<dyn Supply>, places: usize) -> Self {
        Self {
            supply,
            state: Mutex::new(State {
                free: places,
                waiting: 0,
            }),
            changed: Condvar::new(),
        }
    }

    /// Take this before a question reads. Nobody keeps one during a download.
    pub fn place(&self) -> Place<'_> {
        self.take();
        Place(self)
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn take(&self) {
        let full = |state: &mut State| state.free == 0;
        let state = self.changed.wait_while(self.state(), full);
        state.unwrap_or_else(|e| e.into_inner()).free -= 1;
    }

    fn give(&self) {
        self.state().free += 1;
        self.changed.notify_one();
    }

    /// Wait for a download without a place.
    fn outside(&self, wait: impl FnOnce() -> Result<(), Refused>) -> Result<(), Refused> {
        let mut state = self.state();
        if state.waiting == Self::WAITING {
            return Err(Refused::Failed);
        }
        state.waiting += 1;
        drop(state);
        self.give();
        let _wait = Wait(self);
        wait()
    }
}

impl Drop for Place<'_> {
    fn drop(&mut self) {
        self.0.give();
    }
}

impl Drop for Wait<'_> {
    fn drop(&mut self) {
        self.0.state().waiting -= 1;
        self.0.take();
    }
}

impl Supply for Aside {
    fn unlisted(&self, key: Key) -> bool {
        self.supply.unlisted(key)
    }

    fn prepare(&self, keys: &[Key], list: bool, cancel: &dyn Fn() -> bool) -> Result<(), Refused> {
        self.outside(|| self.supply.prepare(keys, list, cancel))
    }

    fn deeper(
        &self,
        keys: &[Key],
        wanted: &dyn Fn(Key) -> bool,
        cancel: &dyn Fn() -> bool,
    ) -> Result<(), Refused> {
        self.outside(|| self.supply.deeper(keys, wanted, cancel))
    }

    fn blocked(&self, key: Key) {
        self.supply.blocked(key);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst},
        thread::{scope, yield_now},
        time::{Duration, Instant},
    };

    /// Every download hangs until the door opens. The time only ends a test
    /// that fails.
    struct Host(AtomicUsize, AtomicBool, Instant);

    impl Supply for Host {
        fn unlisted(&self, _: Key) -> bool {
            true
        }
        fn prepare(&self, _: &[Key], _: bool, _: &dyn Fn() -> bool) -> Result<(), Refused> {
            self.0.fetch_add(1, SeqCst);
            while !self.1.load(SeqCst) && self.2.elapsed() < Duration::from_secs(10) {
                yield_now();
            }
            Ok(())
        }
        fn deeper(
            &self,
            keys: &[Key],
            wanted: &dyn Fn(Key) -> bool,
            cancel: &dyn Fn() -> bool,
        ) -> Result<(), Refused> {
            assert!(wanted(keys[0]) && !wanted((13, 0, 0)) && cancel());
            self.prepare(keys, false, cancel)
        }
        fn blocked(&self, _: Key) {}
    }

    #[test]
    fn a_wait_for_the_archives_leaves_its_place_too() {
        let host = Arc::new(Host(0.into(), false.into(), Instant::now()));
        let aside = &Aside::new(host.clone(), 1);
        let deeper = || aside.deeper(&[(16, 1, 2)], &|key| key == (16, 1, 2), &|| true);
        scope(|scope| {
            let wait = scope.spawn(|| {
                let _place = aside.place();
                deeper()
            });
            while host.0.load(SeqCst) == 0 {
                yield_now();
            }
            // It waits, and this one has the place.
            let place = aside.place();
            assert_eq!((aside.state().waiting, wait.is_finished()), (1, false));
            aside.state().waiting = Aside::WAITING;
            assert_eq!(deeper(), Err(Refused::Failed));
            aside.state().waiting = 1;
            host.1.store(true, SeqCst);
            drop(place);
            assert_eq!(wait.join().unwrap(), Ok(()));
        });
        let state = aside.state();
        assert_eq!((state.free, state.waiting), (1, 0));
    }

    #[test]
    fn a_wait_leaves_its_place_to_others_and_takes_one_again() {
        let host = Arc::new(Host(0.into(), false.into(), Instant::now()));
        let aside = &Aside::new(host.clone(), 1);
        let (inside, ended) = (&AtomicUsize::new(0), &AtomicUsize::new(0));
        let read = || {
            assert_eq!(inside.fetch_add(1, SeqCst), 0, "one place");
            yield_now();
            inside.fetch_sub(1, SeqCst);
        };
        scope(|scope| {
            for _ in 0..Aside::WAITING {
                scope.spawn(move || {
                    let _place = aside.place();
                    read();
                    assert_eq!(aside.prepare(&[], false, &|| false), Ok(()));
                    read();
                    ended.fetch_add(1, SeqCst);
                });
            }
            while host.0.load(SeqCst) < Aside::WAITING {
                yield_now();
            }
            assert!(
                host.2.elapsed() < Duration::from_secs(10),
                "no wait together"
            );
            // All of them wait. The place is free, but one more may not wait.
            let place = aside.place();
            read();
            assert_eq!(aside.prepare(&[], false, &|| false), Err(Refused::Failed));
            // Nobody goes on while somebody else has the place.
            host.1.store(true, SeqCst);
            while aside.state().waiting > 0 {
                yield_now();
            }
            assert_eq!(ended.load(SeqCst), 0);
            drop(place);
        });
        let state = aside.state();
        assert_eq!((state.free, state.waiting), (1, 0));
    }
}
