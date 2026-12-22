//! Ground workers share a fixed concurrency budget. Leave saturated
//! requests in the socket inbox, retaining transport backpressure.
use super::{ground, Server, Service};
use earth_world::geodesy::Frame;
use serde_json::value::RawValue;
use std::{
    collections::VecDeque,
    io,
    sync::{mpsc, Arc, Mutex, Weak},
    thread,
};

pub(crate) const PER_CLIENT: usize = 4;
#[derive(Default)]
pub(crate) struct Pending {
    pub live: Arc<()>,
    pub running: usize,
    pub waiting: bool,
    pub replies: VecDeque<Box<RawValue>>,
}
struct Work {
    id: u64,
    live: Weak<()>,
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
        let work = Work {
            id,
            live: Arc::downgrade(&pending.live),
            job,
        };
        // Each credit covers one slot from submission through receipt of
        // the result. Even a burst with all workers asleep fits the channel.
        if self.tx.as_ref().unwrap().try_send(work).is_err() {
            return false;
        }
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
                        let Ok(Work { id, live, job }) = next else {
                            break;
                        };
                        let cancelled = || live.strong_count() == 0;
                        let result = (!cancelled()).then(|| {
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
