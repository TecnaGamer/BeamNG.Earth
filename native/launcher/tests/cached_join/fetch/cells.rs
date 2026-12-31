//! BNGEARTH_FETCH_CELLS: the cells around a new block come into the cache, and
//! the block does not wait for them.
use super::*;

const BUILD: &str = "2026-12-16.0/201352aeb0de6437";
/// PMTiles' number of 14/8191/8191, the north-west cell at 0 degrees.
const CELL: u64 = 134_217_727;

/// The files of a build with one cell, by their address.
fn build(cell: &[u8]) -> Files {
    let varint = |mut v: u64| {
        let mut out = vec![];
        while v > 127 {
            out.push(v as u8 | 128);
            v >>= 7;
        }
        out.push(v as u8);
        out
    };
    // One entry: number, run, length, offset.
    let root = [1, CELL, 1, cell.len() as u64, 1].map(varint).concat();
    let mut part = b"PMTiles\x03".to_vec();
    let start = 127 + root.len();
    for v in [
        127,
        root.len(),
        start,
        0,
        start,
        0,
        start,
        cell.len(),
        0,
        0,
        0,
    ] {
        part.extend((v as u64).to_le_bytes());
    }
    part.extend([1, 1, 1, 0, 14, 14]);
    part.resize(127, 0);
    part.extend(root);
    part.extend(cell);
    let inputs = include_str!("../../../../earthfast/world-host/src/cells/tests/inputs.json");
    let inputs: Value = serde_json::from_str(inputs).unwrap();
    let index = json!({
        "format": "cip", "version": 1, "archive": "cells", "release": "2026-12-16.0",
        "build": "201352aeb0de6437", "inputs": inputs, "coverage": [[0, 0, 16383, 16383]],
        "parts": [{"file": "one.pmtiles", "bytes": part.len(), "first": CELL, "last": CELL}],
    });
    let switch = json!({
        "dem": {"bngmt": {"enabled": true, "release": "0.0.13"}},
        "overture": {"release": "2026-12-16.0"},
        "cip": {"enabled": true, "release": "2026-12-16.0", "build": "201352aeb0de6437"},
    });
    [
        ("/cdn.json".into(), switch.to_string().into()),
        (
            format!("/cip1/{BUILD}/cells.index.json"),
            index.to_string().into(),
        ),
        (format!("/cip1/{BUILD}/one.pmtiles"), part),
    ]
    .into()
}

/// A host for these files. The part waits until the gate opens.
fn host(files: Files, gate: Arc<Mutex<()>>) -> Host {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let host = Host(
        format!("http://{}", listener.local_addr().unwrap()),
        Arc::default(),
    );
    let asked = host.1.clone();
    thread::spawn(move || {
        for mut stream in listener.incoming().map_while(Result::ok) {
            let mut head = String::new();
            let mut lines = BufReader::new(stream.try_clone().unwrap());
            while !head.ends_with("\r\n\r\n") && lines.read_line(&mut head).unwrap_or(0) > 0 {}
            let head = head.to_ascii_lowercase();
            let name = head.split(' ').nth(1).unwrap_or_default();
            asked.lock().unwrap().push(name.to_owned());
            let Some(file) = files.get(name) else {
                let head =
                    "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
                let _ = stream.write_all(head.as_bytes());
                continue;
            };
            let bytes = head.split_once("\r\nrange: bytes=").map(|(_, range)| {
                drop(gate.lock());
                assert!(!head.contains("\r\nif-match"), "{head}");
                let (first, last) = range.lines().next().unwrap().split_once('-').unwrap();
                [first, last].map(|n| n.parse::<usize>().unwrap())
            });
            let (status, body) = match bytes {
                Some([first, last]) => {
                    let size = file.len();
                    let range = format!("Content-Range: bytes {first}-{last}/{size}");
                    let status = format!("206 Partial Content\r\nETag: \"one\"\r\n{range}");
                    (status, &file[first..=last])
                }
                None => ("200 OK".to_owned(), &file[..]),
            };
            let size = body.len();
            let head = format!("HTTP/1.1 {status}\r\nContent-Length: {size}\r\n");
            let head = format!("{head}Connection: close\r\n\r\n");
            let _ = stream.write_all(&[head.as_bytes(), body].concat());
        }
    });
    host
}

fn one_section() -> Vec<u8> {
    let mut cell = b"BCIP\x01\x00\x01\x00\x01aB".to_vec();
    cell.extend([0; 8]);
    cell.extend([0x28, 0xb5, 0x2f, 0xfd]);
    cell
}

#[test]
fn the_cells_around_a_block_arrive_after_it() {
    let cell = one_section();
    let gate = Arc::new(Mutex::new(()));
    let tiles = host(build(&cell), gate.clone());
    let packs = Host::new(files(&[512], false, LIST), "-", |_| unreachable!());
    let root = empty();
    let start = |more: &str| {
        let mut cmd = command(&root.0, &packs, more);
        cmd.env_remove("BNGE_DEM_CDN")
            .env("BNGEARTH_FETCH_CELLS", "1")
            .env("BNGE_CDN_SWITCH", format!("{}/cdn.json", tiles.0))
            .env("BNE_V2_CIP_URL", &tiles.0);
        Session::new(cmd)
    };
    let shut = gate.lock().unwrap();
    let Session(mut server, _, mut player) = start("");
    // The host has not sent any cell yet.
    receive(&mut player, "anchor_ready");
    drop(shut);
    let folder = root
        .0
        .join("cache/mapdata/raw/cip")
        .join(BUILD)
        .join("cells");
    let file = |x: u16, y: u16| folder.join(format!("tiles/14/{x}/{y}.cip"));
    let wanted = || (8190..=8193).flat_map(|x| (8190..=8193).map(move |y| (x, y)));
    let begin = Instant::now();
    while !wanted().all(|(x, y)| file(x, y).is_file()) {
        assert!(begin.elapsed() < TIMEOUT, "{}", cached(&folder));
        thread::sleep(Duration::from_millis(10));
    }
    for (x, y) in wanted() {
        let want: &[u8] = if (x, y) == (8191, 8191) { &cell } else { &[] };
        assert_eq!(fs::read(file(x, y)).unwrap(), want, "{x}/{y}");
    }
    let names = std::mem::take(&mut *tiles.1.lock().unwrap());
    let places = ["cells.index.json", "one.pmtiles"].map(|n| format!("/cip1/{BUILD}/{n}"));
    assert_eq!(names[..2], ["/cdn.json", &places[0]]);
    assert!(names[2..].iter().all(|n| *n == places[1]), "{names:?}");
    let line = format!("Overture 2026-12-16.0, build {}, 1 parts", &BUILD[13..]);
    assert_eq!(log(&root), format!("earthd: map cells: {line}\n"));
    stop(&mut server);
    // All of it is there now: no request, with or without the network.
    for more in ["", "--offline"] {
        let Session(mut server, _, mut player) = start(more);
        receive(&mut player, "anchor_ready");
        stop(&mut server);
        assert_eq!(*tiles.1.lock().unwrap(), [""; 0]);
    }
}

/// A session whose blocks a (fake) worker builds from the cells of this host.
fn worker(root: &Scratch, tiles: &Host, plan: Value, more: &str) -> Session {
    fs::write(root.0.join("plan.json"), plan.to_string()).unwrap();
    let mut cmd = command(&root.0, tiles, more);
    let fake = std::path::absolute(env!("CARGO_BIN_EXE_fake-session-worker")).unwrap();
    cmd.env_remove("BNGEARTH_FETCH_ELEVATION")
        .env("BNGE_PINNED_DEM", root.0.join("dem"))
        .env("BNGEARTH_JOB_WORKER", json!([fake, root.0]).to_string())
        .env("BNGEARTH_FETCH_CELLS", "1")
        .env("BNGE_CDN_SWITCH", format!("{}/cdn.json", tiles.0))
        .env("BNE_V2_CIP_URL", &tiles.0)
        // In a wrong form: the worker gets the one that this server has chosen.
        .env("BNGE_OVERTURE_RELEASE", "2026")
        .env("BNE_V2_CIP_BUILD", "");
    Session::new(cmd)
}

fn seen(root: &Scratch) -> Vec<Value> {
    let text = fs::read_to_string(root.0.join("seen")).unwrap();
    let lines = text.lines().map(serde_json::from_str);
    lines.map(Result::unwrap).collect()
}

const PART: &str = "/one.pmtiles";

#[test]
fn a_worker_waits_for_its_cells() {
    let gate = Arc::new(Mutex::new(()));
    let tiles = host(build(&one_section()), gate.clone());
    let root = fixture();
    let plan = json!({"jobs": ["good", "ask 2"], "keys": [[14, 8191, 8191], [14, 700, 700]]});
    let shut = gate.lock().unwrap();
    let Session(mut server, line, mut player) = worker(&root, &tiles, plan, "");
    let begin = Instant::now();
    while !seen(&root).iter().any(|l| l["word"] == "ask 2") {
        assert!(begin.elapsed() < TIMEOUT);
        thread::sleep(Duration::from_millis(10));
    }
    thread::sleep(Duration::from_millis(300));
    assert!(seen(&root).iter().all(|l| l.get("heard").is_none()));
    drop(shut);
    receive(&mut player, "anchor_ready");
    let seen = seen(&root);
    let heard: Vec<_> = seen.iter().filter_map(|l| l.get("heard")).collect();
    assert_eq!(heard.len(), 2, "{line}");
    assert!(heard.iter().all(|h| h["ok"] == true));
    let (overture, name) = BUILD.split_once('/').unwrap();
    let want = json!({
        "BNE_V2_CIP": "on", "BNE_V2_CIP_BUILD": name, "BNGE_OVERTURE_RELEASE": overture,
        "BNGE_DEM_CDN": "0.0.13", "BNGEARTH_ASK_CELLS": "1",
    });
    assert_eq!(seen[0]["cells"], want);
    let log = log(&root);
    assert!(log.contains(", 2 questions for files, waited "), "{log}");
    stop(&mut server);
    // Without the network the worker has what is on disk, and asks for nothing.
    let plan = json!({"jobs": vec!["good"; 4]});
    tiles.1.lock().unwrap().clear();
    let Session(mut server, _, mut player) = worker(&root, &tiles, plan, "--offline");
    receive(&mut player, "anchor_ready");
    stop(&mut server);
    let lines = self::seen(&root);
    let start = lines.iter().rev().find(|l| l.get("start").is_some());
    let cells = &start.unwrap()["cells"];
    assert_eq!(
        (&cells["BNE_V2_CIP"], &cells["BNGEARTH_ASK_CELLS"]),
        (&json!("on"), &json!("0"))
    );
    assert_eq!(*tiles.1.lock().unwrap(), [""; 0]);
}

#[test]
fn a_block_without_its_cells_is_an_error_and_the_next_one_works() {
    let mut files = build(&one_section());
    files.retain(|name, _| !name.ends_with(PART));
    let tiles = host(files, Arc::default());
    let root = fixture();
    let plan = json!({"jobs": ["good", "ask 1", "good", "good"], "keys": [[14, 8191, 8191]]});
    let Session(mut server, _, mut player) = worker(&root, &tiles, plan, "");
    let error = receive(&mut player, "anchor_error");
    let why = "The map data of this place cannot be downloaded: HTTP 404";
    assert_eq!(
        (&error["requestId"], &error["error"]),
        (&json!(1), &json!(why))
    );
    let names = cached(&root.0.join("game"));
    assert!(!names.contains("hm_"), "{names}");
    go(&mut player, 2, 1.);
    assert_eq!(receive(&mut player, "anchor_ready")["requestId"], 2);
    stop(&mut server);
    // By a new worker: the first one may hold plans that lack the cell.
    assert_eq!(fs::read(root.0.join("starts")).unwrap().len(), 2);
}

#[test]
fn a_worker_that_does_not_take_the_build_works_without_it() {
    let tiles = host(build(&one_section()), Arc::default());
    let root = fixture();
    let plan = json!({"starts": ["other cells"]});
    let Session(mut server, _, mut player) = worker(&root, &tiles, plan, "");
    receive(&mut player, "anchor_ready");
    stop(&mut server);
    let log = log(&root);
    let line = "map cells: the worker does not take build 201352aeb0de6437, \
                blocks have what is on disk: pipeline differ";
    assert_eq!(log.matches(line).count(), 1, "{log}");
    // No cell is fetched ahead for it.
    let asked = tiles.1.lock().unwrap();
    assert!(!asked.iter().any(|name| name.ends_with(PART)), "{asked:?}");
}
