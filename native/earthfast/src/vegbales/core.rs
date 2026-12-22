//! Placement and cell ownership for hay and silage. All distances are Web
//! Mercator metres except the ground-metre settings in Rules.
pub type Point = [f64; 2];

pub struct Mask<'a> {
    pub data: &'a [bool],
    pub width: usize,
    pub geo: [f64; 4],
}

impl Mask<'_> {
    pub fn blocked(&self, [x, y]: Point) -> bool {
        let [x0, y0, dx, dy] = self.geo;
        let col = (x - x0) / dx;
        let row = (y0 - y) / dy;
        // Truncation equals floor only after rejecting negative coordinates.
        col >= 0.
            && col < self.width as f64
            && row >= 0.
            && row < (self.data.len() / self.width) as f64
            && self.data[row as usize * self.width + col as usize]
    }
}

pub struct Rules {
    pub along: f64,
    pub across: f64,
    pub edge: f64,
    pub jitter: f64,
    pub height: f64,
    pub window_deg: f64,
    pub share: f64,
    pub keep: f64,
    pub max_area: f64,
}

pub struct Bale {
    pub point: Point,
    pub group: u8,
    pub height: f32,
    pub yaw: f32,
    pub rank: f32,
    order: usize,
}

pub struct Cell<'a> {
    pub mask: Option<Mask<'a>>,
    pub bounds: Option<[f64; 4]>,
    cap: usize,
    order: usize,
    items: Vec<Bale>,
}

impl<'a> Cell<'a> {
    pub fn new(cap: usize, mask: Option<Mask<'a>>, bounds: Option<[f64; 4]>) -> Self {
        Self {
            mask,
            bounds,
            cap,
            order: 0,
            items: Vec::new(),
        }
    }

    fn owns(&self, [x, y]: Point) -> bool {
        self.bounds
            .is_none_or(|[w, s, e, n]| x >= w && x < e && y > s && y <= n)
            && !self.mask.as_ref().is_some_and(|m| m.blocked([x, y]))
    }

    // Stable rank selection on the *rounded* column, with at most twice
    // the cell cap resident even when a polygon crosses many cells.
    fn trim(&mut self) {
        if self.items.len() > self.cap {
            self.items.select_nth_unstable_by(self.cap, |a, b| {
                a.rank.total_cmp(&b.rank).then(a.order.cmp(&b.order))
            });
            self.items.truncate(self.cap);
        }
    }

    fn push(&mut self, mut bale: Bale) {
        bale.order = self.order;
        self.order += 1;
        self.items.push(bale);
        if self.items.len() >= self.cap.saturating_mul(2) {
            self.trim();
        }
    }

    pub fn finish(mut self) -> Vec<Bale> {
        if self.order > self.cap {
            self.trim();
            self.items.sort_unstable_by_key(|b| b.order);
        }
        self.items
    }
}

pub struct Windrows<'a> {
    pub rules: &'a Rules,
    pub sec: f64,
    pub u: (f64, f64),
    pub yaw: f64,
    pub group: u8,
    pub sites: i64,
    pub kept: i64,
}

impl Windrows<'_> {
    pub fn place(
        &mut self,
        cell: &mut Cell<'_>,
        point: Point,
        random: impl Fn(i64, u64) -> f64,
        inside: impl Fn(Point) -> bool,
    ) {
        // Thinning and displacement use the full lattice's ordinal, but
        // appearance is indexed only by the survivors of all exclusions.
        let index = self.sites;
        self.sites += 1;
        let r = self.rules;
        if random(index, 43) >= r.keep {
            return;
        }
        let d = (random(index, 44) - 0.5) * 2. * r.jitter * self.sec;
        let (ux, uy) = self.u;
        let p = [point[0] + d * ux, point[1] + d * uy];
        if !cell.owns(p) {
            return;
        }
        for (x, y) in [(ux, uy), (-ux, -uy), (-uy, ux), (uy, -ux)] {
            if !inside([p[0] + x * r.edge * self.sec, p[1] + y * r.edge * self.sec]) {
                return;
            }
        }
        let u = random(self.kept, 45);
        self.kept += 1;
        cell.push(Bale {
            point: p,
            group: self.group,
            yaw: (self.yaw + 90. + (u - 0.5) * 50.) as f32,
            height: (r.height * (0.95 + 0.25 * u)) as f32,
            rank: (u * 0.3) as f32,
            order: 0,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ownership_and_pixels_are_half_open() {
        let mask = Mask {
            data: &[true, false, false, true],
            width: 2,
            geo: [0., 2., 2., 1.],
        };
        assert!(mask.blocked([0., 2.]));
        assert!(mask.blocked([2., 1.]));
        for p in [[-0.1, 2.], [2., 2.], [4., 1.], [2., 0.], [f64::NAN, 2.]] {
            assert!(!mask.blocked(p));
        }
        let cell = Cell::new(2, Some(mask), Some([-1., 0., 4., 2.]));
        assert!(cell.owns([-1., 2.]));
        assert!(!cell.owns([2., 1.]));
        assert!(!cell.owns([4., 2.]));
        assert!(!cell.owns([1., 0.]));
    }

    #[test]
    fn survivors_restart_appearance_after_headland_and_ownership_checks() {
        let rules = Rules {
            along: 38.,
            across: 14.,
            edge: 8.,
            jitter: 1.,
            height: 1.25,
            window_deg: 8.,
            share: 0.2,
            keep: 0.75,
            max_area: 400000.,
        };
        let mut row = Windrows {
            rules: &rules,
            sec: 1.,
            u: (1., 0.),
            yaw: 0.,
            group: 7,
            sites: 0,
            kept: 0,
        };
        let mut cell = Cell::new(20, None, Some([0., 0., 100., 100.]));
        for p in [[20., 20.], [-5., 20.], [20., 6.], [20., 20.]] {
            row.place(
                &mut cell,
                p,
                |i, s| match s {
                    43 if i == 0 => 0.75,
                    43 => 0.,
                    44 => i as f64 * 0.25,
                    45 => {
                        assert_eq!(i, 0);
                        0.5
                    }
                    _ => unreachable!(),
                },
                |[x, y]| x >= 0. && y >= 0.,
            );
        }
        assert_eq!((row.sites, row.kept), (4, 1));
        let b = cell.finish().pop().unwrap();
        assert_eq!(b.point, [20.5, 20.]);
        assert_eq!((b.group, b.rank, b.yaw, b.height), (7, 0.15, 90., 1.34375));
    }

    #[test]
    fn ties_across_partial_selections_keep_earlier_bales_in_input_order() {
        for cap in [0, 1, 3, 10, 100] {
            let mut cell = Cell::new(cap, None, None);
            let mut want = Vec::new();
            for i in 0..61 {
                let rank = (i * 7 + 2) % 5;
                want.push((rank, i));
                cell.push(Bale {
                    point: [0., 0.],
                    group: 0,
                    height: 0.,
                    yaw: 0.,
                    rank: rank as f32,
                    order: 0,
                });
                assert!(cell.items.len() <= 2 * cap);
            }
            want.sort();
            want.truncate(cap);
            want.sort_by_key(|t| t.1);
            assert_eq!(
                cell.finish()
                    .into_iter()
                    .map(|b| (b.rank as usize, b.order))
                    .collect::<Vec<_>>(),
                want
            );
        }
    }
}
