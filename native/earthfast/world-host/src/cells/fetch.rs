//! Downloads the cells of an archive into the cache, as the Python server keeps
//! them (cip.Reader, bnwt.Reader), and the blocks of the ground cover. Nobody
//! waits here: an order gives a ticket, and the ticket says how far it is.
use super::{
    blocks::{self, Blocks},
    index::{Index, Tags},
    part::{copy, path, Cell, Copy, Fault, Format, Part, Way, BNWT, CIP, OTG},
    source::{Build, CELLS},
};
use crate::elevation::fetch::{
    client::{Clock, System},
    Transport,
};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    io::{stderr, Write},
    panic::{catch_unwind, AssertUnwindSafe},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Condvar, Mutex, MutexGuard,
    },
    thread,
    time::{Duration, Instant},
};

pub use super::blocks::URL as COVER_URL;

/// Each has the cells of one part, so of one place.
const THREADS: usize = 4;
/// Opened parts in memory, each with a few directories.
const PARTS: usize = 64;
/// Seconds without another try after a failed one.
const HOLD: f64 = 10.;
/// The most of them. They double each time for what will hardly come.
const LONGEST: f64 = 640.;
/// Seconds without the same line in the log.
const QUIET: f64 = 60.;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum State {
    Waiting,
    /// All of them are in the cache.
    Ready,
    /// At least one will not come. `lasting`: nor if it is asked for again soon.
    Failed {
        cause: String,
        lasting: bool,
    },
}

/// The two kinds of tickets.
const ASKED: usize = 0;
const AHEAD: usize = 1;

enum Flight {
    Queued,
    Running,
    /// Why, and until when it is not asked for again.
    Failed(Fault, f64),
}

#[derive(Default)]
struct Board {
    /// No entry: in the cache, or nobody asked.
    flights: HashMap<Cell, Flight>,
    /// The cells of one part each. None: they have no content.
    queue: Vec<(Option<usize>, Vec<Cell>)>,
    /// How many tickets there are for a cell: those that somebody waits for, and
    /// those ahead of their time.
    tickets: HashMap<Cell, [usize; 2]>,
    /// How often a cell has failed for a lasting reason.
    failures: HashMap<Cell, u32>,
    /// Cells that a thread has seen or put in the cache. An empty one is right.
    /// The Python worker may delete old files, so an order looks again.
    known: HashSet<Cell>,
    threads: usize,
    /// Those of them that have cells at hand, which are not in the queue any more.
    busy: usize,
    logged: BTreeMap<String, f64>,
}

impl Board {
    /// What somebody waits for goes first, and without its neighbours.
    fn next(&mut self) -> Option<(Option<usize>, Vec<Cell>)> {
        let tickets = &self.tickets;
        let asked = |cell: &Cell| tickets.get(cell).is_some_and(|t| t[ASKED] > 0);
        let first = self.queue.iter().position(|(_, all)| all.iter().any(asked));
        let (part, cells) = if let Some(i) = first {
            let (part, all) = &mut self.queue[i];
            let (now, later) = all.drain(..).partition(asked);
            (*part, (now, later, i))
        } else if self.queue.is_empty() {
            return None;
        } else {
            let (part, all) = &mut self.queue[0];
            (*part, (std::mem::take(all), Vec::new(), 0))
        };
        let (now, later, i): (Vec<Cell>, Vec<Cell>, usize) = cells;
        if later.is_empty() {
            self.queue.remove(i);
        } else {
            self.queue[i].1 = later;
        }
        for &cell in &now {
            self.flights.insert(cell, Flight::Running);
        }
        Some((part, now))
    }
}

/// The cells of one archive, for all sessions of the process.
#[derive(Clone)]
pub struct Cells(Arc<Inner>);

struct Inner {
    /// None: tiles, and `index` says where they are.
    blocks: Option<Blocks>,
    format: &'static Format,
    index: Index,
    /// Of the files of the archive.
    url: String,
    /// `mapdata/raw/cip/RELEASE/BUILD/cells` in the cache, for a build.
    folder: PathBuf,
    /// None: no request.
    way: Option<Way>,
    clock: Arc<dyn Clock>,
    /// The last one was used last.
    parts: Mutex<Vec<(usize, Arc<Part>)>>,
    /// Never held during a request or a write.
    board: Mutex<Board>,
    changed: Condvar,
    stop: Arc<AtomicBool>,
}

/// Cells that somebody wants. Without a ticket, a download that has not begun
/// does not begin.
pub struct Ticket {
    inner: Arc<Inner>,
    cells: Vec<Cell>,
    /// Those that were not there yet when somebody looked last.
    open: Vec<Cell>,
    kind: usize,
}

impl Cells {
    /// Whether the archive says anything about the cell.
    pub(super) fn covers(&self, cell: Cell) -> bool {
        self.0.covers(cell)
    }

    /// `tiles` is the address of the tile host and the way to it. None: only what
    /// is in the cache.
    pub fn new(cache: &Path, build: Build, tiles: Option<(&str, Arc<dyn Transport>)>) -> Self {
        Self::with_clock(cache, build, tiles, Arc::new(System(Instant::now())))
    }

    fn with_clock(
        cache: &Path,
        build: Build,
        tiles: Option<(&str, Arc<dyn Transport>)>,
        clock: Arc<dyn Clock>,
    ) -> Self {
        let place = format!("{}/{}", build.overture, build.name);
        let (url, way) = match tiles {
            Some((base, transport)) => {
                let url = format!("{}/cip1/{place}", base.trim_end_matches('/'));
                (url, Some(Way::new(transport, &clock, CELLS)))
            }
            None => (String::new(), None),
        };
        Self(Arc::new(Inner {
            url,
            folder: cache.join("mapdata/raw/cip").join(place).join("cells"),
            ..Inner::new(&CIP, build.index, way, clock)
        }))
    }

    /// The second archives, for the cells that a build leaves out. They share the
    /// limits of their host.
    pub fn second(
        cache: &Path,
        release: &str,
        archives: Vec<(&'static str, Index)>,
        (base, transport): (&str, Arc<dyn Transport>),
    ) -> Vec<(&'static str, Self)> {
        let clock: Arc<dyn Clock> = Arc::new(System(Instant::now()));
        let way = Way::new(transport, &clock, CELLS);
        let one = |(name, index): (&'static str, Index)| {
            let inner = Inner {
                url: format!("{}/bnwt2/{release}", base.trim_end_matches('/')),
                folder: cache.join("mapdata/raw/bnwt").join(release).join(name),
                ..Inner::new(&BNWT, index, Some(way.clone()), Arc::clone(&clock))
            };
            (name, Self(Arc::new(inner)))
        };
        archives.into_iter().map(one).collect()
    }

    /// The road tags, where osmtagshards.py looks for them. Their cells are those
    /// of the zoom 12. `way` leads to the folder of their files.
    pub fn tags(cache: &Path, tags: Tags, way: Arc<dyn Transport>) -> Self {
        Self::tags_with(cache, tags, way, Arc::new(System(Instant::now())))
    }

    pub(super) fn tags_with(
        cache: &Path,
        tags: Tags,
        way: Arc<dyn Transport>,
        clock: Arc<dyn Clock>,
    ) -> Self {
        let way = Way::new(way, &clock, CELLS);
        Self(Arc::new(Inner {
            folder: tags.folder(cache),
            url: tags.url,
            ..Inner::new(&OTG, tags.index, Some(way), clock)
        }))
    }

    /// The ground cover. Its cells are blocks (blocks.rs).
    pub fn cover(cache: &Path, (base, transport): (&str, Arc<dyn Transport>)) -> Self {
        Self::cover_with(cache, (base, transport), Arc::new(System(Instant::now())))
    }

    pub(super) fn cover_with(
        cache: &Path,
        (base, transport): (&str, Arc<dyn Transport>),
        clock: Arc<dyn Clock>,
    ) -> Self {
        let way = Way::new(transport, &clock, blocks::COVER);
        Self(Arc::new(Inner {
            blocks: Some(Blocks {
                url: base.trim_end_matches('/').to_owned(),
                folder: cache.join("mapdata/raw/worldcover").join(blocks::RELEASE),
            }),
            ..Inner::new(&CIP, Index::default(), Some(way), clock)
        }))
    }

    /// Cells that somebody waits for.
    pub fn ask(&self, cells: &[Cell]) -> Ticket {
        Inner::order(&self.0, cells, ASKED)
    }

    /// Cells that somebody will probably want. Never waits for the disk.
    pub fn ahead(&self, cells: &[Cell]) -> Ticket {
        Inner::order(&self.0, cells, AHEAD)
    }

    /// Ends all waits and starts no request any more. One on its way is not
    /// waited for.
    pub fn stop(&self) {
        self.0.stop.store(true, Ordering::Relaxed);
        if let Some(way) = &self.0.way {
            way.stop.store(true, Ordering::Relaxed);
        }
        self.0.board().queue.clear();
        self.0.changed.notify_all();
    }
}

impl Ticket {
    /// How many cells have not come yet, by the last look.
    pub(super) fn left(&self) -> usize {
        self.open.len()
    }

    /// Does not wait, not even for the disk.
    pub fn state(&mut self) -> State {
        let inner = Arc::clone(&self.inner);
        let board = inner.board();
        self.look(&board)
    }

    /// The state as soon as it is another one than Waiting, or after this time.
    pub fn wait(&mut self, patience: Duration) -> State {
        let (inner, end) = (Arc::clone(&self.inner), Instant::now() + patience);
        let mut board = inner.board();
        loop {
            let left = end.saturating_duration_since(Instant::now());
            match self.look(&board) {
                State::Waiting if !left.is_zero() => {}
                state => return state,
            }
            let woken = inner.changed.wait_timeout(board, left);
            board = woken.unwrap_or_else(|e| e.into_inner()).0;
        }
    }

    fn look(&mut self, board: &Board) -> State {
        let failed = |cause: &str, lasting| State::Failed {
            cause: cause.into(),
            lasting,
        };
        let (inner, mut fault) = (&self.inner, None);
        self.open.retain(|&cell| match board.flights.get(&cell) {
            Some(Flight::Queued | Flight::Running) => true,
            Some(Flight::Failed(why, _)) => {
                fault = Some(match why {
                    Fault::Host(cause) => failed(cause, false),
                    Fault::Lasting(cause) | Fault::Unwritten(cause) => failed(cause, true),
                    Fault::Changed => failed("changed on the host", false),
                });
                true
            }
            None if board.known.contains(&cell) => false,
            None => {
                fault = Some(failed("not in the cache", false));
                true
            }
        });
        match fault {
            Some(fault) => fault,
            None if self.open.is_empty() => State::Ready,
            None if inner.stop.load(Ordering::Relaxed) => failed("the server ends", true),
            None => State::Waiting,
        }
    }
}

impl Drop for Ticket {
    fn drop(&mut self) {
        let mut guard = self.inner.board();
        let board = &mut *guard;
        for cell in &self.cells {
            let Some(tickets) = board.tickets.get_mut(cell) else {
                continue;
            };
            tickets[self.kind] -= 1;
            if *tickets == [0, 0] {
                board.tickets.remove(cell);
                if let Some(Flight::Queued) = board.flights.get(cell) {
                    board.flights.remove(cell);
                    board.queue.iter_mut().for_each(|(_, all)| {
                        all.retain(|other| other != cell);
                    });
                }
            }
        }
        board.queue.retain(|(_, all)| !all.is_empty());
    }
}

impl Inner {
    fn new(format: &'static Format, index: Index, way: Option<Way>, clock: Arc<dyn Clock>) -> Self {
        Self {
            blocks: None,
            format,
            index,
            url: String::new(),
            folder: PathBuf::new(),
            way,
            clock,
            parts: Mutex::default(),
            board: Mutex::default(),
            changed: Condvar::new(),
            stop: Arc::new(AtomicBool::new(false)),
        }
    }

    fn board(&self) -> MutexGuard<'_, Board> {
        self.board.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn file(&self, cell: Cell) -> PathBuf {
        match &self.blocks {
            Some(blocks) => blocks.file(cell),
            None => path(&self.folder, self.index.zoom(), cell, self.format),
        }
    }

    fn copy(&self, cell: Cell) -> Copy {
        match &self.blocks {
            Some(blocks) => blocks.copy(cell),
            None => copy(&self.file(cell), self.format),
        }
    }

    /// The number of the file at the host that has the cell. None: it has no content.
    fn place(&self, (x, y): Cell) -> Option<usize> {
        match &self.blocks {
            Some(_) => Some(x.into()),
            None => self.index.place(x, y),
        }
    }

    fn covers(&self, cell: Cell) -> bool {
        match &self.blocks {
            Some(_) => Blocks::covers(cell),
            None => self.index.covers(cell.0, cell.1),
        }
    }

    /// Is this what the build has of the cell? An empty file is only believed if
    /// the build has no content there: a power cut can leave one, and it would
    /// be a hole in the map for ever. Without a way to the host nothing better
    /// can come.
    fn right(&self, board: &Board, cell: Cell, copy: Copy) -> bool {
        match copy {
            Copy::Whole => true,
            Copy::Empty => {
                self.way.is_none() || board.known.contains(&cell) || self.place(cell).is_none()
            }
            Copy::None => false,
        }
    }

    /// Until when a cell is not asked for again.
    fn failed(&self, board: &mut Board, cell: Cell, fault: &Fault, now: f64) -> f64 {
        if !matches!(fault, Fault::Lasting(_)) {
            return now + HOLD;
        }
        let failures = board.failures.entry(cell).or_default();
        *failures += 1;
        now + (HOLD * 2f64.powi(*failures as i32 - 1)).min(LONGEST)
    }

    fn order(inner: &Arc<Self>, cells: &[Cell], kind: usize) -> Ticket {
        let mut cells = cells.to_vec();
        cells.sort_unstable();
        cells.dedup();
        // The host's own thread orders ahead: no look at the disk there.
        let look = |cell: &Cell| match kind {
            AHEAD => Copy::None,
            _ => inner.copy(*cell),
        };
        let copies: Vec<_> = cells.iter().map(look).collect();
        let now = inner.clock.now();
        let mut guard = inner.board();
        let board = &mut *guard;
        let open = cells.iter().zip(copies);
        let open = open.filter(|(cell, copy)| !inner.right(board, **cell, *copy));
        let open: Vec<_> = open.map(|(cell, _)| *cell).collect();
        for &cell in &cells {
            board.tickets.entry(cell).or_default()[kind] += 1;
        }
        let held = |flight: &mut Flight| !matches!(flight, Flight::Failed(_, end) if now >= *end);
        board.flights.retain(|_, flight| held(flight));
        // By part, in the order of the files.
        let mut groups = BTreeMap::<Option<usize>, Vec<Cell>>::new();
        for &cell in &open {
            if board.flights.contains_key(&cell) {
                continue;
            }
            let part = inner.place(cell);
            let flight = if inner.covers(cell) {
                groups.entry(part).or_default().push(cell);
                Flight::Queued
            } else {
                Flight::Failed(Fault::Lasting("not in the build".into()), now + HOLD)
            };
            board.flights.insert(cell, flight);
        }
        board.queue.extend(groups);
        while board.threads < THREADS.min(board.busy + board.queue.len()) {
            let own = Arc::clone(inner);
            // Detached. The process does not wait for a slow host at its end.
            let named = thread::Builder::new().name("cells".into());
            if named.spawn(move || own.work()).is_err() {
                break;
            }
            board.threads += 1;
        }
        if board.threads == 0 {
            for cell in board.queue.drain(..).flat_map(|(_, all)| all) {
                let why = Fault::Host("no thread".into());
                board.flights.insert(cell, Flight::Failed(why, now + HOLD));
            }
        }
        drop(guard);
        Ticket {
            inner: Arc::clone(inner),
            cells,
            open,
            kind,
        }
    }

    fn work(&self) {
        let mut board = self.board();
        while let Some((part, cells)) = board.next() {
            board.busy += 1;
            drop(board);
            // A flight that never ends would keep its waiters for ever.
            let result = catch_unwind(AssertUnwindSafe(|| self.fetch(part, &cells)));
            let result =
                result.unwrap_or_else(|_| Err(Fault::Lasting("a fault in this program".into())));
            let now = self.clock.now();
            board = self.board();
            let mut line = None;
            if let Err(fault) = result {
                line = self.line(&mut board, &fault, now);
                for cell in cells {
                    if let Some(Flight::Running) = board.flights.get(&cell) {
                        let end = self.failed(&mut board, cell, &fault, now);
                        let flight = Flight::Failed(fault.clone(), end);
                        board.flights.insert(cell, flight);
                    }
                }
            }
            self.changed.notify_all();
            if let Some(line) = line {
                // A log that nobody reads must not hold the others up, and not
                // eprintln: it panics when the log cannot be written.
                drop(board);
                let _ = writeln!(stderr(), "earthd: map cells: {line}");
                board = self.board();
            }
            board.busy -= 1;
        }
        board.threads -= 1;
    }

    fn fetch(&self, part: Option<usize>, cells: &[Cell]) -> Result<(), Fault> {
        let mut done = |cell: Cell| {
            let mut board = self.board();
            board.known.insert(cell);
            board.failures.remove(&cell);
            board.flights.remove(&cell);
            self.changed.notify_all();
        };
        // Some may have come between the look at the disk and the order.
        let there = |cell: &Cell| {
            let copy = self.copy(*cell);
            self.right(&self.board(), *cell, copy)
        };
        let (there, open): (Vec<Cell>, Vec<Cell>) = cells.iter().partition(|c| there(c));
        there.into_iter().for_each(&mut done);
        match part {
            _ if open.is_empty() => Ok(()),
            Some(_) if self.blocks.is_some() => {
                let way = self.way.as_ref();
                let way = way.ok_or(Fault::Lasting("not in the cache".into()))?;
                let blocks = self.blocks.as_ref().expect("just seen");
                blocks.fetch(way, &open, &mut done)
            }
            Some(i) => self.part(i)?.fetch(&open, &mut done),
            None => open.into_iter().try_for_each(|cell| {
                Part::empty(&self.file(cell), self.format)?;
                done(cell);
                Ok(())
            }),
        }
    }

    fn part(&self, i: usize) -> Result<Arc<Part>, Fault> {
        let mut parts = self.parts.lock().unwrap_or_else(|e| e.into_inner());
        let found = parts.iter().position(|(other, _)| *other == i);
        let part = if let Some(at) = found {
            parts.remove(at).1
        } else {
            let way = self.way.clone();
            let way = way.ok_or(Fault::Lasting("not in the cache".into()))?;
            let (url, folder) = (&self.url, &self.folder);
            Arc::new(Part::new(way, self.format, url, folder, &self.index, i))
        };
        parts.push((i, Arc::clone(&part)));
        if parts.len() > PARTS {
            // A bad one stays: its host is not asked again.
            if let Some(at) = parts.iter().position(|(_, part)| !part.bad()) {
                parts.remove(at);
            }
        }
        Ok(part)
    }

    /// For the log, but not the same again and again. It names no file and no
    /// cell: players show their logs, and those would tell where they were.
    fn line(&self, board: &mut Board, fault: &Fault, now: f64) -> Option<String> {
        let line = match fault {
            Fault::Host(cause) | Fault::Lasting(cause) | Fault::Unwritten(cause) => cause,
            Fault::Changed => "changed on the host",
        };
        board.logged.retain(|_, at| now - *at < QUIET);
        if self.stop.load(Ordering::Relaxed) || board.logged.contains_key(line) {
            return None;
        }
        board.logged.insert(line.to_owned(), now);
        Some(line.to_owned())
    }
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use crate::{
        cells::index::{self, tests::doc, ZOOM},
        elevation::fetch::{
            client::tests::{answer, Manual},
            store::tests::Temp,
            Answer, Lost, Part as Answered,
        },
        map_archive::HEAD,
        pmtiles::archive::checked_tile_id,
    };
    use std::{fs, ops::Range};

    const LONG: Duration = Duration::from_secs(20);
    const LEAVES: usize = 20_000;
    const DATA: usize = 30_000;
    /// The place of the host's build.
    const URL: &str = "https://t.example/cip1/2026-12-16.0/201352aeb0de6437/";

    /// The cell with the n-th number after that of 8/8.
    pub fn cell(n: u32) -> Cell {
        let id = checked_tile_id(ZOOM, 8, 8).unwrap() + u64::from(n);
        let mut near = (0..64).map(|i| (8 + i / 8, 8 + i % 8));
        let found = near.find(|&(x, y)| checked_tile_id(ZOOM, x, y) == Some(id));
        found.map(|(x, y)| (x as u16, y as u16)).unwrap()
    }

    /// The bytes of a cell with one section.
    fn body(text: &str) -> Vec<u8> {
        let mut out = b"BCIP\x01\x00\x01\x00\x01aB".to_vec();
        out.extend([0; 8]);
        out.extend([0x28, 0xb5, 0x2f, 0xfd]);
        out.extend(text.bytes());
        out
    }

    fn varint(out: &mut Vec<u8>, mut n: u64) {
        while n > 127 {
            out.push(n as u8 | 128);
            n >>= 7;
        }
        out.push(n as u8);
    }

    /// Number, run, offset and length of each entry. A run of 0 is a leaf.
    fn directory(entries: &[[u64; 4]]) -> Vec<u8> {
        let mut out = Vec::new();
        varint(&mut out, entries.len() as u64);
        let mut last = 0;
        for e in entries {
            varint(&mut out, e[0] - last);
            last = e[0];
        }
        for (column, more) in [(1, 0), (3, 0), (2, 1)] {
            entries
                .iter()
                .for_each(|e| varint(&mut out, e[column] + more));
        }
        out
    }

    /// A part with the cells `at + n`, each with its run and its body, and two
    /// of them in each leaf. `gap` is left between the bodies.
    fn made(at: u32, cells: &[(u32, u64, Vec<u8>)], gap: usize) -> Vec<u8> {
        let first = checked_tile_id(ZOOM, 8, 8).unwrap() + u64::from(at);
        let (mut leaves, mut data, mut root) = (Vec::new(), Vec::new(), Vec::new());
        for two in cells.chunks(2) {
            let mut entries = Vec::new();
            for (n, run, body) in two {
                let length = body.len() as u64;
                entries.push([first + u64::from(*n), *run, data.len() as u64, length]);
                data.extend(body);
                data.extend(vec![0; gap]);
            }
            let leaf = directory(&entries);
            root.push([entries[0][0], 0, leaves.len() as u64, leaf.len() as u64]);
            leaves.extend(leaf);
        }
        let root = directory(&root);
        let mut out = vec![0; DATA];
        out[..8].copy_from_slice(b"PMTiles\x03");
        out[96..102].copy_from_slice(&[1, 1, 1, 0, ZOOM, ZOOM]);
        let fields = [(8, 127), (16, root.len()), (40, LEAVES), (48, leaves.len())];
        for (i, n) in fields.into_iter().chain([(56, DATA), (64, data.len())]) {
            out[i..i + 8].copy_from_slice(&(n as u64).to_le_bytes());
        }
        out[127..127 + root.len()].copy_from_slice(&root);
        out[LEAVES..LEAVES + leaves.len()].copy_from_slice(&leaves);
        out.extend(data);
        out
    }

    /// A part without gaps, for the other archives' tests.
    pub fn directory_file(at: u32, cells: &[(u32, u64, Vec<u8>)]) -> Vec<u8> {
        made(at, cells, 0)
    }

    pub type Change = fn(&str, Range<u64>, Answered) -> Result<Answered, Lost>;

    pub struct Web {
        files: Vec<(&'static str, Vec<u8>)>,
        asked: Mutex<Vec<String>>,
        change: Mutex<Change>,
        /// Holds every answer back.
        slow: Mutex<()>,
    }

    impl Transport for Web {
        fn get(&self, url: &str, _: usize) -> Result<Answer, Lost> {
            panic!("{url} asked for as a whole")
        }
        fn range(&self, url: &str, bytes: Range<u64>, tag: &str) -> Result<Answered, Lost> {
            assert_eq!(tag, "");
            let name = url.strip_prefix(URL).expect("another build");
            let name = name.strip_suffix(".pmtiles").unwrap();
            let line = format!("{name} {}+{}", bytes.start, bytes.end - bytes.start);
            self.asked.lock().unwrap().push(line);
            drop(self.slow.lock());
            let file = &self.files.iter().find(|(n, _)| *n == name).unwrap().1;
            let good = Answer {
                status: 206,
                body: file[bytes.start as usize..bytes.end as usize].to_vec(),
                ..answer("ok").ok().unwrap()
            };
            let (first, last, total) = (bytes.start, bytes.end - 1, file.len());
            let good = Answered {
                answer: good,
                etag: Some("\"one\"".into()),
                content_range: Some(format!("bytes {first}-{last}/{total}")),
            };
            let change = *self.change.lock().unwrap();
            change(name, bytes, good)
        }
    }

    pub struct Set {
        web: Arc<Web>,
        pub clock: Arc<Manual>,
        temp: Temp,
        pub cells: Cells,
    }

    /// Part a has the cells 0, 1 and 3, part b 5 to 8. 5 and 6 are the same.
    fn files(gap: usize) -> Vec<(&'static str, Vec<u8>)> {
        let a = [
            (0, 1, body("zero")),
            (1, 1, body("one")),
            (3, 1, body("three")),
        ];
        let b = [
            (0, 2, body("five")),
            (2, 1, body("seven")),
            (3, 1, body("eight")),
        ];
        vec![("a", made(0, &a, gap)), ("b", made(5, &b, gap))]
    }

    fn index(files: &[(&str, Vec<u8>)]) -> Build {
        let first = checked_tile_id(ZOOM, 8, 8).unwrap();
        let part = |i: usize, from: u64, to: u64| {
            serde_json::json!({
                "file": format!("{}.pmtiles", files[i].0), "bytes": files[i].1.len(),
                "first": first + from, "last": first + to,
            })
        };
        let (mut doc, want) = doc();
        doc["coverage"] = serde_json::json!([[8, 8, 16383, 16383]]);
        doc["parts"] = serde_json::json!([part(0, 0, 3), part(1, 5, 8)]);
        Build {
            overture: want.overture.into(),
            name: want.build.into(),
            index: index::Index::read(doc.to_string().as_bytes(), &want).unwrap(),
        }
    }

    impl Set {
        pub fn new(name: &str) -> Self {
            Self::of(name, files(0))
        }
        fn of(name: &str, files: Vec<(&'static str, Vec<u8>)>) -> Self {
            let temp = Temp::new(name);
            let clock = Arc::new(Manual(1000f64.into()));
            let build = index(&files);
            let web = Arc::new(Web {
                files,
                asked: Mutex::default(),
                change: Mutex::new(|_, _, part| Ok(part)),
                slow: Mutex::default(),
            });
            let tiles: (&str, Arc<dyn Transport>) = ("https://t.example/", web.clone());
            let cells = Cells::with_clock(&temp.0, build, Some(tiles), clock.clone());
            Self {
                web,
                clock,
                temp,
                cells,
            }
        }
        /// The same cache, but nothing in memory.
        fn again(&mut self) {
            let tiles: (&str, Arc<dyn Transport>) = ("https://t.example", self.web.clone());
            let build = index(&self.web.files);
            self.cells = Cells::with_clock(&self.temp.0, build, Some(tiles), self.clock.clone());
        }
        pub fn change(&self, change: Change) {
            *self.web.change.lock().unwrap() = change;
        }
        pub fn asked(&self) -> Vec<String> {
            let mut asked = std::mem::take(&mut *self.web.asked.lock().unwrap());
            asked.sort();
            asked
        }
        fn ask(&self, cells: &[u32]) -> State {
            let cells: Vec<_> = cells.iter().map(|&n| cell(n)).collect();
            self.cells.ask(&cells).wait(LONG)
        }
        fn file(&self, n: u32) -> Option<Vec<u8>> {
            fs::read(self.cells.0.file(cell(n))).ok()
        }
        /// The files of the parts, and how many cells there are.
        fn kept(&self) -> (Vec<String>, usize) {
            let mut files = self.temp.files();
            let all = files.len();
            let folder = "mapdata/raw/cip/2026-12-16.0/201352aeb0de6437/cells/";
            files.iter_mut().for_each(|name| {
                *name = name.strip_prefix(folder).unwrap().to_owned();
            });
            files.retain(|name| !name.starts_with("tiles/14/"));
            let cells = all - files.len();
            (files, cells)
        }
    }

    fn failed(cause: &str, lasting: bool) -> State {
        State::Failed {
            cause: cause.into(),
            lasting,
        }
    }

    #[test]
    fn cells_of_two_parts_come_with_as_few_requests_as_possible() {
        let mut set = Set::new("two-parts");
        assert_eq!(set.ask(&[0, 1, 2, 3, 4, 5, 6, 7, 8]), State::Ready);
        let texts = [
            "zero", "one", "", "three", "", "five", "five", "seven", "eight",
        ];
        for (n, text) in texts.iter().enumerate() {
            let want = if text.is_empty() {
                Vec::new()
            } else {
                body(text)
            };
            assert_eq!(set.file(n as u32), Some(want), "{n}");
        }
        // Head, two leaves and all cells of each.
        let asked = set.asked();
        let size = |text: &str| body(text).len();
        let data = [
            size("zero") + size("one") + size("three"),
            size("five") + size("seven") + size("eight"),
        ];
        let mut want = Vec::new();
        for (name, data) in ["a", "b"].iter().zip(data) {
            want.push(format!("{name} 0+{HEAD}"));
            want.push(format!("{name} {DATA}+{data}"));
        }
        let leaves: Vec<_> = asked.iter().filter(|a| a.contains(" 200")).collect();
        assert_eq!(leaves.len(), 4);
        assert_eq!(asked.len(), 8);
        assert!(want.iter().all(|w| asked.contains(w)), "{asked:?}");
        // Named as the Python server names them.
        let (kept, cells) = set.kept();
        assert_eq!(cells, 9);
        assert_eq!(kept.len(), 8);
        assert_eq!(kept[..2], ["parts/a/head.bin", "parts/a/head.json"]);
        assert!(kept[2].starts_with("parts/a/leaf/0_"), "{kept:?}");
        let tag = set.cells.0.folder.join("parts/a/head.json");
        assert_eq!(fs::read(tag).unwrap(), br#"{"etag": "\"one\""}"#);
        // Everything is there, also for the next server.
        assert_eq!(set.ask(&[0, 5, 2]), State::Ready);
        fs::remove_file(set.cells.0.file(cell(1))).unwrap();
        set.again();
        assert_eq!(set.ask(&[0, 1, 2, 3, 4, 5]), State::Ready);
        assert_eq!(
            set.asked(),
            [format!("a {}+{}", DATA + size("zero"), size("one"))]
        );
        assert!(set.cells.0.board().tickets.is_empty());
        assert!(set.cells.0.board().flights.is_empty());
    }

    #[test]
    fn cells_far_apart_in_the_file_are_read_one_by_one() {
        let set = Set::of("gap", files((64 << 10) + 1));
        assert_eq!(set.ask(&[0, 1, 3]), State::Ready);
        assert_eq!(set.asked().len(), 3 + 3);
        let set = Set::of("no-gap", files(64 << 10));
        assert_eq!(set.ask(&[0, 1, 3]), State::Ready);
        assert_eq!(set.asked().len(), 3 + 1);
        assert_eq!(set.file(3), Some(body("three")));
    }

    #[test]
    fn a_damaged_copy_is_fetched_again() {
        let mut set = Set::new("damaged-copy");
        assert_eq!(set.ask(&[0, 1]), State::Ready);
        set.asked();
        let folder = set.cells.0.folder.join("parts/a");
        let leaf = fs::read_dir(folder.join("leaf")).unwrap().next().unwrap();
        let leaf = leaf.unwrap().path();
        let was = fs::read(&leaf).unwrap();
        fs::write(&leaf, vec![255; was.len()]).unwrap();
        fs::write(folder.join("head.bin"), b"PMTiles\x03").unwrap();
        fs::write(set.cells.0.file(cell(0)), b"BNWT").unwrap();
        set.again();
        assert_eq!(set.ask(&[0, 1]), State::Ready);
        assert_eq!(set.asked().len(), 3);
        assert_eq!(fs::read(&leaf).unwrap(), was);
        assert_eq!(set.file(0), Some(body("zero")));
    }

    /// Answers that must leave nothing behind, for the cells and for the head.
    #[test]
    fn a_wrong_answer_is_not_kept() {
        let wrong: [(&str, Change, &str, bool); 9] = [
            (
                "whole",
                |_, _, mut p| {
                    p.answer.status = 200;
                    Ok(p)
                },
                "HTTP 200 for a part of a file",
                false,
            ),
            (
                "short",
                |_, _, mut p| {
                    p.answer.body.pop();
                    Ok(p)
                },
                "bytes instead of",
                false,
            ),
            (
                "long",
                |_, _, mut p| {
                    p.answer.body.push(0);
                    Ok(p)
                },
                "more than",
                false,
            ),
            (
                "range",
                |_, _, mut p| {
                    p.content_range = None;
                    Ok(p)
                },
                "no Content-Range",
                false,
            ),
            (
                "place",
                |_, _, mut p| {
                    let range = p.content_range.unwrap();
                    p.content_range = Some(range.replacen("bytes ", "bytes 1", 1));
                    Ok(p)
                },
                "bytes instead of",
                false,
            ),
            (
                "size",
                |_, _, mut p| {
                    p.content_range.as_mut().unwrap().push('0');
                    Ok(p)
                },
                "another file than the build's",
                true,
            ),
            (
                "gone",
                |_, _, _| {
                    Ok(Answered {
                        answer: answer("404")?,
                        etag: None,
                        content_range: None,
                    })
                },
                "HTTP 404",
                true,
            ),
            (
                "page",
                |_, _, mut p| {
                    p.answer.content_type = "text/html".into();
                    Ok(p)
                },
                "a web page",
                false,
            ),
            (
                "io",
                |_, _, _| Err(Lost::Io("reset".into())),
                "reset",
                false,
            ),
        ];
        for (name, change, why, stays) in wrong {
            for first in [true, false] {
                let set = Set::new(name);
                if !first {
                    // The head and the leaves are good, and one cell.
                    assert_eq!(set.ask(&[0]), State::Ready);
                }
                let before = set.kept();
                set.change(change);
                let State::Failed { cause, lasting } = set.ask(&[1]) else {
                    panic!("{name}")
                };
                assert!(cause.contains(why), "{name}: {cause}");
                assert_eq!(lasting, stays, "{name}");
                if name == "size" {
                    // The directories of another file are of no use.
                    assert_eq!(set.kept(), (vec![], usize::from(!first)));
                } else {
                    assert_eq!(set.kept(), before, "{name}");
                }
            }
        }
    }

    #[test]
    fn a_damaged_cell_is_not_kept() {
        let mut long_table = body("x");
        long_table[6] = 200;
        let mut other_format = body("x");
        other_format[4] = 2;
        let none = b"BCIP\x01\x00\x00\x00\x28\xb5\x2f\xfdx".to_vec();
        let bad = [
            long_table,
            other_format,
            none,
            b"BNWT".to_vec(),
            body("x")[..19].to_vec(),
        ];
        for damaged in bad {
            let a = [(0, 1, damaged), (1, 1, body("one"))];
            let b = files(0).remove(1);
            let set = Set::of("damaged", vec![("a", made(0, &a, 0)), b]);
            assert_eq!(set.ask(&[0, 1, 5]), failed("a damaged cell", true));
            // It does not take those along that came with it.
            assert_eq!(set.ask(&[1, 5]), State::Ready);
            assert_eq!((set.kept().1, set.file(0)), (2, None));
            assert_eq!(set.asked().len(), 6);
        }
    }

    /// The host sends another ETag with a good answer: it ignores If-Match.
    #[test]
    fn another_file_with_the_same_size_is_read_from_the_start() {
        let other: Change = |_, _, mut part| {
            part.etag = Some("\"two\"".into());
            Ok(part)
        };
        let set = Set::new("other-tag");
        assert_eq!(set.ask(&[0]), State::Ready);
        assert_eq!(set.asked().len(), 3);
        set.change(other);
        assert_eq!(set.ask(&[1]), State::Ready);
        // The cell, then the head, the leaf and the cell again.
        assert_eq!(set.asked().len(), 4);
        let tag = set.cells.0.folder.join("parts/a/head.json");
        assert_eq!(fs::read(tag).unwrap(), br#"{"etag": "\"two\""}"#);
        // One that never agrees with itself is given up, until the server ends.
        let set = Set::new("two-tags");
        set.change(|_, bytes, mut part| {
            part.etag = Some(format!("\"{}\"", bytes.start));
            Ok(part)
        });
        let given_up = failed("another file than the build's", true);
        assert_eq!(set.ask(&[0]), given_up);
        assert_eq!(set.asked().len(), 4);
        assert_eq!(set.kept(), (vec![], 0));
        *set.clock.0.lock().unwrap() += HOLD;
        assert_eq!(set.ask(&[0, 1]), given_up);
        assert!(set.asked().is_empty());
        // Without an ETag the size has to do.
        let set = Set::new("no-tag");
        set.change(|_, _, mut part| {
            part.etag = None;
            Ok(part)
        });
        assert_eq!(set.ask(&[0, 1]), State::Ready);
        let tag = set.cells.0.folder.join("parts/a/head.json");
        assert_eq!(fs::read(tag).unwrap(), br#"{"etag": ""}"#);
    }

    #[test]
    fn a_failure_holds_for_ten_seconds_and_what_came_stays() {
        let set = Set::new("hold");
        set.change(|name, bytes, part| match name {
            "b" if bytes.start >= DATA as u64 => Err(Lost::Io("reset".into())),
            _ => Ok(part),
        });
        assert_eq!(set.ask(&[0, 2, 5, 7]), failed("reset", false));
        // The other part comes all the same.
        assert_eq!(set.ask(&[0, 2]), State::Ready);
        assert!(set.file(5).is_none());
        set.asked();
        set.change(|_, _, part| Ok(part));
        assert_eq!(set.ask(&[0, 5]), failed("reset", false));
        assert!(set.asked().is_empty());
        *set.clock.0.lock().unwrap() += HOLD;
        assert_eq!(set.ask(&[0, 5]), State::Ready);
        assert_eq!(set.asked().len(), 1);
    }

    /// Until this holds: the threads are quick, but not at once.
    fn until(mut holds: impl FnMut() -> bool) {
        let end = Instant::now() + LONG;
        while !holds() {
            assert!(Instant::now() < end, "too late");
            thread::sleep(Duration::from_millis(1));
        }
    }

    #[test]
    fn an_empty_file_counts_only_if_the_archive_agrees() {
        let mut set = Set::new("empty");
        assert_eq!(set.ask(&[0, 1, 2, 4]), State::Ready);
        set.asked();
        // As a power cut may leave it. Cell 2 is empty for good.
        fs::write(set.cells.0.file(cell(1)), b"").unwrap();
        set.again();
        assert_eq!(set.ask(&[0, 1, 2, 4]), State::Ready);
        assert_eq!(set.file(1), Some(body("one")));
        assert_eq!(set.file(2), Some(Vec::new()));
        assert_eq!(set.asked().len(), 1);
        // The directories are in the cache: no request for what is empty.
        set.again();
        assert_eq!(set.ask(&[2, 4]), State::Ready);
        assert!(set.asked().is_empty());
        // Without a way to the host nothing better can come.
        fs::write(set.cells.0.file(cell(1)), b"").unwrap();
        let build = index(&set.web.files);
        set.cells = Cells::with_clock(&set.temp.0, build, None, set.clock.clone());
        assert_eq!(set.ask(&[1]), State::Ready);
        // Another process may delete files.
        fs::remove_file(set.cells.0.file(cell(1))).unwrap();
        set.again();
        assert_eq!(set.ask(&[1]), State::Ready);
        fs::remove_file(set.cells.0.file(cell(1))).unwrap();
        assert_eq!(set.ask(&[1]), State::Ready);
        assert_eq!(set.file(1), Some(body("one")));
    }

    #[test]
    fn too_large_a_cell_is_not_asked_for() {
        let a = [
            (0, 1, body("zero")),
            (1, 1, vec![0; (32 << 20) + 1]),
            (3, 1, body("three")),
        ];
        let b = files(0).remove(1);
        let set = Set::of("large", vec![("a", made(0, &a, 0)), b]);
        assert_eq!(set.ask(&[0, 1, 3]), failed("a damaged cell", true));
        assert_eq!(set.ask(&[0, 3]), State::Ready);
        // The head, two directories and the two others: too far apart for one.
        assert_eq!(set.asked().len(), 5);
        assert_eq!((set.kept().1, set.file(1)), (2, None));
    }

    #[test]
    fn a_full_disk_is_tried_again_at_the_usual_pace() {
        let set = Set::new("full");
        let inner = &set.cells.0;
        let mut board = inner.board();
        let full = super::super::part::unwritten(std::io::ErrorKind::StorageFull.into());
        for _ in 0..3 {
            let end = inner.failed(&mut board, cell(0), &full, 100.);
            assert_eq!(end, 100. + HOLD);
        }
    }

    #[test]
    fn what_will_hardly_come_is_asked_for_less_and_less_often() {
        let set = Set::new("less");
        let gone: Change = |_, _, _| {
            Ok(Answered {
                answer: answer("404")?,
                etag: None,
                content_range: None,
            })
        };
        let later = |seconds: f64| *set.clock.0.lock().unwrap() += seconds;
        let tries = |change: Change, waits: &[f64]| {
            set.change(change);
            for wait in waits {
                assert!(matches!(set.ask(&[0]), State::Failed { .. }));
                assert_eq!(set.asked().len(), 1);
                later(wait - 0.5);
                assert!(matches!(set.ask(&[0]), State::Failed { .. }));
                assert_eq!(set.asked().len(), 0);
                later(0.5);
            }
        };
        tries(gone, &[10., 20., 40., 80., 160., 320., 640., 640.]);
        set.change(|_, _, part| Ok(part));
        assert_eq!(set.ask(&[0]), State::Ready);
        assert!(set.cells.0.board().failures.is_empty());
    }

    #[test]
    fn two_groups_that_see_the_same_change_start_again_only_once() {
        let set = Set::new("one-change");
        assert_eq!(set.ask(&[0]), State::Ready);
        let part = set.cells.0.part(0).unwrap();
        let mut old = 0;
        // Both groups had the first version. One has the new one already.
        set.change(|_, _, mut part| {
            part.etag = Some("\"two\"".into());
            Ok(part)
        });
        assert_eq!(set.ask(&[1]), State::Ready);
        let before = set.kept();
        assert_eq!(before.0.len(), 3);
        part.forget(old);
        assert_eq!(set.kept(), before);
        old += 1;
        part.forget(old);
        assert_eq!(set.kept().0.len(), 0);
    }

    #[test]
    fn a_new_group_does_not_wait_for_a_slow_one() {
        let set = Set::new("slow");
        let held = set.web.slow.lock().unwrap();
        let mut one = set.cells.ahead(&[cell(0)]);
        until(|| set.web.asked.lock().unwrap().len() == 1);
        let mut two = set.cells.ahead(&[cell(5)]);
        until(|| set.web.asked.lock().unwrap().len() == 2);
        drop(held);
        assert_eq!(
            (one.wait(LONG), two.wait(LONG)),
            (State::Ready, State::Ready)
        );
        until(|| set.cells.0.board().threads == 0);
        assert_eq!(set.cells.0.board().busy, 0);
    }

    #[test]
    fn a_part_that_is_given_up_is_not_opened_again() {
        let set = Set::new("evicted");
        let inner = &set.cells.0;
        let part = || inner.part(0).unwrap();
        let (bad, good) = (part(), Arc::clone(&inner.part(1).unwrap()));
        bad.give_up();
        let others = (2..PARTS).map(|i| (i, Arc::clone(&good)));
        inner.parts.lock().unwrap().splice(1.., others);
        inner.part(1).unwrap();
        assert_eq!(inner.parts.lock().unwrap().len(), PARTS);
        inner.parts.lock().unwrap().push((PARTS, good));
        inner.part(1).unwrap();
        assert_eq!(inner.parts.lock().unwrap().len(), PARTS);
        assert!(Arc::ptr_eq(&part(), &bad));
    }

    #[test]
    fn the_log_has_no_place_and_no_line_twice() {
        let set = Set::new("log");
        let (inner, fault) = (&set.cells.0, Fault::Host("reset".into()));
        let line = |now| inner.line(&mut inner.board(), &fault, now);
        assert_eq!(line(0.), Some("reset".into()));
        assert_eq!((line(1.), line(QUIET - 1.)), (None, None));
        assert_eq!(line(QUIET), Some("reset".into()));
        set.cells.stop();
        assert_eq!(line(9. * QUIET), None);
    }

    #[test]
    fn two_who_want_the_same_cell_share_a_request() {
        let set = Set::new("shared");
        let held = set.web.slow.lock().unwrap();
        let mut one = set.cells.ahead(&[cell(0), cell(1)]);
        until(|| set.web.asked.lock().unwrap().len() == 1);
        let mut two = set.cells.ask(&[cell(1)]);
        assert_eq!((one.state(), two.state()), (State::Waiting, State::Waiting));
        // Nobody wants them any more, but they have begun.
        drop(one);
        drop(held);
        assert_eq!(two.wait(LONG), State::Ready);
        until(|| set.file(0).is_some() && set.cells.0.board().threads == 0);
        assert_eq!(set.asked().len(), 3);
    }

    #[test]
    fn what_somebody_waits_for_goes_first_and_what_nobody_wants_not_at_all() {
        let ticket = |cell: Cell| (cell, [0, 1]);
        let mut board = Board::default();
        let [a, b, c] = [cell(0), cell(1), cell(5)];
        board.queue = vec![(Some(0), vec![a, b]), (Some(1), vec![c])];
        board.tickets = [ticket(a), ticket(b), ticket(c)].into();
        board.tickets.insert(b, [1, 1]);
        assert_eq!(board.next(), Some((Some(0), vec![b])));
        assert_eq!(board.next(), Some((Some(0), vec![a])));
        assert_eq!(board.next(), Some((Some(1), vec![c])));
        assert_eq!(board.next(), None);
        // All threads are busy: the fifth group waits.
        let set = Set::new("dropped");
        set.cells.0.board().threads = THREADS;
        let mut ahead = set.cells.ahead(&[cell(0), cell(1), cell(5)]);
        let asked = set.cells.ask(&[cell(1)]);
        assert_eq!(ahead.state(), State::Waiting);
        drop(ahead);
        assert_eq!(set.cells.0.board().queue, [(Some(0), vec![cell(1)])]);
        assert_eq!(set.cells.0.board().flights.len(), 1);
        drop(asked);
        let board = set.cells.0.board();
        assert!(board.queue.is_empty() && board.flights.is_empty() && board.tickets.is_empty());
        assert!(set.asked().is_empty());
    }

    #[test]
    fn the_end_of_the_server_ends_the_waits() {
        let set = Set::new("stop");
        let held = set.web.slow.lock().unwrap();
        let mut ticket = set.cells.ask(&[cell(0)]);
        until(|| !set.web.asked.lock().unwrap().is_empty());
        set.cells.0.board().threads += THREADS;
        let _queued = set.cells.ahead(&[cell(5)]);
        set.cells.0.board().threads -= THREADS;
        thread::scope(|s| {
            let wait = s.spawn(|| ticket.wait(LONG));
            set.cells.stop();
            assert_eq!(wait.join().unwrap(), failed("the server ends", true));
        });
        drop(held);
        // The head was on its way. Nothing is asked for after it.
        until(|| set.cells.0.board().threads == 0);
        assert_eq!(set.asked().len(), 1);
    }

    #[test]
    fn without_the_network_only_the_cache_and_the_index_count() {
        let mut set = Set::new("offline");
        assert_eq!(set.ask(&[0]), State::Ready);
        set.asked();
        let build = index(&set.web.files);
        set.cells = Cells::with_clock(&set.temp.0, build, None, set.clock.clone());
        // The index alone says that the cell 4 has no content.
        assert_eq!(set.ask(&[0, 4]), State::Ready);
        assert_eq!(set.file(4), Some(Vec::new()));
        // Cell 2 has a place in a part, and its directory is not read here.
        for n in [1, 2, 5] {
            assert_eq!(set.ask(&[n]), failed("not in the cache", true));
        }
        let mut outside = set.cells.ask(&[(7, 8)]);
        assert_eq!(outside.wait(LONG), failed("not in the build", true));
        assert!(set.asked().is_empty());
    }
}
