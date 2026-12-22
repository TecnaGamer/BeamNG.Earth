//! One blocking provider worker. Host dispatch handles admission and replay,
//! never DNS, HTTP, JSON decoding or physical weather calculations.
use super::{
    derive, present,
    service::{Action, Job, Service},
    shared, snow_tracker,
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
    collections::{BTreeMap, VecDeque},
    io,
    sync::{mpsc, Arc, Weak},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

type ReliefSource = Box<dyn FnMut(derive::Point) -> Option<i64> + Send>;
type Forecast = Arc<RawValue>;
type RoadProvider =
    Box<dyn FnMut(&snow_tracker::Job, Option<&[i64; 5]>) -> Result<present::State, f64> + Send>;
type RoadResult = Result<
    (
        snow_tracker::State<Box<RawValue>>,
        Option<Box<shared::Commit>>,
    ),
    f64,
>;

/// Owned exclusively by the poll thread. Pose handling and accepted
/// completions share this table without locking the provider.
pub(crate) struct Winter {
    state: shared::Shared,
    cleared: bool,
    delayed: BTreeMap<u64, Forecast>,
}

impl Winter {
    fn send(
        &mut self,
        clients: &mut BTreeMap<u64, crate::Client<crate::world::Client>>,
        view: shared::View,
    ) {
        let Ok(data) = to_raw_value(&view.message()) else {
            return;
        };
        let data: Forecast = data.into();
        for (&id, c) in clients.iter_mut() {
            if c.session.unloaded || c.session.lease().is_none() || c.wire.is_closing() {
                continue;
            }
            if c.blocked {
                // Each message replaces the complete view. Keep only the
                // latest state for a slow client without delaying peers.
                self.delayed.insert(id, data.clone());
            } else if Reply(&c.wire).send(&data).is_ok() {
                self.delayed.remove(&id);
                c.blocked = c.wire.drain_wait();
            }
        }
    }
    fn flush(&mut self, clients: &mut BTreeMap<u64, crate::Client<crate::world::Client>>) {
        if std::mem::take(&mut self.cleared) {
            self.send(clients, shared::View::default());
        }
        self.delayed.retain(|id, data| {
            let Some(c) = clients.get_mut(id) else {
                return false;
            };
            if c.session.unloaded || c.wire.is_closing() {
                return false;
            }
            if c.blocked {
                return true;
            }
            if Reply(&c.wire).send(data).is_ok() {
                c.blocked = c.wire.drain_wait();
            }
            false
        });
    }
}

struct Driver {
    id: u64,
    job: snow_tracker::Job,
    banks: Option<[i64; 5]>,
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
        let Some((job, check_site)) = winter::begin(r) else {
            return;
        };
        let banks = r.winter.as_mut().map(|winter| {
            if check_site && winter.state.leave(job.pose.point).broadcast.is_some() {
                winter.cleared = true;
            }
            winter.state.banks()
        });
        let owner = Arc::new(());
        let request = Driver {
            id: r.id,
            job,
            banks,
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
    pub(crate) winter: Option<Box<Winter>>,
    road_ready: VecDeque<(Driver, RoadResult)>,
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
        self.start_weather(fetch, None, None, None).map(drop)
    }

    pub fn enable_weather_and_roads(
        &mut self,
        fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
        mut roads: impl FnMut(&snow_tracker::Job) -> Result<present::State, f64> + Send + 'static,
    ) -> io::Result<Roads> {
        self.start_weather(fetch, Some(Box::new(move |job, _| roads(job))), None, None)
    }

    /// Accept full winter point results only for explicit no-pack sessions.
    /// A cover-disabled session still keeps shared road bank history.
    pub fn enable_weather_and_winter(
        &mut self,
        fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
        mut provider: impl FnMut(&snow_tracker::Job, &[i64; 5]) -> Result<present::State, f64>
            + Send
            + 'static,
        cover: bool,
        relief: impl FnMut(derive::Point) -> Option<i64> + Send + 'static,
    ) -> io::Result<Roads> {
        self.start_weather(
            fetch,
            Some(Box::new(move |job, banks| provider(job, banks.ok_or(0.)?))),
            Some(cover),
            cover.then(|| Box::new(relief) as ReliefSource),
        )
    }

    pub fn winter_state(&self) -> Option<&shared::Shared> {
        self.service
            .weather
            .as_ref()?
            .winter
            .as_ref()
            .map(|w| &w.state)
    }

    fn start_weather(
        &mut self,
        mut fetch: impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static,
        mut roads: Option<RoadProvider>,
        cover: Option<bool>,
        mut relief: Option<ReliefSource>,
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
                                    driver.banks.as_ref(),
                                )
                                .and_then(|state| {
                                    let commit = driver
                                        .banks
                                        .map(|_| {
                                            let site = driver.job.pose.point;
                                            let top = relief.as_mut().and_then(|sample| {
                                                sample(derive::cell(site.0, site.1))
                                            });
                                            shared::Commit::new(&state, site, top).map(Box::new)
                                        })
                                        .transpose()
                                        .map_err(|_| 0.)?;
                                    Ok((
                                        snow_tracker::State {
                                            message: to_raw_value(&state.message)
                                                .map_err(|_| 0.)?,
                                            depth_bin: *state.parts.ground.get(8).ok_or(0.)?,
                                            pack_pending: false,
                                        },
                                        commit,
                                    ))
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
            winter: cover.map(|on| {
                Box::new(Winter {
                    state: shared::Shared::new(on),
                    cleared: false,
                    delayed: Default::default(),
                })
            }),
            road_ready: VecDeque::new(),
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
                ResultRow::Road(driver, result) => worker.road_ready.push_back((driver, result)),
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
        if let Some(winter) = worker.winter.as_mut() {
            winter.flush(&mut self.clients);
        }
        // Preserve completion order for the shared hysteresis. A blocked
        // driver's state can wait while other drivers continue to play.
        for _ in 0..worker.road_ready.len() {
            let (driver, result) = worker.road_ready.pop_front().unwrap();
            let Some(client) = self.clients.get_mut(&driver.id).filter(|c| {
                driver.owner.strong_count() > 0 && !c.session.unloaded && !c.wire.is_closing()
            }) else {
                continue;
            };
            if client.blocked {
                worker.road_ready.push_back((driver, result));
                continue;
            }
            client.session.wet_job = None;
            let (state, commit) = match result {
                Ok((state, commit)) => (Ok(state), commit),
                Err(wait) => (Err(wait), None),
            };
            let Some(payload) =
                client
                    .session
                    .snow
                    .as_mut()
                    .unwrap()
                    .complete(driver.job, now(), state)
            else {
                continue;
            };
            if Reply(&client.wire).send(payload).is_err() {
                continue;
            }
            client.blocked = client.wire.drain_wait();
            if let (Some(winter), Some(record)) = (&mut worker.winter, commit) {
                if let Some(view) = winter.state.commit(*record).broadcast {
                    winter.send(&mut self.clients, view);
                }
            }
        }
    }
}
