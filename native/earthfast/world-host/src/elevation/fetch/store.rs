//! The files of one release under the cache, named as the Python server names
//! them, so that both servers can use what the other one downloaded.
use crate::elevation::mirror::{raw_file, recorded_miss, Key};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{self, Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Mutex,
    },
    thread,
    time::Duration,
};

/// Waits for a virus scanner that holds a new file (staging.REPLACE_WAITS).
const HELD_MS: [u64; 5] = [20, 50, 100, 250, 500];

/// From the first bytes to the last chunk.
pub(super) fn is_png(data: &[u8]) -> bool {
    data.starts_with(b"\x89PNG\r\n\x1a\n") && data.ends_with(b"IEND\xaeB`\x82")
}

/// Capitals and a last dot are escaped: Windows would drop the difference.
fn release_dir(release: &str) -> String {
    let mut dir = String::with_capacity(release.len());
    for (i, c) in release.char_indices() {
        if c.is_ascii_uppercase() || (c == '.' && i + 1 == release.len()) {
            dir.push_str(&format!("%{:02X}", c as u32));
        } else {
            dir.push(c);
        }
    }
    dir
}

fn held(e: &io::Error) -> bool {
    // A sharing or lock violation of Windows is no PermissionDenied in Rust.
    e.kind() == io::ErrorKind::PermissionDenied
        || (cfg!(windows) && matches!(e.raw_os_error(), Some(32 | 33)))
}

/// Rename to its final name in the same folder: readers see a whole file or
/// none. `enough` accepts the file that is there when it cannot be replaced.
pub(crate) fn put(path: &Path, data: &[u8], enough: fn(&Path) -> bool) -> io::Result<()> {
    place(path, enough, |tmp| fs::write(tmp, data))
}

/// The same, but the data is on the disk before the file has its name. After a
/// power cut there is no empty file then, only none.
pub(crate) fn put_safely(path: &Path, data: &[u8], enough: fn(&Path) -> bool) -> io::Result<()> {
    place(path, enough, |tmp| {
        let mut file = fs::File::create(tmp)?;
        file.write_all(data)?;
        file.sync_data()
    })
}

fn place(
    path: &Path,
    enough: fn(&Path) -> bool,
    write: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<()> {
    static COUNTER: AtomicU64 = AtomicU64::new(0);
    let folder = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
    fs::create_dir_all(folder)?;
    let mut tmp = path.as_os_str().to_owned();
    let count = COUNTER.fetch_add(1, Ordering::Relaxed);
    tmp.push(format!(".{}.{count}.tmp", std::process::id()));
    let mut waits = HELD_MS.into_iter();
    let result = write(Path::new(&tmp)).and_then(|()| loop {
        match fs::rename(&tmp, path) {
            Err(_) if enough(path) => {
                let _ = fs::remove_file(&tmp);
                return Ok(());
            }
            Err(e) if held(&e) => match waits.next() {
                Some(ms) => thread::sleep(Duration::from_millis(ms)),
                None => return Err(e),
            },
            result => return result,
        }
    });
    if result.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    result
}

/// Up to `limit` bytes. A longer file is an error.
pub(crate) fn read(path: &Path, limit: usize) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    File::open(path)?
        .take(limit as u64 + 1)
        .read_to_end(&mut data)?;
    if data.len() > limit {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(data)
}

pub(super) struct Store {
    /// The raw tiles, `{zoom}/{x}/{y}.webp`.
    tiles: PathBuf,
    /// AWS's, `{zoom}/{x}/{y}.png`.
    sea: PathBuf,
    list: PathBuf,
    index: PathBuf,
    /// Appends to `_misses` look at the last byte before they write.
    appends: Mutex<()>,
}

impl Store {
    pub(super) fn new(cache: &Path, release: &str) -> Self {
        let dir = release_dir(release);
        let tiles = cache.join("dem").join("mapterhorn").join(&dir);
        Self {
            list: tiles.join("download_urls.json"),
            index: cache.join("dem").join("bngmt").join(dir).join("index.bin"),
            tiles,
            sea: cache.join("dem").join("aws-terrarium"),
            appends: Mutex::new(()),
        }
    }

    pub(super) fn create(&self) -> io::Result<()> {
        fs::create_dir_all(&self.tiles)
    }

    fn tile(&self, (zoom, x, y): Key) -> PathBuf {
        let folder = self.tiles.join(zoom.to_string()).join(x.to_string());
        folder.join(format!("{y}.webp"))
    }

    pub(super) fn read_list(&self, limit: usize) -> io::Result<Vec<u8>> {
        read(&self.list, limit)
    }

    pub(super) fn read_index(&self, limit: usize) -> io::Result<Vec<u8>> {
        read(&self.index, limit)
    }

    pub(super) fn put_list(&self, data: &[u8]) -> io::Result<()> {
        put(&self.list, data, |_| false)
    }

    pub(super) fn put_index(&self, data: &[u8]) -> io::Result<()> {
        put(&self.index, data, |_| false)
    }

    /// Whether this tile is there. None if nothing is known about it.
    pub(super) fn stored(&self, key: Key) -> Option<bool> {
        let path = self.tile(key);
        let absent = || recorded_miss(&self.tiles, &path, key.2).then_some(false);
        raw_file(&path).map(|_| true).or_else(absent)
    }

    /// The reader needs nothing more for this tile: it is there, or it is
    /// known to be absent.
    pub(super) fn settled(&self, key: Key) -> bool {
        self.stored(key).is_some()
    }

    fn sea_tile(&self, (zoom, x, y): Key) -> PathBuf {
        let folder = self.sea.join(zoom.to_string()).join(x.to_string());
        folder.join(format!("{y}.png"))
    }

    /// The same for a tile of AWS.
    pub(super) fn sea(&self, key: Key) -> Option<bool> {
        let path = self.sea_tile(key);
        let absent = || recorded_miss(&self.sea, &path, key.2).then_some(false);
        raw_file(&path).map(|_| true).or_else(absent)
    }

    pub(super) fn put_sea(&self, key: Key, data: &[u8]) -> io::Result<()> {
        put(&self.sea_tile(key), data, |p| raw_file(p).is_some())
    }

    pub(super) fn put_no_sea(&self, key: Key, now: f64) -> io::Result<()> {
        let line = format!("{} {now:.0}\n", key.2);
        let _guard = self.appends.lock().unwrap_or_else(|e| e.into_inner());
        append(&self.sea_tile(key).with_file_name("_misses"), line)
    }

    /// The tiles of one pack, then the misses for its empty ones. When `stop`
    /// ends it halfway, a tile lacks its record, but no record is wrong.
    pub(super) fn put_tiles(
        &self,
        tiles: &[(Key, &[u8])],
        now: f64,
        stop: impl Fn() -> bool,
    ) -> io::Result<()> {
        for (key, data) in tiles.iter().filter(|(_, data)| !data.is_empty()) {
            if stop() {
                return Err(io::ErrorKind::Interrupted.into());
            }
            // A reader can hold the old file on Windows. If that one is
            // whole, it is the same tile: the release never changes.
            put(&self.tile(*key), data, |p| raw_file(p).is_some())?;
        }
        let absent = tiles.iter().filter(|(_, data)| data.is_empty());
        self.put_misses(absent.map(|(key, _)| *key), now)
    }

    /// One line per tile in the file of its column, as missindex.record.
    pub(super) fn put_misses(&self, keys: impl Iterator<Item = Key>, now: f64) -> io::Result<()> {
        let mut columns = BTreeMap::<PathBuf, String>::new();
        for key in keys {
            let lines = columns.entry(self.tile(key).with_file_name("_misses"));
            lines
                .or_default()
                .push_str(&format!("{} {now:.0}\n", key.2));
        }
        let _guard = self.appends.lock().unwrap_or_else(|e| e.into_inner());
        for (path, lines) in columns {
            append(&path, lines)?;
        }
        Ok(())
    }
}

/// One write call in append mode, so other lines are never lost. Do not lock
/// the file: on Windows its readers would fail meanwhile.
fn append(path: &Path, mut lines: String) -> io::Result<()> {
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder)?;
    }
    let mut options = File::options();
    let mut file = options.read(true).append(true).create(true).open(path)?;
    if file.metadata()?.len() > 0 {
        let mut last = [0];
        file.seek(SeekFrom::End(-1))?;
        file.read_exact(&mut last)?;
        if last != *b"\n" {
            lines.insert(0, '\n'); // ends a line that was cut short
        }
    }
    file.write_all(lines.as_bytes())
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// A new folder that goes away with its test.
    pub(crate) struct Temp(pub PathBuf);
    impl Temp {
        pub(crate) fn new(name: &str) -> Self {
            static COUNTER: AtomicU64 = AtomicU64::new(0);
            let count = COUNTER.fetch_add(1, Ordering::Relaxed);
            let name = format!("earth-fetch-{name}-{}-{count}", std::process::id());
            let dir = std::env::temp_dir().join(name);
            let _ = fs::remove_dir_all(&dir); // of an older run
            fs::create_dir(&dir).unwrap();
            Self(dir)
        }
        /// Every file below, with `/` between the folders.
        pub(crate) fn files(&self) -> Vec<String> {
            fn walk(root: &Path, dir: &Path, out: &mut Vec<String>) {
                for entry in fs::read_dir(dir).unwrap() {
                    let path = entry.unwrap().path();
                    if path.is_dir() {
                        walk(root, &path, out);
                    } else {
                        let name = path.strip_prefix(root).unwrap().to_str().unwrap();
                        out.push(name.replace('\\', "/"));
                    }
                }
            }
            let mut out = Vec::new();
            walk(&self.0, &self.0, &mut out);
            out.sort();
            out
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    const TILE: &[u8] = &[7; 40];

    #[test]
    fn paths_are_those_of_the_python_server() {
        // Dem._path, Dem._cdn_index and mtrelease.release_dir, dev c329067d.
        for (release, dir) in [("0.0.13", "0.0.13"), ("1B.a.Z.", "1%42.a.%5A%2E")] {
            let store = Store::new(Path::new("/c"), release);
            let tiles = format!("/c/dem/mapterhorn/{dir}");
            let tile = format!("{tiles}/10/579/394.webp");
            assert_eq!(store.tile((10, 579, 394)), Path::new(&tile));
            assert_eq!(
                store.list,
                Path::new(&format!("{tiles}/download_urls.json"))
            );
            let index = format!("/c/dem/bngmt/{dir}/index.bin");
            assert_eq!(store.index, Path::new(&index));
        }
    }

    #[test]
    fn misses_are_appended_as_in_python() {
        // The files that missindex.record leaves, dev c329067d.
        let temp = Temp::new("misses");
        let store = Store::new(&temp.0, "0.0.13");
        let path = store.tile((10, 7, 0)).with_file_name("_misses");
        let after = |start: Option<&str>, rows: &[i64], now: f64| {
            if let Some(text) = start {
                fs::write(&path, text).unwrap();
            }
            let keys = rows.iter().map(|&y| (10, 7, y));
            store.put_misses(keys, now).unwrap();
            fs::read_to_string(&path).unwrap()
        };
        assert_eq!(
            after(None, &[3, 5], 1766800000.4),
            "3 1766800000\n5 1766800000\n"
        );
        // A line that a crash cut short does not swallow the next one.
        assert_eq!(
            after(Some("7 1700000000"), &[3], 1766800000.),
            "7 1700000000\n3 1766800000\n"
        );
        assert!(store.settled((10, 7, 3)) && store.settled((10, 7, 7)));
        assert!(!store.settled((10, 7, 4)));
        assert_eq!(
            after(Some("7 1700000000\n"), &[3, 4], 1766800001.),
            "7 1700000000\n3 1766800001\n4 1766800001\n"
        );
    }

    #[test]
    fn threads_do_not_mix_their_lines() {
        let temp = Temp::new("threads");
        let store = Store::new(&temp.0, "0.0.13");
        thread::scope(|s| {
            for t in 0..8 {
                let store = &store;
                s.spawn(move || {
                    for i in 0..50 {
                        let keys = [(10, 1, t * 50 + i), (10, 2, i)];
                        store.put_misses(keys.into_iter(), 5.).unwrap();
                    }
                });
            }
        });
        assert!((0..400).all(|y| store.settled((10, 1, y))));
        let text = fs::read_to_string(store.tile((10, 1, 0)).with_file_name("_misses"));
        assert_eq!(text.unwrap().lines().count(), 400);
    }

    #[test]
    fn a_stop_leaves_no_miss_behind() {
        let temp = Temp::new("order");
        let store = Store::new(&temp.0, "0.0.13");
        // The empty tile comes first in the pack.
        let tiles = [((3, 0, 0), &b""[..]), ((3, 1, 0), TILE), ((3, 2, 0), TILE)];
        let seen = AtomicU64::new(0);
        let stop = || seen.fetch_add(1, Ordering::Relaxed) == 1;
        assert!(store.put_tiles(&tiles, 1., stop).is_err());
        assert_eq!(temp.files(), ["dem/mapterhorn/0.0.13/3/1/0.webp"]);
        store.put_tiles(&tiles, 1., || false).unwrap();
        assert!(tiles.iter().all(|(key, _)| store.settled(*key)));
        assert_eq!(temp.files().len(), 3);
    }

    #[test]
    fn a_tile_that_cannot_be_written_leaves_no_miss_either() {
        let temp = Temp::new("blocked");
        let store = Store::new(&temp.0, "0.0.13");
        // A file where a folder has to be: fails for every user and system.
        fs::create_dir_all(store.tiles.join("3")).unwrap();
        fs::write(store.tiles.join("3/1"), b"").unwrap();
        let tiles = [((3, 0, 0), &b""[..]), ((3, 1, 0), TILE)];
        assert!(store.put_tiles(&tiles, 1., || false).is_err());
        assert_eq!(temp.files(), ["dem/mapterhorn/0.0.13/3/1"]);
    }

    #[test]
    fn a_tile_is_replaced_while_a_reader_has_it_open() {
        let temp = Temp::new("open");
        let store = Store::new(&temp.0, "0.0.13");
        let key = (3, 1, 0);
        store.put_tiles(&[(key, &[1; 40])], 1., || false).unwrap();
        let mut reader = File::open(store.tile(key)).unwrap();
        store.put_tiles(&[(key, TILE)], 1., || false).unwrap();
        // The reader keeps a whole tile, and no temporary file stays.
        let mut old = Vec::new();
        reader.read_to_end(&mut old).unwrap();
        assert_eq!(old.len(), 40);
        assert!(store.settled(key));
        assert_eq!(temp.files().len(), 1);
    }

    #[test]
    fn only_a_whole_tile_excuses_a_failed_rename() {
        let temp = Temp::new("rename");
        // No system renames a file over a folder.
        let path = temp.0.join("0.webp");
        fs::create_dir_all(path.join("full")).unwrap();
        assert!(put(&path, TILE, |p| raw_file(p).is_some()).is_err());
        assert!(put(&path, TILE, |_| true).is_ok());
        assert!(temp.files().is_empty());
    }

    #[cfg(windows)]
    #[test]
    fn a_held_tile_is_kept_if_it_is_whole() {
        use std::os::windows::fs::OpenOptionsExt;
        let temp = Temp::new("held");
        let store = Store::new(&temp.0, "0.0.13");
        for (y, old, kept) in [(0, &[1; 40][..], true), (1, b"cut", false)] {
            let path = store.tile((3, 1, y));
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, old).unwrap();
            // Others may read this file, but not replace it.
            let _reader = File::options().read(true).share_mode(1).open(&path);
            let result = store.put_tiles(&[((3, 1, y), TILE)], 1., || false);
            assert_eq!(result.is_ok(), kept);
            assert_eq!(fs::read(&path).unwrap(), old);
        }
        assert_eq!(temp.files().len(), 2);
    }

    #[test]
    fn a_long_list_is_not_read() {
        let temp = Temp::new("long");
        let store = Store::new(&temp.0, "0.0.13");
        store.put_list(&[0; 40]).unwrap();
        store.put_index(&[1; 30]).unwrap();
        assert_eq!(store.read_list(40).unwrap(), [0; 40]);
        assert!(store.read_list(39).is_err());
        assert_eq!(store.read_index(40).unwrap(), [1; 30]);
    }
}
