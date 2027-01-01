//! The road tags: their manifest, and their tiles from a made-up host.
use super::others::{ask, failed, supply, Web};
use crate::{
    cells::{
        fetch::{tests::Set, Cells},
        index::{Refused, Tags},
        source::Source,
    },
    elevation::fetch::{client::tests::Manual, store::tests::Temp, Transport},
    jobs::{Reply, Supply},
    pmtiles::archive::checked_tile_id,
};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    sync::{atomic::Ordering::Relaxed, Arc, Mutex},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

const PAGES: &str = "https://p.example/osmtags";
const TILES: &str = "https://t.example/osmtags/2026_12_27";
const BUILT: &str = "2026-12-27T22:36:48Z";

fn id(x: u32, y: u32) -> u64 {
    checked_tile_id(12, x.into(), y.into()).unwrap()
}

/// Two files: one for the numbers of 8/8 to 9/9, one for the four after them.
fn manifest() -> Value {
    let part = |n: u32, first: u64| json!({"archive": format!("{TILES}/osmtags-{n:03}.pmtiles"), "first": first, "last": first + 3});
    json!({"format": 1, "zoom": 12, "built": BUILT, "parts": [part(0, id(8, 8)), part(1, id(8, 8) + 4)]})
}

fn packed(text: &str) -> Vec<u8> {
    let level = flate2::Compression::default();
    let mut out = flate2::write::DeflateEncoder::new(Vec::new(), level);
    out.write_all(b"OTG1").unwrap();
    out.write_all(text.as_bytes()).unwrap();
    out.finish().unwrap()
}

/// A file with these tiles, by their numbers and rising.
fn file(tiles: &[(u64, Vec<u8>)]) -> Vec<u8> {
    let mut root = Vec::new();
    let mut put = |mut v: u64| {
        while v > 127 {
            root.push(v as u8 | 128);
            v >>= 7;
        }
        root.push(v as u8);
    };
    put(tiles.len() as u64);
    let mut last = 0;
    for (id, _) in tiles {
        put(id - std::mem::replace(&mut last, *id));
    }
    tiles.iter().for_each(|_| put(1));
    tiles.iter().for_each(|(_, data)| put(data.len() as u64));
    for i in 0..tiles.len() {
        put(u64::from(i == 0)); // 0: right after the one before it
    }
    let data = tiles.iter().flat_map(|(_, data)| data.clone());
    let data: Vec<_> = data.collect();
    let (length, start) = (root.len() as u64, 127 + root.len() as u64);
    let mut out = b"PMTiles\x03".to_vec();
    let sizes = [127, length, start, 0, start, 0, start, data.len() as u64];
    for v in sizes.into_iter().chain([0; 3]) {
        out.extend(v.to_le_bytes());
    }
    out.extend([1, 1, 1, 0, 12, 12]);
    out.resize(127, 0);
    out.extend(root);
    out.extend(data);
    out
}

fn read(doc: &Value) -> Result<Tags, Refused> {
    Tags::read(doc.to_string().as_bytes(), PAGES)
}

/// The tags' downloads, and their folder in the cache.
fn cells(temp: &Temp, web: &Arc<Web>) -> (Cells, std::path::PathBuf) {
    let clock = Arc::new(Manual(Mutex::new(1000.)));
    let way = web.clone() as Arc<dyn Transport>;
    let cells = Cells::tags_with(&temp.0, read(&manifest()).unwrap(), way, clock);
    (cells, temp.0.join("pagesdata/osmtags/2026_12_27T22_36_48Z"))
}

#[test]
fn the_manifest_names_a_build_and_its_files() {
    let tags = read(&manifest()).unwrap();
    assert_eq!((&*tags.built, &*tags.url), (BUILT, TILES));
    assert_eq!(tags.index.parts().len(), 2);
    assert_eq!(tags.index.place(8, 8), Some(0));
    assert_eq!(tags.index.place(0, 0), None);
    assert!(tags.index.covers(0, 0) && tags.index.covers(4095, 4095));
    // Files beside the manifest.
    let mut doc = manifest();
    for part in doc["parts"].as_array_mut().unwrap() {
        part["archive"] = json!("new/a.pmtiles");
    }
    assert_eq!(read(&doc).unwrap().url, format!("{PAGES}/new"));
    let first = id(8, 8);
    for (path, value, why) in [
        ("/format", json!(2), Refused::Other("format")),
        ("/zoom", json!(13), Refused::Other("zoom")),
        ("/built", json!(""), Refused::Damaged("built")),
        // It goes into the worker's environment and into the log.
        ("/built", json!("2026\0"), Refused::Damaged("built")),
        ("/built", json!("\u{1b}[2J"), Refused::Damaged("built")),
        ("/parts", json!([]), Refused::Damaged("parts")),
        (
            "/parts/1/first",
            json!(first + 3),
            Refused::Damaged("parts"),
        ),
        ("/parts/1/last", json!(first), Refused::Damaged("parts")),
        ("/parts/0/first", json!(5), Refused::Damaged("parts")),
        ("/parts/0/bytes", json!(5), Refused::Damaged("parts")),
        (
            "/parts/0/archive",
            json!("https://t.example/osmtags/2026_12_27/..pmtiles"),
            Refused::Damaged("parts"),
        ),
        (
            "/parts/0/archive",
            json!("https://x.example/a.pmtiles"),
            Refused::Damaged("parts"),
        ),
    ] {
        let mut doc = manifest();
        *doc.pointer_mut(path).unwrap_or(&mut Value::Null) = value.clone();
        if path == "/parts/0/bytes" {
            doc["parts"][0]["bytes"] = value;
        }
        assert_eq!(read(&doc).err(), Some(why), "{path}");
    }
}

#[test]
fn tags_come_where_python_looks_for_them() {
    let (set, temp, web) = (
        Set::new("no-tags"),
        Temp::new("tags"),
        Arc::<Web>::default(),
    );
    let first = id(8, 8);
    let all = [(first, packed("a")), (first + 2, packed("c"))];
    web.has(&format!("{TILES}/osmtags-000.pmtiles"), &file(&all));
    let (cells, folder) = cells(&temp, &web);
    let supply = supply(&set).and_tags(BUILT.into(), cells);
    // Two of the file, one of its gaps, and one that no file has.
    let keys = [(12, 8, 8), (12, 9, 8), (12, 8, 9), (12, 9, 9), (12, 0, 0)];
    assert_eq!(ask(&supply, "osmtags", &keys), Reply::Ready);
    let mut full = 0;
    for (_, x, y) in keys {
        let data = fs::read(folder.join(format!("tiles/{x}_{y}.otg"))).unwrap();
        let want = all.iter().find(|(n, _)| *n == id(x, y));
        assert_eq!(data, want.map(|(_, d)| d.clone()).unwrap_or_default());
        full += usize::from(!data.is_empty());
    }
    assert_eq!(full, 2);
    assert!(folder.join("p0/head.bin").is_file() && !folder.join("p1").exists());
    assert!(!web.asked().is_empty());
    assert_eq!(ask(&supply, "osmtags", &keys), Reply::Ready);
    assert_eq!(web.asked(), [""; 0]);
    for key in [(14, 8, 8), (11, 8, 8)] {
        let none = Reply::Failed("the map cells asked for are none".into());
        assert_eq!(ask(&supply, "osmtags", &[key]), none);
    }
    assert_eq!(
        ask(&supply, "osmtags", &[(12, 4096, 0)]),
        failed("not in the build")
    );
}

#[test]
fn damaged_tags_are_not_kept() {
    let whole = packed("some tags, and enough of them to be cut");
    let mut longer = whole.clone();
    longer.push(0);
    for (n, bad) in [
        whole[..whole.len() - 3].to_vec(),
        longer,
        b"OTG1plain".to_vec(),
        vec![0; 40],
    ]
    .into_iter()
    .enumerate()
    {
        let (set, temp) = (
            Set::new(&format!("bad-{n}")),
            Temp::new(&format!("bad-tags-{n}")),
        );
        let web = Arc::<Web>::default();
        let all = [(id(8, 8), bad)];
        web.has(&format!("{TILES}/osmtags-000.pmtiles"), &file(&all));
        let (cells, folder) = cells(&temp, &web);
        let supply = supply(&set).and_tags(BUILT.into(), cells);
        assert_eq!(
            ask(&supply, "osmtags", &[(12, 8, 8)]),
            failed("a damaged cell"),
            "{n}"
        );
        assert!(!folder.join("tiles/8_8.otg").exists());
    }
}

#[test]
fn an_empty_file_is_asked_for_again() {
    let (set, temp, web) = (
        Set::new("cut"),
        Temp::new("cut-tags"),
        Arc::<Web>::default(),
    );
    let all = [(id(8, 8), packed("a"))];
    web.has(&format!("{TILES}/osmtags-000.pmtiles"), &file(&all));
    let (cells, folder) = cells(&temp, &web);
    fs::create_dir_all(folder.join("tiles")).unwrap();
    fs::write(folder.join("tiles/8_8.otg"), "").unwrap();
    let supply = supply(&set).and_tags(BUILT.into(), cells);
    assert_eq!(ask(&supply, "osmtags", &[(12, 8, 8)]), Reply::Ready);
    assert_eq!(fs::read(folder.join("tiles/8_8.otg")).unwrap(), all[0].1);
}

#[test]
fn a_session_keeps_one_build_of_the_tags() {
    let (temp, web) = (Temp::new("pin"), Arc::<Web>::default());
    let url = format!("{PAGES}/manifest.json");
    let path = temp.0.join("pagesdata/osmtags/manifest.json");
    let way = (format!("{PAGES}/"), web.clone() as Arc<dyn Transport>);
    let read = || {
        let mut source = Source::new(&temp.0, None, None);
        let built = source.tags(&way).map(|tags| tags.built);
        (built, source.notes().join("|"))
    };
    assert_eq!(read(), (Err("HTTP 404".into()), String::new()));
    assert!(!path.exists());
    let text = manifest().to_string();
    web.has(&url, text.as_bytes());
    assert_eq!(read(), (Ok(BUILT.into()), String::new()));
    assert_eq!(fs::read_to_string(&path).unwrap(), text);
    web.asked();
    // For a day the copy is enough, then the host is asked again.
    let newer = text.replace(BUILT, "2027-01-03T22:00:00Z");
    web.has(&url, newer.as_bytes());
    let age = |hours: u64| {
        let then = SystemTime::now() - Duration::from_secs(hours * 3600);
        assert!(then > UNIX_EPOCH);
        fs::File::options()
            .write(true)
            .open(&path)
            .unwrap()
            .set_modified(then)
            .unwrap();
    };
    age(23);
    assert_eq!(read().0, Ok(BUILT.into()));
    assert_eq!(web.asked(), [""; 0]);
    // What does not fit does not replace it.
    age(47);
    web.has(&url, b"{}");
    let (built, note) = read();
    assert_eq!(built, Ok(BUILT.into()));
    assert!(note.ends_with("the copy from 47 h ago is used"), "{note}");
    assert_eq!(fs::read_to_string(&path).unwrap(), text);
    web.has(&url, newer.as_bytes());
    assert_eq!(read(), (Ok("2027-01-03T22:00:00Z".into()), String::new()));
    assert_eq!(fs::read_to_string(&path).unwrap(), newer);
}

/// The worker reads the file itself: it must not change behind its back.
#[test]
fn a_late_manifest_is_not_kept() {
    let (temp, web) = (Temp::new("late"), Arc::<Web>::default());
    web.has(
        &format!("{PAGES}/manifest.json"),
        manifest().to_string().as_bytes(),
    );
    let way = (PAGES.to_owned(), web.clone() as Arc<dyn Transport>);
    let shut = web.shut();
    let got = Source::new(&temp.0, None, None).tags(&way);
    assert_eq!(got.err(), Some("no answer in time".into()));
    drop(shut);
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(web.asked().len(), 1);
    assert!(temp.files().is_empty(), "{:?}", temp.files());
}

#[test]
fn a_worker_with_other_tags_is_known() {
    let (set, temp) = (Set::new("other-tags"), Temp::new("other-tags"));
    let (cells, _) = cells(&temp, &Arc::default());
    let supply = supply(&set);
    supply.tags(&json!(null));
    assert!(!supply.no_tags(), "none are brought");
    let supply = supply.and_tags(BUILT.into(), cells);
    // Neither the cells nor the tags: the log speaks of the tags later.
    supply.hello(&json!({"refused": "a passing reason"}));
    supply.tags(&json!(null));
    assert!(supply.no_tags() && !supply.tags_said.load(Relaxed));
    supply.hello(&json!({"build": ""}));
    supply.tags(&json!(null));
    assert!(supply.no_tags() && supply.tags_said.load(Relaxed));
    for (said, other) in [
        (json!(BUILT), false),
        (json!("2027-01-03T22:00:00Z"), true),
        (json!(BUILT), false),
        (json!(null), true),
    ] {
        supply.tags(&said);
        assert_eq!(supply.no_tags(), other, "{said}");
        assert!(!supply.refused());
    }
}
