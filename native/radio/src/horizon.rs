//! Terrain seen from the receiving antenna. Bearings start at north and turn
//! clockwise. Missing cached DEM samples are represented by NaN or absent ridges.

use crate::propagation::{unit, Service};
use libm::{atan2, exp, expm1, hypot, log10, sqrt, tan};

pub const DIRECTIONS: usize = 16;
pub const MAX_RADIAL_SAMPLES: usize = 40;
const EFFECTIVE_RADIUS_M: f64 = (4.0 / 3.0) * 6_371_000.0;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Ridge {
    angle_deg: f64,
    distance_m: f64,
}

impl Ridge {
    pub fn new(angle_deg: f64, distance_m: f64) -> Option<Self> {
        if angle_deg.abs() < 90.0 && distance_m > 1.0 && distance_m <= 40_000.0 {
            Some(Self {
                angle_deg,
                distance_m,
            })
        } else {
            None
        }
    }
    pub fn angle_deg(self) -> f64 {
        self.angle_deg
    }
    pub fn distance_m(self) -> f64 {
        self.distance_m
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Horizon(pub [Option<Ridge>; DIRECTIONS]);

impl Horizon {
    /// Heights in metres ASL, one row per bearing, nearest to farthest.
    /// Antenna elevation includes the local DEM height and mounting height.
    pub fn from_dem(
        antenna_asl_m: f64,
        distances_m: &[f64],
        heights_asl_m: &[f64],
    ) -> Option<Self> {
        let n = distances_m.len();
        if !(1..=MAX_RADIAL_SAMPLES).contains(&n)
            || heights_asl_m.len() != DIRECTIONS * n
            || !antenna_asl_m.is_finite()
        {
            return None;
        }
        let mut last = 1.0;
        for &d in distances_m {
            if !(last < d && d <= 40_000.0) {
                return None;
            }
            last = d;
        }
        let mut profile = Self::default();
        for (ridge, heights) in profile.0.iter_mut().zip(heights_asl_m.chunks_exact(n)) {
            for (&d, &z) in distances_m.iter().zip(heights) {
                if !z.is_finite() {
                    continue;
                }
                let height = z - antenna_asl_m - d * d / (2.0 * EFFECTIVE_RADIUS_M);
                let angle = atan2(height, d).to_degrees();
                if ridge.is_none_or(|old| angle > old.angle_deg) {
                    if let Some(candidate) = Ridge::new(angle, d) {
                        *ridge = Some(candidate);
                    }
                }
            }
        }
        Some(profile)
    }

    /// Unknown sectors retain their last sample until the receiver changes cell.
    pub fn follow(&mut self, target: &Self, dt_s: f64) {
        let k = -expm1(-dt_s.max(0.0) / 1.5);
        for (old, new) in self.0.iter_mut().zip(target.0) {
            if let Some(mut ridge) = new {
                if let Some(prev) = old {
                    ridge.angle_deg = prev.angle_deg + k * (ridge.angle_deg - prev.angle_deg);
                }
                *old = Some(ridge);
            }
        }
    }

    pub fn ridge(&self, bearing_deg: f64) -> Option<Ridge> {
        if !bearing_deg.is_finite() {
            return None;
        }
        let sector = bearing_deg.rem_euclid(360.0) / (360.0 / DIRECTIONS as f64);
        let i = sector as usize % DIRECTIONS;
        let fraction = sector.fract();
        // i and the wrapped neighbour are bounded by the fixed-size profile.
        match (self.0[i], self.0[(i + 1) % DIRECTIONS]) {
            (Some(a), Some(b)) => Some(Ridge {
                angle_deg: a.angle_deg + fraction * (b.angle_deg - a.angle_deg),
                distance_m: if fraction < 0.5 {
                    a.distance_m
                } else {
                    b.distance_m
                },
            }),
            (a, b) => a.or(b),
        }
    }

    /// Additional diffraction above the grazing loss already in the median field.
    pub fn loss_db(
        &self,
        service: Service,
        bearing_deg: f64,
        distance_km: f64,
        tower_m: f64,
    ) -> f64 {
        let Some(ridge) = self.ridge(bearing_deg) else {
            return 0.0;
        };
        let d = distance_km * 1000.0;
        let d1 = ridge.distance_m;
        if !d.is_finite()
            || !tower_m.is_finite()
            || d <= d1
            || distance_km <= 0.05
            || ridge.angle_deg <= 0.0
        {
            return 0.0;
        }
        let wavelength = match service {
            Service::Fm => 3.0,
            Service::Am => 300.0,
            Service::Wb => 1.85,
        };
        let los_slope = tower_m.max(10.0) / d - d / (2.0 * EFFECTIVE_RADIUS_M);
        let obstruction_m = d1 * (tan(ridge.angle_deg.to_radians()) - los_slope);
        let v = obstruction_m * sqrt(2.0 / wavelength * (1.0 / d1 + 1.0 / (d - d1)));
        (knife_edge_db(v) - knife_edge_db(0.0)).clamp(0.0, 45.0)
    }
}

/// ITU-R P.526 single knife-edge approximation J(ν), in dB.
pub fn knife_edge_db(v: f64) -> f64 {
    if v.is_nan() || v <= -0.78 {
        return 0.0;
    }
    let x = v.min(1e150) - 0.1;
    (6.9 + 20.0 * log10(hypot(x, 1.0) + x)).max(0.0)
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Cover {
    fraction: f64,
    tunnel_m: f64,
}

impl Cover {
    pub fn update(&mut self, fraction: f64, speed_mps: f64, dt_s: f64) {
        self.fraction = unit(fraction);
        let dt = if dt_s.is_finite() { dt_s.max(0.0) } else { 0.0 };
        if self.fraction >= 0.6 {
            if speed_mps.is_finite() {
                self.tunnel_m = (self.tunnel_m + speed_mps.max(0.0) * dt).min(120.0);
            }
        } else {
            self.tunnel_m *= exp(-dt / 0.35);
            if self.tunnel_m < 0.5 {
                self.tunnel_m = 0.0;
            }
        }
    }

    /// Effective depth saturates at 120 m (48 dB).
    pub fn tunnel_m(&self) -> f64 {
        self.tunnel_m
    }
    pub fn loss_db(&self, service: Service) -> f64 {
        let loss = 7.0 * self.fraction + 0.4 * self.tunnel_m;
        if service == Service::Am {
            1.4 * loss
        } else {
            loss
        }
    }
}
