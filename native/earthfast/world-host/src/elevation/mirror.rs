//! A bounded job window on a pinned release's processed elevation cache.
//! The session owner supplies a root specific to the release and filters.
//! Endpoint sessions that require an answer ledger must skip this source.
mod ancestor;
mod download;
mod local;
mod miss;
mod surface;
pub mod terrain;

// What the reader accepts is what a download has to leave on disk.
#[cfg(feature = "map-tiles")]
pub(super) use {
    local::{raw_file, MAX_BODY},
    miss::offline as recorded_miss,
};

use earth_world::terrain::resident::{Error, TileSource, Tiles};
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    sync::{Arc, OnceLock},
};

/// Zoom, x and y of a tile.
pub type Key = (u32, i64, i64);

/// Why a supply did not bring the tiles.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refused {
    Cancelled,
    /// Regional lidar covers the place, and the supply does not have it.
    /// Never show the coarser heights instead.
    Regional,
    Failed,
}

/// Puts original tiles on disk. The reader stays the only judge of what a tile
/// is.
pub trait Supply: Send + Sync {
    /// True only if a loaded file list proves that this tile of zoom 13 or
    /// more does not exist. No I/O.
    fn unlisted(&self, key: Key) -> bool;
    /// Bring these tiles of zoom 13 or more. In place of an absent one bring the
    /// nearest one above it, down to zoom 13, and the records of the absent ones.
    /// Ok means that all of this is on disk, or that the file list proves it.
    /// After an error never show coarser heights. `wanted` is false for a tile
    /// that the reader never reads from its original, or that it has without it:
    /// the way up ends there. Give all tiles of a job at once: neighbours are one
    /// request. Name only tiles that are not on disk: a ground question counts
    /// as a waiting one meanwhile, and only some may wait.
    fn deeper(
        &self,
        _keys: &[Key],
        _wanted: &dyn Fn(Key) -> bool,
        _cancel: &dyn Fn() -> bool,
    ) -> Result<(), Refused> {
        Ok(())
    }
    /// Return when these tiles of zoom 0 to 12, or the records of their absence,
    /// are on disk. With `list` the file list is loaded too. A first key of zoom 12
    /// is then the tile, or the ancestor of the tile, whose heights are
    /// wanted: it decides about `Regional`.
    fn prepare(&self, keys: &[Key], list: bool, cancel: &dyn Fn() -> bool) -> Result<(), Refused>;
    /// Log that this processed tile is too old or damaged and hides its original.
    fn blocked(&self, key: Key);
}

/// Select the filter-specific directory for one validated tile. Freeze the
/// mapping when opening the session. Terrain, reuse validation and ground
/// sampling must all use this same mapping.
pub trait Roots: Sync {
    fn directory(&self, zoom: u32, x: i64, y: i64) -> &Path;
    /// z10 source classification. Zero keeps raw heights, a positive
    /// value fills lidar holes, and None needs an independent probe.
    fn survey_rounds(&self, _x: i64, _y: i64) -> Option<u8> {
        None
    }
    /// Release-specific ground model classification. None requires
    /// checking local evidence at the diagonal child positions.
    fn lidar12(&self, _x: i64, _y: i64) -> Option<bool> {
        None
    }
    /// Row radius when a local z13 child can prove a lidar source.
    fn probe_radius(&self, _y: i64) -> Option<u8> {
        None
    }
    /// Only a release-aware implementation may provide original rasters.
    fn raw_directory(&self, _zoom: u32, _x: i64, _y: i64) -> Option<&Path> {
        None
    }
    /// Brings originals that are not on disk yet. None reads only the disk.
    fn supply(&self) -> Option<&Arc<dyn Supply>> {
        None
    }
}

impl Roots for Path {
    fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
        self
    }
}

impl Roots for PathBuf {
    fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
        self
    }
}

/// The same folders with another supply.
pub(crate) struct With<'a>(pub &'a dyn Roots, pub Option<Arc<dyn Supply>>);

impl Roots for With<'_> {
    fn directory(&self, zoom: u32, x: i64, y: i64) -> &Path {
        self.0.directory(zoom, x, y)
    }
    fn survey_rounds(&self, x: i64, y: i64) -> Option<u8> {
        self.0.survey_rounds(x, y)
    }
    fn lidar12(&self, x: i64, y: i64) -> Option<bool> {
        self.0.lidar12(x, y)
    }
    fn probe_radius(&self, y: i64) -> Option<u8> {
        self.0.probe_radius(y)
    }
    fn raw_directory(&self, zoom: u32, x: i64, y: i64) -> Option<&Path> {
        self.0.raw_directory(zoom, x, y)
    }
    fn supply(&self) -> Option<&Arc<dyn Supply>> {
        self.1.as_ref()
    }
}

/// For a job that has its tiles: what the file list proves, and no download.
pub(crate) struct Settled(pub Arc<dyn Supply>);

impl Supply for Settled {
    fn unlisted(&self, key: Key) -> bool {
        self.0.unlisted(key)
    }
    fn deeper(
        &self,
        _: &[Key],
        _: &dyn Fn(Key) -> bool,
        _: &dyn Fn() -> bool,
    ) -> Result<(), Refused> {
        Err(Refused::Failed)
    }
    fn prepare(&self, _: &[Key], _: bool, _: &dyn Fn() -> bool) -> Result<(), Refused> {
        Err(Refused::Failed)
    }
    fn blocked(&self, key: Key) {
        self.0.blocked(key);
    }
}

struct Cached {
    files: local::Files,
    /// Only as proof of absence. A lookup has no cancel for a download.
    supply: Option<Arc<dyn Supply>>,
    now: f64,
    pixels: OnceLock<Option<Vec<f32>>>,
}

impl TileSource for Cached {
    fn heights(&self) -> Option<&[f32]> {
        let body = || self.files.read_with(self.now, self.supply.as_ref());
        self.pixels.get_or_init(|| body()?.decode()).as_deref()
    }
}

/// Sample a single zoom of a ground query from a pinned, processed
/// elevation cache. The budget covers decoded MiB per concurrent worker.
/// Validate coverage before opening files and drop all tiles on return.
/// The caller can retry a missing or polar batch with its live provider.
pub fn points(
    root: &(impl Roots + ?Sized),
    zoom: u32,
    lat: &[f64],
    lon: &[f64],
    budget_mib: usize,
    now: f64,
    cancel: impl Fn() -> bool,
) -> Result<Vec<f64>, Error> {
    if lat.len() != lon.len() || lat.len() > earth_ground_query::MAX_POINTS {
        return Err(Error::InvalidGrid);
    }
    let plan = Tiles::new(zoom)?.plan_points(lat, lon, &cancel)?;
    let window = Window::pinned(root, zoom, plan.cells(), budget_mib, now)?;
    if root.supply().is_some() {
        // The sampler needs every one of these, and says which one it lacks.
        let keys = window.cells.keys().map(|&(x, y)| (zoom, x, y));
        let _ = download::bring(root, keys, now, &cancel);
    }
    plan.sample(&window.tiles()?, cancel)
}

/// Blocks sharing a job window share each decoded tile, including when
/// they run concurrently. A miss lasts only until the next window.
pub struct Window {
    zoom: u32,
    cells: BTreeMap<(i64, i64), Cached>,
}

impl Window {
    /// Each distinct cell can reserve up to 1 MiB of decoded pixels.
    /// Admission and key validation complete before the first disk read.
    pub fn pinned(
        root: &(impl Roots + ?Sized),
        zoom: u32,
        cells: impl IntoIterator<Item = (i64, i64)>,
        budget_mib: usize,
        now: f64,
    ) -> Result<Self, Error> {
        if zoom > 30 || !now.is_finite() {
            return Err(Error::InvalidTile);
        }
        let n = 1i64 << zoom;
        let mut entries = BTreeMap::new();
        for (x, y) in cells {
            if !(0..n).contains(&x) || !(0..n).contains(&y) {
                return Err(Error::InvalidTile);
            }
            let used = entries.len();
            if let std::collections::btree_map::Entry::Vacant(e) = entries.entry((x, y)) {
                if used >= budget_mib {
                    return Err(Error::InvalidGrid);
                }
                e.insert(Cached {
                    files: local::Files::new(root, zoom, x, y),
                    supply: root.supply().cloned(),
                    now,
                    pixels: OnceLock::new(),
                });
            }
        }
        Ok(Self {
            zoom,
            cells: entries,
        })
    }

    pub fn tiles(&self) -> Result<Tiles<'_>, Error> {
        let mut grid = Tiles::new(self.zoom)?;
        for (&(x, y), source) in &self.cells {
            grid.insert_source(x, y, source)?;
        }
        Ok(grid)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world::geodesy::Frame;
    use std::fs;

    #[test]
    fn tile_budget_counts_distinct_cells() {
        let root = Path::new("unused");
        assert!(Window::pinned(root, 10, [(0, 0), (0, 0)], 1, 0.).is_ok());
        assert!(Window::pinned(root, 10, [(0, 0), (0, 1)], 1, 0.).is_err());
        assert!(Window::pinned(root, 10, [(1024, 1)], 1, 0.).is_err());
        assert!(Window::pinned(root, 31, [], 1, 0.).is_err());
    }

    #[test]
    fn validate_batch_and_budget_before_io() {
        let root = Path::new("unused");
        let read =
            |lat: &[f64], lon: &[f64], budget| points(root, 10, lat, lon, budget, 0., || false);
        assert_eq!(read(&[], &[], 0), Ok(vec![]));
        assert_eq!(read(&[0.], &[], 4), Err(Error::InvalidGrid));
        let oversized = [0.; earth_ground_query::MAX_POINTS + 1];
        assert_eq!(read(&oversized, &oversized, 4), Err(Error::InvalidGrid));
        assert_eq!(read(&[0., 85.], &[0., 0.], 4), Err(Error::Polar));
        assert_eq!(read(&[0.], &[f64::NAN], 4), Err(Error::NonFinite));
        assert_eq!(read(&[0.], &[180.], 3), Err(Error::InvalidGrid));
        assert_eq!(read(&[0., 0.], &[180., 45.], 7), Err(Error::InvalidGrid));
        assert_eq!(
            points(root, 10, &[0.], &[180.], 4, 0., || true),
            Err(Error::Cancelled)
        );
    }

    #[test]
    fn pinned_points_wrap_and_rebase_distant_subgroups() {
        let root = std::env::temp_dir().join(format!("earth-points-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let read = |lon: &[f64], budget| {
            points(&root, 10, &vec![0.; lon.len()], lon, budget, 0., || false)
        };
        assert_eq!(
            read(&[-180.], 4),
            Err(Error::Missing {
                zoom: 10,
                x: 1023,
                y: 511
            })
        );
        for (x, left) in [(1023, 0.), (0, 20.), (639, 90.), (640, 90.)] {
            let dir = root.join("10").join(x.to_string());
            fs::create_dir_all(&dir).unwrap();
            for (y, h) in [(511, left), (512, left + 10.)] {
                let bytes = earth_float_cache::pack(&vec![h; 512 * 512], 1).unwrap();
                fs::write(dir.join(format!("{y}.f32z")), bytes).unwrap();
            }
        }
        let quarter = 360. / (524288. * 4.);
        assert_eq!(
            read(&[180., -180., 180. - quarter, -180. + quarter, 540.], 4),
            Ok(vec![15., 15., 10., 20., 15.])
        );
        assert_eq!(
            read(&[45., 180., 45., -180.], 8),
            Ok(vec![95., 15., 95., 15.])
        );
        fs::remove_file(root.join("10/0/512.f32z")).unwrap();
        assert_eq!(
            read(&[45., 180.], 8),
            Err(Error::Missing {
                zoom: 10,
                x: 0,
                y: 512
            })
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn concurrent_dateline_blocks_reuse_a_pinned_snapshot() {
        let root = std::env::temp_dir().join(format!("earth-worker-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let keys = [
            (32767, 16383),
            (0, 16383),
            (32767, 16384),
            (0, 16384),
            (1, 1),
        ];
        let open = || Window::pinned(&root, 15, keys, 5, 0.).unwrap();
        let frame = Frame::new(0., 180., 0.);
        let read = |w: &Window| {
            w.tiles()
                .unwrap()
                .block(&frame, (0., 0.), 1., 4, 1. / 1024., || false)
        };
        let missing = open();
        assert!(matches!(read(&missing), Err(Error::Missing { .. })));
        for ((x, y), h) in keys.into_iter().zip([0., 20., 10., 30.]) {
            let dir = root.join("15").join(x.to_string());
            fs::create_dir_all(&dir).unwrap();
            let bytes = earth_float_cache::pack(&vec![h; 512 * 512], 1).unwrap();
            fs::write(dir.join(format!("{y}.f32z")), bytes).unwrap();
        }
        assert!(matches!(read(&missing), Err(Error::Missing { .. })));
        let job = open();
        assert!(job.cells.values().all(|t| t.pixels.get().is_none()));
        std::thread::scope(|s| {
            let first = s.spawn(|| read(&job).unwrap());
            let second = read(&job).unwrap();
            let first = first.join().unwrap();
            assert_eq!(first.samples(), second.samples());
            // Same 4x4 block recorded independently from the dev sampler.
            assert_eq!(
                first.samples(),
                [
                    18432, 20098, 28672, 37246, 17628, 19294, 27868, 36442, 13312, 14978, 23552,
                    32126, 8996, 10662, 19236, 27810
                ]
            );
        });
        assert!(job.cells[&(1, 1)].pixels.get().is_none());
        fs::remove_dir_all(root.clone()).unwrap();
        assert!(read(&job).is_ok());
        assert!(matches!(read(&open()), Err(Error::Missing { .. })));
    }
}
