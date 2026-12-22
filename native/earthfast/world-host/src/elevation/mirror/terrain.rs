//! Stream the survey and a raw physics block from a pinned processed cache.
//! Each grid is projected once. A miss invalidates the entire job.
#[cfg(feature = "map-tiles")]
mod roads;
use super::local::{Body, Files};
use crate::world::revision::Paint;
use earth_world::terrain::{
    anchor::Anchor,
    resident::{Block, Error, TileLookup, Tiles, Window},
    slope::Slope,
};
use std::{
    collections::BTreeMap,
    sync::{Arc, Mutex, OnceLock, Weak},
};

/// One zoom per pass. Each slot reserves up to one MiB of decoded pixels.
/// The sampler retains a direct slice until it crosses a tile boundary.
struct Pass<'a> {
    root: &'a dyn super::Roots,
    sources: Option<Mutex<Sources>>,
    now: f64,
    indices: Mutex<BTreeMap<(i64, i64), usize>>,
    slots: Vec<OnceLock<Option<Vec<f32>>>>,
    cancel: &'a (dyn Fn() -> bool + Sync),
}

const MIB: usize = 1 << 20;
const MAX_INPUTS: usize = 16;
pub const WINDOW_MIB: usize = 14;

/// One retained set per pool, never one per client or per worker. Keep
/// exact compressed bytes to detect replacements even with an unchanged
/// timestamp and size. Revalidate before using a single cached sample.
#[derive(Default)]
struct Sources {
    tiles: BTreeMap<(i64, i64), Body>,
    bytes: usize,
    overflow: bool,
}

fn read(root: &dyn super::Roots, zoom: u32, x: i64, y: i64, now: f64) -> Option<Body> {
    Files::new(root, zoom, x, y).read(now)
}

impl Sources {
    fn current(&self, cache: &Cache<'_>, zoom: u32, cancel: &impl Fn() -> bool) -> bool {
        self.tiles.iter().all(|(&(x, y), data)| {
            !cancel() && read(cache.root, zoom, x, y, cache.now).as_ref() == Some(data)
        })
    }

    fn decode(&mut self, pass: &Pass<'_>, zoom: u32, x: i64, y: i64) -> Option<Vec<f32>> {
        if let Some(bytes) = self.tiles.get(&(x, y)) {
            return bytes.decode();
        }
        let bytes = read(pass.root, zoom, x, y, pass.now)?;
        let pixels = bytes.decode()?;
        if self.tiles.len() >= MAX_INPUTS || self.bytes + bytes.capacity() > 3 * MIB {
            self.overflow = true;
        } else {
            self.bytes += bytes.capacity();
            self.tiles.insert((x, y), bytes);
        }
        Some(pixels)
    }
}

#[derive(Default)]
pub(crate) struct Reuse {
    owner: Weak<Anchor>,
    window: Window,
    sources: Sources,
    saved: f64,
}

impl Reuse {
    pub(crate) fn expire(&mut self, now: f64) {
        if self.owner.strong_count() == 0 || now - self.saved >= 30. {
            *self = Self::default();
        }
    }
}

impl TileLookup for Pass<'_> {
    fn lookup(&self, zoom: u32, x: i64, y: i64) -> Result<&[f32], Error> {
        if (self.cancel)() {
            return Err(Error::Cancelled);
        }
        let index = {
            let mut map = self.indices.lock().unwrap_or_else(|e| e.into_inner());
            let next = map.len();
            *map.entry((x, y)).or_insert(next)
        };
        self.slots
            .get(index)
            .ok_or(Error::InvalidGrid)?
            .get_or_init(|| {
                if let Some(sources) = &self.sources {
                    sources.lock().ok()?.decode(self, zoom, x, y)
                } else {
                    read(self.root, zoom, x, y, self.now)?.decode()
                }
            })
            .as_deref()
            .ok_or(Error::Missing { zoom, x, y })
    }
}

/// Call on a worker with a root scoped to the release and filter settings.
/// A tokened session must instead use its answer ledger. The budget covers
/// decoded tiles only. The output, scratch grid and decoder are separate.
pub struct Cache<'a> {
    pub root: &'a dyn super::Roots,
    pub now: f64,
    pub budget_mib: u16,
}

enum Projection<'a> {
    Fresh,
    Sliding(&'a mut Reuse),
    Slopes(&'a mut Slope),
    #[cfg(feature = "worldcover")]
    Cached(&'a mut Slope, &'a mut Vec<u8>, &'a std::path::Path, usize),
}

impl Cache<'_> {
    pub fn raw_block(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: impl Fn() -> bool + Sync,
    ) -> Result<Block, Error> {
        self.generate(anchor, center, square, size, cancel, Projection::Fresh)
    }

    /// Ground classification needs exact elevations for gradients.
    /// Observe the fresh pass without retaining another full height grid.
    pub(crate) fn surface_block(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: impl Fn() -> bool + Sync,
        paint: &Paint,
    ) -> Result<(Block, Vec<u8>), Error> {
        if !(2..=2048).contains(&size) || !matches!(square, 1. | 2.) {
            return Err(Error::InvalidGrid);
        }
        let mut slope = Slope::new(size, square);
        match paint {
            Paint::Slopes(fold) => {
                let block = self.generate(
                    anchor,
                    center,
                    square,
                    size,
                    cancel,
                    Projection::Slopes(&mut slope),
                )?;
                Ok((block, slope.finish(*fold)))
            }
            #[cfg(feature = "worldcover")]
            Paint::Cached { root, fold, lanes } => {
                let mut classes = Vec::with_capacity(size * size);
                let block = self.generate(
                    anchor,
                    center,
                    square,
                    size,
                    &cancel,
                    Projection::Cached(&mut slope, &mut classes, root, *lanes),
                )?;
                let mut ids = earth_world::terrain::cover::finish(size, square, &classes, slope);
                drop(classes);
                if cancel() {
                    return Err(Error::Cancelled);
                }
                if *fold {
                    earth_world::terrain::fold::fold(&mut ids, size, square);
                }
                Ok((block, ids))
            }
        }
    }

    pub(crate) fn sliding_block(
        &self,
        anchor: &Arc<Anchor>,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: impl Fn() -> bool + Sync,
        reuse: &mut Reuse,
    ) -> Result<Block, Error> {
        // Never pin an anchor against retirement. Arc identity is stable
        // across moves, unlike an anchor ID from another server instance.
        let mut old = std::mem::take(reuse);
        let zoom = anchor.zooms().levels[0];
        old.expire(self.now);
        if !old.owner.ptr_eq(&Arc::downgrade(anchor)) || !old.sources.current(self, zoom, &cancel) {
            old = Reuse::default();
        }
        let block = self.generate(
            anchor,
            center,
            square,
            size,
            &cancel,
            Projection::Sliding(&mut old),
        )?;
        let bytes = old.sources.bytes + old.window.bytes();
        if !cancel()
            && bytes <= WINDOW_MIB * MIB
            && !old.sources.overflow
            && !old.sources.tiles.is_empty()
        {
            old.owner = Arc::downgrade(anchor);
            old.saved = self.now;
            *reuse = old;
        }
        Ok(block)
    }

    fn pass<'a>(&'a self, cancel: &'a (dyn Fn() -> bool + Sync)) -> Pass<'a> {
        Pass {
            sources: None,
            root: self.root,
            now: self.now,
            indices: Mutex::default(),
            slots: (0..self.budget_mib).map(|_| OnceLock::new()).collect(),
            cancel,
        }
    }

    fn prepare(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: &(impl Fn() -> bool + Sync),
    ) -> Result<f64, Error> {
        if self.budget_mib == 0
            || !self.now.is_finite()
            || !(2..=2048).contains(&size)
            || !matches!(square, 1. | 2.)
            || !center.0.is_finite()
            || !center.1.is_finite()
        {
            return Err(Error::InvalidGrid);
        }
        if cancel() {
            return Err(Error::Cancelled);
        }
        // Only the winning worker allocates survey slots. Drop all
        // survey pixels before admitting the first fine-resolution tile.
        let survey = OnceLock::new();
        anchor.quantum(
            || Tiles::with_provider(10, survey.get_or_init(|| self.pass(cancel))),
            cancel,
        )
    }

    fn generate(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: impl Fn() -> bool + Sync,
        projection: Projection<'_>,
    ) -> Result<Block, Error> {
        let q = self.prepare(anchor, center, square, size, &cancel)?;
        let pass = || self.pass(&cancel);
        let zoom = anchor.zooms().levels[0];
        let fresh = || {
            Tiles::with_provider(zoom, &pass())?.block(
                anchor.frame(),
                center,
                square,
                size,
                q,
                &cancel,
            )
        };
        #[cfg(feature = "worldcover")]
        if let Projection::Cached(slope, classes, root, lanes) = projection {
            use earth_world::terrain::cover::material;
            let mut source = crate::cover::Sampler::new(root);
            let block = Tiles::with_provider(zoom, &pass())?.cover_block(
                anchor.frame(),
                center,
                square,
                size,
                q,
                lanes,
                &cancel,
                |lat, lon, a, b| {
                    let class = source.sample(a, b);
                    classes.push(material(class, lat, lon, crate::cover::dry));
                },
                |row| slope.row(row),
            )?;
            // An incomplete block is still driveable. Nothing from this
            // snapshot is retained, so the next job sees newly cached cells.
            return if cancel() {
                Err(Error::Cancelled)
            } else {
                Ok(block)
            };
        }
        let block = if let Projection::Slopes(slope) = projection {
            Tiles::with_provider(zoom, &pass())?.block_rows(
                anchor.frame(),
                center,
                square,
                size,
                q,
                &cancel,
                |_, _| {},
                |row| slope.row(row),
            )?
        } else if let Projection::Sliding(old) = projection {
            let mut fine = pass();
            fine.sources = Some(Mutex::new(std::mem::take(&mut old.sources)));
            let out = Tiles::with_provider(zoom, &fine)?.window_block(
                anchor.frame(),
                center,
                square,
                size,
                q,
                &mut old.window,
                &cancel,
            )?;
            old.sources = fine
                .sources
                .take()
                .unwrap()
                .into_inner()
                .unwrap_or_default();
            // The reused and newly exposed parts may together need more
            // tiles than a cold job is allowed. Recheck with the normal
            // provider before accepting a result in this case.
            if old.window.reused() != 0
                && (old.sources.overflow || old.sources.tiles.len() > self.budget_mib as usize)
            {
                drop(out);
                drop(fine);
                *old = Reuse::default();
                fresh()?
            } else {
                out
            }
        } else {
            fresh()?
        };
        if cancel() {
            return Err(Error::Cancelled);
        }
        Ok(block)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    #[test]
    fn window_revalidates_exact_dependency_bytes_age_budget_and_owner() {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        let root = std::env::temp_dir().join(format!(
            "earth-reuse-{}-{}",
            std::process::id(),
            now.as_nanos()
        ));
        let tile = |z: u32, x: u32, y: u32| root.join(format!("{z}/{x}/{y}.f32z"));
        let pack = |v| earth_float_cache::pack(&vec![v; 512 * 512], 1).unwrap();
        let original = pack(1500.);
        for zoom in [10, 14] {
            let mid = 1 << (zoom - 1);
            for x in [mid - 1, mid] {
                for y in [mid - 1, mid] {
                    let p = tile(zoom, x, y);
                    fs::create_dir_all(p.parent().unwrap()).unwrap();
                    fs::write(p, &original).unwrap();
                }
            }
        }
        let cache = Cache {
            root: &root,
            budget_mib: 4,
            now: now.as_secs_f64(),
        };
        let anchor = Arc::new(Anchor::new(0., 0., 32, 14, 256.));
        let mut reuse = Reuse::default();
        let read = |cache: &Cache<'_>, anchor: &Arc<Anchor>, x, reuse: &mut Reuse| {
            cache.sliding_block(anchor, (x, 0.), 1., 256, || false, reuse)
        };
        read(&cache, &anchor, 0., &mut reuse).unwrap();
        assert_eq!(reuse.sources.tiles.len(), 4);
        let moved = read(&cache, &anchor, 64., &mut reuse).unwrap();
        assert_eq!(reuse.window.reused(), 48);
        assert_eq!(reuse.sources.tiles.len(), 4);
        let old = tile(14, 8191, 8191);
        // The eastern strip never consulted this western dependency.
        // Replace it in place with the same compressed length and timestamp.
        let changed = pack(1499.);
        assert_eq!(original.len(), changed.len());
        let stamp = fs::metadata(&old).unwrap().modified().unwrap();
        fs::write(&old, &changed).unwrap();
        fs::File::options()
            .write(true)
            .open(&old)
            .unwrap()
            .set_modified(stamp)
            .unwrap();
        let got = read(&cache, &anchor, 64., &mut reuse).unwrap();
        let fresh = cache
            .raw_block(&anchor, (64., 0.), 1., 256, || false)
            .unwrap();
        assert_eq!(got.samples(), fresh.samples());
        assert_ne!(got.samples(), moved.samples());
        assert_eq!(reuse.window.reused(), 0);
        let other = Arc::new(Anchor::new(0., 0., 32, 14, 256.));
        read(&cache, &other, 64., &mut reuse).unwrap();
        assert_eq!(reuse.window.reused(), 0);
        assert_eq!(Arc::strong_count(&other), 1);
        assert!(matches!(
            read(
                &Cache {
                    budget_mib: 3,
                    ..cache
                },
                &other,
                64.,
                &mut reuse
            ),
            Err(Error::InvalidGrid)
        ));
        assert_eq!(reuse.window.bytes(), 0);
        read(&cache, &other, 64., &mut reuse).unwrap();
        reuse.expire(cache.now + 31.);
        assert_eq!(reuse.window.bytes(), 0);
        read(&cache, &other, 64., &mut reuse).unwrap();
        fs::File::options()
            .write(true)
            .open(&old)
            .unwrap()
            .set_modified(UNIX_EPOCH + Duration::from_secs(1))
            .unwrap();
        assert!(matches!(
            read(&cache, &other, 64., &mut reuse),
            Err(Error::Missing { zoom: 14, .. })
        ));
        assert_eq!(reuse.window.bytes(), 0);
        fs::write(&old, &original).unwrap();
        read(&cache, &other, 64., &mut reuse).unwrap();
        fs::remove_file(&old).unwrap();
        assert!(matches!(
            read(&cache, &other, 64., &mut reuse),
            Err(Error::Missing { zoom: 14, .. })
        ));
        // A new processed file must supersede a retained original even
        // when the next move would otherwise reuse every height.
        struct Both(std::path::PathBuf);
        impl crate::elevation::mirror::Roots for Both {
            fn directory(&self, _: u32, _: i64, _: i64) -> &std::path::Path {
                &self.0
            }
            fn raw_directory(&self, _: u32, _: i64, _: i64) -> Option<&std::path::Path> {
                Some(&self.0)
            }
        }
        let both = Both(root.clone());
        let cache = Cache {
            root: &both,
            ..cache
        };
        let mut raster = Vec::new();
        let mut encoder = png::Encoder::new(&mut raster, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        encoder.set_depth(png::BitDepth::Eight);
        encoder
            .write_header()
            .unwrap()
            .write_image_data(&[133, 219, 0].repeat(512 * 512))
            .unwrap();
        fs::write(old.with_extension("webp"), raster).unwrap();
        let raw = read(&cache, &other, 64., &mut reuse).unwrap();
        assert_eq!(raw.samples(), got.samples());
        read(&cache, &other, 64., &mut reuse).unwrap();
        assert_eq!(reuse.window.reused(), 64);
        fs::write(&old, &original).unwrap();
        let processed = read(&cache, &other, 64., &mut reuse).unwrap();
        assert_eq!(reuse.window.reused(), 0);
        assert_eq!(processed.samples(), moved.samples());
        fs::remove_dir_all(root).unwrap();
    }
}
