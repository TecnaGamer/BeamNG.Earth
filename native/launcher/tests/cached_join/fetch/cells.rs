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
                let [first, last] = [first, last].map(|n| n.parse::<usize>().unwrap());
                [first, last.min(file.len() - 1)]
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
    Session::new(worker_command(root, tiles, more))
}

fn worker_command(root: &Scratch, tiles: &Host, more: &str) -> Command {
    let mut cmd = command(&root.0, tiles, more);
    let fake = std::path::absolute(env!("CARGO_BIN_EXE_fake-session-worker")).unwrap();
    cmd.env_remove("BNGEARTH_FETCH_ELEVATION")
        .env("BNGE_PINNED_DEM", root.0.join("dem"))
        .env("BNGEARTH_JOB_WORKER", json!([fake, root.0]).to_string())
        .env("BNGEARTH_FETCH_CELLS", "1")
        .env("BNGE_CDN_SWITCH", format!("{}/cdn.json", tiles.0))
        .env("BNE_V2_CIP_URL", &tiles.0)
        .env("BNE_OSMTAGS_BASE", format!("{}/osmtags", tiles.0))
        // In a wrong form: the worker gets the one that this server has chosen.
        .env("BNGE_OVERTURE_RELEASE", "2026")
        .env("BNE_V2_CIP_BUILD", "");
    cmd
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

/// What the build leaves out, from the same host: a tile of the archive "base",
/// and a picture of the ground cover.
fn others(files: &mut Files) {
    let mut tile = one_section();
    tile[..6].copy_from_slice(b"BNWT\x02\x00");
    tile.remove(12); // the letter
    let part = build(&tile).remove(&format!("/cip1/{BUILD}{PART}"));
    files.insert(format!("{SECOND}/base.p0.pmtiles"), part.unwrap());
    for (name, source, layers) in [
        ("base", "parquet", "water land_use infrastructure"),
        ("transportation", "pmtiles2", "roads connectors road_routes"),
        ("buildings", "pmtiles2", "buildings building_parts"),
        ("places", "pmtiles2", "places"),
    ] {
        let layers: Vec<_> = layers.split(' ').collect();
        let index = json!({
            "format": "bnwt", "version": 2, "content": 1, "release": "2026-12-16.0",
            "archive": name, "source": source, "layers": layers,
            "coverage": [[0, 0, 16383, 16383]],
            "parts": [{"file": format!("{name}.p0.pmtiles"), "first": CELL, "last": CELL}],
        });
        files.insert(
            format!("{SECOND}/{name}.c1.index.json"),
            index.to_string().into(),
        );
    }
    let switch: &mut Vec<u8> = files.get_mut("/cdn.json").unwrap();
    let mut doc: Value = serde_json::from_slice(switch).unwrap();
    doc["bnwt"] = json!({"enabled": true, "release": "2026-12-16.0"});
    *switch = doc.to_string().into();
    files.insert(PICTURE.into(), vec![7; 300_000]);
}

const SECOND: &str = "/bnwt2/2026-12-16.0";
/// In small letters, as this host reads it.
const PICTURE: &str = "/cover/esa_worldcover_10m_2021_v200_n45e006_map.tif";

/// A session whose worker asks for this with every block.
fn asking(root: &Scratch, tiles: &Host, archive: &str, key: [u32; 3]) -> Session {
    let plan = json!({"jobs": vec!["ask 1"; 8], "archive": archive, "keys": [key]});
    fs::write(root.0.join("plan.json"), plan.to_string()).unwrap();
    let mut cmd = worker_command(root, tiles, "");
    cmd.env("BNGEARTH_WORLDCOVER_URL", format!("{}/cover", tiles.0));
    Session::new(cmd)
}

#[test]
fn a_worker_gets_what_the_build_leaves_out() {
    let mut files = build(&one_section());
    others(&mut files);
    let tiles = host(files, Arc::default());
    let root = fixture();
    let raw = root.0.join("cache/mapdata/raw");
    let Session(mut server, _, mut player) = asking(&root, &tiles, "base", [12, 2047, 2047]);
    receive(&mut player, "anchor_ready");
    let folder = raw.join("bnwt/2026-12-16.0/base/tiles/14");
    let read = |x: u16, y: u16| fs::read(folder.join(format!("{x}/{y}.bnwt"))).unwrap();
    assert!(read(8191, 8191).starts_with(b"BNWT"));
    let rest = (8188..8192).flat_map(|x| (8188..8192).map(move |y| (x, y)));
    assert_eq!(rest.filter(|&(x, y)| read(x, y).is_empty()).count(), 15);
    stop(&mut server);
    let Session(mut server, _, mut player) = asking(&root, &tiles, "worldcover", [16, 1742, 1]);
    receive(&mut player, "anchor_ready");
    let picture = raw.join("worldcover/v200-2021/N45E006");
    let size = fs::read_to_string(picture.join("size")).unwrap();
    assert_eq!(size, "300000");
    let block = fs::read(picture.join("1.blk")).unwrap();
    assert_eq!(block.len(), 300_000 - (256 << 10));
    stop(&mut server);
    let starts = seen(&root).into_iter().filter(|l| l.get("start").is_some());
    let second: Vec<_> = starts.map(|l| l["second"].clone()).collect();
    assert_eq!(second, [&*tiles.0, &tiles.0]);
    assert!(!log(&root).contains("no second archives"));
}

/// The road tags of the player's place, in one file whose tiles are for the zoom 12.
fn tags(files: &mut Files) -> Vec<u8> {
    // PMTiles' number of 12/2047/2047, and what flate2 makes of "OTG1".
    let id = 8_388_607u32;
    let tile = vec![0xf3, 0x0f, 0x71, 0x37, 0x04, 0x00];
    let mut part = build(&tile)
        .remove(&format!("/cip1/{BUILD}{PART}"))
        .unwrap();
    part[100..102].fill(12);
    // The directory's first number; it takes four bytes in both zooms.
    for (i, byte) in part[128..132].iter_mut().enumerate() {
        let more = if i < 3 { 128 } else { 0 };
        *byte = (id >> (7 * i)) as u8 & 127 | more;
    }
    let doc = json!({"format": 1, "zoom": 12, "built": "2026-12-27T22:36:48Z", "parts": [
        {"archive": "one/tags.pmtiles", "first": id, "last": id, "bytes": part.len()},
    ]});
    files.insert("/osmtags/manifest.json".into(), doc.to_string().into());
    files.insert("/osmtags/one/tags.pmtiles".into(), part);
    tile
}

#[test]
fn a_worker_gets_the_road_tags() {
    let mut files = build(&one_section());
    let tile = tags(&mut files);
    let tiles = host(files, Arc::default());
    let root = fixture();
    let key = [12, 2047, 2047];
    let Session(mut server, _, mut player) = asking(&root, &tiles, "osmtags", key);
    receive(&mut player, "anchor_ready");
    stop(&mut server);
    let folder = root.0.join("cache/pagesdata/osmtags");
    let got = fs::read(folder.join("2026_12_27T22_36_48Z/tiles/2047_2047.otg"));
    assert_eq!(got.unwrap(), tile);
    assert!(folder.join("manifest.json").is_file());
    assert_eq!(seen(&root)[0]["tags"], "2026-12-27T22:36:48Z");
    let log = log(&root);
    assert!(
        log.contains("map cells: road tags of 2026-12-27T22:36:48Z"),
        "{log}"
    );
    assert!(!log.contains("does not take"), "{log}");
    // A worker without them. The line comes once.
    let plan = json!({"starts": ["good", "other tags"]});
    let Session(mut server, _, mut player) = worker(&root, &tiles, plan, "");
    receive(&mut player, "anchor_ready");
    stop(&mut server);
    let log = self::log(&root);
    let line = "the worker does not take the road tags of 2026-12-27T22:36:48Z, \
                blocks have what is on disk: it says null";
    assert_eq!(log.matches(line).count(), 1, "{log}");
    // Switched off as for the Python server.
    tiles.1.lock().unwrap().clear();
    fs::write(root.0.join("plan.json"), "{}").unwrap();
    let mut cmd = worker_command(&root, &tiles, "");
    cmd.env("BNE_OSMTAGS_SHARDS", "off");
    let Session(mut server, _, mut player) = Session::new(cmd);
    receive(&mut player, "anchor_ready");
    stop(&mut server);
    let lines = seen(&root);
    let start = lines.iter().rev().find(|l| l.get("start").is_some());
    assert_eq!(start.unwrap()["tags"], Value::Null);
    let asked = tiles.1.lock().unwrap();
    assert!(
        !asked.iter().any(|name| name.starts_with("/osmtags")),
        "{asked:?}"
    );
}

#[test]
fn a_worker_gets_its_elevation() {
    const PNG: &[u8] = b"\x89PNG\r\n\x1a\n some pixels IEND\xaeB`\x82";
    let tiles = host(build(&one_section()), Arc::default());
    let mut all = files(&[512, 640], false, LIST);
    all.insert("terrarium/11/1/2.png".into(), PNG.into());
    let packs = Host::new(all, "-", |_| unreachable!());
    // An empty cache, and the options that only a worker can serve. The raw ground beside it does
    // not read the two tiles that the worker asks for.
    let root = empty();
    let dem = root.0.join("cache/dem");
    for (archive, key, switch, pack, file) in [
        (
            "elevation",
            [10, 640, 511],
            "",
            "10/80/63.bngp",
            "mapterhorn/0.0.13/10/640/511.webp",
        ),
        // Without the map cells it still asks for elevation.
        (
            "elevation-sea",
            [11, 1, 2],
            "off",
            "terrarium/11/1/2.png",
            "aws-terrarium/11/1/2.png",
        ),
    ] {
        let plan = json!({"jobs": vec!["ask 1"; 8], "archive": archive, "keys": [key]});
        fs::write(root.0.join("plan.json"), plan.to_string()).unwrap();
        let _ = fs::remove_file(root.0.join("seen"));
        let mut cmd = worker_command(&root, &tiles, "--surface on --roads on --grading on");
        cmd.env_remove("BNGE_PINNED_DEM")
            .env("BNGEARTH_FETCH_ELEVATION", "1")
            .env("BNGE_CDN_BASE", &packs.0)
            .env("BNE_V2_CIP", switch);
        let Session(mut server, _, mut player) = Session::new(cmd);
        receive(&mut player, "anchor_ready");
        let begun = Instant::now();
        while !seen(&root).iter().any(|line| line["heard"]["ok"] == true) {
            assert!(begun.elapsed() < TIMEOUT, "{archive}: {}", log(&root));
            thread::sleep(Duration::from_millis(5));
        }
        stop(&mut server);
        let start = seen(&root).swap_remove(0);
        let told = |name: &str| start["cells"][name].as_str().unwrap_or("-").to_owned();
        let told = ["BNE_V2_CIP", "BNGEARTH_ASK_ELEVATION", "BNGE_DEM_CDN"].map(told);
        let cells = if switch == "off" { switch } else { "on" };
        assert_eq!(told, [cells, "1", "0.0.13"]);
        // The address of the host here would end the start of a real worker.
        assert_eq!(start["base"], "https://tiles.tgforever.net");
        assert!(dem.join(file).is_file(), "{archive}");
        assert_eq!(packs.asked().iter().filter(|p| *p == pack).count(), 1);
    }
}

#[test]
fn a_worker_is_told_when_there_are_no_second_archives() {
    let mut files = build(&one_section());
    others(&mut files);
    files.remove(&format!("{SECOND}/places.c1.index.json"));
    let tiles = host(files, Arc::default());
    let root = fixture();
    let Session(mut server, _, mut player) = asking(&root, &tiles, "base", [12, 2047, 2047]);
    receive(&mut player, "anchor_error");
    stop(&mut server);
    assert_eq!(seen(&root)[0]["second"], "off");
    let log = log(&root);
    let line = "map cells: no second archives: places: HTTP 404";
    assert!(log.contains(line), "{log}");
}

/// With the raw builder beside the worker (the flags of these tests switch it off).
const RAW: &str = "--grading on --gravity off";

#[test]
fn a_block_without_its_cells_is_an_error_and_the_next_one_works() {
    for more in ["", RAW] {
        let mut files = build(&one_section());
        files.retain(|name, _| !name.ends_with(PART));
        let tiles = host(files, Arc::default());
        let root = fixture();
        let plan = json!({"jobs": ["good", "ask 1", "good", "good"], "keys": [[14, 8191, 8191]]});
        let Session(mut server, _, mut player) = worker(&root, &tiles, plan, more);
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
}

#[test]
fn a_next_block_without_its_cells_is_an_error_and_no_raw_block_follows() {
    let mut files = build(&one_section());
    files.retain(|name, _| !name.ends_with(PART));
    let tiles = host(files, Arc::default());
    let root = fixture();
    let plan = json!({"jobs": ["good", "good", "ask 1"], "keys": [[14, 8191, 8191]]});
    let Session(mut server, _, mut player) = worker(&root, &tiles, plan, RAW);
    let aid = receive(&mut player, "anchor_ready")["anchorId"].clone();
    commit(&mut player, aid.as_u64().unwrap());
    send(
        &mut player,
        json!({"type":"prepare_terrain","requestId":2,"anchorId":aid,"cx":512,"cy":0}),
    );
    let error = receive(&mut player, "terrain_error");
    let why = "The map data of this place cannot be downloaded: HTTP 404";
    assert_eq!(
        (&error["requestId"], &error["error"]),
        (&json!(2), &json!(why))
    );
    // A raw block would start at once and be there by now.
    thread::sleep(Duration::from_secs(1));
    send(&mut player, json!({"type":"hello","protocol":4}));
    receive(&mut player, "hello");
    let names = cached(&root.0.join("game"));
    assert!(!names.contains("_512_0_"), "{names}");
    stop(&mut server);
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
