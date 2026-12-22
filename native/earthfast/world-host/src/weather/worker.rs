//! One blocking provider worker. Host dispatch handles admission and replay,
//! never DNS, HTTP, JSON decoding or physical weather calculations.
use super::{
    derive,
    service::{Action, Job, Service},
};
use crate::{
    world::{Backend, World},
    Message, Reply, Server,
};
use serde_json::{
    value::{to_raw_value, RawValue},
    Value,
};
use std::{
    collections::BTreeMap,
    io,
    sync::{mpsc, Arc, Weak},
    thread,
    time::{SystemTime, UNIX_EPOCH},
};

type Forecast = Arc<RawValue>;
type ResultRow = (Job, Result<Forecast, f64>);

pub(crate) struct Worker {
    service: Service,
    tx: Option<mpsc::SyncSender<(Job, Weak<()>)>>,
    rx: mpsc::Receiver<ResultRow>,
    thread: Option<thread::JoinHandle<()>>,
    active: Vec<(Job, Arc<()>)>,
    blocked: BTreeMap<u64, Forecast>,
}

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

impl Worker {
    pub(crate) fn pose(&mut self, id: u64, msg: &Message, reply: Reply<'_>) {
        let Some(lat) = msg
            .get("lat")
            .and_then(Value::as_f64)
            .filter(|n| (-90.0..=90.0).contains(n))
        else {
            return;
        };
        let Some(lon) = msg
            .get("lon")
            .and_then(Value::as_f64)
            .filter(|n| (-180.0..=180.0).contains(n))
        else {
            return;
        };
        let at = now();
        match self.service.begin(id, lat, lon, at) {
            Action::Idle => {}
            Action::Cached(v) => {
                self.blocked.remove(&id);
                let _ = reply.send(&v);
            }
            Action::Fetch(job) => {
                let owner = Arc::new(());
                if self
                    .tx
                    .as_ref()
                    .unwrap()
                    .try_send((job, Arc::downgrade(&owner)))
                    .is_ok()
                {
                    self.active.push((job, owner));
                } else {
                    self.service.complete(job, at, Err(0.));
                }
            }
        }
    }
    pub(crate) fn replay(&mut self, id: u64, reply: Reply<'_>) {
        if let Some(weather) = self.service.replay(id) {
            self.blocked.remove(&id);
            let _ = reply.send(&weather);
        }
    }
    pub(crate) fn disconnect(&mut self, id: u64) {
        self.blocked.remove(&id);
        self.service.disconnect(id);
        self.prune();
    }
    fn prune(&mut self) {
        self.active.retain(|(job, _)| self.service.pending(*job));
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        self.active.clear();
        self.tx.take();
        if let Some(worker) = self.thread.take() {
            let _ = worker.join();
        }
    }
}

impl<B: Backend> Server<World<B>> {
    /// Attach before polling. The caller applies provider limits and a
    /// ten-second deadline. Errors carry a requested retry delay in seconds.
    pub fn enable_weather(
        &mut self,
        mut fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
    ) -> io::Result<()> {
        if self.service.weather.is_some() {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "weather is already enabled",
            ));
        }
        let notify = self.host.notifier();
        // One active request, one waiting. A third distinct cell retries
        // later. Several clients in one cell share the single request.
        let (tx, jobs) = mpsc::sync_channel::<(Job, Weak<()>)>(1);
        let (out, rx) = mpsc::channel();
        let thread = thread::Builder::new()
            .name("weather".into())
            .spawn(move || {
                for (job, owner) in jobs {
                    if owner.strong_count() == 0 {
                        continue;
                    }
                    let result = fetch(job.lat, job.lon).and_then(|value| {
                        let msg =
                            derive::derive(&value, Some(job.lat), Some(job.lon)).map_err(|_| 0.)?;
                        to_raw_value(&msg).map(Arc::from).map_err(|_| 0.)
                    });
                    if out.send((job, result)).is_err() {
                        break;
                    }
                    notify();
                }
            })?;
        self.service.weather = Some(Worker {
            service: Service::default(),
            tx: Some(tx),
            rx,
            thread: Some(thread),
            active: Vec::new(),
            blocked: BTreeMap::new(),
        });
        Ok(())
    }

    /// Called after transport polling. A stopped reader cannot stall a peer.
    pub fn finish_weather(&mut self) {
        let Some(worker) = &mut self.service.weather else {
            return;
        };
        if worker.active.is_empty() {
            // A disconnected driver's fetch may still have completed.
            // Drain stale messages even on an otherwise idle server.
            while worker.rx.try_recv().is_ok() {}
        } else {
            let at = now();
            for (job, result) in worker.rx.try_iter() {
                worker
                    .blocked
                    .extend(worker.service.complete(job, at, result));
            }
            worker.service.expire(at);
            worker.prune();
        }
        worker.blocked.retain(|id, msg| {
            let Some(c) = self.clients.get_mut(id) else {
                return false;
            };
            if c.session.unloaded || c.wire.is_closing() {
                return false;
            }
            if c.blocked {
                return true;
            }
            if Reply(&c.wire).send(msg).is_ok() {
                c.blocked = c.wire.drain_wait();
            }
            false
        });
    }
}
