//! Real loopback sockets, synthetic world providers. No game. Only the first-block test uses a temporary cache.
use earth_transport::{frame, End, Options};
use earth_world_host::{
    streams::{Available, Changes},
    world::{Backend, Client, Description, Request, Resources, World},
    Reply, Server,
};
use serde_json::{json, Value};
use std::{
    io::Write,
    net::{Ipv4Addr, TcpStream},
    time::{Duration, Instant},
};

struct Fixture {
    wet: Option<earth_world_host::weather::Roads>,
    info: Description,
    hello: usize,
    requests: usize,
    closed: Vec<u64>,
    slots: Vec<usize>,
    removed: Vec<String>,
    resets: usize,
    adopted: Vec<String>,
    gone: Vec<String>,
    first: Vec<earth_world_host::world::first::First>,
}

impl Backend for Fixture {
    fn description(&self) -> &Description {
        &self.info
    }
    fn released(&mut self, slots: Vec<usize>, files: Vec<String>) {
        self.slots.extend(slots);
        self.removed.extend(files);
    }
    fn negotiated(
        &mut self,
        _: u64,
        _: &mut Client,
        _: &earth_world_host::Message,
        _: Changes,
        _: Reply<'_>,
    ) {
        self.hello += 1;
    }
    fn adopted(&mut self, sid: &str) {
        self.adopted.push(sid.to_owned());
    }
    fn relinquished(&mut self, sid: &str) {
        self.gone.push(sid.to_owned());
    }
    fn reset_traffic(&mut self, _: u64) {
        self.resets += 1;
    }
    fn request(&mut self, mut r: Request<'_>) {
        self.requests += 1;
        if r.kind == "pose" {
            if let Some(roads) = &self.wet {
                if r.client.update_pose(&r.resources.anchors, r.msg) {
                    roads.pose(&mut r);
                }
            }
        }
        if r.kind == "commit_anchor" {
            let id = r.msg["anchorId"].as_u64().unwrap();
            r.client.activate(
                &r.resources.anchors,
                id,
                None,
                &mut Vec::<(u64, (), _)>::new(),
            );
            return;
        }
        if r.try_map_view(&self.info, 16, |id, plan, anchor| {
            assert!(plan.view);
            assert_eq!(id, 2);
            assert_eq!(
                anchor
                    .quantum(|| panic!("view requested elevation"), || false)
                    .unwrap(),
                1. / 32.
            );
        })
        .unwrap()
        {
            return;
        }
        if let Some(job) = r.begin_raw_first(&self.info, 15).unwrap() {
            self.first.push(job);
            return;
        }
        if r.kind == "prepare_anchor" {
            assert_eq!(r.route.unwrap().handler, "prepare_anchor");
            assert!(r.resources.leases.sent(r.id, 2, 7));
            let files = vec!["terrain-0.png".to_owned()];
            let n = r
                .resources
                .terrain
                .hold(r.client.lease().unwrap().to_owned(), files.clone());
            assert_eq!(n, 1);
            assert!(r.resources.terrain.retire(files).is_empty());
        }
    }
    fn disconnected(&mut self, id: u64, _: Option<End>) {
        self.closed.push(id);
    }
}
type Host = Server<World<Fixture>>;
fn server() -> Host {
    let info = Description {
        session: "s".into(),
        version: "1.11.6-beta".into(),
        app_version: "test".into(),
        privacy_region: "test".into(),
        release: "synthetic".into(),
        far_format: "cdae".into(),
        near_visual: "mesh".into(),
        attribution: "credits".into(),
        format: 4,
        cells: 64,
        block: 1024,
        square: 1.0,
        clouds: true,
        sea: true,
        extra: Default::default(),
        available: Available {
            geo: true,
            traffic: true,
            roads: true,
            road_state: true,
            far: true,
            packs: true,
            horizon: true,
            plants: true,
            global: true,
        },
    };
    let backend = Fixture {
        wet: None,
        info,
        hello: 0,
        requests: 0,
        closed: vec![],
        slots: vec![],
        removed: vec![],
        resets: 0,
        adopted: vec![],
        gone: vec![],
        first: vec![],
    };
    let state = Resources {
        slots_created: 4,
        ..Default::default()
    };
    Server::bind(0, Options::default(), World::new(backend, state)).unwrap()
}
fn connect(s: &Host) -> TcpStream {
    let sock = TcpStream::connect((Ipv4Addr::LOCALHOST, s.port())).unwrap();
    sock.set_read_timeout(Some(Duration::from_secs(10)))
        .unwrap();
    sock
}
fn send(s: &mut TcpStream, msg: &Value) {
    s.write_all(&frame::frame(&serde_json::to_vec(msg).unwrap()))
        .unwrap();
}
fn until(s: &mut Host, done: impl Fn(&Fixture) -> bool) {
    let start = Instant::now();
    while !done(&s.service().backend) {
        assert!(start.elapsed() < Duration::from_secs(15));
        s.poll(Duration::from_millis(100));
    }
}
fn hello(s: &mut Host, sock: &mut TcpStream, msg: Value) -> (Value, String) {
    let n = s.service().backend.hello;
    send(sock, &msg);
    until(s, |f| f.hello > n);
    let raw = frame::read_frame(sock).unwrap().unwrap();
    let decoded: Value = serde_json::from_slice(&raw).unwrap();
    (decoded, String::from_utf8(raw).unwrap())
}
fn full() -> Value {
    json!({"type":"hello","protocol":4,"format":4,"streamLease":1,"geoTiles":17,"trafficVisuals":2,
        "roadGeo":1,"roadPatch":1,"farGeo":1,"farPack":1,"farHz":1,"turbineGeo":1,"plantGeo":1,"globalFar":1})
}

#[test]
fn greeting_bytes_match_the_server_and_session_tokens_are_fresh() {
    let mut s = server();
    let mut a = connect(&s);
    let mut b = connect(&s);
    let (first, wire) = hello(&mut s, &mut a, full());
    let token = first["leaseId"].as_str().unwrap();
    assert_eq!(token.len(), 32);
    assert!(token.bytes().all(|c| c.is_ascii_hexdigit()));
    assert_eq!(
        wire.replace(token, "testlease"),
        r#"{"type":"hello","protocol":4,"format":4,"serverVersion":"1.11.6-beta","privacyRegion":"test","telemetryConsent":3,"runtimeProfiler":2,"appVersion":"test","sessionId":"s","streamLease":1,"leaseId":"testlease","overtureRelease":"synthetic","farFormat":"cdae","material":"bngEarthFar_v3","nearVisual":"mesh","attribution":"credits","apiCaps":["placeDetails"],"cells":64,"blockSize":1024,"squareSize":1.0,"geoTiles":17,"trafficVisuals":2,"roadPatch":1,"roadGeo":1,"farGeo":1,"farPack":1,"farHz":1,"turbineGeo":1,"plantGeo":1,"globalFar":1}"#
    );
    assert_ne!(hello(&mut s, &mut b, full()).0["leaseId"], token);
    let (next, _) = hello(
        &mut s,
        &mut a,
        json!({"type":"hello","protocol":4,"cloudCtl":true,"waterguard":1.0}),
    );
    assert_eq!(next["leaseId"], token);
    assert_eq!(next["clouds"], true);
    assert_eq!(next["waterguard"], 1);
    assert!(next.get("geoTiles").is_none());
}

#[test]
fn reconnect_retires_old_socket_but_keeps_installed_files() {
    let mut s = server();
    let mut old = connect(&s);
    let mut a = full();
    a["terrainFiles"] = json!(1);
    let token = hello(&mut s, &mut old, a).0["leaseId"].clone();
    send(&mut old, &json!({"type":"prepare_anchor"}));
    until(&mut s, |f| f.requests == 1);
    let mut new = connect(&s);
    let mut resume = json!({"type":"hello","protocol":4,"streamLease":1,"terrainFiles":1,
        "leaseSession":"s","leaseId":token,"slotSession":"s","slotsHeld":[[2,7]],"terrainHeld":[1]});
    let reply = hello(&mut s, &mut new, resume.clone()).0;
    assert_eq!(reply["leaseId"], token);
    assert_eq!(reply["terrainFiles"], 1);
    assert_eq!(s.connections(), 1);
    assert_eq!(s.service().backend.closed.len(), 1);
    assert!(frame::read_frame(&mut old).unwrap().is_none());
    resume["slotsHeld"] = json!([]);
    resume["terrainHeld"] = json!([]);
    hello(&mut s, &mut new, resume);
    send(
        &mut new,
        &json!({"type":"terrain_release","tickets":[1,true]}),
    );
    send(&mut new, &json!({"type":"pose","slotsGone":[[2,6]]}));
    until(&mut s, |f| f.requests == 2);
    assert!(s.service().resources.leases.held(2));
    assert!(s.service().backend.removed.is_empty());
    send(&mut new, &json!({"type":"terrain_release","tickets":[1.0]}));
    send(&mut new, &json!({"type":"pose","slotsGone":[[2,7]]}));
    until(&mut s, |f| f.requests == 3);
    assert_eq!(s.service().backend.slots, [2]);
    assert_eq!(s.service().backend.removed, ["terrain-0.png"]);
}

#[test]
fn invalid_snapshot_preserves_the_live_game_and_late_hello_is_not_resumable() {
    let mut s = server();
    let mut a = connect(&s);
    let mut b = connect(&s);
    let token = hello(&mut s, &mut a, full()).0["leaseId"].clone();
    let bad = json!({"type":"hello","protocol":4,"streamLease":1,"leaseSession":"s","leaseId":token,
        "slotSession":"s","slotsHeld":[[2,7],[99,1]]});
    assert_ne!(hello(&mut s, &mut b, bad).0["leaseId"], token);
    assert_eq!(s.connections(), 2);
    send(
        &mut a,
        &json!({"type":"traffic_visuals","enabled":true,"reset":true}),
    );
    until(&mut s, |f| f.resets == 1);
    let mut early = connect(&s);
    send(&mut early, &json!({"type":"pose"}));
    let late = hello(
        &mut s,
        &mut early,
        json!({"type":"hello","protocol":4,"terrainFiles":1,"streamLease":1}),
    )
    .0;
    assert!(late.get("terrainFiles").is_none());
    assert_eq!(s.service().backend.requests, 1);
}

#[test]
fn complete_first_snapshot_releases_discarded_terrain_and_slots() {
    let mut s = server();
    let mut old = connect(&s);
    let mut first = full();
    first["terrainFiles"] = json!(1);
    let token = hello(&mut s, &mut old, first).0["leaseId"].clone();
    send(&mut old, &json!({"type":"prepare_anchor"}));
    until(&mut s, |f| f.requests == 1);
    drop(old);
    until(&mut s, |f| f.closed.len() == 1);
    assert!(s.service().backend.removed.is_empty());
    let mut new = connect(&s);
    let resumed = hello(
        &mut s,
        &mut new,
        json!({"type":"hello","protocol":4,
        "leaseSession":"s","slotSession":"s","leaseId":token,"streamLease":1,
        "slotsHeld":{},"terrainFiles":1.0,"terrainHeld":{}}),
    )
    .0;
    assert_eq!(resumed["leaseId"], token);
    assert_eq!(s.service().backend.slots, [2]);
    assert_eq!(s.service().backend.removed, ["terrain-0.png"]);
}

#[test]
fn oversized_greeting_stops_queued_requests_after_a_reconnect() {
    let mut s = server();
    let mut old = connect(&s);
    let token = hello(&mut s, &mut old, full()).0["leaseId"].clone();
    s.service_mut().backend.info.attribution = "t".repeat(frame::MAX_FRAME);
    let mut new = connect(&s);
    let msg = json!({"type":"hello","protocol":4,"leaseSession":"s","slotSession":"s",
        "leaseId":token,"streamLease":1,"slotsHeld":[]});
    let mut both = frame::frame(&serde_json::to_vec(&msg).unwrap());
    both.extend(frame::frame(br#"{"type":"pose"}"#));
    new.write_all(&both).unwrap();
    until(&mut s, |f| f.closed.len() == 2);
    assert_eq!(s.connections(), 0);
    assert_eq!(s.service().backend.requests, 0);
}

#[test]
fn check_for_a_closed_game_cannot_remove_a_reconnected_pin() {
    let mut s = server();
    let mut old = connect(&s);
    let mut first = full();
    first["terrainFiles"] = json!(1);
    let token = hello(&mut s, &mut old, first).0["leaseId"].clone();
    send(&mut old, &json!({"type":"prepare_anchor"}));
    until(&mut s, |f| f.requests == 1);
    drop(old);
    until(&mut s, |f| f.closed.len() == 1);
    let now = Instant::now();
    assert!(!s.service().game_check(now).needed());
    let later = now + Duration::from_secs(901);
    let pending = s.service().game_check(later);
    assert!(pending.needed());
    s.begin_sweep(later, None);
    assert!(s.service().resources.leases.held(2));
    let mut new = connect(&s);
    let resume = json!({"type":"hello","protocol":4,"leaseSession":"s","slotSession":"s",
        "leaseId":token,"streamLease":1,"slotsHeld":[[2,7]],"terrainFiles":1,"terrainHeld":[1]});
    assert_eq!(hello(&mut s, &mut new, resume).0["leaseId"], token);
    drop(new);
    until(&mut s, |f| f.closed.len() == 2);
    s.begin_sweep(later, Some(pending));
    assert!(s.service().backend.removed.is_empty());
    let next = Instant::now() + Duration::from_secs(1000);
    let check = s.service().game_check(next);
    assert!(check.needed());
    s.begin_sweep(next, Some(check));
    assert_eq!(s.service().backend.slots, [2]);
    assert_eq!(s.service().backend.removed, ["terrain-0.png"]);
    assert!(!s.service().game_check(next).needed());
}

#[test]
fn adopted_session_is_protected_during_scan_until_the_last_explicit_release() {
    let mut s = server();
    for sid in ["s", "old", "other"] {
        s.service_mut().track_session(sid.into());
    }
    let later = Instant::now() + Duration::from_secs(610);
    let scan = s.begin_sweep(later, None).unwrap();
    let result = scan
        .run(
            |sid| {
                assert_eq!(sid, "s");
                Ok::<(), ()>(())
            },
            |_| Ok(None),
            |sid| Ok(sid.to_owned()),
        )
        .unwrap();
    let mut a = connect(&s);
    let mut b = connect(&s);
    let msg = json!({"type":"hello","protocol":4,"sessions":{"1":"old","3":"unknown","5":"s"}});
    hello(&mut s, &mut a, msg.clone());
    hello(&mut s, &mut b, msg);
    assert_eq!(s.service().backend.adopted, ["old", "old"]);
    assert_eq!(
        s.finish_sweep(result),
        [("other".into(), "other".to_owned())]
    );
    send(&mut a, &json!({"type":"pose","sessions":[]}));
    send(&mut b, &json!({"type":"pose","sessions":false}));
    until(&mut s, |f| f.requests == 2);
    assert!(s.service().backend.gone.is_empty());
    send(&mut b, &json!({"type":"pose","sessions":{}}));
    until(&mut s, |f| f.requests == 3);
    assert_eq!(s.service().backend.gone, ["old"]);
}

#[test]
fn disconnected_game_renews_markers_then_restarts_session_grace() {
    let mut s = server();
    s.service_mut().track_session("old".into());
    let mut a = connect(&s);
    hello(
        &mut s,
        &mut a,
        json!({"type":"hello","protocol":4,"sessions":["old"]}),
    );
    drop(a);
    until(&mut s, |f| f.closed.len() == 1);
    let then = Instant::now();
    let mut beats = Vec::new();
    let scan = s
        .begin_sweep(then + Duration::from_secs(605), None)
        .unwrap();
    scan.run(
        |sid| {
            beats.push(sid.to_owned());
            Ok::<(), ()>(())
        },
        |_| panic!(),
        |_| -> Result<(), ()> { panic!() },
    )
    .unwrap();
    assert_eq!(beats, ["s", "old"]);
    for (sec, n) in [(901, 0), (1500, 0), (1502, 1)] {
        let Some(scan) = s.begin_sweep(then + Duration::from_secs(sec), None) else {
            assert_eq!(n, 0);
            continue;
        };
        let result = scan
            .run(|_| Ok::<(), ()>(()), |_| Ok(None), |_| Ok(()))
            .unwrap();
        assert_eq!(s.finish_sweep(result).len(), n);
    }
}

#[test]
fn mismatch_diagnostics_bracket_the_greeting_without_rejecting_the_game() {
    let mut s = server();
    let mut sock = connect(&s);
    let mut msg = json!({"type":"hello","protocol":3,"format":3,"modVersion":"v","vegFlat":false,"release":"old"});
    for (i, expected) in [
        "protocol mismatch: mod 3, server 4",
        "format mismatch: mod 3, server 4",
    ]
    .into_iter()
    .enumerate()
    {
        send(&mut sock, &msg);
        until(&mut s, |f| f.hello > i);
        let mut receive = || {
            serde_json::from_slice::<Value>(&frame::read_frame(&mut sock).unwrap().unwrap())
                .unwrap()
        };
        assert_eq!(
            receive(),
            json!({"type":"status","text":expected,"backlog":0})
        );
        assert_eq!(receive()["type"], "hello");
        let note = receive();
        assert_eq!(note["type"], "status");
        assert!(note["text"]
            .as_str()
            .unwrap()
            .contains("is old, your app is test."));
        msg["protocol"] = json!(4.0);
    }
    msg["format"] = json!(5.0);
    msg["release"] = json!("test");
    for needle in ["1.7.1 or older", "underwater tunnels"] {
        assert_eq!(hello(&mut s, &mut sock, msg.clone()).0["type"], "hello");
        let note: Value =
            serde_json::from_slice(&frame::read_frame(&mut sock).unwrap().unwrap()).unwrap();
        assert!(note["text"].as_str().unwrap().contains(needle));
        msg["geoTiles"] = json!(17.);
        msg["roadGeo"] = json!(true);
    }
    msg["waterguard"] = json!(1);
    assert_eq!(hello(&mut s, &mut sock, msg).0["type"], "hello");
    assert_eq!(hello(&mut s, &mut sock, full()).0["type"], "hello");
}

fn origin(_: &World<Fixture>, _: &Client, key: u64) -> Option<(earth_world::geodesy::Frame, u32)> {
    (key == 1).then(|| (earth_world::geodesy::Frame::new(0., 180., 0.), 10))
}

#[test]
fn ground_from_cached_world_via_real_frames() {
    use earth_world_host::elevation::mirror;
    use std::fs;
    let dir = std::env::temp_dir().join(format!("ground-session-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    for (x, h) in [(1023, 0.), (0, 20.)] {
        let folder = dir.join("10").join(x.to_string());
        fs::create_dir_all(&folder).unwrap();
        for (y, v) in [(511, h), (512, h + 10.)] {
            fs::write(
                folder.join(format!("{y}.f32z")),
                earth_float_cache::pack(&vec![v; 512 * 512], 1).unwrap(),
            )
            .unwrap();
        }
    }
    let mut host = server();
    let cache = dir.clone();
    let anchors = &mut host.service_mut().resources.anchors;
    let (id, _) = anchors
        .begin(earth_world::terrain::anchor::Anchor::new(
            0., 180., 32, 10, 1024.,
        ))
        .unwrap();
    assert_eq!(id, 1);
    assert!(anchors.publish(id));
    host.enable_ground(2, World::ground_anchor, move |zoom, lat, lon, cancel| {
        mirror::points(&cache, zoom, lat, lon, 4, 0., cancel).map_err(|_| "OSError")
    })
    .unwrap();
    let mut a = connect(&host);
    hello(&mut host, &mut a, full());
    send(
        &mut a,
        &json!({"type":"ground","id":9,"anchorId":1,"pts":[0,0,false,0,0,0]}),
    );
    // Let the socket dispatch, then wait for notification without another request.
    let start = Instant::now();
    while host.poll(Duration::from_secs(5)) == 0 {
        assert!(start.elapsed() < Duration::from_secs(10));
    }
    // A completion may already be in the first batch.
    a.set_nonblocking(true).unwrap();
    let mut data = [0u8; 1];
    while a.peek(&mut data).is_err() {
        assert!(start.elapsed() < Duration::from_secs(10));
        host.poll(Duration::from_millis(100));
    }
    a.set_nonblocking(false).unwrap();
    let reply = frame::read_frame(&mut a).unwrap().unwrap();
    assert_eq!(
        reply,
        br#"{"type":"ground_result","id":9,"anchorId":1,"z":[15.0,false,15.0]}"#
    );
    assert_eq!(host.service().backend.requests, 0);
    host.shutdown();
    fs::remove_dir_all(dir).unwrap();
}

#[test]
fn ground_workers_limit_each_client_and_keep_other_sessions_live() {
    use std::sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Arc,
    };
    let mut host = server();
    let hits = Arc::new(AtomicUsize::new(0));
    let started = hits.clone();
    let release = Arc::new(AtomicBool::new(false));
    let ready = release.clone();
    host.enable_ground(5, origin, move |_, lat, _, cancel| {
        started.fetch_add(1, Ordering::SeqCst);
        while !ready.load(Ordering::SeqCst) && !cancel() {
            std::thread::sleep(Duration::from_millis(1));
        }
        Ok(vec![20.; lat.len()])
    })
    .unwrap();
    let mut a = connect(&host);
    let mut b = connect(&host);
    for id in 0..24 {
        send(
            &mut a,
            &json!({"type":"ground","anchorId":1,"pts":[0,0],"id":id}),
        );
    }
    let start = Instant::now();
    while hits.load(Ordering::SeqCst) < 4 {
        assert!(start.elapsed() < Duration::from_secs(10));
        host.poll(Duration::from_millis(20));
    }
    hello(&mut host, &mut b, full());
    assert_eq!(hits.load(Ordering::SeqCst), 4);
    release.store(true, Ordering::SeqCst);
    send(&mut a, &json!({"type":"test_marker"}));
    until(&mut host, |f| f.requests == 1);
    a.set_nonblocking(true).unwrap();
    let mut seen = std::collections::BTreeSet::new();
    while seen.len() < 24 {
        assert!(start.elapsed() < Duration::from_secs(15));
        if a.peek(&mut [0; 1]).is_err() {
            host.poll(Duration::from_millis(10));
            continue;
        }
        a.set_nonblocking(false).unwrap();
        let bytes = frame::read_frame(&mut a).unwrap().unwrap();
        let msg: Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(msg["z"], json!([20.]));
        assert!(seen.insert(msg["id"].as_u64().unwrap()));
        a.set_nonblocking(true).unwrap();
    }
    assert_eq!(seen, (0..24).collect());
    assert_eq!(hits.load(Ordering::SeqCst), 24);
}

#[test]
fn closing_session_cancels_running_ground_work() {
    use std::sync::mpsc::channel;
    let mut host = server();
    let (tx, rx) = channel();
    host.enable_ground(1, origin, move |_, _, _, cancel| {
        tx.send("started").unwrap();
        while !cancel() {
            std::thread::sleep(Duration::from_millis(1));
        }
        tx.send("cancelled").unwrap();
        Err("OSError")
    })
    .unwrap();
    let mut a = connect(&host);
    send(&mut a, &json!({"type":"ground","anchorId":1,"pts":[0,0]}));
    let start = Instant::now();
    while rx.try_recv().is_err() {
        assert!(start.elapsed() < Duration::from_secs(10));
        host.poll(Duration::from_millis(10));
    }
    drop(a);
    until(&mut host, |f| !f.closed.is_empty());
    assert_eq!(
        rx.recv_timeout(Duration::from_secs(2)).unwrap(),
        "cancelled"
    );
    let mut b = connect(&host);
    assert_eq!(hello(&mut host, &mut b, full()).0["type"], "hello");
}

#[test]
fn another_connections_cutoff_respects_held_frames_and_replacement() {
    let mut host = server();
    let anchors = &mut host.service_mut().resources.anchors;
    for key in 1..=4 {
        let (id, _) = anchors
            .begin(earth_world::terrain::anchor::Anchor::new(
                0., 0., 32, 16, 1024.,
            ))
            .unwrap();
        assert_eq!(key, id);
        assert!(anchors.publish(id));
    }
    let mut a = connect(&host);
    let mut b = connect(&host);
    let (first, _) = hello(&mut host, &mut a, full());
    hello(&mut host, &mut b, full());
    send(&mut a, &json!({"type":"pose","held":[2]}));
    until(&mut host, |f| f.requests == 1);
    host.service_mut().resources.anchors.due(4);
    assert!(host.retire_anchors(Default::default()).is_empty());
    let mut replacement = connect(&host);
    let mut msg = full();
    msg["leaseSession"] = json!("s");
    msg["slotSession"] = json!("s");
    msg["leaseId"] = first["leaseId"].clone();
    msg["slotsHeld"] = json!([]);
    msg["held"] = json!([2, 999]);
    let (greeting, _) = hello(&mut host, &mut replacement, msg);
    assert_eq!(greeting["leaseId"], first["leaseId"]);
    assert_eq!(
        host.service()
            .resources
            .leases
            .held_anchors()
            .collect::<Vec<_>>(),
        [2]
    );
    assert!(host.retire_anchors(Default::default()).is_empty());
    send(&mut replacement, &json!({"type":"pose","held":[]}));
    until(&mut host, |f| f.requests == 2);
    assert_eq!(host.retire_anchors([2].into()), [1, 3]);
    assert_eq!(host.retire_anchors(Default::default()), [2]);
    assert!(!host.service().resources.anchors.needs_retry());
}

#[test]
fn map_preparation_replies_without_a_terrain_job_and_pins_until_commit() {
    let mut host = server();
    let anchors = &mut host.service_mut().resources.anchors;
    let (id, _) = anchors
        .begin(earth_world::terrain::anchor::Anchor::new(
            0., 0., 64, 16, 1024.,
        ))
        .unwrap();
    assert!(anchors.publish(id));
    let mut a = connect(&host);
    hello(&mut host, &mut a, full());
    send(&mut a, &json!({"type":"commit_anchor","anchorId":id}));
    send(
        &mut a,
        &json!({"type":"prepare_anchor","purpose":"view","requestId":4,"lat":92.,"lon":1.0}),
    );
    until(&mut host, |f| f.requests == 2);
    let read = |sock: &mut TcpStream| {
        String::from_utf8(frame::read_frame(sock).unwrap().unwrap()).unwrap()
    };
    assert_eq!(
        read(&mut a),
        r#"{"type":"anchor_progress","requestId":4,"stage":"preparing","elapsed":0.0}"#
    );
    assert_eq!(
        read(&mut a),
        r#"{"type":"anchor_error","requestId":4,"error":"invalid lat/lon/cx/cy"}"#
    );
    send(
        &mut a,
        &json!({"type":"prepare_anchor","purpose":"view","requestId":5,"lat":45.,"lon":181.0}),
    );
    until(&mut host, |f| f.requests == 3);
    assert_eq!(
        read(&mut a),
        r#"{"type":"anchor_progress","requestId":5,"stage":"preparing","elapsed":0.0}"#
    );
    assert_eq!(
        read(&mut a),
        r#"{"type":"anchor_ready","requestId":5,"anchorId":2,"lat":45.0,"lon":-179.0,"groundZ":null,"floorZ":null,"terrain":null,"provisional":false,"view":true}"#
    );
    host.service_mut().resources.anchors.due(3);
    assert!(host.retire_anchors(Default::default()).is_empty());
    send(&mut a, &json!({"type":"commit_anchor","anchorId":2}));
    until(&mut host, |f| f.requests == 4);
    assert_eq!(host.retire_anchors(Default::default()), [1]);
}

#[test]
fn provisional_files_stay_leased_through_commit_and_stale_builds_cannot_publish() {
    use earth_world_host::{elevation::mirror::terrain::Cache, world::revision::Session};
    use std::fs;
    let root = std::env::temp_dir().join(format!("earth-first-wire-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let dir = root.join("game/temp/beamngEarth/s");
    fs::create_dir_all(&dir).unwrap();
    let session = Session::new(&dir).unwrap();
    let body = earth_float_cache::pack(&vec![1500.; 512 * 512], 1).unwrap();
    for zoom in [10, 15] {
        let mid = 1 << (zoom - 1);
        for x in [mid - 1, mid] {
            let folder = root.join(format!("{zoom}/{x}"));
            fs::create_dir_all(&folder).unwrap();
            for y in [mid - 1, mid] {
                fs::write(folder.join(format!("{y}.f32z")), &body).unwrap();
            }
        }
    }
    let mut host = server();
    host.service_mut().backend.info.sea = false;
    let mut socket = connect(&host);
    let mut greeting = full();
    greeting["terrainFiles"] = json!(1);
    greeting["version"] = json!("1.11.6-beta");
    let (welcome, _) = hello(&mut host, &mut socket, greeting);
    let token = welcome["leaseId"].as_str().unwrap();
    let recv = |s: &mut TcpStream| -> Value {
        serde_json::from_slice(&frame::read_frame(s).unwrap().unwrap()).unwrap()
    };
    for request in 1..=3 {
        send(
            &mut socket,
            &json!({"type":"prepare_anchor","requestId":request,"lat":0.,"lon":0.}),
        );
        until(&mut host, |f| f.requests == request);
        assert_eq!(recv(&mut socket)["type"], "anchor_progress");
        if request == 1 {
            let job = host.service_mut().backend.first.pop().unwrap();
            assert!(matches!(
                host.finish_raw_first(Box::new(job.cancel()), None),
                Ok(None)
            ));
            assert_eq!(recv(&mut socket)["type"], "anchor_error");
        }
    }
    let job = host.service_mut().backend.first.pop().unwrap();
    let stale = host.service_mut().backend.first.pop().unwrap();
    let cache = Cache {
        root: &root,
        now: 0.,
        budget_mib: 4,
    };
    let ready = std::thread::scope(|scope| {
        let worker = scope.spawn(|| job.build(&cache, &session, || false));
        // A second session can negotiate while the first one builds.
        let mut other = connect(&host);
        hello(&mut host, &mut other, full());
        worker.join().unwrap()
    });
    assert!(ready.error().is_none());
    let committed = host
        .finish_raw_first(Box::new(ready), Some(0))
        .ok()
        .flatten()
        .unwrap();
    assert_eq!((committed.aid, committed.center), (3, (0., 0.)));
    let msg = recv(&mut socket);
    assert_eq!(msg["requestId"], 3);
    assert_eq!(msg["groundZ"], 1500.);
    assert_eq!(msg["terrain"]["terrainTicket"], 1);
    assert_eq!(msg["terrain"]["ter"], "/temp/beamngEarth/s/hm_3_0_0_0.ter");
    let delayed = stale.build(&cache, &session, || false);
    assert!(matches!(
        host.finish_raw_first(Box::new(delayed), None),
        Ok(None)
    ));
    assert!(host.service().resources.anchors.get(2).is_none());
    assert_eq!(host.service().backend.removed.len(), 2);
    assert!(host
        .service()
        .backend
        .removed
        .iter()
        .all(|p| p.contains("hm_2_")));
    send(&mut socket, &json!({"type":"commit_anchor","anchorId":3}));
    until(&mut host, |f| f.requests == 4);
    assert!(host.service().resources.terrain.holds(token));
    send(
        &mut socket,
        &json!({"type":"terrain_release","tickets":[1]}),
    );
    until(&mut host, |f| f.removed.len() == 4);
    assert!(!host.service().resources.terrain.holds(token));
    assert!(host.service().backend.removed[2..]
        .iter()
        .all(|p| p.contains("hm_3_")));
    fs::remove_dir_all(root).unwrap();
}

/// Four tiles at the origin for the survey (z10) and the block (z15).
fn origin_tiles(root: &std::path::Path, height: impl Fn(i32, i32) -> f32) {
    for zoom in [10, 15] {
        let mid = 1 << (zoom - 1);
        for x in [mid - 1, mid] {
            let folder = root.join(format!("{zoom}/{x}"));
            std::fs::create_dir_all(&folder).unwrap();
            for y in [mid - 1, mid] {
                let pixels: Vec<f32> = (0..512 * 512)
                    .map(|n| height((x - mid) * 512 + n % 512, (y - mid) * 512 + n / 512))
                    .collect();
                let body = earth_float_cache::pack(&pixels, 1).unwrap();
                std::fs::write(folder.join(format!("{y}.f32z")), body).unwrap();
            }
        }
    }
}

/// Submit the reserved join and return its reply. Fails if no worker answers.
fn build_first(
    host: &mut Host,
    pool: &mut earth_world_host::world::first_pool::Pool,
    socket: &mut TcpStream,
) -> Value {
    let job = host.service_mut().backend.first.pop().unwrap();
    assert!(pool.try_submit(job).is_ok());
    let start = Instant::now();
    let done = loop {
        if let Some(done) = pool.try_recv() {
            break done;
        }
        assert!(
            start.elapsed() < Duration::from_secs(10),
            "the build never came back"
        );
        std::thread::sleep(Duration::from_millis(5));
    };
    assert_eq!(pool.pending(), 0);
    assert!(host.finish_raw_first(done, None).is_ok());
    loop {
        let msg: Value =
            serde_json::from_slice(&frame::read_frame(socket).unwrap().unwrap()).unwrap();
        if msg["type"] != "anchor_progress" {
            return msg;
        }
    }
}

#[test]
fn a_panicking_build_answers_its_join_and_keeps_the_only_worker() {
    use earth_world_host::{
        elevation::mirror::Roots,
        world::{first_pool::Pool, revision::Session},
    };
    use std::{
        path::{Path, PathBuf},
        sync::{
            atomic::{AtomicBool, Ordering},
            Arc,
        },
    };
    // The first tile lookup fails as a bug in the terrain code would.
    #[derive(Clone)]
    struct Once(PathBuf, Arc<AtomicBool>);
    impl Roots for Once {
        fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
            assert!(self.1.swap(true, Ordering::Relaxed), "synthetic bug");
            &self.0
        }
    }
    let root = std::env::temp_dir().join(format!("earth-first-panic-{}", std::process::id()));
    origin_tiles(&root, |_, _| 1500.);
    let dir = root.join("game/temp/beamngEarth/s");
    std::fs::create_dir_all(&dir).unwrap();
    let session = Arc::new(Session::new(&dir).unwrap());
    let mut pool = Pool::new(session, Once(root.clone(), Arc::default()), 4, 1, 1).unwrap();
    let mut host = server();
    let mut socket = connect(&host);
    let mut greeting = full();
    greeting["terrainFiles"] = json!(1);
    greeting["version"] = json!("1.11.6-beta");
    host.service_mut().backend.info.sea = false;
    hello(&mut host, &mut socket, greeting);
    for (request, reply) in [(1, "anchor_error"), (2, "anchor_ready")] {
        send(
            &mut socket,
            &json!({"type":"prepare_anchor","requestId":request,"lat":0.,"lon":0.}),
        );
        until(&mut host, |f| f.requests == request);
        let msg = build_first(&mut host, &mut pool, &mut socket);
        assert_eq!(msg["type"], reply, "{msg}");
        assert_eq!(msg["requestId"], request);
    }
    drop(pool);
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn a_car_outside_the_first_block_gets_its_own_ground_height() {
    use earth_world_host::world::{first_pool::Pool, revision::Session};
    use std::sync::Arc;
    let root = std::env::temp_dir().join(format!("earth-first-place-{}", std::process::id()));
    origin_tiles(&root, |i, j| 300. + (i * j) as f32 / 1024.);
    let dir = root.join("game/temp/beamngEarth/s");
    std::fs::create_dir_all(&dir).unwrap();
    let session = Arc::new(Session::new(&dir).unwrap());
    let mut pool = Pool::new(session, root.clone(), 4, 1, 1).unwrap();
    let mut host = server();
    host.service_mut().backend.info.sea = false;
    let mut socket = connect(&host);
    let mut greeting = full();
    greeting["terrainFiles"] = json!(1);
    greeting["version"] = json!("1.11.6-beta");
    hello(&mut host, &mut socket, greeting);
    // The block covers 512 m each way. The heights are ground_z_at of the
    // Python server on the same tiles. No tile reaches the last place: its
    // join fails there too, rather than setting the car down at 0 m.
    for (request, place, ground) in [
        (1, (700., -600.), Some(372.037)),
        (2, (700.5, 0.), Some(299.819)),
        (3, (5000., 0.), None),
    ] {
        send(
            &mut socket,
            &json!({"type":"prepare_anchor","requestId":request,"lat":0.,"lon":0.,
                "px":place.0,"py":place.1}),
        );
        until(&mut host, |f| f.requests == request);
        let msg = build_first(&mut host, &mut pool, &mut socket);
        assert_eq!(msg["requestId"], request);
        if let Some(z) = ground {
            assert_eq!(msg["type"], "anchor_ready", "{msg}");
            assert_eq!(msg["groundZ"], z);
            assert_eq!((&msg["px"], &msg["py"]), (&json!(place.0), &json!(place.1)));
            assert_eq!(msg["terrain"]["cx"], 0.);
        } else {
            assert_eq!(msg["type"], "anchor_error", "{msg}");
        }
    }
    drop(pool);
    std::fs::remove_dir_all(root).unwrap();
}

#[path = "jobs/setup.rs"]
#[allow(dead_code)]
mod setup;

/// The files of a worker's block belong to the game that got it, and to nobody after a failure.
#[test]
fn a_worker_block_goes_to_one_game_and_leaves_with_it() {
    use earth_world_host::{
        elevation::mirror::Roots,
        world::{first_pool::Pool, revision::Session},
    };
    use std::{
        fs,
        path::{Path, PathBuf},
        sync::{
            atomic::{AtomicBool, Ordering},
            Arc,
        },
    };
    struct Faulty(PathBuf, Arc<AtomicBool>);
    impl Roots for Faulty {
        fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
            assert!(!self.1.load(Ordering::Relaxed), "synthetic bug");
            &self.0
        }
    }
    let root = std::env::temp_dir().join(format!("earth-first-worker-{}", std::process::id()));
    origin_tiles(&root, |i, j| 300. + (i * j) as f32 / 1024.);
    let dir = root.join("game/temp/beamngEarth/s1");
    fs::create_dir_all(&dir).unwrap();
    // The words at even places are for the survey of each anchor.
    let words = r#"{"jobs":["good","away","good","away"]}"#;
    fs::write(root.join("plan.json"), words).unwrap();
    let written = || fs::read_dir(&dir).unwrap().count();
    let bug = Arc::new(AtomicBool::new(false));
    let settings = setup::settings(&root, Path::new(env!("CARGO_BIN_EXE_fake-job-worker")));
    let session = Arc::new(Session::new(&dir).unwrap());
    let mirror = Faulty(root.clone(), bug.clone());
    let (mut pool, started) = Pool::with_worker(session, mirror, 4, settings, 2).unwrap();
    started.recv().unwrap().unwrap();
    let mut host = server();
    host.service_mut().backend.info.sea = false;
    let mut socket = connect(&host);
    let mut greeting = full();
    greeting["terrainFiles"] = json!(1);
    greeting["version"] = json!("1.11.6-beta");
    hello(&mut host, &mut socket, greeting);
    let mut join = |host: &mut Host, request: usize| {
        send(
            &mut socket,
            &json!({"type":"prepare_anchor","requestId":request,"lat":0.,"lon":0.,
                "px":700.,"py":-600.}),
        );
        until(host, |f| f.requests == request);
        build_first(host, &mut pool, &mut socket)
    };
    // The car is not on the block: its ground comes from the mirror, as with a native block.
    let msg = join(&mut host, 1);
    assert_eq!(
        (&msg["groundZ"], &msg["provisional"]),
        (&json!(372.037), &json!(false))
    );
    // The step the worker chose for this block, not the one of the anchor.
    assert_eq!(
        (&msg["terrain"]["q"], &msg["terrain"]["maxHeight"]),
        (&json!(1. / 64.), &json!(1024.))
    );
    assert_eq!((written(), host.service().backend.removed.len()), (22, 0));
    // A bug after the block was built: the files go back to the host, and the worker goes on.
    bug.store(true, Ordering::Relaxed);
    assert_eq!(join(&mut host, 2)["type"], "anchor_error");
    let removed = std::mem::take(&mut host.service_mut().backend.removed);
    assert_eq!((written(), removed.len()), (44, 23));
    assert!(removed
        .iter()
        .all(|p| p.contains("hm_2_0_0_1") && Path::new(p).parent() == Some(&dir)));
    assert_eq!(join(&mut host, 3)["type"], "anchor_ready");
    // The game is gone and never says so. All files of its two blocks go, the masks too.
    drop(socket);
    until(&mut host, |f| !f.closed.is_empty());
    let late = Instant::now() + Duration::from_secs(901);
    let check = host.service().game_check(late);
    assert!(host.service().backend.removed.is_empty());
    let _ = host.begin_sweep(late, Some(check));
    let removed = &host.service().backend.removed;
    assert_eq!(removed.len(), 46);
    for path in removed.iter().filter(|p| Path::new(p).exists()) {
        fs::remove_file(path).unwrap();
    }
    assert_eq!(written(), 22);
    drop(pool);
    fs::remove_dir_all(root).unwrap();
}

fn read_weather(s: &mut Host, sock: &mut TcpStream) -> Value {
    let start = Instant::now();
    sock.set_nonblocking(true).unwrap();
    loop {
        s.poll(Duration::from_millis(5));
        s.finish_weather();
        match sock.peek(&mut [0]) {
            Ok(1) => break,
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
            other => panic!("unexpected weather read {other:?}"),
        }
        assert!(start.elapsed() < Duration::from_secs(5));
    }
    sock.set_nonblocking(false).unwrap();
    serde_json::from_slice(&frame::read_frame(sock).unwrap().unwrap()).unwrap()
}

#[test]
fn one_weather_request_serves_nearby_drivers_without_blocking_hello() {
    use std::sync::mpsc;
    let mut s = server();
    let (called, calls) = mpsc::channel();
    let (release, gate) = mpsc::channel();
    let mut first = true;
    s.enable_weather(move |lat, lon| {
        called.send((lat, lon)).unwrap();
        if std::mem::take(&mut first) {
            gate.recv_timeout(Duration::from_secs(8)).unwrap();
        }
        Ok(json!({"current":{"time":3600,"interval":900,"temperature_2m":17.0,"rain":0.5,"weather_code":61}}))
    }).unwrap();
    assert!(s.enable_weather(|_, _| unreachable!()).is_err());
    let mut a = connect(&s);
    let mut b = connect(&s);
    let mut c = connect(&s);
    hello(&mut s, &mut a, full());
    hello(&mut s, &mut b, full());
    send(&mut a, &json!({"type":"pose","lat":true,"lon":0}));
    send(&mut a, &json!({"type":"pose","lat":0,"lon":181}));
    let slot = || std::time::UNIX_EPOCH.elapsed().unwrap().as_secs() / 900;
    let start = slot();
    send(&mut a, &json!({"type":"pose","lat":1.001,"lon":2.001}));
    until(&mut s, |f| f.requests == 3);
    assert_eq!(
        calls.recv_timeout(Duration::from_secs(5)).unwrap(),
        (1., 2.)
    );
    send(&mut b, &json!({"type":"pose","lat":1.,"lon":2.}));
    until(&mut s, |f| f.requests == 4);
    assert_eq!(hello(&mut s, &mut c, full()).0["type"], "hello");
    release.send(()).unwrap();
    let weather = read_weather(&mut s, &mut a);
    assert_eq!(weather["type"], "weather");
    assert_eq!(weather["tempC"], 17.);
    assert_eq!(weather["lat"], 1.);
    assert_eq!(read_weather(&mut s, &mut b), weather);
    hello(&mut s, &mut a, full());
    assert_eq!(read_weather(&mut s, &mut a), weather);
    // A new driver sees its greeting first, then a cache hit after its pose.
    hello(&mut s, &mut c, full());
    send(&mut c, &json!({"type":"pose","lat":1.,"lon":2.}));
    assert_eq!(read_weather(&mut s, &mut c), weather);
    if start == slot() {
        assert!(calls.try_recv().is_err());
    }
}

#[test]
fn unload_discards_a_late_forecast_and_does_not_replay_it() {
    use std::sync::mpsc;
    let mut s = server();
    let (called, calls) = mpsc::channel();
    let (release, gate) = mpsc::channel();
    s.enable_weather(move |lat, _| {
        called.send(lat).unwrap();
        if lat == 1. {
            gate.recv_timeout(Duration::from_secs(8)).unwrap();
        }
        Ok(json!({"current":{"time":3600}}))
    })
    .unwrap();
    let mut a = connect(&s);
    let mut b = connect(&s);
    let mut info = full();
    info["terrainFiles"] = json!(1);
    hello(&mut s, &mut a, info);
    send(&mut a, &json!({"type":"pose","lat":1,"lon":2}));
    until(&mut s, |f| f.requests == 1);
    assert_eq!(calls.recv_timeout(Duration::from_secs(5)).unwrap(), 1.);
    send(&mut a, &json!({"type":"terrain_release","unloaded":true}));
    send(&mut a, &json!({"type":"pose","lat":3,"lon":2}));
    until(&mut s, |f| f.requests == 2);
    release.send(()).unwrap();
    send(&mut b, &json!({"type":"pose","lat":4,"lon":2}));
    assert_eq!(read_weather(&mut s, &mut b)["lat"], 4.);
    assert_eq!(calls.recv_timeout(Duration::from_secs(5)).unwrap(), 4.);
    for _ in 0..2 {
        assert_eq!(hello(&mut s, &mut a, full()).0["type"], "hello");
    }
}

#[test]
fn wet_roads_drop_the_old_anchor_even_during_a_slow_request() {
    use std::sync::mpsc;
    let mut host = server();
    let (report, calls) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let mut wet = earth_world_host::weather::wet::Wet::default();
    let sender=host.enable_weather_and_roads(
        |_,_| Ok(json!({"current":{"time":3600,"temperature_2m":15}})),
        move |job|wet.get(job,||3600.,|_,_|2,|lat,lon,past,ahead|{
            report.send((lat,lon,past,ahead)).unwrap();
            if lat==0. {wait.recv_timeout(Duration::from_secs(5)).unwrap();}
            Ok(json!({"hourly":{"time":[0,3600],"temperature_2m":[2,4],"precipitation":[0,4]},"elevation":15}))
        })
    ).unwrap();
    host.service_mut().backend.wet = Some(sender);
    let anchors = &mut host.service_mut().resources.anchors;
    for lat in [0., 1.] {
        let (id, _) = anchors
            .begin(earth_world::terrain::anchor::Anchor::new(
                lat, 0., 32, 16, 1024.,
            ))
            .unwrap();
        assert!(anchors.publish(id));
    }
    let mut a = connect(&host);
    hello(&mut host, &mut a, full());
    send(&mut a, &json!({"type":"commit_anchor","anchorId":1}));
    send(&mut a, &json!({"type":"pose","anchorId":1,"z":103}));
    until(&mut host, |f| f.requests == 2);
    assert_eq!(
        calls.recv_timeout(Duration::from_secs(5)).unwrap(),
        (0., 0., 24, 7)
    );
    let mut b = connect(&host);
    hello(&mut host, &mut b, full());
    send(&mut a, &json!({"type":"commit_anchor","anchorId":2}));
    send(&mut a, &json!({"type":"pose","anchorId":2,"z":122}));
    until(&mut host, |f| f.requests == 4);
    release.send(()).unwrap();
    let msg = read_weather(&mut host, &mut a);
    assert_eq!(msg["type"], "snowstate");
    assert_eq!(msg["lat"], 1.);
    assert_eq!(msg["elevM"], 120);
    assert_eq!(msg["winter"], false);
    assert_eq!(
        calls.recv_timeout(Duration::from_secs(5)).unwrap(),
        (1., 0., 24, 7)
    );
    send(&mut b, &json!({"type":"commit_anchor","anchorId":2}));
    send(
        &mut b,
        &json!({"type":"pose","anchorId":2,"z":234,"lat":1.,"lon":0.}),
    );
    assert_eq!(read_weather(&mut host, &mut b)["type"], "weather");
    assert_eq!(read_weather(&mut host, &mut b)["elevM"], 230);
    assert!(calls.try_recv().is_err());
    hello(&mut host, &mut a, full());
    assert_eq!(read_weather(&mut host, &mut a), msg);
}

#[test]
fn private_winter_precedes_shared_cover_and_teleport_clears_both_peers() {
    use earth_world_host::weather::present;
    let mut host = server();
    let roads = host
        .enable_weather_and_winter(
            |_, _| panic!("no current weather coordinates"),
            |job, banks| {
                let (lat, lon) = job.pose.point;
                if lat > 0.5 {
                    return Err(300.);
                }
                present::preset_message("heavy", lat, lon, job.previous_bin, Some(banks), true)
                    .map_err(|_| 0.)
            },
            true,
            |cell| {
                assert_eq!(cell, (0., 0.));
                Some(750)
            },
        )
        .unwrap();
    host.service_mut().backend.wet = Some(roads);
    let anchors = &mut host.service_mut().resources.anchors;
    for lat in [0., 1.] {
        let (id, _) = anchors
            .begin(earth_world::terrain::anchor::Anchor::new(
                lat, 0., 32, 16, 1024.,
            ))
            .unwrap();
        assert!(anchors.publish(id));
    }
    let mut a = connect(&host);
    let mut b = connect(&host);
    hello(&mut host, &mut a, full());
    hello(&mut host, &mut b, full());
    send(&mut a, &json!({"type":"commit_anchor","anchorId":1}));
    send(&mut a, &json!({"type":"pose","anchorId":1,"z":125}));
    let state = read_weather(&mut host, &mut a);
    assert_eq!(state["type"], "snowstate");
    let view = read_weather(&mut host, &mut a);
    assert_eq!(view["type"], "snow");
    assert!(view["snow"]["cover"].as_u64().unwrap() > 0);
    assert_eq!(read_weather(&mut host, &mut b), view);
    assert!(host
        .winter_state()
        .unwrap()
        .rows()
        .unwrap()
        .iter()
        .all(|row| row[0] <= 950));
    // Another private state with unchanged shared bands.
    send(&mut a, &json!({"type":"pose","anchorId":1,"z":175}));
    assert_eq!(read_weather(&mut host, &mut a), state);
    assert_eq!(hello(&mut host, &mut b, full()).0["type"], "hello");
    assert_eq!(hello(&mut host, &mut a, full()).0["type"], "hello");
    assert_eq!(read_weather(&mut host, &mut a), state);
    send(&mut a, &json!({"type":"commit_anchor","anchorId":2}));
    send(&mut a, &json!({"type":"pose","anchorId":2,"z":175}));
    let clear = json!({"type":"snow","snow":{"mode":"real","cover":0,"depth":0}});
    assert_eq!(read_weather(&mut host, &mut a), clear);
    assert_eq!(read_weather(&mut host, &mut b), clear);
    assert_eq!(host.winter_state().unwrap().banks(), [-1; 5]);
    assert!(host.winter_state().unwrap().view().is_none());
    for _ in 0..2 {
        assert_eq!(hello(&mut host, &mut a, full()).0["type"], "hello");
    }
}

#[cfg(feature = "snowpack-reader")]
#[test]
fn local_pack_does_not_wait_on_the_current_weather_provider() {
    use earth_world_host::{
        pack::{selection::Pin, Pack},
        snowpack,
    };
    use std::sync::mpsc;
    let mut host = server();
    let (_, _, _, manifest, index) = snowpack::sample_build(1, 1).unwrap();
    let pin = Pin::reopen(&index, |_| Some(manifest)).unwrap();
    let pack = Pack::from_pin(Default::default(), pin);
    let (started, waiting) = mpsc::channel();
    let (release, block) = mpsc::channel();
    let provider = move |_: f64, _: f64| {
        started.send(()).unwrap();
        block.recv_timeout(Duration::from_secs(6)).map_err(|_| 0.)?;
        Ok(json!({"current":{"time":3600,"temperature_2m":15}}))
    };
    let roads = host
        .enable_snowpack(Some(Box::new(provider)), pack, true, true)
        .unwrap();
    host.service_mut().backend.wet = Some(roads);
    let anchors = &mut host.service_mut().resources.anchors;
    let (id, _) = anchors
        .begin(earth_world::terrain::anchor::Anchor::new(
            0., 0., 32, 16, 1024.,
        ))
        .unwrap();
    assert!(anchors.publish(id));
    let mut a = connect(&host);
    hello(&mut host, &mut a, full());
    send(&mut a, &json!({"type":"commit_anchor","anchorId":id}));
    send(
        &mut a,
        &json!({"type":"pose","anchorId":id,"lat":0.,"lon":0.,"z":125}),
    );
    until(&mut host, |f| f.requests == 2);
    waiting.recv_timeout(Duration::from_secs(5)).unwrap();
    let state = read_weather(&mut host, &mut a);
    assert_eq!(state["src"], "pack");
    assert_eq!(state["t"], 0);
    assert_eq!(read_weather(&mut host, &mut a)["type"], "snow");
    release.send(()).unwrap();
    assert_eq!(read_weather(&mut host, &mut a)["type"], "weather");
}

/// Ground questions with one place. North of 0.05 degrees a pack is missing, and
/// the tile host hangs until its door opens.
struct Stuck {
    host: Host,
    door: std::sync::Arc<std::sync::atomic::AtomicBool>,
    waits: std::sync::Arc<std::sync::atomic::AtomicUsize>,
}

impl Stuck {
    fn new(threads: usize) -> Self {
        use earth_world_host::elevation::{
            aside::Aside,
            mirror::{Key, Refused, Supply},
        };
        use std::sync::{atomic::*, Arc};
        struct Hangs(Arc<AtomicBool>, Arc<AtomicUsize>);
        impl Supply for Hangs {
            fn unlisted(&self, _: Key) -> bool {
                false
            }
            fn prepare(&self, _: &[Key], _: bool, end: &dyn Fn() -> bool) -> Result<(), Refused> {
                self.1.fetch_add(1, Ordering::SeqCst);
                while !self.0.load(Ordering::SeqCst) {
                    if end() {
                        self.1.fetch_sub(1, Ordering::SeqCst);
                        return Err(Refused::Cancelled);
                    }
                    std::thread::sleep(Duration::from_millis(1));
                }
                Ok(())
            }
            fn blocked(&self, _: Key) {}
        }
        let (door, waits) = (Arc::<AtomicBool>::default(), Arc::default());
        let aside = Aside::new(Arc::new(Hangs(door.clone(), Arc::clone(&waits))), 1);
        let mut host = server();
        let anchor = |_: &World<Fixture>, _: &Client, key: u64| {
            (key < 3).then(|| (earth_world::geodesy::Frame::new(0., 180., 0.), 10))
        };
        let sample = move |_, lat: &[f64], _: &[f64], cancel: &dyn Fn() -> bool| {
            let _place = aside.place();
            if lat[0] > 0.05 && aside.prepare(&[], false, cancel).is_err() {
                return Err("DemUnavailable");
            }
            Ok(vec![20.; lat.len()])
        };
        host.enable_ground(threads, anchor, sample).unwrap();
        Self { host, door, waits }
    }

    /// Ask, and wait until these are all that wait for the host.
    fn far(&mut self, sock: &mut TcpStream, anchor: u32, ids: std::ops::Range<u32>, waits: usize) {
        for id in ids {
            ask(sock, anchor, id, 9000);
        }
        let start = Instant::now();
        while self.waits.load(std::sync::atomic::Ordering::SeqCst) != waits {
            assert!(start.elapsed() < Duration::from_secs(10));
            self.host.poll(Duration::from_millis(5));
        }
    }

    /// The numbers of the next answers, and how many heights they have.
    fn answers(&mut self, sock: &mut TcpStream, count: usize) -> Vec<(u64, usize)> {
        let start = Instant::now();
        let mut out = Vec::new();
        while out.len() < count {
            sock.set_nonblocking(true).unwrap();
            let there = sock.peek(&mut [0; 1]).is_ok();
            sock.set_nonblocking(false).unwrap();
            if there {
                let bytes = frame::read_frame(sock).unwrap().unwrap();
                let msg: Value = serde_json::from_slice(&bytes).unwrap();
                let heights = msg["z"].as_array().unwrap();
                assert!(heights.iter().all(|z| z.as_f64().is_some()));
                out.push((msg["id"].as_u64().unwrap(), heights.len()));
            } else {
                assert!(start.elapsed() < Duration::from_secs(10), "{out:?}");
                self.host.poll(Duration::from_millis(5));
            }
        }
        out
    }
}

fn ask(sock: &mut TcpStream, anchor: u32, id: u32, north: u32) {
    let msg = json!({"type":"ground","anchorId":anchor,"pts":[0,north],"id":id});
    send(sock, &msg);
}

#[test]
fn far_questions_that_wait_hold_up_nobody_and_all_get_their_answer() {
    let mut s = Stuck::new(17);
    let (mut a, mut b) = (connect(&s.host), connect(&s.host));
    s.far(&mut a, 1, 0..3, 3);
    s.far(&mut b, 1, 0..4, 7);
    // Near questions of the same and of another player overtake them.
    let start = Instant::now();
    ask(&mut a, 1, 3, 0);
    send(&mut a, &json!({"type":"test_marker"}));
    assert_eq!(s.answers(&mut a, 1), [(3, 1)]);
    until(&mut s.host, |f| f.requests == 1);
    let mut c = connect(&s.host);
    ask(&mut c, 1, 9, 0);
    assert_eq!(s.answers(&mut c, 1), [(9, 1)]);
    assert!(start.elapsed() < Duration::from_secs(2));
    // The packs come: one right answer for each of the others.
    s.door.store(true, std::sync::atomic::Ordering::SeqCst);
    ask(&mut a, 1, 4, 9000);
    let mut all = s.answers(&mut a, 4);
    all.sort();
    assert_eq!(all, [(0, 1), (1, 1), (2, 1), (4, 1)]);
    let mut all = s.answers(&mut b, 4);
    all.sort();
    assert_eq!(all, [(0, 1), (1, 1), (2, 1), (3, 1)]);
    ask(&mut a, 1, 5, 0);
    assert_eq!(s.answers(&mut a, 1), [(5, 1)], "no answer comes twice");
}

#[test]
fn a_fifth_question_ends_the_oldest_when_the_mod_has_given_it_up() {
    let mut s = Stuck::new(17);
    let mut a = connect(&s.host);
    let start = Instant::now();
    s.far(&mut a, 1, 0..4, 4);
    ask(&mut a, 1, 4, 9000);
    send(&mut a, &json!({"type":"test_marker"}));
    assert_eq!(s.answers(&mut a, 1), [(0, 0)]);
    assert!(start.elapsed() >= Duration::from_secs(5));
    until(&mut s.host, |f| f.requests == 1);
    // After a teleport nobody wants the old place's: they end at once.
    let start = Instant::now();
    for id in 5..9 {
        ask(&mut a, 2, id, 9000);
    }
    send(&mut a, &json!({"type":"test_marker"}));
    assert_eq!(s.answers(&mut a, 4), [(1, 0), (2, 0), (3, 0), (4, 0)]);
    until(&mut s.host, |f| f.requests == 2);
    assert!(start.elapsed() < Duration::from_secs(2));
    s.door.store(true, std::sync::atomic::Ordering::SeqCst);
    let mut all = s.answers(&mut a, 4);
    all.sort();
    assert_eq!(all, [(5, 1), (6, 1), (7, 1), (8, 1)]);
}

#[test]
fn waits_end_with_their_player_and_with_the_server() {
    let mut s = Stuck::new(17);
    let (mut a, mut b) = (connect(&s.host), connect(&s.host));
    s.far(&mut a, 1, 0..4, 4);
    s.far(&mut b, 1, 0..4, 8);
    // With a frame that is held back, too.
    ask(&mut a, 1, 4, 9000);
    drop(a);
    s.far(&mut b, 1, 0..0, 4);
    let start = Instant::now();
    s.host.shutdown();
    assert!(start.elapsed() < Duration::from_secs(1));
    assert_eq!(s.waits.load(std::sync::atomic::Ordering::SeqCst), 0);
}

#[test]
fn a_question_that_finds_no_worker_ends_no_other() {
    // As in a session without downloads, which has no thread beside its places.
    let mut s = Stuck::new(1);
    let mut a = connect(&s.host);
    s.far(&mut a, 1, 0..1, 1);
    ask(&mut a, 2, 1, 0);
    for _ in 0..20 {
        s.host.poll(Duration::from_millis(5));
    }
    s.door.store(true, std::sync::atomic::Ordering::SeqCst);
    assert_eq!(s.answers(&mut a, 2), [(0, 1), (1, 1)]);
}

mod waits {
    //! Teleports with one block worker. At 0 degrees north and east all tiles are
    //! on disk. Elsewhere the host hangs until its door opens, and brings 700 m.
    use super::*;
    use earth_world_host::{
        elevation::{
            aside::Aside,
            mirror::{Key, Refused, Roots, Supply},
        },
        world::{first_pool::Pool, revision::Session},
    };
    use std::{
        fs,
        path::{Path, PathBuf},
        sync::{atomic::*, Arc, Mutex},
    };

    /// North, east, and the car on its frame.
    type Place = (f64, f64, f64);
    const HERE: Place = (0., 0., 0.);

    struct Tiles {
        dir: PathBuf,
        open: AtomicBool,
        broken: AtomicBool,
        waits: AtomicUsize,
        brought: Mutex<Vec<Key>>,
        body: Mutex<Vec<u8>>,
    }

    impl Supply for Tiles {
        fn unlisted(&self, _: Key) -> bool {
            true
        }
        fn prepare(&self, keys: &[Key], _: bool, end: &dyn Fn() -> bool) -> Result<(), Refused> {
            assert!(!self.broken.load(Ordering::SeqCst), "a fault");
            self.waits.fetch_add(1, Ordering::SeqCst);
            while !self.open.load(Ordering::SeqCst) && !end() {
                std::thread::sleep(Duration::from_millis(1));
            }
            self.waits.fetch_sub(1, Ordering::SeqCst);
            if end() {
                return Err(Refused::Cancelled);
            }
            for &(zoom, x, y) in keys {
                self.brought.lock().unwrap().push((zoom, x, y));
                let folder = self.dir.join(format!("{zoom}/{x}"));
                fs::create_dir_all(&folder).unwrap();
                let body = self.body.lock().unwrap();
                fs::write(folder.join(format!("{y}.f32z")), &*body).unwrap();
            }
            Ok(())
        }
        fn blocked(&self, key: Key) {
            panic!("{key:?}");
        }
    }

    #[derive(Clone)]
    struct Folder(PathBuf, Arc<dyn Supply>);

    impl Roots for Folder {
        fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
            &self.0
        }
        fn raw_directory(&self, _: u32, _: i64, _: i64) -> Option<&Path> {
            Some(&self.0)
        }
        fn lidar12(&self, _: i64, _: i64) -> Option<bool> {
            Some(true)
        }
        fn survey_rounds(&self, _: i64, _: i64) -> Option<u8> {
            Some(0)
        }
        fn supply(&self) -> Option<&Arc<dyn Supply>> {
            Some(&self.1)
        }
    }

    struct Slow {
        host: Host,
        pool: Pool,
        tiles: Arc<Tiles>,
    }

    impl Drop for Slow {
        fn drop(&mut self) {
            self.pool.shutdown();
            let _ = fs::remove_dir_all(&self.tiles.dir);
        }
    }

    impl Slow {
        fn new(name: &str) -> Self {
            let name = format!("earth-first-{name}-{}", std::process::id());
            let root = std::env::temp_dir().join(name);
            origin_tiles(&root, |_, _| 1500.);
            let dir = root.join("game/temp/beamngEarth/s");
            fs::create_dir_all(&dir).unwrap();
            let session = Arc::new(Session::new(&dir).unwrap());
            let tiles = Arc::new(Tiles {
                dir: root.clone(),
                open: false.into(),
                broken: false.into(),
                waits: 0.into(),
                brought: Mutex::default(),
                body: Mutex::new(earth_float_cache::pack(&vec![700.; 512 * 512], 1).unwrap()),
            });
            // As with 16 GB of memory.
            let folder = Folder(root, tiles.clone());
            let pool = Pool::new(session, folder, 4, 1, 2).unwrap();
            let mut host = server();
            host.service_mut().backend.info.sea = false;
            pool.attach(&host).unwrap();
            Self { host, pool, tiles }
        }

        fn player(&mut self) -> TcpStream {
            let mut socket = connect(&self.host);
            let mut greeting = full();
            greeting["terrainFiles"] = json!(1);
            hello(&mut self.host, &mut socket, greeting);
            socket
        }

        fn go(&mut self, player: &mut TcpStream, request: u32, (lat, lon, px): Place) {
            let n = self.host.service().backend.requests + 1;
            let ask = json!({"type":"prepare_anchor","requestId":request,"lat":lat,"lon":lon,
                "px":px,"py":0});
            send(player, &ask);
            until(&mut self.host, |f| f.requests == n);
            let job = self.host.service_mut().backend.first.pop().unwrap();
            assert!(self.pool.can_submit(job.connection()));
            assert!(self.pool.try_submit(job).is_ok());
        }

        fn waiting(&self, count: usize) {
            let start = Instant::now();
            while self.tiles.waits.load(Ordering::SeqCst) != count {
                assert!(start.elapsed() < Duration::from_secs(10), "{count} waits");
                std::thread::sleep(Duration::from_millis(1));
            }
        }

        /// Take this many results, each of which wakes the server. True for each
        /// without an error.
        fn finish(&mut self, count: usize) -> Vec<bool> {
            let start = Instant::now();
            let mut out = vec![];
            while out.len() < count {
                if let Some(done) = self.pool.try_recv() {
                    out.push(done.error().is_none());
                    assert!(self.host.finish_raw_first(done, None).is_ok());
                } else {
                    self.host.poll(Duration::from_secs(9));
                }
                assert!(start.elapsed() < Duration::from_secs(8), "{out:?}");
            }
            out
        }
    }

    /// The next answer that is no progress.
    fn answer(player: &mut TcpStream) -> Value {
        loop {
            let bytes = frame::read_frame(player).unwrap().unwrap();
            let msg: Value = serde_json::from_slice(&bytes).unwrap();
            if msg["type"] != "anchor_progress" {
                return json!([msg["type"], msg["requestId"], msg["groundZ"]]);
            }
        }
    }

    #[test]
    fn a_block_that_waits_gives_its_worker_to_the_others() {
        let mut s = Slow::new("waits");
        let mut far: Vec<_> = (0..4).map(|_| s.player()).collect();
        let mut near = s.player();
        for (i, player) in far.iter_mut().enumerate() {
            let place = (0., 45. * i as f64 - 45.5, 12000.);
            s.go(player, 10 + i as u32, place);
            s.waiting(i + 1);
        }
        assert_eq!((s.pool.pending(), s.pool.busy()), (4, 0));
        for request in 1..4 {
            s.go(&mut near, request, HERE);
            assert_eq!(s.finish(1), [true]);
            assert_eq!(answer(&mut near), json!(["anchor_ready", request, 1500.]));
        }
        // One of them goes elsewhere. His old request has no answer, and the
        // capacity of two is full again.
        s.go(&mut far[0], 20, HERE);
        assert_eq!(s.finish(2).iter().filter(|&&good| good).count(), 1);
        assert_eq!(answer(&mut far[0]), json!(["anchor_ready", 20, 1500.]));
        s.waiting(3);
        assert!(s.tiles.brought.lock().unwrap().is_empty());
        s.tiles.open.store(true, Ordering::SeqCst);
        // Afterwards they count again.
        let start = Instant::now();
        while s.pool.busy() < 3 {
            assert!(start.elapsed() < Duration::from_secs(8));
        }
        // The ground under the cars, 12 km away on a round earth.
        assert_eq!(s.finish(3), [true; 3]);
        for (i, player) in far.iter_mut().enumerate().skip(1) {
            assert_eq!(answer(player), json!(["anchor_ready", 10 + i, 688.71]));
        }
        // No tile twice, and no block was written twice.
        let brought = s.tiles.brought.lock().unwrap().clone();
        let once: std::collections::HashSet<_> = brought.iter().collect();
        assert_eq!(once.len(), brought.len());
        let dir = s.tiles.dir.join("game/temp/beamngEarth/s");
        assert_eq!(fs::read_dir(dir).unwrap().count(), 2 * 7);
        assert!(s.pool.try_recv().is_none() && s.pool.pending() == 0);
    }

    #[test]
    fn only_some_can_wait_and_there_is_always_a_worker() {
        let mut s = Slow::new("many");
        let mut far: Vec<_> = (0..Aside::WAITING).map(|_| s.player()).collect();
        for (i, player) in far.iter_mut().enumerate() {
            s.go(player, 1, (0., 45., 0.));
            s.waiting(i + 1);
        }
        let mut last = s.player();
        s.go(&mut last, 1, (0., 45., 0.));
        assert_eq!(s.finish(1), [false]);
        assert_eq!(answer(&mut last)[0], "anchor_error");
        // Blocks that have their tiles come in the order of their requests.
        let mut near = [s.player(), s.player()];
        for _ in 0..5 {
            s.go(&mut near[0], 2, HERE);
            s.go(&mut near[1], 3, HERE);
            let first = std::iter::repeat_with(|| s.pool.try_recv()).find_map(|v| v);
            let first = first.unwrap();
            assert_eq!(first.connection(), Aside::WAITING as u64 + 2);
            assert!(s.host.finish_raw_first(first, None).is_ok());
            assert_eq!(s.finish(1), [true]);
        }
        // Who leaves, and the end of the server, are not held up either.
        let start = Instant::now();
        s.pool.cancel(1);
        assert_eq!(s.finish(1), [false]);
        s.go(&mut last, 4, (0., 45., 0.));
        s.waiting(Aside::WAITING);
        s.pool.shutdown();
        assert!(start.elapsed() < Duration::from_secs(1));
        s.finish(Aside::WAITING);
        assert_eq!((s.pool.pending(), s.pool.busy()), (0, 0));
    }

    #[test]
    fn a_tile_that_nobody_foresaw_has_a_wait_of_its_own() {
        let mut s = Slow::new("unforeseen");
        s.tiles.open.store(true, Ordering::SeqCst);
        let mut player = s.player();
        // Between two of the points of the survey is the corner of this tile.
        s.go(&mut player, 1, (68.04, 20.4, 0.));
        assert_eq!(s.finish(1), [true]);
        assert_eq!(answer(&mut player)[0], "anchor_ready");
        let brought = s.tiles.brought.lock().unwrap().split_off(0);
        assert_eq!(brought.last(), Some(&(10, 568, 244)));
        assert_eq!(brought.iter().filter(|key| key.0 == 10).count(), 11);
        // Those that come but cannot be read have no second wait. The first
        // that does not come ends the job.
        for (request, lon, length, tiles) in [(2, 45., 20, 8), (3, -45., 0, 1)] {
            s.tiles.body.lock().unwrap().truncate(length);
            s.go(&mut player, request, (0., lon, 0.));
            assert_eq!(s.finish(1), [false]);
            assert_eq!(answer(&mut player)[0], "anchor_error");
            assert_eq!(s.tiles.brought.lock().unwrap().split_off(0).len(), tiles);
        }
        // A fault during a wait costs only its job, not the place either.
        s.tiles.broken.store(true, Ordering::SeqCst);
        for request in 4..=4 + Aside::WAITING as u32 {
            s.go(&mut player, request, (0., 90., 0.));
            assert_eq!(s.finish(1), [false]);
            assert_eq!(answer(&mut player)[0], "anchor_error");
        }
        s.tiles.broken.store(false, Ordering::SeqCst);
        s.tiles.open.store(false, Ordering::SeqCst);
        s.go(&mut player, 30, (0., 90., 0.));
        s.waiting(1);
    }

    #[test]
    fn a_raw_job_ends_when_the_finished_block_has_answered_and_leaves_no_file() {
        use earth_world_host::world::pair::Rules;
        let mut s = Slow::new("raw");
        // Another builder, whose tiles come at once, for the finished block.
        let dir = s.tiles.dir.join("other");
        let tiles = Arc::new(Tiles {
            dir: dir.clone(),
            open: true.into(),
            broken: false.into(),
            waits: 0.into(),
            brought: Mutex::default(),
            body: Mutex::new(s.tiles.body.lock().unwrap().clone()),
        });
        let session = s.tiles.dir.join("game/temp/beamngEarth/other");
        fs::create_dir_all(&session).unwrap();
        let session = Arc::new(Session::new(&session).unwrap());
        let mut other = Pool::new(session, Folder(dir, tiles), 4, 1, 2).unwrap();
        let mut player = s.player();
        for request in 1..4 {
            let both = request == 3;
            s.tiles.open.store(both, Ordering::SeqCst);
            let ask = json!({"type":"prepare_anchor","requestId":request,"lat":0,"lon":45});
            send(&mut player, &ask);
            until(&mut s.host, |f| f.requests == request);
            let job = s.host.service_mut().backend.first.pop().unwrap();
            let rules = Rules::new(true, None, None).unwrap();
            let (finished, raw) = job.split(rules, Instant::now());
            assert!(s.pool.try_submit(raw.unwrap()).is_ok());
            let mut late = None;
            if both {
                late = std::iter::repeat_with(|| s.pool.try_recv()).find_map(|v| v);
            } else {
                s.waiting(1);
            }
            assert!(other.try_submit(finished).is_ok());
            let done = std::iter::repeat_with(|| other.try_recv()).find_map(|v| v);
            assert!(s.host.finish_raw_first(done.unwrap(), None).is_ok());
            assert_eq!(answer(&mut player)[0], "anchor_ready");
            assert!(s.host.service().backend.removed.is_empty());
            if let Some(raw) = late {
                // It was ready, too, but came second.
                assert!(raw.error().is_none() && s.host.finish_raw_first(raw, None).is_ok());
            } else {
                // The host of its tiles still hangs.
                assert_eq!(s.finish(1), [false]);
                s.waiting(0);
            }
        }
        // None had a second answer, and only the raw block lost its files.
        send(&mut player, &full());
        // (the wake of the last job can end one)
        for _ in 0..2 {
            s.host.poll(Duration::from_secs(1));
        }
        assert_eq!(answer(&mut player)[0], "hello");
        let removed = &s.host.service().backend.removed;
        assert!(removed.len() == 2 && removed.iter().all(|f| f.contains("hm_3_0_0_0")));
    }
}
