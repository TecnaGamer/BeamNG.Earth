//! One blocking provider worker. Host dispatch handles admission and replay,
//! never DNS, HTTP, JSON decoding or physical weather calculations.
use super::{
    derive, present,
    service::{Action, Job, Service},
    snow_tracker,
};
use crate::{
    world::{winter, Backend, Request, World},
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
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

type Forecast = Arc<RawValue>;
type RoadProvider = Box<dyn FnMut(&snow_tracker::Job) -> Result<present::State, f64> + Send>;
type RoadResult = Result<snow_tracker::State<Box<RawValue>>, f64>;

struct Driver {
    id: u64,
    job: snow_tracker::Job,
    owner: Weak<()>,
    queued: Instant,
}
enum Work {
    Forecast(Job, Weak<()>),
    Road(Driver),
}
enum ResultRow {
    Forecast(Job, Result<Forecast, f64>),
    Road(Driver, RoadResult),
}

/// Access to the same provider worker as the current-weather service.
/// Holding this handle cannot keep the worker alive during shutdown.
pub struct Roads(Weak<mpsc::SyncSender<Work>>);

impl Roads {
    /// Call only after accepting the motion on this anchor.
    pub fn pose(&self, r: &mut Request<'_>) {
        let Some(tx) = self.0.upgrade() else { return };
        let Some(job) = winter::begin(r) else { return };
        let owner = Arc::new(());
        let request = Driver {
            id: r.id,
            job,
            owner: Arc::downgrade(&owner),
            queued: Instant::now(),
        };
        r.client.wet_job = Some(owner);
        if let Err(err) = tx.try_send(Work::Road(request)) {
            let (mpsc::TrySendError::Full(Work::Road(request))
            | mpsc::TrySendError::Disconnected(Work::Road(request))) = err
            else {
                unreachable!()
            };
            r.client.wet_job = None;
            r.client
                .snow
                .as_mut()
                .unwrap()
                .complete(request.job, now(), Err(0.));
        }
    }
}

pub(crate) struct Worker {
    service: Service,
    tx: Option<Arc<mpsc::SyncSender<Work>>>,
    road_ready: Vec<(Driver, RoadResult)>,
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
                if self.active.len() < 2
                    && self
                        .tx
                        .as_ref()
                        .unwrap()
                        .try_send(Work::Forecast(job, Arc::downgrade(&owner)))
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
        fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
    ) -> io::Result<()> {
        self.start_weather(fetch, None).map(drop)
    }

    pub fn enable_weather_and_roads(
        &mut self,
        fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
        roads: impl FnMut(&snow_tracker::Job) -> Result<present::State, f64> + Send + 'static,
    ) -> io::Result<Roads> {
        self.start_weather(fetch, Some(Box::new(roads)))
    }

    fn start_weather(
        &mut self,
        mut fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
        mut roads: Option<RoadProvider>,
    ) -> io::Result<Roads> {
        if self.service.weather.is_some() {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "weather is already enabled",
            ));
        }
        let notify = self.host.notifier();
        // Keep at most two distinct current forecasts. With road state
        // enabled, leave bounded room for drivers sharing hourly data.
        let (tx, jobs) = mpsc::sync_channel::<Work>(if roads.is_some() { 8 } else { 1 });
        let tx = Arc::new(tx);
        let handle = Roads(Arc::downgrade(&tx));
        let alive = handle.0.clone();
        let (out, rx) = mpsc::channel();
        let thread = thread::Builder::new()
            .name("weather".into())
            .spawn(move || {
                for work in jobs {
                    if alive.strong_count() == 0 {
                        break;
                    }
                    let row = match work {
                        Work::Forecast(job, owner) => {
                            if owner.strong_count() == 0 {
                                continue;
                            }
                            let result = fetch(job.lat, job.lon).and_then(|value| {
                                let msg = derive::derive(&value, Some(job.lat), Some(job.lon))
                                    .map_err(|_| 0.)?;
                                to_raw_value(&msg).map(Arc::from).map_err(|_| 0.)
                            });
                            ResultRow::Forecast(job, result)
                        }
                        Work::Road(driver) => {
                            if driver.owner.strong_count() == 0 {
                                continue;
                            }
                            let result = if driver.queued.elapsed() >= Duration::from_secs(10) {
                                Err(0.)
                            } else {
                                roads.as_mut().expect("road sender requires a provider")(
                                    &driver.job,
                                )
                                .and_then(|state| {
                                    Ok(snow_tracker::State {
                                        message: to_raw_value(&state.message).map_err(|_| 0.)?,
                                        depth_bin: *state.parts.ground.get(8).ok_or(0.)?,
                                        pack_pending: false,
                                    })
                                })
                            };
                            ResultRow::Road(driver, result)
                        }
                    };
                    if out.send(row).is_err() {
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
            road_ready: Vec::new(),
            blocked: BTreeMap::new(),
        });
        Ok(handle)
    }

    /// Called after transport polling. A stopped reader cannot stall a peer.
    pub fn finish_weather(&mut self) {
        let Some(worker) = &mut self.service.weather else {
            return;
        };
        for row in worker.rx.try_iter() {
            match row {
                ResultRow::Forecast(job, result) => {
                    worker
                        .blocked
                        .extend(worker.service.complete(job, now(), result))
                }
                ResultRow::Road(driver, result) => worker.road_ready.push((driver, result)),
            }
        }
        if !worker.active.is_empty() {
            worker.service.expire(now());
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
        let mut i = 0;
        while i < worker.road_ready.len() {
            let driver = &worker.road_ready[i].0;
            let Some(client) = self.clients.get_mut(&driver.id).filter(|c| {
                driver.owner.strong_count() > 0 && !c.session.unloaded && !c.wire.is_closing()
            }) else {
                let _ = worker.road_ready.swap_remove(i);
                continue;
            };
            if client.blocked {
                i += 1;
                continue;
            }
            let (driver, result) = worker.road_ready.swap_remove(i);
            client.session.wet_job = None;
            if let Some(payload) =
                client
                    .session
                    .snow
                    .as_mut()
                    .unwrap()
                    .complete(driver.job, now(), result)
            {
                if Reply(&client.wire).send(payload).is_ok() {
                    client.blocked = client.wire.drain_wait();
                }
            }
        }
    }
}
