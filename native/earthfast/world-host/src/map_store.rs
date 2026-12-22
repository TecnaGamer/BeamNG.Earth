//! Read the raw per-tile files published by server/pmtiles.py. The cache
//! root and directory tree are trusted. Each lookup opens a fresh handle
//! so an atomic cache replacement takes effect on the next query.
use crate::{
    map_bytes::MAX_READ,
    map_layers::{Layer, Theme},
    pmtiles::{Key, Output},
};
use std::{
    collections::HashMap,
    fs::{self, File},
    io::{self, Read},
    path::{Path, PathBuf},
};

pub struct Store {
    root: PathBuf,
}

// Release IDs are single portable components. Accept named offline snapshots
// too, excluding device names even on non-Windows hosts and with extensions.
fn valid_release(name: &str) -> bool {
    if name.len() > 255
        || !name
            .as_bytes()
            .first()
            .is_some_and(u8::is_ascii_alphanumeric)
        || name.ends_with('.')
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b'.' | b'+'))
    {
        return false;
    }
    let stem = name.split('.').next().unwrap().to_ascii_uppercase();
    !matches!(stem.as_str(), "CON" | "AUX" | "NUL" | "PRN")
        && !matches!(
            stem.as_bytes(),
            [b'C', b'O', b'M', b'0'..=b'9'] | [b'L', b'P', b'T', b'0'..=b'9']
        )
}

fn body(mut input: impl Read, size: u64) -> io::Result<Vec<u8>> {
    if size > MAX_READ {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "map tile exceeds read budget",
        ));
    }
    let mut bytes = vec![0; size as usize];
    input.read_exact(&mut bytes)?;
    if input.read(&mut [0])? != 0 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "map tile grew during read",
        ));
    }
    Ok(bytes)
}

impl Store {
    /// Open an existing snapshot without creating directories or fetching data.
    pub fn open(raw_dir: &Path, release: &str) -> Result<Self, String> {
        if !valid_release(release) {
            return Err("invalid PMTiles release name".into());
        }
        let root = raw_dir.join("overture-pmtiles").join(release);
        if !root.is_dir() {
            return Err(format!(
                "missing PMTiles cache directory {}",
                root.display()
            ));
        }
        Ok(Self { root })
    }

    /// A present empty file records a known absent tile. An unreadable or
    /// missing file must fail the query so a cache miss never erases roads.
    pub fn read(&self, theme: Theme, (z, x, y): Key) -> Result<Vec<u8>, String> {
        if z > 31 || !(0..1i64 << z).contains(&x) || !(0..1i64 << z).contains(&y) {
            return Err("invalid map tile coordinates".into());
        }
        let path = self
            .root
            .join(theme.name())
            .join("tiles")
            .join(z.to_string())
            .join(x.to_string())
            .join(format!("{y}.mvt"));
        let error = |e: io::Error| format!("{}: {e}", path.display());
        // Avoid opening special files such as FIFOs. Use the opened file's
        // length, since a new regular tile could replace it between calls.
        let info = fs::symlink_metadata(&path).map_err(error)?;
        if !info.is_file() {
            return Err(format!("not a regular map tile: {}", path.display()));
        }
        // An atomically published zero-length marker is already a complete
        // answer. No open, second stat or read is needed.
        if info.len() == 0 {
            return Ok(Vec::new());
        }
        let file = File::open(&path).map_err(error)?;
        let meta = file.metadata().map_err(error)?;
        if !meta.is_file() {
            return Err(format!("not a regular map tile: {}", path.display()));
        }
        body(file, meta.len()).map_err(error)
    }

    /// Group nearby queries against one stable snapshot. Drop the batch
    /// before replacing its files. No tile remains pinned by the store.
    pub fn batch(&self) -> Batch<'_> {
        Batch {
            store: self,
            bodies: HashMap::new(),
            bytes: 0,
            reads: 0,
        }
    }

    pub fn query(&self, cell: Key, layer: Layer) -> Result<Output, String> {
        let theme = layer.theme();
        // Filenames lack an ETag, so disable the shared decompressed cache.
        layer.query(cell, String::new(), &mut |keys| {
            keys.iter().map(|&key| self.read(theme, key)).collect()
        })
    }
}

/// Bounded, job-local reuse across overlapping cells and layers. Avoid
/// copying a large tile just to retain it for a possible second request.
pub struct Batch<'a> {
    store: &'a Store,
    bodies: HashMap<(Theme, Key), Vec<u8>>,
    bytes: usize,
    reads: usize,
}

impl Batch<'_> {
    const ENTRIES: usize = 1024;
    const BYTES: usize = 8 << 20;

    pub fn cached_bytes(&self) -> usize {
        self.bytes
    }
    pub fn reads(&self) -> usize {
        self.reads
    }

    fn read(&mut self, theme: Theme, key: Key) -> Result<Vec<u8>, String> {
        if let Some(hit) = self.bodies.get(&(theme, key)) {
            return Ok(hit.clone());
        }
        self.reads += 1;
        let stored = self.store.read(theme, key)?;
        // Cache decoded MVT bytes so overlapping cells and distinct layers
        // in one theme do not inflate the same gzip stream repeatedly.
        let bytes = if stored.starts_with(&[0x1f, 0x8b]) {
            let data = crate::pmtiles::archive::gunzip_limited(&stored, MAX_READ as usize)?;
            if data.starts_with(&[0x1f, 0x8b]) {
                return Err("nested gzip in vector tile".into());
            }
            data
        } else {
            stored
        };
        if self.bodies.len() < Self::ENTRIES
            && bytes.len() <= 1 << 20
            && bytes.len() <= Self::BYTES - self.bytes
        {
            let saved = bytes.clone();
            if saved.capacity() <= Self::BYTES - self.bytes {
                self.bytes += saved.capacity();
                self.bodies.insert((theme, key), saved);
            }
        }
        Ok(bytes)
    }

    pub fn query(&mut self, cell: Key, layer: Layer) -> Result<Output, String> {
        let theme = layer.theme();
        layer.query(cell, String::new(), &mut |keys| {
            keys.iter().map(|&key| self.read(theme, key)).collect()
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn release_names_are_portable_and_stay_in_one_directory() {
        for name in ["2026-11-18.0", "fixture_1", "map-3.2+local", "console"] {
            assert!(valid_release(name), "{name}");
        }
        for name in [
            "", ".", "..", "../r", "a/b", r"a\b", "a:stream", "a.", "a ", "con.txt", "nUl", "Aux",
            "PRN.v", "com1", "LPT9.txt", "COM¹", "conin$", "a\0b",
        ] {
            assert!(!valid_release(name), "{name}");
        }
    }

    #[test]
    fn reject_short_growing_and_oversize_bodies() {
        assert_eq!(
            body(&b"ab"[..], 3).unwrap_err().kind(),
            io::ErrorKind::UnexpectedEof
        );
        assert!(body(&b"ab"[..], 1).is_err());
        assert!(body(io::empty(), MAX_READ + 1).is_err());
        assert!(body(io::empty(), 0).unwrap().is_empty());
    }

    #[test]
    fn cached_absence_differs_from_missing_or_replaced_tiles() {
        let root = std::env::temp_dir().join(format!("earth-map-store-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let release = "2026-11-18.0";
        let tiles = root
            .join("overture-pmtiles")
            .join(release)
            .join("transportation/tiles/14");
        assert!(Store::open(&root, release).is_err());
        assert!(!tiles.exists());
        fs::create_dir_all(&tiles).unwrap();
        let store = Store::open(&root, release).unwrap();
        let key = (14, 4706, 6245);
        let theme = Layer::Roads.theme();
        assert!(store.read(theme, key).is_err());
        assert!(store.read(theme, (255, 0, 0)).is_err());
        assert!(store.read(theme, (14, 16384, 0)).is_err());
        assert!(store.read(theme, (14, 0, -1)).is_err());
        for x in 4705..=4707 {
            let dir = tiles.join(x.to_string());
            fs::create_dir(&dir).unwrap();
            for y in 6244..=6246 {
                fs::write(dir.join(format!("{y}.mvt")), []).unwrap();
            }
        }
        let tile = tiles.join("4706/6245.mvt");
        assert!(store.read(theme, key).unwrap().is_empty());
        let output = store.query(key, Layer::Roads).unwrap();
        assert!(output.columns.ids.is_empty());
        {
            let mut batch = store.batch();
            batch.query(key, Layer::Roads).unwrap();
            batch.query(key, Layer::RoadRoutes).unwrap();
            batch.query(key, Layer::Connectors).unwrap();
            assert_eq!(batch.reads(), 9);
            assert_eq!(batch.cached_bytes(), 0);
            assert!(batch.query(key, Layer::Places).is_err());
        }
        fs::write(&tile, b"replacement").unwrap();
        let mut batch = store.batch();
        assert_eq!(batch.read(theme, key).unwrap(), b"replacement");
        assert_eq!(batch.cached_bytes(), 11);
        assert_eq!(batch.read(theme, key).unwrap(), b"replacement");
        assert_eq!(batch.reads(), 1);
        assert_eq!(store.read(theme, key).unwrap(), b"replacement");
        fs::remove_file(&tile).unwrap();
        assert!(store.query(key, Layer::Roads).is_err());
        fs::create_dir(&tile).unwrap();
        assert!(store.read(theme, key).is_err());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn batch_reuses_inflated_bytes_only_within_limits() {
        use std::io::Write;
        let root = std::env::temp_dir().join(format!("earth-map-budget-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let dir = root.join("overture-pmtiles/sample/buildings/tiles/14/1");
        fs::create_dir_all(&dir).unwrap();
        let store = Store::open(&root, "sample").unwrap();
        let mut batch = store.batch();
        let gzip = |data: &[u8]| {
            let mut writer = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
            writer.write_all(data).unwrap();
            writer.finish().unwrap()
        };
        let theme = Theme::Buildings;
        let get = |batch: &mut Batch<'_>, y| batch.read(theme, (14, 1, y));
        fs::write(dir.join("0.mvt"), gzip(&gzip(b"no"))).unwrap();
        assert!(get(&mut batch, 0).is_err());
        let decoded = vec![42u8; 1 << 20];
        let stored = gzip(&decoded);
        for y in 0..9 {
            fs::write(dir.join(format!("{y}.mvt")), &stored).unwrap();
            assert_eq!(get(&mut batch, y).unwrap(), decoded);
        }
        assert_eq!(batch.cached_bytes(), Batch::BYTES);
        let reads = batch.reads();
        assert_eq!(get(&mut batch, 0).unwrap(), decoded);
        assert_eq!(batch.reads(), reads);
        assert_eq!(get(&mut batch, 8).unwrap(), decoded);
        assert_eq!(batch.reads(), reads + 1);
        assert_eq!(batch.cached_bytes(), Batch::BYTES);
        let mut next = store.batch();
        fs::write(dir.join("9.mvt"), gzip(&vec![0u8; (1 << 20) + 1])).unwrap();
        assert_eq!(get(&mut next, 9).unwrap().len(), (1 << 20) + 1);
        assert_eq!(next.cached_bytes(), 0);
        assert_eq!(store.read(theme, (14, 1, 0)).unwrap(), stored);
        fs::remove_dir_all(root).unwrap();
    }
}
