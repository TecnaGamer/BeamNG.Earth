//! Release the terrain of a game that closed without saying so.
use super::backend::Host;
use earth_world_host::world::maintenance::GameCheck;
use std::{
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
    time::Instant,
};

/// The players a running process query was started for, and its answer.
#[derive(Default)]
pub(super) struct Gone(Option<(GameCheck, Receiver<bool>)>);

impl Gone {
    /// Call once per interval. Only a player who left without releasing the
    /// installed terrain and stayed away for the whole grace period starts a
    /// query. The files go at the next sweep, and only for exactly those
    /// players: one who came back meanwhile has a new connection and stays.
    pub(super) fn sweep(
        &mut self,
        host: &mut Host,
        now: Instant,
        closed: impl FnOnce() -> bool + Send + 'static,
    ) {
        let mut exited = None;
        if let Some((check, answer)) = self.0.take() {
            match answer.try_recv() {
                Ok(true) => exited = Some(check),
                Err(TryRecvError::Empty) => self.0 = Some((check, answer)),
                _ => {}
            }
        }
        let _ = host.begin_sweep(now, exited);
        let check = host.service().game_check(now);
        if self.0.is_none() && check.needed() {
            // Listing all processes can take a while. Keep it off this thread.
            let (tx, answer) = mpsc::channel();
            let query = move || {
                let _ = tx.send(closed());
            };
            if thread::Builder::new()
                .name("bnge-game-query".into())
                .spawn(query)
                .is_ok()
            {
                self.0 = Some((check, answer));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::{backend::Cached, files::Files};
    use super::*;
    use earth_transport::{frame, Options};
    use earth_world_host::world::{first_pool::Pool, revision::Session, World};
    use serde_json::{json, Value};
    use std::{
        fs,
        io::Write,
        net::{Ipv4Addr, TcpStream},
        path::{Path, PathBuf},
        sync::{
            atomic::{AtomicUsize, Ordering},
            Arc,
        },
        time::Duration,
    };

    const LIMIT: Duration = Duration::from_secs(10);

    fn host(root: &Path, dir: PathBuf) -> Host {
        let marker = fs::File::create_new(dir.join(".earthd-session")).unwrap();
        let session = Arc::new(Session::new(&dir).unwrap());
        let info = earth_world_host::world::Description {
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
            pool: Pool::new(session, root.to_owned(), 4, 1, 1).unwrap(),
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

    fn wait(host: &mut Host, done: impl Fn(&Host) -> bool) {
        let start = Instant::now();
        while !done(host) {
            assert!(start.elapsed() < LIMIT);
            host.poll(Duration::from_millis(10));
        }
    }

    /// Join, or resume with the token and the tickets still installed.
    fn join(host: &mut Host, token: &Value, held: Value) -> (TcpStream, Value) {
        let mut socket = TcpStream::connect((Ipv4Addr::LOCALHOST, host.port())).unwrap();
        let hello = json!({"type":"hello","protocol":4,"format":3,"streamLease":1,"terrainFiles":1,
            "leaseSession":"s","slotSession":"s","leaseId":token,"slotsHeld":[],"terrainHeld":held});
        socket
            .write_all(&frame::frame(&serde_json::to_vec(&hello).unwrap()))
            .unwrap();
        socket.set_nonblocking(true).unwrap();
        wait(host, |_| socket.peek(&mut [0]).is_ok());
        socket.set_nonblocking(false).unwrap();
        let body = frame::read_frame(&mut socket).unwrap().unwrap();
        let reply: Value = serde_json::from_slice(&body).unwrap();
        (socket, reply["leaseId"].clone())
    }

    #[test]
    fn terrain_of_a_crashed_game_goes_only_after_a_confirmed_exit() {
        let root = std::env::temp_dir().join(format!("earth-gone-{}", std::process::id()));
        let dir = root.join("temp/beamngEarth/s");
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("hm_1_0_0_0.ter");
        fs::write(&file, b"terrain").unwrap();
        let mut host = host(&root, dir);
        let (socket, token) = join(&mut host, &Value::Null, json!([]));
        let path = file.to_str().unwrap().to_owned();
        let terrain = &mut host.service_mut().resources.terrain;
        let ticket = terrain.hold(token.as_str().unwrap().to_owned(), vec![path.clone()]);
        assert!(terrain.retire(vec![path]).is_empty());

        let mut gone = Gone::default();
        let asked = Arc::new(AtomicUsize::new(0));
        let mut sweep = |host: &mut Host, after: u64, closed: bool| {
            let count = asked.clone();
            let now = Instant::now() + Duration::from_secs(after);
            gone.sweep(host, now, move || {
                count.fetch_add(1, Ordering::Relaxed);
                closed
            });
            thread::sleep(Duration::from_millis(100));
            asked.load(Ordering::Relaxed)
        };
        // Nobody asks about a connected game or one that left a moment ago.
        assert_eq!(sweep(&mut host, 2000, true), 0);
        drop(socket);
        wait(&mut host, |h| h.connections() == 0);
        assert_eq!(sweep(&mut host, 800, true), 0);
        // A game that still runs, or a query without an answer, keeps its files.
        for _ in 0..4 {
            sweep(&mut host, 901, false);
        }
        assert!(file.is_file());
        // The game was gone, but its player came back before the next sweep.
        sweep(&mut host, 901, true);
        let (socket, resumed) = join(&mut host, &token, json!([ticket]));
        assert_eq!(resumed, token);
        drop(socket);
        wait(&mut host, |h| h.connections() == 0);
        sweep(&mut host, 0, true);
        assert!(file.is_file());
        // The game never comes back.
        let start = Instant::now();
        while file.exists() {
            assert!(start.elapsed() < LIMIT, "terrain of a crashed game kept");
            sweep(&mut host, 901, true);
        }
        drop(host);
        fs::remove_dir_all(root).unwrap();
    }
}
