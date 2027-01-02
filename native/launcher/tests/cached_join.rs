//! Exercise the opt-in native process over loopback, with a prepared elevation
//! mirror and no game or remote providers.
#![cfg(feature = "cached-world")]
#![cfg(any(target_os = "linux", windows))]

use earth_transport::frame;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{BufRead, BufReader, Read, Write},
    net::{Ipv4Addr, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicUsize, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[cfg(feature = "elevation-http")]
#[path = "cached_join/fetch.rs"]
mod fetch;
#[path = "cached_join/messages.rs"]
mod messages;
#[path = "cached_join/raw.rs"]
mod raw;
#[path = "cached_join/worker.rs"]
mod worker;

const TIMEOUT: Duration = Duration::from_secs(30);

struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn fixture() -> Scratch {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let id = NEXT.fetch_add(1, Ordering::Relaxed);
    let root = env::temp_dir().join(format!("earth-join-{}-{nonce}-{id}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let scratch = Scratch(root);
    fs::create_dir(scratch.0.join("game")).unwrap();
    fs::create_dir(scratch.0.join("cache")).unwrap();
    let tile = earth_float_cache::pack(&vec![1500.; 512 * 512], 1).unwrap();
    for zoom in [10, 13, 14] {
        let mid = 1 << (zoom - 1);
        for x in [mid - 1, mid] {
            let dir = scratch.0.join(format!("dem/{zoom}/{x}"));
            fs::create_dir_all(&dir).unwrap();
            for y in [mid - 1, mid] {
                fs::write(dir.join(format!("{y}.f32z")), &tile).unwrap();
            }
        }
    }
    scratch
}

struct Server(Child);
impl Drop for Server {
    fn drop(&mut self) {
        // Reap the process even if a handshake or a file assertion panics.
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn launch(root: &Path) -> (Server, u16, String) {
    configured(root, |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.join("dem"));
    })
}

fn configured(root: &Path, configure: impl FnOnce(&mut Command)) -> (Server, u16, String) {
    configured_surface(root, "off", configure)
}

fn configured_surface(
    root: &Path,
    surface: &str,
    configure: impl FnOnce(&mut Command),
) -> (Server, u16, String) {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_earth-launcher"));
    cmd.current_dir(root)
        .env_clear()
        .env("HOME", root)
        .env("USERPROFILE", root)
        .env("LOCALAPPDATA", root)
        .env("BNE_DEM_ZOOM", "14")
        .env("BNE_TELEMETRY", "off")
        .args([
            "--server",
            "--port",
            "0",
            "--offline",
            "--imagery",
            "off",
            "--surface",
            surface,
            "--airports",
            "off",
            "--near-visual",
            "terrain",
            "--cells",
            "32",
            "--block",
            "2048",
            "--user-dir",
        ])
        .arg(root.join("game"))
        .arg("--cache-dir")
        .arg(root.join("cache"))
        .stdin(Stdio::null())
        .stdout(Stdio::piped());
    #[cfg(windows)]
    cmd.env("SystemRoot", env::var_os("SystemRoot").unwrap());
    configure(&mut cmd);
    spawn_ready(cmd)
}

/// Starts a program that a test may just have written. Linux refuses it as busy
/// while a child that another test's thread forked meanwhile still holds the
/// file open for writing, until that child runs its own program.
fn when_not_busy<T>(mut start: impl FnMut() -> std::io::Result<T>) -> T {
    let end = Instant::now() + Duration::from_secs(10);
    loop {
        match start() {
            Err(e)
                if e.kind() == std::io::ErrorKind::ExecutableFileBusy && Instant::now() < end =>
            {
                thread::sleep(Duration::from_millis(20));
            }
            result => return result.unwrap(),
        }
    }
}

fn spawn_ready(mut cmd: Command) -> (Server, u16, String) {
    let mut server = Server(when_not_busy(|| cmd.spawn()));
    let stdout = server.0.stdout.take().unwrap();
    let (tx, rx) = mpsc::channel();
    // Continue draining the pipe after readiness so logging cannot block exit.
    thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Some((_, rest)) = line.split_once("earthd listening on 127.0.0.1:") {
                let _ = tx.send(rest.to_owned());
            }
        }
    });
    let ready = rx
        .recv_timeout(TIMEOUT)
        .expect("no loopback readiness line");
    let (port, rest) = ready.split_once(" session ").unwrap();
    let (sid, _) = rest.split_once(" -> ").unwrap();
    assert!(!sid.is_empty() && sid.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-'));
    (server, port.parse().unwrap(), sid.to_owned())
}

#[cfg(target_os = "linux")]
fn request_stop(child: &Child) {
    let pid = i32::try_from(child.id()).unwrap();
    // SAFETY: the unreaped child retains this positive PID until wait.
    assert_eq!(unsafe { libc::kill(pid, libc::SIGTERM) }, 0);
}

#[cfg(windows)]
fn request_stop(child: &Child) {
    type Handle = *mut std::ffi::c_void;
    #[link(name = "kernel32")]
    extern "system" {
        fn OpenEventW(access: u32, inherit: i32, name: *const u16) -> Handle;
        fn SetEvent(event: Handle) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
    }
    let name: Vec<_> = format!(r"Local\BeamNGEarth-stop-{}", child.id())
        .encode_utf16()
        .chain([0])
        .collect();
    // SAFETY: name is a live, NUL-terminated UTF-16 buffer. Signal only the
    // checked EVENT_MODIFY_STATE handle and close it exactly once.
    unsafe {
        let event = OpenEventW(0x0002, 0, name.as_ptr());
        assert!(!event.is_null());
        let sent = SetEvent(event);
        assert_ne!(CloseHandle(event), 0);
        assert_ne!(sent, 0);
    }
}

fn connect(port: u16) -> TcpStream {
    let s = TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), TIMEOUT).unwrap();
    s.set_read_timeout(Some(TIMEOUT)).unwrap();
    s.set_write_timeout(Some(TIMEOUT)).unwrap();
    s
}

fn send(s: &mut TcpStream, msg: Value) {
    s.write_all(&frame::frame(&serde_json::to_vec(&msg).unwrap()))
        .unwrap();
}

/// The next message that is not about progress alone. Those have their own tests (messages.rs).
fn receive(s: &mut TcpStream, kind: &str) -> Value {
    loop {
        let bytes = frame::read_frame(s).unwrap().unwrap();
        let msg: Value = serde_json::from_slice(&bytes).unwrap();
        if msg["type"] != "load_progress" && msg["stage"] != "terrain" {
            assert_eq!(msg["type"], kind, "{msg}");
            return msg;
        }
    }
}

fn hello(s: &mut TcpStream, sid: &str) -> String {
    send(
        s,
        json!({"type":"hello","protocol":4,"format":3,"streamLease":1,"terrainFiles":1,
            "geoTiles":17,"roadGeo":1,"turbineGeo":1}),
    );
    let msg = receive(s, "hello");
    assert_eq!(msg["sessionId"], sid);
    assert_eq!(msg["streamLease"], 1);
    assert_eq!(msg["terrainFiles"], 1);
    assert_eq!(msg["format"], 3);
    assert_eq!(msg["nearVisual"], "terrain");
    assert_eq!(msg["apiCaps"], json!([]));
    assert!(msg.get("turbineGeo").is_none());
    assert_eq!(msg["blockSize"], 2048);
    let token = msg["leaseId"].as_str().unwrap();
    assert_eq!(token.len(), 32);
    token.to_owned()
}

#[test]
fn offline_first_join_publishes_and_releases_a_ticketed_revision() {
    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let dir = root.0.join("game/temp/beamngEarth").join(&sid);
    let marker = dir.join(".earthd-session");
    assert!(marker.is_file());
    let mut player = connect(port);
    let lease = hello(&mut player, &sid);
    send(
        &mut player,
        json!({"type":"prepare_anchor","requestId":7,"lat":0.0,"lon":0.0}),
    );
    let progress = receive(&mut player, "anchor_progress");
    assert_eq!(progress["requestId"], 7);
    assert_eq!(progress["stage"], "preparing");

    let mut other = connect(port);
    let second_lease = hello(&mut other, &sid);
    assert_ne!(second_lease, lease);
    let ready = receive(&mut player, "anchor_ready");
    assert_eq!(ready["requestId"], 7);
    assert_eq!(ready["anchorId"], 1);
    assert_eq!(ready["provisional"], true);
    assert_eq!(ready["groundZ"], 1500.);
    let terrain = &ready["terrain"];
    assert_eq!(terrain["terrainTicket"], 1);
    assert_eq!(terrain["size"], 2048);
    assert_eq!(terrain["squareSize"], 1.);
    assert_eq!(terrain["zBase"], 1488.);
    assert_eq!(terrain["q"], 1. / 1024.);
    let stem = format!("/temp/beamngEarth/{sid}/hm_1_0_0_0");
    assert_eq!(terrain["heightmap"], format!("{stem}.png"));
    assert_eq!(terrain["ter"], format!("{stem}.ter"));
    let png = dir.join("hm_1_0_0_0.png");
    let ter = dir.join("hm_1_0_0_0.ter");
    assert!(fs::read(&png).unwrap().starts_with(b"\x89PNG\r\n\x1a\n"));
    {
        let mut file = fs::File::open(&ter).unwrap();
        assert_eq!(file.metadata().unwrap().len(), 12_582_937);
        let mut header = [0; 5];
        file.read_exact(&mut header).unwrap();
        assert_eq!(header, [9, 0, 8, 0, 0]);
        // Dev 8c09ea1 on the same flat z10/z14 tiles. Curvature of
        // the Earth lowers the corners by 16.5 cm in the local plane.
        // Check all heights, holes and materials without a second grid.
        let mut digest = Sha256::new();
        digest.update(header);
        std::io::copy(&mut file, &mut digest).unwrap();
        assert_eq!(
            format!("{:x}", digest.finalize()),
            "6077ccafc6c43d3fa4fdfea363ec1f19fbbc1e7e8908f147784cffb67b0cde6a"
        );
    }

    send(&mut player, json!({"type":"commit_anchor","anchorId":1}));
    // Neither commit nor release has an acknowledgement. A subsequent hello
    // on each connection establishes that its preceding requests ran.
    assert_eq!(hello(&mut player, &sid), lease);
    send(
        &mut player,
        json!({"type":"ground","id":15,"anchorId":1,"pts":[0,0,false,0]}),
    );
    let ground = receive(&mut player, "ground_result");
    assert_eq!(ground["z"], json!([1500.0, false]));
    // A missing tile must never produce a false, flat world. The
    // original client's installed revision must survive the other failure.
    send(
        &mut other,
        json!({"type":"prepare_anchor","requestId":12,"lat":49.,"lon":4.}),
    );
    assert_eq!(receive(&mut other, "anchor_progress")["requestId"], 12);
    assert_eq!(receive(&mut other, "anchor_error")["requestId"], 12);
    send(&mut other, json!({"type":"terrain_release","tickets":[1]}));
    assert_eq!(hello(&mut other, &sid), second_lease);
    assert!(png.is_file() && ter.is_file());
    send(&mut player, json!({"type":"terrain_release","tickets":[1]}));
    let start = Instant::now();
    while png.try_exists().unwrap_or(true) || ter.try_exists().unwrap_or(true) {
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "ticket files retained"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert!(marker.is_file());
    stop(&mut server);
}

#[test]
fn plant_layer_is_local_to_each_driver_and_does_not_need_an_anchor() {
    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let mut first = connect(port);
    let mut second = connect(port);
    hello(&mut first, &sid);
    hello(&mut second, &sid);
    send(
        &mut first,
        json!({"type":"plants","id":7,"lat":53.737,"lon":-0.997,"r_km":3}),
    );
    send(
        &mut second,
        json!({"type":"plants","id":9,"lat":0,"lon":0,"r_km":0.1}),
    );
    assert_eq!(
        receive(&mut second, "plants_result"),
        json!({"type":"plants_result","id":9,"items":[]})
    );
    let frame = frame::read_frame(&mut first).unwrap().unwrap();
    assert_eq!(
        frame,
        br#"{"type":"plants_result","id":7,"items":[{"id":"osm:w34383063","lat":53.738016,"lon":-0.999763,"name":"Drax Power Station","fuel":"B","mw":3960,"closed":false,"closedYear":0,"km":0.21}]}"#
    );
    send(&mut first, json!({"type":"plants","lat":0,"id":8}));
    assert_eq!(
        receive(&mut first, "plants_result"),
        json!({"type":"plants_result","id":8,"items":[],"error":"KeyError: 'lon'"})
    );
    drop((first, second));
    stop(&mut server);
}

fn stop(server: &mut Server) {
    request_stop(&server.0);
    let start = Instant::now();
    while server.0.try_wait().unwrap().is_none() {
        assert!(start.elapsed() < TIMEOUT, "server failed to drain");
        thread::sleep(Duration::from_millis(10));
    }
    assert!(server.0.wait().unwrap().success());
}

#[test]
fn unsupported_requests_leave_one_log_line_per_kind_and_no_reply() {
    let root = fixture();
    let (mut server, port, sid) = configured(&root.0, |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .stderr(Stdio::piped());
    });
    let mut player = connect(port);
    let lease = hello(&mut player, &sid);
    // Two kinds of the protocol this server does not offer, and an unknown one
    // with a line break. Only the first message of each kind is logged.
    let long = "x".repeat(5000);
    for kind in [
        "geocode",
        "radio_setup",
        "no\nsuch",
        &long,
        "geocode",
        &long,
    ] {
        send(&mut player, json!({"type":kind,"id":1,"q":"private"}));
    }
    // Supported requests are not reported, even when nothing comes of them.
    commit(&mut player, 99);
    send(&mut player, json!({"type":"pose","x":0,"y":0}));
    // The next frame is the greeting: no invented reply came before it.
    assert_eq!(hello(&mut player, &sid), lease);
    let mut errors = server.0.stderr.take().unwrap();
    stop(&mut server);
    let mut log = String::new();
    errors.read_to_string(&mut log).unwrap();
    let lines: Vec<_> = log.lines().collect();
    assert_eq!(lines.len(), 4, "{log}");
    for (line, kind) in
        lines
            .iter()
            .zip([r#""geocode""#, r#""radio_setup""#, r#""no\nsuch""#, "xxx"])
    {
        assert!(
            line.starts_with("earthd: ") && line.contains(kind),
            "{line}"
        );
        assert!(line.len() < 200 && !line.contains("private"), "{line}");
    }
}

#[test]
fn an_unsupported_request_does_not_stop_a_server_whose_log_is_closed() {
    let root = fixture();
    let (mut server, port, sid) = configured(&root.0, |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .stderr(Stdio::piped());
    });
    drop(server.0.stderr.take());
    let mut player = connect(port);
    let lease = hello(&mut player, &sid);
    send(&mut player, json!({"type":"geocode","id":1}));
    assert_eq!(hello(&mut player, &sid), lease);
    stop(&mut server);
}

#[test]
#[cfg(not(feature = "elevation-http"))]
fn a_build_without_the_download_refuses_its_option() {
    let program = env!("CARGO_BIN_EXE_earth-launcher");
    for more in [&["--server"][..], &["--server", "--offline"]] {
        let mut cmd = Command::new(program);
        let result = cmd.env("BNGEARTH_FETCH_ELEVATION", "1").args(more);
        let result = result.output().unwrap();
        assert!(!result.status.success() && result.stdout.is_empty());
        let text = String::from_utf8_lossy(&result.stderr);
        assert!(text.contains("a build with elevation-http"), "{text}");
    }
}

#[test]
fn refuse_incompatible_modes_before_opening_the_profile() {
    let scratch = fixture();
    let profile = scratch.0.join("unexpected");
    let result = Command::new(env!("CARGO_BIN_EXE_earth-launcher"))
        .env("BNGE_PINNED_DEM", scratch.0.join("dem"))
        .args(["--server", "--port", "0", "--user-dir"])
        .arg(&profile)
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("--offline"));
    assert!(result.stdout.is_empty());
    assert!(!profile.exists());
}

#[test]
fn ridge_and_slopes_match_the_development_server_across_four_tiles() {
    let root = fixture();
    // Dev 8c09ea1, processed float mirror at z10 (survey) and z14 (block).
    // Two slopes meet a 110 m ridge. Its edges exceed the local delta range.
    for z in [10, 14] {
        let mid = 1 << (z - 1);
        for x in [mid - 1, mid] {
            for y in [mid - 1, mid] {
                let heights: Vec<f32> = (0..512 * 512)
                    .map(|n: i32| {
                        let i = (x - mid) * 512 + n % 512;
                        let j = (y - mid) * 512 + n / 512;
                        let ridge = if i.abs() < 10 { 110. } else { 0. };
                        300. + 0.125 * i as f32 + 0.5 * j as f32 + ridge
                    })
                    .collect();
                let tile = earth_float_cache::pack(&heights, 1).unwrap();
                fs::write(root.0.join(format!("dem/{z}/{x}/{y}.f32z")), tile).unwrap();
            }
        }
    }
    let (mut server, port, sid) = launch(&root.0);
    let mut player = connect(port);
    hello(&mut player, &sid);
    send(
        &mut player,
        json!({"type":"prepare_anchor","requestId":1,"lat":0.,"lon":0.}),
    );
    receive(&mut player, "anchor_progress");
    let ready = receive(&mut player, "anchor_ready");
    assert_eq!(ready["groundZ"], 409.688);
    assert_eq!(ready["terrain"]["zBase"], 152.);
    assert_eq!(ready["terrain"]["q"], 1. / 128.);
    let path = root
        .0
        .join(format!("game/temp/beamngEarth/{sid}/hm_1_0_0_0.ter"));
    let mut digest = Sha256::new();
    std::io::copy(&mut fs::File::open(path).unwrap(), &mut digest).unwrap();
    assert_eq!(
        format!("{:x}", digest.finalize()),
        "6511e33225e69373421962a1a782642298ed5bfe08bdb0f7df070a15975b46dd"
    );
    stop(&mut server);
}

#[test]
fn entry_requests_finish_without_providers_or_an_anchor() {
    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let mut a = connect(port);
    let mut b = connect(port);
    hello(&mut a, &sid);
    hello(&mut b, &sid);

    // Pipeline across two clients with overlapping request ids. No invented
    // coordinates: core.lua resumes defaultStart on this exact response.
    send(&mut a, json!({"type":"random_place","id":7}));
    send(
        &mut b,
        json!({"type":"stations","id":7,"lat":49.2,"lon":7.3,
        "r_km":1,"kinds":["fuel"],"mode":"near"}),
    );
    send(&mut a, json!({"type":"server_list"}));
    send(&mut b, json!({"type":"random_place","id":8}));
    assert_eq!(
        frame::read_frame(&mut b).unwrap().unwrap(),
        br#"{"type":"stations_result","id":7,"items":[],"partial":false,"error":"no stations"}"#
    );
    assert_eq!(
        frame::read_frame(&mut a).unwrap().unwrap(),
        br#"{"type":"random_place_result","id":7}"#
    );
    assert_eq!(
        frame::read_frame(&mut a).unwrap().unwrap(),
        br#"{"type":"server_list","error":"the server list did not answer"}"#
    );
    assert_eq!(
        receive(&mut b, "random_place_result"),
        json!({"type":"random_place_result","id":8})
    );
    // A retired terrain session must stay quiet. The next frame is the
    // response to a new hello, not a late reply from the previous session.
    send(&mut a, json!({"type":"terrain_release","unloaded":true}));
    send(&mut a, json!({"type":"random_place","id":9}));
    hello(&mut a, &sid);
    drop((a, b));
    stop(&mut server);
}

fn prepare(s: &mut TcpStream, request: u64, purpose: &str, lat: f64, reply: &str) -> Value {
    let mut msg = json!({"type":"prepare_anchor","requestId":request,"lat":lat,"lon":0.0});
    if !purpose.is_empty() {
        msg["purpose"] = json!(purpose);
    }
    send(s, msg);
    let progress = receive(s, "anchor_progress");
    assert_eq!(progress["requestId"], request);
    assert_eq!(progress["stage"], "preparing");
    let result = receive(s, reply);
    assert_eq!(result["requestId"], request);
    result
}

fn commit(s: &mut TcpStream, aid: u64) {
    send(s, json!({"type":"commit_anchor","anchorId":aid}));
}

fn release(s: &mut TcpStream, ticket: u64, paths: &[PathBuf]) {
    send(s, json!({"type":"terrain_release","tickets":[ticket]}));
    let start = Instant::now();
    // (Windows: "access denied" for a moment while the file goes: still there)
    while paths.iter().any(|p| p.try_exists().unwrap_or(true)) {
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "ticket {ticket} retained"
        );
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn slope_preview_publishes_dev_terrain_and_releases_all_four_paths() {
    let root = fixture();
    // A ridge, an asymmetric escarpment and a ramp near 35 degrees.
    // Quantizing before classification changes 144,038 pixels here.
    for z in [10, 14] {
        let mid = 1 << (z - 1);
        for x in [mid - 1, mid] {
            for y in [mid - 1, mid] {
                let mut heights = vec![300.; 512 * 512];
                if z == 14 {
                    for (n, h) in heights.iter_mut().enumerate() {
                        let i: i32 = (x - mid) * 512 + (n % 512) as i32;
                        let j: i32 = (y - mid) * 512 + (n / 512) as i32;
                        let mut value = 550. + 0.125 * f64::from(i) + 0.0625 * f64::from(j);
                        if (i + 15).abs() < 9 {
                            value += 60.;
                        }
                        if j > 48 && j < 67 && i > 40 {
                            value += 43.;
                        }
                        *h = (value + 3.220 * f64::from((i - 65).clamp(0, 28))) as f32;
                    }
                }
                let tile = earth_float_cache::pack(&heights, 1).unwrap();
                fs::write(root.0.join(format!("dem/{z}/{x}/{y}.f32z")), tile).unwrap();
            }
        }
    }
    let (mut server, port, sid) = configured_surface(&root.0, "on", |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .env("BNGE_SLOPE_ONLY", "1");
    });
    let mut player = connect(port);
    hello(&mut player, &sid);
    let ready = prepare(&mut player, 1, "", 0., "anchor_ready");
    let t = &ready["terrain"];
    assert_eq!(
        t["materials"],
        json!([["bngEarthGroundRock", "ROCK"], ["beamngEarthDirt", "DIRT"]])
    );
    let stem = format!("/temp/beamngEarth/{sid}/hm_1_0_0_0");
    assert_eq!(
        t["layers"],
        json!([format!("{stem}_m4.png"), format!("{stem}_m15.png")])
    );
    let paths = [".ter", ".png", "_m4.png", "_m15.png"]
        .map(|suffix| root.0.join("game").join(format!("{}{suffix}", &stem[1..])));
    assert!(paths.iter().all(|p| p.is_file()));
    let mut digest = Sha256::new();
    std::io::copy(&mut fs::File::open(&paths[0]).unwrap(), &mut digest).unwrap();
    // dev 8c09ea1 with no WorldCover or overlays
    assert_eq!(
        format!("{:x}", digest.finalize()),
        "85922449ec73ed3be61ba7c5d44c861d50ac7bc30080178d8b679bdb3cef2747"
    );
    release(&mut player, t["terrainTicket"].as_u64().unwrap(), &paths);
    stop(&mut server);
}

#[test]
fn winter_presets_reserve_snow_without_repainting_bare_dirt() {
    for (mode, source, look) in [
        ("light", "BNGE_SLOPE_ONLY", "real"),
        ("heavy", "BNGE_WORLDCOVER", "none"),
        ("ice", "BNGE_SLOPE_ONLY", "deep"),
    ] {
        let root = fixture();
        let (mut server, port, sid) = configured_surface(&root.0, "on", |cmd| {
            cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
                .env(source, "1")
                .env("BNE_WINTER", mode);
            if look != "real" {
                cmd.env("BNE_SNOW", look);
            }
        });
        let mut driver = connect(port);
        send(
            &mut driver,
            json!({"type":"hello","protocol":4,"format":3,"streamLease":1,"terrainFiles":1,
            "geoTiles":17,"roadGeo":1,"turbineGeo":1}),
        );
        let hello = receive(&mut driver, "hello");
        let snow = if look == "deep" {
            json!({"mode":"deep","cover":8,"depth":6})
        } else {
            json!({"mode":look})
        };
        assert_eq!(hello["snow"], snow);
        let ready = prepare(&mut driver, 1, "", 0., "anchor_ready");
        let t = &ready["terrain"];
        assert_eq!(
            t["materials"],
            json!([["bngEarthGroundSnow", "SNOW"], ["beamngEarthDirt", "DIRT"]])
        );
        let dir = root.0.join("game/temp/beamngEarth").join(&sid);
        let paths = [".ter", ".png", "_m5.png", "_m15.png"]
            .map(|suffix| dir.join(format!("hm_1_0_0_0{suffix}")));
        assert!(paths.iter().all(|p| p.is_file()));
        let bytes = fs::read(&paths[0]).unwrap();
        let cells = &bytes[5 + 2 * 2048 * 2048..][..2048 * 2048];
        for row in cells.as_chunks::<2048>().0.iter().skip(1).take(2046) {
            assert!(row[1..2047].iter().all(|&id| id == 1));
        }
        release(&mut driver, t["terrainTicket"].as_u64().unwrap(), &paths);
        stop(&mut server);
    }
}

#[test]
fn cached_cover_mixes_one_development_cell_and_three_misses() {
    let root = fixture();
    // dev 8c09ea1 mapdata._savez_deflated at level 3, class 70 for
    // every pixel of the 264 by 264 northeast cell. No real map data.
    let folder = root
        .0
        .join("cache/mapdata/v2/worldcover/v200-2021/landcover/14/8192");
    fs::create_dir_all(&folder).unwrap();
    let cell = folder.join("8191.npz");
    let fixture = include_bytes!("fixtures/cover.npz");
    fs::write(&cell, fixture).unwrap();
    let (mut server, port, sid) = configured_surface(&root.0, "on", |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .env("BNGE_WORLDCOVER", "1");
    });
    let mut driver = connect(port);
    hello(&mut driver, &sid);
    let ready = prepare(&mut driver, 1, "", 0., "anchor_ready");
    let t = &ready["terrain"];
    assert_eq!(
        t["materials"],
        json!([
            ["bngEarthGroundLoose", "DIRT_DUSTY_LOOSE"],
            ["bngEarthGroundSnow", "SNOW"],
            ["beamngEarthDirt", "DIRT"]
        ])
    );
    let dir = root.0.join("game/temp/beamngEarth").join(&sid);
    let paths = [".ter", ".png", "_m3.png", "_m5.png", "_m15.png"]
        .map(|suffix| dir.join(format!("hm_1_0_0_0{suffix}")));
    assert!(paths.iter().all(|p| p.is_file()));
    let bytes = fs::read(&paths[0]).unwrap();
    let at = |x, y| bytes[5 + 2 * 2048 * 2048 + y * 2048 + x];
    assert_eq!(at(1536usize, 1536usize), 1);
    assert_eq!(at(512usize, 512usize), 2);
    release(&mut driver, t["terrainTicket"].as_u64().unwrap(), &paths);
    assert_eq!(fs::read(&cell).unwrap(), fixture);
    stop(&mut server);
}

#[test]
fn map_return_and_teleports_keep_each_terrain_ticket_until_release() {
    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let dir = root.0.join("game/temp/beamngEarth").join(&sid);
    let mut player = connect(port);
    let lease = hello(&mut player, &sid);

    let revision = |msg: Value, aid: u64, ticket: u64| {
        assert_eq!(msg["anchorId"], aid);
        assert_eq!(msg["groundZ"], 1500.);
        assert_eq!(msg["terrain"]["terrainTicket"], ticket);
        let stem = msg["terrain"]["ter"]
            .as_str()
            .unwrap()
            .strip_prefix(&format!("/temp/beamngEarth/{sid}/"))
            .unwrap()
            .strip_suffix(".ter")
            .unwrap();
        let serial = stem.strip_prefix(&format!("hm_{aid}_0_0_")).unwrap();
        assert!(serial.parse::<u64>().is_ok());
        [("heightmap", "png"), ("ter", "ter")].map(|(field, ext)| {
            let name = format!("{stem}.{ext}");
            assert_eq!(
                msg["terrain"][field],
                format!("/temp/beamngEarth/{sid}/{name}")
            );
            let path = dir.join(name);
            assert!(path.is_file());
            path
        })
    };

    let first = revision(prepare(&mut player, 10, "", 0., "anchor_ready"), 1, 1);
    commit(&mut player, 1);
    // The map can open outside the mirror because a view needs no terrain.
    let view = prepare(&mut player, 11, "view", 49., "anchor_ready");
    assert_eq!(view["anchorId"], 2);
    assert_eq!(view["view"], true);
    assert_eq!(view["provisional"], false);
    assert_eq!(view.get("terrain"), Some(&Value::Null));
    assert_eq!(view.get("groundZ"), Some(&Value::Null));
    commit(&mut player, 2);
    let returned = prepare(&mut player, 12, "carback", 0., "anchor_ready");
    assert_eq!(returned["provisional"], false);
    let car = revision(returned, 3, 2);
    commit(&mut player, 1); // Late commit while the return is awaiting activation.
    commit(&mut player, 3);
    assert_eq!(hello(&mut player, &sid), lease);
    assert!(first.iter().all(|p| p.is_file()));
    release(&mut player, 1, &first);
    assert!(car.iter().all(|p| p.is_file()));

    // Even a short explicit teleport needs its own driveable block.
    let moved = revision(
        prepare(&mut player, 13, "teleport", 0.002, "anchor_ready"),
        4,
        3,
    );
    commit(&mut player, 4);
    commit(&mut player, 2); // A delayed map commit must not disturb the driver.
    let failure = prepare(&mut player, 14, "teleport", 49., "anchor_error");
    assert_eq!(failure["stage"], "preparing");
    assert!(failure.get("terrain").is_none());
    assert!(car.iter().chain(&moved).all(|p| p.is_file()));
    send(
        &mut player,
        json!({"type":"ground","id":17,"anchorId":4,"pts":[0,0]}),
    );
    let ground = receive(&mut player, "ground_result");
    assert_eq!(ground["anchorId"], 4);
    assert_eq!(ground["z"], json!([1500.0]));

    // A failed reservation consumes an anchor ID but publishes no revision.
    let recovered = revision(
        prepare(&mut player, 15, "teleport", -0.002, "anchor_ready"),
        6,
        4,
    );
    commit(&mut player, 5);
    commit(&mut player, 6);
    assert_eq!(hello(&mut player, &sid), lease);
    release(&mut player, 3, &moved);
    assert!(car.iter().chain(&recovered).all(|p| p.is_file()));
    release(&mut player, 2, &car);
    assert!(recovered.iter().all(|p| p.is_file()));
    release(&mut player, 4, &recovered);
    assert!(dir.join(".earthd-session").is_file());
    assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
    stop(&mut server);
}

#[test]
fn adjacent_terrain_is_ticketed_only_for_the_active_driver() {
    fn request(s: &mut TcpStream, id: u64, cx: Value, expected: &str) -> Value {
        send(
            s,
            json!({"type":"prepare_terrain","requestId":id,"anchorId":1,"cx":cx,"cy":-128}),
        );
        // prepare_terrain sends its result directly.
        let reply = receive(s, expected);
        assert_eq!(reply["requestId"], id);
        assert_eq!(reply["anchorId"], 1);
        if expected == "terrain_error" {
            assert!(reply["error"].as_str().is_some_and(|s| !s.is_empty()));
            assert!(reply.get("terrainTicket").is_none());
        }
        reply
    }

    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let dir = root.0.join("game/temp/beamngEarth").join(&sid);
    let mut driver = connect(port);
    let lease = hello(&mut driver, &sid);
    let ready = prepare(&mut driver, 7, "", 0., "anchor_ready");
    assert_eq!(ready["anchorId"], 1);
    assert_eq!(ready["terrain"]["terrainTicket"], 1);
    let first = ["png", "ter"].map(|ext| dir.join(format!("hm_1_0_0_0.{ext}")));
    commit(&mut driver, 1);
    assert_eq!(hello(&mut driver, &sid), lease);

    let mut other = connect(port);
    assert_ne!(hello(&mut other, &sid), lease);
    commit(&mut other, 1);
    request(&mut other, 21, json!(385), "terrain_error");
    request(&mut driver, 22, json!("bad"), "terrain_error");
    request(&mut driver, 23, json!(8192), "terrain_error");
    assert!(first.iter().all(|p| p.is_file()));

    // Dev's terrain_ready and full Torque file for the second block on this
    // anchor. On the 256 m grid the negative half-step rounds toward +infinity.
    let next = request(&mut driver, 8, json!(385), "terrain_ready");
    let stem = format!("/temp/beamngEarth/{sid}/hm_1_512_0_1");
    assert_eq!(
        next,
        json!({
            "type":"terrain_ready", "requestId":8, "anchorId":1, "cx":512.0, "cy":0.0,
            "heightmap":format!("{stem}.png"), "size":2048, "squareSize":1.0, "zBase":1488.0,
            "maxHeight":64.0, "q":0.0009765625, "ter":format!("{stem}.ter"), "terrainTicket":2
        })
    );
    let adjacent = ["png", "ter"].map(|ext| dir.join(format!("hm_1_512_0_1.{ext}")));
    let mut digest = Sha256::new();
    std::io::copy(&mut fs::File::open(&adjacent[1]).unwrap(), &mut digest).unwrap();
    assert_eq!(
        format!("{:x}", digest.finalize()),
        "ca514ba25001bc20f61339a4dd6909dd1e0611697610533a631d1204701a8594"
    );

    send(
        &mut driver,
        json!({"type":"commit_terrain","anchorId":1,"cx":512,"cy":0}),
    );
    assert_eq!(hello(&mut driver, &sid), lease);
    assert!(first.iter().chain(&adjacent).all(|p| p.is_file()));
    release(&mut driver, 1, &first);
    assert!(adjacent.iter().all(|p| p.is_file()));
    release(&mut driver, 2, &adjacent);
    assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
    stop(&mut server);
}

#[test]
#[cfg(target_os = "linux")]
fn installed_ram_limits_the_terrain_workers_and_joins_still_work() {
    let root = fixture();
    let cpus = thread::available_parallelism().map_or(1, usize::from);
    for (gb, workers) in [("64", 3), ("8", 1), ("4", 1)] {
        let (mut server, port, sid) = configured(&root.0, |cmd| {
            cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
                .env("BNGE_TOTAL_GB", gb);
        });
        let mut player = connect(port);
        hello(&mut player, &sid);
        let ready = prepare(&mut player, 1, "", 0., "anchor_ready");
        assert_eq!(ready["groundZ"], 1500.);
        // A thread gets its name only once it runs.
        let started = || {
            fs::read_dir(format!("/proc/{}/task", server.0.id()))
                .unwrap()
                .filter(|task| {
                    let name = task.as_ref().unwrap().path().join("comm");
                    fs::read_to_string(name).is_ok_and(|n| n.starts_with("bnge-first-"))
                })
                .count()
        };
        let start = Instant::now();
        while started() < workers.min(cpus) && start.elapsed() < TIMEOUT {
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(started(), workers.min(cpus), "{gb} GB");
        stop(&mut server);
    }
}

#[test]
fn joins_work_where_a_job_needs_more_tiles_than_its_share() {
    let root = fixture();
    let wave = |i: usize| (i % 512).abs_diff(256) as f32 / 8.;
    let packed = [0., 2., 4., 6.].map(|step| {
        let tile: Vec<_> = (0..512 * 512)
            .map(|i| 100. + step + wave(i) + wave(i / 512) / 2.)
            .collect();
        earth_float_cache::pack(&tile, 1).unwrap()
    });
    // The block needs 64 tiles of zoom 16 at the first place, the survey of the
    // surroundings 81 of zoom 10 at the second. The digests are from the Python
    // server with the same tiles.
    let places = [
        (
            57.9235,
            32.7607,
            16,
            "f36f2b4a25a6f25497331fd9e04ac096901c0a2c3c9eea0683a1a38c1fdc1413",
        ),
        (
            84.,
            10.,
            13,
            "a6f281e4a743ad3d5937f68a1f2d403972f758479a97f11c13dc28e1d00fcb5b",
        ),
    ];
    for (lat, lon, zoom, _) in places {
        for (zoom, reach) in [(10, 5), (zoom, 4)] {
            let width = f64::from(1 << zoom);
            let x = ((lon / 360. + 0.5) * width) as usize;
            let y = (0.5 - f64::to_radians(lat).tan().asinh() / std::f64::consts::TAU) * width;
            for x in x - reach..=x + reach {
                let dir = root.0.join(format!("dem/{zoom}/{x}"));
                fs::create_dir_all(&dir).unwrap();
                for y in y as usize - reach..=y as usize + reach {
                    fs::write(dir.join(format!("{y}.f32z")), &packed[x % 2 + y % 2 * 2]).unwrap();
                }
            }
        }
    }
    for gb in ["4", "64"] {
        let (mut server, port, sid) = configured(&root.0, |cmd| {
            cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
                .env("BNGE_TOTAL_GB", gb)
                .env("BNE_DEM_ZOOM", "16");
        });
        let mut player = connect(port);
        hello(&mut player, &sid);
        for (i, (lat, lon, _, digest)) in places.into_iter().enumerate() {
            send(
                &mut player,
                json!({"type":"prepare_anchor","requestId":i,"lat":lat,"lon":lon,"purpose":"teleport"}),
            );
            receive(&mut player, "anchor_progress");
            let ready = receive(&mut player, "anchor_ready");
            let ter = ready["terrain"]["ter"].as_str().unwrap();
            let bytes = fs::read(root.0.join("game").join(&ter[1..])).unwrap();
            assert_eq!(format!("{:x}", Sha256::digest(bytes)), digest, "{lat} {gb}");
        }
        stop(&mut server);
    }
}

fn gravity_cache(root: &Path) {
    use std::io::{Seek, SeekFrom};
    // Four full-size sparse arrays with a deterministic degree-36 prefix.
    let dir = root.join("cache/gravity");
    fs::create_dir_all(&dir).unwrap();
    let stride = 2191 * 2192 / 2;
    let path = dir.join("egm2008_rowmajor.npy");
    let mut file = fs::File::create_new(&path).unwrap();
    let header = format!("{{'descr': '<f8', 'fortran_order': False, 'shape': (4, {stride}), }}");
    file.write_all(b"\x93NUMPY\x01\x00\x76\x00").unwrap();
    writeln!(file, "{header:<117}").unwrap();
    file.set_len(128 + 4 * stride * 8).unwrap();
    for col in 0..4 {
        file.seek(SeekFrom::Start(128 + col * stride * 8)).unwrap();
        for i in 0..703 {
            file.write_all(&(i as f64 * 1e-11 * (col + 1) as f64).to_le_bytes())
                .unwrap();
        }
    }
    drop(file);
    fs::write(dir.join("egm2008_rowmajor.json"), b"{}").unwrap();
}

#[test]
fn gravity_worker_delivers_only_to_the_driver_and_falls_back_on_cache_damage() {
    let root = fixture();
    gravity_cache(&root.0);
    let (mut server, port, sid) = configured(&root.0, |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .env("BNGE_GRAVITY_NMAX", "36");
    });
    let mut s = connect(port);
    let mut observer = connect(port);
    let lease = hello(&mut s, &sid);
    let peer = hello(&mut observer, &sid);
    let first = prepare(&mut s, 1, "", 0., "anchor_ready");
    let pose = |z| json!({"type":"pose","anchorId":first["anchorId"],"z":z,"lat":77.,"lon":33.});
    send(&mut s, pose(1500));
    let g = receive(&mut s, "gravity");
    assert_eq!(
        g,
        json!({"type":"gravity","source":"egm2008","g":9.7704703,"v":1,"h":1500.,"lat":0.,"lon":0.})
    );
    assert_eq!(hello(&mut observer, &sid), peer);
    send(&mut s, pose(1600));
    assert_eq!(hello(&mut s, &sid), lease);
    assert_eq!(receive(&mut s, "gravity"), g);
    send(&mut s, pose(1701));
    let next = receive(&mut s, "gravity");
    assert_eq!(next["g"], 9.7698511);
    assert_eq!(next["h"], 1701.);
    // A failed read in a running session must keep terrain service usable.
    fs::OpenOptions::new()
        .write(true)
        .open(root.0.join("cache/gravity/egm2008_rowmajor.npy"))
        .unwrap()
        .set_len(0)
        .unwrap();
    send(&mut s, pose(1500));
    let fallback = receive(&mut s, "gravity");
    assert_eq!(fallback["source"], "normal");
    assert_eq!(fallback["g"], 9.7756954);
    assert_eq!(hello(&mut observer, &sid), peer);
    assert_eq!(hello(&mut s, &sid), lease);
    assert_eq!(receive(&mut s, "gravity"), fallback);
    stop(&mut server);
}

#[test]
fn disabling_gravity_suppresses_pose_and_hello_updates() {
    let root = fixture();
    let (mut server, port, sid) = configured(&root.0, |cmd| {
        cmd.env("BNGE_PINNED_DEM", root.0.join("dem"))
            .args(["--gravity", "off"]);
    });
    let mut s = connect(port);
    let lease = hello(&mut s, &sid);
    let first = prepare(&mut s, 1, "", 0., "anchor_ready");
    send(
        &mut s,
        json!({"type":"pose","anchorId":first["anchorId"],"z":1500.}),
    );
    assert_eq!(hello(&mut s, &sid), lease);
    assert_eq!(hello(&mut s, &sid), lease);
    stop(&mut server);
}

#[test]
fn only_a_teleport_ends_the_next_block_of_the_current_frame() {
    // All requests in one write, so the blocks are still being built when the server
    // reads the last one. Returns the types of all replies but the progress.
    fn together(s: &mut TcpStream, blocks: &[f64], purpose: &str, lat: f64) -> Vec<String> {
        let mut bytes = vec![];
        for cx in blocks {
            let msg = json!({"type":"prepare_terrain","requestId":cx,"anchorId":1,"cx":cx,"cy":0});
            bytes.extend(frame::frame(&serde_json::to_vec(&msg).unwrap()));
        }
        let msg =
            json!({"type":"prepare_anchor","requestId":1,"lat":lat,"lon":0.,"purpose":purpose});
        bytes.extend(frame::frame(&serde_json::to_vec(&msg).unwrap()));
        s.write_all(&bytes).unwrap();
        let mut replies = vec![];
        while replies.len() <= blocks.len() {
            let msg: Value =
                serde_json::from_slice(&frame::read_frame(s).unwrap().unwrap()).unwrap();
            if msg["type"] != "anchor_progress" {
                replies.push(msg["type"].as_str().unwrap().to_owned());
            }
        }
        replies.sort();
        replies
    }

    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let mut driver = connect(port);
    let lease = hello(&mut driver, &sid);
    prepare(&mut driver, 7, "", 0., "anchor_ready");
    commit(&mut driver, 1);
    assert_eq!(hello(&mut driver, &sid), lease);
    // The game drives on in frame 1, because it commits none of the others.
    for (blocks, purpose, lat, expected) in [
        (&[256.][..], "rebase", 0.002, "anchor_ready"),
        (&[256.], "view", 49., "anchor_ready"),
        (&[256.], "rebase", 95., "anchor_error"),
        // No free worker for a third job of the same driver
        (&[256., 512.], "rebase", 0.002, "anchor_error"),
    ] {
        let mut wanted = vec![expected];
        wanted.resize(1 + blocks.len(), "terrain_ready");
        assert_eq!(together(&mut driver, blocks, purpose, lat), wanted);
    }
    for (blocks, purpose, lat, expected) in [
        (&[256.][..], "teleport", 0.002, "anchor_ready"),
        (&[256., 512.], "teleport", 0.002, "anchor_error"),
        // Too far away for a drive, whatever the game calls it
        (&[256.], "rebase", 0.5, "anchor_error"),
    ] {
        let mut wanted = vec![expected];
        wanted.resize(1 + blocks.len(), "terrain_error");
        assert_eq!(together(&mut driver, blocks, purpose, lat), wanted);
    }
    stop(&mut server);
}

#[test]
fn pose_and_terrain_commit_adopt_only_the_drivers_pending_frames() {
    fn follow(s: &mut TcpStream, id: u64, aid: u64, expected: &str) -> Value {
        send(
            s,
            json!({"type":"prepare_terrain","requestId":id,"anchorId":aid,"cx":512,"cy":0}),
        );
        let reply = receive(s, expected);
        assert_eq!(reply["requestId"], id);
        assert_eq!(reply["anchorId"], aid);
        reply
    }

    let root = fixture();
    let (mut server, port, sid) = launch(&root.0);
    let dir = root.0.join("game/temp/beamngEarth").join(&sid);
    let mut driver = connect(port);
    let lease = hello(&mut driver, &sid);
    let first = prepare(&mut driver, 30, "", 0., "anchor_ready");
    assert_eq!(first["anchorId"], 1);
    assert_eq!(first["terrain"]["terrainTicket"], 1);

    // No commit_anchor. Only the client that prepared this frame can adopt it.
    let pose = json!({"type":"pose","anchorId":1,"x":0.,"y":0.,"z":1500.,"vx":0.,"vy":0.,
        "lat":0.,"lon":0.,"speed":0.,"follow":true});
    let mut other = connect(port);
    assert_ne!(hello(&mut other, &sid), lease);
    send(&mut other, pose.clone());
    follow(&mut other, 31, 1, "terrain_error");

    send(&mut driver, pose.clone());
    let gravity = receive(&mut driver, "gravity");
    assert_eq!(
        gravity,
        json!({"type":"gravity","v":1,"g":9.7756954,"lat":0.,"lon":0.,"h":1500.,"source":"normal"})
    );
    assert_eq!(hello(&mut driver, &sid), lease);
    assert_eq!(receive(&mut driver, "gravity"), gravity);
    send(&mut driver, pose.clone());
    let next = prepare(&mut driver, 32, "rebase", 0.002, "anchor_ready");
    assert_eq!(next["anchorId"], 2);
    assert_eq!(next["provisional"], false);
    assert_eq!(next["terrain"]["terrainTicket"], 2);
    assert_eq!(next["terrain"]["cx"], 0.);
    assert_eq!(next["terrain"]["cy"], 0.);

    // The game may confirm the installed terrain before the next pose arrives.
    // A queued pose from the old frame must leave the new frame active.
    let installed = json!({"type":"commit_terrain","anchorId":2,"cx":0,"cy":0});
    send(&mut other, installed.clone());
    follow(&mut other, 33, 2, "terrain_error");
    send(&mut driver, installed);
    send(&mut driver, pose);
    follow(&mut driver, 34, 1, "terrain_error");
    let moved = follow(&mut driver, 35, 2, "terrain_ready");
    assert_eq!(moved["terrainTicket"], 3);
    assert_eq!(moved["cx"], 512.);
    assert_eq!(moved["cy"], 0.);
    assert_eq!(
        moved["ter"],
        format!("/temp/beamngEarth/{sid}/hm_2_512_0_2.ter")
    );

    for (ticket, stem) in [(1, "hm_1_0_0_0"), (2, "hm_2_0_0_1"), (3, "hm_2_512_0_2")] {
        let paths = ["png", "ter"].map(|ext| dir.join(format!("{stem}.{ext}")));
        assert!(paths.iter().all(|p| p.is_file()));
        release(&mut driver, ticket, &paths);
    }
    stop(&mut server);
}

#[test]
fn offline_switch_uses_the_installed_pack_and_freezes_the_filter() {
    let scratch = fixture();
    let cache = scratch.0.join("cache");
    let selected = cache.join("dem/decoded/v5m3/f858b3afb604ec39/g1bn");
    fs::create_dir_all(selected.parent().unwrap()).unwrap();
    fs::rename(scratch.0.join("dem"), &selected).unwrap();
    let switch = cache.join("cdn/cdn.json");
    fs::create_dir_all(switch.parent().unwrap()).unwrap();
    fs::write(
        &switch,
        br#"{"dem":{"bngmt":{"enabled":true,"release":" 0.0.13 "}}}"#,
    )
    .unwrap();
    let (mut server, port, sid) = configured(&scratch.0, |cmd| {
        cmd.env("BNE_LIDARBC", "1").env("BNE_HRDEM_NEAR", "1");
    });
    // Changing the offline switch during play cannot change the identity
    // of the terrain or ground workers that already own this session.
    fs::write(
        &switch,
        br#"{"dem":{"bngmt":{"enabled":true,"release":"0.0.14"}}}"#,
    )
    .unwrap();
    let mut player = connect(port);
    hello(&mut player, &sid);
    let ready = prepare(&mut player, 7, "", 0., "anchor_ready");
    assert_eq!(ready["groundZ"], 1500.);
    let file = scratch.0.join("game").join(
        ready["terrain"]["ter"]
            .as_str()
            .unwrap()
            .trim_start_matches('/'),
    );
    let mut digest = Sha256::new();
    std::io::copy(&mut fs::File::open(file).unwrap(), &mut digest).unwrap();
    assert_eq!(
        format!("{:x}", digest.finalize()),
        "6077ccafc6c43d3fa4fdfea363ec1f19fbbc1e7e8908f147784cffb67b0cde6a"
    );
    commit(&mut player, 1);
    send(
        &mut player,
        json!({"type":"ground","id":8,"anchorId":1,"pts":[0,0]}),
    );
    assert_eq!(receive(&mut player, "ground_result")["z"], json!([1500.]));
    stop(&mut server);
}

fn manual_command(root: &Path) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_earth-launcher"));
    cmd.current_dir(root)
        .env_clear()
        .env("HOME", root)
        .env("USERPROFILE", root)
        .env("LOCALAPPDATA", root)
        .env("BNE_DEM_ZOOM", "14")
        .env("BNGE_PINNED_DEM", root.join("dem"))
        .args([
            "--no-game",
            "--keep-mod",
            "--no-update-check",
            "--user-dir",
            "game",
            "--",
            "--port",
            "0",
            "--offline",
            "--imagery",
            "off",
            "--surface",
            "off",
            "--airports",
            "off",
            "--near-visual",
            "terrain",
            "--cache-dir",
            "cache",
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped());
    #[cfg(windows)]
    cmd.env("SystemRoot", env::var_os("SystemRoot").unwrap());
    cmd
}

#[test]
fn manual_host_supervises_a_real_server_and_keeps_the_installed_mod() {
    let scratch = fixture();
    let root = &scratch.0;
    let marker = root.join("game/mods/unpacked/beamng_earth/sentinel");
    fs::create_dir_all(marker.parent().unwrap()).unwrap();
    fs::write(&marker, b"installed").unwrap();
    let data = earth_launcher::app_settings::data_dir(root, Some(root.as_os_str()), cfg!(windows))
        .unwrap();
    let logs = data.join("logs");
    fs::create_dir_all(&logs).unwrap();
    fs::write(data.join("app.json"), b"{}").unwrap();
    let (mut launcher, port, sid) = spawn_ready(manual_command(root));
    let mut peer = connect(port);
    hello(&mut peer, &sid);
    let log = logs.join("cached-server.log");
    let first = fs::read(&log).unwrap();
    assert!(earth_launcher::monitor::listening(&first, i64::from(port)));
    // A second supervisor must not rotate the first child's live log.
    let conflict = manual_command(root).output().unwrap();
    assert!(!conflict.status.success());
    assert!(String::from_utf8_lossy(&conflict.stderr).contains("lock cached server log"));
    assert_eq!(fs::read(&log).unwrap(), first);
    let ready = prepare(&mut peer, 1, "", 0., "anchor_ready");
    assert_eq!(ready["groundZ"], 1500.);
    commit(&mut peer, 1);
    let dir = root.join("game/temp/beamngEarth").join(&sid);
    release(
        &mut peer,
        1,
        &[dir.join("hm_1_0_0_0.ter"), dir.join("hm_1_0_0_0.png")],
    );
    drop(peer);
    stop(&mut launcher);
    assert!(TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_err());
    assert_eq!(fs::read(&marker).unwrap(), b"installed");
    assert_eq!(fs::read(data.join("app.json")).unwrap(), b"{}");
    let (mut next, _, new_sid) = spawn_ready(manual_command(root));
    assert_ne!(sid, new_sid);
    stop(&mut next);
}

#[test]
fn manual_host_reports_an_unavailable_child_without_touching_the_mod() {
    let scratch = fixture();
    let root = &scratch.0;
    let out = manual_command(root)
        .env("BNGE_PINNED_DEM", root.join("missing"))
        .output()
        .unwrap();
    assert!(!out.status.success());
    assert!(out.stdout.is_empty());
    assert!(
        String::from_utf8_lossy(&out.stderr).contains("zoom 10"),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(!root.join("game/temp").exists());
}

#[cfg(all(feature = "bundled-mod", not(all(windows, feature = "embedded-mod"))))]
fn bundled_command(root: &Path) -> Command {
    let package = root.join("app bundle");
    let exe = package.join(if cfg!(windows) {
        "earth-launcher.exe"
    } else {
        "earth-launcher"
    });
    if !exe.exists() {
        fs::create_dir_all(&package).unwrap();
        fs::copy(env!("CARGO_BIN_EXE_earth-launcher"), &exe).unwrap();
    }
    let manual = manual_command(root);
    let mut cmd = Command::new(exe);
    cmd.current_dir(root)
        .env_clear()
        .envs(manual.get_envs().filter_map(|(k, v)| Some((k, v?))))
        .args(manual.get_args().filter(|arg| *arg != "--keep-mod"))
        .stdin(Stdio::null())
        .stdout(Stdio::piped());
    cmd
}

#[cfg(all(feature = "bundled-mod", not(all(windows, feature = "embedded-mod"))))]
fn bundle(root: &Path) {
    let dir = root.join("app bundle/mod");
    for (file, data) in [
        (
            "beamng_earth/scripts/beamng_earth/modScript.lua",
            "-- bundled",
        ),
        ("beamng_earth/levels/beamng_earth/info.json", "{}"),
        ("texture_sources/textures.json", r#"{"textures":{}}"#),
    ] {
        let path = dir.join(file);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, data).unwrap();
    }
}

#[cfg(all(feature = "bundled-mod", not(all(windows, feature = "embedded-mod"))))]
#[test]
fn manual_installs_only_the_executable_bundle_before_starting_the_server() {
    let scratch = fixture();
    let root = &scratch.0;
    bundle(root);
    let script = "scripts/beamng_earth/modScript.lua";
    let decoy = root.join("mod/beamng_earth").join(script);
    fs::create_dir_all(decoy.parent().unwrap()).unwrap();
    fs::write(decoy, "-- wrong").unwrap();
    let profile = root.join("second profile");
    fs::create_dir(&profile).unwrap();
    let mut cmd = bundled_command(root);
    cmd.arg("--user-dir").arg(&profile);
    let (mut launcher, port, sid) = spawn_ready(cmd);
    let installed = profile.join("mods/unpacked/beamng_earth");
    assert_eq!(fs::read(installed.join(script)).unwrap(), b"-- bundled");
    assert_eq!(
        fs::read(installed.join(".bne_textures.json")).unwrap(),
        b"{}"
    );
    assert!(!root.join("game/mods").exists());
    let mut peer = connect(port);
    hello(&mut peer, &sid);
    let ready = prepare(&mut peer, 1, "", 0., "anchor_ready");
    assert_eq!(ready["groundZ"], 1500.);
    commit(&mut peer, 1);
    drop(peer);
    stop(&mut launcher);
}

#[cfg(all(feature = "bundled-mod", not(all(windows, feature = "embedded-mod"))))]
#[test]
fn missing_or_invalid_sources_and_unusable_mirror_never_replace_the_mod() {
    let scratch = fixture();
    let root = &scratch.0;
    let marker = root.join("game/mods/unpacked/beamng_earth/sentinel");
    fs::create_dir_all(marker.parent().unwrap()).unwrap();
    fs::write(&marker, b"installed").unwrap();
    let refuses = |mut command: Command, message: &str| {
        let out = when_not_busy(|| command.output());
        let err = String::from_utf8_lossy(&out.stderr);
        assert!(!out.status.success() && err.contains(message), "{err}");
        assert!(out.stdout.is_empty());
        assert_eq!(fs::read(&marker).unwrap(), b"installed");
    };
    refuses(bundled_command(root), "missing bundled mod file");
    bundle(root);
    let mut missing = bundled_command(root);
    missing.env("BNGE_PINNED_DEM", root.join("none"));
    refuses(missing, "zoom 10");
    fs::write(
        root.join("app bundle/mod/texture_sources/textures.json"),
        r#"{"textures":{"art/file.dds":{"source":"missing.png","format":"BC7","role":"data"}}}"#,
    )
    .unwrap();
    refuses(bundled_command(root), "missing.png");
}

#[cfg(all(feature = "bundled-mod", target_os = "linux"))]
#[test]
fn direct_launch_uses_the_served_profile_and_reaps_on_early_exit() {
    use std::{net::TcpListener, os::unix::fs::PermissionsExt};
    let scratch = fixture();
    let root = &scratch.0;
    let bin = root.join("copy with spaces/BinLinux");
    let exe = bin.join("BeamNG.drive.x64");
    fs::create_dir_all(&bin).unwrap();
    let current = root.join("user data/current");
    fs::create_dir_all(current.join("temp")).unwrap();
    let stale = current.join("temp/beamngearth_gcpatch_on");
    fs::write(&stale, b"old").unwrap();
    let guard = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let port = guard.local_addr().unwrap().port();
    let run = || {
        Command::new(env!("CARGO_BIN_EXE_earth-launcher"))
            .current_dir(root)
            .env_clear()
            .env("HOME", root)
            .env("SteamAppId", "should-be-removed")
            .env("APPIMAGE", "old")
            .env("LD_LIBRARY_PATH_ORIG", "original")
            .env("BNGE_PINNED_DEM", root.join("dem"))
            .args([
                "--keep-mod",
                "--no-gcpatch",
                "--no-beammp",
                "--no-update-check",
                "--launch",
                "direct",
                "--game-dir",
            ])
            .arg(bin.parent().unwrap())
            .args([
                "--user-dir",
                "game",
                "--",
                "--offline",
                "--port",
                &port.to_string(),
                "--user-dir",
            ])
            .arg(&current)
            .args([
                "--near-visual",
                "terrain",
                "--imagery",
                "off",
                "--airports",
                "off",
                "--surface",
                "off",
                "--cache-dir",
                "cache",
            ])
            .stdin(Stdio::null())
            .output()
            .unwrap()
    };
    let missing = run();
    assert!(!missing.status.success());
    assert!(String::from_utf8_lossy(&missing.stderr).contains("missing or not executable"));
    fs::write(
        &exe,
        br#"#!/bin/sh
printf '%s\n' "$PWD" "$@" "$SteamAppId" "$APPIMAGE" "$LD_LIBRARY_PATH" > "$HOME/observed"
exit 0
"#,
    )
    .unwrap();
    fs::set_permissions(&exe, fs::Permissions::from_mode(0o700)).unwrap();
    // The server cannot bind yet. No game or profile action is allowed.
    let blocked = run();
    assert!(!blocked.status.success());
    assert!(!root.join("observed").exists() && stale.exists());
    drop(guard);
    let closed = run();
    let error = String::from_utf8_lossy(&closed.stderr);
    assert!(
        !closed.status.success() && error.contains("closed during startup"),
        "{error}"
    );
    assert_eq!(
        fs::read_to_string(root.join("observed")).unwrap(),
        format!(
            "{}\n-noLoadShaderCache\n-nosteam\n-userpath\n{}\n-bngeport\n{port}\n\n\noriginal\n",
            bin.parent().unwrap().display(),
            current.parent().unwrap().display()
        )
    );
    assert!(!stale.exists());
    assert!(TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_err());
}

#[test]
fn profile_warning_is_private_and_never_changes_the_output_path() {
    let root = fixture();
    let served = root.0.join("game");
    let other = root.0.join("Mikołaj").join("BeamNG.drive").join("current");
    fs::create_dir_all(&other).unwrap();
    let data =
        earth_launcher::app_settings::data_dir(&root.0, Some(root.0.as_os_str()), cfg!(windows))
            .unwrap();
    fs::create_dir_all(&data).unwrap();
    let prefs = data.join("app.json");
    let saved = br#"{"gameUserDir":"unchanged","unknownSetting":true}"#;
    fs::write(&prefs, saved).unwrap();
    let (mut server, port, sid) = launch(&root.0);
    let mut driver = connect(port);
    let mut second = connect(port);
    let greet = |s: &mut TcpStream, profile: Value| {
        send(
            s,
            json!({"type":"hello","protocol":4,"format":4,"streamLease":1,
            "terrainFiles":1,"geoTiles":17,"roadGeo":1,"cloudCtl":1,"userPath":profile}),
        );
    };
    let mut quiet = vec![
        json!(null),
        json!(false),
        json!(" "),
        json!(served.join(".")),
        json!(root.0.join("absent")),
        json!(root.0.join("dem/10/512/512.f32z")),
    ];
    #[cfg(unix)]
    {
        let link = root.0.join("alias");
        std::os::unix::fs::symlink(&served, &link).unwrap();
        quiet.push(json!(link));
    }
    #[cfg(windows)]
    quiet.push(json!(root.0.join("GAME")));
    for path in quiet {
        greet(&mut driver, path);
        assert_eq!(receive(&mut driver, "hello")["sessionId"], sid);
    }
    greet(&mut second, json!(format!("  {}/  ", other.display())));
    let mismatch = receive(&mut second, "user_dir_mismatch");
    assert_eq!(
        mismatch,
        json!({"type":"user_dir_mismatch","game":other,"server":served,"saved":false})
    );
    assert_eq!(receive(&mut second, "hello")["sessionId"], sid);
    hello(&mut driver, &sid);
    let response = prepare(&mut driver, 70, "teleport", 0., "anchor_ready");
    let terrain = response["terrain"]["ter"]
        .as_str()
        .unwrap()
        .trim_start_matches('/');
    assert!(served.join(terrain).is_file());
    assert!(!other.join("temp").exists());
    assert_eq!(fs::read(prefs).unwrap(), saved);
    stop(&mut server);
}

fn cache_command(root: &Path, choice: &str) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_earth-launcher"));
    cmd.current_dir(root)
        .env_clear()
        .env("HOME", root)
        .env("USERPROFILE", root)
        .env("LOCALAPPDATA", root)
        .env("BNE_DEM_ZOOM", "14")
        .env("BNGE_PINNED_DEM", root.join("dem"))
        .args([
            "--no-game",
            "--keep-mod",
            "--user-dir",
            "game",
            "--cache-dir",
            choice,
            "--",
            "--port",
            "0",
            "--offline",
            "--imagery",
            "off",
            "--surface",
            "off",
            "--airports",
            "off",
            "--near-visual",
            "terrain",
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped());
    #[cfg(windows)]
    cmd.env("SystemRoot", env::var_os("SystemRoot").unwrap());
    cmd
}

#[test]
fn supervisor_remembers_and_resets_only_the_explicit_cache_choice() {
    let scratch = fixture();
    let root = &scratch.0;
    let app = earth_launcher::app_settings::data_dir(root, Some(root.as_os_str()), cfg!(windows))
        .unwrap();
    fs::create_dir_all(&app).unwrap();
    let file = app.join("app.json");
    fs::write(
        &file,
        r#"{"z":[true,{"a":"雪"}],"cacheDir":"old","gameDir":"keep"}"#,
    )
    .unwrap();
    let (mut server, port, sid) = spawn_ready(cache_command(root, "  \"~/other/../new folder\"  "));
    let mut peer = connect(port);
    hello(&mut peer, &sid);
    let path = root.join("new folder");
    assert!(path.is_dir());
    assert!(!root.join("other").exists());
    assert_eq!(
        earth_launcher::app_settings::AppSettings::read(&app).cache_dir(),
        Some(path.as_path())
    );
    let saved = fs::read(&file).unwrap();
    // A second supervisor cannot commit a different choice while this one runs.
    let conflict = cache_command(root, "another").output().unwrap();
    assert!(!conflict.status.success());
    assert_eq!(fs::read(&file).unwrap(), saved);
    assert!(!root.join("another").exists());
    drop(peer);
    stop(&mut server);
    let mut cmd = cache_command(root, "X:bad");
    cmd.args(["--cache-d", "cache"]);
    let (mut once, _, _) = spawn_ready(cmd);
    stop(&mut once);
    assert_eq!(fs::read(&file).unwrap(), saved);
    let (mut reset, _, _) = spawn_ready(cache_command(root, " DeFaUlt "));
    stop(&mut reset);
    assert_eq!(fs::read_to_string(&file).unwrap().replace("\r\n","\n"),
        "{\n  \"z\": [\n    true,\n    {\n      \"a\": \"\\u96ea\"\n    }\n  ],\n  \"gameDir\": \"keep\"\n}");
    assert!(path.is_dir());
}

#[test]
fn failed_cache_changes_do_not_discard_settings() {
    let scratch = fixture();
    let root = &scratch.0;
    let app = earth_launcher::app_settings::data_dir(root, Some(root.as_os_str()), cfg!(windows))
        .unwrap();
    fs::create_dir_all(&app).unwrap();
    let file = app.join("app.json");
    let original = br#"{"cacheDir":"working","unknown":true}"#;
    fs::write(&file, original).unwrap();
    fs::write(root.join("file"), b"blocked").unwrap();
    for name in ["file/child", "D:bad"] {
        let bad = cache_command(root, name).output().unwrap();
        assert!(!bad.status.success());
        assert_eq!(fs::read(&file).unwrap(), original);
    }
    let bad = cache_command(root, "inactive")
        .args(["--user-dir", "absent"])
        .output()
        .unwrap();
    assert!(!bad.status.success());
    assert!(!root.join("inactive").exists());
    assert_eq!(fs::read(&file).unwrap(), original);
    #[cfg(unix)]
    {
        let other = app.join("other.json");
        fs::rename(&file, &other).unwrap();
        std::os::unix::fs::symlink(&other, &file).unwrap();
        assert!(!cache_command(root, "linked")
            .output()
            .unwrap()
            .status
            .success());
        assert!(file.is_symlink());
        assert_eq!(fs::read(&other).unwrap(), original);
        fs::remove_file(&file).unwrap();
    }
    fs::write(&file, b"{").unwrap();
    let bad = cache_command(root, "never").output().unwrap();
    assert!(!bad.status.success());
    assert_eq!(fs::read(&file).unwrap(), b"{");
    assert!(!root.join("never").exists());
}
