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

pub struct Tiles<'a> {
    zoom: u32,
    count: i64,
    data: BTreeMap<(i64, i64), &'a [f32]>,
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
        if pixels.len() != SIDE * SIDE
            || !(0..self.count).contains(&x)
            || !(0..self.count).contains(&y)
        {
            return Err(Error::InvalidTile);
        }
        self.data.insert((x, y), pixels);
        Ok(())
    }

    fn tile(&self, x: i64, y: i64) -> Result<&'a [f32], Error> {
        let x = x.rem_euclid(self.count);
        self.data.get(&(x, y)).copied().ok_or(Error::Missing {
            zoom: self.zoom,
            x,
            y,
        })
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
                let (tx, ty) = (ix.div_euclid(SIDE as i64), iy.div_euclid(SIDE as i64));
                let (col, row) = (
                    ix.rem_euclid(SIDE as i64) as usize,
                    iy.rem_euclid(SIDE as i64) as usize,
                );
                let tile = match current {
                    Some((key, values)) if key == (tx, ty) => values,
                    _ => {
                        let values = self.tile(tx, ty)?;
                        current = Some(((tx, ty), values));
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
                let height = blend(corners.map(f64::from), x - ix as f64, y - iy as f64);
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
