use super::files::Files;
use earth_transport::End;
use earth_world_host::{
    climate::class,
    streams::Changes,
    world::{first::Completion, first_pool::Pool, Backend, Client, Description, Request, World},
    Message, Reply, Server,
};
use serde_json::{json, value::to_raw_value, Value};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    io::Write,
    time::Instant,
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
        let jobs = self.pool.whole_blocks() + self.blocked.len();
        let held = r.resources.terrain.held_paths() + self.pool.raw_files();
        let next = r.kind == "prepare_terrain";
        self.pool.open() + self.blocked.len() < self.capacity
            && self.pool.accepts(r.id, next)
            && self.files.can_build(held, jobs)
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
                    if let Some(id) = r.client.active.filter(|&id| aid == id as f64) {
                        r.load_progress(!self.pool.refining(id), Instant::now());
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
    // If both blocks of a request are there, the game needs only the finished one.
    let done = b.blocked.make_contiguous();
    done.sort_by_key(|done| done.is_twin());
    for _ in 0..b.blocked.len() {
        let done = host.service_mut().backend.blocked.pop_front().unwrap();
        let id = done.connection();
        let koppen = done.coordinates().map(|(lat, lon)| class(lat, lon));
        match host.finish_raw_first(done, koppen) {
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
    // Now it is known which requests still wait, and which files are left.
    host.service_mut().backend.pool.advance();
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_transport::{frame, Options};
    use earth_world_host::{
        elevation::mirror::{Key, Refused, Roots, Supply},
        world::revision::Session,
    };
    use std::{
        fs,
        net::{Ipv4Addr, TcpStream},
        path::{Path, PathBuf},
        sync::Arc,
        thread::sleep,
        time::{Duration, Instant},
    };

    const LIMIT: Duration = Duration::from_secs(10);

    /// Every download hangs until its job ends.
    struct Hangs;

    impl Supply for Hangs {
        fn unlisted(&self, _: Key) -> bool {
            true
        }
        fn prepare(&self, _: &[Key], _: bool, end: &dyn Fn() -> bool) -> Result<(), Refused> {
            while !end() {
                sleep(Duration::from_millis(1));
            }
            Err(Refused::Cancelled)
        }
        fn blocked(&self, _: Key) {}
    }

    #[derive(Clone)]
    struct Empty(PathBuf, Arc<dyn Supply>);

    impl Roots for Empty {
        fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
            &self.0
        }
        fn raw_directory(&self, _: u32, _: i64, _: i64) -> Option<&Path> {
            Some(&self.0)
        }
        fn supply(&self) -> Option<&Arc<dyn Supply>> {
            Some(&self.1)
        }
    }

    /// One worker and room for one job.
    fn host(root: &Path) -> Host {
        let dir = root.join("temp/beamngEarth/s");
        fs::create_dir_all(&dir).unwrap();
        let marker = fs::File::create_new(dir.join(".earthd-session")).unwrap();
        let session = Arc::new(Session::new(&dir).unwrap());
        let folder = Empty(root.to_owned(), Arc::new(Hangs));
        let info = Description {
            session: "s".into(),
            version: "test".into(),
            app_version: "test".into(),
            privacy_region: "test".into(),
            release: String::new(),
            far_format: "cdae".into(),
            near_visual: "terrain".into(),
            attribution: String::new(),
            format: 3,
            cells: 32,
            block: 2048,
            square: 1.,
            clouds: false,
            sea: false,
            extra: Default::default(),
            available: Default::default(),
        };
        let service = Cached {
            wet: None,
            winter: None,
            gravity: None,
            profile: root.to_owned(),
            info,
            pool: Pool::new(session, folder, 4, 1, 1).unwrap(),
            files: Files::start(dir, marker, 2).unwrap(),
            capacity: 1,
            fine: 14,
            blocked: Default::default(),
            awaiting: Default::default(),
            ignored: Default::default(),
        };
        let world = World::new(service, Default::default());
        Host::bind(0, Options::default(), world).unwrap_or_else(|_| panic!("bind"))
    }

    fn wait(host: &mut Host, done: impl Fn(&mut Host) -> bool) {
        let start = Instant::now();
        while !done(host) {
            assert!(start.elapsed() < LIMIT);
            host.poll(Duration::from_millis(10));
        }
    }

    /// Send this. The type of the next answer.
    fn ask(host: &mut Host, player: &mut TcpStream, msg: Value) -> String {
        let body = serde_json::to_vec(&msg).unwrap();
        player.write_all(&frame::frame(&body)).unwrap();
        player.set_nonblocking(true).unwrap();
        wait(host, |_| player.peek(&mut [0]).is_ok());
        player.set_nonblocking(false).unwrap();
        let body = frame::read_frame(player).unwrap().unwrap();
        let answer: Value = serde_json::from_slice(&body).unwrap();
        answer["type"].as_str().unwrap().to_owned()
    }

    #[test]
    fn a_job_that_waits_keeps_its_files_and_a_result_its_room() {
        let root = std::env::temp_dir().join(format!("earth-room-{}", std::process::id()));
        let mut host = host(&root);
        let hello = json!({"type":"hello","protocol":4,"format":3,"streamLease":1,"terrainFiles":1,
            "leaseSession":"s","slotSession":"s","leaseId":null,"slotsHeld":[],"terrainHeld":[]});
        let mut players: Vec<_> = (0..4)
            .map(|_| TcpStream::connect((Ipv4Addr::LOCALHOST, host.port())).unwrap())
            .collect();
        for player in &mut players {
            assert_eq!(ask(&mut host, player, hello.clone()), "hello");
        }
        let place = json!({"type":"prepare_anchor","requestId":1,"lat":0.0,"lon":45.0});
        let mut go = |host: &mut Host, i: usize| ask(host, &mut players[i], place.clone());
        let pool = |host: &mut Host| {
            let pool = &host.service_mut().backend.pool;
            (pool.pending(), pool.busy())
        };
        // Both wait, so the only worker is free, but no files are left.
        let held = (0..super::super::files::PATH_LIMIT - 4).map(|i| i.to_string());
        let held: Vec<_> = held.collect();
        let terrain = &mut host.service_mut().resources.terrain;
        let ticket = terrain.hold("game".into(), held);
        for i in 0..2 {
            assert_eq!(go(&mut host, i), "anchor_progress");
            wait(&mut host, |host| pool(host) == (i + 1, 0));
        }
        assert_eq!(go(&mut host, 2), "anchor_error");
        let terrain = &mut host.service_mut().resources.terrain;
        terrain.release("game", vec![ticket]);
        // The result of a job that has ended fills the only place.
        let backend = &mut host.service_mut().backend;
        (1..=2).for_each(|id| backend.pool.cancel(id));
        let start = Instant::now();
        while backend.pool.pending() > 0 {
            assert!(start.elapsed() < LIMIT);
            backend.blocked.extend(backend.pool.try_recv());
        }
        assert_eq!(go(&mut host, 3), "anchor_error");
        finish(&mut host);
        assert_eq!(go(&mut host, 3), "anchor_progress");
        drop(host);
        fs::remove_dir_all(root).unwrap();
    }
}
