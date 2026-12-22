//! WGS84 gravity at the player's geodetic location. Keep the original
//! coordinates for the movement thresholds, rounding only on the wire.
pub mod cache;
pub mod model;
pub mod raw;
use crate::geodesy::{distance, e2g_one, Frame, Point};

const A: f64 = 6378137.;
const F: f64 = 1. / 298.257223563;
const B: f64 = A * (1. - F);
const E2: f64 = F * (2. - F);
const GM: f64 = 3.986004418e14;
const OMEGA: f64 = 7.292115e-5;
const GAMMA_E: f64 = 9.7803253359;
const GAMMA_P: f64 = 9.8321849378;
const K: f64 = B * GAMMA_P / (A * GAMMA_E) - 1.;
const M_RATIO: f64 = (OMEGA * OMEGA) * (A * A) * B / GM;

/// Somigliana's formula with the second-order free-air correction (TR8350.2).
pub fn normal_gravity(lat: f64, height: f64) -> f64 {
    let s = libm::sin(lat.to_radians());
    let s2 = s * s;
    let g0 = GAMMA_E * (1. + K * s2) / (1. - E2 * s2).sqrt();
    g0 * (1. - 2. / A * (1. + F + M_RATIO - 2. * F * s2) * height + 3. * height * height / (A * A))
}

pub fn free_air_gradient(lat: f64) -> f64 {
    let s = libm::sin(lat.to_radians());
    -2. * normal_gravity(lat, 0.) / A * (1. + F + M_RATIO - 2. * F * (s * s))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    Normal,
    Egm2008,
}

#[derive(Clone, Copy, Debug)]
pub struct Reading {
    pub position: Point,
    pub g: f64,
    pub source: Source,
}

impl Reading {
    pub fn normal(position: Point) -> Option<Self> {
        let (lat, lon, h) = position;
        let g = normal_gravity(lat, h);
        [lat, lon, h, g]
            .iter()
            .all(|v| v.is_finite())
            .then_some(Self {
                position,
                g,
                source: Source::Normal,
            })
    }

    pub fn due(&self, (lat, lon, h): Point, source: Source) -> bool {
        let (a, b, height) = self.position;
        self.source != source
            || (h - height).abs() > 200.
            || ((a != lat || b != lon) && distance(a, lat, lon - b) > 2000.)
    }
}

/// Convert all three components in the frame of the original pose, including
/// delayed poses after a rebase. The camera position is unrelated.
pub fn location(frame: &Frame, (x, y, z): Point) -> Option<Point> {
    let (lat, lon, h) = e2g_one(x, y, z, &frame.origin, &frame.rotation);
    (lat.is_finite() && lon.is_finite() && h.is_finite()).then_some((lat, lon, h))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wgs84_surface_and_gradient() {
        assert_eq!(normal_gravity(0., 0.), GAMMA_E);
        assert!((normal_gravity(90., 0.) - GAMMA_P).abs() < 2e-15);
        assert_eq!(normal_gravity(43., 1300.), normal_gravity(-43., 1300.));
        assert!(
            (normal_gravity(43., 1.) - normal_gravity(43., -1.) - 2. * free_air_gradient(43.))
                .abs()
                < 4e-15
        );
        assert!(Reading::normal((0., 1., f64::MAX)).is_none());
    }

    #[test]
    fn only_strict_crossings_and_source_changes_are_due() {
        let r = Reading::normal((0., 179.999, 500.)).unwrap();
        assert!(!r.due((0., -179.999, 700.), Source::Normal));
        assert!(r.due((0., -179.999, 299.99), Source::Normal));
        assert!(r.due((0.018, 179.999, 500.), Source::Normal));
        assert!(!r.due((0.017, 179.999, 500.), Source::Normal));
        assert!(r.due(r.position, Source::Egm2008));
    }
}
