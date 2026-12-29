//! Projection and deterministic arithmetic from the shared map kernels.
use super::core::*;
use crate::{
    dm::Dm,
    dmmatmul::dot1,
    geotiles::{ecef_to_geo, geo_to_ecef, Frame, MAX_LAT},
    junctionsnap::np_sum,
    py_hypot,
    vegclumps::{inside_edges, mix},
};
const R: f64 = 6378137.;

fn project([lon, lat]: Point) -> Point {
    [
        lon.to_radians() * R,
        (std::f64::consts::FRAC_PI_4 + lat.clamp(-MAX_LAT, MAX_LAT).to_radians() / 2.)
            .dtan()
            .dln()
            * R,
    ]
}
fn unproject([x, y]: Point) -> Point {
    [
        (x / R).to_degrees(),
        (2. * (y / R).dexp().datan() - std::f64::consts::FRAC_PI_2).to_degrees(),
    ]
}

pub struct Field {
    pub xy: Vec<Point>,
    frame: Option<Frame>,
    area: f64,
    holes: Vec<Vec<Point>>,
}
impl Field {
    pub fn new(ring: &[Point], holes: Vec<Vec<Point>>, rules: Rules) -> Option<Self> {
        let ring = open(ring);
        if ring.len() < 3 {
            return None;
        }
        let frame = rules.farm.then(|| {
            let mean = |k: usize| {
                np_sum(&ring.iter().map(|p| p[k]).collect::<Vec<_>>()) / ring.len() as f64
            };
            Frame::new(mean(1), mean(0))
        });
        let xy: Vec<_> = ring
            .iter()
            .map(|&p| {
                if let Some(f) = &frame {
                    let [e, n, _] = f.to_enu(geo_to_ecef(p[1], p[0], 0.));
                    [e, n]
                } else {
                    project(p)
                }
            })
            .collect();
        // Preserve the two dnp.dot reductions before subtracting, including
        // their rounding for small parcels far from the projection origin.
        let dot = |k: usize| {
            let a: Vec<_> = xy.iter().map(|p| p[k]).collect();
            let b: Vec<_> = xy
                .iter()
                .cycle()
                .skip(1)
                .take(xy.len())
                .map(|p| p[1 - k])
                .collect();
            dot1(&a, &b)
        };
        let area = (dot(0) - dot(1)).abs() * 0.5;
        if area < rules.min_area {
            return None;
        }
        let holes = holes
            .into_iter()
            .map(|ring| ring.into_iter().map(project).collect())
            .collect();
        Some(Self {
            xy,
            frame,
            area,
            holes,
        })
    }

    pub fn plant(
        &self,
        rules: Rules,
        key: u64,
        phase: f64,
        mask: Option<&Mask<'_>>,
        bounds: Option<[f64; 4]>,
        cell: &mut Cell,
    ) {
        let direction = axis(&self.xy, py_hypot);
        let angle = direction[1].datan2(direction[0]).to_degrees();
        let field = Parcel {
            points: &self.xy,
            direction,
            area: self.area,
            angle,
            phase,
        };
        let random = |i: usize, salt| mix(key as i64, i as i64, salt);
        let outer = Ring::new(&self.xy);
        let holes: Vec<_> = self.holes.iter().map(|r| Ring::new(r)).collect();
        let inside = |p| outer.contains(p) && !holes.iter().any(|hole| hole.contains(p));
        let blocked = |p| mask.is_some_and(|m| m.blocked(p));
        // The two callers clip on different grids: orchard bounds and
        // obstructions in Mercator, farm cell boundaries in lon/lat.
        if let Some(frame) = &self.frame {
            rules.plant(field, cell, random, inside, |[e, n]| {
                let [x, y, z] = frame.from_enu([e, n, 0.]);
                let (lat, lon, _) = ecef_to_geo(x, y, z);
                let p = [lon, lat];
                (bounds.is_none_or(|b| within(p, b)) && !blocked(project(p))).then_some(p)
            });
        } else {
            let bbox = bounds.map(|[w, s, e, n]| {
                let [x0, y0] = project([w, s]);
                let [x1, y1] = project([e, n]);
                [x0, y0, x1, y1]
            });
            rules.plant(field, cell, random, inside, |p| {
                (!blocked(p) && bbox.is_none_or(|b| within(p, b))).then(|| unproject(p))
            });
        }
    }
}

// Avoid scanning long parcel boundaries for each point of a dense grid.
// Each horizontal band holds only the edges whose y interval overlaps it.
// Bound storage even for self-intersecting or nearly vertical rings.
struct Ring<'a> {
    points: &'a [Point],
    bands: Vec<Vec<usize>>,
    low: f64,
    step: f64,
}
impl<'a> Ring<'a> {
    fn new(points: &'a [Point]) -> Self {
        let mut ring = Self {
            points,
            bands: Vec::new(),
            low: 0.,
            step: 1.,
        };
        if points.len() < 24 {
            return ring;
        }
        let low = points.iter().map(|p| p[1]).fold(f64::INFINITY, f64::min);
        let high = points
            .iter()
            .map(|p| p[1])
            .fold(f64::NEG_INFINITY, f64::max);
        if high <= low {
            return ring;
        }
        let n = (points.len() / 4).min(256);
        ring.low = low;
        ring.step = (high - low) / n as f64;
        ring.bands.resize_with(n, Vec::new);
        let mut remaining = points.len().saturating_mul(8);
        for i in 0..points.len() {
            let a = ring.band(points[i][1]);
            let b = ring.band(points[(i + 1) % points.len()][1]);
            let span = &mut ring.bands[a.min(b)..=a.max(b)];
            if span.len() > remaining {
                ring.bands.clear();
                break;
            }
            remaining -= span.len();
            for band in span {
                band.push(i);
            }
        }
        ring
    }
    fn band(&self, y: f64) -> usize {
        (((y - self.low) / self.step) as usize).min(self.bands.len() - 1)
    }
    fn contains(&self, [x, y]: Point) -> bool {
        if self.bands.is_empty() {
            inside_edges(self.points, x, y, 0..self.points.len())
        } else {
            inside_edges(self.points, x, y, self.bands[self.band(y)].iter().copied())
        }
    }
}
