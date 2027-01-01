//! The second archives and the ground cover, from made-up hosts.
use crate::{
    cells::{
        fetch::{
            tests::{directory_file, Set},
            Cells,
        },
        index::{Index, Refused, SECOND},
        source::Source,
        supply::{ForJobs, Patience},
        switch,
    },
    elevation::fetch::{
        client::tests::{answer, Manual},
        store::tests::Temp,
        Answer, Lost, Part, Transport,
    },
    jobs::{Key, Reply, Supply},
    pmtiles::archive::checked_tile_id,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fs,
    ops::Range,
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

const RELEASE: &str = "2026-12-16.0";
const HOST: &str = "https://t.example/bnwt2/2026-12-16.0";
const BLOCK: usize = 256 << 10;
/// N45E006, and its address.
const ALPS: u32 = 1742;
const PICTURE: &str = "https://c.example/map/ESA_WorldCover_10m_2021_v200_N45E006_Map.tif";

/// Files by address. A body of digits is a status.
#[derive(Default)]
pub(super) struct Web {
    files: Mutex<HashMap<String, Vec<u8>>>,
    asked: Mutex<Vec<String>>,
    /// Holds every whole file back.
    slow: Mutex<()>,
}

impl Web {
    pub(super) fn has(&self, url: &str, body: &[u8]) {
        self.files.lock().unwrap().insert(url.into(), body.into());
    }
    pub(super) fn shut(&self) -> std::sync::MutexGuard<'_, ()> {
        self.slow.lock().unwrap()
    }
    pub(super) fn asked(&self) -> Vec<String> {
        let mut asked = std::mem::take(&mut *self.asked.lock().unwrap());
        asked.sort();
        asked
    }
    fn file(&self, url: &str) -> Result<Answer, Lost> {
        let files = self.files.lock().unwrap();
        let body = files.get(url).cloned().unwrap_or(b"404".into());
        let status = std::str::from_utf8(&body).ok().and_then(|t| t.parse().ok());
        Ok(Answer {
            status: status.unwrap_or(200),
            body,
            ..answer("ok").ok().unwrap()
        })
    }
}

impl Transport for Web {
    fn get(&self, url: &str, _: usize) -> Result<Answer, Lost> {
        self.asked.lock().unwrap().push(url.into());
        drop(self.slow.lock());
        self.file(url)
    }
    fn range(&self, url: &str, bytes: Range<u64>, _: &str) -> Result<Part, Lost> {
        let line = format!("{url} {}+{}", bytes.start, bytes.end - bytes.start);
        self.asked.lock().unwrap().push(line);
        let mut answer = self.file(url)?;
        let total = answer.body.len() as u64;
        if answer.status != 200 {
            return Ok(Part {
                answer,
                etag: None,
                content_range: None,
            });
        }
        let end = bytes.end.min(total);
        (answer.status, answer.body) = (
            206,
            answer.body[bytes.start as usize..end as usize].to_vec(),
        );
        Ok(Part {
            answer,
            etag: None,
            content_range: Some(format!("bytes {}-{}/{total}", bytes.start, end - 1)),
        })
    }
}

/// The first of the numbers that the cells 8/8 to 11/11 have.
fn first() -> u64 {
    checked_tile_id(14, 8, 8).unwrap()
}

fn index(n: usize, parts: Value) -> Value {
    let layers = [
        json!(["water", "land_use", "infrastructure", "land"]),
        json!(["roads", "connectors", "road_routes"]),
        json!(["buildings", "building_parts"]),
        json!(["places"]),
    ];
    let name = ["base", "transportation", "buildings", "places"][n];
    let source = ["parquet", "pmtiles2", "pmtiles2", "pmtiles2"][n];
    json!({
        "format": "bnwt", "version": 2, "content": 1, "release": RELEASE, "archive": name,
        "source": source, "layers": layers[n], "coverage": [[0, 0, 16383, 16383]], "parts": parts,
    })
}

fn tile(text: &str) -> Vec<u8> {
    let mut out = b"BNWT\x02\x00\x01\x00\x01a".to_vec();
    out.extend([0; 8]);
    out.extend([0x28, 0xb5, 0x2f, 0xfd]);
    out.extend(text.bytes());
    out
}

/// "base" with the tiles 0, 1 and 3 of this square in one file.
fn base(web: &Arc<Web>, temp: &Temp, middle: Vec<u8>) -> Cells {
    let tiles = [(0, 1, tile("zero")), (1, 1, middle), (3, 1, tile("three"))];
    web.has(
        &format!("{HOST}/base.p0.pmtiles"),
        &directory_file(0, &tiles),
    );
    let parts = json!([{"file": "base.p0.pmtiles", "first": first(), "last": first() + 3}]);
    let index = Index::second(index(0, parts).to_string().as_bytes(), &SECOND[0], RELEASE);
    let archives = vec![("base", index.unwrap())];
    let host = ("https://t.example/", web.clone() as Arc<dyn Transport>);
    let mut made = Cells::second(&temp.0, RELEASE, archives, host);
    made.pop().unwrap().1
}

#[test]
fn a_square_over_the_edge_of_an_archive_is_what_lies_inside() {
    let (set, temp) = (Set::new("no-edge"), Temp::new("edge"));
    let web = Arc::<Web>::default();
    let far = checked_tile_id(14, 0, 0).unwrap();
    let mut doc = index(
        0,
        json!([{"file": "base.p0.pmtiles", "first": far, "last": far}]),
    );
    doc["coverage"] = json!([[0, 0, 9, 8]]);
    let index = Index::second(doc.to_string().as_bytes(), &SECOND[0], RELEASE);
    let host = ("https://t.example/", web.clone() as Arc<dyn Transport>);
    let made = Cells::second(&temp.0, RELEASE, vec![("base", index.unwrap())], host);
    let supply = supply(&set).and_second(made);
    // No file has a tile there: nothing to ask for.
    assert_eq!(ask(&supply, "base", &[(12, 2, 2)]), Reply::Ready);
    assert_eq!(web.asked(), [""; 0]);
    let files: Vec<_> = temp
        .files()
        .into_iter()
        .filter(|f| f.ends_with(".bnwt"))
        .collect();
    assert_eq!(files.len(), 2, "{files:?}");
    // And one that lies outside is nothing to wait for.
    assert_eq!(ask(&supply, "base", &[(12, 5, 5)]), Reply::Ready);
    assert_eq!(
        temp.files().iter().filter(|f| f.ends_with(".bnwt")).count(),
        2
    );
}

pub(super) fn supply(set: &Set) -> ForJobs {
    let patience = Patience {
        first: Duration::from_millis(1),
        then: Duration::from_millis(1),
        pause: Duration::from_millis(1),
    };
    ForJobs::new(set.cells.clone(), String::new(), patience)
}

/// The answer to the worker's question. Every host here answers at once.
pub(super) fn ask(supply: &ForJobs, archive: &str, keys: &[Key]) -> Reply {
    let (mut order, begin) = (supply.order(archive, keys), Instant::now());
    loop {
        match order.state() {
            Reply::Waiting => assert!(begin.elapsed() < Duration::from_secs(20)),
            Reply::Failed(why) if why.contains("too long") => order = supply.order(archive, keys),
            reply => return reply,
        }
        thread::sleep(Duration::from_millis(2));
    }
}

pub(super) fn failed(why: &str) -> Reply {
    let text = "The map data of this place cannot be downloaded: ";
    Reply::Failed(format!("{text}{why}"))
}

#[test]
fn a_square_of_a_second_archive_comes_whole() {
    let (set, temp, web) = (
        Set::new("no-base"),
        Temp::new("base"),
        Arc::<Web>::default(),
    );
    let cells = base(&web, &temp, tile("one"));
    let supply = supply(&set).and_second(vec![("base", cells)]);
    assert_eq!(ask(&supply, "base", &[(12, 2, 2)]), Reply::Ready);
    let folder = temp.0.join("mapdata/raw/bnwt/2026-12-16.0/base/tiles/14");
    let mut full = Vec::new();
    for x in 8..12 {
        for y in 8..12 {
            let data = fs::read(folder.join(format!("{x}/{y}.bnwt"))).unwrap();
            full.extend((!data.is_empty()).then_some(data));
        }
    }
    full.sort();
    let mut want = ["zero", "one", "three"].map(tile);
    want.sort();
    assert_eq!(full, want);
    // Its length is only known from its head: that is asked for first.
    let asked = web.asked();
    let head = format!("{HOST}/base.p0.pmtiles 0+16384");
    assert!(asked.contains(&head), "{asked:?}");
    assert_eq!(asked.len(), 4, "{asked:?}"); // two directories and the tiles
    for key in [(12, 2, 2), (13, 4, 5), (14, 8, 9)] {
        assert_eq!(ask(&supply, "base", &[key]), Reply::Ready);
    }
    assert_eq!(web.asked(), [""; 0]);
    let none = Reply::Failed("the map cells asked for are none".into());
    for (name, key) in [
        ("base", (11, 1, 1)),
        ("base", (15, 16, 16)),
        ("base", (12, 1 << 14, 0)),
        ("places", (12, 2, 2)),
        ("cells", (12, 2, 2)),
        ("worldcover", (16, 0, 0)),
    ] {
        assert_eq!(ask(&supply, name, &[key]), none, "{name} {key:?}");
    }
}

#[test]
fn a_damaged_tile_and_another_file_are_not_kept() {
    let (set, temp, web) = (Set::new("bad"), Temp::new("bad-base"), Arc::default());
    let mut other = tile("one");
    other[..4].copy_from_slice(b"BCIP");
    let supply = supply(&set).and_second(vec![("base", base(&web, &temp, other))]);
    assert_eq!(
        ask(&supply, "base", &[(12, 2, 2)]),
        failed("a damaged cell")
    );
    // The other 15 of the square are, a moment later.
    let kept = |f: &&String| f.contains("/14/") && f.ends_with(".bnwt");
    let begin = Instant::now();
    while temp.files().iter().filter(kept).count() < 15 {
        assert!(begin.elapsed() < Duration::from_secs(20));
        thread::sleep(Duration::from_millis(2));
    }
    thread::sleep(Duration::from_millis(50));
    assert_eq!(temp.files().iter().filter(kept).count(), 15);
    let (url, temp) = (format!("{HOST}/base.p0.pmtiles"), Temp::new("longer"));
    let cells = base(&web, &temp, tile("one"));
    let mut longer = web.files.lock().unwrap()[&url].clone();
    longer.push(0);
    web.has(&url, &longer);
    let supply = self::supply(&set).and_second(vec![("base", cells)]);
    assert!(matches!(
        ask(&supply, "base", &[(12, 2, 2)]),
        Reply::Failed(_)
    ));
}

#[test]
fn an_index_of_another_archive_is_refused() {
    let read = |n: usize, doc: &Value| {
        Index::second(doc.to_string().as_bytes(), &SECOND[n], RELEASE).map(|i| i.parts().len())
    };
    let parts = json!([{"file": "a.pmtiles", "first": first(), "last": first() + 3}]);
    for n in 0..4 {
        assert_eq!(read(n, &index(n, parts.clone())), Ok(1));
        assert!(read((n + 1) % 4, &index(n, parts.clone())).is_err());
    }
    for (name, value, why) in [
        ("format", json!("cip"), Refused::Other("format")),
        ("version", json!(1), Refused::Other("format")),
        ("content", json!(2), Refused::Other("format")),
        ("release", json!("2026-11-18.0"), Refused::Other("release")),
        ("source", json!("pmtiles2"), Refused::Other("archive")),
        (
            "layers",
            json!(["water", "land_use"]),
            Refused::Other("layers"),
        ),
        ("layers", json!("water"), Refused::Other("layers")),
        (
            "parts",
            json!([{"file": "../a.pmtiles", "first": first(), "last": first()}]),
            Refused::Damaged("parts"),
        ),
        ("coverage", json!([[1]]), Refused::Damaged("coverage")),
    ] {
        let mut doc = index(0, parts.clone());
        doc[name] = value;
        assert_eq!(read(0, &doc), Err(why), "{name}");
    }
}

#[test]
fn all_indexes_or_none() {
    let (temp, web) = (Temp::new("indexes"), Arc::<Web>::default());
    let url = |n: usize| format!("{HOST}/{}.c1.index.json", SECOND[n].name);
    for n in 0..3 {
        web.has(&url(n), index(n, json!([])).to_string().as_bytes());
    }
    let way = ("https://t.example/".to_owned(), web.clone() as _);
    let read = |way| {
        let read = Source::new(&temp.0, None, None).second(way, RELEASE);
        read.map(|all| all.iter().map(|(name, _)| *name).collect::<Vec<_>>())
    };
    assert_eq!(read(None), Err("not in the cache".into()));
    assert_eq!(read(Some(&way)), Err("places: HTTP 404".into()));
    let mut all: Vec<_> = (0..4).map(url).collect();
    all.sort();
    assert_eq!(web.asked(), all);
    web.has(&url(3), index(3, json!([])).to_string().as_bytes());
    let names = ["base", "transportation", "buildings", "places"];
    assert_eq!(read(Some(&way)), Ok(names.into()));
    // What had come was kept, and is never too old.
    assert_eq!(web.asked(), [url(3)]);
    assert_eq!(read(None), Ok(names.into()));
}

#[test]
fn indexes_that_cannot_be_kept_are_none() {
    let (temp, web) = (Temp::new("full-indexes"), Arc::<Web>::default());
    for (n, second) in SECOND.iter().enumerate() {
        let url = format!("{HOST}/{}.c1.index.json", second.name);
        web.has(&url, index(n, json!([])).to_string().as_bytes());
    }
    let way = ("https://t.example/".to_owned(), web.clone() as _);
    let read = || {
        let read = Source::new(&temp.0, None, None).second(Some(&way), RELEASE);
        read.map(|all| all.len())
    };
    // A file where the last one's folder should be.
    let folder = temp.0.join("mapdata/raw/bnwt").join(RELEASE);
    std::fs::create_dir_all(&folder).unwrap();
    std::fs::write(folder.join("places"), "").unwrap();
    let why = read().unwrap_err();
    let want = "places: it cannot be kept in the cache: ";
    assert!(why.starts_with(want), "{why}");
    std::fs::remove_file(folder.join("places")).unwrap();
    assert_eq!(read(), Ok(4));
}

#[test]
fn the_switch_file_names_their_release() {
    let on = json!({"bnwt": {"enabled": true, "release": RELEASE}});
    for (set, switch, want) in [
        ("", on.clone(), true),
        ("", json!({}), false),
        (
            "",
            json!({"bnwt": {"enabled": false, "release": RELEASE}}),
            false,
        ),
        (
            "",
            json!({"bnwt": {"enabled": true, "release": "2026-11-18.0"}}),
            false,
        ),
        ("Off", on, false),
        ("https://t.example", json!({}), true),
    ] {
        assert_eq!(
            switch::second(set, &switch, RELEASE),
            want,
            "{set} {switch}"
        );
    }
}

/// Ten blocks and a half, none of them all zeros.
fn picture() -> Vec<u8> {
    let bytes = (0..10 * BLOCK + 1000).map(|i| (i / 1000 % 251) as u8 + 1);
    bytes.collect()
}

struct Cover {
    temp: Temp,
    web: Arc<Web>,
    clock: Arc<Manual>,
    supply: ForJobs,
}

impl Cover {
    fn new(set: &Set, name: &str) -> Self {
        let (temp, web) = (Temp::new(name), Arc::<Web>::default());
        web.has(PICTURE, &picture());
        let clock = Arc::new(Manual(1000f64.into()));
        let host = ("https://c.example/map/", web.clone() as Arc<dyn Transport>);
        let cells = Cells::cover_with(&temp.0, host, clock.clone());
        let supply = supply(set).and_cover(cells);
        Self {
            temp,
            web,
            clock,
            supply,
        }
    }
    fn ask(&self, blocks: impl IntoIterator<Item = u32>) -> Reply {
        *self.clock.0.lock().unwrap() += 3600.;
        let keys: Vec<_> = blocks.into_iter().map(|n| (16, ALPS, n)).collect();
        ask(&self.supply, "worldcover", &keys)
    }
    fn path(&self, name: &str) -> std::path::PathBuf {
        let folder = self.temp.0.join("mapdata/raw/worldcover/v200-2021/N45E006");
        folder.join(name)
    }
    /// The parts of the picture that were asked for: first block and bytes.
    fn asked(&self) -> Vec<(usize, usize)> {
        let one = |line: String| {
            let (from, length) = line.strip_prefix(PICTURE)?.trim().split_once('+')?;
            let from: usize = from.parse().ok()?;
            assert_eq!(from % BLOCK, 0);
            Some((from / BLOCK, length.parse().ok()?))
        };
        let mut all: Vec<_> = self
            .web
            .asked()
            .into_iter()
            .map(|a| one(a).unwrap())
            .collect();
        all.sort_unstable();
        all
    }
}

#[test]
fn blocks_of_the_ground_cover_come_in_runs() {
    let cover = Cover::new(&Set::new("runs"), "cover");
    assert_eq!(cover.ask(0..1), Reply::Ready);
    assert_eq!(cover.asked(), [(0, BLOCK)]);
    let size = fs::read(cover.path("size")).unwrap();
    assert_eq!(size, picture().len().to_string().as_bytes());
    // Two far apart are two requests.
    assert_eq!(cover.ask([3, 6]), Reply::Ready);
    assert_eq!(cover.asked(), [(3, BLOCK), (6, BLOCK)]);
    let cover = Cover::new(&Set::new("runs-2"), "cover-2");
    assert_eq!(cover.ask(0..1), Reply::Ready);
    assert_eq!(cover.asked(), [(0, BLOCK)]);
    // Eight in one request, the last one short, and none past the end.
    assert_eq!(cover.ask(0..13), Reply::Ready);
    assert_eq!(cover.asked(), [(1, 8 * BLOCK), (9, BLOCK + 1000)]);
    let mut got = Vec::new();
    for n in 0..11 {
        got.extend(fs::read(cover.path(&format!("{n}.blk"))).unwrap());
    }
    assert!(got == picture());
    assert!(!cover.path("11.blk").exists());
    assert_eq!(cover.ask(0..13), Reply::Ready);
    assert_eq!(cover.asked(), []);
    let more = [(16, 120 * 60, 0), (15, ALPS, 0)];
    assert!(more.iter().all(|&key| {
        let got = ask(&cover.supply, "worldcover", &[key]);
        matches!(got, Reply::Failed(_))
    }));
    assert_eq!(cover.asked(), []);
}

#[test]
fn the_end_of_an_unknown_file_is_found() {
    let cover = Cover::new(&Set::new("end"), "end-cover");
    assert_eq!(cover.ask(9..12), Reply::Ready);
    assert_eq!(cover.asked(), [(9, 3 * BLOCK)]);
    assert_eq!(fs::read(cover.path("10.blk")).unwrap().len(), 1000);
    assert!(!cover.path("11.blk").exists());
}

#[test]
fn a_block_that_a_crash_has_spoilt_is_read_again() {
    let set = Set::new("spoilt");
    for (name, bad) in [("short", vec![1; 9]), ("zeros", vec![0; BLOCK])] {
        let cover = Cover::new(&set, name);
        fs::create_dir_all(cover.path("")).unwrap();
        fs::write(cover.path("size"), picture().len().to_string()).unwrap();
        fs::write(cover.path("2.blk"), bad).unwrap();
        fs::write(cover.path("3.blk"), &picture()[3 * BLOCK..4 * BLOCK]).unwrap();
        assert_eq!(cover.ask(2..4), Reply::Ready);
        assert_eq!(cover.asked(), [(2, BLOCK)], "{name}");
        let got = fs::read(cover.path("2.blk")).unwrap();
        assert!(got == picture()[2 * BLOCK..3 * BLOCK], "{name}");
    }
}

#[test]
fn open_sea_has_no_file() {
    let cover = Cover::new(&Set::new("sea"), "no-cover");
    cover.web.has(PICTURE, b"404");
    assert_eq!(cover.ask(0..1), Reply::Ready);
    assert_eq!(fs::read(cover.path("404")).unwrap(), b"");
    assert_eq!(cover.asked().len(), 1);
    assert_eq!(cover.ask(0..9), Reply::Ready);
    assert_eq!(cover.asked(), []);
    // Two requests' worth at the first time: the second one is not sent.
    let cover = Cover::new(&Set::new("sea-2"), "no-cover-2");
    cover.web.has(PICTURE, b"404");
    assert_eq!(cover.ask(0..13), Reply::Ready);
    assert_eq!(cover.asked().len(), 1);
}

#[test]
fn a_host_in_trouble_is_no_sea() {
    let cover = Cover::new(&Set::new("trouble"), "trouble-cover");
    cover.web.has(PICTURE, b"503");
    assert_eq!(cover.ask(0..1), failed("HTTP 503"));
    assert_eq!(cover.temp.files(), [""; 0]);
    cover.web.has(PICTURE, &picture());
    assert_eq!(cover.ask(0..1), Reply::Ready);
    // Its blocks must not be mixed with those of another file.
    cover.web.has(PICTURE, &[picture(), vec![1]].concat());
    assert_eq!(cover.ask(1..2), failed("another file than before"));
    assert!(!cover.path("1.blk").exists());
}
