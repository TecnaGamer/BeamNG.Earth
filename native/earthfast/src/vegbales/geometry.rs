//! Field-ring preparation and placement using earthfast's deterministic maths.
use super::core::{Cell, Point, Rules, Windrows};
use crate::{
    dm::Dm,
    dmmatmul::dot1,
    vegclumps::{edge_axis_core, mix, Lattice},
};

const R: f64 = 6378137.;
const LAT_LIMIT: f64 = 85.0511287798066;

fn project([lon, lat]: Point) -> Point {
    [
        lon.to_radians() * R,
        (std::f64::consts::FRAC_PI_4 + lat.clamp(-LAT_LIMIT, LAT_LIMIT).to_radians() / 2.)
            .dtan()
            .dln()
            * R,
    ]
}

pub fn prepare(mut ring: Vec<Point>, minimum: f64) -> Option<(Vec<Point>, f64)> {
    if ring.len() < 3 {
        return None;
    }
    let last = ring[ring.len() - 1];
    // np.allclose(first, last) uses the second argument's magnitude.
    if (0..2).all(|i| (ring[0][i] - last[i]).abs() <= 1e-8 + 1e-5 * last[i].abs()) {
        ring.pop();
    }
    for p in &mut ring {
        *p = project(*p);
    }
    // Keep dnp.dot's reduction order. Summing edge differences instead
    // changes cancellation on small fields far from the projection origin.
    let mut x: Vec<_> = ring.iter().map(|p| p[0]).collect();
    let mut y: Vec<_> = ring.iter().map(|p| p[1]).collect();
    y.rotate_left(1);
    let a = dot1(&x, &y);
    y.rotate_right(1);
    x.rotate_left(1);
    let area = (a - dot1(&y, &x)).abs() * 0.5;
    (area >= minimum).then_some((ring, area))
}

pub struct Harvest {
    xy: Vec<Point>,
    sec: f64,
    key: i64,
    group: u8,
}

impl Harvest {
    pub fn select(xy: Vec<Point>, area: f64, id: u64, groups: [u8; 2], r: &Rules) -> Option<Self> {
        let lat =
            (2. * (xy.first()?[1] / R).dexp().datan() - std::f64::consts::FRAC_PI_2).to_degrees();
        let sec = 1. / lat.to_radians().dcos().max(0.05);
        let key = id as i64;
        if lat.abs() < 23.5 || area > r.max_area * sec * sec || mix(key, 0, 42) >= r.share {
            return None;
        }
        Some(Self {
            xy,
            sec,
            key,
            group: groups[usize::from(lat < 0.)],
        })
    }

    pub fn place(self, holes: Vec<Vec<Point>>, r: &Rules, cell: &mut Cell<'_>) {
        let Self {
            xy,
            sec,
            key,
            group,
        } = self;
        let u = edge_axis_core(&xy, r.window_deg);
        let random = |index, salt| mix(key, index, salt);
        let (along, across) = (r.along * sec, r.across * sec);
        let mut rings = vec![xy];
        for mut hole in holes {
            for p in &mut hole {
                *p = project(*p);
            }
            rings.push(hole);
        }
        let lattice = Lattice {
            rings: &rings,
            u,
            along,
            across,
            phase_a: random(1, 41) * along,
            phase_b: random(2, 41) * across,
        };
        let mut rows = Windrows {
            rules: r,
            sec,
            u,
            group,
            yaw: u.1.datan2(u.0).to_degrees(),
            sites: 0,
            kept: 0,
        };
        // Holes exclude lattice sites. Headland probes after jitter test
        // only the exterior ring, as in the original polygon.Path calls.
        lattice.visit(800, |_, _, p| {
            rows.place(cell, p, random, |q| lattice.inside_outer(q))
        });
    }
}
