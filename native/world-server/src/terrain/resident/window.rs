//! Keep one aligned block of pre-quantization heights. A replacement
//! consumes the intersection and projects only the newly exposed chunks.
use super::{
    block_lattice, column, params, Block, Compact, Error, Frame, Key, Tiles, CHUNKS, LADDER, SIDE,
};
use std::mem::{size_of, take};
use std::sync::Arc;

#[derive(PartialEq)]
struct Layout {
    // Preserve signed zero, including the orientation at the dateline.
    origin: [u64; 3],
    rotation: [[u64; 3]; 3],
    zoom: u32,
    square: f64,
    size: usize,
}

/// Keep exact differences from the group minimum. A single fixed width
/// per chunk preserves constant-time row lookup, even in reverse order.
enum Packed {
    Original,
    Bytes(Vec<u8>),
    Nibbles(Vec<u8>),
}

impl Packed {
    fn compress(values: &mut Compact, side: usize) -> Self {
        if side < 32 || !values.wide.is_empty() || !values.upper.is_empty() {
            return Self::Original;
        }
        let largest = values.codes.iter().copied().max().unwrap_or_default();
        if largest > 255 {
            return Self::Original;
        }
        let codes = take(&mut values.codes);
        if largest <= 15 && side.is_multiple_of(2) {
            Self::Nibbles(
                codes
                    .as_chunks::<2>()
                    .0
                    .iter()
                    .map(|p| (p[0] | (p[1] << 4)) as u8)
                    .collect(),
            )
        } else {
            Self::Bytes(codes.iter().map(|&v| v as u8).collect())
        }
    }

    fn bytes(&self) -> usize {
        match self {
            Self::Original => 0,
            Self::Bytes(b) | Self::Nibbles(b) => b.capacity(),
        }
    }

    fn unpack(&self, start: usize, out: &mut [u16], original: &[u16]) {
        let n = out.len();
        match self {
            Self::Original => out.copy_from_slice(&original[start..start + n]),
            Self::Bytes(bytes) => {
                for (dest, &src) in out.iter_mut().zip(&bytes[start..start + n]) {
                    *dest = u16::from(src);
                }
            }
            Self::Nibbles(bytes) => {
                for (pair, &src) in out
                    .as_chunks_mut::<2>()
                    .0
                    .iter_mut()
                    .zip(&bytes[start / 2..(start + n) / 2])
                {
                    pair[0] = u16::from(src & 15);
                    pair[1] = u16::from(src >> 4);
                }
            }
        }
    }
}

pub(super) struct Chunk {
    packed: Packed,
    key: Key,
    first: f64,
    left: f64,
    right: f64,
    values: Compact,
    upper_rows: Vec<usize>,
}

impl Chunk {
    pub(super) fn decode(&self, y: usize, out: &mut [u16], q: f64, base: f64) {
        let n = out.len();
        let start = y * n;
        let data = &self.values;
        if !data.wide.is_empty() && start >= data.codes.len() {
            let offset = start - data.codes.len();
            let quantizer = super::Quantizer::new(q, base);
            for (v, z) in out.iter_mut().zip(&data.wide[offset..offset + n]) {
                *v = quantizer.sample(*z);
            }
            return;
        }
        let groups = n.div_ceil(super::GROUP);
        let highs = &data.upper[self.upper_rows[y]..self.upper_rows[y + 1]];
        self.packed.unpack(start, out, &data.codes);
        Compact::quantize_slice(
            out,
            highs,
            &data.groups[y * groups..(y + 1) * groups],
            q,
            base,
        );
    }

    fn compatible(&self, first: f64, width: f64) -> bool {
        // Subtracting a whole world before interpolation can change low
        // bits. Only reuse a changed reference when every column stays
        // unwrapped in both projections. An exact half rounds to even zero.
        let unwrapped = |at: f64| {
            (self.left - at).abs() <= width * 0.5 && (self.right - at).abs() <= width * 0.5
        };
        self.first == first || (unwrapped(self.first) && unwrapped(first))
    }
}

/// A single worker-owned snapshot. The caller must verify the backing
/// elevation tiles are unchanged before passing the window to another job.
#[derive(Default)]
pub struct Window {
    layout: Option<Layout>,
    chunks: Vec<Arc<Chunk>>,
    reused: usize,
}

impl Window {
    /// Heap storage retained between jobs, including unused vector capacity.
    pub fn bytes(&self) -> usize {
        fn allocation<T>(v: &Vec<T>) -> usize {
            v.capacity() * size_of::<T>()
        }
        allocation(&self.chunks)
            + self
                .chunks
                .iter()
                .map(|c| {
                    let v = &c.values;
                    size_of::<Chunk>()
                        + 2 * size_of::<usize>()
                        + allocation(&c.upper_rows)
                        + c.packed.bytes()
                        + allocation(&v.codes)
                        + allocation(&v.groups)
                        + allocation(&v.upper)
                        + allocation(&v.wide)
                })
                .sum::<usize>()
    }

    /// Number of chunks moved from the preceding block on the last success.
    pub fn reused(&self) -> usize {
        self.reused
    }
}

impl Tiles<'_> {
    /// Like block(), retaining one 8x8 window for an immutable source.
    /// A failed job may consume the old window. Never reuse after a source
    /// change, a missing dependency or a failed validation of tile identity.
    #[allow(clippy::too_many_arguments)]
    pub fn window_block(
        &self,
        frame: &Frame,
        center: (f64, f64),
        square: f64,
        size: usize,
        q: f64,
        window: &mut Window,
        cancel: impl Fn() -> bool,
    ) -> Result<Block, Error> {
        let (grid, start) = block_lattice(center, square, size, q)?;
        let Some(chunks) = grid
            .chunks(start, size)
            .filter(|_| size.is_multiple_of(CHUNKS))
        else {
            *window = Window::default();
            return self.block(frame, center, square, size, q, cancel);
        };
        if cancel() {
            return Err(Error::Cancelled);
        }
        let layout = Layout {
            origin: frame.origin.map(f64::to_bits),
            rotation: frame.rotation.map(|row| row.map(f64::to_bits)),
            zoom: self.zoom,
            square,
            size,
        };
        let axis = |i| grid.axis(i, size).map_err(|_| Error::InvalidGrid);
        let (xs, ys) = (axis(start.0)?, axis(start.1)?);
        let width = (self.count * SIDE as i64) as f64;
        // Every chunk, even the far eastern strip, uses the southwest
        // reference of the full block, just as Tiles::rows does.
        let first = column(frame.coordinates(xs[0], ys[0]).1, width);
        let mut old = take(&mut window.chunks);
        // Release discarded chunks before allocating any replacements.
        if window.layout.as_ref() == Some(&layout) {
            let within = |i: i64, start| (0..CHUNKS as i64).contains(&i.wrapping_sub(start));
            old.retain(|c| {
                within(c.key.0, chunks.origin.0)
                    && within(c.key.1, chunks.origin.1)
                    && c.compatible(first, width)
            });
        } else {
            old.clear();
        }
        let reused = old.len();
        let side = size / CHUNKS;
        let mut next = Vec::with_capacity(CHUNKS * CHUNKS);
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for (i, j, key) in chunks.entries() {
            if cancel() {
                return Err(Error::Cancelled);
            }
            let chunk = if let Some(index) = old.iter().position(|c| c.key == key) {
                old.swap_remove(index)
            } else {
                let mut values = Compact::new(side * side);
                let mut upper_rows = Vec::with_capacity(side + 1);
                upper_rows.push(0);
                let (mut left, mut right) = (f64::INFINITY, f64::NEG_INFINITY);
                self.project_rows(
                    frame,
                    &xs[i * side..(i + 1) * side],
                    &ys[j * side..(j + 1) * side],
                    &cancel,
                    |x| {
                        left = left.min(x);
                        right = right.max(x);
                        first
                    },
                    |_, _| {},
                    |row| {
                        values.extend(row);
                        upper_rows.push(values.upper.len());
                    },
                )?;
                Arc::new(Chunk {
                    packed: Packed::compress(&mut values, side),
                    upper_rows,
                    key,
                    first,
                    left,
                    right,
                    values,
                })
            };
            lo = lo.min(chunk.values.lo);
            hi = hi.max(chunk.values.hi);
            next.push(chunk);
        }
        debug_assert!(old.is_empty());
        let (q, base, max_height) =
            params(lo, hi, q, &LADDER, 8., 8.).map_err(|_| Error::NonFinite)?;
        // Requantize only the row being written. Cheap shared references
        // let a finished block coexist with the next sliding window.
        if cancel() {
            return Err(Error::Cancelled);
        }
        let output = next.clone();
        *window = Window {
            layout: Some(layout),
            chunks: next,
            reused,
        };
        Ok(Block {
            size,
            q,
            base,
            max_height,
            lo,
            hi,
            samples: Default::default(),
            chunks: output,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn narrow_codes_round_trip_at_width_boundaries_in_reverse_row_order() {
        for side in [16, 32, 33, 256] {
            for limit in [0_u16, 1, 15, 16, 255, 256, 65535] {
                let mut source = Compact::new(side * side);
                source.codes = (0..side * side)
                    .map(|i| (i % (usize::from(limit) + 1)) as u16)
                    .collect();
                source.codes[0] = limit;
                let original = source.codes.clone();
                let packed = Packed::compress(&mut source, side);
                if side < 32 || limit > 255 {
                    assert!(matches!(packed, Packed::Original));
                    assert_eq!(packed.bytes(), 0);
                } else {
                    assert_eq!(source.codes.capacity(), 0);
                    let divisor = if limit <= 15 && side % 2 == 0 { 2 } else { 1 };
                    assert_eq!(packed.bytes(), side * side / divisor);
                }
                let mut row = vec![0; side];
                for y in (0..side).rev() {
                    packed.unpack(y * side, &mut row, &source.codes);
                    assert_eq!(row, &original[y * side..(y + 1) * side]);
                }
            }
        }
        let mut source = Compact::new(1024);
        source.extend(&[600000.; 32]);
        assert!(matches!(
            Packed::compress(&mut source, 32),
            Packed::Original
        ));
        let mut source = Compact::new(1024);
        source.extend(&[0., 16.]);
        assert!(matches!(
            Packed::compress(&mut source, 32),
            Packed::Original
        ));
    }

    fn fixture<'a>(west: &'a [f32], east: &'a [f32], zoom: u32, dateline: bool) -> Tiles<'a> {
        let mut tiles = Tiles::new(zoom).unwrap();
        let mid = 1_i64 << (zoom - 1);
        let x = if dateline {
            [2 * mid - 1, 0]
        } else {
            [mid - 1, mid]
        };
        for y in [mid - 1, mid] {
            tiles.insert(x[0], y, west).unwrap();
            tiles.insert(x[1], y, east).unwrap();
        }
        tiles
    }

    fn compare(a: &Block, b: &Block) {
        let metadata = |b: &Block| [b.lo, b.hi, b.q, b.base, b.max_height].map(f64::to_bits);
        assert_eq!(metadata(a), metadata(b));
        assert_eq!(a.samples(), b.samples());
    }

    #[test]
    fn moving_over_a_cliff_reuses_three_quarters_and_requantizes() {
        let west = vec![1500.; SIDE * SIDE];
        let east = vec![-600.; SIDE * SIDE];
        let tiles = fixture(&west, &east, 15, false);
        let frame = Frame::new(0., 0., 0.);
        for square in [1., 2.] {
            let mut window = Window::default();
            let mut step = |x, y, q, count| {
                let center = (x * square, y * square);
                let fresh = tiles
                    .block(&frame, center, square, 64, q, || false)
                    .unwrap();
                let moved = tiles
                    .window_block(&frame, center, square, 64, q, &mut window, || false)
                    .unwrap();
                compare(&fresh, &moved);
                assert_eq!(window.reused(), count);
                assert!(window.bytes() >= 64 * 64 * 2);
                (moved.base, moved.q)
            };
            let q = LADDER[0];
            let (base, fine) = step(-40., 0., q, 0);
            let (lower, coarse) = step(-24., 0., q, 48);
            assert!(lower < base && coarse > fine);
            step(-24., 16., q, 48);
            step(-24., 0., q, 48);
            assert_eq!(step(-40., 0., q, 48), (base, fine));
            assert_eq!(step(-40., 0., LADDER[3], 64).1, LADDER[3]);
            step(-24., -16., q, 36);
        }
    }

    #[test]
    fn dateline_strip_uses_full_block_reference_even_when_it_changes_sides() {
        let west = vec![0.; SIDE * SIDE];
        let east: Vec<_> = (0..SIDE * SIDE).map(|i| (i % 71) as f32 / 16.).collect();
        let tiles = fixture(&west, &east, 15, true);
        let frame = Frame::new(0., 180., 0.);
        let mut window = Window::default();
        for x in [0., 24., 40., 24., 0.] {
            let fresh = tiles
                .block(&frame, (x, 0.), 1., 64, LADDER[0], || false)
                .unwrap();
            let moved = tiles
                .window_block(&frame, (x, 0.), 1., 64, LADDER[0], &mut window, || false)
                .unwrap();
            compare(&fresh, &moved);
            if x == 40. {
                // Every shared column previously wrapped around +180°.
                assert_eq!(window.reused(), 0);
            }
        }
    }

    #[test]
    fn incompatible_layouts_are_rebuilt_and_unaligned_blocks_fall_back() {
        let level = vec![42.; SIDE * SIDE];
        let tiles = fixture(&level, &level, 15, false);
        let other = fixture(&level, &level, 14, false);
        let frame = Frame::new(0., 0., 0.);
        let shifted = Frame::new(0., 0.001, 0.);
        let mut window = Window::default();
        for (tiles, frame, size, square, x) in [
            (&tiles, &frame, 64, 1., 0.),
            (&other, &frame, 64, 1., 0.),
            (&other, &shifted, 64, 1., 0.),
            (&other, &shifted, 64, 2., 0.),
            (&other, &shifted, 32, 2., 0.),
            (&other, &shifted, 32, 2., 2.),
            (&other, &shifted, 30, 2., 0.),
        ] {
            let center = (x, 0.);
            let fresh = tiles
                .block(frame, center, square, size, LADDER[0], || false)
                .unwrap();
            let moved = tiles
                .window_block(frame, center, square, size, LADDER[0], &mut window, || {
                    false
                })
                .unwrap();
            compare(&fresh, &moved);
            assert_eq!(window.reused(), 0);
            if x != 0. || size == 30 {
                assert_eq!(window.bytes(), 0);
            }
        }
        assert!(matches!(
            tiles.window_block(&frame, (0.5, 0.), 1., 64, LADDER[0], &mut window, || false),
            Err(Error::InvalidGrid)
        ));
    }

    #[test]
    fn writing_rows_and_reading_ground_do_not_materialize_the_window() {
        use crate::terrain::Grid;
        let west = vec![1500.; SIDE * SIDE];
        let east = vec![-600.; SIDE * SIDE];
        let tiles = fixture(&west, &east, 15, false);
        let frame = Frame::new(0., 0., 0.);
        let mut window = Window::default();
        let n = 512;
        let fresh = tiles
            .block(&frame, (0., 0.), 1., n, LADDER[0], || false)
            .unwrap();
        let streamed = tiles
            .window_block(&frame, (0., 0.), 1., n, LADDER[0], &mut window, || false)
            .unwrap();
        // Keep the preceding block readable across a second job, even
        // when it moves the mutable window in both dimensions.
        let next = tiles
            .window_block(&frame, (128., -128.), 1., n, LADDER[0], &mut window, || {
                false
            })
            .unwrap();
        assert_eq!(window.reused(), 36);
        let mut row = vec![0; n];
        for y in (0..n).rev() {
            (&streamed).copy_row(y, &mut row);
            assert_eq!(row, &fresh.samples()[y * n..(y + 1) * n]);
            for x in [0, 31, 32, 255, 256, n - 1] {
                assert_eq!((&streamed).at(y, x), row[x]);
            }
        }
        assert!(streamed.samples.get().is_none());
        assert!(next.samples.get().is_none());
        compare(&fresh, &streamed);
    }

    #[test]
    fn cancelled_reassembly_cannot_leave_partial_chunks_for_the_next_call() {
        let level = vec![500_100.; SIDE * SIDE];
        let tiles = fixture(&level, &level, 15, false);
        let frame = Frame::new(0., 0., 0.);
        let mut window = Window::default();
        let mut run = |cancel: &dyn Fn() -> bool| {
            tiles.window_block(&frame, (0., 0.), 1., 64, LADDER[0], &mut window, cancel)
        };
        let initial = run(&|| false).unwrap();
        let checks = Cell::new(0);
        let interrupted = run(&|| {
            checks.set(checks.get() + 1);
            checks.get() > 42
        });
        assert!(matches!(interrupted, Err(Error::Cancelled)));
        let retry = run(&|| false).unwrap();
        compare(&initial, &retry);
        assert_eq!(window.reused(), 0);
    }
}
