//! A single background reader shares one local model across connections.
//! No disk access, coefficient synthesis or channel waits on the socket thread.
use super::{encode, Client, Point, Reading, Reply, Source};
use crate::{
    world::{Backend, Request, World},
    Server,
};
use earth_world::gravity::{
    cache::Derived,
    model::{field, Tables},
    raw::Raw,
};
use std::{
    io,
    path::{Path, PathBuf},
    sync::{mpsc, Arc, Weak},
    thread,
    time::{Duration, Instant},
};

const LIMIT: usize = 32;

enum Model {
    Unchecked,
    Missing,
    Broken,
    Tables(Box<Derived>),
    Coefficients(Box<Raw>),
}

impl Model {
    fn open(dir: &Path, nmax: usize) -> io::Result<Self> {
        let raw = dir.join("egm2008_rowmajor.npy");
        if !raw.try_exists()? || !dir.join("egm2008_rowmajor.json").try_exists()? {
            return Ok(Self::Missing);
        }
        let path = dir.join(format!("egm2008_model_v1_{nmax}_float32"));
        if let Ok(tables) = Derived::open(&path) {
            if tables.nmax() == nmax {
                return Ok(Self::Tables(Box::new(tables)));
            }
        }
        Raw::open(&raw, nmax).map(|raw| Self::Coefficients(Box::new(raw)))
    }

    fn sample(&mut self, p: Point) -> io::Result<Option<Reading>> {
        let (lat, lon, h) = p;
        let result = match self {
            Self::Tables(m) => field(m.as_mut(), lat, lon, h, true)?,
            Self::Coefficients(m) => field(m.as_mut(), lat, lon, h, true)?,
            _ => return Ok(Reading::normal(p)),
        };
        Ok(result.g.is_finite().then_some(Reading {
            position: p,
            source: Source::Egm2008,
            g: result.g,
        }))
    }
}

struct Query {
    id: u64,
    owner: Weak<()>,
    point: Point,
}

enum Task {
    Sample(Query),
    Probe,
}
enum Answer {
    Availability(bool),
    Sample(Query, Option<Reading>),
}

pub struct Pool {
    tx: Option<mpsc::SyncSender<Task>>,
    rx: mpsc::Receiver<Answer>,
    worker: Option<thread::JoinHandle<()>>,
    available: bool,
    next_probe: Option<Instant>,
    waiting: Vec<(Query, Reading)>,
}

fn work(
    dir: PathBuf,
    nmax: usize,
    rx: mpsc::Receiver<Task>,
    tx: mpsc::Sender<Answer>,
    notify: impl Fn(),
) {
    let mut model = Model::Unchecked;
    for task in rx {
        if let Task::Sample(q) = &task {
            if q.owner.strong_count() == 0 {
                continue;
            }
        }
        if matches!(model, Model::Unchecked)
            || (matches!(task, Task::Probe) && matches!(model, Model::Missing))
        {
            model = Model::open(&dir, nmax).unwrap_or_else(|e| {
                eprintln!("Cannot open EGM2008 cache ({e}), using WGS84 gravity.");
                Model::Broken
            });
            let available = matches!(model, Model::Tables(_) | Model::Coefficients(_));
            if tx.send(Answer::Availability(available)).is_err() {
                return;
            }
        }
        if let Task::Sample(q) = task {
            let result = model.sample(q.point).unwrap_or_else(|e| {
                eprintln!("Cannot read EGM2008 field ({e}), using WGS84 gravity.");
                model = Model::Broken;
                let _ = tx.send(Answer::Availability(false));
                Reading::normal(q.point)
            });
            if tx.send(Answer::Sample(q, result)).is_err() {
                return;
            }
        }
        notify();
    }
}

impl Pool {
    pub fn pose(&mut self, r: &mut Request<'_>) {
        if r.client.gravity_job.is_some() {
            return;
        }
        if self.next_probe.is_some_and(|t| Instant::now() >= t)
            && self.tx.as_ref().unwrap().try_send(Task::Probe).is_ok()
        {
            self.next_probe = None;
        }
        let source = if self.available {
            Source::Egm2008
        } else {
            Source::Normal
        };
        let Some(point) = r.client.gravity_due(&r.resources.anchors, r.msg, source) else {
            return;
        };
        if !self.available {
            r.client.normal_gravity(point, r.reply);
            return;
        }
        let owner = Arc::new(());
        let task = Task::Sample(Query {
            id: r.id,
            owner: Arc::downgrade(&owner),
            point,
        });
        if self.tx.as_ref().unwrap().try_send(task).is_ok() {
            r.client.gravity_job = Some(owner);
        }
    }
}
impl Drop for Pool {
    fn drop(&mut self) {
        self.tx.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

impl<B: Backend> Server<World<B>> {
    pub fn gravity_worker(&self, dir: PathBuf, nmax: usize) -> io::Result<Pool> {
        let (tx, input) = mpsc::sync_channel(LIMIT);
        let (output, rx) = mpsc::channel();
        let notify = self.host.notifier();
        let worker = thread::Builder::new()
            .name("gravity".into())
            .spawn(move || work(dir, nmax, input, output, notify))?;
        Ok(Pool {
            tx: Some(tx),
            rx,
            worker: Some(worker),
            available: true,
            next_probe: None,
            waiting: Vec::new(),
        })
    }

    /// Each connection owns at most one request until delivery. Dropping
    /// the owner on unload or disconnect invalidates queued and ready work.
    pub fn finish_gravity(&mut self, select: impl FnOnce(&mut B) -> Option<&mut Pool>) {
        let Some(pool) = select(&mut self.service.backend) else {
            return;
        };
        while let Ok(answer) = pool.rx.try_recv() {
            match answer {
                Answer::Availability(available) => {
                    pool.available = available;
                    pool.next_probe = (!available).then(|| Instant::now() + Duration::from_secs(1));
                }
                Answer::Sample(q, Some(value)) => pool.waiting.push((q, value)),
                Answer::Sample(q, None) => {
                    if q.owner.strong_count() > 0 {
                        if let Some(client) = self.clients.get_mut(&q.id) {
                            client.session.gravity_job = None;
                        }
                    }
                }
            }
        }
        pool.waiting.retain(|(q, reading)| {
            if q.owner.strong_count() == 0 {
                return false;
            }
            let Some(c) = self.clients.get_mut(&q.id) else {
                return false;
            };
            if c.blocked {
                return true;
            }
            let client: &mut Client = &mut c.session;
            client.gravity_job = None;
            if !c.wire.is_closing()
                && !client.unloaded
                && Reply(&c.wire).send(&encode(*reading)).is_ok()
            {
                client.gravity = Some(*reading);
                c.blocked = c.wire.drain_wait();
            }
            false
        });
    }
}
