//! Read one offline WorldCover snapshot per terrain job. No downloads,
//! writes, cross-driver locks or retention across block revisions.
mod npz;

use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read,
    path::Path,
};

pub const CREDIT: &str = "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium";
pub(crate) fn dry(lat: f64, lon: f64) -> bool {
    let offsets = include_bytes!(concat!(env!("OUT_DIR"), "/arid-offsets.bin"))
        .as_chunks::<4>()
        .0;
    let edges = include_bytes!(concat!(env!("OUT_DIR"), "/arid-edges.bin"))
        .as_chunks::<2>()
        .0;
    let y = (((90. - lat) / 0.1) as usize).min(1799);
    let x = (((lon + 180.).rem_euclid(360.) / 0.1) as usize % 3600) as u16;
    let at = |row: usize| u32::from_le_bytes(offsets[row]) as usize;
    let row = &edges[at(y)..at(y + 1)];
    row.partition_point(|&v| u16::from_le_bytes(v) <= x) % 2 == 1
}

const CELLS: u16 = 1 << 14;
const LAT_LIMIT: f64 = 85.0511287798066;
const PPD: f64 = 12000.;
const STEP: f64 = 1. / PPD;
const MAX_CELLS: usize = 512;
const MAX_BYTES: usize = 8 << 20;
type Key = (u16, u16);

#[derive(Clone, Copy, Debug)]
struct Bounds {
    west: f64,
    east: f64,
    south: f64,
    north: f64,
}

fn latitude(row: u16) -> f64 {
    libm::atan(libm::sinh(
        std::f64::consts::PI * (1. - 2. * f64::from(row) / f64::from(CELLS)),
    ))
    .to_degrees()
}

impl Bounds {
    fn new((x, y): Key) -> Self {
        let lon = |n| f64::from(n) / f64::from(CELLS) * 360. - 180.;
        Self {
            west: lon(x),
            east: lon(x + 1),
            south: latitude(y + 1),
            north: latitude(y),
        }
    }

    fn contains(&self, lat: f64, lon: f64) -> bool {
        self.west <= lon && lon < self.east && self.south <= lat && lat < self.north
    }

    // Correct projection rounding and choose the northern cell at an
    // exact latitude edge. The raster source uses south-inclusive boxes.
    fn locate(lat: f64, lon: f64) -> Option<(Key, Self)> {
        if !lat.is_finite() || !(-180. ..180.).contains(&lon) || lat.abs() > LAT_LIMIT {
            return None;
        }
        let count = f64::from(CELLS);
        let x = ((lon / 360. + 0.5) * count) as u16;
        let y = ((0.5 - libm::asinh(libm::tan(lat.to_radians())) / std::f64::consts::TAU) * count)
            as u16;
        let mut key = (x.min(CELLS - 1), y.min(CELLS - 1));
        let bounds = Self::new(key);
        if bounds.contains(lat, lon) {
            return Some((key, bounds));
        }
        if lon < bounds.west {
            key.0 = key.0.checked_sub(1)?;
        }
        if lon >= bounds.east {
            key.0 += 1;
        }
        if lat < bounds.south {
            key.1 += 1;
        }
        if lat >= bounds.north {
            key.1 = key.1.checked_sub(1)?;
        }
        if key.0 >= CELLS || key.1 >= CELLS {
            return None;
        }
        let bounds = Self::new(key);
        bounds.contains(lat, lon).then_some((key, bounds))
    }
}

struct Raster {
    x0: f64,
    y0: f64,
    width: usize,
    pixels: Vec<u8>,
}

impl Raster {
    fn from_entry(bounds: Bounds, entry: npz::Entry) -> Option<Self> {
        let npz::Entry::Data {
            width,
            height,
            pixels,
            meta,
        } = entry
        else {
            // A persisted missing marker is a known empty cell. A missing
            // file instead makes the entire sample set incomplete.
            return Some(Self {
                x0: 0.,
                y0: 0.,
                width: 0,
                pixels: Vec::new(),
            });
        };
        let begin = |v: f64| (v * PPD + 1e-9).floor();
        let end = |v: f64| (v * PPD - 1e-9).ceil();
        let col = begin(bounds.west + 180.);
        let row = begin(90. - bounds.north);
        let x0 = col / PPD - 180.;
        let y0 = 90. - row / PPD;
        if meta["crs"] != "EPSG:4326"
            || meta["nodata"].as_f64()? != 0.
            || meta["x0"].as_f64()? != x0
            || meta["y0"].as_f64()? != y0
            || meta["dx"].as_f64()? != STEP
            || meta["dy"].as_f64()? != STEP
            || !meta["files"].as_array()?.iter().all(|v| v.is_string())
            || width as f64 != end(bounds.east + 180.) - col
            || height as f64 != end(90. - bounds.south) - row
        {
            return None;
        }
        Some(Self {
            x0,
            y0,
            width,
            pixels,
        })
    }

    fn sample(&self, lat: f64, lon: f64) -> u8 {
        if self.width == 0 {
            return 0;
        }
        // Preserve division and floor ordering at exact pixel edges.
        let col = ((lon - self.x0) / STEP).floor();
        let row = ((self.y0 - lat) / STEP).floor();
        if !(0. ..self.width as f64).contains(&col)
            || !(0. ..(self.pixels.len() / self.width) as f64).contains(&row)
        {
            return 0;
        }
        self.pixels[row as usize * self.width + col as usize]
    }
}

fn read(root: &Path, key: Key, bounds: Bounds) -> Option<Raster> {
    let mut path = root.to_path_buf();
    for part in [
        "mapdata",
        "v2",
        "worldcover",
        "v200-2021",
        "landcover",
        "14",
        &key.0.to_string(),
    ] {
        path.push(part);
        if !fs::symlink_metadata(&path).ok()?.is_dir() {
            return None;
        }
    }
    path.push(format!("{}.npz", key.1));
    let info = fs::symlink_metadata(&path).ok()?;
    if !info.is_file() || info.len() > npz::MAX_FILE as u64 {
        return None;
    }
    let mut bytes = Vec::with_capacity(info.len() as usize);
    File::open(path)
        .ok()?
        .take(npz::MAX_FILE as u64 + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    Raster::from_entry(bounds, npz::decode(&bytes)?)
}

struct Cell {
    bounds: Bounds,
    raster: Option<Raster>,
}

/// The caller supplies the trusted cache root. Coordinates already include
/// any surface warp. One job reuses each touched cell, including misses.
pub struct Sampler<'a> {
    root: &'a Path,
    keys: BTreeMap<Key, usize>,
    cells: Vec<Cell>,
    last: usize,
    bytes: usize,
    complete: bool,
}

impl<'a> Sampler<'a> {
    pub fn new(root: &'a Path) -> Self {
        Self {
            root,
            keys: BTreeMap::new(),
            cells: Vec::new(),
            last: 0,
            bytes: 0,
            complete: true,
        }
    }
    pub fn complete(&self) -> bool {
        self.complete
    }

    pub fn sample(&mut self, lat: f64, lon: f64) -> u8 {
        if lat.is_finite() && lat.abs() > LAT_LIMIT {
            return 70;
        }
        if !self
            .cells
            .get(self.last)
            .is_some_and(|cell| cell.bounds.contains(lat, lon))
        {
            let Some((key, bounds)) = Bounds::locate(lat, lon) else {
                return 0;
            };
            self.last = if let Some(&i) = self.keys.get(&key) {
                i
            } else {
                if self.cells.len() >= MAX_CELLS {
                    self.complete = false;
                    return 0;
                }
                let raster = read(self.root, key, bounds)
                    .filter(|r| self.bytes + r.pixels.capacity() <= MAX_BYTES);
                if let Some(data) = &raster {
                    self.bytes += data.pixels.capacity();
                } else {
                    self.complete = false;
                }
                let i = self.cells.len();
                self.cells.push(Cell { bounds, raster });
                self.keys.insert(key, i);
                i
            };
        }
        self.cells[self.last]
            .raster
            .as_ref()
            .map_or(0, |r| r.sample(lat, lon))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn arid_lookup_keeps_the_original_sea_pixels() {
        assert!(!dry(38.25, -0.05));
        assert!(!dry(38.35, 0.05));
        assert!(dry(24.0, 15.0));
        assert!(dry(24.0, -345.0));
        assert!(!dry(0., 0.));
    }

    #[test]
    fn exact_boundaries_include_south_and_west_edges() {
        for &key in &[
            (8192, 8191),
            (0, 0),
            (16383, 16383),
            (15974, 10363),
            (8328, 8055),
        ] {
            let b = Bounds::new(key);
            assert_eq!(Bounds::locate(b.south, b.west).unwrap().0, key);
            assert_eq!(
                Bounds::locate(b.north.next_down(), b.east.next_down())
                    .unwrap()
                    .0,
                key
            );
            assert!(!b.contains(b.north, b.west));
            assert!(!b.contains(b.south, b.east));
        }
        assert!(Bounds::locate(0., 180.).is_none());
        assert!(Bounds::locate(f64::NAN, 0.).is_none());
    }

    #[test]
    fn raster_checks_window_geometry_and_pixel_direction() {
        let b = Bounds::new((8192, 8191));
        let top = 90. - (90. * PPD - 264.) / PPD;
        let grid = |x0| npz::Entry::Data {
            width: 264,
            height: 264,
            pixels: (0..264 * 264).map(|i| (i % 251) as u8).collect(),
            meta: json!({"crs":"EPSG:4326","x0":x0,"y0":top,"dx":STEP,"dy":STEP,"nodata":0,"files":["N00E000"]}),
        };
        let raster = Raster::from_entry(b, grid(0.)).unwrap();
        assert_eq!(raster.sample(top - STEP * 1.5, STEP * 2.5), 15);
        assert_eq!(raster.sample(top + STEP, STEP * 2.), 0);
        assert_eq!(raster.sample(top - STEP, -STEP), 0);
        assert!(Raster::from_entry(b, grid(STEP)).is_none());
        assert!(Raster::from_entry(b, npz::Entry::Missing)
            .unwrap()
            .pixels
            .is_empty());
    }

    #[test]
    fn missing_files_are_incomplete_and_repeated_points_share_one_lookup() {
        let mut source = Sampler::new(Path::new("missing-worldcover"));
        assert_eq!(source.sample(86., -42.), 70);
        assert!(source.complete());
        for _ in 0..4 {
            assert_eq!(source.sample(0., 0.), 0);
        }
        assert_eq!(source.cells.len(), 1);
        assert!(!source.complete());
    }
}
