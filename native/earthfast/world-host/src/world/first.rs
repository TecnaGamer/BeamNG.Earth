//! Opt-in anchor and follow jobs using only processed elevation.
//! The backend decides whether any requested layers require another worker.
use super::{
    materials::Surface,
    pair::{Pair, Purpose, Rules, Source, Step},
    preparations::Sequence,
    prepare::{self, Plan},
    progress::Waiting,
    provisional::{self, Terrain},
    revision::Session,
    Backend, Description, Request, World,
};
use crate::{
    elevation::mirror::{
        self,
        terrain::{Cache, Reuse},
        Key,
    },
    jobs, Reply, SendError, Server,
};
use earth_world::{
    geodesy::Frame,
    terrain::{anchor::Anchor, resident},
};
use serde_json::{value::RawValue, Value};
use std::{
    collections::{BTreeSet, HashMap},
    io,
    panic::{catch_unwind, AssertUnwindSafe},
    sync::{Arc, Mutex, MutexGuard, TryLockError},
    time::Instant,
};

/// The window, unless another worker has it. A build that ended in a panic has
/// taken its contents out, so it is empty then, and good again.
pub(super) fn free(window: &Mutex<Reuse>) -> Option<MutexGuard<'_, Reuse>> {
    match window.try_lock() {
        Ok(window) => Some(window),
        Err(TryLockError::Poisoned(e)) => Some(e.into_inner()),
        Err(TryLockError::WouldBlock) => None,
    }
}

#[derive(Clone)]
enum Target {
    Anchor(Sequence, Plan),
    Follow { request: Value, center: (f64, f64) },
}
impl Target {
    fn center(&self) -> (f64, f64) {
        match self {
            Self::Anchor(_, plan) => plan.center,
            Self::Follow { center, .. } => *center,
        }
    }
}

fn outline(frame: &Frame, (x, y): (f64, f64), half: f64) -> [(f64, f64); 8] {
    let ring = [
        (-1, -1),
        (0, -1),
        (1, -1),
        (1, 0),
        (1, 1),
        (0, 1),
        (-1, 1),
        (-1, 0),
    ];
    ring.map(|(e, n)| frame.coordinates(x + half * f64::from(e), y + half * f64::from(n)))
}

#[must_use = "run or cancel the reservation and return its completion to the host"]
pub struct First {
    pair: Pair,
    source: Source,
    connection: u64,
    target: Target,
    aid: u64,
    anchor: Arc<Anchor>,
    square: f64,
    size: usize,
}

#[derive(Debug)]
pub enum Error {
    Elevation(resident::Error),
    Files(io::Error),
    Reply(provisional::Error),
    Worker(jobs::Fault),
    Panicked,
    Cancelled,
}

/// The Python worker of one thread, and what it said about each anchor.
pub(super) struct Worker {
    pub owner: jobs::Owner,
    surveys: HashMap<u64, jobs::Survey>,
}

impl Worker {
    pub fn new(shared: Arc<jobs::Shared>) -> Self {
        Self {
            owner: jobs::Owner::new(shared),
            surveys: HashMap::new(),
        }
    }
}

#[must_use = "finish on the original server to release the reservation and files"]
pub struct Completion {
    pub(super) job: First,
    result: Result<Terrain, Error>,
    files: Vec<String>,
}

impl Request<'_> {
    /// Reuse the current frame. No new anchor ID or preparation pin.
    pub fn begin_follow(&self, world: &Description) -> Option<First> {
        if self.kind != "prepare_terrain" {
            return None;
        }
        let (aid, center) = self.follow_target(f64::from(world.block) * world.square / 8.)?;
        let anchor = self.resources.anchors.get(aid)?.clone();
        let request = self.msg.get("requestId").cloned().unwrap_or(Value::Null);
        Some(First {
            pair: Pair::only(Source::Raw),
            source: Source::Raw,
            connection: self.id,
            target: Target::Follow { request, center },
            aid,
            anchor,
            square: world.square,
            size: world.block as usize,
        })
    }

    fn active(&self) -> Option<&Arc<Anchor>> {
        self.client
            .active
            .and_then(|id| self.resources.anchors.get(id))
    }

    fn plan(&self, world: &Description) -> Option<Plan> {
        let grid = f64::from(world.block) * world.square / 8.;
        let frame = self.active().map(|a| (a.frame(), self.client.view.focus));
        prepare::parse(self.msg, grid, frame).ok()
    }

    /// The player leaves the current place. This needs no free worker.
    pub fn is_teleport(&self, world: &Description) -> bool {
        self.kind == "prepare_anchor" && self.plan(world).is_some_and(|plan| plan.teleport)
    }

    /// Call only when the backend accepts an unpainted, ungraded first
    /// revision. None leaves the request to the normal validation and
    /// provider path, including legacy clients and unsupported purposes.
    /// Route views with an active car through try_map_view first. Without
    /// a car, even opening the map needs the initial terrain block.
    pub fn begin_raw_first(
        &mut self,
        world: &Description,
        fine: u32,
    ) -> Result<Option<First>, SendError> {
        if self.kind != "prepare_anchor"
            || self.client.unloaded
            || !self.client.terrain_files
            || self.client.lease().is_none()
        {
            return Ok(None);
        }
        let side = f64::from(world.block) * world.square;
        let Some(plan) = self.plan(world) else {
            return Ok(None);
        };
        if self.active().is_some() && !(plan.declared || plan.carback || plan.rebase) {
            return Ok(None);
        }
        let started = Instant::now();
        self.progress(&plan.request_id)?;
        let state = &mut self.client.preparations;
        let seq = state.begin().ok_or(SendError::Disconnected)?;
        let Some((aid, anchor)) =
            self.resources
                .anchors
                .begin(Anchor::new(plan.lat, plan.lon, world.cells, fine, side))
        else {
            state.end(seq, false);
            return Err(SendError::Disconnected);
        };
        if !state.pin(seq, aid) {
            self.resources.anchors.abandon(aid);
            state.end(seq, false);
            return Err(SendError::Disconnected);
        }
        state.waiting = Some(Waiting::new(plan.request_id.clone(), started));
        Ok(Some(First {
            pair: Pair::only(Source::Raw),
            source: Source::Raw,
            connection: self.id,
            target: Target::Anchor(seq, plan),
            aid,
            anchor,
            square: world.square,
            size: world.block as usize,
        }))
    }
}

impl First {
    /// The job of the worker and, if the rules want one, that of the raw builder.
    /// Each must hand in its result. Without this, the job is the only one.
    pub fn split(mut self, rules: Rules, asked: Instant) -> (Self, Option<Self>) {
        let purpose = match &self.target {
            Target::Anchor(_, plan) => Purpose::of(plan),
            Target::Follow { .. } => Purpose::Next,
        };
        self.pair = rules.pair(purpose, asked);
        self.source = Source::Finished;
        let raw = self.pair.doubled().then(|| Self {
            source: Source::Raw,
            pair: self.pair.clone(),
            target: self.target.clone(),
            anchor: self.anchor.clone(),
            ..self
        });
        (self, raw)
    }
    pub fn pair(&self) -> &Pair {
        &self.pair
    }
    pub fn anchor(&self) -> u64 {
        self.aid
    }
    /// Is this the raw job of a block that has a finished one, too?
    pub fn is_twin(&self) -> bool {
        self.source == Source::Raw && self.pair.doubled()
    }
    /// Is this a twin whose finished block has answered? Ask also while it runs:
    /// it then only takes time from the worker.
    pub(super) fn needless(&self) -> impl Fn() -> bool + Sync + 'static {
        let pair = self.is_twin().then(|| self.pair.clone());
        move || pair.as_ref().is_some_and(Pair::over)
    }
    pub fn is_follow(&self) -> bool {
        matches!(self.target, Target::Follow { .. })
    }
    /// The player leaves the current place.
    pub fn is_teleport(&self) -> bool {
        matches!(&self.target, Target::Anchor(_, plan) if plan.teleport)
    }
    pub fn connection(&self) -> u64 {
        self.connection
    }
    /// Latitude and longitude of the block's corners and of the middle of each
    /// side: near a pole a side is no straight line on the map.
    pub fn outline(&self) -> [(f64, f64); 8] {
        let half = self.size as f64 * self.square / 2.;
        outline(self.anchor.frame(), self.target.center(), half)
    }
    pub fn cancel(self) -> Completion {
        self.fail(Error::Cancelled)
    }
    fn fail(self, error: Error) -> Completion {
        Completion {
            job: self,
            result: Err(error),
            files: vec![],
        }
    }

    /// Wait until these tiles are on disk. If one does not come, the job ends.
    pub(super) fn fetch(
        self,
        keys: &BTreeSet<Key>,
        cache: &Cache<'_>,
        cancel: impl Fn() -> bool,
    ) -> Result<Self, Box<Completion>> {
        let bring = || cache.bring(keys, &cancel).map_err(Error::Elevation);
        match catch_unwind(AssertUnwindSafe(bring)) {
            Ok(Ok(())) => Ok(self),
            Ok(Err(e)) => Err(Box::new(self.fail(e))),
            Err(_) => Err(Box::new(self.fail(Error::Panicked))),
        }
    }

    /// The Python server's ground_z_at: the ground anywhere in this frame,
    /// from the elevation of the block's zoom.
    fn ground_at(
        &self,
        cache: &Cache<'_>,
        (x, y): (f64, f64),
        cancel: &impl Fn() -> bool,
    ) -> Option<f64> {
        let frame = self.anchor.frame();
        let (lat, lon) = frame.coordinates(x, y);
        let zoom = self.anchor.zooms().levels[0];
        let budget = cache.budget_mib.into();
        let z = mirror::points(cache.root, zoom, &[lat], &[lon], budget, cache.now, cancel).ok()?;
        Some(frame.up(lat, lon, z[0]))
    }

    /// Execute on a bounded worker. The output contains just metadata,
    /// never decoded tiles or a copy of the sample grid.
    pub fn build(
        self,
        cache: &Cache<'_>,
        session: &Session,
        cancel: impl Fn() -> bool + Sync,
    ) -> Completion {
        self.build_cached(cache, session, cancel, None, None)
    }

    /// With `needs` the cache downloads nothing. If this is empty, it gets all
    /// tiles that the job will read. If one is not on disk, nothing is computed.
    pub(super) fn build_cached(
        self,
        cache: &Cache<'_>,
        session: &Session,
        cancel: impl Fn() -> bool + Sync,
        reuse: Option<&Mutex<Reuse>>,
        needs: Option<&mut BTreeSet<Key>>,
    ) -> Completion {
        let mut files = vec![];
        // A bug must cost only this job. The reservation and any files already
        // written still return to the host, and the worker takes the next job.
        let result = catch_unwind(AssertUnwindSafe(|| {
            if let Some(needs) = needs.filter(|needs| needs.is_empty()) {
                let car = match &self.target {
                    Target::Anchor(_, plan) => plan.place,
                    Target::Follow { .. } => None,
                };
                let center = self.target.center();
                *needs = cache
                    .needs(&self.anchor, center, self.square, self.size, car, &cancel)
                    .map_err(Error::Elevation)?;
                cache.bring(needs, &cancel).map_err(Error::Elevation)?;
            }
            // Never queue concurrent drivers behind a cache lock. A busy
            // window is just a miss. Release it before writing game files.
            let base = || -> Result<_, Error> {
                let (block, indices) = if let Some(paint) = &session.paint {
                    let (block, indices) = cache
                        .surface_block(
                            &self.anchor,
                            self.target.center(),
                            self.square,
                            self.size,
                            &cancel,
                            paint,
                        )
                        .map_err(Error::Elevation)?;
                    (block, Some(indices))
                } else {
                    let block = match reuse.and_then(free) {
                        Some(mut window) => cache.sliding_block(
                            &self.anchor,
                            self.target.center(),
                            self.square,
                            self.size,
                            &cancel,
                            &mut window,
                        ),
                        None => cache.raw_block(
                            &self.anchor,
                            self.target.center(),
                            self.square,
                            self.size,
                            &cancel,
                        ),
                    }
                    .map_err(Error::Elevation)?;
                    (block, None)
                };
                Ok((block, indices))
            };
            #[cfg(feature = "map-tiles")]
            let (block, indices) = if let Some(store) = &session.roads {
                cache
                    .road_block(
                        &self.anchor,
                        self.target.center(),
                        self.square,
                        self.size,
                        &cancel,
                        session.paint.as_ref(),
                        store,
                    )
                    .map_err(Error::Elevation)?
            } else {
                base()?
            };
            #[cfg(not(feature = "map-tiles"))]
            let (block, indices) = base()?;
            let surface = indices.as_deref().map(|indices| Surface {
                indices,
                holes: None,
                deep_snow: session.deep_snow,
            });
            let rev = session
                .publish_tracked(
                    self.aid,
                    self.target.center(),
                    &block,
                    surface,
                    &cancel,
                    &mut files,
                )
                .map_err(Error::Files)?;
            files = rev
                .paths
                .into_iter()
                .map(|p| {
                    p.into_os_string()
                        .into_string()
                        .expect("session validated UTF-8 path")
                })
                .collect();
            match &self.target {
                Target::Anchor(_, plan) => Terrain::from_block_or(
                    plan,
                    &block,
                    self.square,
                    rev.heightmap,
                    rev.ter,
                    |place| self.ground_at(cache, place, &cancel),
                ),
                Target::Follow { center, .. } => {
                    Terrain::follow(*center, &block, self.square, rev.heightmap, rev.ter)
                }
            }
            .map(|terrain| terrain.with_masks(rev.masks))
            .map_err(Error::Reply)
        }))
        .unwrap_or(Err(Error::Panicked));
        Completion {
            job: self,
            result,
            files,
        }
    }

    /// Have the Python worker build the finished block. The cache is only for
    /// the ground under a car that is not on this block.
    pub(super) fn build_finished(
        self,
        worker: &mut Worker,
        cache: &Cache<'_>,
        session: &Session,
        control: &jobs::Control<'_>,
    ) -> Completion {
        let mut paths = vec![];
        let result = catch_unwind(AssertUnwindSafe(|| {
            let place = self.anchor.place();
            let survey = match worker.surveys.get(&self.aid) {
                Some(&survey) => survey,
                None => {
                    let survey = worker.owner.survey(self.aid, place, self.size, control);
                    let survey = survey.map_err(Error::Worker)?;
                    worker.surveys.insert(self.aid, survey);
                    survey
                }
            };
            let plan = match &self.target {
                Target::Anchor(_, plan) => Some(plan),
                Target::Follow { .. } => None,
            };
            let block = jobs::Block {
                anchor: self.aid,
                place,
                survey,
                center: self.target.center(),
                size: self.size,
                provisional: false,
                ground_at: plan.and_then(|p| p.place).unwrap_or_default(),
            };
            let mut serial = || session.serial();
            let built = worker
                .owner
                .build(&block, control, &mut serial, &mut paths)
                .map_err(Error::Worker)?;
            paths.extend_from_slice(&built.paths);
            Terrain::finished(plan, block.center, self.size, &built, session, |place| {
                self.ground_at(cache, place, &|| (control.cancelled)())
            })
            .map_err(Error::Reply)
        }))
        .unwrap_or(Err(Error::Panicked));
        let name = |p: std::path::PathBuf| p.into_os_string().into_string();
        Completion {
            job: self,
            result,
            files: paths.into_iter().filter_map(|p| name(p).ok()).collect(),
        }
    }
}

impl Completion {
    pub fn connection(&self) -> u64 {
        self.job.connection()
    }
    /// Hand this in after the finished blocks: if one answers, this is dropped.
    pub fn is_twin(&self) -> bool {
        self.job.is_twin()
    }
    pub fn error(&self) -> Option<&Error> {
        self.result.as_ref().err()
    }

    /// Latitude and longitude of a new anchor, for its climate class.
    pub fn coordinates(&self) -> Option<(f64, f64)> {
        match &self.job.target {
            Target::Anchor(_, plan) => Some((plan.lat, plan.lon)),
            Target::Follow { .. } => None,
        }
    }

    /// The tile that ended this job before it wrote a file.
    pub(super) fn lacks(&self) -> Option<Key> {
        match self.result {
            Err(Error::Elevation(resident::Error::Missing { zoom, x, y })) => {
                self.files.is_empty().then_some((zoom, x, y))
            }
            _ => None,
        }
    }
}

#[derive(Debug, PartialEq)]
pub struct Published {
    pub aid: u64,
    pub center: (f64, f64),
}

impl<B: Backend> Server<World<B>> {
    /// Return a blocked completion unchanged for retry on the next drain.
    /// Ok(None) covers stale jobs, failures, refreshes and follow deliveries. A new
    /// anchor is returned only after a successful anchor reply. Then
    /// queue refinement for the returned anchor and retain its first centre.
    pub fn finish_raw_first(
        &mut self,
        done: Box<Completion>,
        koppen: Option<u8>,
    ) -> Result<Option<Published>, Box<Completion>> {
        let id = done.job.connection;
        let (pair, source) = (done.job.pair.clone(), done.job.source);
        // The game has the raw block. The finished one names no request.
        let refresh = pair.answered();
        let client = self.clients.get_mut(&id);
        let valid = client.filter(|c| {
            !c.wire.is_closing()
                && !c.session.unloaded
                && match &done.job.target {
                    _ if refresh => {
                        let aid = done.job.aid;
                        c.session.active == Some(aid)
                            || c.session.preparations.pins().any(|pin| pin == aid)
                    }
                    Target::Anchor(seq, _) => c.session.preparations.is_latest(*seq),
                    Target::Follow { .. } => c.session.active == Some(done.job.aid),
                }
        });
        let mut step = pair.step(source, done.result.is_ok(), valid.is_some());
        // Map data that does not come is no reason for a raw block: the player
        // hears of it, and the game asks again. That ends the raw job, too.
        let away = matches!(&done.result, Err(Error::Worker(e)) if e.kind == jobs::Kind::Supply);
        if away && step == Step::Wait && valid.is_some() {
            step = Step::Answer;
        }
        if matches!(step, Step::Drop | Step::Wait) {
            pair.done(source, step, false);
            if !done.files.is_empty() {
                self.service.backend.released(vec![], done.files);
            }
            return Ok(None);
        }
        if valid.as_ref().is_some_and(|c| c.blocked) {
            return Err(done);
        }
        let Completion { job, result, files } = *done;
        let resources = &mut self.service.resources;
        let Some(c) = valid else {
            pair.done(source, step, false);
            if let Target::Anchor(seq, _) = job.target {
                if let Some(c) = self.clients.get_mut(&id) {
                    c.session.preparations.end(seq, false);
                }
                resources.anchors.abandon(job.aid);
            }
            self.service.backend.released(vec![], files);
            return Ok(None);
        };
        let token = c.session.lease().expect("ticketed connection");
        let mut ready = false;
        let mut dispose = files;
        // The player can do something about a host that is away.
        let why = match &result {
            Err(Error::Worker(e)) if e.kind == jobs::Kind::Supply => Some(e.text.clone()),
            _ => None,
        };
        if let Ok(terrain) = result {
            let ticket = resources.terrain.hold(token.to_owned(), dispose.clone());
            dispose = resources.terrain.retire(dispose);
            let payload = match &job.target {
                _ if refresh => terrain.refresh(job.aid, ticket),
                Target::Anchor(_, plan) => terrain.reply(plan, job.aid, Some(ticket), koppen),
                Target::Follow { request, .. } => terrain.follow_reply(request, job.aid, ticket),
            };
            if let Ok(payload) = payload {
                // Publication and delivery happen on this one event loop.
                if payload.get().len() <= earth_transport::frame::MAX_FRAME
                    && (job.is_follow() || refresh || resources.anchors.publish(job.aid))
                {
                    ready = Reply(&c.wire).send(&payload).is_ok();
                }
            }
            if !ready {
                dispose.extend(resources.terrain.release(token, vec![ticket]));
            }
        }
        pair.done(source, step, ready);
        if refresh {
            // Only a frame that is too large or a failed encoding: the game keeps
            // the raw block, as after a failure of the worker.
            c.blocked = c.wire.drain_wait();
            if !dispose.is_empty() {
                self.service.backend.released(vec![], dispose);
            }
            return Ok(None);
        }
        let mut published = None;
        let failure = match job.target {
            Target::Follow { request, center } => {
                if ready {
                    c.session.blocks.offer(center);
                    None
                } else {
                    Some(super::follow::failure(
                        &request,
                        &Value::from(job.aid),
                        why.as_deref().unwrap_or("terrain unavailable"),
                    ))
                }
            }
            Target::Anchor(seq, plan) => {
                c.session.preparations.end(seq, ready);
                if ready {
                    published = Some(Published {
                        aid: job.aid,
                        center: plan.center,
                    });
                    None
                } else {
                    if !resources.anchors.abandon(job.aid) {
                        resources.anchors.due(job.aid + 1);
                    }
                    let request = &plan.request_id;
                    let why = Value::from(why.as_deref().unwrap_or("first terrain unavailable"));
                    Some(RawValue::from_string(format!(
                        r#"{{"type":"anchor_error","requestId":{request},"stage":"preparing","error":{why}}}"#
                    )).expect("validated request id"))
                }
            }
        };
        if let Some(failure) = failure {
            if Reply(&c.wire).send(&failure).is_err() {
                c.wire.abort();
            }
        }
        c.blocked = c.wire.drain_wait();
        if !dispose.is_empty() {
            self.service.backend.released(vec![], dispose);
        }
        Ok(published)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The numbers are those of the Python server (geodesy.EnuFrame).
    #[test]
    fn the_outline_is_around_the_block() {
        let frame = Frame::new(49.3771, 10.1786, 0.);
        let points = outline(&frame, (5000., -3000.), 1024.);
        let want = [
            (49.340905436, 10.23331224),
            (49.340897907, 10.247403107),
            (49.340888661, 10.261493965),
        ];
        for (got, want) in points.iter().zip(want) {
            assert!((got.0 - want.0).abs() < 2e-9, "{got:?}");
            assert!((got.1 - want.1).abs() < 2e-9, "{got:?}");
        }
        // The other sides: north of these by the size of the block.
        let north = |i: usize| (points[i].0 - 49.3409) * 111_200.;
        assert!((north(3) - 1024.).abs() < 5. && (north(7) - 1024.).abs() < 5.);
        assert!([4, 5, 6].iter().all(|&i| (north(i) - 2048.).abs() < 5.));
    }
}
