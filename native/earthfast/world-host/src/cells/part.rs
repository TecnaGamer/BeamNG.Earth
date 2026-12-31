//! One file of an archive, a PMTiles archive of cells. Its head and directories
//! are kept in the cache as the Python server keeps them (bnwt.Part).
use super::index;
use crate::{
    elevation::fetch::{
        client::{Client, Clock, Rules},
        store, Transport,
    },
    map_archive::{Archive, Kind, HEAD},
    map_bytes::Source,
    pmtiles::archive::{directory_limited, ranges, Header},
    tile_plan,
};
use std::{
    cell::Cell as Shared,
    fs, io,
    ops::Range,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, MutexGuard,
    },
};

/// A cell of the zoom, x and y.
pub type Cell = (u16, u16);

/// Between two cells that are read with one request (pmtiles.MERGE_GAP).
const GAP: u64 = 64 << 10;
/// The most of one request, but for a single cell (bnwt.REGION_CHUNK).
const CHUNK: u64 = 8 << 20;
/// A cell of Manhattan has 3 MB.
const CELL_LIMIT: u64 = 32 << 20;
/// The most that is unpacked of a cell to see whether it is whole. The road tags of
/// inner London have 1 MB.
const UNPACKED: u64 = 64 << 20;
const TABLE_LIMIT: usize = 16 << 20;
/// Decoded directories of one part, in memory.
const LEAVES: usize = 1 << 20;

/// What the files of the cells look like.
#[derive(Debug)]
pub(super) struct Format {
    /// How each one begins. Empty: it does not say.
    magic: &'static [u8],
    ending: &'static str,
    /// Python keeps all cells in one folder and numbers the parts
    /// (osmtagshards.py), instead of a folder for each column and names.
    flat: bool,
    /// Is this a cell? Not every damage is found.
    sound: fn(&[u8]) -> bool,
    /// Another process may hold the cell there.
    stored: fn(&Path) -> bool,
}

/// The cells of a build (native/earthfast/src/cip.rs).
pub(super) static CIP: Format = Format {
    magic: b"BCIP",
    ending: "cip",
    flat: false,
    sound: |data| table_ok(data, b"BCIP\x01\x00", 9),
    stored: |path| copy(path, &CIP) != Copy::None,
};

/// The tiles of the second archives (native/earthfast/src/bnwt.rs).
pub(super) static BNWT: Format = Format {
    magic: b"BNWT",
    ending: "bnwt",
    flat: false,
    sound: |data| table_ok(data, b"BNWT\x02\x00", 8),
    stored: |path| copy(path, &BNWT) != Copy::None,
};

/// The road tags (native/earthfast/src/osmtagshards.rs).
pub(super) static OTG: Format = Format {
    magic: b"",
    ending: "otg",
    flat: true,
    sound: unpacks,
    stored: |path| copy(path, &OTG) == Copy::Whole,
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Fault {
    /// The host or the way to it: it can help to ask again.
    Host(String),
    /// Asking again does not help for now.
    Lasting(String),
    /// This computer cannot keep the file. The player can change that at any time.
    Unwritten(String),
    /// The file is not the one that its directories are from.
    Changed,
}

fn lasting(cause: &str) -> Fault {
    Fault::Lasting(cause.into())
}

/// How to reach the files of a build.
#[derive(Clone)]
pub(super) struct Way {
    pub client: Arc<Client>,
    pub transport: Arc<dyn Transport>,
    pub stop: Arc<AtomicBool>,
}

impl Way {
    pub(super) fn new(transport: Arc<dyn Transport>, clock: &Arc<dyn Clock>, rules: Rules) -> Self {
        let client = Client::with_rules(Arc::clone(&transport), Arc::clone(clock), rules);
        Self {
            client: Arc::new(client),
            transport,
            stop: Arc::default(),
        }
    }
}

/// A part at its host, and what the cache has of it.
struct Remote {
    way: Way,
    url: String,
    dir: PathBuf,
    /// The whole file, from the index of the build. The second archives' indexes
    /// do not say it: 0 until the head is read, which ends with the data.
    size: u64,
    /// Of the file with this head, if the host named one.
    tag: Mutex<Option<String>>,
    /// The part of the file with the leaf directories.
    leaves: Range<u64>,
    /// The cause of the last failed read.
    fault: Mutex<Option<Fault>>,
}

/// The project's own files end with the data of their cells.
fn ends(h: &Header) -> u64 {
    h.data_offset.saturating_add(h.data_length)
}

/// `bytes FIRST-LAST/TOTAL`.
pub(super) fn content_range(text: &str) -> Option<[u64; 3]> {
    let (range, total) = text.trim().strip_prefix("bytes ")?.split_once('/')?;
    let (first, last) = range.split_once('-')?;
    let number = |text: &str| text.trim().parse().ok();
    Some([number(first)?, number(last)?, number(total)?])
}

impl Remote {
    /// These bytes, and the ETag of the file that they are from.
    fn ask(&self, bytes: Range<u64>) -> Result<(Vec<u8>, String), Fault> {
        let status = Shared::new(0);
        let limit = (bytes.end - bytes.start) as usize;
        let part = self.way.client.send(limit, &self.way.stop, || {
            status.set(0);
            // Without If-Match, as Python. The host's cache ignores it anyway,
            // so the ETag of each answer is compared here.
            let part = self.way.transport.range(&self.url, bytes.clone(), "")?;
            status.set(part.answer.status);
            Ok(part)
        });
        let part = part.map_err(|cause| match status.get() {
            404 | 410 => Fault::Lasting(cause),
            412 => Fault::Changed,
            _ => Fault::Host(cause),
        })?;
        let (status, body) = (part.answer.status, part.answer.body);
        if status != 206 {
            return Err(Fault::Host(format!("HTTP {status} for a part of a file")));
        }
        let Some([first, last, total]) = part.content_range.as_deref().and_then(content_range)
        else {
            return Err(Fault::Host("no Content-Range".into()));
        };
        let (end, known) = match self.size {
            0 => (bytes.end.min(total), total),
            size => (bytes.end, size),
        };
        if total != known {
            return Err(Fault::Changed);
        } else if (first, last.checked_add(1)) != (bytes.start, Some(end))
            || body.len() as u64 != end - bytes.start
        {
            let got = body.len();
            return Err(Fault::Host(format!("{got} bytes instead of {limit}")));
        }
        let tag = part.etag.unwrap_or_default().trim().to_owned();
        let known = self.tag.lock().unwrap().clone().unwrap_or_default();
        if !known.is_empty() && !tag.is_empty() && known != tag {
            return Err(Fault::Changed);
        }
        Ok((body, tag))
    }

    /// The first bytes of the file.
    fn head(&mut self) -> Result<Vec<u8>, Fault> {
        let length = if self.size == 0 {
            HEAD
        } else {
            HEAD.min(self.size)
        };
        let known = self.size;
        let whole = |head: &[u8]| {
            Header::parse(head).is_ok_and(|h| {
                let size = if known == 0 { ends(&h) } else { known };
                head.len() as u64 == HEAD.min(size)
            })
        };
        let (path, tag_path) = (self.dir.join("head.bin"), self.dir.join("head.json"));
        let copy = store::read(&path, HEAD as usize).ok().filter(|h| whole(h));
        let head = if let Some(head) = copy {
            let tag = store::read(&tag_path, 4096).ok();
            let tag = tag.and_then(|t| serde_json::from_slice::<serde_json::Value>(&t).ok());
            let tag = tag.and_then(|t| t["etag"].as_str().map(str::to_owned));
            *self.tag.lock().unwrap() = tag.filter(|t| !t.is_empty());
            head
        } else {
            let (head, tag) = self.ask(0..length)?;
            if !whole(&head) {
                return Err(lasting("a damaged head"));
            }
            // As Python writes it. The ETag first: no head without its ETag.
            let doc = format!("{{\"etag\": {}}}", serde_json::Value::from(&*tag));
            keep(&tag_path, doc.as_bytes(), there)?;
            keep(&path, &head, there)?;
            *self.tag.lock().unwrap() = Some(tag).filter(|t| !t.is_empty());
            head
        };
        let h = Header::parse(&head).map_err(|e| lasting(&e))?;
        if self.size == 0 {
            self.size = ends(&h);
        }
        self.leaves = h.leaf_offset..h.leaf_offset.saturating_add(h.leaf_length);
        Ok(head)
    }

    /// A directory, or anything else but the head.
    fn bytes(&self, bytes: Range<u64>) -> Result<Vec<u8>, Fault> {
        if bytes.end > self.size {
            return Err(lasting("a directory past the end of the file"));
        } else if !(self.leaves.contains(&bytes.start) && bytes.end <= self.leaves.end) {
            return Ok(self.ask(bytes)?.0);
        }
        let (at, length) = (bytes.start - self.leaves.start, bytes.end - bytes.start);
        let path = self.dir.join("leaf").join(format!("{at}_{length}"));
        let whole = |leaf: &[u8]| {
            leaf.len() as u64 == length && directory_limited(leaf, TABLE_LIMIT).is_ok()
        };
        if let Some(leaf) = store::read(&path, length as usize)
            .ok()
            .filter(|l| whole(l))
        {
            return Ok(leaf);
        }
        let leaf = self.ask(bytes)?.0;
        if !whole(&leaf) {
            return Err(lasting("a damaged directory"));
        }
        keep(&path, &leaf, there)?;
        Ok(leaf)
    }
}

impl Source for Remote {
    fn read(&mut self, range: Range<u64>, head: bool) -> Result<Vec<u8>, String> {
        let got = if head { self.head() } else { self.bytes(range) };
        got.map_err(|fault| {
            *self.fault.lock().unwrap() = Some(fault);
            "not read".into()
        })
    }
}

/// Another process may hold the same bytes there.
fn there(path: &Path) -> bool {
    path.metadata().is_ok_and(|m| m.is_file() && m.len() > 0)
}

fn keep(path: &Path, data: &[u8], enough: fn(&Path) -> bool) -> Result<(), Fault> {
    store::put(path, data, enough).map_err(unwritten)
}

pub(super) fn unwritten(e: io::Error) -> Fault {
    match e.kind() {
        io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded => {
            Fault::Unwritten("the disk is full".into())
        }
        kind => Fault::Unwritten(format!("the cache cannot be written: {kind}")),
    }
}

/// Does a cell begin so, with its version? Only its table is read: a damaged body
/// is found by the reader, who has to unpack it. `after`: the bytes behind the name
/// of a layer, which are a letter for the codec (only CIP), the offset and the length.
fn table_ok(data: &[u8], start: &[u8], after: usize) -> bool {
    let table = || {
        let body = data.strip_prefix(start)?;
        let (count, mut rest) = body.split_first_chunk::<2>()?;
        let count = u16::from_le_bytes(*count);
        for _ in 0..count {
            let (length, tail) = rest.split_first()?;
            rest = tail.get(usize::from(*length) + after..)?;
        }
        Some(count > 0 && rest.starts_with(&[0x28, 0xb5, 0x2f, 0xfd]))
    };
    table().unwrap_or(false)
}

/// Road tags are packed without a sign of their own: only unpacking tells whether
/// they are whole.
fn unpacks(data: &[u8]) -> bool {
    use io::Read;
    let mut body = flate2::read::DeflateDecoder::new(data);
    let mut start = [0; 4];
    let rest = |body: &mut dyn Read| io::copy(&mut body.take(UNPACKED), &mut io::sink());
    body.read_exact(&mut start).is_ok()
        && &start == b"OTG1"
        && rest(&mut body).is_ok_and(|n| n < UNPACKED)
        && body.total_in() == data.len() as u64
}

/// What the cache has of a cell.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Copy {
    None,
    /// The cell has no content, or a power cut has left this of it.
    Empty,
    Whole,
}

pub(super) fn copy(path: &Path, format: &Format) -> Copy {
    use io::Read;
    let read = || {
        let mut start = Vec::new();
        fs::File::open(path)?.take(4).read_to_end(&mut start)?;
        io::Result::Ok(match &start[..] {
            b"" => Copy::Empty,
            start if start.starts_with(format.magic) => Copy::Whole,
            _ => Copy::None,
        })
    };
    read().unwrap_or(Copy::None)
}

/// Each cell's file in the folder of its archive.
pub(super) fn path(cells: &Path, zoom: u8, (x, y): Cell, format: &Format) -> PathBuf {
    let (tiles, ending) = (cells.join("tiles"), format.ending);
    if format.flat {
        return tiles.join(format!("{x}_{y}.{ending}"));
    }
    let tiles = tiles.join(zoom.to_string());
    tiles.join(x.to_string()).join(format!("{y}.{ending}"))
}

#[derive(Default)]
struct Opened {
    /// How many versions of the file were found to be old.
    version: u64,
    /// None: not opened yet.
    archive: Option<Archive<Remote>>,
}

pub(super) struct Part {
    way: Way,
    format: &'static Format,
    url: String,
    dir: PathBuf,
    /// 0: not known.
    size: u64,
    /// The folder of the archive.
    cells: PathBuf,
    zoom: u8,
    archive: Mutex<Opened>,
    /// The host has another file than the build.
    bad: AtomicBool,
}

impl Part {
    /// `cells` is the folder of the build's cells, `url` where its files are, `i`
    /// the number of this one in the `index`.
    pub(super) fn new(
        way: Way,
        format: &'static Format,
        url: &str,
        cells: &Path,
        index: &index::Index,
        i: usize,
    ) -> Self {
        let p = &index.parts()[i];
        let name = p.file.strip_suffix(".pmtiles").unwrap_or(&p.file);
        let dir = match format.flat {
            true => cells.join(format!("p{i}")),
            false => cells.join("parts").join(name),
        };
        Self {
            way,
            format,
            url: format!("{url}/{}", p.file),
            dir,
            size: p.bytes.into(),
            cells: cells.to_owned(),
            zoom: index.zoom(),
            archive: Mutex::default(),
            bad: AtomicBool::new(false),
        }
    }

    fn remote(&self) -> Remote {
        Remote {
            way: self.way.clone(),
            url: self.url.clone(),
            dir: self.dir.clone(),
            size: self.size,
            tag: Mutex::new(None),
            leaves: 0..0,
            fault: Mutex::new(None),
        }
    }

    pub(super) fn bad(&self) -> bool {
        self.bad.load(Ordering::Relaxed)
    }

    pub(super) fn give_up(&self) {
        self.bad.store(true, Ordering::Relaxed);
    }

    fn archive(&self) -> MutexGuard<'_, Opened> {
        self.archive.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Brings these cells into the cache. `done` hears of each one as soon as it
    /// is there. A failed read says nothing about the cells that it was for.
    pub(super) fn fetch(&self, cells: &[Cell], done: &mut dyn FnMut(Cell)) -> Result<(), Fault> {
        let mut version = 0;
        for _ in 0..2 {
            if self.bad() {
                break;
            }
            match self.once(cells, done, &mut version) {
                Err(Fault::Changed) => self.forget(version),
                other => return other,
            }
        }
        self.give_up();
        Err(lasting("another file than the build's"))
    }

    /// Not if another thread has done so and reads a newer version by now.
    /// Python leaves the leaves, which are named by their place alone. Of the
    /// road tags it drops the tiles, too. Here they stay, as cells do: the files
    /// of a build are not changed once they are published.
    pub(super) fn forget(&self, version: u64) {
        let mut opened = self.archive();
        if opened.version != version {
            return;
        }
        opened.version += 1;
        opened.archive = None;
        for name in ["head.bin", "head.json"] {
            let _ = fs::remove_file(self.dir.join(name));
        }
        let _ = fs::remove_dir_all(self.dir.join("leaf"));
    }

    /// `version` is set to that of the file that was read.
    fn once(
        &self,
        cells: &[Cell],
        done: &mut dyn FnMut(Cell),
        version: &mut u64,
    ) -> Result<(), Fault> {
        let keys: Vec<_> = (cells.iter())
            .map(|&(x, y)| (self.zoom.into(), x.into(), y.into()))
            .collect();
        let mut opened = self.archive();
        *version = opened.version;
        if opened.archive.is_none() {
            let mut remote = self.remote();
            // Asked here: an archive that does not open takes its source along.
            remote.head()?;
            let archive = Archive::of_kind(Kind::Cells, remote, LEAVES, 0);
            opened.archive = Some(archive.map_err(|e| lasting(&e))?);
        }
        let archive = opened.archive.as_mut().expect("just opened");
        let spans = archive.locate(&keys).map_err(|e| {
            let fault = archive.source().fault.lock().unwrap().take();
            fault.unwrap_or(Fault::Lasting(e))
        })?;
        let mut remote = self.remote();
        remote.size = archive.source().size;
        remote.tag = Mutex::new(archive.source().tag.lock().unwrap().clone());
        // The bodies take the longest. Others may look for cells meanwhile.
        drop(opened);
        for (&cell, _) in cells.iter().zip(&spans).filter(|(_, span)| span.is_none()) {
            self.put(cell, &[])?;
            done(cell);
        }
        // Too large a cell is not even asked for.
        let large = |span: &(u64, u64)| span.1 > CELL_LIMIT;
        let mut damaged = spans.iter().flatten().any(large);
        let spans: Vec<_> = spans.iter().map(|s| s.filter(|s| !large(s))).collect();
        for (from, to, which) in tile_plan::plan(&spans, GAP, |at, length, gap, _| {
            ranges(at, length, gap, CHUNK)
        }) {
            if to > remote.size {
                return Err(lasting("a cell past the end of the file"));
            }
            let body = remote.ask(from..to)?.0;
            for i in which {
                let (at, length) = spans[i].expect("a planned span");
                let start = (at - from) as usize;
                let data = &body[start..start + length as usize];
                if data.len() as u64 <= CELL_LIMIT && (self.format.sound)(data) {
                    self.put(cells[i], data)?;
                    done(cells[i]);
                } else {
                    damaged = true;
                }
            }
        }
        if damaged {
            return Err(lasting("a damaged cell"));
        }
        Ok(())
    }

    /// A cell that has no content.
    pub(super) fn empty(file: &Path, format: &Format) -> Result<(), Fault> {
        store::put_safely(file, &[], format.stored).map_err(unwritten)
    }

    fn put(&self, cell: Cell, data: &[u8]) -> Result<(), Fault> {
        let path = path(&self.cells, self.zoom, cell, self.format);
        store::put_safely(&path, data, self.format.stored).map_err(unwritten)
    }
}
