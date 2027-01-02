//! Stream the survey and a raw physics block from a pinned processed cache.
//! Each grid is projected once. A miss invalidates the entire job.
#[cfg(feature = "map-tiles")]
mod roads;
use super::{download, local, local::Body, Key};
use crate::world::revision::Paint;
use earth_world::terrain::{
    anchor::Anchor,
    resident::{Block, Error, TileLookup, Tiles, Window},
    slope::Slope,
};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{Arc, Mutex, OnceLock, Weak},
};

type Slot = Arc<OnceLock<Option<Arc<Vec<f32>>>>>;

/// One zoom per pass. Each slot reserves up to one MiB of decoded pixels.
/// A block near 58 degrees touches up to 64 tiles, a survey near 84.7 up to
/// 100, but only about 16 at a time. When the budget is used up, drop the
/// least recently used tile. A later lookup reads it again.
/// The sampler retains its tile until it crosses a tile boundary.
struct Pass<'a> {
    root: &'a dyn super::Roots,
    sources: Option<Mutex<Sources>>,
    now: f64,
    budget: usize,
    /// The most recently used tile comes last.
    slots: Mutex<Vec<((i64, i64), Slot)>>,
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

/// The disk alone: a comparison must not start a download.
fn read(root: &dyn super::Roots, zoom: u32, x: i64, y: i64, now: f64) -> Option<Body> {
    local::Files::new(root, zoom, x, y).read_with(now, root.supply())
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
        let bytes = download::read(pass.root, (zoom, x, y), pass.now, pass.cancel)?;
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
    pub(super) window: Window,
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
    fn lookup(&self, zoom: u32, x: i64, y: i64) -> Result<Arc<Vec<f32>>, Error> {
        if (self.cancel)() {
            return Err(Error::Cancelled);
        }
        let slot = {
            let mut slots = self.slots.lock().unwrap_or_else(|e| e.into_inner());
            let known = slots.iter().position(|(key, _)| *key == (x, y));
            if known.is_none() && slots.len() >= self.budget {
                slots.remove(0);
            }
            let slot = known.map_or_else(Slot::default, |i| slots.remove(i).1);
            slots.push(((x, y), slot.clone()));
            slot
        };
        let tile = slot.get_or_init(|| {
            if let Some(sources) = &self.sources {
                sources.lock().ok()?.decode(self, zoom, x, y)
            } else {
                download::read(self.root, (zoom, x, y), self.now, self.cancel)?.decode()
            }
            .map(Arc::new)
        });
        // A wait for a download can end with the job.
        if tile.is_none() && (self.cancel)() {
            return Err(Error::Cancelled);
        }
        tile.clone().ok_or(Error::Missing { zoom, x, y })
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

fn lost(result: Result<(), Key>, cancel: &impl Fn() -> bool) -> Result<(), Error> {
    match result {
        Err(_) if cancel() => Err(Error::Cancelled),
        result => result.map_err(|(zoom, x, y)| Error::Missing { zoom, x, y }),
    }
}

/// The tiles of one zoom that these columns and rows of points read.
fn touched(
    anchor: &Anchor,
    zoom: u32,
    [xs, ys]: [&[f64]; 2],
    cancel: &impl Fn() -> bool,
) -> Result<BTreeSet<Key>, Error> {
    let frame = anchor.frame();
    let row = |&north| xs.iter().map(move |&east| frame.coordinates(east, north));
    let (lat, lon): (Vec<_>, Vec<_>) = ys.iter().flat_map(row).unzip();
    let plan = Tiles::new(zoom)?.plan_points(&lat, &lon, cancel)?;
    Ok(plan.cells().map(|(x, y)| (zoom, x, y)).collect())
}

/// All of a block. Every sample of its edge, and inside of it points 256 m apart,
/// as a tile of zoom 16 is wider where a block uses it.
fn finest(
    anchor: &Anchor,
    center: (f64, f64),
    square: f64,
    size: usize,
    cancel: &impl Fn() -> bool,
) -> Result<BTreeSet<Key>, Error> {
    if !(2..=2048).contains(&size) {
        return Err(Error::InvalidGrid);
    }
    let axis = |center: f64| -> Vec<f64> {
        let at = |i| center + (i as f64 - size as f64 / 2.) * square;
        (0..size).map(at).collect()
    };
    let step = if square == 1. { 256 } else { 128 };
    let some = |all: &[f64]| -> Vec<f64> { all.iter().copied().step_by(step).collect() };
    let (x, y) = (axis(center.0), axis(center.1));
    let ends = |all: &[f64]| [all[0], all[size - 1]];
    let (zoom, mut keys) = (anchor.zooms().levels[0], BTreeSet::new());
    for axes in [[&some(&x)[..], &some(&y)], [&x, &ends(&y)], [&ends(&x), &y]] {
        keys.append(&mut touched(anchor, zoom, axes, cancel)?);
    }
    Ok(keys)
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
            budget: self.budget_mib.into(),
            // A list that grows between the tiles can keep their freed memory in
            // the process.
            slots: Mutex::new(Vec::with_capacity(self.budget_mib.into())),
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
        // A sample next to a corner reads four tiles.
        if self.budget_mib < 4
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
        let q = anchor.quantum(
            || Tiles::with_provider(10, survey.get_or_init(|| self.pass(cancel))),
            cancel,
        )?;
        self.ahead(anchor, center, square, size, cancel)?;
        Ok(q)
    }

    /// Bring the finest tiles of the whole block before its first sample: one by
    /// one they are many requests. The sampler still asks for a tile that is not
    /// among them.
    fn ahead(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        cancel: &(impl Fn() -> bool + Sync),
    ) -> Result<(), Error> {
        if anchor.zooms().levels[0] < 13 || self.root.supply().is_none() {
            return Ok(());
        }
        let keys = finest(anchor, center, square, size, cancel)?;
        let result = download::deeper(self.root, keys.into_iter(), cancel);
        lost(result, cancel)
    }

    /// All tiles that a block, its survey and the ground under a car read. Nothing
    /// without a supply. The points are some of those that will be sampled or lie
    /// between two of them, so none of these tiles is one too many.
    pub(crate) fn needs(
        &self,
        anchor: &Anchor,
        center: (f64, f64),
        square: f64,
        size: usize,
        car: Option<(f64, f64)>,
        cancel: &impl Fn() -> bool,
    ) -> Result<BTreeSet<Key>, Error> {
        if self.root.supply().is_none() {
            return Ok(BTreeSet::new());
        }
        let mut keys = finest(anchor, center, square, size, cancel)?;
        if !anchor.surveyed() {
            // Some of its 241 points on 30 km, where the narrowest tile has 3.5 km.
            // They can miss the corner of a tile, which then costs a new survey.
            let axis: Vec<_> = (-8..=8).map(|i| f64::from(i) * 1875.).collect();
            keys.append(&mut touched(anchor, 10, [&axis, &axis], cancel)?);
        }
        if let Some((x, y)) = car {
            let zoom = anchor.zooms().levels[0];
            keys.append(&mut touched(anchor, zoom, [&[x], &[y]], cancel)?);
        }
        Ok(keys)
    }

    /// Bring these and wait for them, the survey's first. Meanwhile it holds at most
    /// the bytes of one tile as they are on disk.
    pub(crate) fn bring(
        &self,
        keys: &BTreeSet<Key>,
        cancel: &impl Fn() -> bool,
    ) -> Result<(), Error> {
        let zooms: BTreeSet<u32> = keys.iter().map(|key| key.0).collect();
        zooms.into_iter().try_for_each(|zoom| {
            let own = keys.iter().copied().filter(|key| key.0 == zoom);
            lost(download::bring(self.root, own, self.now, cancel), cancel)
        })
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
            // tiles than a cold job holds at once. Recheck with the normal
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
    fn a_block_knows_the_tile_whose_corner_its_edge_cuts_off() {
        let anchor = Anchor::new(68.22, 20.01, 64, 15, 1024.);
        let keys = finest(&anchor, (20992., 20992.), 1., 1024, &|| false).unwrap();
        assert!(keys.contains(&(15, 18253, 7741)) && keys.len() == 14);
    }

    #[test]
    fn a_block_may_need_more_tiles_than_its_budget_holds() {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        let root = std::env::temp_dir().join(format!(
            "earth-budget-{}-{}",
            std::process::id(),
            now.as_nanos()
        ));
        // 2 km at this latitude touch 8 x 8 tiles of zoom 16.
        let (lat, lon) = (57.9235, 32.7607);
        let anchor = Arc::new(Anchor::new(lat, lon, 32, 16, 2048.));
        assert_eq!(anchor.zooms().levels[0], 16);
        let packed = [0., 2., 4., 6.].map(|step| {
            let wave = |i: usize| (i % 512).abs_diff(256) as f32 / 8.;
            let tile: Vec<_> = (0..512 * 512)
                .map(|i| 100. + step + wave(i) + wave(i / 512) / 2.)
                .collect();
            earth_float_cache::pack(&tile, 1).unwrap()
        });
        let tile = |zoom: u32| {
            let width = f64::from(1 << zoom);
            let y = earth_world::terrain::resident::pixel_y(lat, width) + 0.5;
            (((lon / 360. + 0.5) * width) as usize, y as usize)
        };
        for (zoom, reach) in [(10, 1), (16, 4)] {
            let (x, y) = tile(zoom);
            for x in x - reach..=x + reach {
                let dir = root.join(format!("{zoom}/{x}"));
                fs::create_dir_all(&dir).unwrap();
                for y in y - reach..=y + reach {
                    fs::write(dir.join(format!("{y}.f32z")), &packed[x % 2 + y % 2 * 2]).unwrap();
                }
            }
        }
        let cache = |budget_mib| Cache {
            root: &root,
            budget_mib,
            now: now.as_secs_f64(),
        };
        let center = (0., 0.);
        let block = |budget| cache(budget).raw_block(&anchor, center, 2., 1024, || false);
        // Room for every tile, a worker's usual share and too little for one row.
        let full = block(64).unwrap();
        assert!(full.lo < 110. && full.hi > 140.);
        for budget in [48, 6] {
            assert_eq!(block(budget).unwrap().samples(), full.samples());
            let mut reuse = Reuse::default();
            let sliding = cache(budget)
                .sliding_block(&anchor, center, 2., 1024, || false, &mut reuse)
                .unwrap();
            assert_eq!(sliding.samples(), full.samples());
        }
        #[cfg(feature = "worldcover")]
        {
            let paint = Paint::Cached {
                root: root.clone(),
                fold: false,
                lanes: 3,
            };
            let (cover, _) = cache(48)
                .surface_block(&anchor, center, 2., 1024, || false, &paint)
                .unwrap();
            assert_eq!(cover.samples(), full.samples());
        }
        // Never more tiles at once than the budget, the last ones used.
        let cache = cache(4);
        let stop = || false;
        let pass = cache.pass(&stop);
        let (x, y) = (tile(16).0 as i64, tile(16).1 as i64);
        let first = pass.lookup(16, x, y).unwrap();
        for next in [1, 2, 3, 0, 4] {
            pass.lookup(16, x + next, y).unwrap();
        }
        let held = |dx| {
            let slots = pass.slots.lock().unwrap();
            slots.iter().any(|(key, _)| *key == (x + dx, y))
        };
        assert_eq!([0, 1, 2, 3, 4].map(held), [true, false, true, true, true]);
        assert!(Arc::ptr_eq(&first, &pass.lookup(16, x, y).unwrap()));
        fs::remove_dir_all(root).unwrap();
    }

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
