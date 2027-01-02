//! Mapterhorn's tiles of one release, stored in the cache as the Python server
//! stores them (server/dem.py): zoom 0-12 in packs from the project's tile host,
//! the deeper ones from Mapterhorn's regional archives.
pub mod ask;
pub(crate) mod client;
mod lane;
mod list;
mod pack;
mod region;
pub(crate) mod store;

use super::mirror::{Key, Refused, Supply};
use client::{Client, Clock, Rules, System};
use lane::{Bound, Cell, Lane};
use list::List;
use pack::{Index, Pack, MAX_ZOOM};
use region::{Bindings, Entry, Hosts};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, VecDeque},
    fmt,
    io::{self, Write},
    ops::Range,
    panic::{catch_unwind, AssertUnwindSafe},
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, AtomicU16, Ordering},
        Arc, Condvar, Mutex, MutexGuard, OnceLock,
    },
    thread,
    time::{Duration, Instant},
};
use store::Store;

/// Downloads at once. Each body is held in memory until it is on disk.
const THREADS: usize = 4;
/// Of these, for packs that only ground questions far away read, and for the
/// tiles of AWS. When they hang, the blocks and the survey of a new place still
/// find a thread. Three packs that hang would also open the breaker, which
/// refuses all packs.
const FAR: usize = 2;
/// The longest wait of one `prepare`, in seconds.
const PATIENCE: f64 = 90.;
/// So long the end of a download is remembered, so that the tiles of a block
/// do not each start it anew.
const HOLD: f64 = 10.;
/// A failing address is logged once in this time.
const QUIET: f64 = 60.;
/// How often a waiting worker looks at its own cancel.
const LOOK: Duration = Duration::from_millis(50);

/// Where Mapterhorn has no tile the Python server reads AWS's (dem.AWS).
const SEA: (&str, &str) = (
    "https://s3.amazonaws.com",
    "/elevation-tiles-prod/terrarium",
);
/// At most, for one of them. They have 256 x 256 pixels.
const SEA_LIMIT: usize = 1 << 20;

/// What the host said, whatever the status.
pub struct Answer {
    pub status: u16,
    pub retry_after: Option<String>,
    /// Empty if the host named none.
    pub content_type: String,
    pub body: Vec<u8>,
}

pub enum Lost {
    /// No whole answer. The text goes to the log: no address, no path.
    Io(String),
    /// The body goes on after the limit.
    TooLarge,
}

/// The answer to a range request, and what says which file it is from.
pub struct Part {
    pub answer: Answer,
    pub etag: Option<String>,
    pub content_range: Option<String>,
}

/// One attempt: no retry, no redirect and no compressed body, or one that is
/// already unpacked. The rules of the host are kept outside.
pub trait Transport: Send + Sync {
    fn get(&self, url: &str, limit: usize) -> Result<Answer, Lost>;
    /// These bytes, at least one, of the file with exactly this ETag. A host
    /// that ignores the range sends the whole file, up to 615 GB: never read a
    /// body with another status than 206, nor more bytes than asked for. With an
    /// empty `if_match` any version of the file will do.
    fn range(&self, _url: &str, _bytes: Range<u64>, _if_match: &str) -> Result<Part, Lost> {
        Err(Lost::Io("this transport reads no ranges".into()))
    }
}

pub struct Config {
    /// The cache folder of the server, with `dem` in it.
    pub cache: PathBuf,
    /// The address of the tile host, `dem/mapterhorn/{release}` left out. With
    /// plain http it is a host on this computer, and then the two hosts of the
    /// regional archives and that of AWS's tiles are there, too.
    pub base: String,
    pub release: String,
}

/// One download from the tile host, or a tile of AWS.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Want {
    List,
    Index,
    Bindings,
    Pack(Pack),
    Sea(Key),
}

impl fmt::Display for Want {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::List => f.write_str("download_urls.json"),
            Self::Index => f.write_str("index.bin"),
            Self::Bindings => f.write_str("archives.json"),
            Self::Pack(pack) => f.write_str(&pack.path()),
            // Without the tile: it would name the player's place.
            Self::Sea(key) => write!(f, "a sea tile of zoom {}", key.0),
        }
    }
}

impl Want {
    /// Zoom 10 is the survey, and blocks read zoom 12.
    fn far(self) -> bool {
        match self {
            Self::Pack(pack) => !matches!(pack.zoom, 10 | 12),
            Self::Sea(_) => true,
            _ => false,
        }
    }

    fn limit(self) -> usize {
        match self {
            Self::List => 4 << 20,
            Self::Index => 8 << 20,
            Self::Bindings => Bindings::LIMIT,
            Self::Pack(_) => pack::LIMIT,
            Self::Sea(_) => SEA_LIMIT,
        }
    }
}

#[derive(Default)]
struct Board {
    /// None while it waits for a thread or is on its way. Then whether it
    /// was good, and when it ended.
    flights: BTreeMap<Want, Option<(bool, f64)>>,
    queue: VecDeque<Want>,
    /// What the waits on their way want, once for each.
    waits: Vec<Want>,
    threads: usize,
    /// Threads with a far pack.
    far: usize,
    logged: BTreeMap<String, f64>,
}

impl Board {
    /// A far pack that has to wait stays in the queue. The threads that hold
    /// the others up look here again. What somebody waits for goes first: after
    /// a teleport the packs of the old place must not hold up the new one.
    fn next(&mut self) -> Option<Want> {
        let ready = |want: &Want| !want.far() || self.far < FAR;
        let wanted = |want: &Want| ready(want) && self.waits.contains(want);
        let first = self.queue.iter().position(wanted);
        let first = first.or_else(|| self.queue.iter().position(ready))?;
        let want = self.queue.remove(first)?;
        self.far += usize::from(want.far());
        Some(want)
    }

    /// A wait ends. A far pack whose download has not begun goes with the last
    /// one, or a player who goes on would wait for those of all old places.
    fn leave(&mut self, want: Want) {
        if let Some(at) = self.waits.iter().position(|&other| other == want) {
            self.waits.swap_remove(at);
        }
        if want.far() && !self.waits.contains(&want) {
            if let Some(at) = self.queue.iter().position(|&other| other == want) {
                self.queue.remove(at);
                self.flights.remove(&want);
            }
        }
    }
}

/// The packs of one release, for all sessions of the process. Without a
/// transport it only knows what is on disk.
pub struct Packs(Arc<Inner>);

struct Inner {
    folder: String,
    release: String,
    cache: PathBuf,
    store: Store,
    client: Option<Client>,
    /// The folder of AWS's tiles and the way to them.
    sea: Option<(String, Client, Arc<dyn Transport>)>,
    clock: Arc<dyn Clock>,
    /// The archives are a second reading of the same file.
    list: OnceLock<(List, HashMap<Cell, Entry>)>,
    index: OnceLock<Index>,
    /// Never held during a request or a write.
    board: Mutex<Board>,
    changed: Condvar,
    bound: Mutex<Bound>,
    hosts: Option<Arc<Hosts>>,
    lane: Mutex<Lane>,
    arrived: Condvar,
    stop: AtomicBool,
}

impl Packs {
    /// Loads the list and the index that are on disk. No request. Fails if
    /// the downloads would have no place to go.
    pub fn new(config: Config, transport: Option<Arc<dyn Transport>>) -> io::Result<Arc<Self>> {
        Self::timed(config, transport, Arc::new(System(Instant::now())))
    }

    fn timed(
        config: Config,
        transport: Option<Arc<dyn Transport>>,
        clock: Arc<dyn Clock>,
    ) -> io::Result<Arc<Self>> {
        let (cache, release) = (config.cache, config.release);
        let store = Store::new(&cache, &release);
        if transport.is_some() {
            store.create()?;
        }
        // A damaged file is like none: it is downloaded again.
        let list = store.read_list(Want::List.limit()).ok();
        let list = list.and_then(|data| listed(&data, &release).ok());
        let index = store.read_index(Want::Index.limit()).ok();
        let index = index.and_then(|data| Index::parse(data).ok());
        let bound = Bindings::read(&cache).map(|(bindings, time)| {
            let age = clock.wall() - time;
            (Arc::new(bindings), clock.now() - age)
        });
        let base = config.base.trim_end_matches('/');
        let scheme = base.split_once("://").map(|(scheme, _)| scheme);
        let local = scheme.filter(|s| s.eq_ignore_ascii_case("http"));
        let local = local.map(|_| base);
        let hosts = |t: &Arc<_>| Hosts::timed(Arc::clone(t), local, Arc::clone(&clock));
        let sea = |t: &Arc<dyn Transport>| {
            // server/netfetch.py, but asked again sooner: a player waits.
            let rules = Rules {
                burst: 100.,
                open: 30.,
                ..Rules::TILES
            };
            let client = Client::with_rules(Arc::clone(t), Arc::clone(&clock), rules);
            let folder = format!("{}{}", local.unwrap_or(SEA.0), SEA.1);
            (folder, client, Arc::clone(t))
        };
        Ok(Arc::new(Self(Arc::new(Inner {
            folder: format!("{base}/dem/mapterhorn"),
            release,
            cache,
            store,
            hosts: transport.as_ref().map(hosts),
            sea: transport.as_ref().map(sea),
            client: transport.map(|t| Client::new(t, Arc::clone(&clock))),
            clock,
            list: list.map_or_else(OnceLock::new, OnceLock::from),
            index: index.map_or_else(OnceLock::new, OnceLock::from),
            board: Mutex::default(),
            changed: Condvar::new(),
            bound: Mutex::new(Bound {
                now: bound,
                tried: f64::NEG_INFINITY,
            }),
            lane: Mutex::default(),
            arrived: Condvar::new(),
            stop: AtomicBool::new(false),
        }))))
    }

    /// Wake everyone who waits and start no request any more. Call it before
    /// joining the workers. A download on its way is not waited for.
    pub fn stop(&self) {
        self.0.stop.store(true, Ordering::Relaxed);
        if let Some(hosts) = &self.0.hosts {
            hosts.stop();
        }
        let _board = self.0.board();
        self.0.changed.notify_all();
        let _lane = self.0.lane();
        self.0.arrived.notify_all();
    }

    /// The release that is read here, as Mapterhorn names it.
    pub fn release(&self) -> &str {
        &self.0.release
    }

    /// Start what is not on its way, and wait for all of it. A cancelled wait
    /// leaves the downloads alone that have begun: they still arrive in the
    /// cache.
    fn bring(&self, wants: &[Want], end: f64, cancel: &dyn Fn() -> bool) -> Result<(), Refused> {
        self.0.board().waits.extend(wants);
        let result = self.wait(wants, end, cancel);
        let mut board = self.0.board();
        wants.iter().for_each(|&want| board.leave(want));
        result
    }

    fn wait(&self, wants: &[Want], end: f64, cancel: &dyn Fn() -> bool) -> Result<(), Refused> {
        let inner = &self.0;
        let mut new = wants;
        loop {
            if inner.stopped() || cancel() {
                return Err(Refused::Cancelled);
            }
            for &want in std::mem::take(&mut new) {
                Inner::start(inner, want);
            }
            let board = inner.board();
            let mut open = false;
            for want in wants {
                match board.flights.get(want) {
                    Some(None) => open = true,
                    Some(Some((false, _))) => return Err(Refused::Failed),
                    // Or forgotten since then: the disk has the answer.
                    Some(Some((true, _))) | None => {}
                }
            }
            if !open {
                return Ok(());
            } else if inner.clock.now() >= end {
                return Err(Refused::Failed);
            }
            drop(inner.changed.wait_timeout(board, LOOK));
        }
    }
}

impl Supply for Packs {
    fn unlisted(&self, key: Key) -> bool {
        let list = self.0.list.get();
        list.is_some_and(|(list, _)| list.unlisted(key))
    }

    fn prepare(&self, keys: &[Key], list: bool, cancel: &dyn Fn() -> bool) -> Result<(), Refused> {
        let inner = &*self.0;
        // The index says "absent" to these, which would record a false miss.
        let known = |&(zoom, x, y): &Key| {
            zoom <= MAX_ZOOM && [x, y].iter().all(|v| (0..1 << zoom).contains(v))
        };
        if !keys.iter().all(known) {
            return Err(Refused::Failed);
        }
        let end = inner.clock.now() + PATIENCE;
        let settled = |key: &Key| inner.store.settled(*key);
        let missing: Vec<Key> = keys.iter().copied().filter(|k| !settled(k)).collect();
        // First what decides about the packs. A download never waits for
        // another one, or all threads could wait for each other.
        let mut wants = Vec::new();
        if list && inner.list.get().is_none() {
            wants.push(Want::List);
        }
        if !missing.is_empty() && inner.index.get().is_none() {
            wants.push(Want::Index);
        }
        self.bring(&wants, end, cancel)?;
        let wanted = keys.first().filter(|key| list && key.0 >= 10);
        if let (Some(&key), Some((list, _))) = (wanted, inner.list.get()) {
            if list.regional(key) && inner.entry(key).is_none() {
                inner.regional(key);
                // Zoom 10 and 11 are read all the same. They fail only at a coast.
                if key.0 == MAX_ZOOM {
                    return Err(Refused::Regional);
                }
            }
        }
        if missing.is_empty() {
            return Ok(());
        }
        let index = inner.index.get().ok_or(Refused::Failed)?;
        let packs: BTreeSet<Pack> = missing.iter().map(|&key| Pack::of(key)).collect();
        let (there, absent): (Vec<_>, Vec<_>) = packs.into_iter().partition(|&p| index.has(p));
        for pack in absent {
            if let Err(e) = inner.store.put_misses(pack.tiles(), inner.clock.wall()) {
                inner.log(pack.path(), &unwritten(e));
                return Err(Refused::Failed);
            }
        }
        let wants: Vec<Want> = there.into_iter().map(Want::Pack).collect();
        self.bring(&wants, end, cancel)?;
        // A pack can hold a tile that the reader refuses.
        let all = missing.iter().all(settled);
        all.then_some(()).ok_or(Refused::Failed)
    }

    fn deeper(
        &self,
        keys: &[Key],
        wanted: &dyn Fn(Key) -> bool,
        cancel: &dyn Fn() -> bool,
    ) -> Result<(), Refused> {
        self.walk(keys, wanted, cancel)
    }

    fn blocked(&self, (zoom, x, y): Key) {
        let cause = "older than 30 days or damaged, and this server cannot make it again";
        self.0.log(format!("{zoom}/{x}/{y}.f32z"), cause);
    }
}

fn unwritten(e: io::Error) -> String {
    format!("not written to the cache: {e}")
}

fn listed(data: &[u8], release: &str) -> Result<(List, HashMap<Cell, Entry>), &'static str> {
    Ok((List::parse(data, release)?, region::entries(data)))
}

impl Inner {
    fn board(&self) -> MutexGuard<'_, Board> {
        self.board.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn stopped(&self) -> bool {
        self.stop.load(Ordering::Relaxed)
    }

    fn start(inner: &Arc<Self>, want: Want) {
        Self::began(inner, want);
    }

    /// Whether this began a download. One on its way or just ended is used.
    fn began(inner: &Arc<Self>, want: Want) -> bool {
        let now = inner.clock.now();
        let mut board = inner.board();
        let fresh = |end: &Option<(bool, f64)>| end.is_none_or(|(_, at)| now - at < HOLD);
        board.flights.retain(|_, end| fresh(end));
        if inner.stopped() || board.flights.contains_key(&want) {
            return false;
        }
        board.flights.insert(want, None);
        board.queue.push_back(want);
        if board.threads == THREADS {
            return true;
        }
        let own = Arc::clone(inner);
        let thread = thread::Builder::new().name("elevation".into());
        // Detached. The process does not wait for a slow host at its end.
        if thread.spawn(move || own.work()).is_ok() {
            board.threads += 1;
        } else if board.threads == 0 {
            board.queue.clear();
            board.flights.insert(want, Some((false, now)));
            return false;
        }
        true
    }

    fn work(&self) {
        let mut board = self.board();
        while let Some(want) = board.next() {
            drop(board);
            // A flight that never ends would keep its waiters to the limit.
            let result = catch_unwind(AssertUnwindSafe(|| self.fetch(want)));
            let result = result.unwrap_or_else(|_| Err("a fault in this program".into()));
            if let Err(cause) = &result {
                self.log(want.to_string(), cause);
            }
            let end = (result.is_ok(), self.clock.now());
            board = self.board();
            board.far -= usize::from(want.far());
            board.flights.insert(want, Some(end));
            self.changed.notify_all();
        }
        board.threads -= 1;
    }

    /// Everything is checked before the first byte goes to the disk.
    fn fetch(&self, want: Want) -> Result<(), String> {
        if let Want::Sea(key) = want {
            return self.fetch_sea(key);
        }
        let client = self.client.as_ref().ok_or("offline")?;
        let url = match want {
            Want::Bindings => format!("{}/{want}", self.folder),
            _ => format!("{}/{}/{want}", self.folder, self.release),
        };
        let body = client.get(&url, want.limit(), &self.stop)?;
        match want {
            Want::List => {
                let list = listed(&body, &self.release)?;
                self.store.put_list(&body).map_err(unwritten)?;
                let _ = self.list.set(list);
            }
            Want::Index => {
                let index = Index::parse(body.clone())?;
                self.store.put_index(&body).map_err(unwritten)?;
                let _ = self.index.set(index);
            }
            Want::Bindings => {
                let bindings = Bindings::keep(&self.cache, &body)?;
                self.bound().now = Some((Arc::new(bindings), self.clock.now()));
            }
            Want::Pack(pack) => {
                let tiles = pack.read(&body)?;
                let now = self.clock.wall();
                let stored = self.store.put_tiles(&tiles, now, || self.stopped());
                stored.map_err(unwritten)?;
            }
            Want::Sea(_) => unreachable!("fetched above"),
        }
        Ok(())
    }

    /// One tile of AWS, or the record that there is none.
    fn fetch_sea(&self, key: Key) -> Result<(), String> {
        let (folder, client, web) = self.sea.as_ref().ok_or("offline")?;
        let url = format!("{folder}/{}/{}/{}.png", key.0, key.1, key.2);
        let status = AtomicU16::new(0);
        let part = client.send(SEA_LIMIT, &self.stop, || {
            status.store(0, Ordering::Relaxed);
            let answer = web.get(&url, SEA_LIMIT)?;
            status.store(answer.status, Ordering::Relaxed);
            Ok(Part {
                answer,
                etag: None,
                content_range: None,
            })
        });
        match part {
            Err(_) if matches!(status.load(Ordering::Relaxed), 404 | 410) => {
                self.store.put_no_sea(key, self.clock.wall())
            }
            Err(cause) => return Err(cause),
            Ok(part) if !store::is_png(&part.answer.body) => return Err("not a whole PNG".into()),
            Ok(part) => self.store.put_sea(key, &part.answer.body),
        }
        .map_err(unwritten)
    }

    /// The file list has an archive here that no rule accepts.
    fn regional(&self, key: Key) {
        let (x, y) = lane::cell(key);
        let cause = "regional lidar, which this server cannot read";
        self.log(format!("cell 6/{x}/{y}"), cause);
    }

    /// The name says which file it was, without the host or a folder.
    fn log(&self, name: String, cause: &str) {
        let now = self.clock.now();
        let mut board = self.board();
        board.logged.retain(|_, at| now - *at < QUIET);
        if self.stopped() || board.logged.contains_key(&name) {
            return;
        }
        let line = format!("earthd: elevation: {name}: {cause}");
        board.logged.insert(name, now);
        drop(board);
        // Not eprintln: it panics when the log cannot be written.
        let _ = writeln!(io::stderr(), "{line}");
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use client::tests::{answer, Manual};
    use pack::made;
    use std::sync::atomic::AtomicUsize;
    use store::tests::Temp;

    pub(super) const WEST: Key = (10, 579, 394);
    const EAST: Key = (10, 584, 394);
    /// Its cell of zoom 6 has lidar, the one north of it has none.
    const LIDAR: Key = (12, 1984, 1536);
    const NORTH: Key = (12, 1984, 1535);
    /// The index has their packs and no other.
    const PLACES: [Key; 5] = [WEST, EAST, LIDAR, NORTH, (10, 0, 511)];
    const LIST: &str = r#"{"version": "0.0.13", "items": [{"name": "6-31-24", "max_zoom": 17}]}"#;
    type Special = dyn Fn(&str) -> Option<Result<Answer, Lost>> + Send + Sync;

    /// The tile host. `special` can answer before the good files do.
    pub(super) struct Web {
        special: Box<Special>,
        asked: Mutex<Vec<String>>,
        at_once: AtomicUsize,
    }

    impl Transport for Web {
        fn get(&self, url: &str, _: usize) -> Result<Answer, Lost> {
            let folders = ["dem/mapterhorn/0.0.13/", "elevation-tiles-prod/"];
            let path = url.strip_prefix("http://host/").unwrap();
            let path = folders.iter().find_map(|top| path.strip_prefix(top));
            let path = path.unwrap();
            self.asked.lock().unwrap().push(path.to_owned());
            assert!(self.at_once.fetch_add(1, Ordering::SeqCst) < THREADS);
            let special = (self.special)(path);
            self.at_once.fetch_sub(1, Ordering::SeqCst);
            special.unwrap_or_else(|| with(body(path)))
        }
    }

    pub(super) fn with(body: Vec<u8>) -> Result<Answer, Lost> {
        answer("ok").map(|a| Answer { body, ..a })
    }

    fn body(path: &str) -> Vec<u8> {
        let packs = PLACES.map(Pack::of);
        match packs.iter().find(|pack| pack.path() == path) {
            // Every seventh tile is absent.
            Some(&pack) => made::pack(pack, |i| (i % 7 != 0).then_some(&[9; 40])),
            None if path == "index.bin" => made::index(12, &packs),
            None => LIST.into(),
        }
    }

    pub(super) struct Set {
        web: Arc<Web>,
        pub clock: Arc<Manual>,
        pub packs: Arc<Packs>,
        pub temp: Temp,
    }

    pub(super) fn open(temp: &Temp, web: Option<Arc<Web>>, clock: Arc<Manual>) -> Arc<Packs> {
        let config = Config {
            cache: temp.0.clone(),
            base: "http://host/".into(),
            release: "0.0.13".into(),
        };
        Packs::timed(config, web.map(|w| w as _), clock).unwrap()
    }

    pub(super) fn set(
        special: impl Fn(&str) -> Option<Result<Answer, Lost>> + Send + Sync + 'static,
    ) -> Set {
        let web = Arc::new(Web {
            special: Box::new(special),
            asked: Mutex::default(),
            at_once: AtomicUsize::new(0),
        });
        let (temp, clock) = (Temp::new("packs"), Arc::new(Manual(5f64.into())));
        let packs = open(&temp, Some(web.clone()), clock.clone());
        Set {
            web,
            clock,
            packs,
            temp,
        }
    }

    impl Set {
        /// The addresses since the last time, in order.
        pub(super) fn asked(&self) -> String {
            let mut asked = std::mem::take(&mut *self.web.asked.lock().unwrap());
            asked.sort();
            asked.join(" ")
        }
        fn get(&self, keys: &[Key], list: bool) -> Result<(), Refused> {
            let start = Instant::now(); // a wait without an end fails its test
            let late = || start.elapsed() > Duration::from_secs(10);
            self.packs.prepare(keys, list, &late)
        }
        /// All downloads have ended, so the folder can go away.
        fn quiet(&self) {
            until(|| self.packs.0.board().threads == 0);
        }
    }

    pub(super) fn until(mut what: impl FnMut() -> bool) {
        let start = Instant::now();
        while !what() {
            assert!(start.elapsed() < Duration::from_secs(20));
            thread::sleep(Duration::from_millis(1));
        }
    }

    /// Packs come when the door opens, the index and the list at once.
    pub(super) fn behind(door: &Arc<AtomicBool>) -> Set {
        let door = door.clone();
        set(move |path| {
            until(|| !path.ends_with("bngp") || door.load(Ordering::SeqCst));
            None
        })
    }

    #[test]
    fn a_pack_is_stored_once_and_serves_a_later_start_offline() {
        let s = set(|_| None);
        assert!(!s.packs.unlisted((13, 0, 0)));
        assert_eq!(s.get(&[WEST, EAST], true), Ok(()));
        assert_eq!(
            s.asked(),
            "10/72/49.bngp 10/73/49.bngp download_urls.json index.bin"
        );
        // 54 of 64 tiles in each pack, `_misses` in some of the 16 columns.
        let files = s.temp.files().join(" ");
        assert_eq!(files.matches(".webp").count(), 108);
        // The whole pack is settled, its first tile by a miss.
        let all: Vec<Key> = Pack::of(WEST).tiles().collect();
        assert_eq!(s.get(&all, true), Ok(()));
        // Not in the index: known without a request.
        assert_eq!(s.get(&[(10, 0, 0)], false), Ok(()));
        assert_eq!(s.asked(), "");
        let later = open(&s.temp, None, s.clock.clone());
        assert_eq!(later.prepare(&all, true, &|| false), Ok(()));
        assert!(later.unlisted((13, 0, 0)) && !later.unlisted((13, 3968, 3072)));
        let new = later.prepare(&[NORTH], true, &|| false);
        assert_eq!(new, Err(Refused::Failed));
        // Deeper or outside: the index would call them absent.
        for key in [(13, 0, 0), (10, 1024, 0), (10, 0, -1)] {
            assert_eq!(s.get(&[key], false), Err(Refused::Failed));
        }
        assert!(!s.temp.files().join(" ").contains("/13/"));
    }

    #[test]
    fn a_place_with_regional_lidar_is_refused_before_its_pack() {
        let s = set(|_| None);
        assert_eq!(s.get(&[LIDAR], true), Err(Refused::Regional));
        assert_eq!(s.asked(), "download_urls.json index.bin");
        // Only a neighbour is there, or the class of the tile is known, or
        // it is the survey, which is always read.
        assert_eq!(s.get(&[NORTH, LIDAR], true), Ok(()));
        assert_eq!(s.get(&[LIDAR], false), Ok(()));
        assert_eq!(s.get(&[(10, 496, 384)], true), Ok(()));
        assert_eq!(s.get(&[LIDAR], true), Err(Refused::Regional));
    }

    #[test]
    fn a_bad_answer_leaves_neither_tiles_nor_misses() {
        const PACK: &str = "10/72/49.bngp";
        let bad = |path: &str, kind: &str| match kind {
            "cut" => with(body(path)[..14].into()),
            "half" => with(body(path)[..1000].into()),
            "other" => with(body("10/73/49.bngp")),
            "release" => with(LIST.replace("0.0.13", "0.0.12").into()),
            "panic" => panic!("on purpose"),
            name => answer(name),
        };
        for (name, kind, requests) in [
            (PACK, "half", 1),
            (PACK, "other", 1),
            (PACK, "404", 1),
            (PACK, "302", 3),
            (PACK, "html", 1),
            (PACK, "big", 1),
            (PACK, "panic", 1),
            ("index.bin", "404", 1),
            ("index.bin", "cut", 1),
            ("download_urls.json", "release", 1),
            ("download_urls.json", "404", 1),
        ] {
            let s = set(move |path| (path == name).then(|| bad(path, kind)));
            assert_eq!(s.get(&[WEST], true), Err(Refused::Failed), "{name} {kind}");
            let count = || s.asked().matches(name).count();
            assert_eq!(count(), requests, "{name} {kind}");
            // Not again at once, but ten seconds later.
            assert_eq!(s.get(&[WEST], true), Err(Refused::Failed));
            assert_eq!(count(), 0, "{name} {kind}");
            s.clock.sleep(HOLD);
            assert_eq!(s.get(&[WEST], true), Err(Refused::Failed));
            assert!(count() > 0, "{name} {kind}");
            s.quiet();
            let files = s.temp.files().join(" ");
            for part in [".webp", "_misses", ".tmp", name] {
                assert!(!files.contains(part), "{name} {kind}: {files}");
            }
        }
    }

    #[test]
    fn a_damaged_index_or_list_is_fetched_again() {
        let s = set(|_| None);
        assert_eq!(s.get(&[WEST], true), Ok(()));
        s.asked();
        let dem = s.temp.0.join("dem");
        std::fs::write(dem.join("bngmt/0.0.13/index.bin"), b"BNGI").unwrap();
        std::fs::write(dem.join("mapterhorn/0.0.13/download_urls.json"), b"{").unwrap();
        let packs = open(&s.temp, Some(s.web.clone()), s.clock.clone());
        assert_eq!(packs.prepare(&[EAST], true, &|| false), Ok(()));
        assert_eq!(s.asked(), "10/73/49.bngp download_urls.json index.bin");
    }

    #[test]
    fn eight_workers_share_one_request() {
        let s = set(|_| {
            thread::sleep(Duration::from_millis(100));
            None
        });
        thread::scope(|scope| {
            for i in 0..8 {
                let s = &s;
                scope.spawn(move || assert_eq!(s.get(&[(10, 576 + i, 394)], false), Ok(())));
            }
        });
        assert_eq!(s.asked(), "10/72/49.bngp index.bin");
    }

    #[test]
    fn a_cancelled_wait_ends_at_once_and_the_pack_still_arrives() {
        let door = Arc::default();
        let s = behind(&door);
        let start = Instant::now();
        let cancel = || start.elapsed() > Duration::from_millis(100);
        let result = s.packs.prepare(&[WEST], false, &cancel);
        assert_eq!(result, Err(Refused::Cancelled));
        assert!(start.elapsed() < Duration::from_millis(300));
        door.store(true, Ordering::SeqCst);
        s.quiet();
        assert!(s.packs.0.store.settled(WEST));
        assert_eq!(s.asked(), "10/72/49.bngp index.bin");
        // A cancelled worker starts no request.
        assert!(s.packs.prepare(&[EAST], false, &|| true).is_err());
        assert_eq!(s.asked(), "");
    }

    #[test]
    fn a_stop_wakes_all_and_starts_nothing_more() {
        let door = Arc::default();
        let s = &behind(&door);
        thread::scope(|scope| {
            let waits = PLACES.map(|key| scope.spawn(move || s.get(&[key], false)));
            // The fifth pack has no thread yet.
            until(|| s.web.at_once.load(Ordering::SeqCst) == THREADS);
            until(|| s.packs.0.board().queue.len() == 1);
            let start = Instant::now();
            s.packs.stop();
            for wait in waits {
                assert_eq!(wait.join().unwrap(), Err(Refused::Cancelled));
            }
            assert!(start.elapsed() < Duration::from_millis(200));
        });
        door.store(true, Ordering::SeqCst);
        s.quiet();
        assert_eq!(s.get(&[WEST], false), Err(Refused::Cancelled));
        assert_eq!(s.asked().matches("bngp").count(), THREADS);
        assert!(!s.temp.files().join(" ").contains(".webp"));
    }

    #[test]
    fn a_wait_ends_after_its_time_limit() {
        let door = Arc::default();
        let s = behind(&door);
        thread::scope(|scope| {
            let wait = scope.spawn(|| s.get(&[WEST], false));
            until(|| s.web.at_once.load(Ordering::SeqCst) == 1);
            s.clock.sleep(PATIENCE - 1.);
            thread::sleep(3 * LOOK);
            assert!(!wait.is_finished());
            s.clock.sleep(1.);
            assert_eq!(wait.join().unwrap(), Err(Refused::Failed));
        });
        door.store(true, Ordering::SeqCst);
        s.quiet();
    }

    #[test]
    fn far_packs_that_hang_leave_downloads_to_the_others() {
        let door: Arc<AtomicBool> = Arc::default();
        let held = door.clone();
        // Zooms 9 and 11 hang. The index has no pack of them, so ask directly.
        let s = &set(move |path| {
            let far = path.starts_with("9/") || path.starts_with("11/");
            until(|| !far || held.load(Ordering::SeqCst));
            None
        });
        let far = [(9, 0, 0), (11, 0, 0), (11, 8, 0), (11, 16, 0)];
        let far = far.map(|key| Want::Pack(Pack::of(key)));
        far.iter().for_each(|&want| Inner::start(&s.packs.0, want));
        until(|| s.web.at_once.load(Ordering::SeqCst) == FAR);
        assert_eq!(s.get(&PLACES, false), Ok(()));
        assert_eq!(s.asked().matches("11/").count(), FAR - 1);
        assert_eq!(s.packs.0.board().queue.len(), 4 - FAR);
        // Nothing is lost: the rest comes after them.
        door.store(true, Ordering::SeqCst);
        s.quiet();
        assert_eq!(s.asked(), "11/1/0.bngp 11/2/0.bngp");
        let board = s.packs.0.board();
        let ended = |want| matches!(board.flights.get(want), Some(Some(_)));
        assert!(far.iter().all(ended) && board.far == 0 && board.queue.is_empty());
    }

    #[test]
    fn the_packs_of_a_place_that_was_left_come_after_the_others() {
        let door = Arc::default();
        let s = &behind(&door);
        assert_eq!(s.get(&[], true), Ok(()));
        let left = AtomicBool::new(false);
        let queue = || s.packs.0.board().queue.clone();
        let want = |key| Want::Pack(Pack::of(key));
        // `next` below takes EAST out of the queue. If its assertion fails,
        // nobody brings it, and the wait needs an end of its own.
        let start = Instant::now();
        let late = || start.elapsed() > Duration::from_secs(20);
        thread::scope(|scope| {
            // All threads hang, and the old place still wants one pack more.
            let old = (0..THREADS as i64)
                .map(|i| (10, 8 * i, 0))
                .collect::<Vec<_>>();
            old.iter()
                .for_each(|&key| Inner::start(&s.packs.0, want(key)));
            until(|| s.web.at_once.load(Ordering::SeqCst) == THREADS);
            let cancel = || left.load(Ordering::SeqCst) || late();
            let wait = scope.spawn(move || s.packs.bring(&[want(WEST)], f64::INFINITY, &cancel));
            until(|| queue() == [want(WEST)]);
            left.store(true, Ordering::SeqCst);
            assert_eq!(wait.join().unwrap(), Err(Refused::Cancelled));
            // The new place asks later and is served first.
            let new = scope.spawn(|| s.packs.bring(&[want(EAST)], f64::INFINITY, &late));
            until(|| queue() == [want(WEST), want(EAST)] && s.packs.0.board().waits.len() == 1);
            assert!(s.packs.0.board().next() == Some(want(EAST)));
            s.packs.0.board().queue.push_back(want(EAST));
            door.store(true, Ordering::SeqCst);
            assert_eq!(new.join().unwrap(), Ok(()));
        });
        s.quiet();
        assert!(s.packs.0.store.settled(WEST), "nothing is lost");
    }

    #[test]
    fn a_far_pack_is_dropped_when_nobody_waits_for_it_any_more() {
        let door = Arc::default();
        let s = &behind(&door);
        let want = |x| Want::Pack(Pack::of((11, x, 0)));
        let wait = |x, end: &AtomicBool| {
            let cancel = || end.load(Ordering::SeqCst);
            s.packs.bring(&[want(x)], f64::INFINITY, &cancel)
        };
        let queue = || s.packs.0.board().queue.clone();
        let (one, two, rest) = &<(AtomicBool, AtomicBool, AtomicBool)>::default();
        thread::scope(|scope| {
            // Two are on their way, and two questions wait for the third.
            scope.spawn(|| wait(0, rest));
            scope.spawn(|| wait(8, rest));
            until(|| s.web.at_once.load(Ordering::SeqCst) == FAR);
            let first = scope.spawn(|| wait(16, one));
            let second = scope.spawn(|| wait(16, two));
            until(|| s.packs.0.board().waits.len() == 4 && queue() == [want(16)]);
            one.store(true, Ordering::SeqCst);
            assert_eq!(first.join().unwrap(), Err(Refused::Cancelled));
            assert!(queue() == [want(16)], "the second one still waits");
            two.store(true, Ordering::SeqCst);
            assert_eq!(second.join().unwrap(), Err(Refused::Cancelled));
            assert!(queue().is_empty());
            // Those on their way still arrive.
            rest.store(true, Ordering::SeqCst);
        });
        door.store(true, Ordering::SeqCst);
        s.quiet();
        assert_eq!(s.asked(), "11/0/0.bngp 11/1/0.bngp");
        let board = s.packs.0.board();
        assert!(board.waits.is_empty() && !board.flights.contains_key(&want(16)));
        // The packs of blocks and surveys stay, as they always did.
        let mut board = Board::default();
        board.queue.push_back(Want::Pack(Pack::of(WEST)));
        board.leave(Want::Pack(Pack::of(WEST)));
        assert_eq!(board.queue.len(), 1);
    }
}
