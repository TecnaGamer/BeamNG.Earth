//! Sessions with BNGEARTH_JOB_WORKER and the raw builder beside it: which block answers a request,
//! and which one follows. The small fake worker, no Python. Each of its files holds its own name.
use super::*;

/// The heightmap, the .ter and 20 masks of the fake worker.
const FILES: usize = 22;
/// The heightmap and the .ter of a raw block.
const RAW: usize = 2;

struct Session {
    root: Scratch,
    server: Server,
    port: u16,
    sid: String,
}

/// The words tell the worker how to do its jobs. Each new anchor's survey takes one, too. `follow`:
/// BNGE_PROVISIONAL_FOLLOW_S. `on`: BNGE_PROVISIONAL, or "ungraded".
fn session(words: &[&str], follow: Option<&str>, on: &str) -> Session {
    let root = fixture();
    let plan = json!({ "jobs": words });
    fs::write(root.0.join("plan.json"), plan.to_string()).unwrap();
    let fake = std::path::absolute(env!("CARGO_BIN_EXE_fake-session-worker"));
    let (server, port, sid) = configured_surface(&root.0, "on", |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .env(
                "BNGEARTH_JOB_WORKER",
                json!([fake.unwrap(), root.0]).to_string(),
            )
            .env("BNGE_ROTATE_MB", "4000")
            .env("BNGE_PROVISIONAL", on)
            .envs(follow.map(|s| ("BNGE_PROVISIONAL_FOLLOW_S", s)))
            .args(["--regional-poles", "off", "--gravity", "off"]);
        if on == "ungraded" {
            cmd.env_remove("BNGE_PROVISIONAL")
                .args(["--grading", "off"]);
        }
    });
    Session {
        root,
        server,
        port,
        sid,
    }
}

/// The worker waits at the word "held" while the other builder works.
fn held(count: usize) -> Vec<&'static str> {
    [vec!["good"; 2], vec!["held"; count]].concat()
}

fn wait(what: &str, limit: u64, mut done: impl FnMut() -> bool) {
    let start = Instant::now();
    while !done() {
        assert!(start.elapsed() < Duration::from_secs(limit), "{what}");
        thread::sleep(Duration::from_millis(10));
    }
}

impl Session {
    fn player(&self) -> Player {
        let mut wire = connect(self.port);
        hello(&mut wire, &self.sid);
        Player { wire, ticket: 0 }
    }

    /// Of all blocks, or of those whose name begins like this.
    fn files(&self, stem: &str) -> usize {
        let dir = self.root.0.join("game/temp/beamngEarth").join(&self.sid);
        let names = fs::read_dir(dir).unwrap().map(|e| e.unwrap().file_name());
        let names = names.map(|n| n.into_string().unwrap());
        names
            .filter(|n| n.starts_with(&format!("hm_{stem}")))
            .count()
    }

    fn go(&self) {
        fs::write(self.root.0.join("go"), "").unwrap();
    }

    fn jobs(&self) -> usize {
        fs::metadata(self.root.0.join("jobs")).map_or(0, |m| m.len() as usize)
    }

    /// The heightmap and the .ter of a message.
    fn ground(&self, msg: &Value) -> [Vec<u8>; 2] {
        ["heightmap", "ter"].map(|key| {
            let path = msg[key].as_str().unwrap();
            fs::read(self.root.0.join("game").join(&path[1..])).unwrap()
        })
    }

    /// Did the worker build it?
    fn finished(&self, msg: &Value) -> bool {
        let name = msg["ter"].as_str().unwrap().rsplit_once('/').unwrap().1;
        self.ground(msg)[1] == name.as_bytes()
    }
}

struct Player {
    wire: TcpStream,
    /// The last one. They always rise.
    ticket: u64,
}

impl Player {
    fn say(&mut self, msg: Value) {
        send(&mut self.wire, msg);
    }

    fn anchor(&mut self, request: u32, purpose: &str, lat: f64, lon: f64) {
        self.say(
            json!({"type":"prepare_anchor","requestId":request,"purpose":purpose,
            "lat":lat,"lon":lon}),
        );
    }

    fn next(&mut self, request: u32, aid: u64, (cx, cy): (i32, i32)) {
        self.say(
            json!({"type":"prepare_terrain","requestId":request,"anchorId":aid,
            "cx":cx,"cy":cy}),
        );
    }

    fn commit(&mut self, aid: u64) {
        self.say(json!({"type":"commit_anchor","anchorId":aid}));
    }

    /// A teleport that the server has read.
    fn leave(&mut self, request: u32, lat: f64, lon: f64) {
        self.anchor(request, "teleport", lat, lon);
        let bytes = frame::read_frame(&mut self.wire).unwrap().unwrap();
        let msg: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(
            (&msg["type"], &msg["requestId"]),
            (&json!("anchor_progress"), &json!(request))
        );
    }

    /// The next message that is no progress.
    fn read(&mut self) -> Value {
        let start = Instant::now();
        loop {
            assert!(start.elapsed() < Duration::from_secs(40), "no answer");
            let bytes = frame::read_frame(&mut self.wire).unwrap().unwrap();
            let msg: Value = serde_json::from_slice(&bytes).unwrap();
            if msg["type"].as_str().unwrap().ends_with("_progress") {
                continue;
            }
            let block = msg.get("terrain").unwrap_or(&msg);
            if let Some(ticket) = block.get("terrainTicket") {
                let ticket = ticket.as_u64().unwrap();
                assert!(ticket > self.ticket, "after {}: {msg}", self.ticket);
                self.ticket = ticket;
            }
            return msg;
        }
    }

    fn expect(&mut self, kind: &str, request: u32) -> Value {
        let msg = self.read();
        assert_eq!(
            (&msg["type"], &msg["requestId"]),
            (&json!(kind), &json!(request)),
            "{msg}"
        );
        msg
    }

    /// All messages of the next seconds that are no progress.
    fn rest(&mut self, seconds: f64) -> Vec<Value> {
        thread::sleep(Duration::from_secs_f64(seconds));
        self.next(9999, 9999, (0, 0));
        let mut seen = vec![];
        loop {
            let msg = self.read();
            if msg["requestId"] == 9999 {
                return seen;
            }
            seen.push(msg);
        }
    }

    /// The counts of the loading line after a pose here.
    fn counts(&mut self, aid: u64) -> Value {
        self.say(json!({"type":"pose","anchorId":aid,"x":0,"y":0,"z":0}));
        let msg: Value =
            serde_json::from_slice(&frame::read_frame(&mut self.wire).unwrap().unwrap()).unwrap();
        assert_eq!(
            (&msg["type"], &msg["anchorId"]),
            (&json!("load_progress"), &json!(aid))
        );
        msg["ground"].clone()
    }

    fn release(&mut self, tickets: impl IntoIterator<Item = u64>) {
        let tickets: Vec<_> = tickets.into_iter().collect();
        self.say(json!({"type":"terrain_release","tickets":tickets}));
    }
}

/// A block of a late worker comes after this time.
fn took(start: Instant, wait: f64) {
    let seconds = start.elapsed().as_secs_f64();
    assert!((wait..wait + 4.).contains(&seconds), "{seconds}");
}

#[test]
fn a_late_worker_replaces_the_raw_blocks() {
    let mut s = session(&["good", "held", "held"], None, "1");
    let mut player = s.player();
    let start = Instant::now();
    player.anchor(1, "teleport", 0., 0.);
    let ready = player.expect("anchor_ready", 1);
    took(start, 5.);
    assert_eq!(ready["provisional"], true);
    assert_eq!(ready["koppen"], 0);
    // The worker had the first number, and has begun to write.
    assert_eq!(s.files("1_0_0_1"), RAW);
    // The ground of a session without the worker.
    let (mut alone, port, sid) = launch(&s.root.0);
    let mut other = Player {
        wire: connect(port),
        ticket: 0,
    };
    hello(&mut other.wire, &sid);
    other.anchor(1, "teleport", 0., 0.);
    let same = other.expect("anchor_ready", 1);
    let first = s.ground(&ready["terrain"]);
    assert_eq!(first, s.ground(&same["terrain"]));
    assert_eq!(ready["groundZ"], same["groundZ"]);
    other.commit(1);
    other.next(2, 1, (512, 0));
    let next = other.expect("terrain_ready", 2);

    player.commit(1);
    assert_eq!(player.counts(1), json!([0, 1]));
    s.go();
    let refresh = player.read();
    let at = |end: &str| format!("/temp/beamngEarth/{}/hm_1_0_0_0{end}", s.sid);
    let block = json!({
        "type": "terrain_refresh", "anchorId": 1, "cx": 0.0, "cy": 0.0, "heightmap": at(".png"),
        "size": 2048, "squareSize": 1.0, "zBase": 8.0, "maxHeight": 512.0, "q": 0.0078125,
        "layers": [at("_m0.png"), at("_m15.png"), at("_m4.png")],
        "materials": [["bngEarthGroundAsphalt", "ASPHALT_OLD"], ["beamngEarthDirt", "DIRT"],
            ["bngEarthGroundRock", "ROCK"]],
        "ter": at(".ter"), "terrainTicket": 2,
    });
    assert_eq!(refresh, block);
    assert_eq!(s.files(""), RAW + FILES);
    player.release([1]);
    wait("the raw block is kept", 5, || s.files("") == FILES);
    thread::sleep(Duration::from_millis(600));
    assert_eq!(player.counts(1), json!([1, 1]));

    // The same for a next block, which waits less.
    fs::remove_file(s.root.0.join("go")).unwrap();
    let start = Instant::now();
    player.next(2, 1, (512, 0));
    let raw = player.expect("terrain_ready", 2);
    took(start, 2.5);
    assert_eq!(s.ground(&raw), s.ground(&next));
    s.go();
    let refresh = player.read();
    assert_eq!(
        (&refresh["type"], &refresh["cx"], refresh.get("requestId")),
        (&json!("terrain_refresh"), &json!(512.), None)
    );
    assert!(s.finished(&refresh) && !s.finished(&raw));
    assert_eq!(player.rest(0.5), [json!(null); 0]);
    player.release(2..5);
    wait("files are left", 5, || s.files("") == 0);
    stop(&mut alone);
    stop(&mut s.server);
}

#[test]
fn a_worker_in_time_is_the_only_source() {
    let mut s = session(&["good", "slow", "slow"], None, "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    let ready = player.expect("anchor_ready", 1);
    assert_eq!(ready["provisional"], false);
    player.commit(1);
    assert_eq!(player.counts(1), json!([1, 1]));
    player.next(2, 1, (512, 0));
    assert!(s.finished(&player.expect("terrain_ready", 2)));
    // The time of the raw blocks passes, and nothing comes of it.
    assert_eq!(player.rest(5.5), [json!(null); 0]);
    assert_eq!(s.files(""), 2 * FILES);
    // Their numbers would be used up, too.
    player.next(3, 1, (0, 512));
    let ter = player.expect("terrain_ready", 3)["ter"].to_string();
    assert!(ter.contains("hm_1_0_512_2.ter"), "{ter}");
    stop(&mut s.server);
}

#[test]
fn a_failed_worker_gives_the_place_to_the_raw_builder_at_once() {
    let words = ["good", "die", "die", "good", "good", "good", "die", "die"];
    let mut s = session(&words, None, "1");
    let mut player = s.player();
    let start = Instant::now();
    player.anchor(1, "teleport", 0., 0.);
    let ready = player.expect("anchor_ready", 1);
    assert!(
        start.elapsed() < Duration::from_millis(4500),
        "it waited for nothing"
    );
    assert_eq!(ready["provisional"], true);
    player.commit(1);
    assert_eq!(player.counts(1), json!([1, 1]), "nothing else comes");
    assert_eq!((player.rest(0.5).len(), s.files("")), (0, RAW));
    // A rebase waits for the finished block, for the car drives on this ground.
    player.anchor(2, "rebase", 0.001, 0.);
    let ready = player.expect("anchor_ready", 2);
    assert!(s.finished(&ready["terrain"]));
    player.commit(2);
    player.anchor(3, "rebase", 0., 0.);
    let ready = player.expect("anchor_ready", 3);
    assert!(!s.finished(&ready["terrain"]));
    assert_eq!(ready["provisional"], false);
    // Without elevation both fail. The game gets one error.
    player.anchor(4, "teleport", 0., 1.);
    let ready = player.expect("anchor_ready", 4);
    assert!(s.finished(&ready["terrain"]));
    assert_eq!(player.rest(5.5), [json!(null); 0]);
    stop(&mut s.server);
}

#[test]
fn a_rebase_does_not_get_a_raw_block_because_the_worker_is_late() {
    let mut s = session(&held(4), None, "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    player.next(2, 1, (512, 0));
    player.anchor(3, "rebase", 0.001, 0.);
    // Until then the car drives on in the old frame.
    assert!(!s.finished(&player.expect("terrain_ready", 2)));
    assert_eq!(player.rest(4.), [json!(null); 0]);
    s.go();
    let mut ready = player.read();
    if ready["type"] == "terrain_refresh" {
        ready = player.read();
    }
    assert_eq!(
        (&ready["type"], &ready["requestId"]),
        (&json!("anchor_ready"), &json!(3))
    );
    assert!(s.finished(&ready["terrain"]));
    stop(&mut s.server);
}

#[test]
fn a_worker_that_stands_still_does_not_hold_the_drive() {
    let mut s = session(&held(9), Some("0.2"), "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    let blocks = [(512, 0), (1024, 0), (1024, 512), (512, 512), (0, 512)];
    for (request, block) in (2..).zip(blocks) {
        player.next(request, 1, block);
        assert!(!s.finished(&player.expect("terrain_ready", request)));
    }
    assert_eq!(s.jobs(), 3, "the survey and two blocks have begun");
    s.go();
    // The one that the worker had, and the last one. The others are behind the car.
    for block in [blocks[0], blocks[4]] {
        let msg = player.read();
        assert_eq!(msg["type"], "terrain_refresh");
        assert_eq!(
            [&msg["cx"], &msg["cy"]],
            [f64::from(block.0), f64::from(block.1)]
        );
        assert!(s.finished(&msg));
    }
    assert_eq!(player.rest(1.), [json!(null); 0]);
    assert_eq!(s.jobs(), 4);
    player.release(1..9);
    wait("files are left", 5, || s.files("") == 0);
    stop(&mut s.server);
}

#[test]
fn a_map_view_does_not_end_the_blocks_of_the_drive() {
    let mut s = session(&held(9), Some("1.5"), "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    // The worker has the first one, the second one waits for it.
    player.next(2, 1, (512, 0));
    player.next(3, 1, (0, 512));
    player.anchor(4, "view", 0.01, 0.01);
    assert!(player.expect("anchor_ready", 4)["terrain"].is_null());
    for request in [2, 3] {
        assert!(!s.finished(&player.expect("terrain_ready", request)));
    }
    s.go();
    for place in [[512., 0.], [0., 512.]] {
        let msg = player.read();
        assert_eq!(msg["type"], "terrain_refresh");
        assert_eq!([&msg["cx"], &msg["cy"]], place);
        assert!(s.finished(&msg));
    }
    stop(&mut s.server);
}

#[test]
fn a_teleport_ends_the_raw_blocks_of_the_old_place() {
    let mut s = session(&held(9), Some("1.5"), "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    player.next(2, 1, (512, 0));
    player.next(3, 1, (0, 512));
    player.leave(4, 0.001, 0.001);
    loop {
        let msg = player.read();
        if msg["requestId"] == 4 {
            assert!(!s.finished(&msg["terrain"]));
            break;
        }
        assert_eq!(msg["type"], "terrain_error");
    }
    // The worker can have begun the first block before the teleport came. A raw one has 2 files.
    let begun = s.files("1_512");
    assert!([0, 3].contains(&begun), "{begun} files");
    assert_eq!(s.files("1_0_512"), 0);
    s.go();
    wait("the files of the old place go", 5, || s.files("1_512") == 0);
    stop(&mut s.server);
}

#[test]
fn a_raw_first_block_ends_no_request_that_came_after_its_own() {
    let mut s = session(&["good", "good", "good", "held"], Some("0.001"), "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    // The new place waits for its time. Until then the car drives on, and always asks for more.
    player.leave(2, 0.001, 0.);
    let next = |player: &mut Player, request: u32| {
        player.next(request, 1, (512 * (request as i32 % 3 - 1), 512));
    };
    next(&mut player, 3);
    next(&mut player, 4);
    let mut request = 5;
    let ready = loop {
        let msg = player.read();
        if msg["type"] == "anchor_ready" {
            break msg;
        }
        assert_eq!(msg["type"], "terrain_ready", "{msg}");
        next(&mut player, request);
        request += 1;
    };
    assert!(request > 5 && !s.finished(&ready["terrain"]));
    // Two were open all the time, however slow the computer is. They get their blocks, too.
    for _ in 0..2 {
        let msg = player.read();
        assert_eq!(msg["type"], "terrain_ready", "{msg}");
    }
    s.go();
    stop(&mut s.server);
}

#[test]
fn a_game_that_reads_late_gets_the_finished_block_and_no_raw_one() {
    let mut s = session(&["good", "held"], None, "1");
    let mut player = s.player();
    player.leave(1, 0., 0.);
    // So many refusals fill the socket. The server then sends nothing more until the game reads.
    let mut out = Player {
        wire: player.wire.try_clone().unwrap(),
        ticket: 0,
    };
    let count = 60_000;
    let asks = thread::spawn(move || {
        for request in 0..count {
            out.next(10_000 + request, 9999, (0, 0));
        }
    });
    wait("no raw block", 20, || s.files("1_0_0_1") == RAW);
    thread::sleep(Duration::from_millis(500));
    s.go();
    wait("no finished block", 20, || s.files("") == RAW + FILES);
    thread::sleep(Duration::from_millis(500));
    let (mut answer, mut refused) = (None, 0);
    while refused < count || answer.is_none() {
        let msg = player.read();
        match msg["type"].as_str().unwrap() {
            "terrain_error" => refused += 1,
            "anchor_ready" => assert!(answer.replace(msg).is_none(), "a second answer"),
            _ => panic!("{msg}"),
        }
    }
    asks.join().unwrap();
    assert!(s.finished(&answer.unwrap()["terrain"]));
    assert_eq!(player.rest(0.5), [json!(null); 0]);
    wait("the raw block is kept", 5, || s.files("") == FILES);
    stop(&mut s.server);
}

#[test]
fn a_player_has_only_so_many_open_requests_and_the_others_their_place() {
    let mut s = session(&held(9), Some("30"), "1");
    let [mut player, mut other] = [s.player(), s.player()];
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    // Two wait for their time and the worker. The one between has given up its finished block.
    let blocks = [(512, 0), (1024, 0), (512, 512), (0, 512), (0, 1024)];
    for (request, block) in (2..).zip(blocks) {
        player.next(request, 1, block);
    }
    for request in [5, 6] {
        let error = player.expect("terrain_error", request);
        assert_eq!(error["error"], "terrain workers or file capacity busy");
    }
    let start = Instant::now();
    assert!(!s.finished(&player.expect("terrain_ready", 3)));
    // The first block of another player is not in their queue.
    other.anchor(1, "teleport", 0.001, 0.);
    assert!(!s.finished(&other.expect("anchor_ready", 1)["terrain"]));
    took(start, 5.);
    s.go();
    for request in [2, 4] {
        assert!(s.finished(&player.expect("terrain_ready", request)));
    }
    assert_eq!(other.read()["type"], "terrain_refresh");
    // Now there is room again.
    player.next(7, 1, blocks[3]);
    player.expect("terrain_ready", 7);
    assert_eq!((player.rest(0.5).len(), other.rest(0.).len()), (0, 0));
    stop(&mut s.server);
}

#[test]
fn all_players_share_eight_requests_and_who_leaves_makes_room() {
    let mut s = session(
        &[vec!["good"; 10], vec!["held"; 9]].concat(),
        Some("30"),
        "1",
    );
    let mut players: Vec<_> = (0..5).map(|_| s.player()).collect();
    let mut anchors = vec![];
    for player in &mut players {
        player.anchor(1, "teleport", 0., 0.);
        let aid = player.expect("anchor_ready", 1)["anchorId"].as_u64();
        anchors.push(aid.unwrap());
        player.commit(*anchors.last().unwrap());
    }
    let (mut last, aid) = (players.pop().unwrap(), anchors[4]);
    for (player, aid) in players.iter_mut().zip(anchors) {
        player.next(2, aid, (512, 0));
        player.next(3, aid, (0, 512));
        assert_eq!(player.rest(0.1), [json!(null); 0]);
    }
    last.next(2, aid, (512, 0));
    let error = last.expect("terrain_error", 2);
    assert_eq!(error["error"], "terrain workers or file capacity busy");
    drop(players.pop());
    thread::sleep(Duration::from_millis(500));
    for (request, block) in [(3, (512, 0)), (4, (0, 512))] {
        last.next(request, aid, block);
    }
    assert_eq!(last.rest(0.5), [json!(null); 0]);
    s.go();
    for player in players.iter_mut().chain([&mut last]) {
        for _ in 0..2 {
            assert_eq!(player.read()["type"], "terrain_ready");
        }
    }
    stop(&mut s.server);
}

#[test]
fn who_leaves_gets_nothing_of_the_old_place() {
    let words = ["good", "held", "good", "good", "good", "held", "good"];
    let mut s = session(&words, None, "1");
    let mut player = s.player();
    // Before the raw block of the first place.
    player.leave(1, 0., 0.);
    wait("no job", 10, || s.jobs() == 2);
    player.leave(2, 0.001, 0.);
    s.go();
    assert!(s.finished(&player.expect("anchor_ready", 2)["terrain"]));
    player.commit(2);
    assert_eq!(player.rest(5.5), [json!(null); 0]);
    assert_eq!((s.files(""), s.files("2_")), (FILES, FILES));
    // Between the raw block and the finished one.
    fs::remove_file(s.root.0.join("go")).unwrap();
    player.anchor(3, "teleport", 0., 0.);
    assert!(!s.finished(&player.expect("anchor_ready", 3)["terrain"]));
    player.commit(3);
    player.leave(4, 0.001, 0.001);
    s.go();
    assert!(s.finished(&player.expect("anchor_ready", 4)["terrain"]));
    player.commit(4);
    assert_eq!(player.rest(0.5), [json!(null); 0]);
    assert_eq!((s.files("3_"), s.files("4_")), (RAW, FILES));
    stop(&mut s.server);
}

#[test]
fn a_map_view_keeps_the_finished_block_and_a_lost_connection_does_not() {
    let words = ["good", "held", "good", "held", "good", "held"];
    let mut s = session(&words, None, "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    // While this place is prepared, the player opens the map.
    player.anchor(2, "teleport", 0.001, 0.);
    player.anchor(3, "view", 0.01, 0.01);
    assert!(player.expect("anchor_ready", 3)["terrain"].is_null());
    player.anchor(4, "teleport", 0.001, 0.);
    player.expect("anchor_ready", 4);
    player.commit(4);
    player.anchor(5, "view", 0.01, 0.01);
    player.expect("anchor_ready", 5);
    s.go();
    let refresh = player.read();
    assert_eq!(
        (&refresh["type"], &refresh["anchorId"]),
        (&json!("terrain_refresh"), &json!(4))
    );
    assert_eq!(player.rest(0.5), [json!(null); 0]);

    fs::remove_file(s.root.0.join("go")).unwrap();
    let mut other = s.player();
    let jobs = s.jobs();
    other.anchor(1, "teleport", 0., 0.001);
    other.expect("anchor_ready", 1);
    drop(other);
    thread::sleep(Duration::from_millis(300));
    s.go();
    let mut third = s.player();
    third.anchor(1, "teleport", 0., 0.);
    assert!(s.finished(&third.expect("anchor_ready", 1)["terrain"]));
    // The raw block stays for a while, should the player come back.
    assert_eq!((s.jobs(), s.files("6_")), (jobs + 4, RAW));
    stop(&mut s.server);
}

#[test]
fn two_players_and_a_repeated_request_each_get_their_own_blocks() {
    let mut s = session(&held(9), Some("0.2"), "1");
    let [mut player, mut other] = [s.player(), s.player()];
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    other.anchor(1, "teleport", 0.001, 0.001);
    player.next(2, 1, (512, 0));
    player.next(3, 1, (512, 0));
    for request in [2, 3] {
        assert!(!s.finished(&player.expect("terrain_ready", request)));
    }
    let ready = other.expect("anchor_ready", 1);
    assert_eq!(
        (&ready["provisional"], &ready["anchorId"]),
        (&json!(true), &json!(2))
    );
    s.go();
    let refresh = |from: &mut Player, aid: u64| {
        let msg = from.read();
        assert_eq!(
            (&msg["type"], &msg["anchorId"]),
            (&json!("terrain_refresh"), &json!(aid))
        );
        assert!(s.finished(&msg));
    };
    refresh(&mut other, 2);
    refresh(&mut player, 1);
    refresh(&mut player, 1);
    assert_eq!((player.rest(0.5).len(), other.rest(0.).len()), (0, 0));
    stop(&mut s.server);
}

#[test]
fn raw_blocks_that_are_to_come_need_room_for_their_files() {
    let words = [vec!["good"; 15], vec!["fault failed"; 11], vec!["held"; 9]].concat();
    let mut s = session(&words, Some("30"), "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    for request in 2..26 {
        player.next(request, 1, (512, 0));
        player.expect("terrain_ready", request);
    }
    assert_eq!(s.files(""), 14 * FILES + 11 * RAW);
    // A finished block takes 23 of 17 * 23 names. With two more of them one is left, and the raw
    // block of the first needs two.
    player.next(26, 1, (512, 0));
    player.next(27, 1, (512, 0));
    player.expect("terrain_error", 27);
    // (the survey, 25 blocks before, and this one has begun to write)
    wait("no job", 5, || s.jobs() == 27);
    player.release([player.ticket]);
    let begun = 3;
    wait("the raw block is kept", 5, || {
        s.files("") == 14 * FILES + 10 * RAW + begun
    });
    player.next(28, 1, (0, 512));
    assert_eq!(player.rest(0.5), [json!(null); 0]);
    s.go();
    player.expect("terrain_ready", 26);
    player.expect("terrain_ready", 28);
    stop(&mut s.server);
}

#[test]
fn a_close_race_of_both_builders_loses_no_file_and_no_answer() {
    let mut s = session(&held(20), Some("0.001"), "1");
    s.go();
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    let mut seen = vec![];
    for request in 2..14 {
        // At another time in each round, before, with or after the raw block.
        fs::remove_file(s.root.0.join("go")).unwrap();
        let cx = 512 * (i32::try_from(request).unwrap() % 5 - 2);
        player.next(request, 1, (cx, 0));
        thread::sleep(Duration::from_millis(u64::from(request) * 40));
        s.go();
        loop {
            seen.push(player.read());
            if seen.last().unwrap()["type"] == "terrain_ready" {
                assert_eq!(seen.last().unwrap()["requestId"], request);
                break;
            }
        }
    }
    seen.extend(player.rest(2.));
    // Each raw block has its finished one, unless a newer block took its place.
    let mut open: Vec<Value> = vec![];
    for msg in seen {
        if msg["type"] == "terrain_refresh" {
            assert!(s.finished(&msg));
            let answer = open.iter().position(|cx| *cx == msg["cx"]);
            open.remove(answer.expect("no answer before the refresh"));
        } else if !s.finished(&msg) {
            open.push(msg["cx"].clone());
        }
    }
    assert!(open.len() < 12, "never a refresh");
    // (the last ticket is that of the newest block)
    player.release(1..=player.ticket);
    wait("files are left", 5, || s.files("") == 0);
    stop(&mut s.server);
}

#[test]
fn the_settings_of_the_python_server_turn_the_raw_blocks_off() {
    for (on, follow) in [("0", None), ("ungraded", None), ("1", Some("0"))] {
        let mut s = session(&["good", "held", "held"], follow, on);
        let mut player = s.player();
        player.anchor(1, "teleport", 0., 0.);
        if on != "1" {
            assert_eq!(player.rest(6.), [json!(null); 0]);
            s.go();
        }
        let ready = player.expect("anchor_ready", 1);
        assert_eq!(ready["provisional"], on == "1");
        player.commit(1);
        if on == "1" {
            s.go();
            assert_eq!(player.read()["type"], "terrain_refresh");
        }
        fs::remove_file(s.root.0.join("go")).unwrap();
        player.next(2, 1, (512, 0));
        assert_eq!(player.rest(3.5), [json!(null); 0]);
        s.go();
        assert!(s.finished(&player.expect("terrain_ready", 2)));
        assert_eq!(player.rest(0.2), [json!(null); 0]);
        stop(&mut s.server);
    }
}

#[test]
fn a_hanging_worker_and_a_raw_job_do_not_hold_the_end_of_the_server() {
    let mut s = session(&["good", "good", "hang"], Some("0.001"), "1");
    let mut player = s.player();
    player.anchor(1, "teleport", 0., 0.);
    player.expect("anchor_ready", 1);
    player.commit(1);
    player.next(2, 1, (512, 0));
    wait("no job", 10, || s.jobs() == 3);
    let start = Instant::now();
    stop(&mut s.server);
    assert!(start.elapsed() < Duration::from_secs(10));
}
