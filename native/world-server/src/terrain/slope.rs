//! Offline WorldCover class 0 (no raster data): raw ENU slope and rare-rock
//! folding, before any terrain holes. IDs are the global surface material IDs.
const ROCK: u8 = 4;
const DIRT: u8 = 15;
// surface.classify passes dmath.tan(math.radians(35.0)) to landcover_classify.
const LIMIT: f64 = 0.7002075382097097;
// NZ forest holds on slopes up to 50 degrees. Keep the lower three
// bits available for the coastal passes on the same allocation.
const BUSH_LIMIT: f64 = 1.19175359259421;
pub(super) const STEEP: u8 = 8;
pub(super) const CLIFF: u8 = 16;

/// Retain two rows of unquantized elevations. The caller lends the third.
/// Input and output are both south first, like the terrain block.
pub struct Slope {
    square: f64,
    rows: usize,
    south: Vec<f64>,
    pending: Vec<f64>,
    ids: Vec<u8>,
}

impl Slope {
    pub fn new(side: usize, square: f64) -> Self {
        assert!((2..=2048).contains(&side) && matches!(square, 1.0 | 2.0));
        Self {
            square,
            rows: 0,
            south: vec![0.; side],
            pending: vec![0.; side],
            ids: vec![0; side * side],
        }
    }

    pub fn row(&mut self, heights: &[f64]) {
        let n = self.pending.len();
        assert!(self.rows < n && heights.len() == n);
        if self.rows > 0 {
            let first = self.rows == 1;
            let end = self.rows * n;
            classify(
                if first { &self.pending } else { &self.south },
                &self.pending,
                heights,
                self.square,
                first,
                &mut self.ids[end - n..end],
            );
            std::mem::swap(&mut self.south, &mut self.pending);
        }
        self.pending.copy_from_slice(heights);
        self.rows += 1;
    }

    pub(super) fn grades(mut self) -> Vec<u8> {
        let n = self.pending.len();
        assert_eq!(self.rows, n);
        classify(
            &self.south,
            &self.pending,
            &self.pending,
            self.square,
            true,
            &mut self.ids[(n - 1) * n..],
        );
        self.ids
    }

    pub fn finish(self, fold: bool) -> Vec<u8> {
        let (n, square) = (self.pending.len(), self.square);
        let mut ids = self.grades();
        for v in &mut ids {
            *v = if *v & STEEP != 0 { ROCK } else { DIRT };
        }
        if fold {
            fold_rock(&mut ids, n, square);
        }
        ids
    }
}

fn classify(south: &[f64], row: &[f64], north: &[f64], square: f64, edge: bool, out: &mut [u8]) {
    // Sample spacing is one or two metres, so these reciprocals are exact.
    let dx = 1. / square;
    let dy = if edge { dx } else { dx * 0.5 };
    let at = |x: usize, west: usize, east: usize, scale: f64| {
        let gx = (row[east] - row[west]) * scale;
        let gy = (north[x] - south[x]) * dy;
        let slope = gx * gx + gy * gy;
        (u8::from(slope > LIMIT * LIMIT) * STEEP)
            | (u8::from(slope > BUSH_LIMIT * BUSH_LIMIT) * CLIFF)
    };
    let last = row.len() - 1;
    out[0] = at(0, 0, 1, dx);
    for (x, id) in out[..last].iter_mut().enumerate().skip(1) {
        *id = at(x, x - 1, x + 1, dx * 0.5);
    }
    out[last] = at(last, last - 1, last, dx);
}

// In this two-material case only ROCK can be dropped. There are no painted
// pixels or holes and every replacement is DIRT, so no flood fill is needed.
fn fold_rock(ids: &mut [u8], n: usize, square: f64) {
    let count = ids.iter().filter(|&&id| id == ROCK).count();
    if count == 0 || count as f64 > 0.01 * n as f64 * n as f64 {
        return;
    }
    // A core sample has no other material within 2 m (Chebyshev distance).
    // The neighbourhood is clipped at the block edges, never padded.
    let radius = (2. / square) as usize;
    let max_core = (256. / (square * square)) as usize;
    if count > max_core {
        let mut core = 0;
        for (i, &id) in ids.iter().enumerate() {
            if id != ROCK {
                continue;
            }
            let (y, x) = (i / n, i % n);
            let left = x.saturating_sub(radius);
            let right = (x + radius + 1).min(n);
            if (y.saturating_sub(radius)..(y + radius + 1).min(n))
                .all(|j| ids[j * n + left..j * n + right].iter().all(|&v| v == ROCK))
            {
                core += 1;
                if core > max_core {
                    return;
                }
            }
        }
    }
    ids.fill(DIRT);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strict_threshold_and_one_sided_edges() {
        for square in [1., 2.] {
            for (gradient, id) in [
                (LIMIT.next_down(), DIRT),
                (LIMIT, DIRT),
                (LIMIT.next_up(), ROCK),
            ] {
                for (x, y) in [(gradient * square, 0.), (0., gradient * square)] {
                    let mut slope = Slope::new(2, square);
                    slope.row(&[0., x]);
                    slope.row(&[y, x + y]);
                    assert_eq!(slope.finish(true), [id; 4]);
                }
            }
        }
    }

    #[test]
    fn matches_dev_class_zero() {
        // earthfast 703 surface.classify, rows from south to north.
        for (square, reference) in [
            (1., "rrr.rrrr..r..rrrrrrrr..rrr....rrr.rrr..r.rrr..rrr"),
            (2., "rr...rrr..r..r.r.r............r..........rr....rr"),
        ] {
            let mut slope = Slope::new(7, square);
            for y in 0..7 {
                let row: [f64; 7] = std::array::from_fn(|x| {
                    ((((y + 7) * (x + 13) * 71 + x * y * y) % 379) as f64 - 190.) / 128.
                });
                slope.row(&row);
            }
            let actual: String = slope
                .finish(true)
                .iter()
                .map(|&id| match id {
                    ROCK => 'r',
                    DIRT => '.',
                    _ => unreachable!(),
                })
                .collect();
            assert_eq!(actual, reference);
        }
    }

    #[test]
    fn one_percent_inclusive_and_fold_switch() {
        for (n, fold, expected) in [(19, true, 4), (20, true, 0), (20, false, 4)] {
            let mut slope = Slope::new(n, 1.);
            for y in 0..n {
                let mut row = vec![0.; n];
                if y == 9 {
                    row[9] = 5.;
                }
                slope.row(&row);
            }
            assert_eq!(
                slope.finish(fold).iter().filter(|&&id| id == ROCK).count(),
                expected
            );
        }
    }

    #[test]
    fn core_area_inclusive_and_clipped() {
        for (square, offset, size) in [(1., 0, 18), (1., 24, 20), (2., 0, 9), (2., 24, 10)] {
            for width in [size, size + 1] {
                let mut ids = vec![DIRT; 256 * 256];
                for y in offset..offset + width {
                    let start = y * 256 + offset;
                    ids[start..start + width].fill(ROCK);
                }
                fold_rock(&mut ids, 256, square);
                let count = ids.iter().filter(|&&id| id == ROCK).count();
                assert_eq!(count, if width == size { 0 } else { width * width });
            }
        }
    }
}
