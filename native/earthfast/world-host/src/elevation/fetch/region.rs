//! Mapterhorn's regional archives: PMTiles files of up to 615 GB, each with the
//! tiles from zoom 13 on in one cell of zoom 6. Which copies of them are right,
//! and checked reads of small ranges, as in server/mtarchive.py. Only the
//! project's bindings go to the disk.
use super::{
    client::{Client, Clock},
    list::{coordinate, ZOOM},
    store, Transport,
};
use crate::{
    elevation::mirror::{Key, MAX_BODY},
    map_archive::{Archive, Kind, HEAD},
    map_bytes::Source,
    pmtiles::archive::{ranges, Header},
    tile_plan::Span,
};
use serde_json::Value;
use std::{
    cell::Cell,
    collections::HashMap,
    ops::Range,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, MutexGuard,
    },
    time::UNIX_EPOCH,
};

/// The zooms of an archive: from this one to that of its entry, 30 at most.
const MIN_ZOOM: u32 = 13;
const MAX_ZOOM: u64 = 30;
/// Tiles that lie directly one after another are one read of so many bytes at
/// most. Nothing longer is ever read. A directory has about 10 KB.
const RUN: u64 = 4 << 20;
/// Decoded directories that one archive keeps, about 30 of 128 KiB.
const LEAVES: usize = 4 << 20;
/// A host that failed is not asked for so long, in seconds. Python waits 300
/// (DEMOTE_S). It has another source for that time and this server has none, so
/// nearly every place with regional lidar would fail for as long: 454 of the 458
/// archives have only one right copy. The circuit breaker is that of Python.
const AWAY: f64 = 30.;
/// The name of each host in the bindings, the folder of its copies, requests
/// per second and how many may come at once (server/netfetch.py). The order is
/// that of the requests. The caller must not send more than 12 and 6 at once.
const HOSTS: [(&str, &str, f64, f64); 2] = [
    ("data.source.coop", "/mapterhorn/mapterhorn/", 20., 60.),
    ("download.mapterhorn.com", "/", 10., 30.),
];

/// One archive in Mapterhorn's list of its files.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    pub name: String,
    pub md5: String,
    pub size: u64,
    /// Its deepest zoom.
    pub depth: u32,
}

/// The cell of zoom 6 in a name like `6-31-24.pmtiles`.
fn cell(name: &str) -> Option<(i64, i64)> {
    let stem = name.strip_prefix("6-")?.strip_suffix(".pmtiles")?;
    let (x, y) = stem.split_once('-')?;
    Some((coordinate(x)?, coordinate(y)?))
}

fn md5(value: &Value) -> Option<String> {
    let text = value.as_str()?;
    let right = text.len() == 32 && text.bytes().all(|b| b.is_ascii_hexdigit());
    right.then(|| text.to_ascii_lowercase())
}

/// The archives of the file list. One that cannot be used is left out and does
/// not spoil the others: the list itself was checked before (list.rs).
pub fn entries(list: &[u8]) -> HashMap<(i64, i64), Entry> {
    let list: Value = serde_json::from_slice(list).unwrap_or_default();
    let read = |item: &Value| {
        let name = item.get("name")?.as_str()?;
        let first = item
            .get("min_zoom")
            .map_or(Some(MIN_ZOOM.into()), Value::as_u64);
        let depth = item.get("max_zoom")?.as_u64()?;
        let zooms = first == Some(MIN_ZOOM.into()) && (MIN_ZOOM.into()..=MAX_ZOOM).contains(&depth);
        let entry = Entry {
            name: name.to_owned(),
            md5: md5(item.get("md5sum")?)?,
            size: item.get("size")?.as_u64().filter(|&size| size > 0)?,
            depth: depth as u32,
        };
        zooms.then_some((cell(name)?, entry))
    };
    let items = list.get("items").and_then(Value::as_array);
    items.into_iter().flatten().filter_map(read).collect()
}

/// A copy of an archive that was proven to be the one in the list: its host,
/// and the ETag that every answer must have.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Mirror {
    host: usize,
    etag: String,
}

struct Bound {
    md5: String,
    size: u64,
    mirrors: Vec<Mirror>,
}

/// The project's archives.json: the ETag of each copy whose MD5 it has checked.
pub struct Bindings(HashMap<String, Bound>);

/// One strong ETag. A weak one or `*` can never be matched.
fn strong(tag: &str) -> bool {
    let inner = tag.strip_prefix('"').and_then(|t| t.strip_suffix('"'));
    inner.is_some_and(|t| t.len() <= 126 && t.bytes().all(|b| b.is_ascii_graphic() && b != b'"'))
}

impl Bindings {
    /// A longer file is refused.
    pub const LIMIT: usize = 1 << 20;

    /// Without `archives` in it the file is valid: the project withdrew them.
    pub fn parse(body: &[u8]) -> Result<Self, &'static str> {
        let file: Value = serde_json::from_slice(body).map_err(|_| "no JSON")?;
        let format = file.get("format").and_then(Value::as_f64);
        let archives = file.get("archives").and_then(Value::as_object);
        let archives = archives
            .filter(|_| format == Some(1.))
            .ok_or("no bindings")?;
        let read = |(name, bound): (&String, &Value)| {
            let tags = bound.get("mirrors")?.as_object()?;
            let mirror = |(host, (name, ..)): (usize, &(&str, _, _, _))| {
                let etag = tags.get(*name)?.as_str().filter(|tag| strong(tag))?;
                let etag = etag.to_owned();
                Some(Mirror { host, etag })
            };
            let bound = Bound {
                md5: md5(bound.get("md5")?)?,
                size: bound.get("size")?.as_u64().filter(|&size| size > 0)?,
                mirrors: HOSTS.iter().enumerate().filter_map(mirror).collect(),
            };
            let valid = cell(name).is_some() && !bound.mirrors.is_empty();
            valid.then(|| (name.clone(), bound))
        };
        let bound: HashMap<_, _> = archives.iter().filter_map(read).collect();
        if bound.is_empty() && !archives.is_empty() {
            return Err("no valid archive in the bindings");
        }
        Ok(Self(bound))
    }

    fn path(cache: &Path) -> PathBuf {
        cache.join("dem/mtarchive/v2/bindings.json")
    }

    /// The copy in the cache, with its time in seconds since 1970.
    pub fn read(cache: &Path) -> Option<(Self, f64)> {
        let path = Self::path(cache);
        // The time first: a file that changes in between is only read again early.
        let time = path.metadata().and_then(|meta| meta.modified()).ok()?;
        let body = store::read(&path, Self::LIMIT).ok()?;
        let age = time.duration_since(UNIX_EPOCH).unwrap_or_default();
        Some((Self::parse(&body).ok()?, age.as_secs_f64()))
    }

    /// Check a new file, then keep it. A bad one leaves the old one there.
    pub fn keep(cache: &Path, body: &[u8]) -> Result<Self, String> {
        let bindings = Self::parse(body)?;
        store::put(&Self::path(cache), body, |_| false).map_err(super::unwritten)?;
        Ok(bindings)
    }

    /// The copies to ask, in this order. Without a binding for this version of
    /// the archive an ETag proves it only if it is the MD5 itself. Python reads
    /// another host once the project has withdrawn the archives: this server
    /// has none.
    pub fn mirrors(&self, entry: &Entry) -> Result<Vec<Mirror>, &'static str> {
        if self.0.is_empty() {
            return Err("the project has withdrawn the regional archives");
        }
        let bound = self.0.get(&entry.name);
        Ok(
            match bound.filter(|b| (&b.md5, b.size) == (&entry.md5, entry.size)) {
                Some(bound) => bound.mirrors.clone(),
                None => {
                    let etag = format!("\"{}\"", entry.md5);
                    let mirror = |host| Mirror {
                        host,
                        etag: etag.clone(),
                    };
                    (0..HOSTS.len()).map(mirror).collect()
                }
            },
        )
    }
}

struct Host {
    base: String,
    client: Client,
    away_until: Mutex<f64>,
}

/// The hosts of the archives, for all archives of the process.
pub struct Hosts {
    each: Vec<Host>,
    transport: Arc<dyn Transport>,
    clock: Arc<dyn Clock>,
    stop: AtomicBool,
}

impl Hosts {
    /// With `local`, the address of a tile host on this computer, both hosts are
    /// there: a test never reaches the real ones.
    pub(super) fn timed(
        transport: Arc<dyn Transport>,
        local: Option<&str>,
        clock: Arc<dyn Clock>,
    ) -> Arc<Self> {
        let host = |(name, folder, rate, burst): (&str, _, _, _)| {
            let base = local.map_or_else(|| format!("https://{name}"), str::to_owned);
            Host {
                base: format!("{}{folder}", base.trim_end_matches('/')),
                client: Client::with_limits(transport.clone(), clock.clone(), rate, burst),
                away_until: Mutex::new(f64::NEG_INFINITY),
            }
        };
        Arc::new(Self {
            each: HOSTS.into_iter().map(host).collect(),
            transport,
            clock,
            stop: AtomicBool::new(false),
        })
    }

    /// Start no request any more. One on its way is not waited for.
    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }
}

/// Why a copy gave nothing.
enum Fault {
    /// It is another file than the right one. It is not asked again.
    Other(String),
    /// Its host is not asked for a while.
    Failed(String),
    /// The breaker let no request through, which says nothing new.
    Unsent(String),
}

#[derive(Clone, Copy, PartialEq)]
enum Trust {
    Unread,
    Right,
    Wrong,
}

struct State {
    /// The first bytes. All copies must have the same.
    head: Option<Vec<u8>>,
    /// Of each copy, in the order of `mirrors`.
    trust: Vec<Trust>,
}

/// One archive, read from the first copy that can give it.
struct Copies {
    entry: Entry,
    mirrors: Vec<Mirror>,
    hosts: Arc<Hosts>,
    /// Never held during a request.
    state: Mutex<State>,
}

impl Copies {
    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Is there a copy that is not known to be wrong?
    fn valid(&self) -> bool {
        self.state().trust.iter().any(|&t| t != Trust::Wrong)
    }

    /// Bytes of one copy, fewer at the end of the file. Python gives a request
    /// 30 s to connect and for each read, the launcher's transport 20 s.
    fn part(&self, mirror: &Mirror, bytes: Range<u64>) -> Result<Vec<u8>, Fault> {
        let (hosts, size) = (&*self.hosts, self.entry.size);
        let host = &hosts.each[mirror.host];
        let url = format!("{}{}", host.base, self.entry.name);
        let limit = (bytes.end - bytes.start) as usize;
        let changed = Cell::new(None);
        let part = host.client.send(limit, &hosts.stop, || {
            changed.set(Some(false));
            let part = hosts.transport.range(&url, bytes.clone(), &mirror.etag)?;
            changed.set(Some(part.answer.status == 412));
            Ok(part)
        });
        let part = part.map_err(|cause| match changed.get() {
            Some(true) => Fault::Other(cause),
            Some(false) => Fault::Failed(cause),
            None => Fault::Unsent(cause),
        })?;
        // What Python checks, in its order. For the breaker all these answers
        // are good ones: the host is well.
        let (status, body) = (part.answer.status, part.answer.body);
        let total = part.content_range.filter(|_| status == 206);
        let total = total.and_then(|v| v.rsplit_once('/')?.1.trim().parse::<u64>().ok());
        if total.is_some_and(|total| total != size) {
            return Err(Fault::Other("a file of another size".into()));
        }
        let (got, want) = (body.len() as u64, bytes.end.min(size) - bytes.start);
        if status != 206 || total.is_none() || got != want {
            let cause = format!("HTTP {status} with {got} bytes instead of {want}");
            return Err(Fault::Failed(cause));
        }
        if part.etag.is_none_or(|tag| tag.trim() != mirror.etag) {
            return Err(Fault::Other("another ETag".into()));
        }
        Ok(body)
    }

    /// The first use of a copy reads its head and compares it.
    fn check(&self, i: usize) -> Result<(), Fault> {
        if self.state().trust[i] == Trust::Right {
            return Ok(());
        }
        let head = self.part(&self.mirrors[i], 0..HEAD)?;
        let mut state = self.state();
        // Another thread can have found it wrong meanwhile.
        if state.trust[i] == Trust::Wrong {
            return Err(Fault::Other("a wrong copy".into()));
        } else if state.head.get_or_insert_with(|| head.clone()) != &head {
            return Err(Fault::Other("another start than the other copy".into()));
        }
        state.trust[i] = Trust::Right;
        Ok(())
    }

    fn first<T>(&self, ask: impl Fn(&Mirror) -> Result<T, Fault>) -> Result<T, String> {
        let (now, mut causes) = (|| self.hosts.clock.now(), Vec::new());
        for (i, mirror) in self.mirrors.iter().enumerate() {
            let away_until = &self.hosts.each[mirror.host].away_until;
            let away = || away_until.lock().unwrap_or_else(|e| e.into_inner());
            if self.state().trust[i] == Trust::Wrong || now() < *away() {
                continue;
            }
            match self.check(i).and_then(|()| ask(mirror)) {
                Ok(value) => return Ok(value),
                Err(Fault::Other(cause)) => {
                    self.state().trust[i] = Trust::Wrong;
                    causes.push(cause);
                }
                Err(Fault::Failed(cause)) => {
                    *away() = now() + AWAY;
                    causes.push(cause);
                }
                Err(Fault::Unsent(cause)) => causes.push(cause),
            }
        }
        if causes.is_empty() {
            causes.push("no copy can be asked now".into());
        }
        Err(causes.join(", then "))
    }

    fn head(&self) -> Result<Vec<u8>, String> {
        if self.state().head.is_none() {
            self.first(|_| Ok(()))?;
        }
        let mut state = self.state();
        let head = state.head.clone().ok_or("no start of the file")?;
        // One that is no head at all is read again the next time.
        if let Err(cause) = Header::parse(&head) {
            state.head = None;
            for trust in state.trust.iter_mut().filter(|t| **t == Trust::Right) {
                *trust = Trust::Unread;
            }
            return Err(cause);
        }
        Ok(head)
    }

    fn bytes(&self, bytes: Range<u64>) -> Result<Vec<u8>, String> {
        let within = bytes.start < bytes.end && bytes.end <= self.entry.size;
        if !within || bytes.end - bytes.start > RUN {
            return Err("a range that no good archive names".into());
        }
        self.first(|mirror| self.part(mirror, bytes.clone()))
    }
}

struct Reader(Arc<Copies>);

impl Source for Reader {
    fn read(&mut self, bytes: Range<u64>, allow_short: bool) -> Result<Vec<u8>, String> {
        // Only the head may be short.
        if allow_short {
            self.0.head()
        } else {
            self.0.bytes(bytes)
        }
    }

    /// Without a right copy the directories in memory count no longer, either.
    fn valid(&self) -> bool {
        self.0.valid()
    }
}

/// Where tiles are, and which ones an archive does not have.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Found {
    pub tiles: Vec<(Key, Span)>,
    pub absent: Vec<Key>,
}

/// Tiles that one request reads.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Run {
    pub bytes: Range<u64>,
    pub tiles: Vec<(Key, Span)>,
}

/// One regional archive. Its start and directories stay in memory.
pub struct Region {
    copies: Arc<Copies>,
    /// One question at a time: the next one finds the directories.
    archive: Mutex<Option<Archive<Reader>>>,
}

impl Region {
    /// No request yet. Which copies are wrong is remembered here, not on disk.
    pub fn new(entry: Entry, mirrors: Vec<Mirror>, hosts: Arc<Hosts>) -> Self {
        let state = State {
            head: None,
            trust: vec![Trust::Unread; mirrors.len()],
        };
        Self {
            copies: Arc::new(Copies {
                entry,
                mirrors,
                hosts,
                state: Mutex::new(state),
            }),
            archive: Mutex::new(None),
        }
    }

    /// False once every copy is another file than archives.json says.
    pub fn valid(&self) -> bool {
        self.copies.valid()
    }

    /// Forget the directories. The start and which copies are wrong stay. False
    /// while a thread uses them.
    pub fn close(&self) -> bool {
        let archive = self.archive.try_lock();
        archive.map(|mut archive| *archive = None).is_ok()
    }

    fn named(&self, cause: String) -> String {
        format!("{}: {cause}", self.copies.entry.name)
    }

    /// Absent is only what a directory that was read whole does not have. An
    /// error says nothing about any of the tiles. Blocks, as `read` does.
    pub fn locate(&self, keys: &[Key]) -> Result<Found, String> {
        self.find(keys).map_err(|cause| self.named(cause))
    }

    fn find(&self, keys: &[Key]) -> Result<Found, String> {
        let (mut keys, mut found) = (keys.to_vec(), Found::default());
        keys.sort_unstable();
        keys.dedup();
        let entry = &self.copies.entry;
        let own = |&(zoom, x, y): &Key| {
            (MIN_ZOOM..=entry.depth).contains(&zoom)
                && cell(&entry.name) == Some((x >> (zoom - ZOOM), y >> (zoom - ZOOM)))
        };
        // A directory does not have the tiles of other cells, which exist.
        if !keys.iter().all(own) {
            return Err("asked for a tile of another archive".into());
        } else if keys.is_empty() {
            return Ok(found);
        }
        let mut archive = self.archive.lock().unwrap_or_else(|e| e.into_inner());
        if archive.is_none() {
            let reader = Reader(self.copies.clone());
            *archive = Some(Archive::of_kind(Kind::Elevation, reader, LEAVES, 0)?);
        }
        let archive = archive.as_mut().ok_or("no archive")?;
        let asked: Vec<_> = keys.iter().map(|&(z, x, y)| (z as u8, x, y)).collect();
        for (key, span) in keys.into_iter().zip(archive.locate(&asked)?) {
            match span {
                Some((_, length)) if length > MAX_BODY => return Err("a tile is too long".into()),
                Some(span) => found.tiles.push((key, span)),
                None => found.absent.push(key),
            }
        }
        Ok(found)
    }

    /// The fewest requests for these tiles without a byte between them.
    pub fn runs(tiles: &[(Key, Span)]) -> Vec<Run> {
        let (offsets, lengths): (Vec<_>, Vec<_>) = tiles.iter().map(|tile| tile.1).unzip();
        let run = |(start, end, which): (_, _, Vec<usize>)| Run {
            bytes: start..end,
            tiles: which.into_iter().map(|i| tiles[i]).collect(),
        };
        ranges(&offsets, &lengths, 0, RUN)
            .into_iter()
            .map(run)
            .collect()
    }

    /// The tiles of one run, as they are in the archive.
    pub fn read(&self, run: &Run) -> Result<Vec<(Key, Vec<u8>)>, String> {
        let body = self.copies.bytes(run.bytes.clone());
        let body = body.map_err(|cause| self.named(cause))?;
        let tile = |&(key, (offset, length)): &(Key, Span)| {
            let start = offset.checked_sub(run.bytes.start)? as usize;
            let bytes = body.get(start..start.checked_add(length as usize)?)?;
            Some((key, bytes.to_vec()))
        };
        let tiles: Option<Vec<_>> = run.tiles.iter().map(tile).collect();
        tiles.ok_or_else(|| self.named("a tile outside its run".into()))
    }
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use crate::{
        elevation::fetch::{
            client::{
                tests::{answer, Manual},
                System,
            },
            store::tests::Temp,
            Answer, Lost, Part,
        },
        pmtiles::archive::{directory_limited, tile_id},
    };
    use std::{collections::BTreeMap, io::Write, time::Instant};

    pub(in super::super) const SUM: &str = "0123456789abcdef0123456789abcdef";
    const NAME: &str = "6-31-24.pmtiles";
    /// Their folders on the two hosts of the tests.
    const BASES: [&str; 2] = ["http://host/mapterhorn/mapterhorn/", "http://host/"];

    pub(in super::super) type Rows = Vec<(u64, u64, Vec<u8>)>;

    /// A directory entry: tile ID, run (0 for a leaf), offset and length.
    fn directory(entries: &[(u64, u64, u64, u64)]) -> Vec<u8> {
        let mut last = 0;
        let deltas = entries
            .iter()
            .map(|e| e.0 - std::mem::replace(&mut last, e.0));
        let mut columns: Vec<u64> = vec![entries.len() as u64];
        columns.extend(deltas);
        columns.extend(entries.iter().map(|e| e.1));
        columns.extend(entries.iter().map(|e| e.3));
        columns.extend(entries.iter().map(|e| e.2 + 1));
        let mut bytes = Vec::new();
        for mut value in columns {
            while value > 127 {
                bytes.push(value as u8 | 128);
                value >>= 7;
            }
            bytes.push(value as u8);
        }
        bytes
    }

    /// An archive with these tiles in packed leaves of `each` tiles, which start
    /// at byte `at` or directly after the root.
    pub(in super::super) fn made(rows: &Rows, each: usize, at: usize) -> Vec<u8> {
        let (mut leaves, mut data, mut root) = (Vec::new(), Vec::new(), Vec::new());
        for rows in rows.chunks(each) {
            let mut entries = Vec::new();
            for (id, run, body) in rows {
                entries.push((*id, *run, data.len() as u64, body.len() as u64));
                data.extend(body);
            }
            let fast = flate2::Compression::fast();
            let mut leaf = flate2::write::GzEncoder::new(Vec::new(), fast);
            leaf.write_all(&directory(&entries)).unwrap();
            let leaf = leaf.finish().unwrap();
            root.push((rows[0].0, 0, leaves.len() as u64, leaf.len() as u64));
            leaves.extend(leaf);
        }
        let root = directory(&root);
        let at = at.max(127 + root.len());
        let end = at + leaves.len();
        let sections = [127, root.len(), 0, 0, at, leaves.len(), end, data.len()];
        let mut file = b"PMTiles\x03".to_vec();
        file.extend(sections.iter().flat_map(|&v| (v as u64).to_le_bytes()));
        file.resize(127, 0);
        file[97..102].copy_from_slice(&[2, 1, 4, 13, 14]);
        file.extend(root);
        file.resize(at, 0);
        [file, leaves, data].concat()
    }

    /// 64 tiles of zoom 13 in the order of the file.
    fn keys() -> Vec<Key> {
        let mut keys: Vec<Key> = (0..64).map(|i| (13, 3968 + i % 8, 3072 + i / 8)).collect();
        keys.sort_by_key(|key| id(*key));
        keys
    }

    pub(in super::super) fn id((zoom, x, y): Key) -> u64 {
        tile_id(zoom as u8, x as u64, y as u64)
    }

    fn body(i: usize) -> Vec<u8> {
        vec![i as u8; 30 + i]
    }

    /// Every seventh of the 64 tiles is absent.
    fn rows() -> Rows {
        let there = keys().into_iter().enumerate().filter(|(i, _)| i % 7 != 0);
        there.map(|(i, key)| (id(key), 1, body(i))).collect()
    }

    fn entry(file: &[u8]) -> Entry {
        Entry {
            name: NAME.into(),
            md5: SUM.into(),
            size: file.len() as u64,
            depth: 14,
        }
    }

    /// Changes the good answer of the first or the second host to a range.
    type Change = dyn Fn(usize, &Range<u64>, Part) -> Result<Part, Lost> + Send + Sync;

    /// Both hosts, each with a right copy of the one archive.
    struct Web {
        file: Vec<u8>,
        change: Box<Change>,
        asked: Mutex<Vec<String>>,
    }

    impl Transport for Web {
        fn get(&self, _: &str, _: usize) -> Result<Answer, Lost> {
            panic!("no request without a range")
        }
        fn range(&self, url: &str, bytes: Range<u64>, tag: &str) -> Result<Part, Lost> {
            let host = BASES.iter().position(|base| url == format!("{base}{NAME}"));
            let (host, last) = (host.expect(url), bytes.end - 1);
            let asked = format!("{}:{}-{last}", host + 1, bytes.start);
            self.asked.lock().unwrap().push(asked);
            let size = self.file.len();
            let there = bytes.start as usize..size.min(bytes.end as usize);
            let good = Answer {
                body: self.file[there].to_vec(),
                status: 206,
                ..answer("ok")?
            };
            let part = Part {
                answer: good,
                etag: Some(format!(" {tag} ")),
                content_range: Some(format!("bytes {}-{last}/{size}", bytes.start)),
            };
            (self.change)(host, &bytes, part)
        }
    }

    struct Set {
        web: Arc<Web>,
        clock: Arc<Manual>,
        hosts: Arc<Hosts>,
        region: Region,
    }

    type Changed = Result<Part, Lost>;

    /// A session's archive with `copies` bound copies.
    fn set(
        file: Vec<u8>,
        copies: usize,
        change: impl Fn(usize, &Range<u64>, Part) -> Changed + Send + Sync + 'static,
    ) -> Set {
        let entry = entry(&file);
        let web = Arc::new(Web {
            file,
            change: Box::new(change),
            asked: Mutex::default(),
        });
        let clock = Arc::new(Manual(5f64.into()));
        let hosts = Hosts::timed(web.clone(), Some("http://host/"), clock.clone());
        let mirrors = (0..copies).map(|host| Mirror {
            host,
            etag: format!("\"tag {host}\""),
        });
        let region = Region::new(entry, mirrors.collect(), hosts.clone());
        Set {
            web,
            clock,
            hosts,
            region,
        }
    }

    impl Set {
        /// The requests since the last time.
        fn asked(&self) -> String {
            std::mem::take(&mut *self.web.asked.lock().unwrap()).join(" ")
        }
        /// These of the 64 tiles, as a session will get them. Absent ones are
        /// empty.
        fn get(&self, which: &[usize]) -> Result<BTreeMap<Key, Vec<u8>>, String> {
            let keys = keys();
            let asked: Vec<Key> = which.iter().map(|&i| keys[i]).collect();
            let found = self.region.locate(&asked)?;
            let mut tiles: BTreeMap<_, _> = found.absent.iter().map(|&k| (k, vec![])).collect();
            for run in Region::runs(&found.tiles) {
                tiles.extend(self.region.read(&run)?);
            }
            Ok(tiles)
        }
        /// The requests for these tiles, which must all come right.
        fn good(&self, which: &[usize]) -> String {
            let keys = keys();
            let right = |&i: &usize| (keys[i], if i % 7 == 0 { vec![] } else { body(i) });
            assert_eq!(self.get(which).unwrap(), which.iter().map(right).collect());
            self.asked()
        }
    }

    /// The bytes of the tiles `from` to `to` in the archive of `rows`.
    fn at(file: &[u8], from: usize, to: usize) -> String {
        let bytes = |tiles: Range<usize>| tiles.filter(|i| i % 7 != 0).map(|i| 30 + i);
        let data = file.len() - bytes(0..64).sum::<usize>();
        let start = |i| data + bytes(0..i).sum::<usize>();
        format!("{}-{}", start(from), start(to + 1) - 1)
    }

    /// The bytes of its leaves.
    fn leaves(file: &[u8]) -> Vec<String> {
        let root = directory_limited(&file[127..127 + usize::from(file[16])], 1 << 20);
        let leaves = root
            .unwrap()
            .into_iter()
            .map(|leaf| 20_000 + leaf.offset..leaf.length);
        leaves
            .map(|l| format!("{}-{}", l.start, l.start + l.end - 1))
            .collect()
    }

    const HEADS: [&str; 2] = ["1:0-16383", "2:0-16383"];

    // What archives_of, bindings_of and bound_of of server/mtarchive.py say, dev
    // c329067d. $M is the MD5, $A a text of 126 letters.

    fn long(text: &str) -> String {
        text.replace("$M", SUM).replace("$A", &"a".repeat(126))
    }

    #[test]
    fn a_list_names_the_archives_as_in_python() {
        const ITEM: &str = r#"{"name":"6-1-1.pmtiles","md5sum":"$M","size":299,"max_zoom":17}"#;
        let first = |items: &str| {
            let list = format!(r#"{{"items":[{items},3,null,"6-1-1.pmtiles",[]]}}"#);
            let mut found = entries(long(&list).as_bytes());
            let other = ITEM.replace("6-1-1", "6-031-24").replace("17", "14");
            let list = format!(r#"{{"items":[{items},{other}]}}"#);
            assert_eq!(entries(long(&list).as_bytes())[&(31, 24)].depth, 14);
            found.remove(&(1, 1))
        };
        let good = Entry {
            name: "6-1-1.pmtiles".into(),
            depth: 17,
            ..entry(&[0; 299])
        };
        assert_eq!(first(ITEM), Some(good.clone()));
        // The last good one of a cell counts.
        let twice = [ITEM, &ITEM.replace("299", "7"), &ITEM.replace("299", "0")].join(",");
        assert_eq!(first(&twice).unwrap().size, 7);
        for (from, to, valid) in [
            ("$M", "0123456789ABCDEF0123456789abcdef", true),
            ("17", "13", true),
            ("17", "30", true),
            ("17", r#"17,"min_zoom":13"#, true),
            (".pmtiles", "", false),
            (".pmtiles", ".pmtiles ", false),
            (".pmtiles", ".pmtiles.x", false),
            (".pmtiles", "-3.pmtiles", false),
            ("6-1-1", "7-1-1", false),
            ("6-1-1", "6-+1-1", false),
            ("6-1-1", "6-000000001-1", false),
            ("6-1-1", "6--1", false),
            ("$M", "$M0", false),
            ("$M", "0123456789abcdef0123456789abcdeg", false),
            (r#""$M""#, "null", false),
            ("299", "0", false),
            ("299", "-1", false),
            ("299", "1.0", false),
            ("299", "true", false),
            ("299", r#""299""#, false),
            ("17", "12", false),
            ("17", "31", false),
            ("17", "17.0", false),
            ("17", "null", false),
            ("17", r#"17,"min_zoom":0"#, false),
            ("17", r#"17,"min_zoom":14"#, false),
            ("17", r#"17,"min_zoom":13.0"#, false),
            ("17", r#"17,"min_zoom":null"#, false),
        ] {
            let found = first(&ITEM.replace(from, to));
            assert_eq!(found.is_some(), valid, "{from} {to}");
            assert!(found.is_none_or(|f| f.md5 == SUM), "{to}");
        }
        for body in ["", "3", r#"{"a":1}"#, r#"{"items":{"a":1}}"#] {
            assert!(entries(body.as_bytes()).is_empty(), "{body}");
        }
    }

    #[test]
    fn bindings_name_the_copies_as_in_python() {
        const FILE: &str = r#"{"format":1,"archives":{"6-31-24.pmtiles":{"md5":"$M","size":299,
            "mirrors":{"download.mapterhorn.com":"\"b\"","data.source.coop":"\"a-1\""}}}}"#;
        const ONE: &str = r#""\"a-1\"""#;
        const MD5: &str = r#"1"$M" 2"$M""#;
        let names = |body: &str| {
            let bindings = match Bindings::parse(long(body).as_bytes()) {
                Ok(bindings) => bindings,
                Err(_) => return "refused".into(),
            };
            let Ok(mirrors) = bindings.mirrors(&entry(&[0; 299])) else {
                return "withdrawn".into();
            };
            let mirrors = mirrors.iter().map(|m| format!("{}{}", m.host + 1, m.etag));
            mirrors.collect::<Vec<_>>().join(" ")
        };
        for (from, to, expected) in [
            ("", "", r#"1"a-1" 2"b""#),
            ("data.source.coop", "other.example", r#"2"b""#),
            ("$M", "0123456789ABCDEF0123456789ABCDEF", r#"1"a-1" 2"b""#),
            (r#""format":1"#, r#""format":1.0"#, r#"1"a-1" 2"b""#),
            // Another version of the archive, or none.
            ("299", "298", MD5),
            ("$M", "ffffffffffffffffffffffffffffffff", MD5),
            ("6-31-24", "6-1-1", MD5),
            // No strong ETag.
            (ONE, r#""W/\"a\"""#, r#"2"b""#),
            (ONE, r#""*""#, r#"2"b""#),
            (ONE, r#""a""#, r#"2"b""#),
            (ONE, r#""\"""#, r#"2"b""#),
            (ONE, r#""\"a\", \"b\"""#, r#"2"b""#),
            (ONE, r#""\"a b\"""#, r#"2"b""#),
            (ONE, r#""\"a\"\n""#, r#"2"b""#),
            (ONE, "\"\\\"\u{e9}\\\"\"", r#"2"b""#),
            (ONE, r#""\"$Aa\"""#, r#"2"b""#),
            (ONE, "null", r#"2"b""#),
            (ONE, r#""\"$A\"""#, r#"1"$A" 2"b""#),
            (ONE, r#""\"\"""#, r#"1"" 2"b""#),
            // Its only entry is not valid.
            ("6-31-24", "6-64-0", "refused"),
            ("$M", "x", "refused"),
            (r#""$M""#, "null", "refused"),
            ("299", "0", "refused"),
            ("299", "299.0", "refused"),
            ("mirrors", "copies", "refused"),
            // No bindings.
            (r#""format":1"#, r#""format":2"#, "refused"),
            (r#""format":1,"#, "", "refused"),
            (r#""archives":{"#, r#""archives":3,"x":{"#, "refused"),
            ("}}}}", "", "refused"),
        ] {
            assert_eq!(
                names(&FILE.replace(from, to)),
                long(expected),
                "{from} {to}"
            );
        }
        assert_eq!(names(r#"{"format":1,"archives":{}}"#), "withdrawn");
        // One good entry is enough.
        let more = FILE.replace("}}}}", r#"}},"6-1-1.pmtiles":{"md5":"x"}}}"#);
        assert_eq!(names(&more), r#"1"a-1" 2"b""#);
        let more = FILE
            .replace("}}}}", r#"}},"6-1-1.pmtiles":3}}"#)
            .replace("$M", "x");
        assert_eq!(names(&more), "refused");
    }

    #[test]
    fn an_archive_without_a_binding_is_the_one_whose_etag_is_its_md5() {
        // As the four of release 0.0.13: the first host has another version.
        let file = made(&rows(), 64, 20_000);
        let web = set(file.clone(), 2, |host, _, part| match host {
            0 => status("412"),
            _ => Ok(part),
        });
        let body = r#"{"format":1,"archives":{"6-1-1.pmtiles":{"md5":"$M","size":5,
            "mirrors":{"data.source.coop":"\"a\""}}}}"#;
        let bindings = Bindings::parse(long(body).as_bytes()).unwrap();
        let mirrors = bindings.mirrors(&entry(&file)).unwrap();
        let region = Region::new(entry(&file), mirrors, web.hosts.clone());
        let s = Set { region, ..web };
        let asked = s.good(&[1]);
        assert!(asked.starts_with("1:0-16383 2:0-16383 2:20000-"), "{asked}");
        assert_eq!(s.good(&[2]), format!("2:{}", at(&file, 2, 2)));
    }

    #[test]
    fn a_bad_file_does_not_replace_the_bindings_on_disk() {
        let temp = Temp::new("bindings");
        assert!(Bindings::read(&temp.0).is_none());
        let good = br#"{"format":1,"archives":{}}"#;
        assert!(Bindings::keep(&temp.0, good).unwrap().0.is_empty());
        assert_eq!(temp.files(), ["dem/mtarchive/v2/bindings.json"]);
        for bad in ["", r#"{"format":1,"archives":{"6-1-1.pmtiles":{}}}"#] {
            assert!(Bindings::keep(&temp.0, bad.as_bytes()).is_err());
        }
        let (bindings, time) = Bindings::read(&temp.0).unwrap();
        let age = System(Instant::now()).wall() - time;
        assert!(bindings.0.is_empty() && (-5. ..60.).contains(&age), "{age}");
        // Spaces are no fault, but the file is one byte too long.
        let mut long = vec![b' '; Bindings::LIMIT];
        long[..good.len()].copy_from_slice(good);
        let path = Bindings::path(&temp.0);
        std::fs::write(&path, &long).unwrap();
        assert!(Bindings::read(&temp.0).is_some());
        long.push(b' ');
        std::fs::write(&path, &long).unwrap();
        assert!(Bindings::read(&temp.0).is_none());
    }

    #[test]
    fn a_batch_reads_each_directory_once_and_joins_its_tiles() {
        // Leaves of 20 tiles: 1 to 23, 24 to 46 and 47 to 63.
        let file = made(&rows(), 20, 20_000);
        let s = set(file.clone(), 2, |_, _, part| Ok(part));
        assert_eq!(s.good(&[]), "");
        let own = |bytes: String| format!("1:{bytes}");
        let leaf: Vec<_> = leaves(&file).into_iter().map(own).collect();
        let tiles = |from, to| own(at(&file, from, to));
        // Tile 7 is absent, so nothing lies between 6 and 8.
        let expected = [HEADS[0], &leaf[0], &leaf[2]].join(" ");
        let runs = [tiles(6, 8), tiles(10, 10), tiles(50, 50)].join(" ");
        assert_eq!(
            s.good(&[8, 50, 7, 6, 10, 0, 6]),
            format!("{expected} {runs}")
        );
        // In the order of the file: tile 59 lies west of 12.
        let new = set(file.clone(), 1, |_, _, part| Ok(part));
        assert!(new.good(&[59, 12]).starts_with(&expected));
        // The second leaf is new, the head and the others are known.
        let expected = format!("{} {}", leaf[1], tiles(30, 30));
        assert_eq!(s.good(&[21, 49, 30]), expected);
        assert_eq!(s.good(&[14, 42]), "");
        // No directory can say anything about these.
        for key in [(12, 1984, 1536), (13, 3967, 3072), (15, 15872, 12288)] {
            assert!(s.region.locate(&[keys()[1], key]).is_err());
        }
        assert_eq!(s.asked(), "");
    }

    #[test]
    fn a_request_that_was_not_sent_is_no_failure_of_the_host() {
        let s = set(made(&rows(), 64, 20_000), 1, |_, _, part| Ok(part));
        let lost = || Err(Lost::Io(String::new()));
        let fails = |host: &Host| host.client.send(0, &s.hosts.stop, lost).is_err();
        // Three attempts each. The fifth opens the breaker for 30 seconds.
        assert!(fails(&s.hosts.each[0]) && fails(&s.hosts.each[0]));
        s.clock.sleep(1.);
        assert!(s.get(&[1]).is_err() && s.asked().is_empty());
        s.clock.sleep(29.);
        s.good(&[1]);
    }

    #[test]
    fn a_run_has_4_mib_at_most() {
        let tile = |i: u64, length| ((13, i as i64, 0), (i * (2 << 20), length));
        let two = 2 << 20;
        let sizes = |tiles: &[(Key, Span)]| -> Vec<_> {
            let runs = Region::runs(tiles).into_iter();
            runs.map(|run| (run.bytes, run.tiles.len())).collect()
        };
        let all = [tile(2, two), tile(0, two), tile(1, two), tile(2, two)];
        assert_eq!(sizes(&all), [(0..2 * two, 2), (2 * two..3 * two, 2)]);
        // One byte between two tiles.
        let gap = [tile(0, two - 1), tile(1, two)];
        assert_eq!(sizes(&gap), [(0..two - 1, 1), (two..2 * two, 1)]);
    }

    type Kind = (&'static str, usize, bool, fn(Part) -> Changed);

    fn status(name: &str) -> Changed {
        let (etag, content_range) = (Some("\"tag 0\"".into()), None);
        answer(name).map(|answer| Part {
            answer,
            etag,
            content_range,
        })
    }

    fn size(part: Part, size: &str) -> Changed {
        let content_range = Some(format!("bytes 0-9/{size}"));
        Ok(Part {
            content_range,
            ..part
        })
    }

    /// Requests until the copy is given up, and whether it is asked again after
    /// 30 s. But for that time these are the rules of Region.get and
    /// Region._range in Python.
    const KINDS: [Kind; 18] = [
        ("whole file", 1, true, |part| {
            let mut part = part;
            part.answer.status = 200;
            Ok(part)
        }),
        ("200 without a body", 1, true, |_| status("ok")),
        ("short", 1, true, |mut part| {
            part.answer.body.pop();
            Ok(part)
        }),
        ("long", 1, true, |mut part| {
            part.answer.body.extend([0; 16384]);
            Ok(part)
        }),
        ("no total", 1, true, |mut part| {
            part.content_range = None;
            Ok(part)
        }),
        ("unknown total", 1, true, |part| size(part, "*")),
        ("web page", 1, true, |mut part| {
            part.answer.content_type = "text/html".into();
            Ok(part)
        }),
        ("404", 1, true, |_| status("404")),
        ("403", 1, true, |_| status("403")),
        ("416", 1, true, |_| status("416")),
        ("503", 3, true, |_| status("503")),
        ("redirect", 3, true, |_| status("302")),
        ("timeout", 3, true, |_| status("io")),
        ("412", 1, false, |_| status("412")),
        ("other total", 1, false, |part| size(part, "19")),
        ("other total and short", 1, false, |mut part| {
            part.answer.body.pop();
            size(part, "19")
        }),
        ("other ETag", 1, false, |part| {
            let etag = Some("\"tag 1\"".into());
            Ok(Part { etag, ..part })
        }),
        ("no ETag", 1, false, |part| {
            let etag = None;
            Ok(Part { etag, ..part })
        }),
    ];

    #[test]
    fn a_wrong_answer_leads_to_the_other_copy() {
        let file = made(&rows(), 64, 20_000);
        let (leaf, first) = (&leaves(&file)[0], at(&file, 1, 1));
        let data: u64 = first.split('-').next().unwrap().parse().unwrap();
        let tile = |host, i| format!("{host}:{}", at(&file, i, i));
        for (name, requests, again, change) in KINDS {
            // From the first request on.
            let s = set(file.clone(), 2, move |host, _, part| match host {
                0 => change(part),
                _ => Ok(part),
            });
            let mut expected = vec![HEADS[0].to_owned(); requests];
            expected.extend([HEADS[1].into(), format!("2:{leaf}"), tile(2, 1)]);
            assert_eq!(s.good(&[1, 0]), expected.join(" "), "{name}");
            // Only in a tile.
            let s = set(file.clone(), 2, move |host, bytes, part| match host {
                0 if bytes.start >= data => change(part),
                _ => Ok(part),
            });
            let mut expected = vec![HEADS[0].to_owned(), format!("1:{leaf}")];
            expected.extend(vec![tile(1, 1); requests]);
            expected.extend([HEADS[1].into(), tile(2, 1)]);
            assert_eq!(s.good(&[1]), expected.join(" "), "{name}");
            s.clock.sleep(29.);
            assert_eq!(s.good(&[2]), tile(2, 2), "{name}");
            s.clock.sleep(1.);
            let mut expected = vec![tile(1, 3); if again { requests } else { 0 }];
            expected.push(tile(2, 3));
            assert_eq!(s.good(&[3]), expected.join(" "), "{name}");
            // Without another copy there is no tile and no absence.
            let s = set(file.clone(), 1, move |_, _, part| change(part));
            for asked in [vec![HEADS[0]; requests].join(" "), String::new()] {
                let error = s.get(&[7]).unwrap_err();
                assert!(error.starts_with("6-31-24.pmtiles: "), "{error}");
                assert_eq!(s.asked(), asked, "{name}");
            }
            // Directories in memory count until the only copy is found wrong.
            let s = set(file.clone(), 1, move |_, bytes, part| match bytes.start {
                start if start >= data => change(part),
                _ => Ok(part),
            });
            assert!(s.get(&[1]).is_err());
            assert_eq!(s.get(&[7]).is_ok(), again, "{name}");
        }
    }

    #[test]
    fn a_late_answer_does_not_bring_a_wrong_copy_back() {
        // Another thread finds the copy wrong while this one reads its head.
        let copies = Arc::new(Mutex::new(None::<Arc<Copies>>));
        let own = copies.clone();
        let s = set(made(&rows(), 64, 0), 1, move |_, _, part| {
            own.lock().unwrap().as_ref().unwrap().state().trust[0] = Trust::Wrong;
            Ok(part)
        });
        *copies.lock().unwrap() = Some(s.region.copies.clone());
        assert!(s.get(&[1]).is_err() && s.get(&[1]).is_err());
        assert_eq!(s.asked(), HEADS[0]);
        copies.lock().unwrap().take();
    }

    #[test]
    fn both_copies_must_start_alike() {
        let file = made(&rows(), 64, 20_000);
        let s = set(file, 2, |host, bytes, mut part| {
            if host == 0 && bytes.start > 0 {
                return status("404");
            } else if host == 1 {
                part.answer.body[200] ^= 1;
            }
            Ok(part)
        });
        let error = s.get(&[1]).unwrap_err();
        assert!(error.contains("another start"), "{error}");
        s.asked();
        s.clock.sleep(300.);
        // The second copy is off for good.
        assert!(s.get(&[1]).is_err());
        assert!(!s.asked().contains("2:"));
    }

    #[test]
    fn a_broken_archive_proves_nothing() {
        let file = made(&rows(), 64, 20_000);
        let root = 127..127 + usize::from(file[16]);
        // Where, the new byte, and the requests of two questions.
        for (i, byte, requests) in [
            (0, b'X', 2), // no head at all: read again
            (97, 3, 1),   // unknown compression
            (98, 2, 1),   // packed tiles
            (99, 1, 1),   // vector tiles
            (root.start, 9, 1),
            (20_012, 255, 3), // the leaf, which is read again
        ] {
            let mut file = file.clone();
            file[i] = byte;
            let s = set(file, 1, |_, _, part| Ok(part));
            assert!(s.get(&[7]).is_err() && s.get(&[7]).is_err(), "{i}");
            assert_eq!(s.asked().split(' ').count(), requests, "{i}");
        }
        // One tile as long as the reader takes, one longer, one past the end, a
        // leaf longer than any read, and one that names itself.
        let own = keys()[1];
        let long = MAX_BODY + 1;
        for (entries, right) in [
            (vec![(id(own), 1, 0, MAX_BODY)], true),
            (vec![(id(own), 1, 0, long)], false),
            (vec![(id(own), 1, long, 40)], false),
            (vec![(id(own), 0, 0, RUN + 1)], false),
            (vec![(id(own), 0, 0, 8)], false),
        ] {
            let mut file = b"PMTiles\x03".to_vec();
            let root = directory(&entries);
            let sections = [127, root.len() as u64, 0, 0, 200, 9 << 20, 200, long];
            file.extend(sections.iter().flat_map(|v| v.to_le_bytes()));
            file.resize(127, 0);
            file[97..100].copy_from_slice(&[1, 1, 4]);
            file.extend(&root);
            file.resize(200, 0);
            file.extend(root);
            file.resize(200 + (10 << 20), 0);
            let s = set(file, 1, |_, _, part| Ok(part));
            let found = s.region.locate(&[own]);
            assert_eq!(
                found.is_ok_and(|f| f.tiles.len() == 1),
                right,
                "{entries:?}"
            );
            // Only the head was asked for.
            assert_eq!(s.asked().split(' ').count(), 1, "{entries:?}");
        }
    }

    #[test]
    fn an_entry_without_bytes_is_an_absent_tile() {
        let keys = keys();
        // Tile 1 has no bytes, and 2 to 4 share theirs.
        let rows = vec![(id(keys[1]), 1, vec![]), (id(keys[2]), 3, body(2))];
        let s = set(made(&rows, 64, 0), 1, |_, _, part| Ok(part));
        let found = s.region.locate(&keys[..6]).unwrap();
        let sorted = |which: &[usize]| {
            let mut keys: Vec<Key> = which.iter().map(|&i| keys[i]).collect();
            keys.sort();
            keys
        };
        assert_eq!(found.absent, sorted(&[0, 1, 5]));
        let run = &Region::runs(&found.tiles)[..];
        assert_eq!(run.len(), 1);
        let tiles = s.region.read(&run[0]).unwrap();
        assert!(tiles.iter().all(|tile| tile.1 == body(2)));
        assert_eq!(tiles.len(), 3);
        // The head has the directory, too.
        assert_eq!(s.asked().split(' ').count(), 2);
    }

    #[test]
    fn an_archive_smaller_than_its_first_read_is_whole() {
        let keys = keys();
        let small = |n| made(&vec![(id(keys[1]), 1, vec![7; n])], 64, 0);
        // The smallest one of the release has 299 bytes.
        let file = (1..200).map(small).find(|file| file.len() == 299).unwrap();
        let s = set(file, 1, |_, _, part| Ok(part));
        let found = s.region.locate(&keys[..2]).unwrap();
        assert_eq!((found.tiles.len(), found.absent.len()), (1, 1));
        let tiles = s.region.read(&Region::runs(&found.tiles)[0]).unwrap();
        assert!(tiles[0].1.iter().all(|&b| b == 7));
        assert!(s.asked().ends_with("-298"));
        // Past its end is no request: a refusal would pause the whole host.
        let past = Run {
            bytes: 290..300,
            tiles: vec![],
        };
        assert!(s.region.read(&past).is_err());
        assert_eq!(s.asked(), "");
    }

    #[test]
    fn a_stop_ends_the_reads() {
        let hosts = Arc::new(Mutex::new(None::<Arc<Hosts>>));
        let own = hosts.clone();
        let s = set(made(&rows(), 64, 0), 2, move |_, _, _| {
            own.lock().unwrap().as_ref().unwrap().stop();
            status("io")
        });
        *hosts.lock().unwrap() = Some(s.hosts.clone());
        assert!(s.get(&[1]).unwrap_err().contains("stopped"));
        // No second attempt and no other copy, now or later.
        assert_eq!(s.asked(), HEADS[0]);
        assert!(s.get(&[1]).is_err());
        assert_eq!((s.asked(), s.clock.now()), (String::new(), 5.));
        hosts.lock().unwrap().take();
    }

    #[test]
    fn a_failing_host_gets_one_probe() {
        let failing = Arc::new(AtomicBool::new(true));
        let own = failing.clone();
        let s = set(made(&rows(), 64, 0), 1, move |_, _, part| {
            match own.load(Ordering::Relaxed) {
                true => status("500"),
                false => Ok(part),
            }
        });
        let back = || *s.hosts.each[0].away_until.lock().unwrap() = 0.;
        let requests = |good: bool| {
            back(); // as other threads that asked at the same time
            assert_eq!(s.get(&[0]).is_ok(), good);
            s.asked().matches("1:").count()
        };
        // Five failures open the breaker for 30 s. The probe is one request.
        assert_eq!([(); 3].map(|()| requests(false)), [3, 2, 0]);
        s.clock.sleep(30.);
        assert_eq!([(); 2].map(|()| requests(false)), [1, 0]);
        s.clock.sleep(60.);
        failing.store(false, Ordering::Relaxed);
        assert_eq!([(); 2].map(|()| requests(true)), [1, 0]);
    }

    #[test]
    fn a_412_counts_for_the_breaker_and_other_wrong_files_do_not() {
        for (name, requests) in [("412", 5), ("other total", 6), ("no ETag", 6)] {
            let change = KINDS.iter().find(|kind| kind.0 == name).unwrap().3;
            let s = set(made(&rows(), 64, 0), 1, move |_, _, part| change(part));
            for _ in 0..6 {
                let (entry, mirrors) = (&s.region.copies.entry, &s.region.copies.mirrors);
                let new = Region::new(entry.clone(), mirrors.clone(), s.hosts.clone());
                assert!(new.locate(&keys()[..1]).is_err());
            }
            assert_eq!(s.asked().split(' ').count(), requests, "{name}");
        }
    }

    #[test]
    fn each_host_has_the_limits_of_python() {
        // Demand leaves two tokens. A file of 299 bytes takes one request.
        for (host, burst, rate) in [(0, 58, 20.), (1, 28, 10.)] {
            let s = set(made(&rows(), 64, 0), 2, |_, _, part| Ok(part));
            let mirrors = vec![s.region.copies.mirrors[host].clone()];
            for i in 0..burst + 10 {
                let entry = s.region.copies.entry.clone();
                let new = Region::new(entry, mirrors.clone(), s.hosts.clone());
                new.locate(&keys()[..1]).unwrap();
                let waited = f64::from((i - burst + 1i32).max(0)) / rate;
                assert!((s.clock.now() - 5. - waited).abs() < 1e-6, "{host} {i}");
            }
        }
    }
}
