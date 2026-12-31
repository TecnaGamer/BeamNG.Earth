//! Regional forest floors and square-neighbourhood tests on the terrain lattice.

#[derive(Clone, Copy)]
pub struct Bush {
    pub bounds: [f64; 4],
    pub tree: u8,
    pub forest: u8,
    pub floor: u8,
    pub slope: f64,
}

impl Bush {
    /// Tree cover in the box holds on beyond the ordinary rock threshold.
    /// The comparison is per point, including the edges of a straddling block.
    pub fn apply(self, lat: f64, lon: f64, class: u8, material: u8, slope: f64) -> (u8, f64) {
        let [south, west, north, east] = self.bounds;
        if south <= lat && lat <= north && west <= lon && lon <= east {
            let floor = if material == self.forest {
                self.floor
            } else {
                material
            };
            let limit = if class == self.tree && self.slope > slope {
                self.slope
            } else {
                slope
            };
            (floor, limit)
        } else {
            (material, slope)
        }
    }
}

/// A clipped square passes if every point (ALL) or any point (!ALL) matches.
/// Each column counts the exceptions to ALL in the current vertical window:
/// non-water points for the open-water test, hits for the two proximity tests.
/// Only one row of counters is needed regardless of the area or radius.
pub fn neighbourhood<const ALL: bool>(
    out: &mut [bool],
    width: usize,
    radius: usize,
    at: impl Fn(usize, usize) -> bool,
) {
    let height = out.len() / width;
    let r = radius.min(width.max(height));
    let mut columns = vec![0usize; width];
    for y in 0..r.min(height) {
        for (x, col) in columns.iter_mut().enumerate() {
            *col += usize::from(at(y, x) != ALL);
        }
    }
    for (y, row) in out.chunks_exact_mut(width).enumerate() {
        if y > r {
            for (x, col) in columns.iter_mut().enumerate() {
                *col -= usize::from(at(y - r - 1, x) != ALL);
            }
        }
        if y + r < height {
            for (x, col) in columns.iter_mut().enumerate() {
                *col += usize::from(at(y + r, x) != ALL);
            }
        }
        let mut count = columns[..r.min(width)].iter().sum::<usize>();
        for (x, pass) in row.iter_mut().enumerate() {
            if x > r {
                count -= columns[x - r - 1];
            }
            if x + r < width {
                count += columns[x + r];
            }
            *pass = (count == 0) == ALL;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rolling_counts_match_clipped_squares() {
        for (h, w) in [(1usize, 1usize), (1, 13), (9, 2), (7, 16), (21, 8)] {
            for r in [0usize, 1, 2, 5, 12, usize::MAX] {
                let at = |y: usize, x: usize| (3 * x + 7 * y) % 29 < 13;
                let mut any = vec![false; h * w];
                let mut all = vec![true; h * w];
                neighbourhood::<true>(&mut all, w, r, at);
                neighbourhood::<false>(&mut any, w, r, at);
                for y in 0..h {
                    for x in 0..w {
                        let mut samples = (y.saturating_sub(r)..=y.saturating_add(r).min(h - 1))
                            .flat_map(|i| {
                                (x.saturating_sub(r)..=x.saturating_add(r).min(w - 1))
                                    .map(move |j| at(i, j))
                            });
                        assert_eq!(any[y * w + x], samples.clone().any(|m| m));
                        assert_eq!(all[y * w + x], samples.all(|m| m));
                    }
                }
            }
        }
    }

    #[test]
    fn tree_limit_and_floor_are_local() {
        let region = Bush {
            bounds: [-47.6, 166., -34., 179.],
            tree: 10,
            forest: 16,
            floor: 20,
            slope: 1.2,
        };
        for (lat, lon) in [(-34., 166.), (-47.6, 179.), (-43., 174.)] {
            assert_eq!(region.apply(lat, lon, 10, 16, 0.7), (20, 1.2));
            assert_eq!(region.apply(lat, lon, 30, 1, 0.7), (1, 0.7));
        }
        for (lat, lon) in [
            (-33.9, 166.),
            (-47.6, 179.1),
            (f64::NAN, 174.),
            (-43., f64::NAN),
        ] {
            assert_eq!(region.apply(lat, lon, 10, 16, 0.7), (16, 0.7));
        }
    }
}
