//! Sample previously decoded elevation tiles without allocating longitude,
//! latitude, pixel or elevation arrays for every block. The owner supplies
//! immutable tiles and keeps them resident for the duration of this job.
use super::{lattice::Lattice, params, relief, Grid, Quantizer};
use crate::geodesy::Frame;
use std::collections::BTreeMap;

#[inline]
pub fn pixel_x(lon: f64, width: f64, first: f64) -> f64 {
    let f = (lon / 360. + 0.5) * width;
    f - width * ((f - first) / width).round_ties_even() - 0.5
}

#[inline]
pub fn pixel_y(lat: f64, width: f64) -> f64 {
    (0.5 - libm::asinh(libm::tan(lat.to_radians())) / std::f64::consts::TAU) * width - 0.5
}

#[inline]
pub fn blend([a, b, c, d]: [f64; 4], x: f64, y: f64) -> f64 {
    (a * (1. - x) + b * x) * (1. - y) + (c * (1. - x) + d * x) * y
}

const SIDE: usize = 512;
// Dem.sample's normal provider limits. Subgroups rebase their pixel
// coordinates around their own first point, including at the dateline.
const MAX_TILES: i64 = 1024;
const SPARSE_MIN: i64 = 16;
const SPARSE_RATIO: i64 = 4;
const SPARSE_GROUP: i64 = 2;
const PIXEL_LIMIT: f64 = 9007199254740992.; // 2^53
const LADDER: [f64; 7] = [
    1. / 1024.,
    1. / 512.,
    1. / 256.,
    1. / 128.,
    1. / 64.,
    1. / 32.,
    1. / 16.,
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    InvalidGrid,
    InvalidTile,
    Missing { zoom: u32, x: i64, y: i64 },
    Polar,
    NonFinite,
    Cancelled,
}

/// Immutable backing storage for a single provider tile. Resolve only
/// when a sample actually reads it. Concurrent blocks may share a source.
pub trait TileSource: Sync {
    fn heights(&self) -> Option<&[f32]>;
}

enum Entry<'a> {
    Ready(&'a [f32]),
    Source(&'a dyn TileSource),
}

type CurrentTile<'a> = Option<((i64, i64), &'a [f32])>;

struct Pixel {
    index: usize,
    x: f64,
    y: f64,
}

impl Pixel {
    fn group(&self, side: i64) -> (i64, i64) {
        let span = SIDE as i64 * side;
        (
            (self.x.floor() as i64).div_euclid(span),
            (self.y.floor() as i64).div_euclid(span),
        )
    }
}

struct Stencil {
    index: usize,
    ix: i64,
    iy: i64,
    wx: f64,
    wy: f64,
}

/// A projected batch for providers that must admit tiles before any I/O.
/// Preserve the exact subgroup-local weights used for already resident tiles.
pub struct PointPlan {
    zoom: u32,
    samples: Vec<Stencil>,
}

impl PointPlan {
    /// All interpolation neighbours, including zero-weight corners. Adjacent
    /// points can share tile keys; the provider budgets distinct keys.
    pub fn cells(&self) -> impl Iterator<Item = (i64, i64)> + '_ {
        let count = 1_i64 << self.zoom;
        let tiles = |i: i64| i.div_euclid(SIDE as i64)..=(i + 1).div_euclid(SIDE as i64);
        self.samples.iter().flat_map(move |p| {
            tiles(p.iy).flat_map(move |y| tiles(p.ix).map(move |x| (x.rem_euclid(count), y)))
        })
    }

    pub fn sample(&self, tiles: &Tiles<'_>, cancel: impl Fn() -> bool) -> Result<Vec<f64>, Error> {
        if self.zoom != tiles.zoom {
            return Err(Error::InvalidGrid);
        }
        let mut values = vec![0.; self.samples.len()];
        let mut current = None;
        for p in &self.samples {
            if cancel() {
                return Err(Error::Cancelled);
            }
            values[p.index] = tiles.height(&mut current, p.ix, p.iy, p.wx, p.wy)?;
        }
        Ok(values)
    }
}

pub struct Tiles<'a> {
    zoom: u32,
    count: i64,
    data: BTreeMap<(i64, i64), Entry<'a>>,
}

impl<'a> Tiles<'a> {
    pub fn new(zoom: u32) -> Result<Self, Error> {
        if zoom > 30 {
            return Err(Error::InvalidTile);
        }
        Ok(Self {
            zoom,
            count: 1 << zoom,
            data: BTreeMap::new(),
        })
    }

    pub fn insert(&mut self, x: i64, y: i64, pixels: &'a [f32]) -> Result<(), Error> {
        if pixels.len() != SIDE * SIDE {
            return Err(Error::InvalidTile);
        }
        self.store(x, y, Entry::Ready(pixels))
    }

    pub fn insert_source(
        &mut self,
        x: i64,
        y: i64,
        source: &'a dyn TileSource,
    ) -> Result<(), Error> {
        self.store(x, y, Entry::Source(source))
    }

    fn store(&mut self, x: i64, y: i64, entry: Entry<'a>) -> Result<(), Error> {
        if !(0..self.count).contains(&x) || !(0..self.count).contains(&y) {
            return Err(Error::InvalidTile);
        }
        self.data.insert((x, y), entry);
        Ok(())
    }

    fn tile(&self, x: i64, y: i64) -> Result<&[f32], Error> {
        let x = x.rem_euclid(self.count);
        let missing = Error::Missing {
            zoom: self.zoom,
            x,
            y,
        };
        match self.data.get(&(x, y)).ok_or(missing)? {
            Entry::Ready(tile) => Ok(tile),
            Entry::Source(source) => {
                let values = source.heights().ok_or(missing)?;
                if values.len() != SIDE * SIDE {
                    return Err(Error::InvalidTile);
                }
                Ok(values)
            }
        }
    }

    /// Raw heights at paired latitude/longitude coordinates, in input
    /// order. The caller sets its batch limit (512 for a ground request).
    /// Requires finite coordinates, |latitude| < 84.9 and exact pixel
    /// indices below 2^53. Missing or polar tiles need a provider retry.
    /// Nonfinite heights in present tiles propagate only to points using
    /// those pixels. No full mosaic or per-point heap allocations.
    pub fn points(
        &self,
        lat: &[f64],
        lon: &[f64],
        cancel: impl Fn() -> bool,
    ) -> Result<Vec<f64>, Error> {
        let mut values = vec![0.; lat.len().min(lon.len())];
        let mut current = None;
        self.project(lat, lon, &cancel, &mut |p| {
            values[p.index] = self.height(&mut current, p.ix, p.iy, p.wx, p.wy)?;
            Ok(())
        })?;
        Ok(values)
    }

    /// Project once, without consulting tile data. The caller limits the
    /// batch size before allocating its window (512 for a ground query).
    pub fn plan_points(
        &self,
        lat: &[f64],
        lon: &[f64],
        cancel: impl Fn() -> bool,
    ) -> Result<PointPlan, Error> {
        let mut samples = Vec::with_capacity(lat.len().min(lon.len()));
        self.project(lat, lon, &cancel, &mut |p| {
            samples.push(p);
            Ok(())
        })?;
        Ok(PointPlan {
            zoom: self.zoom,
            samples,
        })
    }

    fn project(
        &self,
        lat: &[f64],
        lon: &[f64],
        cancel: &impl Fn() -> bool,
        visit: &mut impl FnMut(Stencil) -> Result<(), Error>,
    ) -> Result<(), Error> {
        if lat.len() != lon.len() {
            return Err(Error::InvalidGrid);
        }
        if lat.is_empty() {
            return Ok(());
        }
        let width = (self.count * SIDE as i64) as f64;
        let mut batch = Vec::with_capacity(lat.len());
        for (index, (&la, &lo)) in lat.iter().zip(lon).enumerate() {
            if cancel() {
                return Err(Error::Cancelled);
            }
            if !la.is_finite() || !lo.is_finite() {
                return Err(Error::NonFinite);
            }
            if la.abs() >= 84.9 {
                return Err(Error::Polar);
            }
            batch.push(Pixel {
                index,
                x: 0.,
                y: pixel_y(la, width),
            });
        }
        self.sample_group(&mut batch, lon, visit, cancel, 0)
    }

    fn sample_group(
        &self,
        batch: &mut [Pixel],
        lon: &[f64],
        visit: &mut impl FnMut(Stencil) -> Result<(), Error>,
        cancel: &impl Fn() -> bool,
        depth: u32,
    ) -> Result<(), Error> {
        let width = (self.count * SIDE as i64) as f64;
        let first = (lon[batch[0].index] / 360. + 0.5) * width;
        let (mut left, mut top, mut right, mut bottom) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
        for point in batch.iter_mut() {
            point.x = pixel_x(lon[point.index], width, first);
            if !point.x.is_finite() || point.x.abs() >= PIXEL_LIMIT {
                return Err(Error::InvalidGrid);
            }
            let (x, y) = (point.x.floor() as i64, point.y.floor() as i64);
            left = left.min(x.div_euclid(SIDE as i64));
            top = top.min(y.div_euclid(SIDE as i64));
            right = right.max((x + 1).div_euclid(SIDE as i64));
            bottom = bottom.max((y + 1).div_euclid(SIDE as i64));
        }
        let (nx, ny) = (right - left + 1, bottom - top + 1);
        let cells = nx.saturating_mul(ny);
        let group = if cells > MAX_TILES {
            Some(MAX_TILES.isqrt() - 1)
        } else if cells > SPARSE_MIN {
            let mut seen = [false; MAX_TILES as usize];
            let mut distinct = 0;
            for point in batch.iter() {
                let (tx, ty) = point.group(1);
                let slot = ((tx - left) * ny + (ty - top)) as usize;
                if !seen[slot] {
                    seen[slot] = true;
                    distinct += 1;
                    if distinct * SPARSE_RATIO >= cells {
                        break;
                    }
                }
            }
            (distinct * SPARSE_RATIO < cells).then_some(SPARSE_GROUP)
        } else {
            None
        };
        if let Some(side) = group {
            if depth >= 64 {
                return Err(Error::InvalidGrid);
            }
            batch.sort_unstable_by_key(|p| (p.group(side), p.index));
            for sub in batch.chunk_by_mut(|a, b| a.group(side) == b.group(side)) {
                self.sample_group(sub, lon, visit, cancel, depth + 1)?;
            }
            return Ok(());
        }
        // Local subtraction before interpolation matters for the low
        // bits when a negative column wraps into a positive mosaic.
        let (ox, oy) = (left * SIDE as i64, top * SIDE as i64);
        for point in batch {
            if cancel() {
                return Err(Error::Cancelled);
            }
            let (x, y) = (point.x - ox as f64, point.y - oy as f64);
            let ix = (x.floor() as i64).clamp(0, nx * SIDE as i64 - 2);
            let iy = (y.floor() as i64).clamp(0, ny * SIDE as i64 - 2);
            visit(Stencil {
                index: point.index,
                ix: ix + ox,
                iy: iy + oy,
                wx: (x - ix as f64).clamp(0., 1.),
                wy: (y - iy as f64).clamp(0., 1.),
            })?;
        }
        Ok(())
    }

    #[inline]
    fn height<'t>(
        &'t self,
        current: &mut CurrentTile<'t>,
        ix: i64,
        iy: i64,
        wx: f64,
        wy: f64,
    ) -> Result<f64, Error> {
        let (tx, ty) = (ix.div_euclid(SIDE as i64), iy.div_euclid(SIDE as i64));
        let (col, row) = (
            ix.rem_euclid(SIDE as i64) as usize,
            iy.rem_euclid(SIDE as i64) as usize,
        );
        let tile = match *current {
            Some((key, values)) if key == (tx, ty) => values,
            _ => {
                let values = self.tile(tx, ty)?;
                *current = Some(((tx, ty), values));
                values
            }
        };
        let i = row * SIDE + col;
        let corners = if col + 1 < SIDE && row + 1 < SIDE {
            [tile[i], tile[i + 1], tile[i + SIDE], tile[i + SIDE + 1]]
        } else {
            // All four corners count, even when a weight is zero.
            let at = |j: usize, k: usize| -> Result<f32, Error> {
                let other = self.tile(tx + (j / SIDE) as i64, ty + (k / SIDE) as i64)?;
                Ok(other[k % SIDE * SIDE + j % SIDE])
            };
            [
                tile[i],
                at(col + 1, row)?,
                at(col, row + 1)?,
                at(col + 1, row + 1)?,
            ]
        };
        Ok(blend(corners.map(f64::from), wx, wy))
    }

    fn rows(
        &self,
        frame: &Frame,
        xs: &[f64],
        ys: &[f64],
        cancel: &impl Fn() -> bool,
    ) -> Result<Vec<f64>, Error> {
        let mut up = Vec::with_capacity(xs.len() * ys.len());
        let width = (self.count * SIDE as i64) as f64;
        let mut first = None;
        let mut current = None;
        for &north in ys {
            if cancel() {
                return Err(Error::Cancelled);
            }
            for &east in xs {
                let (lat, lon) = frame.coordinates(east, north);
                if !lat.is_finite() || !lon.is_finite() {
                    return Err(Error::NonFinite);
                }
                // Let the host retry with its polar provider or fetch missing tiles.
                // A partial grid must never appear as genuine zero elevation.
                if lat.abs() >= 84.9 {
                    return Err(Error::Polar);
                }
                let x = pixel_x(
                    lon,
                    width,
                    *first.get_or_insert_with(|| (lon / 360. + 0.5) * width),
                );
                let y = pixel_y(lat, width);
                let (ix, iy) = (x.floor() as i64, y.floor() as i64);
                let height = self.height(&mut current, ix, iy, x - ix as f64, y - iy as f64)?;
                let z = frame.up(lat, lon, height);
                if !z.is_finite() {
                    return Err(Error::NonFinite);
                }
                up.push(z);
            }
        }
        Ok(up)
    }

    /// 30 km anchor survey on the coarser z10 layer.
    pub fn survey(
        &self,
        frame: &Frame,
        block_m: f64,
        cancel: impl Fn() -> bool,
    ) -> Result<f64, Error> {
        if self.zoom != 10 || !block_m.is_finite() || block_m <= 0. {
            return Err(Error::InvalidGrid);
        }
        let axis: [f64; 241] = std::array::from_fn(|i| i as f64 * 125. - 15000.);
        let heights = self.rows(frame, &axis, &axis, &cancel)?;
        let k = ((block_m / 125. + 1e-9).floor() + 1.).clamp(2., 241.) as usize;
        let p = relief::percentile(241, 241, k, 95., |y, x| heights[y * 241 + x])
            .map_err(|_| Error::InvalidGrid)?;
        Ok(LADDER
            .into_iter()
            .find(|&q| p + 8. + 8. <= 65534. * q)
            .unwrap_or(LADDER[6]))
    }

    /// A raw, ungraded physics block in south-to-north order.
    pub fn block(
        &self,
        frame: &Frame,
        center: (f64, f64),
        square: f64,
        size: usize,
        q: f64,
        cancel: impl Fn() -> bool,
    ) -> Result<Block, Error> {
        if !(2..=2048).contains(&size) || !matches!(square, 1. | 2.) || !LADDER.contains(&q) {
            return Err(Error::InvalidGrid);
        }
        let grid = Lattice::new(square, 1).ok_or(Error::InvalidGrid)?;
        let axis = |c: f64| {
            grid.first(c, size)
                .and_then(|start| grid.axis(start, size))
                .map_err(|_| Error::InvalidGrid)
        };
        let values = self.rows(frame, &axis(center.0)?, &axis(center.1)?, &cancel)?;
        let lo = values.iter().copied().fold(f64::INFINITY, f64::min);
        let hi = values.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let (q, base, max_height) =
            params(lo, hi, q, &LADDER, 8., 8.).map_err(|_| Error::NonFinite)?;
        let quantizer = Quantizer::new(q, base);
        let samples = values.into_iter().map(|u| quantizer.sample(u)).collect();
        Ok(Block {
            size,
            q,
            base,
            max_height,
            lo,
            hi,
            samples,
        })
    }
}

pub struct Block {
    size: usize,
    pub q: f64,
    pub base: f64,
    pub max_height: f64,
    pub lo: f64,
    pub hi: f64,
    samples: Vec<u16>,
}

impl Block {
    pub fn samples(&self) -> &[u16] {
        &self.samples
    }
}

impl Grid<u16> for &Block {
    fn shape(&self) -> (usize, usize) {
        (self.size, self.size)
    }
    fn at(&self, y: usize, x: usize) -> u16 {
        self.samples[y * self.size + x]
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::terrain::Terrain;
    use std::cell::Cell;

    #[test]
    fn paired_points_interpolate_across_dateline_and_equator() {
        let data = [0., 20., 10., 30.].map(|v| vec![v; SIDE * SIDE]);
        let mut tiles = Tiles::new(10).unwrap();
        for (i, pixels) in data.iter().enumerate() {
            tiles
                .insert([1023, 0][i % 2], 511 + (i / 2) as i64, pixels)
                .unwrap();
        }
        let quarter = 360. / (524288. * 4.);
        let lon = [180., -180., 180. - quarter, -180. + quarter, 540.];
        assert_eq!(
            tiles.points(&[0.; 5], &lon, || false).unwrap(),
            [15., 15., 10., 20., 15.]
        );
    }

    #[test]
    fn sparse_and_oversize_groups_reanchor_without_reordering_points() {
        let data = [1., 21., 700.].map(|v| vec![v; SIDE * SIDE]);
        for zoom in [10, 15] {
            let mut tiles = Tiles::new(zoom).unwrap();
            let n = 1 << zoom;
            for y in [n / 2 - 1, n / 2] {
                tiles.insert(n - 1, y, &data[0]).unwrap();
                tiles.insert(0, y, &data[1]).unwrap();
                tiles.insert(n * 5 / 8 - 1, y, &data[2]).unwrap();
                tiles.insert(n * 5 / 8, y, &data[2]).unwrap();
            }
            // Unwrapping with the distant first point changes low bits.
            let near = -179.9999987654329;
            let isolated = tiles.points(&[0.], &[near], || false).unwrap()[0];
            assert!(isolated > 11. && isolated < 21.);
            let lon = [45., near, 45., -180.];
            let direct = tiles.points(&[0.; 4], &lon, || false).unwrap();
            assert_eq!(direct, [700., isolated, 700., 11.]);
            let plan = tiles.plan_points(&[0.; 4], &lon, || false).unwrap();
            let cells = plan.cells().collect::<std::collections::BTreeSet<_>>();
            assert_eq!(cells, tiles.data.keys().copied().collect());
            assert_eq!(plan.sample(&tiles, || false).unwrap(), direct);
            assert_eq!(plan.sample(&tiles, || true), Err(Error::Cancelled));
            let wrong = Tiles::new(zoom - 1).unwrap();
            assert_eq!(plan.sample(&wrong, || false), Err(Error::InvalidGrid));
        }
    }

    #[test]
    fn point_nodata_stays_local_but_missing_neighbors_require_retry() {
        let mut pixels = vec![3.; SIDE * SIDE];
        pixels[255 * SIDE + 256] = f32::NAN;
        let mut tiles = Tiles::new(0).unwrap();
        tiles.insert(0, 0, &pixels).unwrap();
        let values = tiles.points(&[0., 0.], &[0., 90.], || false).unwrap();
        assert!(values[0].is_nan());
        assert_eq!(values[1], 3.);

        let mut tiles = Tiles::new(1).unwrap();
        tiles.insert(0, 0, &pixels).unwrap();
        let last_center = (511.5 / 1024. - 0.5) * 360.;
        assert_eq!(
            tiles.points(&[10.], &[last_center], || false),
            Err(Error::Missing {
                zoom: 1,
                x: 1,
                y: 0
            })
        );
    }

    #[test]
    fn points_validate_before_reading_tiles() {
        let tiles = Tiles::new(10).unwrap();
        assert_eq!(tiles.points(&[], &[], || false), Ok(Vec::new()));
        assert_eq!(tiles.points(&[], &[0.], || false), Err(Error::InvalidGrid));
        assert_eq!(
            tiles.points(&[0.], &[f64::INFINITY], || false),
            Err(Error::NonFinite)
        );
        assert_eq!(
            tiles.points(&[0.], &[1e30], || false),
            Err(Error::InvalidGrid)
        );
        assert_eq!(tiles.points(&[-84.9], &[0.], || false), Err(Error::Polar));
        assert_eq!(tiles.points(&[0.], &[0.], || true), Err(Error::Cancelled));
    }

    #[test]
    fn dateline_block_matches_dev_pixels_and_terrain_rows() {
        // Four constant 512² DEM tiles meet on the equator at 180 degrees.
        // The z15 fixture crosses both seams within the four central pixels.
        let data = [0., 20., 10., 30.].map(|v| vec![v; SIDE * SIDE]);
        let mut tiles = Tiles::new(15).unwrap();
        for (i, pixels) in data.iter().enumerate() {
            tiles
                .insert([32767, 0][i % 2], 16383 + (i / 2) as i64, pixels)
                .unwrap();
        }
        let f = Frame::new(0., 180., 0.);
        let b = tiles
            .block(&f, (0., 0.), 1., 4, 1. / 1024., || false)
            .unwrap();
        let want: [u16; 16] = [
            18432, 20098, 28672, 37246, 17628, 19294, 27868, 36442, 13312, 14978, 23552, 32126,
            8996, 10662, 19236, 27810,
        ];
        assert_eq!(b.samples(), want);
        assert_eq!((b.q, b.base, b.max_height), (1. / 1024., -8., 64.));
        let mut bytes = Vec::new();
        Terrain::new(&b, None::<[[u8; 1]; 1]>, &["earth".to_string()], None)
            .unwrap()
            .write(&mut bytes)
            .unwrap();
        for step in [1, 2, 3, 16, -1] {
            let direct = crate::terrain::read::resident(&b, step).unwrap();
            let file = crate::terrain::read::sample(
                std::io::Cursor::new(&bytes),
                bytes.len(),
                b.base,
                b.max_height,
                step,
            )
            .unwrap();
            assert_eq!(direct.indices, file.indices);
            assert_eq!(direct.heights, file.heights);
        }
        assert_eq!(&bytes[5..37], want.map(u16::to_le_bytes).as_flattened());
    }

    #[test]
    fn missing_polar_or_cancelled_input_cannot_publish_partial_heights() {
        let mut tiles = Tiles::new(10).unwrap();
        let frame = Frame::new(0., 0., 0.);
        assert!(matches!(
            tiles.survey(&frame, 1024., || false),
            Err(Error::Missing { zoom: 10, .. })
        ));
        assert_eq!(
            tiles.survey(&Frame::new(89., 0., 0.), 1024., || false),
            Err(Error::Polar)
        );
        assert_eq!(tiles.insert(1, 1, &[]), Err(Error::InvalidTile));
        let level = vec![100.; SIDE * SIDE];
        for x in 511..=512 {
            for y in 511..=512 {
                tiles.insert(x, y, &level).unwrap()
            }
        }
        let rows = Cell::new(0);
        let block = tiles.block(&frame, (0., 0.), 1., 128, 1. / 1024., || {
            rows.set(rows.get() + 1);
            rows.get() > 3
        });
        assert!(matches!(block, Err(Error::Cancelled)));
        assert_eq!(rows.get(), 4);
        assert_eq!(tiles.survey(&frame, 1024., || false), Ok(1. / 1024.));
        assert!(matches!(
            tiles.block(&frame, (0.1, 0.), 1., 128, 1. / 1024., || false),
            Err(Error::InvalidGrid)
        ));
        let missing = vec![f32::NAN; SIDE * SIDE];
        tiles.insert(511, 511, &missing).unwrap();
        assert_eq!(tiles.survey(&frame, 1024., || false), Err(Error::NonFinite));
    }
}
