//! Opt-in path for a ticketed first join or declared teleport using only processed elevation.
//! The backend decides whether any requested layers require another worker.
use super::{
    preparations::Sequence,
    prepare::{self, Plan},
    provisional::{self, Terrain},
    revision::Session,
    Backend, Description, Request, World,
};
use crate::{elevation::mirror::terrain::Cache, Reply, SendError, Server};
use earth_world::terrain::{anchor::Anchor, resident};
use serde_json::value::RawValue;
use std::{io, sync::Arc};

#[must_use = "run or cancel the reservation and return its completion to the host"]
pub struct First {
    connection: u64,
    seq: Sequence,
    aid: u64,
    anchor: Arc<Anchor>,
    plan: Plan,
    square: f64,
    size: usize,
}

#[derive(Debug)]
pub enum Error {
    Elevation(resident::Error),
    Files(io::Error),
    Reply(provisional::Error),
    Cancelled,
}

#[must_use = "finish on the original server to release the reservation and files"]
pub struct Completion {
    job: First,
    result: Result<Terrain, Error>,
    files: Vec<String>,
}

impl Request<'_> {
    /// Call only when the backend accepts an unpainted, ungraded first
    /// revision. None leaves the request to the normal validation and
    /// provider path, including legacy clients and nearby graded rebases.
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
        let old = self
            .client
            .active
            .and_then(|id| self.resources.anchors.get(id));
        let frame = old.as_ref().map(|a| (a.frame(), self.client.view.focus));
        let Ok(plan) = prepare::parse(self.msg, side / 8., frame) else {
            return Ok(None);
        };
        // An implicit distance-based jump needs live pose tracking.
        // An explicit teleport or return from the map supplies a destination.
        if old.is_some() && !plan.declared && !plan.carback {
            return Ok(None);
        }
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
        Ok(Some(First {
            connection: self.id,
            seq,
            aid,
            anchor,
            plan,
            square: world.square,
            size: world.block as usize,
        }))
    }
}

impl First {
    pub fn connection(&self) -> u64 {
        self.connection
    }
    pub fn cancel(self) -> Completion {
        Completion {
            job: self,
            result: Err(Error::Cancelled),
            files: vec![],
        }
    }
    /// Execute on a bounded worker. The output contains just metadata,
    /// never decoded tiles or a copy of the sample grid.
    pub fn build(
        self,
        cache: &Cache<'_>,
        session: &Session,
        cancel: impl Fn() -> bool + Sync,
    ) -> Completion {
        let mut files = vec![];
        let result = (|| {
            let block = cache
                .raw_block(
                    &self.anchor,
                    self.plan.center,
                    self.square,
                    self.size,
                    &cancel,
                )
                .map_err(Error::Elevation)?;
            let rev = session
                .publish_raw(self.aid, self.plan.center, &block, cancel)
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
            Terrain::from_block(&self.plan, &block, self.square, rev.heightmap, rev.ter)
                .map_err(Error::Reply)
        })();
        Completion {
            job: self,
            result,
            files,
        }
    }
}

impl Completion {
    pub fn connection(&self) -> u64 {
        self.job.connection()
    }
    pub fn error(&self) -> Option<&Error> {
        self.result.as_ref().err()
    }
}

#[derive(Debug, PartialEq)]
pub struct Published {
    pub aid: u64,
    pub center: (f64, f64),
}

impl<B: Backend> Server<World<B>> {
    /// Return a blocked completion unchanged for retry on the next drain.
    /// Ok(None) means the job was retired without a ready reply. On success
    /// queue refinement for the returned anchor and retain its first centre.
    pub fn finish_raw_first(
        &mut self,
        done: Box<Completion>,
        koppen: Option<u8>,
    ) -> Result<Option<Published>, Box<Completion>> {
        let id = done.job.connection;
        let client = self.clients.get_mut(&id);
        let valid = client.filter(|c| {
            !c.wire.is_closing()
                && !c.session.unloaded
                && c.session.preparations.is_latest(done.job.seq)
        });
        if valid.as_ref().is_some_and(|c| c.blocked) {
            return Err(done);
        }
        let Completion { job, result, files } = *done;
        let resources = &mut self.service.resources;
        let Some(c) = valid else {
            if let Some(c) = self.clients.get_mut(&id) {
                c.session.preparations.end(job.seq, false);
            }
            resources.anchors.abandon(job.aid);
            self.service.backend.released(vec![], files);
            return Ok(None);
        };
        let token = c.session.lease().expect("ticketed connection");
        let mut ready = false;
        let mut dispose = files;
        if let Ok(terrain) = result {
            let ticket = resources.terrain.hold(token.to_owned(), dispose.clone());
            dispose = resources.terrain.retire(dispose);
            if let Ok(payload) = terrain.reply(&job.plan, job.aid, Some(ticket), koppen) {
                // Publication and delivery happen on this one event loop.
                if payload.get().len() <= earth_transport::frame::MAX_FRAME
                    && resources.anchors.publish(job.aid)
                {
                    ready = Reply(&c.wire).send(&payload).is_ok();
                }
            }
            if !ready {
                dispose.extend(resources.terrain.release(token, vec![ticket]));
            }
        }
        c.session.preparations.end(job.seq, ready);
        if !ready {
            // Publication may have succeeded before a send failed. No
            // client can own this ID. Retire that live frame on the next sweep.
            if !resources.anchors.abandon(job.aid) {
                resources.anchors.due(job.aid + 1);
            }
            let request = &job.plan.request_id;
            let failure = RawValue::from_string(format!(
                r#"{{"type":"anchor_error","requestId":{request},"stage":"preparing","error":"first terrain unavailable"}}"#
            ))
            .expect("validated request id");
            if Reply(&c.wire).send(&failure).is_err() {
                c.wire.abort();
            }
        }
        c.blocked = c.wire.drain_wait();
        if !dispose.is_empty() {
            self.service.backend.released(vec![], dispose);
        }
        Ok(ready.then_some(Published {
            aid: job.aid,
            center: job.plan.center,
        }))
    }
}
