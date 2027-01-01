//! The native builder beside the Python worker. The worker builds the finished block of each
//! request, and this one a raw one if that is late. What the host does with two results of one
//! request is decided in `pair`. The pool of the worker has this as a field, and its methods
//! serve both.
use super::{
    first::{Completion, First},
    first_pool::Pool,
    pair::{Line, Pair, Purpose, Rules, Start},
    revision::Session,
};
use crate::{
    elevation::mirror::Roots,
    jobs::{Fault, Shared},
};
use std::{
    collections::{BTreeMap, VecDeque},
    io,
    sync::{mpsc::Receiver, Arc},
    time::Instant,
};

/// Requests of one player without an answer. With these a next block is refused, as when the worker is alone.
/// The mod asks for one at a time.
const PER_PLAYER: usize = 3;
/// The heightmap and the .ter of a raw block.
const RAW_FILES: usize = 2;

pub(super) struct Beside {
    pool: Pool,
    capacity: usize,
    rules: Rules,
    /// Raw jobs whose time has not come, or that found no room.
    later: Vec<First>,
    /// For each player, the finished blocks on their way to the worker.
    lines: BTreeMap<u64, Line<First>>,
    /// The first blocks of the anchors, while one can still be replaced.
    anchors: BTreeMap<u64, Pair>,
    /// Jobs that ended before they had a pool. They hold no files.
    ended: VecDeque<Box<Completion>>,
}

impl Beside {
    /// Requests without an answer. Each has one raw job.
    fn open(&self) -> usize {
        self.later.len() + self.pool.pending()
    }

    fn end(&mut self, jobs: impl IntoIterator<Item = First>) {
        let jobs = jobs.into_iter().map(|job| Box::new(job.cancel()));
        self.ended.extend(jobs);
    }

    /// End the jobs of a player that have no pool yet. `all`: the player leaves. Else another
    /// anchor is prepared, and until the game commits it, it drives on in the current frame.
    fn leave(&mut self, id: u64, all: bool) {
        let old = |job: &First| all || !(job.is_follow() || job.pair().answered());
        let waiting = if all {
            // (another connection never gets this number)
            self.lines.remove(&id).and_then(|mut line| line.clear())
        } else {
            self.lines.get_mut(&id).and_then(|line| line.supersede(old))
        };
        let later = self
            .later
            .extract_if(.., |job| job.connection() == id && old(job));
        let jobs: Vec<_> = later.chain(waiting).collect();
        self.end(jobs);
    }
}

impl Beside {
    pub fn pool(&self) -> &Pool {
        &self.pool
    }

    /// A job that is not refused here can end before it starts. Then its result comes from
    /// `try_recv`, too.
    pub fn try_submit(&mut self, main: &mut Pool, job: First) -> Result<(), Box<Completion>> {
        let id = job.connection();
        if !job.is_follow() {
            // The pools do this, too, but only when they get the new job.
            let leaves = job.is_teleport();
            self.leave(id, leaves);
            for pool in [&mut *main, &mut self.pool] {
                if leaves {
                    pool.cancel(id);
                } else {
                    pool.end_older(id);
                }
            }
        }
        let (job, twin) = job.split(self.rules, Instant::now());
        let Some(twin) = twin else {
            return main.try_submit(job);
        };
        if !job.is_follow() {
            self.anchors
                .retain(|_, pair| !pair.over() || pair.refining());
            self.anchors.insert(job.anchor(), job.pair().clone());
        }
        self.later.push(twin);
        let line = self.lines.entry(id).or_default();
        let given_up = line.add(job.anchor(), job.pair().clone(), job);
        self.end(given_up);
        self.advance(main);
        Ok(())
    }

    pub fn advance(&mut self, main: &mut Pool) {
        for (&id, line) in &mut self.lines {
            if let Some(job) = line.take(main.can_submit(id)) {
                self.ended.extend(main.try_submit(job).err());
            }
        }
        let now = Instant::now();
        for job in std::mem::take(&mut self.later) {
            match job.pair().start(now) {
                Start::No => self.end([job]),
                Start::Now if self.pool.can_submit(job.connection()) => {
                    self.ended.extend(self.pool.try_submit(job).err());
                }
                _ => self.later.push(job),
            }
        }
    }

    pub fn supersede(&mut self, main: &mut Pool, id: u64) {
        self.leave(id, false);
        self.pool.end_older(id);
        main.end_older(id);
    }

    pub fn cancel(&mut self, id: u64) {
        self.pool.cancel(id);
        self.leave(id, true);
    }

    pub fn try_recv(&mut self) -> Option<Box<Completion>> {
        self.ended.pop_front().or_else(|| self.pool.try_recv())
    }

    pub fn shutdown(&mut self) {
        self.pool.shutdown();
    }
}

impl Pool {
    /// The Python worker, whose jobs may ask for files, and one native thread beside it if the rules want raw blocks.
    pub fn with_both(
        session: Arc<Session>,
        root: impl Roots + Clone + Send + 'static,
        budget_mib: u16,
        shared: Arc<Shared>,
        capacity: usize,
        rules: Rules,
    ) -> io::Result<(Self, Receiver<Result<(), Fault>>)> {
        let mut beside = None;
        if rules.doubles(Purpose::First) {
            let (session, root) = (session.clone(), root.clone());
            beside = Some(Box::new(Beside {
                pool: Self::new(session, root, budget_mib, 1, capacity)?,
                capacity,
                rules,
                later: vec![],
                lines: BTreeMap::new(),
                anchors: BTreeMap::new(),
                ended: VecDeque::new(),
            }));
        }
        let (mut pool, started) = Self::with_shared(session, root, budget_mib, shared, capacity)?;
        pool.beside = beside;
        Ok((pool, started))
    }

    /// Jobs of both builders that need room for all files of a block.
    pub fn whole_blocks(&self) -> usize {
        let waiting = |b: &Beside| b.lines.values().filter(|line| line.is_waiting()).count();
        self.pending() + self.beside.as_deref().map_or(0, waiting)
    }

    /// The files of raw blocks that are to come. Those of the next request are not in it: if no
    /// raw block is built, there is room for as many finished ones as without the raw builder.
    pub fn raw_files(&self) -> usize {
        let open = self.beside.as_deref().map_or(0, Beside::open);
        RAW_FILES * open
    }

    /// Of all players, what fills the capacity. The worker may stand still, but a request needs
    /// only the raw builder for its answer.
    pub fn open(&self) -> usize {
        self.beside.as_deref().map_or(self.busy(), Beside::open)
    }

    /// Check before reserving an anchor. `next`: a next block, not that of a new anchor. The
    /// latter ends older ones, so it needs no limit of its own.
    pub fn accepts(&self, id: u64, next: bool) -> bool {
        match &self.beside {
            Some(b) if !next || b.rules.doubles(Purpose::Next) => {
                let own = b.later.iter().filter(|job| job.connection() == id);
                b.open() < b.capacity && (!next || own.count() + b.pool.held(id) < PER_PLAYER)
            }
            _ => self.can_submit(id),
        }
    }

    /// Does the first block of this anchor wait for its finished ground?
    pub fn refining(&self, anchor: u64) -> bool {
        let beside = self.beside.as_deref();
        beside
            .and_then(|b| b.anchors.get(&anchor))
            .is_some_and(Pair::refining)
    }

    /// Start what can start now. Call often: this decides when a raw block is due.
    pub fn advance(&mut self) {
        if let Some(mut beside) = self.beside.take() {
            beside.advance(self);
            self.beside = Some(beside);
        }
    }
}
