//! The pack's axis (a main avenue, axis.json) in an equirectangular frame, the signed offset to it, and
//! the heritage polygons. A pack without an axis has no corridor: `offset` is always None.
use crate::dm::Dm;
use crate::citypack::tables::{inside, Corridor};

const R: f64 = 6371008.8; // m, the mean Earth radius

pub struct Frame {
    lat0: f64,
    lon0: f64,
    kx: f64,
    ky: f64,
    xy: Vec<[f64; 2]>,
    len: Vec<f64>,
    buffer_m: f64,
    bbox: [f64; 4], // lat0, lon0, lat1, lon1
    heritage: Vec<(String, Vec<[f64; 2]>, [f64; 4])>,
}

impl std::fmt::Debug for Frame {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Frame({} axis points)", self.xy.len())
    }
}

fn mean(v: impl Iterator<Item = f64>, n: usize) -> f64 {
    v.sum::<f64>() / n as f64 // shortcut: numpy's pairwise sum differs by an ulp of a degree (1e-9 m); fine to 1e-6
}

impl Frame {
    /// `origin` (lat, lon): the frame's origin when there is no axis (the axis' mean point otherwise).
    pub fn new(c: &Corridor, origin: (f64, f64)) -> Frame {
        let n = c.axis.len();
        let (lat0, lon0) = if n == 0 {
            origin
        } else {
            (mean(c.axis.iter().map(|p| p[1]), n), mean(c.axis.iter().map(|p| p[0]), n))
        };
        let kx = lat0.to_radians().dcos() * R * std::f64::consts::PI / 180.0;
        let ky = R * std::f64::consts::PI / 180.0;
        let to = |lat: f64, lon: f64| [(lon - lon0) * kx, (lat - lat0) * ky];
        let xy: Vec<[f64; 2]> = c.axis.iter().map(|p| to(p[1], p[0])).collect();
        let len = xy.windows(2).map(|w| (w[1][0] - w[0][0]).dhypot(w[1][1] - w[0][1])).collect();
        let fold = |i: usize, f: fn(f64, f64) -> f64, init: f64| c.axis.iter().map(|p| p[i]).fold(init, f);
        let bbox = [
            fold(1, f64::min, f64::INFINITY) - c.buffer_m / ky,
            fold(0, f64::min, f64::INFINITY) - c.buffer_m / kx,
            fold(1, f64::max, f64::NEG_INFINITY) + c.buffer_m / ky,
            fold(0, f64::max, f64::NEG_INFINITY) + c.buffer_m / kx,
        ];
        let heritage = c
            .heritage_osm
            .iter()
            .map(|(name, ring)| {
                let r: Vec<[f64; 2]> = ring.iter().map(|p| to(p[1], p[0])).collect();
                let b = r.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY], |b, p| {
                    [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])]
                });
                (name.clone(), r, b)
            })
            .collect();
        Frame { lat0, lon0, kx, ky, xy, len, buffer_m: c.buffer_m, bbox, heritage }
    }

    fn to_xy(&self, lat: f64, lon: f64) -> [f64; 2] {
        [(lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky]
    }

    /// Offset in metres from the axis (north / left positive), or None outside the corridor.
    pub fn offset(&self, lat: f64, lon: f64) -> Option<f64> {
        let b = self.bbox;
        if !(b[0] <= lat && lat <= b[2] && b[1] <= lon && lon <= b[3]) {
            return None;
        }
        let p = self.to_xy(lat, lon);
        let (mut best, mut bi) = (f64::INFINITY, 0);
        for i in 0..self.len.len() {
            let (a, d) = (self.xy[i], [self.xy[i + 1][0] - self.xy[i][0], self.xy[i + 1][1] - self.xy[i][1]]);
            let t = (((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / (self.len[i] * self.len[i]).max(1e-9)).clamp(0.0, 1.0);
            let dist = (p[0] - (a[0] + d[0] * t)).dhypot(p[1] - (a[1] + d[1] * t));
            if dist < best {
                best = dist;
                bi = i;
            }
        }
        if best > self.buffer_m {
            return None;
        }
        let (a, d) = (self.xy[bi], [self.xy[bi + 1][0] - self.xy[bi][0], self.xy[bi + 1][1] - self.xy[bi][1]]);
        let side = d[0] * (p[1] - a[1]) - d[1] * (p[0] - a[0]);
        Some(best.copysign(side))
    }

    /// The name of the OSM heritage polygon holding the point.
    pub fn heritage_at(&self, lat: f64, lon: f64) -> Option<&str> {
        let [x, y] = self.to_xy(lat, lon);
        self.heritage
            .iter()
            .find(|(_, ring, b)| b[0] <= x && x <= b[2] && b[1] <= y && y <= b[3] && inside(ring, x, y))
            .map(|h| h.0.as_str())
    }
}
