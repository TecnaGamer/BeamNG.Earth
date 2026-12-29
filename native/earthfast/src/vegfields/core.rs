//! Deterministic orchard and crop rows. The lattice is fixed in Mercator
//! metres for orchards, local east/north metres for farmland.
pub type Point = [f64; 2];

pub fn field_key(id: &str) -> u64 {
    id.bytes().fold(1469598103934665603u64, |v, c| {
        (v ^ u64::from(c)).wrapping_mul(1099511628211)
    })
}

pub fn open(ring: &[Point]) -> &[Point] {
    let n = ring.len();
    if n >= 2
        && (0..2).all(|k| (ring[0][k] - ring[n - 1][k]).abs() <= 1e-8 + 1e-5 * ring[n - 1][k].abs())
    {
        &ring[..n - 1]
    } else {
        ring
    }
}

fn centre(points: &[Point]) -> Point {
    let mut c = [0., 0.];
    for &[x, y] in points {
        c[0] += x;
        c[1] += y;
    }
    [c[0] / points.len() as f64, c[1] / points.len() as f64]
}

// Principal (long) axis, pointing east, or north if vertical. Keep
// dnp.matmul's column order for the 2x2 covariance and CPython's norm.
pub fn axis(points: &[Point], hypot: impl Fn(f64, f64) -> f64) -> Point {
    let points = open(points);
    if points.len() < 2 {
        return [1., 0.];
    }
    let c = centre(points);
    let (mut xx, mut xy, mut yy) = (0., 0., 0.);
    for &[x, y] in points {
        let (a, b) = (x - c[0], y - c[1]);
        xx += a * a;
        xy += a * b;
        yy += b * b;
    }
    let tr = xx + yy;
    let det = xx * yy - xy * xy;
    let lam = tr / 2. + (tr * tr / 4. - det).max(0.).sqrt();
    let (a, b) = if xy.abs() > 1e-8 {
        (lam - yy, xy)
    } else if xx >= yy {
        (1., 0.)
    } else {
        (0., 1.)
    };
    let d = hypot(a, b);
    let d = if d == 0. { 1. } else { d };
    let (x, y) = (a / d, b / d);
    if x < -1e-9 || (x.abs() <= 1e-9 && y < 0.) {
        [-x, -y]
    } else {
        [x, y]
    }
}

pub struct Mask<'a> {
    pub data: &'a [bool],
    pub width: usize,
    pub geo: [f64; 4],
}
impl Mask<'_> {
    pub fn blocked(&self, [x, y]: Point) -> bool {
        let [x0, y0, dx, dy] = self.geo;
        if self.width == 0 {
            return false;
        }
        let i = ((x - x0) / dx).floor();
        let j = ((y0 - y) / dy).floor();
        (0.0..self.width as f64).contains(&i)
            && (0.0..(self.data.len() / self.width) as f64).contains(&j)
            && self.data[j as usize * self.width + i as usize]
    }
}

pub fn within([x, y]: Point, [x0, y0, x1, y1]: [f64; 4]) -> bool {
    x >= x0 && x < x1 && y > y0 && y <= y1
}

#[derive(Clone, Copy)]
pub struct Rules {
    pub farm: bool,
    pub along: f64,
    pub across: f64,
    pub poly_max: usize,
    pub min_area: f64,
    pub furrow: f64,
}

pub struct Item {
    pub olive: bool,
    pub pos: Point,
    pub height: f32,
    pub radius: f32,
    pub yaw: f32,
    pub rank: f32,
    pub choice: f64,
    order: usize,
}

// Keep a bounded buffer across parcels. The tie-break is the original
// concatenation order, including the float32 rounding of the sort key.
pub struct Cell {
    pub olive: bool,
    pub items: Vec<Item>,
    limit: usize,
    order: usize,
}
impl Cell {
    pub fn new(limit: usize) -> Self {
        Self {
            items: Vec::new(),
            olive: false,
            limit,
            order: 0,
        }
    }
    fn trim(&mut self) {
        if self.items.len() > self.limit {
            self.items.select_nth_unstable_by(self.limit, |a, b| {
                a.rank.total_cmp(&b.rank).then(a.order.cmp(&b.order))
            });
            self.items.truncate(self.limit);
        }
    }
    fn add(&mut self, pos: Point, angle: f64, choice: f64, farm: bool) {
        let (height, radius, yaw, rank) = if farm {
            let h = (1.3 + 0.7 * choice) as f32;
            (h, 0.4 * h, angle + (choice - 0.5) * 16., choice * 0.2)
        } else {
            let h = (4.2 + 2.3 * choice) as f32;
            (
                h,
                0.12 * h + 1.,
                angle + (choice - 0.5) * 24.,
                choice * 0.18,
            )
        };
        self.items.push(Item {
            olive: self.olive,
            pos,
            height,
            radius,
            yaw: yaw as f32,
            rank: rank as f32,
            choice,
            order: self.order,
        });
        self.order += 1;
        if self.items.len() >= self.limit.saturating_mul(2) {
            self.trim()
        }
    }
    pub fn finish(mut self) -> Vec<Item> {
        if self.order > self.limit {
            self.trim();
            self.items.sort_unstable_by_key(|a| a.order);
        }
        self.items
    }
}

pub struct Parcel<'a> {
    pub points: &'a [Point],
    pub direction: Point,
    pub area: f64,
    pub angle: f64,
    pub phase: f64,
}

impl Rules {
    pub fn plant(
        &self,
        field: Parcel<'_>,
        cell: &mut Cell,
        random: impl Fn(usize, u64) -> f64,
        inside: impl Fn(Point) -> bool,
        place: impl Fn(Point) -> Option<Point>,
    ) {
        if field.points.len() < 3 || field.area < self.min_area {
            return;
        }
        let u = field.direction;
        let v = [-u[1], u[0]];
        let c = if self.farm {
            centre(field.points)
        } else {
            [0., 0.]
        };
        let span = |axis: Point| {
            let (mut low, mut high) = (f64::INFINITY, f64::NEG_INFINITY);
            for p in field.points {
                let d = (p[0] - c[0]) * axis[0] + (p[1] - c[1]) * axis[1];
                low = low.min(d);
                high = high.max(d);
            }
            (low, high)
        };
        let ((a0, a1), (b0, b1)) = (span(u), span(v));
        let (width, height) = (a1 - a0, b1 - b0);
        let (mut along, mut across) = (self.along, self.across);
        let (pa, pb, cols, rows) = if self.farm {
            while width.max(1.) / along * height.max(1.) / across > self.poly_max as f64
                && along < 24.
            {
                along += 4.;
            }
            let target = (field.phase + 0.5 * (self.furrow + across)).rem_euclid(across);
            (0., target, 400, 200)
        } else {
            let mut factor = 1;
            while factor < 16
                && (field.area / (along * across) > self.poly_max as f64
                    || width / along > 300.
                    || height / across > 300.)
            {
                factor += 1;
                along = self.along * factor as f64;
                across = self.across * factor as f64;
            }
            (random(1, 11) * along, random(2, 11) * across, 300, 300)
        };
        let (i0, i1) = (
            ((a0 - pa) / along).floor() as i64,
            ((a1 - pa) / along).ceil() as i64,
        );
        let (j0, j1) = (
            ((b0 - pb) / across).floor() as i64,
            ((b1 - pb) / across).ceil() as i64,
        );
        if i1.abs_diff(i0) > cols || j1.abs_diff(j0) > rows {
            return;
        }
        // Two independent counters: jitter uses the index inside the
        // polygon, height/yaw/rank the index after clipping and masking.
        let (mut index, mut kept) = (0, 0);
        for i in i0..=i1 {
            let a = i as f64 * along + pa;
            for j in j0..=j1 {
                let b = j as f64 * across + pb;
                let p: Point = std::array::from_fn(|k| c[k] + a * u[k] + b * v[k]);
                if !inside(p) {
                    continue;
                }
                let (da, db) = if self.farm {
                    ((random(index, 21) - 0.5) * 0.8, 0.)
                } else {
                    (
                        (random(index, 3) - 0.5) * 0.6,
                        (random(index, 4) - 0.5) * 0.3,
                    )
                };
                index += 1;
                let shifted = std::array::from_fn(|k| p[k] + da * u[k] + db * v[k]);
                if let Some(pos) = place(shifted) {
                    cell.add(
                        pos,
                        field.angle,
                        random(kept, if self.farm { 22 } else { 5 }),
                        self.farm,
                    );
                    kept += 1;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unicode_ids_hash_the_utf8_bytes() {
        assert_eq!(field_key("Orchard-树"), 15789318249473434122);
    }

    #[test]
    fn axis_ignores_the_closing_vertex() {
        let pts = [[0., 0.], [1., 0.], [1., 4.], [0., 4.], [0., 0.]];
        assert_eq!(open(&pts), &pts[..4]);
        assert_eq!(axis(&pts, |a, b| (a * a + b * b).sqrt()), [0., 1.]);
    }

    #[test]
    fn grid_mask_and_cell_boundaries() {
        let mask = Mask {
            data: &[true, false, false, true],
            width: 2,
            geo: [0., 2., 1., 1.],
        };
        let bounds = [0., 0., 2., 2.];
        assert!(mask.blocked([0., 2.]));
        assert!(within([0., 2.], bounds));
        assert!(!mask.blocked([1.5, 2.]));
        assert!(!mask.blocked([-0.01, 2.]));
        assert!(!mask.blocked([1., 0.]));
        assert!(!within([1., 0.], bounds));
        assert!(!within([2., 2.], bounds));
    }

    #[test]
    fn clipped_lattice_retains_i_major_order_and_renumbers_height_choices() {
        let rules = Rules {
            farm: false,
            along: 1.,
            across: 1.,
            min_area: 1.,
            poly_max: 12,
            furrow: 0.,
        };
        let field = Parcel {
            points: &[[0., 0.], [2., 0.], [2., 2.], [0., 2.]],
            direction: [1., 0.],
            area: 4.,
            angle: 0.,
            phase: 0.,
        };
        let mut cell = Cell::new(20);
        rules.plant(
            field,
            &mut cell,
            |i, s| match s {
                11 => 0.,
                5 => (1 + i) as f64 / 10.,
                _ => 0.5,
            },
            |[x, y]| x < 2. && y < 2.,
            |p| (p[0] >= 1.).then_some(p),
        );
        let got = cell.finish();
        assert_eq!(got.len(), 2);
        assert_eq!(got[0].pos, [1., 0.]);
        assert_eq!(got[1].pos, [1., 1.]);
        assert_eq!([got[0].choice, got[1].choice], [0.1, 0.2]);
    }

    #[test]
    fn repeated_caps_break_float32_ties_by_input_order() {
        let mut cell = Cell::new(3);
        for (i, v) in [0.9, 0.2, 0.2, 0.19999999999, 0.9, 0.5, 0.4, 0.1, 0.4]
            .into_iter()
            .enumerate()
        {
            cell.add([i as f64, 0.], 0., v, true);
            assert!(cell.items.len() < 6);
        }
        assert_eq!(
            cell.finish().iter().map(|q| q.order).collect::<Vec<_>>(),
            [1, 2, 7]
        );
    }
}
