//! Provisional roads need the original, unquantized terrain on both sides
//! of the centreline. Keep only the heights and two axes for this step.
use super::{block_lattice, params, Block, Error, Frame, Quantizer, Tiles, LADDER};
use crate::terrain::roads::{preview::Preview, Bounds};

type Adjustments = (usize, f64, usize);

/// Exact south-first DEM heights for one provisional block. No borrow of
/// the tile provider survives projection. Its decoded tiles can be released
/// before the road reader and smoothing scratch need memory.
pub struct RoadGrid {
    xs: Vec<f64>,
    ys: Vec<f64>,
    heights: Vec<f64>,
    area: Bounds,
    q: f64,
}

impl Tiles<'_> {
    /// Return the block and the number of adjusted samples, maximum change
    /// in metres and joined ends. Like block(), rows start in the south.
    #[allow(clippy::too_many_arguments)]
    pub fn preview_block(
        &self,
        frame: &Frame,
        center: (f64, f64),
        square: f64,
        size: usize,
        q: f64,
        preview: &Preview<'_>,
        cancel: impl Fn() -> bool,
    ) -> Result<(Block, Adjustments), Error> {
        if preview.is_empty() {
            return self
                .block(frame, center, square, size, q, cancel)
                .map(|block| (block, (0, 0., 0)));
        }
        let mut grid = self.road_grid(frame, center, square, size, q, &cancel)?;
        let changes = preview
            .flatten(frame, grid.area, &mut grid.heights, &grid.xs, &grid.ys)
            .map_err(|_| Error::InvalidGrid)?;
        let block = grid.finish(cancel, |_| {})?;
        Ok((block, changes))
    }

    pub fn road_grid(
        &self,
        frame: &Frame,
        center: (f64, f64),
        square: f64,
        size: usize,
        q: f64,
        cancel: impl Fn() -> bool,
    ) -> Result<RoadGrid, Error> {
        if cancel() {
            return Err(Error::Cancelled);
        }
        let mut grid = RoadGrid::new(center, square, size, q)?;
        let mut first = None;
        self.project_rows(
            frame,
            &grid.xs,
            &grid.ys,
            &cancel,
            |x| *first.get_or_insert(x),
            |lat, lon| include(&mut grid.area, lat, lon),
            |row| grid.heights.extend_from_slice(row),
        )?;
        Ok(grid)
    }

    /// Observe WorldCover on the original coordinates. Slope observers
    /// run later in finish, after any roads have adjusted the heights.
    #[allow(clippy::too_many_arguments)]
    pub fn cover_road_grid(
        &self,
        frame: &Frame,
        center: (f64, f64),
        square: f64,
        size: usize,
        q: f64,
        lanes: usize,
        cancel: impl Fn() -> bool + Sync,
        mut point: impl FnMut(f64, f64, f64, f64),
    ) -> Result<RoadGrid, Error> {
        if cancel() {
            return Err(Error::Cancelled);
        }
        let mut grid = RoadGrid::new(center, square, size, q)?;
        self.cover_rows(
            frame,
            &grid.xs,
            &grid.ys,
            lanes,
            cancel,
            |lat, lon, a, b| {
                include(&mut grid.area, lat, lon);
                point(lat, lon, a, b);
            },
            |row| grid.heights.extend_from_slice(row),
        )?;
        Ok(grid)
    }
}

fn include(area: &mut Bounds, lat: f64, lon: f64) {
    // Only DEM pixels are unwrapped. The dev road filter uses raw extrema.
    area.west = area.west.min(lon);
    area.east = area.east.max(lon);
    area.south = area.south.min(lat);
    area.north = area.north.max(lat);
}

impl RoadGrid {
    fn new(center: (f64, f64), square: f64, size: usize, q: f64) -> Result<Self, Error> {
        let (grid, (x, y)) = block_lattice(center, square, size, q)?;
        let axis = |start| grid.axis(start, size).map_err(|_| Error::InvalidGrid);
        Ok(Self {
            xs: axis(x)?,
            ys: axis(y)?,
            heights: Vec::with_capacity(size * size),
            q,
            area: Bounds {
                west: f64::INFINITY,
                east: f64::NEG_INFINITY,
                south: f64::INFINITY,
                north: f64::NEG_INFINITY,
            },
        })
    }

    pub fn bounds(&self) -> Bounds {
        self.area
    }
    pub fn axes(&self) -> (&[f64], &[f64]) {
        (&self.xs, &self.ys)
    }

    pub fn flatten(
        &mut self,
        roads: &[crate::terrain::roads::flatten::Road],
        policy: &crate::terrain::roads::policy::Policy,
    ) -> Result<Adjustments, &'static str> {
        crate::terrain::roads::flatten_grid(&mut self.heights, &self.xs, &self.ys, roads, policy)
    }

    pub fn finish(
        self,
        cancel: impl Fn() -> bool,
        mut observe: impl FnMut(&[f64]),
    ) -> Result<Block, Error> {
        let size = self.xs.len();
        let Self { heights, q, .. } = self;
        // Grading can move the minimum across an 8 m base boundary or
        // change the quantum. Select both from the adjusted heights.
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for row in heights.chunks_exact(size) {
            if cancel() {
                return Err(Error::Cancelled);
            }
            observe(row);
            for &z in row {
                if !z.is_finite() {
                    return Err(Error::NonFinite);
                }
                lo = lo.min(z);
                hi = hi.max(z);
            }
        }
        let (q, base, max_height) =
            params(lo, hi, q, &LADDER, 8., 8.).map_err(|_| Error::NonFinite)?;
        let quantizer = Quantizer::new(q, base);
        let mut samples = Vec::with_capacity(heights.len());
        for row in heights.chunks_exact(size) {
            if cancel() {
                return Err(Error::Cancelled);
            }
            samples.extend(row.iter().map(|&z| quantizer.sample(z)));
        }
        let block = Block {
            size,
            q,
            base,
            max_height,
            lo,
            hi,
            samples: samples.into(),
            chunks: Vec::new(),
        };
        Ok(block)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::terrain::{resident::SIDE, roads::policy::Spec};

    #[test]
    fn empty_preview_matches_the_original_block_at_the_dateline() {
        let data = [0., 20., 10., 30.].map(|z| vec![z; SIDE * SIDE]);
        let mut tiles = Tiles::new(10).unwrap();
        for (i, pixels) in data.iter().enumerate() {
            tiles
                .insert([1023, 0][i % 2], 511 + (i / 2) as i64, pixels)
                .unwrap();
        }
        let frame = Frame::new(0., 180., 0.);
        let raw = tiles
            .block(&frame, (0., 0.), 2., 16, LADDER[0], || false)
            .unwrap();
        let (block, changes) = tiles
            .preview_block(
                &frame,
                (0., 0.),
                2.,
                16,
                LADDER[0],
                &Preview::default(),
                || false,
            )
            .unwrap();
        assert_eq!(changes, (0, 0., 0));
        assert_eq!((block.q, block.base), (raw.q, raw.base));
        assert_eq!(block.samples(), raw.samples());
    }

    #[test]
    fn flatten_uses_projected_samples_before_choosing_block_parameters() {
        // A step crosses an east-west road. An offset block and a coarse
        // minimum quantum expose axis or premature rounding mistakes.
        let data = [95.15, 98.75].map(|z| vec![z; SIDE * SIDE]);
        let mut tiles = Tiles::new(15).unwrap();
        for x in [16383, 16384] {
            tiles.insert(x, 16383, &data[0]).unwrap();
            tiles.insert(x, 16384, &data[1]).unwrap();
        }
        let frame = Frame::new(0., 0., 0.);
        let spec = Spec::new("service", "paved", 6., false);
        let rings = [&[[-0.0005, 0.], [0.0005, 0.]][..]];
        let mut preview = Preview::default();
        preview.push("road", &rings, &[], &spec).unwrap();
        let center = (4., -2.);
        let q = LADDER[6];
        let mut heights = Vec::new();
        let raw = tiles
            .block_rows(
                &frame,
                center,
                1.,
                32,
                q,
                || false,
                |_, _| {},
                |row| heights.extend_from_slice(row),
            )
            .unwrap();
        let area = Bounds {
            west: -1.,
            east: 1.,
            south: -1.,
            north: 1.,
        };
        let xs: Vec<_> = (-12..20).map(f64::from).collect();
        let ys: Vec<_> = (-18..14).map(f64::from).collect();
        let expected = preview
            .flatten(&frame, area, &mut heights, &xs, &ys)
            .unwrap();
        assert!(expected.0 > 0);
        let (block, changes) = tiles
            .preview_block(&frame, center, 1., 32, q, &preview, || false)
            .unwrap();
        assert_eq!(changes, expected);
        // Deferred road loading sees all unquantized heights and observers
        // see the result of grading, in the same order as the file rows.
        let mut grid = tiles
            .road_grid(&frame, center, 1., 32, q, || false)
            .unwrap();
        assert_eq!(grid.axes(), (xs.as_slice(), ys.as_slice()));
        let roads = preview.corridors(&frame, grid.bounds());
        assert_eq!(grid.flatten(&roads, &Default::default()).unwrap(), expected);
        let mut observed = Vec::new();
        let graded = grid
            .finish(|| false, |row| observed.extend_from_slice(row))
            .unwrap();
        assert_eq!(observed, heights);
        assert_eq!(graded.samples(), block.samples());
        assert_ne!(raw.samples(), block.samples());
        let lo = heights.iter().copied().reduce(f64::min).unwrap();
        let hi = heights.iter().copied().reduce(f64::max).unwrap();
        assert_eq!((block.lo, block.hi), (lo, hi));
        assert_eq!(
            (block.q, block.base, block.max_height),
            params(lo, hi, q, &LADDER, 8., 8.).unwrap()
        );
        let quantizer = Quantizer::new(block.q, block.base);
        assert!(block
            .samples()
            .iter()
            .copied()
            .eq(heights.into_iter().map(|z| quantizer.sample(z))));
        assert!(matches!(
            tiles.preview_block(&frame, center, 1., 32, q, &preview, || true),
            Err(Error::Cancelled)
        ));
        assert!(matches!(
            Tiles::new(15)
                .unwrap()
                .preview_block(&frame, center, 1., 32, q, &preview, || false),
            Err(Error::Missing { .. })
        ));
    }

    #[test]
    fn unpainted_and_warped_road_grids_match_after_provider_release() {
        let frame = Frame::new(1.0, 180., 0.);
        let pixels: Vec<f32> = (0..SIDE * SIDE).map(|i| ((i * 197) % 519) as f32).collect();
        let mut tiles = Tiles::new(10).unwrap();
        for x in [1023, 0] {
            for y in 508..=510 {
                tiles.insert(x, y, &pixels).unwrap();
            }
        }
        let mut points = Vec::new();
        let mut before = Vec::new();
        let reference = tiles
            .cover_block(
                &frame,
                (0., 0.),
                1.,
                256,
                LADDER[0],
                1,
                || false,
                |a, b, c, d| points.push([a, b, c, d].map(f64::to_bits)),
                |r| before.extend(r.iter().map(|h| h.to_bits())),
            )
            .unwrap();
        for lanes in [1, 2, 3] {
            let mut seen = 0;
            let grid = tiles
                .cover_road_grid(
                    &frame,
                    (0., 0.),
                    1.,
                    256,
                    LADDER[0],
                    lanes,
                    || false,
                    |a, b, c, d| {
                        assert_eq!([a, b, c, d].map(f64::to_bits), points[seen]);
                        seen += 1;
                    },
                )
                .unwrap();
            assert_eq!(seen, points.len());
            assert!(grid.bounds().west < -179. && grid.bounds().east > 179.);
            let mut after = Vec::new();
            let actual = grid
                .finish(|| false, |r| after.extend(r.iter().map(|h| h.to_bits())))
                .unwrap();
            assert_eq!(before, after);
            assert_eq!(actual.samples(), reference.samples());
        }
        let delayed = tiles
            .road_grid(&frame, (0., 0.), 1., 256, LADDER[0], || false)
            .unwrap();
        let cancelled = tiles
            .road_grid(&frame, (0., 0.), 1., 256, LADDER[0], || false)
            .unwrap();
        drop(tiles);
        drop(pixels);
        assert!(matches!(
            cancelled.finish(|| true, |_| panic!()),
            Err(Error::Cancelled)
        ));
        assert_eq!(
            delayed.finish(|| false, |_| {}).unwrap().samples(),
            reference.samples()
        );
    }
}
