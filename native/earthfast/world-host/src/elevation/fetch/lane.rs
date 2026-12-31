//! Tiles of zoom 13 and more, from Mapterhorn's regional archives (region.rs).
//! They have a queue and threads of their own: a tile host that hangs does not
//! hold them up, nor an archive host the packs.
use super::{
    region::{Bindings, Entry, Found, Mirror, Region, Run},
    unwritten, Inner, Packs, Want, HOLD, LOOK, PATIENCE,
};
use crate::elevation::mirror::{Key, Refused};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, VecDeque},
    panic::{catch_unwind, AssertUnwindSafe},
    sync::{Arc, MutexGuard},
    thread,
};

/// A tile of zoom 6. It has one archive at most.
pub(super) type Cell = (i64, i64);

/// Requests at once, each on a thread. The hosts allow 12 and 6.
const THREADS: usize = 6;
/// Archives that keep their directories in memory, up to 4 MiB each. More than
/// THREADS, so that one of them is always idle.
const OPEN: usize = 8;
/// From this age on the bindings are read again, and so often after a failure,
/// in seconds. Python doubles the second one up to six hours.
const AGE: f64 = 86400.;
const RETRY: f64 = 600.;
/// So long everybody waits for new bindings while there are old ones.
const SHORT: f64 = 5.;

pub(super) fn cell((zoom, x, y): Key) -> Cell {
    (x >> (zoom - 6), y >> (zoom - 6))
}

/// The name of its archive.
fn archive(key: Key) -> String {
    let (x, y) = cell(key);
    format!("6-{x}-{y}.pmtiles")
}

/// The bindings in use, with their time, and the last try to get new ones.
pub(super) struct Bound {
    pub(super) now: Option<(Arc<Bindings>, f64)>,
    pub(super) tried: f64,
}

struct Flight {
    waits: usize,
    /// None while it waits for a thread or is on its way. Then whether it was
    /// good, and when it ended.
    end: Option<(bool, f64)>,
}

/// What one thread does at a time. Neither is ever empty.
enum Job {
    /// Look up where tiles of one archive are.
    Find(Vec<Key>),
    Read(Arc<Region>, Run),
}

impl Job {
    fn keys(&self) -> Vec<Key> {
        match self {
            Self::Find(keys) => keys.clone(),
            Self::Read(_, run) => run.tiles.iter().map(|tile| tile.0).collect(),
        }
    }
}

#[derive(Default)]
pub(super) struct Lane {
    flights: BTreeMap<Key, Flight>,
    /// Tiles that nobody has looked up yet.
    find: Vec<Key>,
    /// The archives of the lookups on their way. The next one for the same
    /// archive waits, because it finds the directories in memory then.
    busy: Vec<Cell>,
    runs: VecDeque<(Arc<Region>, Run)>,
    threads: usize,
    /// Every archive that was asked. It remembers which copies are wrong.
    regions: HashMap<Cell, (Vec<Mirror>, Arc<Region>)>,
    /// Those with directories in memory, the last one used at the end.
    open: Vec<Cell>,
}

impl Lane {
    /// The archives with tiles to look up that no thread asks now.
    fn idle(&self) -> BTreeSet<Cell> {
        let cells = self.find.iter().map(|&key| cell(key));
        cells.filter(|c| !self.busy.contains(c)).collect()
    }

    fn next(&mut self) -> Option<Job> {
        if let Some((region, run)) = self.runs.pop_front() {
            return Some(Job::Read(region, run));
        }
        let mut cells = self.find.iter().map(|&key| cell(key));
        let first = cells.find(|c| !self.busy.contains(c))?;
        let (own, rest) = std::mem::take(&mut self.find)
            .into_iter()
            .partition(|&key| cell(key) == first);
        self.find = rest;
        self.busy.push(first);
        Some(Job::Find(own))
    }

    /// All tiles of a question at once, so that they become few requests.
    fn enter(&mut self, keys: &[Key], now: f64) {
        self.flights
            .retain(|_, f| f.waits > 0 || f.end.is_none_or(|(_, at)| now - at < HOLD));
        for &key in keys {
            let find = &mut self.find;
            let flight = self.flights.entry(key).or_insert_with(|| {
                find.push(key);
                Flight {
                    waits: 0,
                    end: None,
                }
            });
            flight.waits += 1;
        }
    }

    fn waited(&self, key: &Key) -> bool {
        self.flights.get(key).is_some_and(|f| f.waits > 0)
    }

    /// A question ends. What is still in the queue and nobody else waits for
    /// goes with it. A read stays while somebody waits for one of its tiles.
    fn leave(&mut self, keys: &[Key]) {
        for key in keys {
            if let Some(flight) = self.flights.get_mut(key) {
                flight.waits -= 1;
            }
        }
        let find = std::mem::take(&mut self.find).into_iter();
        let (find, mut gone): (Vec<_>, Vec<_>) = find.partition(|key| self.waited(key));
        self.find = find;
        let runs = std::mem::take(&mut self.runs).into_iter();
        let needed = |(_, run): &(_, Run)| run.tiles.iter().any(|tile| self.waited(&tile.0));
        let (runs, rest): (VecDeque<_>, VecDeque<_>) = runs.partition(needed);
        self.runs = runs;
        gone.extend(rest.iter().flat_map(|(_, run)| &run.tiles).map(|t| t.0));
        for key in gone {
            self.flights.remove(&key);
        }
    }

    fn end(&mut self, keys: impl IntoIterator<Item = Key>, good: bool, now: f64) {
        for key in keys {
            if let Some(flight) = self.flights.get_mut(&key) {
                flight.end = Some((good, now));
            }
        }
    }

    /// After a lookup its tiles go on as reads, if somebody still waits.
    fn finish(&mut self, job: Job, result: Result<Option<(Arc<Region>, Found)>, ()>, now: f64) {
        let keys = job.keys();
        if let Job::Find(_) = job {
            self.busy.retain(|&c| c != cell(keys[0]));
        }
        let Ok(Some((region, found))) = result else {
            return self.end(keys, result.is_ok(), now);
        };
        self.end(found.absent, true, now);
        let (wanted, rest): (Vec<_>, Vec<_>) =
            found.tiles.into_iter().partition(|t| self.waited(&t.0));
        for (key, _) in rest {
            self.flights.remove(&key);
        }
        let runs = Region::runs(&wanted).into_iter();
        self.runs.extend(runs.map(|run| (region.clone(), run)));
    }
}

impl Packs {
    /// The walk of `Supply::deeper`. The disk says after each round what is
    /// left, so a tile that came without being readable ends it.
    pub(super) fn walk(
        &self,
        keys: &[Key],
        wanted: &dyn Fn(Key) -> bool,
        cancel: &dyn Fn() -> bool,
    ) -> Result<(), Refused> {
        let inner = &self.0;
        let end = inner.clock.now() + PATIENCE;
        let list = inner.list.get().is_none().then_some(Want::List);
        self.bring(list.as_slice(), end, cancel)?;
        let list = &inner.list.get().ok_or(Refused::Failed)?.0;
        let (mut todo, mut asked) = (keys.to_vec(), BTreeSet::new());
        loop {
            let mut next = BTreeSet::new();
            for mut key in todo {
                // Up to the first one that is not known to be absent.
                while key.0 > 12 && wanted(key) {
                    if !list.unlisted(key) {
                        match inner.store.stored(key) {
                            Some(true) => break,
                            Some(false) => {}
                            None => {
                                next.insert(key);
                                break;
                            }
                        }
                    }
                    key = (key.0 - 1, key.1 >> 1, key.2 >> 1);
                }
            }
            if next.is_empty() {
                return Ok(());
            } else if !next.is_disjoint(&asked) {
                return Err(Refused::Failed);
            }
            todo = next.iter().copied().collect();
            asked.append(&mut next);
            if let Some(key) = todo.iter().find(|&&key| inner.entry(key).is_none()) {
                inner.regional(*key);
                return Err(Refused::Regional);
            }
            if inner.hosts.is_none() {
                inner.log(archive(todo[0]), "offline, and a tile is not on disk");
                return Err(Refused::Failed);
            }
            self.bind(&todo, end, cancel)?;
            self.ferry(&todo, end, cancel)?;
        }
    }

    /// Load archives.json, or renew it once a day. An old one stays in use if
    /// no new one comes. One whose copies of an archive are all other files now
    /// is out of date before the day ends.
    fn bind(&self, keys: &[Key], end: f64, cancel: &dyn Fn() -> bool) -> Result<(), Refused> {
        let inner = &self.0;
        let changed = {
            let lane = inner.lane();
            let regions = keys.iter().filter_map(|&key| lane.regions.get(&cell(key)));
            regions.into_iter().any(|(_, region)| !region.valid())
        };
        let short = {
            let (mut bound, now) = (inner.bound(), inner.clock.now());
            let age = bound.now.as_ref().map(|(_, at)| now - at);
            let old = |age: f64| age >= AGE || changed;
            let due = age.is_some_and(old) && now - bound.tried >= RETRY;
            // One on its way or just ended is used, without a request. That must
            // not count as a try, or the next one waits for RETRY.
            if due && Inner::began(inner, Want::Bindings) {
                bound.tried = now;
            }
            match age {
                None => None,
                Some(age) if !old(age) || now >= bound.tried + SHORT => return Ok(()),
                Some(_) => Some(bound.tried + SHORT),
            }
        };
        match self.bring(&[Want::Bindings], short.unwrap_or(end), cancel) {
            Err(Refused::Failed) if short.is_some() => Ok(()),
            result => result,
        }
    }

    /// Bring these tiles, or the records of their absence, and wait for them.
    fn ferry(&self, keys: &[Key], end: f64, cancel: &dyn Fn() -> bool) -> Result<(), Refused> {
        let inner = &self.0;
        let mut lane = inner.lane();
        lane.enter(keys, inner.clock.now());
        Inner::man(inner, &mut lane);
        drop(lane);
        let result = loop {
            if inner.stopped() || cancel() {
                break Err(Refused::Cancelled);
            }
            let lane = inner.lane();
            let ends = keys.iter().filter_map(|key| lane.flights.get(key));
            let ends: Vec<_> = ends.map(|flight| flight.end).collect();
            if ends.iter().flatten().any(|end| !end.0) {
                break Err(Refused::Failed);
            } else if ends.iter().all(Option::is_some) {
                break Ok(());
            } else if inner.clock.now() >= end {
                break Err(Refused::Failed);
            }
            drop(inner.arrived.wait_timeout(lane, LOOK));
        };
        inner.lane().leave(keys);
        result
    }
}

impl Inner {
    /// Never held during a request or a write.
    pub(super) fn lane(&self) -> MutexGuard<'_, Lane> {
        self.lane.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub(super) fn bound(&self) -> MutexGuard<'_, Bound> {
        self.bound.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// The archive of this tile's cell, if the list has a right one.
    pub(super) fn entry(&self, key: Key) -> Option<&Entry> {
        self.list.get()?.1.get(&cell(key))
    }

    /// A thread for each job that has none. One too many finds nothing.
    fn man(inner: &Arc<Self>, lane: &mut Lane) {
        let jobs = lane.runs.len() + lane.idle().len();
        for _ in 0..jobs.min(THREADS - lane.threads) {
            let own = Arc::clone(inner);
            let thread = thread::Builder::new().name("lidar".into());
            // Detached, as those of the packs.
            if thread.spawn(move || Self::haul(&own)).is_err() {
                break;
            }
            lane.threads += 1;
        }
        if jobs > 0 && lane.threads == 0 {
            let now = inner.clock.now();
            while let Some(job) = lane.next() {
                lane.finish(job, Err(()), now);
            }
        }
    }

    fn haul(inner: &Arc<Self>) {
        let mut lane = inner.lane();
        while let Some(job) = lane.next() {
            drop(lane);
            // A flight that never ends would keep its waiters to the limit.
            let result = catch_unwind(AssertUnwindSafe(|| inner.carry(&job)));
            let result = result.unwrap_or_else(|_| Err("a fault in this program".into()));
            let result = result.map_err(|cause| {
                let name = archive(job.keys()[0]);
                let cause = cause.strip_prefix(&format!("{name}: ")).unwrap_or(&cause);
                inner.log(name, cause);
            });
            lane = inner.lane();
            lane.finish(job, result, inner.clock.now());
            Self::man(inner, &mut lane);
            inner.arrived.notify_all();
        }
        lane.threads -= 1;
    }

    /// Blocks, up to a minute for each request to a host that hangs.
    fn carry(&self, job: &Job) -> Result<Option<(Arc<Region>, Found)>, String> {
        let now = self.clock.wall();
        match job {
            Job::Find(keys) => {
                let region = self.region(keys[0])?;
                let found = region.locate(keys)?;
                let absent = found.absent.iter().copied();
                self.store.put_misses(absent, now).map_err(unwritten)?;
                Ok(Some((region, found)))
            }
            Job::Read(region, run) => {
                let tiles = region.read(run)?;
                let tiles: Vec<_> = tiles.iter().map(|(key, body)| (*key, &body[..])).collect();
                let stored = self.store.put_tiles(&tiles, now, || self.stopped());
                stored.map_err(unwritten).map(|()| None)
            }
        }
    }

    /// The archive of this tile, with the copies that are right today.
    fn region(&self, key: Key) -> Result<Arc<Region>, String> {
        let hosts = self.hosts.as_ref().ok_or("offline")?;
        let entry = self.entry(key).ok_or("not in the file list")?;
        let bindings = self.bound().now.as_ref().map(|now| now.0.clone());
        let mirrors = bindings.ok_or("no archives.json")?.mirrors(entry)?;
        let (own, mut lane) = (cell(key), self.lane());
        let new = || {
            let region = Region::new(entry.clone(), mirrors.clone(), hosts.clone());
            (mirrors.clone(), Arc::new(region))
        };
        let slot = lane.regions.entry(own).or_insert_with(new);
        if slot.0 != mirrors {
            *slot = new();
        }
        let region = slot.1.clone();
        lane.open.retain(|&c| c != own);
        lane.open.push(own);
        while lane.open.len() > OPEN {
            let closed = |c: &Cell| lane.regions.get(c).is_none_or(|slot| slot.1.close());
            let Some(at) = lane.open.iter().position(closed) else {
                break;
            };
            lane.open.remove(at);
        }
        Ok(region)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        elevation::{
            fetch::{
                client::tests::{answer, Manual},
                pack::{made as packed, Pack},
                region::tests::{id, made, Rows, SUM},
                store::tests::Temp,
                Answer, Clock, Config, Lost, Part, Transport,
            },
            mirror::Supply,
        },
        pmtiles::archive::Header,
    };
    use std::{
        ops::Range,
        sync::{
            atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst},
            Mutex,
        },
        thread::{scope, sleep},
        time::{Duration, Instant},
    };

    const HOME: Cell = (31, 24);
    /// In a cell whose archive has no MD5 in the list, and in one without any.
    const ODD: Key = (16, 40 << 10, 24 << 10);
    const BARE: Key = (16, 0, 0);
    const PACK: Key = (12, 31 << 6, 24 << 6);

    /// Tile `i` of 32 x 32 of zoom 16 in the corner of a cell.
    fn tile((x, y): Cell, i: i64) -> Key {
        (16, (x << 10) + i % 32, (y << 10) + i / 32)
    }

    fn home(i: i64) -> Key {
        tile(HOME, i)
    }

    fn up((zoom, x, y): Key) -> Key {
        (zoom - 1, x >> 1, y >> 1)
    }

    /// In every cell: 16 tiles of zoom 16 in one square, all neighbours in the
    /// file, one far from them, and the grandparent of an absent one.
    fn there(cell: Cell) -> Vec<Key> {
        let square = (0..4).flat_map(|y| (0..4).map(move |x| 32 * y + x));
        let mut keys: Vec<_> = square.map(|i| tile(cell, i)).collect();
        keys.push(tile(cell, 400));
        keys.push(up(up(tile(cell, 900))));
        keys.sort_by_key(|&key| id(key));
        keys
    }

    /// The tile host and both archive hosts. `hangs` and `fails` are parts of
    /// the names of requests.
    struct Web {
        files: BTreeMap<String, Vec<u8>>,
        bindings: Mutex<String>,
        tag: Mutex<&'static str>,
        hangs: Mutex<&'static str>,
        fails: Mutex<&'static str>,
        asked: Mutex<Vec<String>>,
        at_once: AtomicUsize,
    }

    impl Web {
        /// A name in `fails` with `!` at its end is a panic.
        fn ask(&self, name: &str) -> Result<(), Lost> {
            self.asked.lock().unwrap().push(name.into());
            let own = |part: &str| !part.is_empty() && name.contains(part);
            self.at_once.fetch_add(1, SeqCst);
            until(|| !own(*self.hangs.lock().unwrap()));
            self.at_once.fetch_sub(1, SeqCst);
            let fails = *self.fails.lock().unwrap();
            assert!(!fails.strip_suffix('!').is_some_and(own), "on purpose");
            // No second attempt, and nothing for the breaker.
            (!own(fails)).then_some(()).ok_or(Lost::TooLarge)
        }
    }

    impl Transport for Web {
        fn get(&self, url: &str, _: usize) -> Result<Answer, Lost> {
            let name = url.strip_prefix("http://host/dem/mapterhorn/").unwrap();
            self.ask(name)?;
            let body = match self.files.get(name) {
                Some(body) => body.clone(),
                None if name != "archives.json" => return answer("404"),
                None => self.bindings.lock().unwrap().clone().into(),
            };
            answer("ok").map(|answer| Answer { body, ..answer })
        }
        fn range(&self, url: &str, bytes: Range<u64>, tag: &str) -> Result<Part, Lost> {
            let name = url.rsplit('/').next().unwrap();
            let base = "http://host/mapterhorn/mapterhorn/";
            assert_eq!(url, format!("{base}{name}"), "the one bound copy");
            let file = &self.files[name];
            let part = match bytes.start {
                0 => "head",
                start if start < Header::parse(file).unwrap().data_offset => "leaf",
                _ => "tiles",
            };
            self.ask(&format!("{name} {part}"))?;
            let right = tag == *self.tag.lock().unwrap();
            let end = file.len().min(bytes.end as usize);
            let mut answer = answer(if right { "206" } else { "412" })?;
            answer.body = file[bytes.start as usize..end].to_vec();
            Ok(Part {
                answer,
                etag: Some(tag.into()),
                content_range: Some(format!("bytes 0-0/{}", file.len())),
            })
        }
    }

    fn until(what: impl Fn() -> bool) {
        let start = Instant::now();
        while !what() {
            assert!(start.elapsed() < Duration::from_secs(20));
            sleep(Duration::from_millis(1));
        }
    }

    /// archives.json with this ETag for the archives of these files.
    fn bindings(files: &BTreeMap<String, Vec<u8>>, tag: &str) -> String {
        let bound = |(name, file): (&String, &Vec<u8>)| {
            let (size, tag) = (file.len(), tag.replace('"', "\\\""));
            format!(
                r#""{name}":{{"md5":"{SUM}","size":{size},"mirrors":{{"data.source.coop":"{tag}"}}}}"#
            )
        };
        let archives = files.iter().filter(|file| file.0.ends_with("pmtiles"));
        let archives: Vec<_> = archives.map(bound).collect();
        format!(r#"{{"format":1,"archives":{{{}}}}}"#, archives.join(","))
    }

    struct Set {
        web: Arc<Web>,
        clock: Arc<Manual>,
        packs: Arc<Packs>,
        temp: Temp,
    }

    /// A tile host and the archives of `count` cells from HOME to the east.
    fn set(count: i64) -> Set {
        let mut files = BTreeMap::new();
        let mut items = vec![r#"{"name":"6-40-24.pmtiles","max_zoom":17}"#.to_owned()];
        for x in 0..count {
            let cell = (HOME.0 + x, HOME.1);
            let rows: Rows = (there(cell).into_iter().zip(1..))
                .map(|(key, i)| (id(key), 1, vec![i; 30]))
                .collect();
            // The directory starts behind the first read.
            let file = made(&rows, 64, 20_000);
            let (name, size) = (format!("6-{}-{}.pmtiles", cell.0, cell.1), file.len());
            items.push(format!(
                r#"{{"name":"{name}","md5sum":"{SUM}","size":{size},"max_zoom":17}}"#
            ));
            files.insert(name, file);
        }
        let list = format!(r#"{{"version":"0.0.13","items":[{}]}}"#, items.join(","));
        files.insert("0.0.13/download_urls.json".into(), list.into());
        let pack = Pack::of(PACK);
        files.insert("0.0.13/index.bin".into(), packed::index(12, &[pack]));
        let body = packed::pack(pack, |_| Some(&[9; 40]));
        files.insert(format!("0.0.13/{}", pack.path()), body);
        let web = Arc::new(Web {
            bindings: bindings(&files, "\"a\"").into(),
            files,
            tag: "\"a\"".into(),
            hangs: "".into(),
            fails: "".into(),
            asked: Mutex::default(),
            at_once: 0.into(),
        });
        let (temp, clock) = (Temp::new("lane"), Arc::new(Manual(5f64.into())));
        let packs = open(&temp, "http://host/", Some(web.clone()), clock.clone());
        Set {
            web,
            clock,
            packs,
            temp,
        }
    }

    type Net = Option<Arc<dyn Transport>>;
    fn open(temp: &Temp, base: &str, net: Net, clock: Arc<Manual>) -> Arc<Packs> {
        let config = Config {
            cache: temp.0.clone(),
            base: base.into(),
            release: "0.0.13".into(),
        };
        Packs::timed(config, net, clock).unwrap()
    }

    impl Set {
        /// The requests since the last time, in their order.
        fn asked(&self) -> String {
            let asked = std::mem::take(&mut *self.web.asked.lock().unwrap());
            let asked = asked.join(", ").replace(".pmtiles", "");
            asked.replace("0.0.13/", "")
        }
        fn get(&self, keys: &[Key]) -> Result<(), Refused> {
            let start = Instant::now(); // a wait without an end fails its test
            let late = || start.elapsed() > Duration::from_secs(10);
            self.packs.deeper(keys, &|_| true, &late)
        }
        fn stored(&self, key: Key) -> Option<bool> {
            self.packs.0.store.stored(key)
        }
        fn lane(&self) -> MutexGuard<'_, Lane> {
            self.packs.0.lane()
        }
        /// All threads have ended, so the folder can go away.
        fn quiet(&self) {
            until(|| self.lane().threads == 0 && self.packs.0.board().threads == 0);
        }
        fn hang(&self, name: &'static str) {
            *self.web.hangs.lock().unwrap() = name;
        }
        fn fail(&self, name: &'static str) {
            *self.web.fails.lock().unwrap() = name;
        }
        /// The tiles on disk, and the zooms with a record of absence.
        fn files(&self) -> (usize, Vec<String>) {
            let files = self.temp.files();
            let zoom = |file: &String| file.split('/').nth(3).unwrap().to_owned();
            let misses = files.iter().filter(|file| file.ends_with("_misses"));
            let tiles = files.iter().filter(|file| file.ends_with(".webp"));
            (tiles.count(), misses.map(zoom).collect())
        }
        fn logged(&self, name: &str) -> bool {
            self.packs.0.board().logged.contains_key(name)
        }
    }

    const FIRST: &str = "download_urls.json, archives.json, 6-31-24 head, 6-31-24 leaf";

    #[test]
    fn a_block_is_few_requests_and_serves_a_later_start_offline() {
        let s = set(1);
        let gap = home(900);
        let (left, mut keys) = (home(33), there(HOME));
        keys.retain(|&key| key.0 == 16 && key != left);
        keys.extend([gap, BARE, gap]);
        assert_eq!(s.get(&keys), Ok(()));
        // The square in two parts, and the grandparent of the gap.
        let asked = s.asked();
        assert_eq!(asked, format!("{FIRST}{}", ", 6-31-24 tiles".repeat(3)));
        let misses = ["15", "16"].map(String::from).to_vec();
        assert_eq!(s.files(), (17, misses));
        let own = Pack::of(PACK).path();
        assert_eq!(s.stored(up(up(gap))), Some(true));
        for (key, i) in there(HOME).into_iter().zip(1..).filter(|t| t.0 != left) {
            let (zoom, x, y) = key;
            let file = format!("dem/mapterhorn/0.0.13/{zoom}/{x}/{y}.webp");
            assert_eq!(std::fs::read(s.temp.0.join(file)).unwrap(), [i; 30]);
        }
        assert_eq!(s.get(&keys), Ok(()));
        assert_eq!(s.asked(), "");
        // A place with an archive reads packs, too, where the archive has gaps.
        assert_eq!(s.packs.prepare(&[PACK], true, &|| false), Ok(()));
        assert_eq!(s.asked(), format!("index.bin, {own}"));
        s.quiet();
        let later = open(&s.temp, "http://host/", None, s.clock.clone());
        assert_eq!(later.deeper(&keys, &|_| true, &|| false), Ok(()));
        let result = later.deeper(&[left], &|_| true, &|| false);
        assert_eq!(result, Err(Refused::Failed));
        assert!(later.0.board().logged.contains_key("6-31-24.pmtiles"));
    }

    #[test]
    fn a_list_alone_refuses_or_clears_a_place() {
        let s = set(1);
        assert_eq!(s.get(&[BARE]), Ok(()));
        // Deeper than the archive. What is above it is read.
        let deep = (18, (32 << 12) - 1, 24 << 12);
        assert!(s.packs.unlisted(deep));
        assert_eq!(s.get(&[ODD]), Err(Refused::Regional));
        assert!(s.logged("cell 6/40/24"));
        let result = s.packs.prepare(&[(12, 40 << 6, 24 << 6)], true, &|| false);
        assert_eq!(result, Err(Refused::Regional));
        assert_eq!(s.asked(), "download_urls.json, index.bin");
        assert_eq!(s.get(&[deep]), Ok(()));
        assert!(s.asked().starts_with("archives.json, 6-31-24 head"));
        assert_eq!(s.stored((13, deep.1 >> 5, deep.2 >> 5)), Some(false));
        assert_eq!(s.stored(deep), None);
        // The reader says where the way up ends.
        let gap = home(700);
        let wanted = |key: Key| key.0 != 15;
        assert_eq!(s.packs.deeper(&[gap, up(gap)], &wanted, &|| false), Ok(()));
        assert_eq!(s.stored(gap), Some(false));
        assert_eq!(s.stored(up(gap)), None);
        s.quiet();
    }

    #[test]
    fn a_failure_brings_no_tile_and_no_record() {
        let keys = [home(0), home(900)];
        for name in ["urls", "archives.json", "head", "leaf", "head!", "leaf!"] {
            let s = set(1);
            s.fail(name);
            for again in [true, false, true] {
                assert_eq!(s.get(&keys), Err(Refused::Failed), "{name}");
                // Not again at once, but after the pause of the host.
                let asked = s.asked().contains(name.trim_end_matches('!'));
                assert_eq!(asked, again, "{name}");
                s.quiet();
                assert_eq!(s.files(), (0, vec![]), "{name}");
                s.clock.sleep(if again { 0. } else { 30. });
            }
            s.fail("");
            s.clock.sleep(30.);
            assert_eq!(s.get(&keys), Ok(()), "{name}");
            s.quiet();
        }
        // A read that fails does not undo what is known already.
        let s = set(1);
        s.fail(" tiles");
        assert_eq!(s.get(&keys), Err(Refused::Failed));
        s.quiet();
        assert_eq!(s.files(), (0, vec!["16".into()]));
        assert!(s.logged("6-31-24.pmtiles"));
        // A folder that cannot be written.
        let s = set(1);
        std::fs::write(s.temp.0.join("dem/mapterhorn/0.0.13/16"), b"").unwrap();
        assert_eq!(s.get(&keys), Err(Refused::Failed));
        s.quiet();
        assert_eq!(s.files().0, 0);
        // A tile that came and is not there now is an error, not absent.
        let s = set(1);
        assert_eq!(s.get(&keys), Ok(()));
        let tile = "dem/mapterhorn/0.0.13/16/31744/24576.webp";
        std::fs::remove_file(s.temp.0.join(tile)).unwrap();
        assert_eq!(s.get(&keys), Err(Refused::Failed));
        s.clock.sleep(HOLD);
        assert_eq!(s.get(&keys), Ok(()));
    }

    #[test]
    fn players_share_tiles_and_lookups() {
        let s = &set(1);
        s.hang("head");
        let keys = there(HOME);
        scope(|scope| {
            for i in 0..8 {
                let keys = &keys[i..i + 8];
                scope.spawn(move || assert_eq!(s.get(keys), Ok(())));
            }
            until(|| s.lane().flights.len() == 15 && s.web.at_once.load(SeqCst) == 1);
            // The later tiles wait in the queue and not in threads.
            until(|| s.lane().threads == 1);
            s.hang("");
        });
        let asked = s.asked();
        assert!(asked.starts_with(FIRST), "{asked}");
        assert_eq!(asked.matches("leaf").count(), 1);
        s.quiet();
        let lane = s.lane();
        let mut flights = lane.flights.values();
        assert!(flights.all(|f| f.waits == 0 && f.end.is_some()));
        assert!(lane.find.is_empty() && lane.runs.is_empty() && lane.busy.is_empty());
        drop(lane);
        assert_eq!(s.files().0, 15);
    }

    #[test]
    fn neither_host_holds_up_the_other() {
        let s = &set(1);
        assert_eq!(s.get(&[home(0)]), Ok(()));
        scope(|scope| {
            s.hang("bngp");
            let pack = scope.spawn(|| s.packs.prepare(&[PACK], true, &|| false));
            until(|| s.web.at_once.load(SeqCst) == 1);
            assert_eq!(s.get(&[home(1)]), Ok(()));
            s.hang("");
            assert_eq!(pack.join().unwrap(), Ok(()));
        });
        let s = &set(1);
        scope(|scope| {
            s.hang(" tiles");
            let deep = scope.spawn(|| s.get(&[home(0)]));
            until(|| s.web.at_once.load(SeqCst) == 1);
            assert_eq!(s.packs.prepare(&[PACK], true, &|| false), Ok(()));
            assert!(!deep.is_finished());
            s.hang("");
            assert_eq!(deep.join().unwrap(), Ok(()));
        });
    }

    #[test]
    fn tiles_that_nobody_waits_for_leave_the_queue() {
        let s = &set(8);
        s.hang("head");
        let ends = &[(); 8].map(|()| AtomicBool::new(false));
        let wait = |cell: i64, end: usize| {
            let cancel = || ends[end].load(SeqCst);
            let key = tile((HOME.0 + cell, HOME.1), 0);
            s.packs.deeper(&[key], &|_| true, &cancel)
        };
        let queue = || s.lane().find.len();
        scope(|scope| {
            // Six on their way, and two players wait for the seventh.
            for i in 0..THREADS {
                scope.spawn(move || wait(i as i64, 0));
            }
            until(|| s.web.at_once.load(SeqCst) == THREADS);
            let (a, b) = (scope.spawn(|| wait(6, 1)), scope.spawn(|| wait(6, 2)));
            until(|| s.lane().flights.values().any(|f| f.waits == 2));
            let start = Instant::now();
            ends[1].store(true, SeqCst);
            assert_eq!(a.join().unwrap(), Err(Refused::Cancelled));
            assert_eq!(queue(), 1, "the other one still waits");
            ends[2].store(true, SeqCst);
            assert_eq!(b.join().unwrap(), Err(Refused::Cancelled));
            assert!(start.elapsed() < Duration::from_millis(500));
            assert_eq!((queue(), s.lane().flights.len()), (0, THREADS));
            ends[0].store(true, SeqCst);
        });
        // A lookup on its way ends, but nobody wants its tiles any more.
        s.hang("");
        s.quiet();
        assert!(!s.asked().contains("tiles") && s.lane().flights.is_empty());
        // A read with a tile that somebody waits for stays.
        let region = s.packs.0.region(home(0)).unwrap();
        let run = |i: i64| {
            let tiles = [(home(i), (0, 30)), (home(i + 1), (30, 30))].to_vec();
            let bytes = 0..60;
            (region.clone(), Run { bytes, tiles })
        };
        let (mut lane, a, b) = (Lane::default(), [0, 1, 3].map(home), [1, 2].map(home));
        lane.enter(&a, 5.);
        lane.enter(&b, 5.);
        lane.find.clear();
        lane.runs = [run(0), run(2)].into();
        lane.leave(&a);
        assert_eq!(lane.runs.len(), 2);
        lane.leave(&b);
        assert!(lane.runs.is_empty() && lane.flights.is_empty());
    }

    #[test]
    fn a_stop_wakes_all_and_starts_nothing_more() {
        let s = &set(8);
        s.hang("head");
        scope(|scope| {
            let wait = |x| scope.spawn(move || s.get(&[tile((HOME.0 + x, HOME.1), 0)]));
            let waits: Vec<_> = (0..8).map(wait).collect();
            until(|| s.web.at_once.load(SeqCst) == THREADS && s.lane().find.len() == 2);
            let start = Instant::now();
            s.packs.stop();
            for wait in waits {
                assert_eq!(wait.join().unwrap(), Err(Refused::Cancelled));
            }
            assert!(start.elapsed() < Duration::from_millis(200));
        });
        s.asked();
        s.hang("");
        s.quiet();
        assert_eq!(s.get(&[home(0)]), Err(Refused::Cancelled));
        assert_eq!((s.asked(), s.files().0), (String::new(), 0));
    }

    #[test]
    fn a_wait_ends_after_its_time_limit() {
        let s = &set(1);
        s.hang("leaf");
        scope(|scope| {
            let wait = scope.spawn(|| s.get(&[home(0)]));
            until(|| s.web.at_once.load(SeqCst) == 1 && s.asked().contains("leaf"));
            s.clock.sleep(PATIENCE - 1.);
            sleep(3 * LOOK);
            assert!(!wait.is_finished());
            s.clock.sleep(1.);
            assert_eq!(wait.join().unwrap(), Err(Refused::Failed));
        });
        s.hang("");
        s.quiet();
    }

    #[test]
    fn the_bindings_are_renewed_once_a_day_and_old_ones_stay_in_use() {
        let s = set(1);
        let mut i = 0;
        let mut get = || {
            i += 1;
            s.get(&[there(HOME)[i]])
        };
        assert_eq!(get(), Ok(()));
        s.quiet();
        s.asked();
        s.clock.sleep(AGE - 1.);
        assert_eq!(get(), Ok(()));
        assert_eq!(s.asked(), "6-31-24 tiles");
        s.clock.sleep(1.);
        // None comes: one request in ten minutes, and the old ones count.
        for (name, body) in [("archives.json", ""), ("", "{}"), ("", "<html>")] {
            s.fail(name);
            *s.web.bindings.lock().unwrap() = body.into();
            assert_eq!((get(), get()), (Ok(()), Ok(())), "{name} {body}");
            assert_eq!(s.asked(), "archives.json, 6-31-24 tiles, 6-31-24 tiles");
            assert!(s.logged("archives.json"));
            s.clock.sleep(RETRY - 1.);
            assert_eq!(get(), Ok(()));
            assert_eq!(s.asked(), "6-31-24 tiles");
            s.clock.sleep(1.);
        }
        // Another ETag for the same file: the archive is opened again.
        let new = "\"b\"";
        *s.web.tag.lock().unwrap() = new;
        *s.web.bindings.lock().unwrap() = bindings(&s.web.files, new);
        assert_eq!(get(), Ok(()));
        let again = "archives.json, 6-31-24 head, 6-31-24 leaf, 6-31-24 tiles";
        assert_eq!(s.asked(), again);
        // The project withdraws them: no archive is asked, and the log names it.
        s.clock.sleep(AGE);
        *s.web.bindings.lock().unwrap() = r#"{"format":1,"archives":{}}"#.into();
        assert_eq!((get(), get()), (Err(Refused::Failed), Err(Refused::Failed)));
        assert_eq!(s.asked(), "archives.json");
        assert!(s.logged("6-31-24.pmtiles"));
        s.quiet();
    }

    #[test]
    fn bindings_are_read_again_once_every_copy_has_changed() {
        let s = set(1);
        let keys = there(HOME);
        assert_eq!(s.get(&keys[..1]), Ok(()));
        s.quiet();
        s.asked();
        // The archive is another file now, and the tile host does not know yet.
        let new = "\"b\"";
        *s.web.tag.lock().unwrap() = new;
        assert_eq!(s.get(&keys[1..2]), Err(Refused::Failed));
        assert_eq!(s.asked(), "6-31-24 tiles");
        s.quiet();
        for _ in 0..2 {
            // One request in ten minutes, and none to the archive.
            s.clock.sleep(HOLD);
            assert_eq!(s.get(&keys[1..2]), Err(Refused::Failed));
            assert_eq!(s.asked(), "archives.json");
            s.clock.sleep(HOLD);
            assert_eq!(s.get(&keys[1..2]), Err(Refused::Failed));
            assert_eq!(s.asked(), "");
            s.clock.sleep(RETRY - 2. * HOLD);
        }
        // Now it does. The day of the old bindings is not over.
        s.clock.sleep(HOLD);
        *s.web.bindings.lock().unwrap() = bindings(&s.web.files, new);
        assert_eq!(s.get(&keys[1..2]), Ok(()));
        let again = "archives.json, 6-31-24 head, 6-31-24 leaf, 6-31-24 tiles";
        assert_eq!(s.asked(), again);
        s.quiet();
        // After a restart, too, with the old ones on disk.
        *s.web.tag.lock().unwrap() = "\"c\"";
        let later = open(
            &s.temp,
            "http://host/",
            Some(s.web.clone()),
            s.clock.clone(),
        );
        let get = || later.deeper(&keys[2..3], &|_| true, &|| false);
        assert_eq!(get(), Err(Refused::Failed));
        *s.web.bindings.lock().unwrap() = bindings(&s.web.files, "\"c\"");
        s.clock.sleep(HOLD);
        assert_eq!(get(), Ok(()));
        until(|| later.0.lane().threads == 0 && later.0.board().threads == 0);
    }

    #[test]
    fn a_copy_that_changes_right_after_the_bindings_came_does_not_wait_long() {
        let s = set(1);
        let keys = there(HOME);
        assert_eq!(s.get(&keys[..1]), Ok(()));
        s.quiet();
        s.asked();
        let new = "\"b\"";
        *s.web.tag.lock().unwrap() = new;
        for i in [1, 2] {
            // The bindings are seconds old and would be used again: no request.
            assert_eq!(s.get(&keys[i..=i]), Err(Refused::Failed));
            assert!(!s.asked().contains("archives.json"));
            s.quiet();
        }
        // That was no try, so the next one does not have to wait.
        s.clock.sleep(HOLD);
        *s.web.bindings.lock().unwrap() = bindings(&s.web.files, new);
        assert_eq!(s.get(&keys[1..2]), Ok(()));
        assert!(s.asked().starts_with("archives.json"));
        s.quiet();
    }

    #[test]
    fn a_host_that_hangs_does_not_hold_back_old_bindings() {
        let s = &set(1);
        let keys = there(HOME);
        assert_eq!(s.get(&keys[..1]), Ok(()));
        s.clock.sleep(AGE);
        s.hang("archives.json");
        s.asked();
        scope(|scope| {
            let waits = [1, 2].map(|i| scope.spawn(move || s.get(&[there(HOME)[i]])));
            until(|| s.web.at_once.load(SeqCst) == 1);
            sleep(3 * LOOK);
            assert!(!waits.iter().any(|wait| wait.is_finished()));
            s.clock.sleep(5.);
            for wait in waits {
                assert_eq!(wait.join().unwrap(), Ok(()));
            }
        });
        assert_eq!(s.get(&keys[3..4]), Ok(()));
        // Still on its way after ten minutes: nobody waits, and it is no new try.
        s.clock.sleep(RETRY);
        assert_eq!(s.get(&keys[4..5]), Ok(()));
        assert_eq!(s.asked().matches("archives.json").count(), 1);
        s.fail("archives.json");
        s.hang("");
        s.quiet();
        s.fail("");
        s.clock.sleep(HOLD);
        assert_eq!(s.get(&keys[5..6]), Ok(()));
        assert!(s.asked().starts_with("archives.json"));
        s.quiet();
    }

    #[test]
    fn only_some_archives_keep_their_directories() {
        let count = OPEN as i64 + 1;
        let s = set(count);
        let get = |cell: i64, i: usize| {
            let keys = there((HOME.0 + cell, HOME.1));
            assert_eq!(s.get(&keys[i..=i]), Ok(()));
        };
        (0..count).for_each(|cell| get(cell, 0));
        s.asked();
        // The first one lost them, but not its start.
        get(0, 1);
        assert_eq!(s.asked(), "6-31-24 leaf, 6-31-24 tiles");
        get(count - 1, 1);
        assert_eq!(s.asked(), "6-39-24 tiles");
        assert_eq!(s.lane().open.len(), OPEN);
        s.quiet();
    }

    #[test]
    fn only_a_tile_host_on_this_computer_is_the_archive_hosts_too() {
        /// Notes the addresses and has no answer.
        struct Notes(Mutex<Vec<String>>);
        impl Transport for Notes {
            fn get(&self, _: &str, _: usize) -> Result<Answer, Lost> {
                panic!("the list and the bindings are on disk")
            }
            fn range(&self, url: &str, _: Range<u64>, _: &str) -> Result<Part, Lost> {
                self.0.lock().unwrap().push(url.to_owned());
                Err(Lost::TooLarge)
            }
        }
        const REAL: &str = "https://data.source.coop/mapterhorn/mapterhorn/6-31-24.pmtiles \
            https://download.mapterhorn.com/6-31-24.pmtiles";
        const OWN: &str = "HTTP://[::1]:80/a/mapterhorn/mapterhorn/6-31-24.pmtiles \
            HTTP://[::1]:80/a/6-31-24.pmtiles";
        for (base, hosts) in [("https://host/a/", REAL), ("HTTP://[::1]:80/a/", OWN)] {
            let s = set(1);
            assert_eq!(s.get(&[BARE]), Ok(()));
            let dir = s.temp.0.join("dem/mtarchive/v2");
            std::fs::create_dir_all(&dir).unwrap();
            // Without this archive in it, so both hosts are asked.
            let other = s.web.bindings.lock().unwrap().replace("6-31-24", "6-1-1");
            std::fs::write(dir.join("bindings.json"), other).unwrap();
            let notes = Arc::new(Notes(Mutex::default()));
            let packs = open(&s.temp, base, Some(notes.clone()), s.clock.clone());
            let result = packs.deeper(&[home(0)], &|_| true, &|| false);
            assert_eq!(result, Err(Refused::Failed));
            assert_eq!(notes.0.lock().unwrap().join(" "), hosts);
        }
    }
}
