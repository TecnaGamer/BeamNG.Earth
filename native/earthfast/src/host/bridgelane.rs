//! Choose bridge tiles on this pose's route. A tile can be near the car
//! while the bridge itself is still too far away, or crosses overhead.
use libm::hypot;

pub type Key = (i64, i64);
pub type Step = [f64; 4];
pub type Point = [f64; 3];

pub struct Limits {
    pub metres: f64,
    pub alignment: f64,
    pub seconds: f64,
    pub tests: usize,
    pub slots: usize,
}

struct Leg {
    x: f64,
    y: f64,
    dx: f64,
    dy: f64,
    len: f64,
    start: f64,
    duration: f64,
}

pub struct Route(Vec<Leg>);

impl Route {
    pub fn new(points: impl IntoIterator<Item = Point>) -> Self {
        let mut points = points.into_iter();
        let Some(mut a) = points.next() else {
            return Self(Vec::new());
        };
        let mut legs = Vec::with_capacity(points.size_hint().0);
        for b in points {
            let dx = b[0] - a[0];
            let dy = b[1] - a[1];
            let len = hypot(dx, dy);
            if len > 1e-6 {
                legs.push(Leg {
                    x: a[0],
                    y: a[1],
                    dx,
                    dy,
                    len,
                    start: a[2],
                    duration: b[2] - a[2],
                });
            }
            a = b;
        }
        Self(legs)
    }

    pub fn has_legs(&self) -> bool {
        !self.0.is_empty()
    }

    // Keep only the legs near the tile, then scan each step in route order.
    // No step-by-leg distance matrix. A tie belongs to the first leg even
    // when another leg would satisfy the alignment or time limit.
    pub fn on_path(&self, steps: &[Step], limits: &Limits) -> bool {
        if steps.is_empty() {
            return false;
        }
        let (mut x0, mut y0, mut x1, mut y1) = (
            f64::INFINITY,
            f64::INFINITY,
            f64::NEG_INFINITY,
            f64::NEG_INFINITY,
        );
        for &[x, y, u, v] in steps {
            if x.is_nan() || y.is_nan() || u.is_nan() || v.is_nan() {
                return false;
            }
            x0 = x0.min(x).min(u);
            y0 = y0.min(y).min(v);
            x1 = x1.max(x).max(u);
            y1 = y1.max(y).max(v);
        }
        let tol = limits.metres;
        let near: Vec<_> = self
            .0
            .iter()
            .filter(|l| {
                let ex = l.x + l.dx;
                let ey = l.y + l.dy;
                l.x.max(ex) >= x0 - tol
                    && l.x.min(ex) <= x1 + tol
                    && l.y.max(ey) >= y0 - tol
                    && l.y.min(ey) <= y1 + tol
            })
            .collect();
        if near.is_empty() {
            return false;
        }
        steps.iter().any(|&[x, y, u, v]| {
            let mx = (x + u) * 0.5;
            let my = (y + v) * 0.5;
            let mut best = f64::INFINITY;
            let mut nearest = near[0];
            let mut foot = 0.;
            for &l in &near {
                let t = (((mx - l.x) * l.dx + (my - l.y) * l.dy) / (l.len * l.len)).clamp(0., 1.);
                let d = hypot(l.x + t * l.dx - mx, l.y + t * l.dy - my);
                if d.is_nan() {
                    return false;
                } // argmin selects the NaN, which fails the distance test
                if d < best {
                    best = d;
                    nearest = l;
                    foot = t;
                }
            }
            let l = nearest;
            let sx = u - x;
            let sy = v - y;
            best <= tol
                && ((sx * l.dx + sy * l.dy) / (hypot(sx, sy).max(1e-9) * l.len)).abs()
                    >= limits.alignment
                && l.start + foot * l.duration <= limits.seconds
        })
    }
}

pub struct Tile<S> {
    pub key: Key,
    pub distance: f64,
    pub building: bool,
    pub retry_at: f64,
    pub steps: S,
}

pub struct Pose {
    pub x: f64,
    pub y: f64,
    pub vx: f64,
    pub vy: f64,
    pub speed: f64,
}

/// Input is the unsent intersection of the current car route and the bridge snapshot.
/// A cooling or busy tile still needs plans. Keep searching for a promotion
/// after the plan slots fill, unless the lane already has enough work.
pub fn pick<S: IntoIterator<Item = Step>>(
    route: &Route,
    pose: Pose,
    mut tiles: Vec<Tile<S>>,
    limits: Limits,
    now: f64,
    inflight: usize,
) -> (Option<Key>, Vec<Key>) {
    let mut plan = Vec::new();
    let mut promote = None;
    tiles.retain(|t| t.distance <= limits.seconds * pose.speed);
    // NaNs were removed above. Equal distances (including signed zero) sort by key.
    tiles.sort_unstable_by(|a, b| {
        a.distance
            .partial_cmp(&b.distance)
            .unwrap()
            .then(a.key.cmp(&b.key))
    });
    let capped = inflight >= limits.slots;
    let ahead = |x: f64, y: f64| (x - pose.x) * pose.vx + (y - pose.y) * pose.vy >= 0.;
    let mut steps = Vec::new();
    for tile in tiles.into_iter().take(limits.tests) {
        if plan.len() >= limits.slots && (promote.is_some() || capped) {
            break;
        }
        steps.clear();
        steps.extend(
            tile.steps
                .into_iter()
                .filter(|&[x, y, u, v]| ahead(x, y) || ahead(u, v)),
        );
        if !route.on_path(&steps, &limits) {
            continue;
        }
        if plan.len() < limits.slots {
            plan.push(tile.key);
        }
        if promote.is_none() && !capped && !tile.building && tile.retry_at <= now {
            promote = Some(tile.key);
        }
    }
    (promote, plan)
}

#[cfg(test)]
mod tests {
    use super::*;
    const NORTH: Step = [0., 400., 0., 460.];
    const ACROSS: Step = [-10., 400., 10., 400.];

    fn limits() -> Limits {
        Limits {
            metres: 20.,
            alignment: 0.7,
            seconds: 30.,
            tests: 12,
            slots: 2,
        }
    }
    fn route() -> Route {
        Route::new([[0., 0., 0.], [0., 900., 30.]])
    }
    fn tile(id: i64) -> Tile<[Step; 1]> {
        Tile {
            key: (1, id),
            distance: 100.,
            building: false,
            retry_at: 0.,
            steps: [NORTH],
        }
    }
    fn choose(tiles: Vec<Tile<[Step; 1]>>, busy: usize) -> (Option<Key>, Vec<Key>) {
        pick(
            &route(),
            Pose {
                x: 0.,
                y: 0.,
                vx: 0.,
                vy: 30.,
                speed: 30.,
            },
            tiles,
            limits(),
            100.,
            busy,
        )
    }

    #[test]
    fn crossing_or_zero_length_is_not_a_deck_ahead() {
        assert!(!route().on_path(&[ACROSS, [0.; 4]], &limits()));
        assert!(!Route::new([[0.; 3], [0.; 3]]).has_legs());
        assert!(!route().on_path(&[], &limits()));
    }

    #[test]
    fn nearest_leg_wins_before_testing_its_direction_or_time() {
        let late = Route::new([[0., 0., 40.], [0., 900., 40.], [0., 0., 0.]]);
        assert!(!late.on_path(&[NORTH], &limits()));
        let cross = Route::new([
            [-20., 430., 0.],
            [20., 430., 1.],
            [0., 400., 2.],
            [0., 460., 3.],
        ]);
        assert!(!cross.on_path(&[NORTH], &limits()));
    }

    #[test]
    fn include_tolerance_and_eta_boundaries_in_either_direction() {
        let a = [20., 910., 20., 890.];
        assert!(route().on_path(&[a], &limits()));
        let mut l = limits();
        l.metres = 19.99;
        assert!(!route().on_path(&[a], &l));
        let mut l = limits();
        l.seconds = 29.99;
        assert!(!route().on_path(&[a], &l));
    }

    #[test]
    fn only_ahead_steps_count() {
        let mut t = tile(0);
        t.steps = [[0., -1., 0., -2.]];
        assert_eq!(choose(vec![t], 0), (None, vec![]));
        let mut t = tile(0);
        t.steps = [[0., -1., 0., 0.]];
        assert_eq!(choose(vec![t], 0), (Some((1, 0)), vec![(1, 0)]));
    }

    #[test]
    fn promotion_can_be_beyond_the_plan_limit() {
        let mut a = tile(1);
        a.building = true;
        let mut b = tile(2);
        b.retry_at = 101.;
        let mut c = tile(3);
        c.retry_at = 100.;
        assert_eq!(
            choose(vec![c, b, a], 1),
            (Some((1, 3)), vec![(1, 1), (1, 2)])
        );
        assert_eq!(choose(vec![tile(1)], 2), (None, vec![(1, 1)]));
    }

    #[test]
    fn route_cutoff_and_test_budget_apply_before_promotion() {
        let mut tiles: Vec<_> = (0..13).map(tile).collect();
        for t in &mut tiles[..12] {
            t.steps = [ACROSS];
        }
        assert_eq!(choose(tiles, 0), (None, vec![]));
        let mut a = tile(1);
        a.distance = f64::NAN;
        let mut b = tile(2);
        b.distance = 901.;
        let mut c = tile(3);
        c.distance = 900.;
        assert_eq!(choose(vec![a, b, c], 0), (Some((1, 3)), vec![(1, 3)]));
    }
}
