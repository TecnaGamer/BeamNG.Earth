//! Geometry and sampling use the server's shared deterministic math.
use super::core::*;
use crate::{
    dm::Dm,
    junctionsnap::np_sum,
    vegclumps::{edge_axis_core, mix},
};

pub fn lonlat([x, y]: Point) -> Point {
    let r = 6378137.;
    [
        (x / r).to_degrees(),
        (2. * (y / r).dexp().datan() - std::f64::consts::FRAC_PI_2).to_degrees(),
    ]
}

pub struct Slope {
    pub spacing: f64,
    pub samples: usize,
    pub distance: f64,
    pub threshold: f64,
    pub snap: f64,
    pub edge: f64,
    pub pct: f64,
}
pub struct Fall {
    pub axis: Point,
    pub slope: f64,
    pub east: Vec<f64>,
    pub north: Vec<f64>,
}

impl Slope {
    pub fn queries(&self, field: &Field, area: f64, sec: f64) -> Option<(Vec<f64>, Vec<f64>)> {
        let step = (self.spacing * sec).max((area / self.samples as f64).sqrt());
        let points = field.samples(step);
        if points.len() < 3 {
            return None;
        }
        let mut lat = Vec::with_capacity(4 * points.len());
        let mut lon = Vec::with_capacity(4 * points.len());
        let d = self.distance * sec;
        for [a, b] in [[d, 0.], [-d, 0.], [0., d], [0., -d]] {
            for &[x, y] in &points {
                let [lo, la] = lonlat([x + a, y + b]);
                lat.push(la);
                lon.push(lo);
            }
        }
        Some((lat, lon))
    }
    pub fn fall(&self, z: &[f64]) -> Fall {
        let n = z.len() / 4;
        let gradients = |i: usize| {
            (0..n)
                .map(|j| (z[i + j] - z[i + n + j]) / (2. * self.distance))
                .collect::<Vec<_>>()
        };
        let east = gradients(0);
        let north = gradients(2 * n);
        let mut values = vec![0.; n];
        let mut mean = |f: fn(f64, f64) -> f64| {
            for i in 0..n {
                values[i] = f(east[i], north[i]);
            }
            np_sum(&values) / n as f64
        };
        // The principal axis of the structure tensor is unchanged when
        // downhill reverses on the far side of a crest.
        let xx = mean(|x, _| x * x);
        let yy = mean(|_, y| y * y);
        let xy = mean(|x, y| x * y);
        let angle = 0.5 * (2. * xy).datan2(xx - yy);
        let axis = canonical([angle.dcos(), angle.dsin()]);
        let slope = mean(|x, y| (x * x + y * y).sqrt());
        Fall {
            axis,
            slope,
            east,
            north,
        }
    }
    pub fn axis(&self, field: &Field, fall: Option<Fall>) -> (Point, f64) {
        let (x, y) = edge_axis_core(&field.outer.points, self.edge);
        let edge = [x, y];
        let Some(f) = fall else { return (edge, 0.) };
        let u = if f.slope < self.threshold
            || dot(edge, f.axis).abs() >= self.snap.to_radians().dcos()
        {
            edge
        } else {
            f.axis
        };
        let run = f
            .east
            .into_iter()
            .zip(f.north)
            .map(|(e, n)| dot([e, n], u).abs())
            .collect();
        (u, percentile(run, self.pct))
    }
}

pub struct Config {
    pub layout: Layout,
    pub slope: Slope,
    pub groups: [u8; 2],
    pub limit: usize,
    pub height: f64,
}
pub struct Item {
    pub pos: Point,
    pub yaw: f32,
    pub rank: f32,
    pub group: u8,
    order: usize,
}
#[derive(Default)]
pub struct Cell {
    items: Vec<Item>,
    order: usize,
}
impl Cell {
    fn trim(&mut self, limit: usize) {
        if self.items.len() > limit {
            self.items.select_nth_unstable_by(limit, |a, b| {
                a.rank.total_cmp(&b.rank).then(a.order.cmp(&b.order))
            });
            self.items.truncate(limit);
        }
    }
    pub fn finish(mut self, limit: usize) -> Vec<Item> {
        if self.order > limit {
            self.trim(limit);
            self.items.sort_unstable_by_key(|p| p.order)
        }
        self.items
    }
}

impl Config {
    pub fn final_height(&self, i: usize) -> f32 {
        (self.height * (0.95 + 0.1 * mix(i as i64, 7, 33))) as f32
    }
    #[allow(clippy::too_many_arguments)]
    pub fn plant(
        &self,
        field: &Field,
        sec: f64,
        fall: Option<Fall>,
        key: u64,
        mask: Option<&Mask<'_>>,
        bounds: Option<Bounds>,
        out: &mut Cell,
    ) {
        let (u, run) = self.slope.axis(field, fall);
        let pitch = run_cos(run);
        let along = (self.layout.along - self.layout.join) * pitch * sec;
        let across = self.layout.across * sec;
        let phase = mix(key as i64, 2, 31) * across;
        let rows = Rows {
            layout: self.layout,
            extent: &field.outer.points,
            field,
            mask,
            u,
            phase,
            sec,
            pitch,
        };
        let Some(groups) = rows.groups(mix(key as i64, 1, 31) * along) else {
            return;
        };
        let angle = u[1].datan2(u[0]).to_degrees();
        let mut emit = |pos: Point, group: u8| {
            let [x, y] = pos;
            if let Some([x0, y0, x1, y1]) = bounds {
                if !(x >= x0 && x < x1 && y > y0 && y <= y1) {
                    return;
                }
            }
            let qx = (x * 10.).floor() as i64;
            let qy = (y * 10.).floor() as i64;
            let u = mix(qx ^ key as i64, qy, 32);
            let yaw = (angle + if u < 0.5 { 180. } else { 0. }) as f32;
            let rank = (u * 0.15) as f32;
            out.items.push(Item {
                pos,
                yaw,
                rank,
                group,
                order: out.order,
            });
            out.order += 1;
            if out.items.len() >= self.limit.saturating_mul(2) {
                out.trim(self.limit)
            }
        };
        for &p in &groups {
            emit(p, self.groups[0]);
        }
        // Keep groups outside this cell for the occupancy pass: they can
        // still suppress single-row segments on our side of the boundary.
        rows.fill(&groups, |p| emit(p, self.groups[1]));
    }
}
