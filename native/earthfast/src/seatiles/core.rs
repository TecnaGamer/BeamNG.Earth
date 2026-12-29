//! WaterBlock planning. All pure geometry here uses the same operation
//! order as the original array kernels, including on half-open road edges.
pub type Point = (f64, f64);
pub type Hypot = fn(f64, f64) -> f64;
pub type Solve = fn(Vec<f64>, usize, usize, Vec<f64>, usize, f64) -> Option<Vec<f64>>;
pub type Plane = (f64, f64, f64);

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Square(pub f64, pub f64, pub f64);

impl Square {
    pub fn distance(self, (x, y): Point, hypot: Hypot) -> f64 {
        let Square(w, s, size) = self;
        hypot(
            (w - x).max(0.).max(x - (w + size)),
            (s - y).max(0.).max(y - (s + size)),
        )
    }

    fn children(self) -> [Square; 4] {
        let Square(x, y, s) = self;
        let h = s / 2.;
        [
            Square(x, y, h),
            Square(x, y + h, h),
            Square(x + h, y, h),
            Square(x + h, y + h, h),
        ]
    }

    fn holds(self, roads: &[Point]) -> bool {
        let Square(x, y, s) = self;
        roads
            .iter()
            .any(|&(a, b)| a >= x && a < x + s && b >= y && b < y + s)
    }
}

pub fn center((x, y): Point, step: f64) -> Point {
    (
        ((x / step).floor() + 0.5) * step,
        ((y / step).floor() + 0.5) * step,
    )
}

/// Visit the coarse squares in lattice order. With split=0 the lake
/// planner receives just the unsplit roots in the requested radius.
pub fn leaves(
    origin: Point,
    radius: f64,
    size: f64,
    floor: f64,
    split: f64,
    hypot: Hypot,
) -> Vec<Square> {
    let mut out = Vec::new();
    let mut stack = Vec::new();
    let range =
        |x: f64| ((x - radius) / size).floor() as i64..=((x + radius) / size).floor() as i64;
    for i in range(origin.0) {
        for j in range(origin.1) {
            stack.push(Square(i as f64 * size, j as f64 * size, size));
            while let Some(tile) = stack.pop() {
                let d = tile.distance(origin, hypot);
                if d > radius {
                    continue;
                }
                if tile.2 > floor && d < split * tile.2 {
                    stack.extend(tile.children().into_iter().rev());
                } else {
                    out.push(tile);
                }
            }
        }
    }
    out
}

/// Generate the two coordinate arrays directly, in tile, row, column order.
pub fn samples(tiles: &[Square], n: usize) -> Option<(Vec<f64>, Vec<f64>)> {
    let count = tiles.len().checked_mul(n)?.checked_mul(n)?;
    let (mut e, mut north) = (Vec::new(), Vec::new());
    e.try_reserve_exact(count).ok()?;
    north.try_reserve_exact(count).ok()?;
    let Some(first) = tiles.first() else {
        return Some((e, north));
    };
    let offsets: Vec<_> = (0..n)
        .map(|i| (i as f64 + 0.5) / n as f64 * first.2)
        .collect();
    let mut row = Vec::with_capacity(n);
    for &Square(x, y, _) in tiles {
        row.clear();
        row.extend(offsets.iter().map(|&dx| x + dx));
        for &dy in &offsets {
            e.extend_from_slice(&row);
            north.extend(std::iter::repeat_n(y + dy, n));
        }
    }
    Some((e, north))
}

pub struct Sea {
    pub samples: usize,
    pub min_samples: usize,
    pub max_samples: usize,
    pub near: f64,
    pub far: f64,
    pub poly_max: f64,
    pub flood_share: f64,
    pub floor: f64,
    pub floor_k: f64,
}

impl Sea {
    pub fn split_samples(&self, size: f64) -> usize {
        (size / 32.).clamp(self.min_samples as f64, self.max_samples as f64) as usize
    }

    /// Ask for road cuts only when a tile would otherwise be kept. The
    /// provider memoizes its result for the entire plan.
    pub fn classify<'a, E>(
        &self,
        tile: Square,
        distance: f64,
        wet: &[bool],
        ground: &[f64],
        roads: impl FnOnce() -> Result<(&'a [Point], f64), E>,
    ) -> Result<Action, E> {
        let limit = if tile.2 <= self.poly_max {
            self.near
        } else {
            self.far
        };
        let low = wet
            .iter()
            .zip(ground)
            .filter(|(w, z)| !**w && **z < limit)
            .count();
        let floor = if low as f64 / wet.len() as f64 <= self.flood_share {
            let (points, low_floor) = roads()?;
            if !tile.holds(points) {
                return Ok(Action::Keep((0., 0., 0.)));
            }
            low_floor
        } else {
            self.floor.max(self.floor_k * distance)
        };
        Ok(if tile.2 / 2. >= floor {
            Action::Split
        } else if wet.iter().filter(|&&w| w).count() * 2 >= wet.len() {
            Action::Keep((0., 0., 0.))
        } else {
            Action::Skip
        })
    }
}

#[derive(Debug, PartialEq)]
pub enum Action {
    Keep(Plane),
    Split,
    Skip,
}

pub struct Lake {
    pub samples: usize,
    pub min: f64,
    pub floor: f64,
    pub flood: f64,
    pub flood_share: f64,
    pub tol: f64,
    pub rank_tol: f64,
}

/// Match dnp.lstsq's column scaling and Householder QR. If the sample
/// positions are collinear the caller wants only their median level.
fn plane(offsets: &[f64], levels: &[f64], tol: f64, solve: Solve) -> Plane {
    let n = offsets.len();
    let mut a = Vec::with_capacity(levels.len() * 3);
    let mut b = Vec::with_capacity(levels.len());
    let mut scale = [0.; 3];
    for (k, &level) in levels.iter().enumerate() {
        if level.is_finite() {
            let row = [1., offsets[k % n], offsets[k / n]];
            for j in 0..3 {
                scale[j] += row[j] * row[j];
            }
            a.extend(row);
            b.push(level);
        }
    }
    if b.len() >= 3 {
        for v in &mut scale {
            *v = if *v > 0. { v.sqrt() } else { 1. };
        }
        for row in a.chunks_exact_mut(3) {
            for j in 0..3 {
                row[j] /= scale[j];
            }
        }
        if let Some(x) = solve(a, b.len(), 3, b, 1, tol) {
            return (x[0] / scale[0], x[1] / scale[1], x[2] / scale[2]);
        }
        b = levels.iter().copied().filter(|z| z.is_finite()).collect();
    }
    b.sort_unstable_by(f64::total_cmp);
    let m = b.len() / 2;
    let z = if m * 2 == b.len() {
        (b[m - 1] + b[m]) * 0.5
    } else {
        b[m]
    };
    (z, 0., 0.)
}

impl Lake {
    pub fn offsets(&self, size: f64) -> Vec<f64> {
        (0..self.samples)
            .map(|i| ((i as f64 + 0.5) / self.samples as f64 - 0.5) * size)
            .collect()
    }

    pub fn classify(
        &self,
        size: f64,
        offsets: &[f64],
        levels: &[f64],
        ground: &[f64],
        solve: Solve,
    ) -> Action {
        let wet = levels.iter().filter(|v| v.is_finite()).count();
        let reject = if size > self.floor {
            Action::Split
        } else {
            Action::Skip
        };
        // A minority-water tile can never be kept. Avoid its entire least-squares solve.
        if wet == 0 {
            return Action::Skip;
        }
        if wet * 2 < levels.len() {
            return reject;
        }
        let (a, b, c) = plane(offsets, levels, self.rank_tol, solve);
        let mut low = 0;
        for (k, (&level, &z)) in levels.iter().zip(ground).enumerate() {
            let h = a + b * offsets[k % self.samples] + c * offsets[k / self.samples];
            if level.is_finite() {
                if !((level - h).abs() <= self.tol) {
                    return reject;
                }
            } else if z < h - self.flood {
                low += 1;
            }
        }
        let dry = levels.len() - wet;
        if low == 0
            || (size <= self.min
                && (size <= self.floor || low as f64 / dry as f64 <= self.flood_share))
        {
            Action::Keep((a, b, c))
        } else {
            reject
        }
    }
}

#[derive(Default)]
pub struct Plan {
    pub todo: Vec<Square>,
    pub kept: Vec<(Square, Plane)>,
}

impl Plan {
    pub fn apply(&mut self, tile: Square, action: Action) {
        match action {
            Action::Keep(p) => self.kept.push((tile, p)),
            Action::Split => self.todo.extend(tile.children()),
            Action::Skip => (),
        }
    }

    pub fn nearest(mut self, origin: Point, limit: usize, hypot: Hypot) -> Vec<(Square, Plane)> {
        // Stable ties retain the quadtree traversal order.
        self.kept.sort_by(|a, b| {
            a.0.distance(origin, hypot)
                .total_cmp(&b.0.distance(origin, hypot))
        });
        self.kept.truncate(limit);
        self.kept
    }
}

pub struct Surface {
    pub key: String,
    pub x: f64,
    pub y: f64,
    pub level: f64,
    pub size: f64,
    pub nx: f64,
    pub ny: f64,
}

pub fn surface(Square(x, y, s): Square, (level, b, c): Plane, lake: bool, radius: f64) -> Surface {
    let (cx, cy) = (x + s / 2., y + s / 2.);
    let id = format!(
        "{}_{}_{}",
        s as i64,
        (x / s).floor() as i64,
        (y / s).floor() as i64
    );
    let key = if lake {
        format!("L{id}_{}", (level * 10.).round_ties_even() as i64)
    } else {
        id
    };
    Surface {
        key,
        x: cx,
        y: cy,
        level,
        size: s,
        nx: cx / radius - b,
        ny: cy / radius - c,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn norm(x: f64, y: f64) -> f64 {
        (x * x + y * y).sqrt()
    }

    #[test]
    fn negative_square_order_and_grid() {
        let c = center((-1., 0.), 4.);
        assert_eq!(c, (-2., 2.));
        let tiles = leaves(c, 1., 8., 4., 0.75, norm);
        assert_eq!(tiles, [Square(-4., 0., 4.)]);
        assert_eq!(
            samples(&tiles, 2),
            Some((vec![-3., -1., -3., -1.], vec![1., 1., 3., 3.]))
        );
        assert_eq!(samples(&tiles, usize::MAX), None);
    }

    #[test]
    fn low_land_needs_no_road_queries() {
        let sea = Sea {
            samples: 4,
            min_samples: 2,
            max_samples: 8,
            near: -0.3,
            far: -2.,
            poly_max: 2048.,
            flood_share: 0.05,
            floor: 64.,
            floor_k: 0.0625,
        };
        let q = Square(0., 0., 256.);
        let z = sea
            .classify::<()>(q, 0., &[false, true], &[-1., -1.], || panic!())
            .unwrap();
        assert_eq!(z, Action::Split);
        assert!(q.holds(&[(0., 0.)]));
        assert!(!q.holds(&[(256., 0.)]));
    }

    #[test]
    fn collinear_levels_and_minority_water() {
        let lake = Lake {
            samples: 2,
            min: 64.,
            floor: 16.,
            flood: 0.3,
            flood_share: 0.05,
            tol: 0.4,
            rank_tol: 1e-10,
        };
        let levels = [2., 2.5, f64::NAN, f64::NAN];
        let no_qr: Solve = |_, _, _, _, _, _| panic!();
        let u = lake.offsets(64.);
        assert_eq!(
            lake.classify(64., &u, &levels, &[5.; 4], no_qr),
            Action::Keep((2.25, 0., 0.))
        );
        assert_eq!(
            lake.classify(64., &u, &levels, &[0.; 4], no_qr),
            Action::Split
        );
        assert_eq!(
            lake.classify(
                64.,
                &u,
                &[2., f64::NAN, f64::NAN, f64::NAN],
                &[5.; 4],
                no_qr
            ),
            Action::Split
        );
    }

    #[test]
    fn lake_ties_and_normal() {
        let r = surface(Square(-32., 0., 32.), (-1.25, 0.5, -1.), true, 32.);
        assert_eq!(r.key, "L32_-1_0_-12");
        assert_eq!((r.nx, r.ny), (-1., 1.5));
    }
}
