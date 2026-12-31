//! Bounded anchor and follow terrain jobs. The host owns the reservation until it processes
//! the completion, even if a disconnect cancels a queued build.
use super::{
    first::{free, Completion, First, Worker},
    revision::Session,
};
use crate::{
    elevation::mirror::{
        terrain::{Cache, Reuse},
        Roots,
    },
    jobs,
};
use std::{
    cell::{Cell, RefCell},
    collections::VecDeque,
    io,
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc, Mutex, OnceLock,
    },
    thread,
    time::{Instant, SystemTime, UNIX_EPOCH},
};

// A replacement can start before a cancelled build finishes. Still count
// both against the host's credits until it takes their completions.
const PER_CONNECTION: usize = 2;
type Flag = Arc<AtomicBool>;
type Wake = Arc<OnceLock<Box<dyn Fn() + Send + Sync>>>;
type Done = mpsc::SyncSender<(Flag, Box<Completion>)>;

struct Work {
    job: First,
    cancelled: Flag,
}

struct Pending {
    id: u64,
    cancelled: Flag,
    follow: bool,
}

/// Hears of each new block, on the host's thread: it must not wait for anything.
pub trait Watch: Send {
    /// `outline`: latitude and longitude of points on the edge of the block.
    fn begins(&mut self, connection: u64, outline: &[(f64, f64)]);
    /// The client leaves its place, or the server.
    fn leaves(&mut self, connection: u64);
}

pub struct Pool {
    submit: Option<mpsc::SyncSender<Work>>,
    results: mpsc::Receiver<(Flag, Box<Completion>)>,
    workers: Vec<thread::JoinHandle<()>>,
    capacity: usize,
    credits: usize,
    wake: Wake,
    reuse: Arc<OnceLock<Mutex<Reuse>>>,
    clock: (f64, Instant),
    pending: Vec<Pending>,
    watch: Option<Box<dyn Watch>>,
}

/// The queue as the only worker sees it, also in the middle of a job.
struct Queue {
    from: mpsc::Receiver<Work>,
    waiting: RefCell<VecDeque<Work>>,
    closed: Cell<bool>,
    done: Done,
    wake: Wake,
}

impl Queue {
    fn look(&self) {
        loop {
            match self.from.try_recv() {
                Ok(work) => self.waiting.borrow_mut().push_back(work),
                Err(e) => {
                    self.closed.set(e == mpsc::TryRecvError::Disconnected);
                    break;
                }
            }
        }
        // A long job must not keep the credits of those behind it that nobody wants.
        let left = |w: &mut Work| w.cancelled.load(Ordering::Relaxed);
        let mut waiting = self.waiting.borrow_mut();
        while let Some(i) = waiting.iter_mut().position(left) {
            let work = waiting.remove(i).expect("just found");
            self.hand_in(work.cancelled, work.job.cancel());
        }
    }

    fn hand_in(&self, flag: Flag, result: Completion) {
        // There is room for every admitted job, and the pool outlives this thread.
        let _ = self.done.send((flag, Box::new(result)));
        if let Some(notify) = self.wake.get() {
            notify();
        }
    }

    /// Does anybody want one of the queued jobs?
    fn wanted(&self) -> bool {
        self.look();
        !self.waiting.borrow().is_empty()
    }

    /// The pool shuts down.
    fn closed(&self) -> bool {
        self.look();
        self.closed.get()
    }

    fn next(&self) -> Option<Work> {
        let queued = self.waiting.borrow_mut().pop_front();
        queued.or_else(|| self.from.recv().ok())
    }
}

impl Pool {
    /// Pin the processed mirror for this release and filter configuration.
    /// budget_mib covers decoded tiles per active worker. The total capacity
    /// includes queued, running and completed jobs awaiting collection.
    pub fn new(
        session: Arc<Session>,
        root: impl Roots + Clone + Send + 'static,
        budget_mib: u16,
        workers: usize,
        capacity: usize,
    ) -> io::Result<Self> {
        if !(1..=64).contains(&workers) || !(1..=1024).contains(&capacity) || budget_mib == 0 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid first terrain pool configuration",
            ));
        }
        let (mut pool, queue, done) = Self::empty(capacity)?;
        let (epoch, start) = pool.clock;
        let queue = Arc::new(Mutex::new(queue));
        for i in 0..workers {
            let wake = pool.wake.clone();
            let reuse = pool.reuse.clone();
            let (queue, done) = (queue.clone(), done.clone());
            let (session, root) = (session.clone(), root.clone());
            let worker = thread::Builder::new()
                .name(format!("bnge-first-{i}"))
                .spawn(move || loop {
                    // Release the receiver lock before computing any terrain.
                    let next = queue.lock().unwrap_or_else(|e| e.into_inner()).recv();
                    let Ok(Work { job, cancelled }) = next else {
                        break;
                    };
                    let stop = || cancelled.load(Ordering::Relaxed);
                    let result = if stop() {
                        job.cancel()
                    } else {
                        let cache = Cache {
                            root: &root,
                            now: epoch + start.elapsed().as_secs_f64(),
                            budget_mib,
                        };
                        job.build_cached(&cache, &session, stop, reuse.get())
                    };
                    if done.send((cancelled, Box::new(result))).is_err() {
                        break;
                    }
                    if let Some(notify) = wake.get() {
                        notify();
                    }
                })?;
            pool.workers.push(worker);
        }
        Ok(pool)
    }

    /// One Python worker builds all blocks, finished. It can take long to give
    /// up a job, so each connection has one credit more. The receiver gets the
    /// result of the worker's first start. The mirror and its budget are for the
    /// ground under a car that is not on its block.
    pub fn with_worker(
        session: Arc<Session>,
        root: impl Roots + Send + 'static,
        budget_mib: u16,
        settings: jobs::Settings,
        capacity: usize,
    ) -> io::Result<(Self, mpsc::Receiver<Result<(), jobs::Fault>>)> {
        let shared = jobs::Shared::new(settings);
        Self::with_shared(session, root, budget_mib, shared, capacity)
    }

    /// The same for a worker whose jobs may ask for files (jobs::Supply).
    pub fn with_shared(
        session: Arc<Session>,
        root: impl Roots + Send + 'static,
        budget_mib: u16,
        shared: Arc<jobs::Shared>,
        capacity: usize,
    ) -> io::Result<(Self, mpsc::Receiver<Result<(), jobs::Fault>>)> {
        let (mut pool, from, done) = Self::empty(capacity)?;
        let (epoch, start) = pool.clock;
        pool.credits = 3;
        let wake = pool.wake.clone();
        let (tell, started) = mpsc::sync_channel(1);
        let run = move || {
            let mut worker = Worker::new(shared);
            let queue = Queue {
                from,
                waiting: RefCell::default(),
                closed: Cell::new(false),
                done,
                wake,
            };
            let idle = jobs::Control {
                cancelled: &|| false,
                waiting: &|| false,
                stop: &|| queue.closed(),
            };
            let _ = tell.send(worker.owner.ready(&idle));
            while let Some(Work { job, cancelled }) = queue.next() {
                let stop = || cancelled.load(Ordering::Relaxed);
                let result = if stop() {
                    job.cancel()
                } else {
                    let cache = Cache {
                        root: &root,
                        now: epoch + start.elapsed().as_secs_f64(),
                        budget_mib,
                    };
                    let control = jobs::Control {
                        cancelled: &stop,
                        waiting: &|| queue.wanted(),
                        ..idle
                    };
                    job.build_finished(&mut worker, &cache, &session, &control)
                };
                queue.hand_in(cancelled, result);
                worker.owner.tidy(&idle);
            }
        };
        let name = thread::Builder::new().name("bnge-first-worker".into());
        pool.workers.push(name.spawn(run)?);
        Ok((pool, started))
    }

    fn empty(capacity: usize) -> io::Result<(Self, mpsc::Receiver<Work>, Done)> {
        // Tile modification times use Unix seconds. Advance that epoch
        // monotonically even if the wall clock changes during the session.
        let epoch = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(io::Error::other)?
            .as_secs_f64();
        let (submit, queue) = mpsc::sync_channel::<Work>(capacity);
        // Every admitted job reserves a result slot. Joining at shutdown
        // cannot require the host to drain replies concurrently.
        let (done, results) = mpsc::sync_channel(capacity);
        let pool = Self {
            submit: Some(submit),
            results,
            workers: vec![],
            capacity,
            credits: PER_CONNECTION,
            wake: Wake::default(),
            reuse: Arc::default(),
            clock: (epoch, Instant::now()),
            pending: Vec::with_capacity(capacity),
            watch: None,
        };
        Ok((pool, queue, done))
    }

    pub fn watch(&mut self, watch: Box<dyn Watch>) {
        self.watch = Some(watch);
    }

    /// Enable only when the host has budgeted WINDOW_MIB for the entire pool.
    pub fn enable_window(&self) {
        self.reuse.get_or_init(Mutex::default);
    }

    /// Avoid blocking the socket loop while a worker updates the window.
    pub fn expire_window(&self) {
        if let Some(mut window) = self.reuse.get().and_then(free) {
            window.expire(self.clock.0 + self.clock.1.elapsed().as_secs_f64());
        }
    }

    /// Attach once, before dispatch. Completion signals coalesce on the
    /// transport's condition variable. The worker retains only a weak
    /// reference to the server, so shutdown cannot create a reference cycle.
    pub fn attach<T: crate::Service>(&self, host: &crate::Server<T>) -> io::Result<()> {
        self.wake
            .set(Box::new(host.host.notifier()))
            .map_err(|_| io::Error::other("first terrain pool already attached"))
    }

    pub fn pending(&self) -> usize {
        self.pending.len()
    }

    /// Check before reserving an anchor or sending progress to the client.
    pub fn can_submit(&self, id: u64) -> bool {
        self.submit.is_some()
            && self.pending() < self.capacity
            && self.of(id).count() < self.credits
    }

    fn of(&self, id: u64) -> impl Iterator<Item = &Pending> {
        self.pending.iter().filter(move |p| p.id == id)
    }

    /// Submit in request order. A newer anchor preparation supersedes older ones
    /// from this client, a teleport also its follow blocks. Finish a rejected
    /// reservation on the host.
    pub fn try_submit(&mut self, job: First) -> Result<(), Box<Completion>> {
        let id = job.connection();
        if !self.can_submit(id) {
            return Err(Box::new(job.cancel()));
        }
        let cancelled = Arc::new(AtomicBool::new(false));
        let (follow, teleport) = (job.is_follow(), job.is_teleport());
        let outline = self.watch.as_ref().map(|_| job.outline());
        let work = Work {
            job,
            cancelled: cancelled.clone(),
        };
        if let Err(e) = self.submit.as_ref().unwrap().try_send(work) {
            let work = match e {
                mpsc::TrySendError::Full(work) | mpsc::TrySendError::Disconnected(work) => work,
            };
            return Err(Box::new(work.job.cancel()));
        }
        if follow {
            // A follow request must not cancel a pending teleport or another
            // block still being loaded for the current drive.
            self.push(id, cancelled);
        } else {
            if teleport {
                self.cancel(id);
            }
            self.admit(id, cancelled);
        }
        self.pending.last_mut().expect("just added").follow = follow;
        if let (Some(watch), Some(outline)) = (&mut self.watch, outline) {
            watch.begins(id, &outline);
        }
        Ok(())
    }

    fn admit(&mut self, id: u64, flag: Flag) {
        self.supersede(id);
        self.push(id, flag);
    }

    fn push(&mut self, id: u64, cancelled: Flag) {
        self.pending.push(Pending {
            id,
            cancelled,
            follow: false,
        });
    }

    /// Cancel older anchor preparations only. Until the game commits a rebase or
    /// a map view, it drives in the current frame and still needs its next block.
    pub fn supersede(&mut self, id: u64) {
        for own in self.of(id).filter(|p| !p.follow) {
            own.cancelled.store(true, Ordering::Relaxed);
        }
    }

    /// Signal all queued and running work of a client that leaves its place.
    /// A finished revision may still need retirement, so pass every result to
    /// finish_raw_first after disconnect.
    pub fn cancel(&mut self, id: u64) {
        for own in self.of(id) {
            own.cancelled.store(true, Ordering::Relaxed);
        }
        if let Some(watch) = &mut self.watch {
            watch.leaves(id);
        }
    }

    pub fn try_recv(&mut self) -> Option<Box<Completion>> {
        let (flag, done) = self.results.try_recv().ok()?;
        self.release(&flag);
        Some(done)
    }

    fn release(&mut self, flag: &Flag) {
        let index = self
            .pending
            .iter()
            .position(|own| Arc::ptr_eq(&own.cancelled, flag))
            .expect("one credit per terrain result");
        self.pending.swap_remove(index);
    }

    /// Stop admitting work and join all workers. Drain remaining completions
    /// before dropping the pool so the host can release outstanding files.
    pub fn shutdown(&mut self) {
        for own in &self.pending {
            own.cancelled.store(true, Ordering::Relaxed);
        }
        self.submit.take();
        for worker in self.workers.drain(..) {
            let _ = worker.join();
        }
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        self.shutdown();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn session() -> Arc<Session> {
        let dir = std::env::temp_dir().join("temp/beamngEarth/test");
        Arc::new(Session::new(&dir).unwrap())
    }

    #[test]
    fn refuses_invalid_configuration_before_starting_workers() {
        for (budget, workers, capacity) in
            [(0, 1, 1), (4, 0, 1), (4, 65, 1), (4, 1, 0), (4, 1, 1025)]
        {
            let pool = Pool::new(session(), PathBuf::new(), budget, workers, capacity);
            assert!(matches!(pool, Err(e) if e.kind() == io::ErrorKind::InvalidInput));
        }
    }

    #[test]
    fn supersession_and_disconnect_keep_credits_until_receipt() {
        let mut pool = Pool::new(session(), PathBuf::new(), 4, 2, 3).unwrap();
        let old = Flag::default();
        let next = Flag::default();
        let other = Flag::default();
        pool.admit(42, old.clone());
        assert!(pool.can_submit(42));
        pool.admit(42, next.clone());
        assert!(old.load(Ordering::Relaxed));
        assert!(!next.load(Ordering::Relaxed));
        assert!(!pool.can_submit(42));
        assert!(pool.can_submit(43));
        pool.admit(43, other.clone());
        assert!(!pool.can_submit(44));
        pool.cancel(42);
        assert!(next.load(Ordering::Relaxed));
        assert!(!other.load(Ordering::Relaxed));
        assert_eq!(pool.pending(), 3);
        // Even if the replacement returns first, the old request retains
        // its own slot and cannot cancel the other connection.
        pool.release(&next);
        assert!(pool.can_submit(42));
        pool.release(&old);
        assert_eq!(pool.pending(), 1);
        pool.shutdown();
        assert!(other.load(Ordering::Relaxed));
        assert!(!pool.can_submit(44));
        pool.release(&other);
        assert_eq!(pool.pending(), 0);
    }

    #[test]
    fn a_watch_hears_who_leaves() {
        struct Spy(Arc<Mutex<Vec<u64>>>);
        impl Watch for Spy {
            fn begins(&mut self, _: u64, _: &[(f64, f64)]) {}
            fn leaves(&mut self, connection: u64) {
                self.0.lock().unwrap().push(connection);
            }
        }
        let mut pool = Pool::new(session(), PathBuf::new(), 4, 1, 2).unwrap();
        let left = Arc::new(Mutex::new(Vec::new()));
        pool.watch(Box::new(Spy(left.clone())));
        pool.supersede(42);
        pool.cancel(43);
        assert_eq!(*left.lock().unwrap(), [43]);
    }

    #[test]
    fn a_new_frame_keeps_the_follow_block_until_the_player_leaves() {
        let mut pool = Pool::new(session(), PathBuf::new(), 4, 1, 4).unwrap();
        let [block, old, rebase, other] = [(); 4].map(|()| Flag::default());
        for (id, flag) in [(42, &block), (43, &other)] {
            pool.push(id, flag.clone());
            pool.pending.last_mut().unwrap().follow = true;
        }
        pool.admit(42, old.clone());
        pool.admit(42, rebase.clone());
        let set = |flags: [&Flag; 4]| flags.map(|f| f.load(Ordering::Relaxed));
        assert_eq!(
            set([&block, &old, &rebase, &other]),
            [false, true, false, false]
        );
        pool.supersede(42);
        assert_eq!(
            set([&block, &old, &rebase, &other]),
            [false, true, true, false]
        );
        pool.cancel(42);
        assert_eq!(
            set([&block, &old, &rebase, &other]),
            [true, true, true, false]
        );
        pool.shutdown();
        assert!(other.load(Ordering::Relaxed));
    }

    #[test]
    fn a_panic_does_not_take_the_window_from_the_session() {
        let window = Mutex::<Reuse>::default();
        let held = window.lock().unwrap();
        assert!(free(&window).is_none());
        drop(held);
        thread::scope(|s| {
            let bug = s.spawn(|| {
                let _held = window.lock().unwrap();
                panic!("on purpose");
            });
            assert!(bug.join().is_err());
        });
        assert!(window.is_poisoned());
        assert!(free(&window).is_some());
    }

    #[test]
    fn shutdown_joins_idle_workers_and_is_repeatable() {
        let session = session();
        let mut pool = Pool::new(session.clone(), PathBuf::new(), 4, 2, 2).unwrap();
        assert!(pool.try_recv().is_none());
        pool.shutdown();
        pool.shutdown();
        assert!(pool.workers.is_empty());
        assert_eq!(Arc::strong_count(&session), 1);
        assert!(pool.try_recv().is_none());
    }
}
