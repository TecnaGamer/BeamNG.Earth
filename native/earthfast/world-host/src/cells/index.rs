//! The index of a build (cells.index.json): what it was made from, and in which
//! file each cell lies. As cip.Archive._check, which also compares the versions
//! of rules that only the Python code knows. A build is only read if both do.
//! And the indexes of the second archives (bnwt.Archive._check).
use crate::pmtiles::archive::checked_tile_id;
use serde_json::{value::RawValue, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fmt,
    path::{Path, PathBuf},
};

/// Today's index has 3 MB.
pub const LIMIT: usize = 16 << 20;
/// The manifest of the road tags has 2 KB.
pub const TAGS_LIMIT: usize = 256 << 10;
/// The zoom of the cells (cip.ZOOM).
pub const ZOOM: u8 = 14;
/// How the server turns tiles into elevation (dem.ELEVATION_ID).
const ELEVATION: u64 = 2;
/// A PMTiles header, and far more than the 32 MB of a part (cip.PART_MB).
const PART_BYTES: std::ops::RangeInclusive<u64> = 127..=1 << 30;

/// What this session reads.
#[derive(Clone, Copy, Debug)]
pub struct Wanted<'a> {
    pub overture: &'a str,
    pub build: &'a str,
    /// The release of the elevation packs, and the id of the elevation made
    /// from them (dem.source_cache_id).
    pub elevation: &'a str,
    pub namespace: &'a str,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Refused {
    /// Not a whole index, or not what its build says. The part of it.
    Damaged(&'static str),
    /// Another build than the one asked for.
    Other(&'static str),
    /// Made for another Overture release.
    Overture(String),
    /// Made with another elevation release, or with other rules for it.
    Elevation(String),
}

impl fmt::Display for Refused {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Damaged(part) => write!(f, "the index is damaged ({part})"),
            Self::Other(part) => write!(f, "the index is of another build ({part})"),
            Self::Overture(release) => write!(f, "made for Overture {release:?}"),
            Self::Elevation(release) => write!(f, "made with elevation {release:?}"),
        }
    }
}

/// A file of the build, with the cells from `first` to `last` that have any
/// content. The numbers are PMTiles' tile ids.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Part {
    pub first: u32,
    pub last: u32,
    /// 0: the index does not say it.
    pub bytes: u32,
    pub file: Box<str>,
}

#[derive(Debug)]
pub struct Index {
    /// Of its cells.
    zoom: u8,
    /// Rising, without overlaps.
    parts: Vec<Part>,
    /// West, north, east and south cell of each rectangle, all included.
    coverage: Vec<[u16; 4]>,
}

/// Of nothing.
impl Default for Index {
    fn default() -> Self {
        Self {
            zoom: ZOOM,
            parts: Vec::new(),
            coverage: Vec::new(),
        }
    }
}

/// The numbers of all cells of a zoom.
fn cells_of(zoom: u8) -> std::ops::RangeInclusive<u64> {
    let first = checked_tile_id(zoom, 0, 0).expect("a small zoom");
    first..=first + (1 << (2 * zoom)) - 1
}

/// Rising, without overlaps.
fn in_order(parts: &[Part]) -> bool {
    parts.iter().all(|p| p.first <= p.last) && parts.is_sorted_by(|a, b| a.last < b.first)
}

/// The name of a build made from this.
fn build_id(inputs: &Value) -> String {
    // The keys are sorted, as in Python. Text beyond ASCII and numbers with an
    // exponent are written in another way there: such a build is refused.
    let digest = Sha256::digest(inputs.to_string());
    digest[..8].iter().map(|b| format!("{b:02x}")).collect()
}

/// A plain file name, for a folder and an address.
fn file_ok(name: &str) -> bool {
    let plain = |c: u8| c.is_ascii_alphanumeric() || b"._-".contains(&c);
    name.len() <= 100
        && name.bytes().all(plain)
        && !name.starts_with('.')
        && !name.contains("..")
        && name.strip_suffix(".pmtiles").is_some_and(|n| !n.is_empty())
}

/// `sized`: only with its length.
fn part(text: &RawValue, cells: &std::ops::RangeInclusive<u64>, sized: bool) -> Option<Part> {
    let v: Value = serde_json::from_str(text.get()).ok()?;
    let id = |name: &str| v[name].as_u64().filter(|id| cells.contains(id));
    let bytes = match sized {
        true => v["bytes"].as_u64().filter(|n| PART_BYTES.contains(n))?,
        false => 0,
    };
    let file = v["file"].as_str().filter(|name| file_ok(name))?;
    Some(Part {
        first: id("first")? as u32,
        last: id("last")? as u32,
        bytes: bytes as u32,
        file: file.into(),
    })
}

/// One of the second archives: what its index has to say (bnwt.ARCHIVES).
#[derive(Clone, Copy, Debug)]
pub struct Second {
    pub name: &'static str,
    source: &'static str,
    layers: &'static [&'static str],
}

pub const SECOND: [Second; 4] = [
    Second {
        name: "base",
        source: "parquet",
        layers: &["water", "land_use", "infrastructure"],
    },
    Second {
        name: "transportation",
        source: "pmtiles2",
        layers: &["roads", "connectors", "road_routes"],
    },
    Second {
        name: "buildings",
        source: "pmtiles2",
        layers: &["buildings", "building_parts"],
    },
    Second {
        name: "places",
        source: "pmtiles2",
        layers: &["places"],
    },
];

/// The parts of an index by their names. The files one by one: all of them
/// together take ten times the memory.
struct Doc<'a>(BTreeMap<&'a str, &'a RawValue>);

impl<'a> Doc<'a> {
    fn read(data: &'a [u8]) -> Result<Self, Refused> {
        let doc = (data.len() <= LIMIT).then(|| serde_json::from_slice(data).ok());
        doc.flatten().map(Self).ok_or(Refused::Damaged("no index"))
    }

    fn field(&self, name: &str) -> Value {
        let text = self.0.get(name).map(|v| v.get());
        text.and_then(|v| serde_json::from_str(v).ok())
            .unwrap_or_default()
    }

    /// The cells and their files.
    fn index(&self, sized: bool) -> Result<Index, Refused> {
        let coverage = (self.field("coverage").as_array())
            .and_then(|all| all.iter().map(rectangle).collect::<Option<Vec<_>>>())
            .ok_or(Refused::Damaged("coverage"))?;
        let parts = (self.0.get("parts"))
            .and_then(|v| serde_json::from_str::<Vec<&RawValue>>(v.get()).ok())
            .and_then(|parts| {
                let cells = cells_of(ZOOM);
                parts
                    .iter()
                    .map(|p| part(p, &cells, sized))
                    .collect::<Option<Vec<_>>>()
            })
            .filter(|parts| in_order(parts))
            .ok_or(Refused::Damaged("parts"))?;
        Ok(Index {
            zoom: ZOOM,
            parts,
            coverage,
        })
    }
}

/// The road tags of OpenStreetMap: the manifest of a week's build, as
/// osmtagshards.TagShards._usable reads it.
#[derive(Debug)]
pub struct Tags {
    /// Its name, a time.
    pub built: String,
    /// Of the files.
    pub url: String,
    pub index: Index,
}

/// The zoom of the road tags' cells. Another one is none that the worker's
/// questions can name.
pub const TAGS_ZOOM: u8 = 12;

impl Tags {
    /// `base`: the folder of the manifest, for files that it names without a host.
    pub fn read(data: &[u8], base: &str) -> Result<Self, Refused> {
        use Refused::*;
        let doc: Option<Value> = (data.len() <= TAGS_LIMIT)
            .then(|| serde_json::from_slice(data).ok())
            .flatten();
        let doc = doc.ok_or(Damaged("no index"))?;
        if doc["format"] != 1 {
            return Err(Other("format"));
        } else if doc["zoom"] != TAGS_ZOOM {
            return Err(Other("zoom"));
        }
        let built = doc["built"]
            .as_str()
            .filter(|b| (1..=64).contains(&b.len()) && b.bytes().all(|c| c.is_ascii_graphic()));
        let built = built.ok_or(Damaged("built"))?.to_owned();
        let cells = cells_of(TAGS_ZOOM);
        // All files lie in one folder: there is one way to them.
        let mut url = None::<String>;
        let mut one = |v: &Value| {
            let archive = v["archive"].as_str()?;
            let (folder, file) = archive.rsplit_once('/').unwrap_or(("", archive));
            let folder = match folder.contains("://") {
                true => folder.to_owned(),
                false => [base, folder.trim_matches('/')].join("/"),
            };
            let folder = folder.trim_end_matches('/');
            let id = |name: &str| v[name].as_u64().filter(|id| cells.contains(id));
            let bytes = match &v["bytes"] {
                Value::Null => 0,
                bytes => bytes.as_u64().filter(|n| PART_BYTES.contains(n))?,
            };
            (file_ok(file) && url.get_or_insert_with(|| folder.into()) == folder).then_some(())?;
            Some(Part {
                first: id("first")? as u32,
                last: id("last")? as u32,
                bytes: bytes as u32,
                file: file.into(),
            })
        };
        let parts = doc["parts"].as_array();
        let parts = parts.and_then(|all| all.iter().map(&mut one).collect::<Option<Vec<_>>>());
        let parts = parts.filter(|parts| in_order(parts)).zip(url);
        let (parts, url) = parts.ok_or(Damaged("parts"))?;
        // A cell between the files has no road with a tag.
        let last = (1 << TAGS_ZOOM) - 1;
        let index = Index {
            zoom: TAGS_ZOOM,
            parts,
            coverage: vec![[0, 0, last, last]],
        };
        Ok(Self { built, url, index })
    }

    /// Its folder in the cache (TagShards._dir).
    pub(super) fn folder(&self, cache: &Path) -> PathBuf {
        let words = self.built.split(|c: char| !c.is_ascii_alphanumeric());
        let mut name = String::new();
        // One sign for each run of others, also at the ends.
        for (i, word) in words.enumerate() {
            if i > 0 && !name.ends_with('_') {
                name.push('_');
            }
            name.push_str(word);
        }
        cache.join("pagesdata/osmtags").join(name)
    }
}

impl Index {
    pub fn zoom(&self) -> u8 {
        self.zoom
    }

    /// The index of a second archive, if it is whole and of this release.
    pub fn second(data: &[u8], want: &Second, overture: &str) -> Result<Self, Refused> {
        let doc = Doc::read(data)?;
        let field = |name: &str| doc.field(name);
        // bnwt.FORMAT and bnwt.CONTENT.
        if field("format") != "bnwt" || field("version") != 2 || field("content") != 1 {
            return Err(Refused::Other("format"));
        } else if field("release") != overture {
            return Err(Refused::Other("release"));
        } else if field("archive") != want.name || field("source") != want.source {
            return Err(Refused::Other("archive"));
        }
        let layers = field("layers");
        let has = |layer: &&str| {
            layers
                .as_array()
                .is_some_and(|all| all.iter().any(|v| v == layer))
        };
        if !want.layers.iter().all(has) {
            return Err(Refused::Other("layers"));
        }
        doc.index(false)
    }

    /// The index, if it is whole and of the build that this session reads.
    pub fn read(data: &[u8], want: &Wanted<'_>) -> Result<Self, Refused> {
        use Refused::*;
        let doc = Doc::read(data)?;
        let field = |name: &str| doc.field(name);
        if field("format") != "cip" || field("version") != 1 || field("archive") != "cells" {
            return Err(Other("format"));
        } else if field("release") != want.overture {
            return Err(Other("release"));
        } else if field("build") != want.build {
            return Err(Other("build"));
        }
        let inputs = field("inputs");
        if build_id(&inputs) != want.build {
            return Err(Damaged("inputs"));
        }
        let code = &inputs["code"];
        let word = |v: &Value| {
            let word = v.as_str().unwrap_or("?").trim_start_matches("mt:");
            word.chars().take(64).collect()
        };
        if code["overture"] != want.overture {
            return Err(Overture(word(&code["overture"])));
        }
        let packs = format!("mt:{}", want.elevation);
        if code["dem"] != serde_json::json!([ELEVATION, packs, want.namespace]) {
            return Err(Elevation(word(&code["dem"][1])));
        }
        doc.index(true)
    }

    pub fn parts(&self) -> &[Part] {
        &self.parts
    }

    /// Whether the build says anything about the cell, if only that it is empty.
    pub fn covers(&self, x: u16, y: u16) -> bool {
        let inside = |[west, north, east, south]: &[u16; 4]| {
            (west..=east).contains(&&x) && (north..=south).contains(&&y)
        };
        self.coverage.iter().any(inside)
    }

    /// The file that has the cell if it has any content.
    pub fn part(&self, x: u16, y: u16) -> Option<&Part> {
        self.place(x, y).map(|i| &self.parts[i])
    }

    /// Its number in `parts`.
    pub fn place(&self, x: u16, y: u16) -> Option<usize> {
        let id = checked_tile_id(self.zoom, x.into(), y.into())? as u32;
        let after = self.parts.partition_point(|p| p.first <= id);
        after.checked_sub(1).filter(|&i| id <= self.parts[i].last)
    }
}

fn rectangle(v: &Value) -> Option<[u16; 4]> {
    let v = v.as_array().filter(|v| v.len() == 4)?;
    let mut out = [0; 4];
    for (to, from) in out.iter_mut().zip(v) {
        *to = from.as_u64().filter(|n| *n < 1 << ZOOM)? as u16;
    }
    (out[0] <= out[2] && out[1] <= out[3]).then_some(out)
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use serde_json::json;

    const WANT: Wanted<'_> = Wanted {
        overture: "2026-12-16.0",
        build: "201352aeb0de6437",
        elevation: "0.0.13",
        namespace: "f858b3afb604ec39",
    };

    /// What the build of 2026-12-16 was made from, as published.
    fn inputs() -> Value {
        serde_json::from_str(include_str!("tests/inputs.json")).unwrap()
    }

    /// Two parts of that build, with everything around them.
    fn published() -> Value {
        json!({
            "format": "cip", "version": 1, "archive": "cells", "cells": 18063773,
            "release": WANT.overture, "build": WANT.build, "inputs": inputs(),
            "coverage": [[0, 0, 16383, 16383]],
            "parts": [
                {"bytes": 39755, "file": "cells.s4096-0083.p000.pmtiles", "tiles": 2,
                 "first": 94965741, "last": 94966224, "sha256": "ac51"},
                {"bytes": 23177146, "file": "cells.s4096-4011.p000.pmtiles", "tiles": 791,
                 "first": 352365855, "last": 352423242, "sha256": "e83a"},
            ],
        })
    }

    /// For the tests of the downloads.
    pub(in super::super) fn doc() -> (Value, Wanted<'static>) {
        (published(), WANT)
    }

    fn read(doc: &Value) -> Result<Index, Refused> {
        Index::read(doc.to_string().as_bytes(), &WANT)
    }

    /// The index as published, but with this at one place.
    fn with(place: &str, value: Value) -> Result<Index, Refused> {
        let mut doc = published();
        *doc.pointer_mut(place).unwrap() = value;
        read(&doc)
    }

    #[test]
    fn a_published_build_is_read() {
        assert_eq!(build_id(&inputs()), WANT.build);
        let index = read(&published()).unwrap();
        assert_eq!(index.parts().len(), 2);
        assert_eq!(&*index.parts()[1].file, "cells.s4096-4011.p000.pmtiles");
        assert_eq!(index.parts()[1].bytes, 23177146);
        assert!(index.covers(0, 16383));
        assert!(!index.covers(16384, 0));
    }

    #[test]
    fn the_elevation_rules_have_pythons_number() {
        let dem = include_str!("../../../../../server/dem.py");
        // By line: a Windows checkout ends its lines with \r\n.
        let line = format!("ELEVATION_ID = {ELEVATION}");
        assert!(dem.lines().any(|l| l == line));
    }

    #[test]
    fn a_cell_lies_in_the_part_that_holds_its_number() {
        let id = |x, y| checked_tile_id(ZOOM, x, y).unwrap();
        let mut doc = published();
        doc["coverage"] = json!([[8, 8, 9, 9], [100, 100, 100, 100]]);
        // The four cells of a square follow each other.
        let start = id(8, 8);
        let mut square: Vec<_> = [(8, 8), (8, 9), (9, 8), (9, 9)]
            .map(|(x, y)| (id(x, y), x as u16, y as u16))
            .into();
        square.sort_unstable();
        assert_eq!((square[0].0, square[3].0), (start, start + 3));
        for (i, first, last) in [(0, start, start + 1), (1, start + 3, start + 3)] {
            doc["parts"][i]["first"] = first.into();
            doc["parts"][i]["last"] = last.into();
        }
        let index = read(&doc).unwrap();
        let file = |i: usize| index.part(square[i].1, square[i].2).map(|p| p.bytes);
        assert_eq!(
            [0, 1, 2, 3].map(file),
            [Some(39755), Some(39755), None, Some(23177146)]
        );
        // Before the first part, and beyond the last cell.
        assert_eq!(index.part(0, 0), None);
        assert_eq!(index.part(u16::MAX, 0), None);
        let covered = [(8, 8), (9, 9), (100, 100), (7, 8), (10, 9), (99, 100)];
        let covered = covered.map(|(x, y)| index.covers(x, y));
        assert_eq!(covered, [true, true, true, false, false, false]);
    }

    #[test]
    fn another_build_is_refused() {
        for (place, value) in [
            ("/format", json!("bnwt")),
            ("/version", json!(2)),
            ("/archive", json!("base")),
            ("/release", json!("2026-11-18.0")),
            ("/build", json!("201352aeb0de6438")),
        ] {
            assert!(
                matches!(with(place, value), Err(Refused::Other(_))),
                "{place}"
            );
        }
    }

    #[test]
    fn a_build_made_from_something_else_is_refused() {
        // Each changes what the build is made from, but not its name.
        for (place, value) in [
            ("/inputs/code/pipeline", json!(3)),
            ("/inputs/code/lidar/params/LIDAR_STEP_M", json!(4.5)),
            ("/inputs/code/lidar/params/LIDAR_STEP_M", json!(4)),
            ("/inputs/data/lidar", json!("measur\u{e9}")),
        ] {
            assert_eq!(
                with(place, value).unwrap_err(),
                Refused::Damaged("inputs"),
                "{place}"
            );
        }
        // Here the name fits, but not the server.
        let other = |place: &str, value: Value| {
            let mut doc = published();
            *doc.pointer_mut(place).unwrap() = value;
            let build = build_id(&doc["inputs"]);
            doc["build"] = build.clone().into();
            let want = Wanted {
                build: &build,
                ..WANT
            };
            Index::read(doc.to_string().as_bytes(), &want).map(|_| ())
        };
        assert_eq!(other("/inputs/code/pipeline", json!(3)), Ok(()));
        let refused = other("/inputs/code/overture", json!("2026-11-18.0"));
        assert_eq!(refused, Err(Refused::Overture("2026-11-18.0".into())));
        for (place, value) in [
            ("0", json!(3)),
            ("1", json!("mt:0.0.12")),
            ("2", json!("f8")),
        ] {
            let refused = other(&format!("/inputs/code/dem/{place}"), value);
            assert!(matches!(refused, Err(Refused::Elevation(_))), "{place}");
        }
        let older = Wanted {
            elevation: "0.0.12",
            ..WANT
        };
        let refused = Index::read(published().to_string().as_bytes(), &older).unwrap_err();
        assert_eq!(refused.to_string(), "made with elevation \"0.0.13\"");
    }

    #[test]
    fn damaged_parts_are_refused() {
        for (field, value) in [
            ("first", json!(94966225)), // after its last
            ("first", json!(89478484)), // zoom 13
            ("first", json!(-1)),
            ("last", json!(352365855)), // the next one's first
            ("last", json!(357913941)), // zoom 15
            ("last", json!(94966224.5)),
            ("bytes", json!(126)),
            ("bytes", json!((1u64 << 30) + 1)),
            ("bytes", Value::Null),
            ("file", json!("../x.pmtiles")),
            ("file", json!("a/x.pmtiles")),
            ("file", json!("a..b.pmtiles")),
            ("file", json!(".pmtiles")),
            ("file", json!("x.zip")),
            ("file", json!("x y.pmtiles")),
            ("file", json!(format!("{}.pmtiles", "x".repeat(93)))),
        ] {
            let got = with(&format!("/parts/0/{field}"), value.clone());
            assert_eq!(
                got.unwrap_err(),
                Refused::Damaged("parts"),
                "{field} {value}"
            );
        }
        assert!(with("/parts/0/file", json!("x.pmtiles")).is_ok());
        assert!(with("/parts", json!({})).is_err());
        for coverage in [
            json!([[0, 0, 16384, 1]]),
            json!([[0, 0, 1]]),
            json!([[2, 0, 1, 1]]),
            json!([[0, 2, 1, 1]]),
            json!(7),
        ] {
            let refused = with("/coverage", coverage.clone()).unwrap_err();
            assert_eq!(refused, Refused::Damaged("coverage"), "{coverage}");
        }
    }

    #[test]
    fn half_an_index_or_a_page_is_refused() {
        let text = published().to_string();
        for bad in [&text[..text.len() - 1], "[1]", "", "<html></html>", "{}"] {
            assert!(Index::read(bad.as_bytes(), &WANT).is_err());
        }
        let padded = |n: usize| [text.as_bytes(), &vec![b' '; n - text.len()]].concat();
        assert!(Index::read(&padded(LIMIT), &WANT).is_ok());
        let refused = Index::read(&padded(LIMIT + 1), &WANT).unwrap_err();
        assert_eq!(refused, Refused::Damaged("no index"));
    }
}
