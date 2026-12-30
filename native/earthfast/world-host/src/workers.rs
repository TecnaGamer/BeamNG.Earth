//! Ground workers share a fixed concurrency budget. Leave saturated
//! requests in the socket inbox, retaining transport backpressure.
use super::{ground, Server, Service};
use earth_world::geodesy::Frame;
use serde_json::{value::RawValue, Value};
use std::{
    collections::VecDeque,
    io,
    sync::{mpsc, Arc, Mutex, OnceLock, Weak},
    thread,
    time::{Duration, Instant},
};

pub(crate) const PER_CLIENT: usize = 4;
/// The mod gives a question up after this time (WAIT_S in ground.lua). It asks
/// again and drops the late answer.
const GIVEN_UP: Duration = Duration::from_secs(5);

/// One question on its way. Only the client owns it: when that is gone, the
/// work ends without an answer.
struct Asked {
    at: Instant,
    anchor: Value,
    /// From then on it ends with an empty answer.
    end: OnceLock<Instant>,
}

#[derive(Default)]
pub(crate) struct Pending {
    asked: VecDeque<Arc<Asked>>,
    pub running: usize,
    pub waiting: bool,
    pub replies: VecDeque<Box<RawValue>>,
}

impl Pending {
    /// A player's next question has no room, and holds up the blocks and
    /// teleports behind it. So the oldest one ends as soon as the mod has given
    /// it up: by its age, or because the player is somewhere else.
    pub fn press(&mut self, anchor: Option<&Value>) {
        if self.running < PER_CLIENT {
            return;
        }
        if let Some(oldest) = self.asked.front() {
            let moved = anchor != Some(&oldest.anchor);
            let end = oldest.at + if moved { Duration::ZERO } else { GIVEN_UP };
            let _ = oldest.end.set(end);
        }
    }
}

struct Work {
    id: u64,
    asked: Weak<Asked>,
    job: ground::Job,
}
type Lookup<T> = dyn Fn(&T, &<T as Service>::Session, u64) -> Option<(Frame, u32)> + Send;
type Completion = (u64, Option<Box<RawValue>>);

pub(crate) struct Pool<T: Service> {
    pub lookup: Box<Lookup<T>>,
    pub available: usize,
    pub waiting: VecDeque<u64>,
    tx: Option<mpsc::SyncSender<Work>>,
    results: mpsc::Receiver<Completion>,
    threads: Vec<thread::JoinHandle<()>>,
}

impl<T: Service> Pool<T> {
    pub fn retire(&mut self, id: u64, pending: &Pending) {
        if pending.waiting {
            self.waiting.retain(|&v| v != id);
        }
    }

    pub fn start(&mut self, id: u64, pending: &mut Pending, job: ground::Job) -> bool {
        let asked = Arc::new(Asked {
            at: Instant::now(),
            anchor: job.anchor().clone(),
            end: OnceLock::new(),
        });
        let work = Work {
            id,
            asked: Arc::downgrade(&asked),
            job,
        };
        // Each credit covers one slot from submission through receipt of
        // the result. Even a burst with all workers asleep fits the channel.
        if self.tx.as_ref().unwrap().try_send(work).is_err() {
            return false;
        }
        pending.asked.push_back(asked);
        pending.running += 1;
        self.available -= 1;
        true
    }
}

impl<T: Service> Drop for Pool<T> {
    fn drop(&mut self) {
        self.tx.take();
        for worker in self.threads.drain(..) {
            let _ = worker.join();
        }
    }
}

impl<T: Service> Server<T> {
    /// Install before accepting game sessions. The host resolves anchors,
    /// workers read elevation data. Providers must check cancellation before
    /// slow operations and bound the time spent in any blocking call.
    pub fn enable_ground(
        &mut self,
        workers: usize,
        lookup: impl Fn(&T, &T::Session, u64) -> Option<(Frame, u32)> + Send + 'static,
        sample: impl Fn(u32, &[f64], &[f64], &dyn Fn() -> bool) -> Result<Vec<f64>, &'static str>
            + Send
            + Sync
            + 'static,
    ) -> io::Result<()> {
        if !(1..=64).contains(&workers) || self.ground.is_some() || !self.clients.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid ground pool configuration",
            ));
        }
        let (tx, rx) = mpsc::sync_channel::<Work>(workers);
        let (done, results) = mpsc::channel();
        let mut pool = Pool {
            lookup: Box::new(lookup),
            available: workers,
            waiting: VecDeque::new(),
            tx: Some(tx),
            results,
            threads: vec![],
        };
        let rx = Arc::new(Mutex::new(rx));
        let sample = Arc::new(sample);
        for i in 0..workers {
            let (rx, done, sample) = (rx.clone(), done.clone(), sample.clone());
            let notify = self.host.notifier();
            pool.threads.push(
                thread::Builder::new()
                    .name(format!("bnge-ground-{i}"))
                    .spawn(move || loop {
                        let next = rx.lock().unwrap().recv();
                        let Ok(Work { id, asked, job }) = next else {
                            break;
                        };
                        let cancelled = || {
                            let over = |end: &Instant| *end <= Instant::now();
                            let asked = asked.upgrade();
                            asked.is_none_or(|asked| asked.end.get().is_some_and(over))
                        };
                        let result = (asked.strong_count() > 0).then(|| {
                            job.resolve(|zoom, lat, lon| {
                                if cancelled() {
                                    return Err("CancelledError");
                                }
                                std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                                    sample(zoom, lat, lon, &cancelled)
                                }))
                                .unwrap_or(Err("RuntimeError"))
                            })
                        });
                        // Before the result is seen: that is the end of its `Asked`.
                        drop(asked);
                        if done.send((id, result)).is_err() {
                            break;
                        }
                        notify();
                    })?,
            );
        }
        self.ground = Some(pool);
        Ok(())
    }

    pub(crate) fn completed(&mut self) -> usize {
        let Some(pool) = self.ground.as_mut() else {
            return 0;
        };
        let mut resume = Vec::new();
        let mut n = 0;
        while let Ok((id, result)) = pool.results.try_recv() {
            pool.available += 1;
            n += 1;
            if let Some(client) = self.clients.get_mut(&id) {
                client.ground.running -= 1;
                let open = |asked: &Arc<Asked>| Arc::weak_count(asked) > 0;
                client.ground.asked.retain(open);
                if let Some(payload) = result {
                    client.ground.replies.push_back(payload);
                }
                if !client.ground.waiting {
                    resume.push(id);
                }
            }
        }
        if n == 0 {
            return 0;
        }
        // Resume clients whose next frame was held before consuming new
        // requests. A paused socket retries its replies on Drained.
        let waiting = std::mem::take(&mut pool.waiting);
        for id in waiting {
            if let Some(client) = self.clients.get_mut(&id) {
                client.ground.waiting = false;
                self.process(id);
            }
        }
        for id in resume {
            self.process(id);
        }
        n
    }
}
