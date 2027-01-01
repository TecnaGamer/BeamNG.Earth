//! BNGEARTH_FETCH_ELEVATION: whole sessions with a small tile host on this
//! computer. All packs, the index and the file list are made here.
use super::*;
use std::{collections::BTreeMap, net::TcpListener, sync::Arc, sync::Mutex};

#[path = "fetch/cells.rs"]
mod cells;

/// A lossless WebP of 512 x 512 pixels with two heights in whole metres.
fn tile(low: u8, high: u8, is_high: impl Fn(i32, i32) -> bool) -> Vec<u8> {
    let (mut data, mut held, mut count) = (vec![0x2f], 0u32, 0);
    let mut bits = |value: u32, n: u32| {
        held |= value << count;
        count += n;
        while count >= 8 {
            data.push(held as u8);
            held >>= 8;
            count -= 8;
        }
    };
    bits(511, 14);
    bits(511, 14);
    // No alpha, version 0, no transform, no colour cache, one set of codes.
    bits(0, 1 + 3 + 1 + 1 + 1);
    // Terrarium: metres are 256 * red + green - 32768.
    bits(0b111, 3);
    bits(low.into(), 8);
    bits(high.into(), 8);
    for (symbol, n) in [(128, 8), (0, 8), (0, 8), (0, 8)] {
        bits(0b101, 3); // a code with one symbol takes no bits per pixel
        bits(symbol, n);
    }
    for i in 0..512 * 512 {
        bits(is_high(i % 512, i / 512).into(), 1);
    }
    bits(0, 7);
    data.resize(data.len().next_multiple_of(2), 0);
    let size = |n: usize| (n as u32).to_le_bytes();
    let (chunk, len) = (size(data.len()), size(data.len() + 12));
    [b"RIFF", &len[..], b"WEBPVP8L", &chunk, &data].concat()
}

type Files = BTreeMap<String, Vec<u8>>;

/// The host's files for the places of zoom 10 columns `xs` on the equator:
/// 100 m with a ridge. The survey tiles have sea in a corner on a coast.
fn files(xs: &[usize], coast: bool, list: &str) -> Files {
    let survey = tile(if coast { 0 } else { 99 }, 100, |x, y| x > 90 || y > 90);
    let ground = tile(100, 130, |x, _| (38..45).contains(&x));
    let bytes = |zoom: u32| (1usize << (2 * zoom.saturating_sub(3))).div_ceil(8);
    let start = |zoom: u32| 8 + (0..zoom).map(bytes).sum::<usize>();
    let mut index = vec![0; start(13)];
    index[..7].copy_from_slice(b"BNGI\x01\x03\x0c");
    let mut files = Files::new();
    for (zoom, body) in [(10u32, &survey), (12, &ground)] {
        for x in xs.iter().map(|x| x << (zoom - 10)) {
            let mid = 1 << (zoom - 1);
            for i in 0..4 {
                let (px, py) = ((x - i % 2) / 8, (mid - i / 2) / 8);
                let mut pack = [b"BNGP\x01\x03", &[zoom as u8, 0][..]].concat();
                pack.extend([px as u32, py as u32].map(u32::to_le_bytes).concat());
                for i in 0..64 {
                    // Only the four tiles at the place exist.
                    let (tx, ty) = (8 * px + i % 8, 8 * py + i / 8);
                    let there = tx + 1 >= x && tx <= x && ty + 1 >= mid && ty <= mid;
                    let len = if there { body.len() as u32 } else { 0 };
                    pack.extend([0, len].map(u32::to_le_bytes).concat());
                }
                pack.extend(body);
                files.insert(format!("{zoom}/{px}/{py}.bngp"), pack);
                let bit = (py << (zoom - 3)) + px;
                index[start(zoom) + bit / 8] |= 1 << (bit % 8);
            }
        }
    }
    files.insert("index.bin".into(), index);
    files.insert("download_urls.json".into(), list.into());
    files
}

const LIST: &str = r#"{"version":"0.0.13","items":[{"name":"6-3-4","max_zoom":17}]}"#;

/// The status line with the headers, the body, and how much of it is sent. After
/// a part of it the host closes the line, or says nothing more.
struct Reply(&'static str, Vec<u8>, usize, bool);

fn whole(head: &'static str, body: impl Into<Vec<u8>>) -> Reply {
    let body = body.into();
    let len = body.len();
    Reply(head, body, len, false)
}

type Script = fn(&[u8]) -> Reply;

/// Its address and the heads of all requests.
struct Host(String, Arc<Mutex<Vec<String>>>);

impl Host {
    /// `script` answers for the files with `part` in their name.
    fn new(files: Files, part: &'static str, script: Script) -> Self {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let host = Self(
            format!("http://{}", listener.local_addr().unwrap()),
            Arc::default(),
        );
        let (asked, files) = (host.1.clone(), Arc::new(files));
        // Lives as long as the test program.
        thread::spawn(move || {
            for stream in listener.incoming().map_while(Result::ok) {
                let (asked, files) = (asked.clone(), files.clone());
                thread::spawn(move || answer(stream, &asked, &files, (part, script)));
            }
        });
        host
    }

    /// The names of the files asked for since the last time, sorted.
    fn asked(&self) -> Vec<String> {
        let heads = std::mem::take(&mut *self.1.lock().unwrap());
        let mut names: Vec<_> = heads.iter().map(|head| name(head).to_owned()).collect();
        names.sort();
        names
    }
}

fn name(head: &str) -> &str {
    let paths = [
        "/dem/mapterhorn/0.0.13/",
        "/dem/mapterhorn/",
        "/elevation-tiles-prod/",
        ARCHIVES,
    ];
    let mut paths = paths
        .iter()
        .filter_map(|top| head.strip_prefix("GET ")?.strip_prefix(top));
    paths.next().expect(head).split(' ').next().unwrap()
}

fn answer(
    mut stream: TcpStream,
    asked: &Mutex<Vec<String>>,
    files: &Files,
    script: (&str, Script),
) {
    let mut head = String::new();
    let mut lines = BufReader::new(stream.try_clone().unwrap());
    while !head.ends_with("\r\n\r\n") {
        if lines.read_line(&mut head).unwrap_or(0) == 0 {
            return;
        }
    }
    asked.lock().unwrap().push(head.clone());
    let file = &files[name(&head)];
    let Reply(head, body, sent, waits) = if name(&head).contains(script.0) {
        script.1(file)
    } else if let Some((_, bytes)) = head.split_once("\r\nrange: bytes=") {
        // This file only, never any other.
        assert!(head.contains("\r\nif-match: \"v1-2\"\r\n"), "{head}");
        let (first, last) = bytes.lines().next().unwrap().split_once('-').unwrap();
        let first: usize = first.parse().unwrap();
        let end = file.len().min(last.parse::<usize>().unwrap() + 1);
        let range = format!("Content-Range: bytes {first}-{}/{}", end - 1, file.len());
        let head = format!("206 Partial Content\r\nETag: \"v1-2\"\r\n{range}");
        whole(String::leak(head), &file[first..end])
    } else {
        whole("200 OK", &file[..])
    };
    let head = format!("HTTP/1.1 {head}\r\nContent-Length: {}\r\n\r\n", body.len());
    let _ = stream.write_all(&[head.as_bytes(), &body[..sent]].concat());
    if waits {
        let _ = lines.read_line(&mut String::new()); // until the client leaves
    }
}

const ARCHIVES: &str = "/mapterhorn/mapterhorn/";
/// The cells around 0 degrees north and east.
const CELLS: [&str; 4] = ["31-31", "31-32", "32-31", "32-32"];

/// As `files`, and in these four cells one height tile at every place of zoom
/// 13 to 16, 100 m above that of zoom 12.
fn lidar() -> Files {
    let sum = "0123456789abcdef0123456789abcdef";
    let varint = |mut v: u64| {
        let mut out = vec![];
        while v > 127 {
            out.push(v as u8 | 128);
            v >>= 7;
        }
        out.push(v as u8);
        out
    };
    let body = tile(200, 230, |x, _| (38..45).contains(&x));
    // One entry: the first ID of zoom 13, a run up to zoom 17, length, offset.
    let first = ((1 << 26) - 1) / 3;
    let run = ((1 << 34) - 1) / 3 - first;
    let root = [1, first, run, body.len() as u64, 1].map(varint).concat();
    let (start, size) = (127 + root.len(), body.len());
    let mut file = b"PMTiles\x03".to_vec();
    for v in [127, root.len(), start, 0, start, 0, start, size, 0, 0, 0] {
        file.extend((v as u64).to_le_bytes());
    }
    file.extend([1, 1, 1, 4, 13, 16]);
    file.resize(127, 0);
    file.extend(root);
    file.extend(body);
    let size = file.len();
    let item = |cell| {
        format!(r#"{{"name":"6-{cell}.pmtiles","md5sum":"{sum}","size":{size},"max_zoom":17}}"#)
    };
    let list = CELLS.map(item).join(",");
    let list = format!(r#"{{"version":"0.0.13","items":[{list}]}}"#);
    let mut files = files(&[512, 640], true, &list);
    let mirror = r#""mirrors":{"data.source.coop":"\"v1-2\""}"#;
    let bound = |cell| format!(r#""6-{cell}.pmtiles":{{"md5":"{sum}","size":{size},{mirror}}}"#);
    let bound = CELLS.map(bound).join(",");
    let bound = format!(r#"{{"format":1,"archives":{{{bound}}}}}"#);
    files.insert("archives.json".into(), bound.into());
    files.extend(CELLS.map(|cell| (format!("6-{cell}.pmtiles"), file.clone())));
    files
}

const FLAGS: &str = "--server --port 0 --weather off --imagery off --surface off --airports off \
    --near-visual terrain --roads off --grading off --cells 32 --block 2048 --user-dir game \
    --cache-dir cache";

/// A server with the option. Of a flag that `more` repeats the last value counts.
fn command(root: &Path, host: &Host, more: &str) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_earth-launcher"));
    cmd.current_dir(root).env_clear();
    for home in ["HOME", "USERPROFILE", "LOCALAPPDATA"] {
        cmd.env(home, root);
    }
    #[cfg(windows)]
    cmd.env("SystemRoot", env::var_os("SystemRoot").unwrap());
    cmd.env("BNE_TELEMETRY", "off")
        .env("BNGE_DEM_CDN", "0.0.13")
        .env("BNGE_CDN_BASE", &host.0)
        // Without a release the server asks for the switch file. Nothing
        // listens here: a test must not read the published one.
        .env("BNGE_CDN_SWITCH", "http://127.0.0.1:1/cdn.json")
        .env("BNGEARTH_FETCH_ELEVATION", "1")
        .args(FLAGS.split_whitespace().chain(more.split_whitespace()))
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(fs::File::create(root.join("log")).unwrap());
    cmd
}

fn empty() -> Scratch {
    let root = fixture();
    fs::remove_dir_all(root.0.join("dem")).unwrap();
    root
}

/// The server, the line that says it is ready, and one player at 0 degrees
/// north and east, who waits for the terrain.
struct Session(Server, String, TcpStream);

impl Session {
    fn new(mut cmd: Command) -> Self {
        let mut server = Server(cmd.spawn().unwrap());
        let mut lines = BufReader::new(server.0.stdout.take().unwrap()).lines();
        let ready = lines.find_map(|l| l.ok().filter(|l| l.contains("earthd listening")));
        let ready = ready.expect("the server did not start");
        let words: Vec<_> = ready.split([' ', ':']).collect();
        let mut player = connect(words[4].parse().unwrap());
        hello(&mut player, words[6]);
        go(&mut player, 1, 0.);
        Self(server, ready, player)
    }
}

fn go(player: &mut TcpStream, request: u32, lon: f64) {
    let ask = json!({"type":"prepare_anchor","requestId":request,"lat":0.0,"lon":lon});
    send(player, ask);
    assert_eq!(receive(player, "anchor_progress")["requestId"], request);
}

fn log(root: &Scratch) -> String {
    fs::read_to_string(root.0.join("log")).unwrap()
}

/// Every file below.
fn cached(folder: &Path) -> String {
    let mut names = String::new();
    for path in fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()) {
        if path.is_dir() {
            names += &cached(&path);
        }
        names += &format!("{} ", path.display());
    }
    names
}

#[test]
fn an_empty_cache_is_filled_once_and_then_serves_without_the_host() {
    // The packs' border runs through the place, and the class of its tiles is
    // unknown: the coast needs the file list at every start.
    let host = Host::new(files(&[512], true, LIST), "-", |_| unreachable!());
    let root = empty();
    let mut first = None;
    for (more, mode) in [
        ("", "ELEVATION via 127.0.0.1)"),
        ("", "ELEVATION via 127.0.0.1)"),
        ("--offline", " OFFLINE)"),
    ] {
        let Session(mut server, line, mut player) = Session::new(command(&root.0, &host, more));
        assert!(line.ends_with(mode), "{line}");
        let ready = receive(&mut player, "anchor_ready");
        assert_eq!(ready["groundZ"], 100.);
        let ter = ready["terrain"]["ter"].as_str().unwrap();
        let ter = fs::read(root.0.join("game").join(&ter[1..])).unwrap();
        commit(&mut player, 1);
        let ask = json!({"type":"ground","id":8,"anchorId":1,"pts":[0,0]});
        send(&mut player, ask);
        assert_eq!(receive(&mut player, "ground_result")["z"], json!([100.]));
        if first.is_none() {
            for head in host.1.lock().unwrap().iter() {
                let head = head.to_ascii_lowercase();
                assert!(head.contains("\r\naccept-encoding: identity\r\n"), "{head}");
                assert!(head.contains("\r\nuser-agent: beamng.earth/"), "{head}");
                assert!(!head.contains("\r\naccept:"), "{head}");
            }
            let names = "10/63/63.bngp 10/63/64.bngp 10/64/63.bngp 10/64/64.bngp 12/255/255.bngp \
                12/255/256.bngp 12/256/255.bngp 12/256/256.bngp download_urls.json index.bin";
            assert_eq!(host.asked().join(" "), names);
        }
        let same = *first.get_or_insert_with(|| ter.clone()) == ter;
        assert!(same, "other terrain");
        assert_eq!(host.asked(), [""; 0]);
        assert_eq!(log(&root), "");
        stop(&mut server);
    }
    // Without the option all is as before it: no evidence, no terrain.
    let mut cmd = command(&root.0, &host, "--offline");
    cmd.env("BNGEARTH_FETCH_ELEVATION", "0");
    let Session(mut server, _, mut player) = Session::new(cmd);
    receive(&mut player, "anchor_error");
    stop(&mut server);
    assert_eq!(host.asked(), [""; 0]);
}

#[test]
fn a_ground_question_far_away_brings_its_pack_once() {
    // 100 m with sea in the west. The class is unknown.
    let mut files = files(&[512], false, LIST);
    let body = tile(0, 100, |x, _| x > 90);
    let mut pack = [b"BNGP\x01\x03\x0b\0", &[0; 8][..]].concat();
    pack[8] = 128;
    pack[12] = 127;
    let entry = [0, body.len() as u32].map(u32::to_le_bytes).concat();
    pack.extend(entry.repeat(64));
    pack.extend(body);
    files.insert("11/128/127.bngp".into(), pack);
    // The bits of zoom 0 to 10 take 2,735 bytes, a row of zoom 11 takes 32.
    files.get_mut("index.bin").unwrap()[8 + 2735 + 127 * 32 + 128 / 8] |= 1;
    let host = Host::new(files, "-", |_| unreachable!());
    let root = empty();
    for (more, first) in [
        ("", &["11/128/127.bngp"][..]),
        ("", &[]),
        ("--offline", &[]),
    ] {
        let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, more));
        receive(&mut player, "anchor_ready");
        commit(&mut player, 1);
        host.asked();
        // Zoom 11 answers for the point 2 km away, in the sea, which lies 0.33 m
        // lower as the ground is round. Zoom 12 answers at 200 m.
        for asked in [first, &[]] {
            let ask = json!({"type":"ground","id":8,"anchorId":1,"pts":[2000,500,200,0]});
            send(&mut player, ask);
            let answer = receive(&mut player, "ground_result");
            assert_eq!(answer["z"], json!([-0.33, 100.]));
            assert_eq!(host.asked(), asked);
        }
        assert_eq!(log(&root), "");
        stop(&mut server);
    }
}

#[test]
fn a_bad_answer_gives_no_terrain_and_leaves_no_record() {
    // Three attempts where a second one can help.
    let kinds: [(&str, usize, Script); 11] = [
        // The line breaks, a short file, another header, nothing.
        (".bngp", 3, |b| Reply("200 OK", b.into(), 900, false)),
        (".bngp", 1, |b| whole("200 OK", &b[..900])),
        (".bngp", 1, |b| {
            whole("200 OK", [&b[..6], &[9], &b[7..]].concat())
        }),
        (".bngp", 1, |_| whole("404 Not Found", "")),
        (".bngp", 3, |_| {
            whole(
                "302 Found\r\nLocation: /dem/mapterhorn/0.0.13/index.bin",
                "",
            )
        }),
        (".bngp", 1, |b| {
            whole("200 OK\r\nContent-Type: text/html", b)
        }),
        (".bngp", 3, |b| whole("200 OK\r\nContent-Encoding: br", b)),
        ("index.bin", 1, |_| whole("404 Not Found", "")),
        ("urls.json", 1, |b| {
            whole("200 OK", [b, &vec![b' '; 4 << 20]].concat())
        }),
        ("urls.json", 1, |_| whole("404 Not Found", "")),
        ("urls.json", 1, |_| {
            whole("200 OK", LIST.replace(".13", ".12"))
        }),
    ];
    for (i, (end, tries, script)) in kinds.into_iter().enumerate() {
        let host = Host::new(files(&[512], true, LIST), end, script);
        let root = empty();
        let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, ""));
        assert_eq!(receive(&mut player, "anchor_error")["requestId"], 1, "{i}");
        stop(&mut server);
        let asked = host.asked();
        let count = asked.iter().filter(|name| name.ends_with(end)).count();
        assert_eq!(count, tries, "{i}: {asked:?}");
        let log = log(&root);
        assert!(log.contains("earthd: elevation: "), "{i}: {log}");
        assert!(!log.contains(&host.0), "{i}: {log}");
        let files = cached(&root.0.join("cache"));
        for part in [".webp", "_misses", ".tmp", end] {
            assert!(!files.contains(part), "{i}: {files}");
        }
    }
}

#[test]
fn a_pause_that_the_host_asks_for_is_kept() {
    let host = Host::new(files(&[512], true, LIST), "index.bin", |_| {
        whole("429 Too Many Requests\r\nRetry-After: 5", "")
    });
    let root = empty();
    let start = Instant::now();
    let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, ""));
    receive(&mut player, "anchor_error");
    let mut request = 1;
    while start.elapsed() < Duration::from_secs(5) {
        thread::sleep(Duration::from_millis(100));
        request += 1;
        go(&mut player, request, 0.);
        receive(&mut player, "anchor_error");
    }
    assert!(request > 5);
    let asked = host.asked();
    assert_eq!(asked.iter().filter(|name| *name == "index.bin").count(), 1);
    stop(&mut server);
}

#[test]
fn a_listed_place_is_refused_before_its_packs_are_asked_for() {
    let cells = ["31-31", "31-32", "32-31", "32-32"];
    let cells = cells.map(|cell| format!(r#"{{"name":"6-{cell}","max_zoom":13}}"#));
    let list = format!(r#"{{"version":"0.0.13","items":[{}]}}"#, cells.join(","));
    // At a coast already the survey fails.
    for coast in [false, true] {
        let host = Host::new(files(&[512], coast, &list), "-", |_| unreachable!());
        let root = empty();
        let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, ""));
        receive(&mut player, "anchor_error");
        stop(&mut server);
        let asked = host.asked().join(" ");
        assert!(asked.contains("10/") && !asked.contains("12/"), "{asked}");
        let log = log(&root);
        assert!(log.contains("cell 6/3"), "{log}");
    }
}

#[test]
fn a_place_with_lidar_reads_its_archives_and_no_coarser_heights() {
    let host = Host::new(lidar(), "none", |_| unreachable!());
    let root = empty();
    let mut first = None;
    for more in ["", "", "--offline"] {
        let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, more));
        let ready = receive(&mut player, "anchor_ready");
        assert_eq!(ready["groundZ"], 200.);
        let ter = ready["terrain"]["ter"].as_str().unwrap();
        let ter = fs::read(root.0.join("game").join(&ter[1..])).unwrap();
        commit(&mut player, 1);
        let ask = json!({"type":"ground","id":8,"anchorId":1,"pts":[200,0]});
        send(&mut player, ask);
        assert_eq!(receive(&mut player, "ground_result")["z"], json!([200.]));
        stop(&mut server);
        let mut asked = host.asked();
        if first.is_none() {
            // The start of each archive with its directory, and then the tiles.
            let tiles = asked.iter().filter(|name| name.contains("pmtiles"));
            assert!(tiles.count() <= 4 * 4, "{asked:?}");
            asked.dedup();
            let names = "10/63/63.bngp 10/63/64.bngp 10/64/63.bngp 10/64/64.bngp 6-31-31.pmtiles \
                6-31-32.pmtiles 6-32-31.pmtiles 6-32-32.pmtiles archives.json download_urls.json \
                index.bin";
            assert_eq!(asked.join(" "), names);
        } else {
            assert_eq!(asked, [""; 0]);
        }
        assert!(*first.get_or_insert_with(|| ter.clone()) == ter);
        assert_eq!(log(&root), "");
    }
}

#[test]
fn an_archive_that_fails_never_shows_coarser_heights() {
    let kinds: [(&str, Script); 4] = [
        // The whole file, another file, no file, and no archives.json.
        ("pmtiles", |b| whole("200 OK\r\nETag: \"v1-2\"", b)),
        ("pmtiles", |_| whole("412 Precondition Failed", "")),
        ("pmtiles", |_| whole("404 Not Found", "")),
        ("archives.json", |_| whole("200 OK", "<html>")),
    ];
    for (i, (part, script)) in kinds.into_iter().enumerate() {
        let host = Host::new(lidar(), part, script);
        let root = empty();
        let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, ""));
        receive(&mut player, "anchor_error");
        // The other place has no archive.
        go(&mut player, 2, 45.);
        assert_eq!(receive(&mut player, "anchor_ready")["groundZ"], 100.);
        stop(&mut server);
        let coarse = |name: &String| name.starts_with("12/2");
        assert!(!host.asked().iter().any(coarse), "{i}");
        let log = log(&root);
        assert!(log.contains(part) && !log.contains(&host.0), "{i}: {log}");
        let files = cached(&root.0.join("cache/dem/mapterhorn/0.0.13"));
        for zoom in ["/13/", "/14/", "/15/", "/16/"] {
            assert!(!files.replace('\\', "/").contains(zoom), "{i}: {files}");
        }
    }
}

#[test]
fn an_archive_that_hangs_holds_up_neither_another_place_nor_the_stop() {
    let host = Host::new(lidar(), "pmtiles", |b| Reply("206 OK", b.into(), 0, true));
    let root = empty();
    let Session(mut server, _, mut player) = Session::new(command(&root.0, &host, ""));
    let start = Instant::now();
    let heads = || host.1.lock().unwrap().concat();
    while !heads().contains("pmtiles") {
        assert!(start.elapsed() < TIMEOUT, "no request");
        thread::sleep(Duration::from_millis(5));
    }
    go(&mut player, 2, 45.);
    let ready = receive(&mut player, "anchor_ready");
    assert!(ready["requestId"] == 2 && ready["groundZ"] == 100.);
    go(&mut player, 3, 0.);
    thread::sleep(Duration::from_millis(200));
    let asked = Instant::now();
    stop(&mut server);
    assert!(start.elapsed() < Duration::from_secs(15));
    assert!(asked.elapsed() < Duration::from_secs(1));
}

/// A session whose place gets half a pack and then nothing more. The place at
/// 45 degrees east is whole.
fn stalled(root: &Scratch) -> Session {
    let half = |body: &[u8]| Reply("200 OK", body.into(), body.len() / 2, true);
    let host = Host::new(files(&[512, 640], true, LIST), "10/6", half);
    let session = Session::new(command(&root.0, &host, ""));
    let start = Instant::now();
    while !host
        .1
        .lock()
        .unwrap()
        .iter()
        .any(|head| head.contains("bngp"))
    {
        assert!(start.elapsed() < TIMEOUT, "no request");
        thread::sleep(Duration::from_millis(5));
    }
    session
}

#[test]
fn a_server_that_waits_for_the_host_still_stops_at_once() {
    let root = empty();
    let mut session = stalled(&root);
    let start = Instant::now();
    stop(&mut session.0);
    let took = start.elapsed();
    assert!(took < Duration::from_secs(1), "{took:?}");
    assert!(!cached(&root.0).contains(".tmp"));
}

#[test]
fn a_game_whose_download_hangs_still_hears_from_the_server() {
    let root = empty();
    let Session(mut server, _, mut player) = stalled(&root);
    for beat in 1..3 {
        let msg = frame::read_frame(&mut player).unwrap().unwrap();
        let msg: Value = serde_json::from_slice(&msg).unwrap();
        assert_eq!(msg["type"], "anchor_progress");
        assert_eq!(
            (&msg["requestId"], &msg["stage"]),
            (&json!(1), &json!("terrain"))
        );
        let late = msg["elapsed"].as_f64().unwrap() - 2. * f64::from(beat);
        assert!((0. ..1.).contains(&late), "{msg}");
    }
    stop(&mut server);
}

#[test]
fn a_teleport_does_not_wait_for_the_old_place() {
    let root = empty();
    let Session(mut server, _, mut player) = stalled(&root);
    let start = Instant::now();
    go(&mut player, 2, 45.);
    let ready = receive(&mut player, "anchor_ready");
    assert_eq!(
        (&ready["requestId"], &ready["groundZ"]),
        (&json!(2), &json!(100.))
    );
    // Sooner than the read of the old place ends.
    let took = start.elapsed();
    assert!(took < Duration::from_secs(15), "{took:?}");
    stop(&mut server);
}

#[test]
fn a_start_with_the_option_says_what_does_not_fit() {
    let host = Host::new(Files::new(), "", |_| unreachable!());
    // The start fails before the profile and the host are used. "-" unsets.
    let refused = |more: &str, name: &str, value: &str, says: &str| {
        let root = empty();
        let mut cmd = command(&root.0, &host, more);
        cmd.env(name, value);
        if value == "-" {
            cmd.env_remove(name);
        }
        let (mut server, start) = (Server(cmd.spawn().unwrap()), Instant::now());
        while server.0.try_wait().unwrap().is_none() {
            assert!(start.elapsed() < TIMEOUT, "{more} {name}={value} runs");
            thread::sleep(Duration::from_millis(5));
        }
        assert!(!server.0.wait().unwrap().success());
        assert!(!root.0.join("game/temp").exists());
        assert_eq!(host.asked(), [""; 0]);
        let log = log(&root);
        assert!(log.contains(says), "{more} {name}={value}: {log}");
    };
    const OPTION: &str = "BNGEARTH_FETCH_ELEVATION";
    // Off: refused for the reasons it always was.
    for value in ["-", "", "0"] {
        refused("--offline", OPTION, value, "zoom 10 survey");
        refused("", OPTION, value, "cannot run the world server");
    }
    let others =
        "weather on,imagery usgs,surface on,airports on,near-visual mesh,roads on,grading on";
    for more in others.split(',') {
        let more = format!("--{more}");
        refused(
            &more,
            OPTION,
            "1",
            "BNGEARTH_FETCH_ELEVATION needs --weather off",
        );
    }
    let others = "BNGE_PINNED_DEM BNGEARTH_JOB_WORKER BNGE_ROAD_RELEASE BNGE_LIVE_WEATHER \
        BNGE_SLOPE_ONLY BNGE_WORLDCOVER";
    for name in others.split(' ') {
        let says = format!("choose either {name} or {OPTION}");
        refused("", name, "1", &says);
        refused("--offline", name, "1", &says);
    }
    refused("", OPTION, "off", "must be 1 or 0");
    refused("", "BNGE_DEM_CDN", "off", "valid pinned pack release");
    refused("", "BNGE_DEM_CDN", "-", "set BNGE_DEM_CDN");
    refused("", "BNGE_DEM_CDN", "", "valid pinned pack release");
    for base in [
        "http://tiles.example",
        "https://name@tiles.example",
        "http://127.0.0.1.tiles.example",
        "tiles.example",
        "https://tiles.example/?a",
    ] {
        refused("", "BNGE_CDN_BASE", base, "BNGE_CDN_BASE needs https");
    }
    // Offline an empty cache is of no use.
    refused("--offline", OPTION, "1", "zoom 10 survey");
}

#[test]
fn a_far_question_that_waits_holds_up_nobody() {
    let mut files = files(&[512, 640], true, LIST);
    files.insert("11/128/127.bngp".into(), vec![0; 2000]);
    files.get_mut("index.bin").unwrap()[8 + 2735 + 127 * 32 + 128 / 8] |= 1;
    let host = Host::new(files, "11/", |b| Reply("200 OK", b.into(), 900, true));
    let root = empty();
    // As on a computer with 16 GB: one place for ground questions.
    let mut cmd = command(&root.0, &host, "");
    cmd.env("BNGE_TOTAL_GB", "16");
    let Session(mut server, line, mut a) = Session::new(cmd);
    receive(&mut a, "anchor_ready");
    commit(&mut a, 1);
    let words: Vec<_> = line.split([' ', ':']).collect();
    let mut b = connect(words[4].parse().unwrap());
    hello(&mut b, words[6]);
    go(&mut b, 1, 0.);
    let own = receive(&mut b, "anchor_ready")["anchorId"].clone();
    commit(&mut b, own.as_u64().unwrap());
    let ground =
        |id: u32, anchor, x| json!({"type":"ground","id":id,"anchorId":anchor,"pts":[x,500]});
    let block =
        |anchor| json!({"type":"prepare_terrain","requestId":9,"anchorId":anchor,"cx":512,"cy":0});
    host.asked();
    let start = Instant::now();
    for id in 0..4 {
        send(&mut a, ground(id, json!(1), 2000));
    }
    while host.1.lock().unwrap().is_empty() {
        assert!(start.elapsed() < TIMEOUT, "no request");
        thread::sleep(Duration::from_millis(5));
    }
    send(&mut b, ground(7, own.clone(), 200));
    assert_eq!(receive(&mut b, "ground_result")["z"], json!([99.98]));
    send(&mut b, block(own));
    receive(&mut b, "terrain_ready");
    // The player who asked drives on, and leaves for a place with new packs.
    send(&mut a, block(json!(1)));
    receive(&mut a, "terrain_ready");
    let ask = json!({"type":"prepare_anchor","requestId":2,"purpose":"teleport","lat":0.0,
        "lon":45.0,"px":0,"py":0});
    send(&mut a, ask);
    receive(&mut a, "anchor_progress");
    let new = receive(&mut a, "anchor_ready")["anchorId"].clone();
    // The oldest of the old place ends for this one.
    send(&mut a, ground(8, new, 200));
    let old = receive(&mut a, "ground_result");
    assert_eq!((&old["id"], &old["z"]), (&json!(0), &json!([])));
    assert_eq!(receive(&mut a, "ground_result")["id"], 8);
    // Sooner than the read of the pack ends.
    let took = start.elapsed();
    assert!(took < Duration::from_secs(15), "{took:?}");
    stop(&mut server);
}

#[test]
fn a_block_that_waits_for_lidar_holds_up_neither_others_nor_its_player() {
    let root = empty();
    let near = |anchor: &Value, id: u32, x: i32| json!({"type":"prepare_terrain","requestId":id,"anchorId":anchor,"cx":x,"cy":0});
    // Both places are on disk before the archives hang.
    let host = Host::new(lidar(), "none", |_| unreachable!());
    let Session(mut server, _, mut a) = Session::new(command(&root.0, &host, ""));
    receive(&mut a, "anchor_ready");
    go(&mut a, 2, 45.);
    receive(&mut a, "anchor_ready");
    stop(&mut server);
    let host = Host::new(lidar(), "pmtiles", |b| Reply("206 OK", b.into(), 0, true));
    // As on a computer with 16 GB: one worker.
    let mut cmd = command(&root.0, &host, "");
    cmd.env("BNGE_TOTAL_GB", "16");
    let Session(mut server, line, mut a) = Session::new(cmd);
    let own = receive(&mut a, "anchor_ready")["anchorId"].clone();
    commit(&mut a, own.as_u64().unwrap());
    let start = Instant::now();
    for (id, x) in [(10, 2048), (11, -2048)] {
        send(&mut a, near(&own, id, x));
    }
    while host.1.lock().unwrap().is_empty() {
        assert!(start.elapsed() < TIMEOUT, "no request");
        thread::sleep(Duration::from_millis(5));
    }
    let words: Vec<_> = line.split([' ', ':']).collect();
    let mut b = connect(words[4].parse().unwrap());
    hello(&mut b, words[6]);
    go(&mut b, 1, 45.);
    let new = receive(&mut b, "anchor_ready")["anchorId"].clone();
    commit(&mut b, new.as_u64().unwrap());
    send(&mut b, near(&new, 2, 512));
    receive(&mut b, "terrain_ready");
    // The oldest ends for a third block of its player, and all for a teleport.
    send(&mut a, near(&own, 12, 0));
    let want = json!([[10, "terrain_error"], [12, "terrain_ready"]]);
    assert_eq!(answers(&mut a, 2), want);
    send(&mut a, near(&own, 13, 4096));
    let ask = json!({"type":"prepare_anchor","requestId":14,"purpose":"teleport","lat":0.0,
        "lon":45.0,"px":0,"py":0});
    send(&mut a, ask);
    let want = json!([
        [11, "terrain_error"],
        [13, "terrain_error"],
        [14, "anchor_ready"]
    ]);
    assert_eq!(answers(&mut a, 3), want);
    // Sooner than the first read of an archive ends.
    let took = start.elapsed();
    assert!(took < Duration::from_secs(15), "{took:?}");
    stop(&mut server);
}

/// The next answers that are no progress, by request.
fn answers(player: &mut TcpStream, count: usize) -> Value {
    let mut seen = vec![];
    while seen.len() < count {
        let msg = frame::read_frame(player).unwrap().unwrap();
        let msg: Value = serde_json::from_slice(&msg).unwrap();
        if msg["type"] != "anchor_progress" {
            seen.push(json!([msg["requestId"], msg["type"]]));
        }
    }
    seen.sort_by_key(|msg| msg[0].as_u64());
    seen.into()
}
