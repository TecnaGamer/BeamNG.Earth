//! Provisional roads need the original, unquantized terrain on both sides
//! of the centreline. Keep only the heights and two axes for this step.
use super::{block_lattice, params, Block, Error, Frame, Quantizer, Tiles, LADDER};
use crate::terrain::roads::{preview::Preview, Bounds};

type Adjustments = (usize, f64, usize);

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
        let (grid, (x, y)) = block_lattice(center, square, size, q)?;
        if cancel() {
            return Err(Error::Cancelled);
        }
        let axis = |start| grid.axis(start, size).map_err(|_| Error::InvalidGrid);
        let (xs, ys) = (axis(x)?, axis(y)?);
        let mut heights = Vec::with_capacity(size * size);
        let mut first = None;
        let mut area = Bounds {
            west: f64::INFINITY,
            east: f64::NEG_INFINITY,
            south: f64::INFINITY,
            north: f64::NEG_INFINITY,
        };
        self.project_rows(
            frame,
            &xs,
            &ys,
            &cancel,
            |x| *first.get_or_insert(x),
            |lat, lon| {
                // The road filter uses raw extrema even for a block
                // straddling the dateline. Only DEM pixels are unwrapped.
                area.west = area.west.min(lon);
                area.east = area.east.max(lon);
                area.south = area.south.min(lat);
                area.north = area.north.max(lat);
            },
            |row| heights.extend_from_slice(row),
        )?;
        if cancel() {
            return Err(Error::Cancelled);
        }
        let changes = preview
            .flatten(frame, area, &mut heights, &xs, &ys)
            .map_err(|_| Error::InvalidGrid)?;

        // Grading can move the minimum across an 8 m base boundary or
        // change the quantum. Select both from the adjusted heights.
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for row in heights.chunks_exact(size) {
            if cancel() {
                return Err(Error::Cancelled);
            }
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
        Ok((block, changes))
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
}
