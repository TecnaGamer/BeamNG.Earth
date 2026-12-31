use super::files::Files;
use earth_transport::End;
use earth_world_host::{
    streams::Changes,
    world::{first::Completion, first_pool::Pool, Backend, Client, Description, Request, World},
    Message, Reply, Server,
};
use serde_json::{json, value::to_raw_value, Value};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    io::Write,
};

pub(super) struct Pending {
    aid: u64,
    // A map frame has no terrain. Keep the player's position across its commit.
    center: Option<(f64, f64)>,
}

pub(super) struct Cached {
    pub wet: Option<earth_world_host::weather::Roads>,
    pub winter: Option<earth_world_host::world::winter::Preset>,
    pub gravity: Option<earth_world_host::world::gravity::Pool>,
    pub profile: std::path::PathBuf,
    pub info: Description,
    pub pool: Pool,
    pub files: Files,
    pub capacity: usize,
    pub fine: u32,
    pub blocked: VecDeque<Box<Completion>>,
    pub awaiting: BTreeMap<u64, Pending>,
    pub ignored: BTreeSet<String>,
}

// Cached sessions have no random town picker, station index or directory
// client. Return the same terminal replies as earthd without those services.
// An absent location lets the game start immediately instead of waiting 15 s.
#[derive(serde::Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum EntryReply<'a> {
    RandomPlaceResult {
        id: Option<&'a Value>,
    },
    StationsResult {
        id: Option<&'a Value>,
        items: [(); 0],
        partial: bool,
        error: &'static str,
    },
    ServerList {
        error: &'static str,
    },
}

impl EntryReply<'_> {
    fn send(self, reply: Reply<'_>) {
        let _ = reply.send(&to_raw_value(&self).expect("entry reply"));
    }
}

// Only echo protocol integers, never a caller-supplied object or array.
fn entry_id(msg: &Message) -> Option<&Value> {
    msg.get("id").filter(|v| v.is_i64() || v.is_u64())
}

fn refuse(r: &Request<'_>, reason: &str) {
    let payload = to_raw_value(
        &json!({"type":"anchor_error","requestId":r.msg.get("requestId"),"error":reason}),
    )
    .expect("JSON values");
    let _ = r.reply.send(&payload);
}

// The names come from the client. Remember and print only so much of them.
const KIND_CHARS: usize = 40;
const IGNORED_KINDS: usize = 128;

impl Cached {
    /// The protocol has no general refusal and the mod stops waiting by itself.
    /// As the Python server does for unknown messages, log and do not reply.
    fn ignore(&mut self, kind: &str) {
        let kind: String = kind.chars().take(KIND_CHARS).collect();
        if self.ignored.len() < IGNORED_KINDS && !self.ignored.contains(&kind) {
            // (eprintln would end the server if nobody reads its log any more)
            let _ = writeln!(
                std::io::stderr(),
                "earthd: ignoring message type {kind:?} (not supported by this server, logged once)"
            );
            self.ignored.insert(kind);
        }
    }

    fn activate_pending(&mut self, r: &mut Request<'_>) {
        // Never adopt a globally published frame on another driver's socket.
        // The only candidate is the latest ready reply sent to this client.
        let Some(first) = self.awaiting.get(&r.id) else {
            return;
        };
        if r.msg.get("anchorId").and_then(Value::as_f64) != Some(first.aid as f64) {
            return;
        }
        if r.kind == "pose" && !Client::can_adopt_pose(r.msg) {
            return;
        }
        if r.kind == "commit_terrain"
            && (first.center.is_none() || r.commit_center(&self.info) != first.center)
        {
            return;
        }
        let half = f64::from(self.info.block) * self.info.square * 0.5;
        let first_block = first
            .center
            .map(|(x, y)| ((x, y), (x - half, y - half, x + half, y + half)));
        r.client.activate(
            &r.resources.anchors,
            first.aid,
            first_block,
            &mut Vec::<(u64, (), _)>::new(),
        );
        self.awaiting.remove(&r.id);
    }

    fn has_room(&self, r: &Request<'_>) -> bool {
        let jobs = self.pool.pending() + self.blocked.len();
        jobs < self.capacity
            && self.pool.can_submit(r.id)
            && self.files.can_build(r.resources.terrain.held_paths(), jobs)
    }
}

impl Backend for Cached {
    fn description(&self) -> &Description {
        &self.info
    }
    fn api_caps(&self) -> &[&str] {
        &[]
    }
    fn released(&mut self, _: Vec<usize>, paths: Vec<String>) {
        self.files.release(paths)
    }
    fn negotiated(&mut self, _: u64, c: &mut Client, msg: &Message, _: Changes, reply: Reply<'_>) {
        if let Some(path) = msg.get("userPath").and_then(Value::as_str) {
            super::profile::check(&self.profile, path, reply);
        }
        c.streams.turbines = false;
    }
    fn adopted(&mut self, _: &str) {}
    fn relinquished(&mut self, _: &str) {}
    fn reset_traffic(&mut self, _: u64) {}
    fn disconnected(&mut self, id: u64, _: Option<End>) {
        self.unloaded(id);
    }
    fn unloaded(&mut self, id: u64) {
        self.pool.cancel(id);
        self.awaiting.remove(&id);
    }
    fn request(&mut self, mut r: Request<'_>) {
        if r.client.unloaded {
            return;
        }
        match r.kind {
            "plants" => super::plants::respond(r.msg, r.reply),
            "prepare_terrain" => {
                if !self.has_room(&r) {
                    r.refuse_follow("terrain workers or file capacity busy");
                } else if let Some(job) = r.begin_follow(&self.info) {
                    if let Err(done) = self.pool.try_submit(job) {
                        self.blocked.push_back(done);
                    }
                } else {
                    r.refuse_follow("invalid request or inactive terrain anchor");
                }
            }
            "commit_terrain" => {
                self.activate_pending(&mut r);
                r.commit_follow(&self.info);
            }
            "pose" => {
                self.activate_pending(&mut r);
                let Some(aid) = r.msg.get("anchorId").and_then(Value::as_f64) else {
                    return;
                };
                if [r.client.active, r.client.previous]
                    .into_iter()
                    .flatten()
                    .any(|id| aid == id as f64)
                    && r.client.update_pose(&r.resources.anchors, r.msg)
                {
                    if let Some(pool) = &mut self.gravity {
                        pool.pose(&mut r);
                    }
                    if let Some(winter) = &mut self.winter {
                        winter.pose(&mut r);
                    } else if let Some(wet) = &self.wet {
                        wet.pose(&mut r);
                    }
                }
            }
            "prepare_anchor" => {
                // New requests supersede the previous uncommitted result,
                // including when the replacement is malformed or refused.
                self.awaiting.remove(&r.id);
                if r.client.terrain_files && r.client.lease().is_some() {
                    let mut view = None;
                    let result =
                        r.try_map_view(&self.info, self.fine, |aid, _, _| view = Some(aid));
                    if let Some(aid) = view {
                        // Publication can succeed even if delivery fails. The session
                        // thread retires it once its preparation pin is gone.
                        r.resources.anchors.due(aid + 1);
                        if matches!(result, Ok(true)) {
                            self.awaiting.insert(r.id, Pending { aid, center: None });
                        }
                    }
                    if !matches!(result, Ok(false)) {
                        self.pool.supersede(r.id);
                        return;
                    }
                }
                if self.has_room(&r) {
                    match r.begin_raw_first(&self.info, self.fine) {
                        Ok(Some(job)) => {
                            if let Err(done) = self.pool.try_submit(job) {
                                self.blocked.push_back(done);
                            }
                            return;
                        }
                        Err(_) => return,
                        Ok(None) => {}
                    }
                }
                // After a refusal the game stays where it is and asks again.
                if r.is_teleport(&self.info) {
                    self.pool.cancel(r.id);
                } else {
                    self.pool.supersede(r.id);
                }
                if let Some(seq) = r.client.preparations.begin() {
                    r.client.preparations.end(seq, false);
                }
                refuse(
                    &r,
                    "cached terrain requires a supported ticketed request, an available worker and free terrain file capacity",
                );
            }
            "random_place" => EntryReply::RandomPlaceResult {
                id: entry_id(r.msg),
            }
            .send(r.reply),
            "stations" => EntryReply::StationsResult {
                id: entry_id(r.msg),
                items: [],
                partial: false,
                error: "no stations",
            }
            .send(r.reply),
            "server_list" => EntryReply::ServerList {
                error: "the server list did not answer",
            }
            .send(r.reply),
            "commit_anchor" => self.activate_pending(&mut r),
            kind => self.ignore(kind),
        }
    }
}

pub(super) type Host = Server<World<Cached>>;
pub(super) fn finish(host: &mut Host) {
    host.finish_gravity(|backend| backend.gravity.as_mut());
    let b = &mut host.service_mut().backend;
    while let Some(done) = b.pool.try_recv() {
        b.blocked.push_back(done);
    }
    for _ in 0..b.blocked.len() {
        let done = host.service_mut().backend.blocked.pop_front().unwrap();
        let id = done.connection();
        match host.finish_raw_first(done, None) {
            Err(retry) => host.service_mut().backend.blocked.push_back(retry),
            Ok(Some(first)) => {
                // A delayed retirement must respect the preparation pin,
                // current driver, and reconnect grace of every client.
                let world = host.service_mut();
                world.resources.anchors.due(first.aid + 1);
                world.backend.awaiting.insert(
                    id,
                    Pending {
                        aid: first.aid,
                        center: Some(first.center),
                    },
                );
            }
            Ok(None) => {}
        }
    }
}
