//! Terrain sample positions and the resulting item transforms. Sample order
//! is offset-major to preserve a single frame/elevation batch per operation.
use crate::dm::Dm;
pub type Point = [f64; 2];

pub struct Probe {
    pub east: Vec<f64>,
    pub north: Vec<f64>,
}
impl Probe {
    pub fn build<const K: usize>(
        indices: impl ExactSizeIterator<Item = usize>,
        get: impl Fn(usize) -> [Point; K],
    ) -> Self {
        let n = indices.len();
        let mut east = vec![0.; n * K];
        let mut north = vec![0.; n * K];
        for (i, k) in indices.enumerate() {
            for (b, [x, y]) in get(k).into_iter().enumerate() {
                east[b * n + i] = x;
                north[b * n + i] = y;
            }
        }
        Self { east, north }
    }
}

pub struct Vines {
    pub single: u8,
    pub along: f64,
    pub seg: f64,
    pub width: f64,
    pub max: f64,
}
impl Vines {
    fn length(&self, g: u8) -> f64 {
        if g == self.single {
            0.5 * self.seg - 0.3
        } else {
            0.5 * self.along - 1.
        }
    }
    pub fn probes(&self, g: u8, e: f64, n: f64, yaw: f64) -> [Point; 4] {
        let a = self.length(g);
        let w = self.width;
        let (c, s) = (yaw.to_radians().dcos(), yaw.to_radians().dsin());
        [
            [e + a * c, n + a * s],
            [e - a * c, n - a * s],
            [e - w * s, n + w * c],
            [e + w * s, n - w * c],
        ]
    }
    pub fn tilt(&self, groups: &[u8], which: &[usize], z: &[f64]) -> Vec<f64> {
        let mut out = vec![0.; 2 * groups.len()];
        let n = which.len();
        let degrees =
            |rise: f64, run: f64| rise.datan2(run).to_degrees().clamp(-self.max, self.max);
        for (i, &k) in which.iter().enumerate() {
            out[k] = degrees(z[i] - z[n + i], 2. * self.length(groups[k]));
            if groups[k] != self.single {
                out[groups.len() + k] = degrees(z[2 * n + i] - z[3 * n + i], 2. * self.width);
            }
        }
        out
    }
}

pub fn sink(
    mut z: Vec<f64>,
    height: &[f64],
    which: &[usize],
    samples: &[f64],
    [d, factor, max]: [f64; 3],
) -> Vec<f64> {
    let n = which.len();
    for (i, &k) in which.iter().enumerate() {
        let dx = samples[i] - samples[n + i];
        let dy = samples[2 * n + i] - samples[3 * n + i];
        let slope = dx.dhypot(dy) / (2. * d);
        let depth = factor * slope;
        z[k] -= if depth > max { max } else { depth } * height[k];
    }
    z
}

// The natural_cliff_* adapter and the tile path use the same shape rules.
pub fn cliff_probes(
    e: f64,
    n: f64,
    yaw: f64,
    h: f64,
    shapes: &[f64],
    tall_m: f64,
    probe: f64,
) -> [Point; 3] {
    let k = if h >= tall_m { 5 } else { 0 };
    let sc = h / shapes[k];
    let front = shapes[k + 2] * sc;
    let (bx, by) = (-yaw.to_radians().dsin(), yaw.to_radians().dcos());
    let (fx, fy) = (e - bx * front, n - by * front);
    [
        [fx, fy],
        [fx - bx * probe, fy - by * probe],
        [fx + bx * probe, fy + by * probe],
    ]
}

pub fn cliff_fit(
    h: f64,
    [zf, zb, zt]: [f64; 3],
    jitter: f64,
    shapes: &[f64],
    [tall_m, sink, over, max_h]: [f64; 4],
) -> (f64, f64) {
    let bottom = zf.min(zb) - sink - jitter * 0.5;
    let top = zt.max(bottom + h * 0.5) + over;
    let hh = (top - bottom).clamp(1., max_h);
    let k = if hh >= tall_m { 5 } else { 0 };
    (bottom + shapes[k + 1] * hh, hh)
}
