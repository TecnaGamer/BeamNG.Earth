//! The ground of one area of a site (open3dEarth's research/places/terrain2/FORMAT.md, section 7): pin, index, objects.
//! Every file is checked against a SHA-256 that the pin leads to, so of an object only what is read is looked at.
//!
//! A tile that is not there under one that is means that the one above is good enough. An object that the index names
//! and that cannot be had is a failure, never "good enough".
use crate::{
    ops::{field, Answer},
    reply::{num, text, Reply},
    Fail,
};
use o3e_reader::{digest::sha256, tables::parse_manifest, value::Value};
use o3e_reader_host::{area_name, hex};
use o3e_terrain::{decode, quarter, MAX_K};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    sync::{Arc, Mutex, PoisonError},
};

const FORMAT: &str = "o3e-terrain-layer@1";
/// Levels in one object (compiler/instr/terrain_site.py).
const GROUP: u8 = 3;
const MAX_LEVELS: u8 = 16;
const MAX_ROOTS: u32 = 1 << 12;
const MAX_INDEX: usize = 64 << 20;
const MAX_OBJECT: usize = 16 << 20;
/// Heights of one answer.
const MAX_POSTS: usize = 1 << 25;
/// Decoded tiles (0.26 MB each) and objects kept.
const KEEP_TILES: usize = 96;
const KEEP_OBJECTS: usize = 16;

/// Level, column, row.
type Key = (u8, u32, u32);
type Posts = Arc<Vec<i32>>;
type Object = Arc<BTreeMap<Key, Vec<u8>>>;

pub struct Ground {
    dir: PathBuf,
    area: String,
    pin: String,
    k: u8,
    levels: u8,
    roots: (u32, u32),
    crs: String,
    /// Place of post (0, 0) and the finest spacing, millimetres.
    grid: [f64; 3],
    vertical: String,
    evidence: String,
    source: String,
    licence: String,
    objects: BTreeMap<Key, (String, usize)>,
    kept: Mutex<(Kept<Posts>, Kept<Object>)>,
}

/// The last used, by key.
struct Kept<T> {
    most: usize,
    clock: u64,
    items: BTreeMap<Key, (u64, T)>,
}
impl<T: Clone> Kept<T> {
    fn new(most: usize) -> Self {
        Kept { most, clock: 0, items: BTreeMap::new() }
    }
    fn get(&mut self, key: Key) -> Option<T> {
        self.clock += 1;
        let (at, item) = self.items.get_mut(&key)?;
        *at = self.clock;
        Some(item.clone())
    }
    fn put(&mut self, key: Key, item: T) {
        self.clock += 1;
        self.items.insert(key, (self.clock, item));
        if self.items.len() > self.most {
            let oldest = self.items.iter().min_by_key(|(_, (at, _))| *at).map(|(&k, _)| k);
            oldest.map(|k| self.items.remove(&k));
        }
    }
}

fn refused(why: &str) -> Fail {
    Fail::Refused(format!("ground: {why}"))
}
fn unread(why: impl std::fmt::Display) -> Fail {
    Fail::Unread(format!("ground: {why}"))
}

/// A file of the site. Only constants, the checked area and digests are in `parts`.
fn read(dir: &Path, parts: &[&str], cap: usize) -> Result<Vec<u8>, Fail> {
    let mut path = dir.to_path_buf();
    for part in parts {
        path.push(part);
        if fs::symlink_metadata(&path).map_err(|e| unread(e.kind()))?.is_symlink() {
            return Err(unread("a link"));
        }
    }
    let mut out = Vec::new();
    let file = File::open(path).map_err(|e| unread(e.kind()))?;
    file.take(cap as u64 + 1).read_to_end(&mut out).map_err(|e| unread(e.kind()))?;
    if out.len() > cap {
        return Err(refused("a file is too large"));
    }
    Ok(out)
}

fn digest(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}
/// The digest a pin file names.
fn latest(dir: &Path, area: &str) -> Result<String, Fail> {
    let doc = parse_manifest(&read(dir, &["terrain", area, "latest.json"], 1 << 12)?).map_err(|_| unread("the pin"))?;
    match (doc.get("build"), doc.get("manifest_sha256")) {
        (Ok(Some(Value::Str(build))), Ok(Some(Value::Str(sha)))) if digest(sha) && **build == sha[..16] => Ok(sha.to_string()),
        _ => Err(refused("the pin")),
    }
}

fn whole(v: &Value, least: f64, most: f64) -> Option<f64> {
    v.num().ok().filter(|x| x.fract() == 0. && (least..=most).contains(x))
}

impl Ground {
    pub fn open(dir: &Path, area: &str, pin: Option<&str>) -> Result<Ground, Fail> {
        if !area_name(area) {
            return Err(Fail::Bad("area"));
        }
        let dir = dir.canonicalize().map_err(|e| unread(e.kind()))?;
        let pin = match pin {
            Some(s) if digest(s) => s.to_owned(),
            Some(_) => return Err(Fail::Bad("pin")),
            None => latest(&dir, area)?,
        };
        let data = read(&dir, &["terrain", area, &pin[..16], "index.json"], MAX_INDEX)?;
        if hex(&sha256(&data)) != pin {
            return Err(unread("the index is not the pinned one"));
        }
        Self::index(dir, area, pin, &data).ok_or_else(|| refused("the index"))?
    }

    /// None: something in it is not as it must be.
    fn index(dir: PathBuf, area: &str, pin: String, data: &[u8]) -> Option<Result<Ground, Fail>> {
        let doc = parse_manifest(data).ok()?;
        if doc.field("format").ok()?.str().ok()? != FORMAT {
            return Some(Err(refused("another format")));
        }
        let (plan, grid, source) = (doc.field("plan").ok()?, doc.field("grid").ok()?, doc.field("source").ok()?);
        let word = |v: &Value, key: &str| v.field(key).ok()?.str().ok().map(str::to_owned);
        let number = |v: &Value, key: &str, least, most| whole(v.field(key).ok()?, least, most);
        let k = number(plan, "k", 1., f64::from(MAX_K))? as u8;
        let levels = number(plan, "levels", 0., f64::from(MAX_LEVELS))? as u8;
        let root = |key| number(plan, key, 1., f64::from(MAX_ROOTS)).map(|x| x as u32);
        let roots = (root("roots_x")?, root("roots_y")?);
        let mut objects = BTreeMap::new();
        for row in doc.field("objects").ok()?.list().ok()? {
            let [level, x, y, sha, bytes] = row.list().ok()? else { return None };
            let level = whole(level, 0., f64::from(levels))? as u8;
            let x = whole(x, 0., f64::from(roots.0 << level) - 1.)? as u32;
            let y = whole(y, 0., f64::from(roots.1 << level) - 1.)? as u32;
            let sha = sha.str().ok().filter(|s| digest(s))?.to_owned();
            let bytes = whole(bytes, 64., MAX_OBJECT as f64)? as usize;
            if level % GROUP != 0 || objects.insert((level, x, y), (sha, bytes)).is_some() {
                return None;
            }
        }
        let first = objects.range(..(1, 0, 0)).count() as u64;
        if first != u64::from(roots.0) * u64::from(roots.1) {
            return None;
        }
        let far = 1e12;
        Some(Ok(Ground {
            dir,
            area: area.to_owned(),
            pin,
            k,
            levels,
            roots,
            crs: word(grid, "crs")?,
            grid: [
                number(grid, "east_mm", -far, far)?,
                number(grid, "north_mm", -far, far)?,
                number(grid, "spacing_mm", 1., 1e7)?,
            ],
            vertical: word(&doc, "vertical")?,
            evidence: word(&doc, "evidence")?,
            source: word(source, "name").unwrap_or_default(),
            licence: word(source, "licence").unwrap_or_default(),
            objects,
            kept: Mutex::new((Kept::new(KEEP_TILES), Kept::new(KEEP_OBJECTS))),
        }))
    }

    pub fn info(&self) -> Answer {
        let mut out = Reply::default();
        for (key, value) in [
            ("area", &self.area),
            ("pin", &self.pin),
            ("crs", &self.crs),
            ("vertical", &self.vertical),
            ("evidence", &self.evidence),
            ("source", &self.source),
            ("licence", &self.licence),
        ] {
            out.json(key, text(value));
        }
        let [east, north, spacing] = self.grid;
        for (key, value) in [("east_mm", east), ("north_mm", north), ("spacing_mm", spacing)] {
            out.json(key, num(value));
        }
        for (key, value) in [
            ("cells", 1 << self.k),
            ("levels", u32::from(self.levels)),
            ("roots_x", self.roots.0),
            ("roots_y", self.roots.1),
        ] {
            out.json(key, value.to_string());
        }
        Ok(out)
    }

    /// The tiles of an object, not yet decoded.
    fn object(&self, head: Key) -> Result<Option<Object>, Fail> {
        let Some((sha, bytes)) = self.objects.get(&head) else { return Ok(None) };
        let kept = || self.kept.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(got) = kept().1.get(head) {
            return Ok(Some(got));
        }
        let data = read(&self.dir, &["terrain", "objects", &sha[..2], &format!("{sha}.o3i")], MAX_OBJECT)?;
        if hex(&sha256(&data)) != *sha {
            return Err(unread("an object is not the one of the index"));
        }
        if data.len() != *bytes {
            return Err(refused("the size of an object"));
        }
        let got = Arc::new(tiles(&data, head).ok_or_else(|| refused("an object"))?);
        kept().1.put(head, Arc::clone(&got));
        Ok(Some(got))
    }

    /// The posts of a tile, row by row from the south-west; None: the one above is good enough.
    fn posts(&self, key: Key) -> Result<Option<Posts>, Fail> {
        let kept = || self.kept.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(got) = kept().0.get(key) {
            return Ok(Some(got));
        }
        let (level, x, y) = key;
        let down = level % GROUP;
        let Some(object) = self.object((level - down, x >> down, y >> down))? else { return Ok(None) };
        let Some(data) = object.get(&key) else {
            return if level == 0 { Err(refused("a first tile is missing")) } else { Ok(None) };
        };
        let bad = |_| refused("a tile");
        let base = match level {
            0 => None,
            _ => {
                let above = self.posts((level - 1, x / 2, y / 2))?.ok_or_else(|| refused("a tile without the one above"))?;
                Some(quarter(&above, self.k, (x % 2) as usize, (y % 2) as usize).map_err(bad)?)
            }
        };
        let (head, posts) = decode(data, base.as_deref()).map_err(bad)?;
        if head.k != self.k || head.child != (level > 0) || (head.child && head.start != self.k - 1) {
            return Err(refused("a tile of another shape"));
        }
        let got = Arc::new(posts);
        kept().0.put(key, Arc::clone(&got));
        Ok(Some(got))
    }

    /// Heights in millimetres at the posts of `level`: {"level", "box": [column, row, columns, rows]} -> "mm", row by
    /// row from the south. As `o3e_terrain::set::surface` draws them: where a tile is missing, the patch of the one above.
    pub fn heights(&self, doc: &Value) -> Answer {
        let level = whole(field(doc, "level")?, 0., f64::from(self.levels)).ok_or(Fail::Bad("level"))? as u8;
        let side = |roots: u32| (roots as usize) << (self.k + level);
        let row = field(doc, "box")?.list().ok().filter(|r| r.len() == 4).ok_or(Fail::Bad("box"))?;
        let mut b = [0usize; 4];
        for (slot, v) in b.iter_mut().zip(row) {
            *slot = whole(v, 0., f64::from(u32::MAX)).ok_or(Fail::Bad("box"))? as usize;
        }
        let [c0, r0, cols, rows] = b;
        let inside = cols > 0 && rows > 0 && c0 + cols <= side(self.roots.0) + 1 && r0 + rows <= side(self.roots.1) + 1;
        if !inside || cols.saturating_mul(rows) > MAX_POSTS {
            return Err(Fail::Bad("box"));
        }
        let (c1, r1) = (c0 + cols - 1, r0 + rows - 1);
        let mut out = vec![0i32; cols * rows];
        for at in 0..=level {
            let gap = 1usize << (level - at);
            let cells = 1usize << self.k;
            let wide = cells * gap;
            // (a post on an edge is also the tile's to the west or south, which may be the finer one)
            let span = |lo: usize, hi: usize, roots: u32| {
                (lo.saturating_sub(1) / wide) as u32..=((hi / wide) as u32).min((roots << at) - 1)
            };
            for x in span(c0, c1, self.roots.0) {
                for y in span(r0, r1, self.roots.1) {
                    let Some(posts) = self.posts((at, x, y))? else { continue };
                    let (west, south) = (x as usize * wide, y as usize * wide);
                    let g = gap as i64;
                    for r in r0.max(south)..=r1.min(south + wide) {
                        let j = ((r - south) / gap).min(cells - 1);
                        let b = (r - south - j * gap) as i64;
                        for c in c0.max(west)..=c1.min(west + wide) {
                            let i = ((c - west) / gap).min(cells - 1);
                            let a = (c - west - i * gap) as i64;
                            let p = |i: usize, j: usize| i64::from(posts[j * (cells + 1) + i]);
                            let low = p(i, j) * (g - a) + p(i + 1, j) * a;
                            let high = p(i, j + 1) * (g - a) + p(i + 1, j + 1) * a;
                            let sum = low * (g - b) + high * b;
                            out[(r - r0) * cols + c - c0] = (2 * sum + g * g).div_euclid(2 * g * g) as i32;
                        }
                    }
                }
            }
        }
        let mut reply = Reply::default();
        reply.column("mm", out);
        Ok(reply)
    }
}

/// The tiles in an object's bytes, which are those the index names: the container's header and table (64 bytes and 64
/// for each chunk), without its own checksums.
fn tiles(data: &[u8], head: Key) -> Option<BTreeMap<Key, Vec<u8>>> {
    let word = |at: usize| Some(u32::from_le_bytes(data.get(at..at + 4)?.try_into().ok()?));
    let long = |at: usize| usize::try_from(u64::from_le_bytes(data.get(at..at + 8)?.try_into().ok()?)).ok();
    if !data.starts_with(b"\x89O3I\r\n\x1a\n\0\0") {
        return None;
    }
    let mut out = BTreeMap::new();
    for entry in (64..).step_by(64).take(word(16)? as usize) {
        let row = data.get(entry..entry + 64)?;
        let (flags, codec, dictionary, level) = (row[4], row[6], row[7], row[8]);
        if &row[..4] != b"HPYR" {
            // (a chunk marked critical changes what the others mean)
            if flags & 1 != 0 {
                return None;
            }
            continue;
        }
        let (x, y) = (word(entry + 12)?, word(entry + 16)?);
        let down = level.checked_sub(head.0).filter(|&d| d < GROUP)?;
        let (start, stored) = (long(entry + 24)?, long(entry + 32)?);
        if codec != 0 || dictionary != 0 || (x >> down, y >> down) != (head.1, head.2) {
            return None;
        }
        out.insert((level, x, y), data.get(start..start.checked_add(stored)?)?.to_vec());
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_last_used_are_kept() {
        let mut k = Kept::new(2);
        k.put((0, 0, 0), 1);
        k.put((0, 1, 0), 2);
        assert_eq!(k.get((0, 0, 0)), Some(1));
        k.put((0, 2, 0), 3);
        assert_eq!([(0, 0, 0), (0, 1, 0), (0, 2, 0)].map(|key| k.get(key)), [Some(1), None, Some(3)]);
    }

    #[test]
    fn a_cut_object_is_no_panic() {
        let mut data = b"\x89O3I\r\n\x1a\n\0\0\0\0\0\0\0\0\x01\0\0\0".to_vec();
        data.resize(64, 0);
        data.extend(b"HPYR\x01\0\0\0");
        data.resize(88, 0);
        data.extend(128u64.to_le_bytes());
        data.extend(4u64.to_le_bytes());
        data.resize(128, 0);
        data.extend(b"tile");
        assert_eq!(tiles(&data, (0, 0, 0)).unwrap()[&(0, 0, 0)], b"tile");
        for n in 0..data.len() {
            assert!(tiles(&data[..n], (0, 0, 0)).is_none(), "{n}");
        }
        assert!(tiles(&data, (0, 1, 0)).is_none());
        data[96..104].fill(255);
        assert!(tiles(&data, (0, 0, 0)).is_none());
    }
}
