//! Version 4 building wall segments, shared with the development cache.
//! Keep only validated, complete cells in the resident set. Rebuild the
//! compact index directly from f32 coordinates rather than trusting sidecars.
use super::{
    wall_store,
    walls::{cell_frame, Cell},
};
use crate::geodesy::Frame;
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::SystemTime,
};

pub type Key = (i64, i64);

pub struct Resolution<'g> {
    pub sections: Vec<Option<super::measured::Section<'g>>>,
    /// A layer based on stand-in geometry is usable but must not be persisted.
    pub complete: bool,
}

/// Complete input may be persisted. A fallback map is used only for
/// the current request and must be retried on the next load.
pub enum Source {
    Complete(Vec<[f32; 4]>),
    Fallback(Vec<[f32; 4]>),
}

/// Source keys separate vector tiles from parquet and separate releases.
/// Only a single portable path component is allowed for either identifier.
pub fn store_folder(
    root: &Path,
    release: &str,
    pmtiles_key: Option<&str>,
    osm_over_ml: bool,
) -> Result<PathBuf, &'static str> {
    let component = |s: &str| {
        let stem = s
            .split('.')
            .next()
            .unwrap_or_default()
            .trim_end()
            .to_ascii_uppercase();
        let port = stem
            .strip_prefix("COM")
            .or_else(|| stem.strip_prefix("LPT"));
        !matches!(
            stem.as_str(),
            "CON" | "AUX" | "PRN" | "NUL" | "CONIN$" | "CONOUT$"
        ) && !port.is_some_and(|n| {
            matches!(
                n,
                "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
            )
        }) && !s.is_empty()
            && s != "."
            && !s.ends_with('.')
            && !s.ends_with(' ')
            && !s.contains(['/', '\\', ':', '<', '>', '"', '|', '?', '*'])
            && !s.chars().any(char::is_control)
    };
    if root.as_os_str().is_empty()
        || !component(release)
        || pmtiles_key.is_some_and(|k| !component(k))
    {
        return Err("invalid wall cache source");
    }
    let source = pmtiles_key.map_or_else(|| release.to_owned(), |k| format!("{release}-{k}"));
    Ok(root
        .join("roadwidth")
        .join(if osm_over_ml { "v4" } else { "v4-allml" })
        .join(source))
}

fn file_path(root: &Path, (x, y): Key) -> PathBuf {
    root.join("14").join(x.to_string()).join(format!("{y}.npy"))
}

/// Use a sibling temporary file and publish only after flushing the
/// complete array. A sharing violation leaves the previous file intact.
fn publish(path: &Path, segments: &[[f32; 4]]) -> io::Result<()> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    let Some(parent) = path.parent() else {
        return Err(io::ErrorKind::InvalidInput.into());
    };
    fs::create_dir_all(parent)?;
    let id = NEXT.fetch_add(1, Ordering::Relaxed);
    let tmp = path.with_extension(format!("npy.{}.{}.tmp", std::process::id(), id));
    let mut file = OpenOptions::new().create_new(true).write(true).open(&tmp)?;
    let result = (|| {
        wall_store::write(&mut file, segments)?;
        file.flush()?;
        drop(file);
        fs::rename(&tmp, path)
    })();
    if result.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    result
}

struct Entry {
    cell: Arc<Cell<'static>>,
    used: u64,
}

pub struct Cache {
    folder: Option<PathBuf>,
    max_cells: usize,
    max_bytes: usize,
    bytes: usize,
    serial: u64,
    entries: HashMap<Key, Entry>,
    touched: HashSet<Key>,
}

impl Cache {
    pub fn new(folder: Option<PathBuf>, max_cells: usize, max_bytes: usize) -> Self {
        Self {
            folder,
            max_cells,
            max_bytes,
            bytes: 0,
            serial: 0,
            entries: HashMap::new(),
            touched: HashSet::new(),
        }
    }
    pub fn len(&self) -> usize {
        self.entries.len()
    }
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
    /// Retained segment and index buffer capacity. Map metadata and
    /// cells retained separately by active queries are not included.
    pub fn bytes(&self) -> usize {
        self.bytes
    }

    pub fn clear(&mut self) {
        self.entries = HashMap::new();
        self.touched = HashSet::new();
        self.bytes = 0;
    }

    fn read(&mut self, key: Key, frame: Frame) -> Option<Cell<'static>> {
        let path = file_path(self.folder.as_deref()?, key);
        let mut file = File::open(&path).ok()?;
        // Every segment requires at least one bucket reference.
        let segments =
            wall_store::read(&mut file, super::wall_index::DEFAULT_REFERENCES as usize).ok()?;
        let cell = Cell::from_segments(frame, segments).ok()?;
        // Coalesce timestamp updates without retaining the history of
        // every cell ever visited in a long session.
        if self.touched.len() >= 4096 {
            self.touched.clear();
        }
        if self.touched.insert(key) {
            #[cfg(windows)]
            {
                // File::open lacks FILE_WRITE_ATTRIBUTES on Windows.
                use std::os::windows::fs::OpenOptionsExt;
                if let Ok(metadata) = OpenOptions::new().access_mode(0x100).open(&path) {
                    let _ = metadata.set_modified(SystemTime::now());
                }
            }
            #[cfg(not(windows))]
            let _ = file.set_modified(SystemTime::now());
        }
        Some(cell)
    }

    /// The key is validated before touching the filesystem. A missing,
    /// malformed or unreadable cache file falls back to the source.
    pub fn load(
        &mut self,
        key: Key,
        source: impl FnOnce(Frame) -> Result<Source, &'static str>,
    ) -> Result<Arc<Cell<'static>>, &'static str> {
        self.serial = self.serial.wrapping_add(1);
        if let Some(hit) = self.entries.get_mut(&key) {
            hit.used = self.serial;
            return Ok(Arc::clone(&hit.cell));
        }
        let frame = cell_frame(key)?;
        let cell = if let Some(cell) = self.read(key, frame) {
            cell
        } else {
            let segments = match source(frame)? {
                Source::Complete(data) => data,
                Source::Fallback(data) => return Cell::fallback(frame, data).map(Arc::new),
            };
            let cell = Cell::from_segments(frame, segments)?;
            if let Some(root) = &self.folder {
                let path = file_path(root, key);
                // Do not associate replacement geometry with a stale
                // development index if a sidecar outlives the segment file.
                if path
                    .with_extension("bk.npy")
                    .try_exists()
                    .is_ok_and(|present| !present)
                    && path
                        .with_extension("so.npy")
                        .try_exists()
                        .is_ok_and(|present| !present)
                {
                    let _ = publish(&path, cell.segments());
                }
            }
            cell
        };
        let cell = Arc::new(cell);
        let bytes = cell.owned_bytes();
        if self.max_cells != 0 && bytes <= self.max_bytes {
            while self.entries.len() >= self.max_cells || self.bytes > self.max_bytes - bytes {
                let Some((&old, _)) = self.entries.iter().min_by_key(|(_, v)| v.used) else {
                    break;
                };
                self.bytes -= self.entries.remove(&old).unwrap().cell.owned_bytes();
            }
            self.entries.insert(
                key,
                Entry {
                    cell: Arc::clone(&cell),
                    used: self.serial,
                },
            );
            self.bytes += bytes;
        }
        Ok(cell)
    }
}

/// Load only cells actually requested during measurement. Active casts
/// retain their cells across eviction, even under a one-cell budget.
pub struct Catalog<'a, F> {
    cache: &'a mut Cache,
    source: F,
}

impl Cache {
    pub fn catalog<F>(&mut self, source: F) -> Catalog<'_, F>
    where
        F: FnMut(Key, Frame) -> Result<Source, &'static str>,
    {
        Catalog {
            cache: self,
            source,
        }
    }
}

impl<F> super::walls::Catalog for Catalog<'_, F>
where
    F: FnMut(Key, Frame) -> Result<Source, &'static str>,
{
    fn with_cells<T>(
        &mut self,
        keys: &[Key],
        use_cells: impl FnOnce(&[&Cell<'_>]) -> T,
    ) -> Result<T, &'static str> {
        let mut held = Vec::with_capacity(keys.len());
        for &key in keys {
            held.push(self.cache.load(key, |frame| (self.source)(key, frame))?);
        }
        let cells: Vec<_> = held.iter().map(Arc::as_ref).collect();
        Ok(use_cells(&cells))
    }
}

#[cfg(test)]
mod tests {
    use super::super::walls::Catalog as _;
    use super::*;

    const A: Key = (7, 8);
    const B: Key = (8, 8);
    const C: Key = (9, 8);
    const WALL: [f32; 4] = [1., 2., 3., 4.];
    fn build(_: Frame) -> Result<Source, &'static str> {
        Ok(Source::Complete(vec![WALL]))
    }

    #[test]
    fn distinct_and_portable_folders() {
        let root = Path::new("cache");
        for bad in [
            "", "..", "a/b", "a\\b", "/root", "C:", "a.", "a ", "nuL.dat", "com9", "x\n",
        ] {
            assert!(store_folder(root, bad, None, true).is_err());
            assert!(store_folder(root, "release", Some(bad), true).is_err());
        }
        assert_eq!(
            store_folder(root, "2026", Some("pm"), true).unwrap(),
            root.join("roadwidth/v4/2026-pm")
        );
        assert_eq!(
            store_folder(root, "2026", None, false).unwrap(),
            root.join("roadwidth/v4-allml/2026")
        );
    }

    #[test]
    fn evict_least_recent_keep_active_cells_and_respect_bytes() {
        let mut cache = Cache::new(None, 2, usize::MAX);
        let a = cache.load(A, build).unwrap();
        let bytes = cache.bytes();
        assert!(bytes > 16);
        cache.load(B, build).unwrap();
        assert!(Arc::ptr_eq(&a, &cache.load(A, |_| panic!()).unwrap()));
        cache.load(C, build).unwrap();
        assert_eq!(cache.bytes(), 2 * bytes);
        assert!(cache.entries.contains_key(&A) && !cache.entries.contains_key(&B));
        cache.clear();
        assert_eq!(cache.bytes(), 0);
        assert_eq!(a.segments(), [WALL]);
        for (n, cap) in [(0, usize::MAX), (1, bytes - 1)] {
            let mut c = Cache::new(None, n, cap);
            c.load(A, build).unwrap();
            assert!(c.is_empty());
        }
        let mut c = Cache::new(None, 3, bytes);
        c.catalog(|_, f| build(f))
            .with_cells(&[A, B, C], |cells| {
                assert_eq!(cells.len(), 3);
                assert!(cells.iter().all(|v| v.segments() == [WALL]));
            })
            .unwrap();
        assert_eq!(c.len(), 1);
        assert_eq!(c.bytes(), bytes);
    }

    #[test]
    fn retry_bad_source_and_bad_geometry() {
        let mut cache = Cache::new(None, 1, 8192);
        assert!(cache.load((-1, 0), |_| panic!()).is_err());
        assert!(cache.load((1, 16384), |_| panic!()).is_err());
        assert!(cache.load(A, |_| Err("offline")).is_err());
        assert!(cache
            .load(A, |_| Ok(Source::Complete(vec![[f32::NAN; 4]])))
            .is_err());
        assert!(cache.is_empty());
        assert!(!cache.load(A, build).unwrap().is_fallback());
    }

    #[test]
    fn fallback_never_written_and_corruption_repaired_without_trusting_sidecars() {
        let root = std::env::temp_dir().join(format!(
            "earth-wall-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        let mut cache = Cache::new(Some(root.clone()), 0, 0);
        let path = file_path(&root, A);
        assert!(cache
            .load(A, |_| Ok(Source::Fallback(vec![WALL])))
            .unwrap()
            .is_fallback());
        assert!(!path.exists());
        cache.load(A, build).unwrap();
        assert_eq!(cache.load(A, |_| panic!()).unwrap().segments(), [WALL]);
        fs::write(&path, b"short").unwrap();
        cache.load(A, build).unwrap();
        assert_eq!(cache.load(A, |_| panic!()).unwrap().segments(), [WALL]);
        let side = path.with_extension("bk.npy");
        fs::write(&side, b"old").unwrap();
        assert_eq!(cache.load(A, |_| panic!()).unwrap().segments(), [WALL]);
        fs::remove_file(&path).unwrap();
        assert_eq!(cache.load(A, build).unwrap().segments(), [WALL]);
        assert!(!path.exists());
        assert_eq!(fs::read(side).unwrap(), b"old");
        fs::remove_dir_all(root).unwrap();
    }
}
