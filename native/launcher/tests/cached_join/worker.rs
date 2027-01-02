//! Whole sessions with BNGEARTH_JOB_WORKER: the real server and a small fake worker, no Python.
use super::*;
use std::process::Output;

const FAKE: &str = env!("CARGO_BIN_EXE_fake-session-worker");
/// The heightmap, the .ter and 20 masks of the fake worker.
const FILES: usize = 22;

struct Session {
    root: Scratch,
    server: Server,
    port: u16,
    sid: String,
}

/// The words tell the worker how to do its jobs. Each new anchor's survey takes one, too.
fn session(words: &[&str], more: &[&str]) -> Session {
    let root = fixture();
    plan(&root.0, json!({ "jobs": words }));
    let (server, port, sid) = configured_surface(&root.0, "on", |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .env("BNGEARTH_JOB_WORKER", program(&root.0))
            .env("BNGE_ROTATE_MB", "4000")
            .env("BNGE_PROVISIONAL", "0")
            .stderr(fs::File::create(root.0.join("log")).unwrap())
            .args(["--regional-poles", "off"])
            .args(more);
    });
    Session {
        root,
        server,
        port,
        sid,
    }
}

fn program(root: &Path) -> String {
    // (a test that was built on Linux for Windows knows its path without the drive)
    json!([std::path::absolute(FAKE).unwrap(), root]).to_string()
}

fn plan(root: &Path, plan: Value) {
    fs::write(root.join("plan.json"), plan.to_string()).unwrap();
}

fn wait(what: &str, limit: u64, mut done: impl FnMut() -> bool) {
    let start = Instant::now();
    while !done() {
        assert!(start.elapsed() < Duration::from_secs(limit), "{what}");
        thread::sleep(Duration::from_millis(10));
    }
}

fn go(player: &mut TcpStream, request: u32, lon: f64) {
    send(
        player,
        json!({"type":"prepare_anchor","requestId":request,"lat":0.0,"lon":lon}),
    );
    assert_eq!(receive(player, "anchor_progress")["requestId"], request);
}

impl Session {
    fn player(&self) -> TcpStream {
        let mut player = connect(self.port);
        hello(&mut player, &self.sid);
        player
    }

    fn files(&self) -> Vec<String> {
        let dir = self.root.0.join("game/temp/beamngEarth").join(&self.sid);
        let names = fs::read_dir(dir).unwrap().map(|e| e.unwrap().file_name());
        let mut names: Vec<_> = names.map(|n| n.into_string().unwrap()).collect();
        names.retain(|n| n.starts_with("hm_"));
        names.sort();
        names
    }

    fn seen(&self) -> Vec<Value> {
        let text = fs::read_to_string(self.root.0.join("seen")).unwrap_or_default();
        text.lines()
            .filter_map(|l| serde_json::from_str(l).ok())
            .collect()
    }

    /// Workers started and jobs begun so far.
    fn counts(&self) -> (u64, u64) {
        let count = |name| fs::metadata(self.root.0.join(name)).map_or(0, |m| m.len());
        (count("starts"), count("jobs"))
    }
}

#[test]
fn finished_blocks_of_a_worker_are_ticketed_and_released() {
    let words = ["good", "good", "short"];
    let mut s = session(&words, &["--max-ram-gb", "5", "--grading", "off"]);
    let mut player = connect(s.port);
    hello(&mut player, &s.sid);
    // As the Python server: the worker gets the wrapped longitude and the car's place.
    send(
        &mut player,
        json!({"type":"prepare_anchor","requestId":"a","lat":46.5,"lon":188.1,"px":3,"py":-4}),
    );
    receive(&mut player, "anchor_progress");
    let place = [46.5, (188.1f64 + 180.).rem_euclid(360.) - 180.];
    let block = |stem: &str, cx: f64, ticket: u32| {
        let at = |end: &str| format!("/temp/beamngEarth/{}/{stem}{end}", s.sid);
        json!({
            "cx": cx, "cy": 0.0, "heightmap": at(".png"), "size": 2048, "squareSize": 1.0,
            "zBase": 8.0, "maxHeight": 512.0, "q": 0.0078125,
            "layers": [at("_m0.png"), at("_m15.png"), at("_m4.png")],
            "materials": [["bngEarthGroundAsphalt", "ASPHALT_OLD"], ["beamngEarthDirt", "DIRT"],
                ["bngEarthGroundRock", "ROCK"]],
            "ter": at(".ter"), "terrainTicket": ticket,
        })
    };
    assert_eq!(
        receive(&mut player, "anchor_ready"),
        json!({"type": "anchor_ready", "requestId": "a", "anchorId": 1, "lat": place[0],
            "lon": place[1], "groundZ": 9.5, "floorZ": null, "terrain": block("hm_1_0_0_0", 0., 1),
            "provisional": false, "px": 3.0, "py": -4.0, "koppen": 0})
    );
    send(&mut player, json!({"type":"commit_anchor","anchorId":1}));
    send(
        &mut player,
        json!({"type":"prepare_terrain","requestId":2,"anchorId":1,"cx":512,"cy":0}),
    );
    let mut next = block("hm_1_512_0_1", 512., 2);
    let fields = next.as_object_mut().unwrap();
    fields.extend([
        ("type".into(), json!("terrain_ready")),
        ("requestId".into(), json!(2)),
        ("anchorId".into(), json!(1)),
    ]);
    assert_eq!(receive(&mut player, "terrain_ready"), next);
    assert_eq!(s.files().len(), 2 * FILES);
    // The second block lacks map data. The game gets it all the same, and the log says so.
    let log = fs::read_to_string(s.root.0.join("log")).unwrap();
    let short: Vec<_> = log.lines().filter(|l| l.contains("missing")).collect();
    assert!(
        short.len() == 1 && short[0].contains("(512.0, 0.0)"),
        "{log}"
    );

    let seen = s.seen();
    let (args, names) = (&seen[0]["start"], seen[0]["names"].as_array().unwrap());
    for (name, value) in [
        ("roads", json!(true)),
        ("grading", json!(false)),
        ("surface", json!(true)),
        ("offline", json!(true)),
        ("log_level", json!(20)),
        ("blockcache_mb", json!(2000)),
        ("app", json!(include_str!("../../../../VERSION").trim())),
    ] {
        assert_eq!(args[name], value, "{name}");
    }
    for (name, there) in [
        ("BNGE_MAX_RAM_GB", true),
        ("BNGE_NATIVE_THREADS", true),
        ("BNGE_PINNED_DEM", false),
        ("BNGEARTH_JOB_WORKER", false),
    ] {
        assert_eq!(names.contains(&json!(name)), there, "{name}");
    }
    // One survey for the anchor, then its two blocks.
    let jobs: Vec<_> = seen[1..].iter().map(|line| &line["job"]).collect();
    assert_eq!(
        jobs.iter().map(|j| &j["kind"]).collect::<Vec<_>>(),
        ["survey", "build", "build"]
    );
    assert_eq!(
        jobs[0]["args"],
        json!({"lat": place[0], "lon": place[1], "size": 2048})
    );
    assert_eq!(jobs[1]["args"]["ground_at"], json!([3.0, -4.0]));
    assert_eq!(
        (&jobs[2]["args"]["lon"], &jobs[2]["args"]["provisional"]),
        (&json!(place[1]), &json!(false))
    );

    // A ticket holds all files of its block, also the masks that the .ter does not use.
    send(&mut player, json!({"type":"terrain_release","tickets":[1]}));
    wait("files kept after the release", 5, || {
        s.files().len() <= FILES
    });
    assert_eq!(s.files().len(), FILES);
    assert!(s.files().iter().all(|n| n.starts_with("hm_1_512_0_1")));
    send(
        &mut player,
        json!({"type":"terrain_release","unloaded":true}),
    );
    wait("files kept after the unload", 5, || s.files().is_empty());
    stop(&mut s.server);
    let pid = &seen[0]["pid"];
    assert_eq!(s.seen().last().unwrap(), &json!({ "bye": pid }));
}

#[test]
fn a_player_can_hold_seventeen_blocks() {
    let mut s = session(&[], &[]);
    let mut player = s.player();
    go(&mut player, 0, 0.);
    receive(&mut player, "anchor_ready");
    send(&mut player, json!({"type":"commit_anchor","anchorId":1}));
    let ask = |player: &mut TcpStream, request: u32| {
        send(
            player,
            json!({"type":"prepare_terrain","requestId":request,"anchorId":1,"cx":0,"cy":0}),
        );
    };
    for request in 1..17 {
        ask(&mut player, request);
        assert_eq!(receive(&mut player, "terrain_ready")["requestId"], request);
    }
    assert_eq!(s.files().len(), 17 * FILES);
    ask(&mut player, 17);
    let error = receive(&mut player, "terrain_error");
    assert_eq!(error["error"], "terrain workers or file capacity busy");
    // One block less, and the next one comes.
    send(&mut player, json!({"type":"terrain_release","tickets":[1]}));
    wait("files kept", 5, || s.files().len() == 16 * FILES);
    ask(&mut player, 18);
    assert_eq!(receive(&mut player, "terrain_ready")["requestId"], 18);
    stop(&mut s.server);
}

#[test]
fn a_lost_worker_costs_the_player_at_most_one_error() {
    let words = ["good", "die", "good", "good", "die", "die"];
    let mut s = session(&words, &[]);
    let mut player = s.player();
    go(&mut player, 1, 0.);
    let ready = receive(&mut player, "anchor_ready");
    // The repeated job has new file names.
    let ter = ready["terrain"]["ter"].as_str().unwrap();
    assert!(ter.ends_with("/hm_1_0_0_1.ter"), "{ter}");
    assert_eq!((s.files().len(), s.counts()), (FILES, (2, 3)));
    // Two in a row. The game keeps the block it has.
    go(&mut player, 2, 1.);
    let error = json!({"type":"anchor_error","requestId":2,"stage":"preparing",
        "error":"first terrain unavailable"});
    assert_eq!(receive(&mut player, "anchor_error"), error);
    assert_eq!(s.files().len(), FILES);
    go(&mut player, 3, 0.);
    assert_eq!(receive(&mut player, "anchor_ready")["requestId"], 3);
    assert_eq!((s.files().len(), s.counts()), (2 * FILES, (4, 8)));
    stop(&mut s.server);
}

#[test]
fn a_new_teleport_ends_the_job_of_the_old_one() {
    // The worker gives the first block up when it reads that its anchor was left. It finishes the
    // second one all the same.
    let words = ["good", "left", "good", "slow", "good", "good", "slow"];
    let mut s = session(&words, &[]);
    let mut player = s.player();
    go(&mut player, 1, 0.);
    wait("no job", 10, || s.counts().1 == 2);
    go(&mut player, 2, 1.);
    wait("no job", 10, || s.counts().1 == 4);
    go(&mut player, 3, 2.);
    let ready = receive(&mut player, "anchor_ready");
    assert_eq!((&ready["requestId"], s.counts()), (&json!(3), (1, 6)));
    wait("files of a job that nobody wants", 5, || {
        s.files().len() == FILES
    });
    assert!(s.files().iter().all(|n| n.starts_with("hm_3_")));
    // The same for a player who leaves while the worker builds.
    send(&mut player, json!({"type":"commit_anchor","anchorId":3}));
    send(
        &mut player,
        json!({"type":"prepare_terrain","requestId":4,"anchorId":3,"cx":512,"cy":0}),
    );
    wait("no job", 10, || s.counts().1 == 7);
    drop(player);
    let mut other = s.player();
    go(&mut other, 1, 0.);
    receive(&mut other, "anchor_ready");
    let files = s.files();
    assert_eq!(files.len(), 2 * FILES);
    assert!(files.iter().all(|n| !n.starts_with("hm_3_512_")));
    stop(&mut s.server);
}

#[test]
fn a_stuck_worker_holds_neither_the_session_nor_its_end() {
    let mut s = session(&["good", "hang"], &[]);
    let mut player = s.player();
    go(&mut player, 1, 0.);
    wait("no job", 10, || s.counts().1 == 2);
    let start = Instant::now();
    let mut other = s.player();
    send(
        &mut other,
        json!({"type":"prepare_anchor","requestId":1,"lat":0.0,"lon":0.0}),
    );
    receive(&mut other, "anchor_progress");
    assert!(start.elapsed() < Duration::from_secs(2));
    // The first player looks for another place. The worker does not react: it gets ten seconds, for
    // others wait, and then a new one serves them all. The places left meanwhile cost no credit.
    go(&mut player, 2, 1.);
    go(&mut player, 3, 2.);
    thread::sleep(Duration::from_millis(500));
    go(&mut player, 4, 3.);
    assert_eq!(receive(&mut other, "anchor_ready")["requestId"], 1);
    assert_eq!(receive(&mut player, "anchor_ready")["requestId"], 4);
    assert!(start.elapsed() < TIMEOUT);
    assert_eq!((s.files().len(), s.counts().0), (2 * FILES, 2));
    // First come, first served.
    let seen = s.seen();
    let surveys = seen.iter().filter(|l| l["job"]["kind"] == "survey");
    let order: Vec<_> = surveys.map(|l| &l["job"]["args"]["lon"]).collect();
    assert_eq!(order, [0., 0., 3.]);
    let words = vec!["hang"; 40];
    plan(&s.root.0, json!({ "jobs": words }));
    // The running worker read the first plan. Its successor reads this one.
    let pid = s.seen().iter().rev().find_map(|l| l["pid"].as_u64());
    end(pid.unwrap() as u32);
    go(&mut player, 5, 4.);
    wait("no job", 30, || s.seen().last().unwrap()["word"] == "hang");
    let start = Instant::now();
    stop(&mut s.server);
    assert!(start.elapsed() < Duration::from_secs(10));
}

#[cfg(unix)]
fn end(pid: u32) {
    // SAFETY: the worker of this test's own server, which has not reaped it yet.
    assert_eq!(unsafe { libc::kill(pid as i32, libc::SIGKILL) }, 0);
}

#[cfg(windows)]
fn end(pid: u32) {
    type Handle = *mut std::ffi::c_void;
    #[link(name = "kernel32")]
    extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> Handle;
        fn TerminateProcess(process: Handle, code: u32) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
    }
    // SAFETY: only the checked handle of the worker of this test's own server.
    unsafe {
        let process = OpenProcess(0x0001, 0, pid);
        assert!(!process.is_null());
        assert_ne!(TerminateProcess(process, 9), 0);
        CloseHandle(process);
    }
}

#[test]
fn a_large_worker_is_replaced_after_its_answer() {
    let mut s = session(&["good", "large"], &[]);
    let mut player = s.player();
    go(&mut player, 1, 0.);
    receive(&mut player, "anchor_ready");
    wait("the worker was kept", 10, || s.counts().0 == 2);
    assert!(s.seen().iter().any(|line| line.get("bye").is_some()));
    go(&mut player, 2, 1.);
    assert_eq!(receive(&mut player, "anchor_ready")["requestId"], 2);
    stop(&mut s.server);
}

/// A start that must fail. The server prints why, and does not fall back to other terrain.
fn refused(root: &Path, configure: impl FnOnce(&mut Command)) -> Output {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_earth-launcher"));
    let args = "--server --port 0 --offline --imagery off --surface on --airports off \
        --near-visual terrain --regional-poles off";
    cmd.current_dir(root)
        .env_clear()
        .envs(["HOME", "USERPROFILE", "LOCALAPPDATA"].map(|name| (name, root)))
        .env("BNGE_PINNED_DEM", root.join("dem"))
        .env("BNGEARTH_JOB_WORKER", program(root))
        .args(args.split_whitespace())
        .args(["--user-dir".as_ref(), root.join("game").as_os_str()])
        .args(["--cache-dir".as_ref(), root.join("cache").as_os_str()])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    cmd.env("SystemRoot", env::var_os("SystemRoot").unwrap());
    configure(&mut cmd);
    let mut server = Server(cmd.spawn().unwrap());
    wait("the server runs", 30, || {
        server.0.try_wait().unwrap().is_some()
    });
    let (mut stdout, mut stderr) = (vec![], vec![]);
    let (out, err) = (server.0.stdout.take(), server.0.stderr.take());
    out.unwrap().read_to_end(&mut stdout).unwrap();
    err.unwrap().read_to_end(&mut stderr).unwrap();
    let status = server.0.wait().unwrap();
    Output {
        status,
        stdout,
        stderr,
    }
}

#[test]
fn a_wrong_option_or_program_ends_the_start() {
    let root = fixture();
    plan(&root.0, json!({"starts": ["refuse"]}));
    let missing = program(&root.0).replacen("fake-", "missing-", 1);
    let env = "BNGEARTH_JOB_WORKER";
    let cases: [(&str, &str, &[&str], &str); 11] = [
        (env, "", &[], "is not a JSON list"),
        (env, FAKE, &[], "is not a JSON list"),
        (env, "[]", &[], "absolute path to a program"),
        (env, r#"["python3"]"#, &[], "absolute path to a program"),
        (env, &missing, &[], "absolute path to a program"),
        ("BNGE_SLOPE_ONLY", "1", &[], "choose either BNGE_SLOPE_ONLY"),
        ("BNGE_WORLDCOVER", "1", &[], "choose either BNGE_WORLDCOVER"),
        ("BNGE_ROAD_RELEASE", "x", &[], "choose either BNGE_ROAD"),
        ("X", "", &["--airports", "on"], "needs --offline"),
        ("BNGE_GROUND_SQUARE", "2", &[], "one-metre grid"),
        // It starts, but it is no worker for this server.
        ("X", "", &[], "does not start"),
    ];
    for (i, (name, value, args, want)) in cases.into_iter().enumerate() {
        let out = refused(&root.0, |cmd| {
            cmd.env(name, value).args(args);
        });
        let text = String::from_utf8_lossy(&out.stderr);
        assert!(!out.status.success() && text.contains(want), "{i}: {text}");
        assert!(out.stdout.is_empty(), "{i}");
        assert_eq!(root.0.join("starts").exists(), i == 10, "{i}");
    }
}
