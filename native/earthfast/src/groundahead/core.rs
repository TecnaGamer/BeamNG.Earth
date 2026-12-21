//! Straight-flight clearance for the mod's altitude rule. While the car
//! is high above the ground the game can pause moving the physics block.
use crate::{e2g_one, g2e_one, py_hypot};

pub const ZOOM: u32 = 11;
pub const MARGIN: f64 = 30.; // coarse elevation samples smooth peaks
const RADIUS: f64 = 250.;
const STEP_S: f64 = 0.5;
const AHEAD_S: f64 = 10.;
const MAX_PATH: f64 = 4000.;

pub struct Frame {
    pub origin: [f64; 3],
    pub rot: [[f64; 3]; 3],
}

fn steps(vx: f64, vy: f64) -> Option<usize> {
    let speed = py_hypot(vx, vy);
    if speed.is_nan() {
        return None;
    }
    let end = if speed * AHEAD_S <= MAX_PATH {
        AHEAD_S
    } else {
        MAX_PATH / speed
    };
    // Match arange's half-open end even on a half-second boundary.
    Some(((end + 1e-9) / STEP_S).ceil() as usize)
}

impl Frame {
    /// Project the 3x3 grid at each step directly to the two DEM input
    /// buffers. Each row runs west to east, nearest time first.
    pub fn path(&self, x: f64, y: f64, vx: f64, vy: f64) -> Option<(Vec<f64>, Vec<f64>)> {
        let n = steps(vx, vy)?;
        let (mut lat, mut lon) = (Vec::with_capacity(n * 9), Vec::with_capacity(n * 9));
        for i in 0..n {
            let t = i as f64 * STEP_S;
            let (px, py) = (x + vx * t, y + vy * t);
            for dy in [-RADIUS, 0., RADIUS] {
                for dx in [-RADIUS, 0., RADIUS] {
                    let (la, lo, _) = e2g_one(px + dx, py + dy, 0., &self.origin, &self.rot);
                    lat.push(la);
                    lon.push(lo);
                }
            }
        }
        Some((lat, lon))
    }

    /// Convert the sampled heights back to frame Z to include curvature.
    /// Reduce in place without allocating three full ENU vectors.
    pub fn highest(&self, lat: &[f64], lon: &[f64], hs: &[f64]) -> Option<f64> {
        if lat.is_empty() || lat.len() != lon.len() || (hs.len() != 1 && hs.len() != lat.len()) {
            return None;
        }
        let mut highest = f64::NEG_INFINITY;
        for (i, (&la, &lo)) in lat.iter().zip(lon).enumerate() {
            let h = if hs.len() == 1 { hs[0] } else { hs[i] };
            let z = g2e_one(la, lo, h, &self.origin, &self.rot).2;
            if z.is_nan() {
                return Some(z);
            }
            highest = highest.max(z);
        }
        Some(highest + MARGIN)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn path_limit_and_endpoint() {
        assert_eq!(steps(0., 0.), Some(21));
        assert_eq!(steps(400., 0.), Some(21));
        assert_eq!(steps(300., 400.), Some(17));
        assert_eq!(steps(-8001., 0.), Some(1));
        assert_eq!(steps(f64::NAN, 1.), None);
    }

    #[test]
    fn flat_equator_and_missing_heights() {
        let f = Frame {
            origin: [6378137., 0., 0.],
            rot: [[0., 1., 0.], [0., 0., 1.], [1., 0., 0.]],
        };
        let (la, lo) = f.path(0., 0., 0., 0.).unwrap();
        assert_eq!(la.len(), 189);
        assert!(lo[0] < lo[1] && lo[1] < lo[2] && la[0] < la[3]);
        assert_eq!(f.highest(&la, &lo, &[0.]), Some(MARGIN));
        assert_eq!(f.highest(&la, &lo, &[0., 0.]), None);
        assert!(f.highest(&la, &lo, &[f64::NAN]).unwrap().is_nan());
    }
}
