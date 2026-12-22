//! Stream the survey and a raw physics block from a pinned processed cache.
//! Each grid is projected once. A miss invalidates the entire job.
use earth_world::terrain::{
    anchor::Anchor,
    resident::{Block, Error, TileLookup, Tiles},
};
use std::{
    collections::BTreeMap,
    path::Path,
    sync::{Mutex, OnceLock},
};

/// One zoom per pass. Each slot reserves up to one MiB of decoded pixels.
/// The sampler retains a direct slice until it crosses a tile boundary.
struct Pass<'a> {
    root: &'a Path,
    now: f64,
    indices: Mutex<BTreeMap<(i64, i64), usize>>,
    slots: Vec<OnceLock<Option<Vec<f32>>>>,
    cancel: &'a (dyn Fn() -> bool + Sync),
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
                let path = self
                    .root
                    .join(zoom.to_string())
                    .join(x.to_string())
                    .join(format!("{y}.f32z"));
                earth_float_cache::read_tile(&path, 512, self.now, 30. * 86400.)
            })
            .as_deref()
            .ok_or(Error::Missing { zoom, x, y })
    }
}

/// Call on a worker with a root scoped to the release and filter settings.
/// A tokened session must instead use its answer ledger. The budget covers
/// decoded tiles only. The output, scratch grid and decoder are separate.
pub struct Cache<'a> {
    pub root: &'a Path,
    pub now: f64,
    pub budget_mib: u16,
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
        let pass = || Pass {
            root: self.root,
            now: self.now,
            indices: Mutex::default(),
            slots: (0..self.budget_mib).map(|_| OnceLock::new()).collect(),
            cancel: &cancel,
        };
        let q = {
            // Only the winning worker allocates survey slots. Drop all
            // survey pixels before admitting the first fine-resolution tile.
            let survey = OnceLock::new();
            anchor.quantum(
                || Tiles::with_provider(10, survey.get_or_init(pass)),
                &cancel,
            )?
        };
        let block = Tiles::with_provider(anchor.zooms().levels[0], &pass())?.block(
            anchor.frame(),
            center,
            square,
            size,
            q,
            &cancel,
        )?;
        if cancel() {
            return Err(Error::Cancelled);
        }
        Ok(block)
    }
}
