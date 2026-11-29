//! Median broadcast fields in dBµV/m. Coordinates are geographic degrees,
//! east positive. UTC is supplied by the caller (including the game's clock).

use libm::{asin, atan2, cos, exp, hypot, log, log10, pow, sin, sqrt, tan};

const EARTH_KM: f64 = 6371.0088;
const NO_FIELD: f64 = -200.0;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd)]
pub enum Service {
    Fm,
    Am,
    Wb,
}

#[derive(Clone, Copy, Debug)]
pub struct Position {
    lat: f64,
    lon: f64,
    // Earth-centred unit vector, also used for path midpoints and shadowing.
    xyz: [f64; 3],
}

impl Position {
    pub fn new(latitude_deg: f64, longitude_deg: f64) -> Option<Self> {
        if !(-90.0..=90.0).contains(&latitude_deg) || !(-180.0..=180.0).contains(&longitude_deg) {
            return None;
        }
        let lat = latitude_deg.to_radians();
        let lon = longitude_deg.to_radians();
        Some(Self {
            lat,
            lon,
            xyz: [cos(lat) * cos(lon), cos(lat) * sin(lon), sin(lat)],
        })
    }

    // A 64 km cube in Earth-centred coordinates. Sites within 60 km
    // always occupy the same or neighbouring cubes, even across the date line.
    #[cfg(feature = "db")]
    pub(crate) fn match_cell(self) -> [i16; 3] {
        self.xyz
            .map(|axis| libm::floor(axis * EARTH_KM / 64.0) as i16)
    }

    pub fn distance_km(self, other: Self) -> f64 {
        // Chord length is well conditioned for the metre-scale teleport and terrain inputs.
        let [x, y, z] = self.xyz;
        let [a, b, c] = other.xyz;
        2.0 * EARTH_KM * asin((0.5 * hypot(hypot(x - a, y - b), z - c)).min(1.0))
    }

    pub fn bearing_deg(self, other: Self) -> f64 {
        let dl = other.lon - self.lon;
        atan2(
            sin(dl) * cos(other.lat),
            cos(self.lat) * sin(other.lat) - sin(self.lat) * cos(other.lat) * cos(dl),
        )
        .to_degrees()
        .rem_euclid(360.0)
    }
}

/// NOAA Solar Calculator (Meeus spreadsheet equations, as in native/viewer/web/sky.js).
/// The direction is geometric, before atmospheric refraction. Compute it once per UTC instant.
#[derive(Clone, Copy, Debug)]
pub struct Sun([f64; 3]);

impl Sun {
    pub fn at_utc(unix_seconds: i64) -> Self {
        let t = (unix_seconds as f64 / 86400.0 - 10957.5) / 36525.0;
        let l = (280.46646 + t * (36000.76983 + t * 0.0003032)).to_radians();
        let m = (357.52911 + t * (35999.05029 - 0.0001537 * t)).to_radians();
        let e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t);
        let center = sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t))
            + sin(2.0 * m) * (0.019993 - 0.000101 * t)
            + sin(3.0 * m) * 0.000289;
        let omega = (125.04 - 1934.136 * t).to_radians();
        let lambda = l + (center - 0.00569 - 0.00478 * sin(omega)).to_radians();
        let seconds = 21.448 - t * (46.815 + t * (0.00059 - 0.001813 * t));
        let tilt = (23.0 + (26.0 + seconds / 60.0) / 60.0 + 0.00256 * cos(omega)).to_radians();
        let decl = asin(sin(tilt) * sin(lambda));
        let half_tan = tan(tilt / 2.0);
        let y = half_tan * half_tan;
        let equation = y * sin(2.0 * l) - 2.0 * e * sin(m) + 4.0 * e * y * sin(m) * cos(2.0 * l)
            - 0.5 * y * y * sin(4.0 * l)
            - 1.25 * e * e * sin(2.0 * m);
        let utc_deg = unix_seconds.rem_euclid(86400) as f64 / 240.0;
        let longitude = (180.0 - utc_deg).to_radians() - equation;
        Self([
            cos(decl) * cos(longitude),
            cos(decl) * sin(longitude),
            sin(decl),
        ])
    }

    fn elevation(self, [x, y, z]: [f64; 3]) -> f64 {
        let [a, b, c] = self.0;
        asin((a * x + b * y + c * z).clamp(-1.0, 1.0)).to_degrees()
    }

    pub fn elevation_deg(self, at: Position) -> f64 {
        self.elevation(at.xyz)
    }

    /// Dusk ramps from zero at sunset to full skywave at −12° at the great-circle midpoint.
    pub fn path_night(self, rx: Position, tx: Position) -> f64 {
        let [x, y, z] = rx.xyz;
        let [a, b, c] = tx.xyz;
        let len = hypot(hypot(x + a, y + b), z + c);
        // Antipodes have no unique path midpoint and are outside skywave reach.
        if len < 1e-12 {
            return 0.0;
        }
        let el = self.elevation([(x + a) / len, (y + b) / len, (z + c) / len]);
        (-el / 12.0).clamp(0.0, 1.0)
    }
}

/// Reference field is 60 dBµV/m at 27.9 km for 6 kW and 100 m.
/// The equal-height A/C3 pair sets the log-distance slope. B, C1 and C
/// set the successive log-height corrections after subtracting ERP and
/// horizon loss. The calibration radii centre the reference table's two
/// columns. Doubling ERP always adds 3.01 dB above the model floor.
pub fn fm_field_dbu(erp_kw: f64, haat_m: f64, distance_km: f64) -> f64 {
    if !(erp_kw.is_finite()
        && erp_kw > 0.0
        && haat_m.is_finite()
        && distance_km.is_finite()
        && distance_km >= 0.0)
    {
        return NO_FIELD;
    }
    let h = haat_m.clamp(10.0, 10000.0);
    let (reference_h, offset, slope) = if h <= 150.0 {
        (100.0, 0.0, 12.93017)
    } else if h <= 299.0 {
        (150.0, 2.27689, 8.73412)
    } else {
        (299.0, 4.89346, 13.48436)
    };
    let height_gain = offset + slope * log10(h / reference_h);
    let d = distance_km.max(0.3);
    let horizon = 4.12 * (sqrt(h) + 3.0);
    let beyond = (d / horizon - 0.7).max(0.0);
    (60.0 + 10.0 * log10(erp_kw / 6.0) + height_gain
        - 40.82079 * log10(d / 27.9)
        - 8.0 * beyond * beyond)
        .max(NO_FIELD)
}

pub fn am_ground_dbu(kw: f64, frequency_khz: u32, distance_km: f64) -> f64 {
    if !(kw.is_finite() && kw > 0.0 && distance_km.is_finite() && distance_km >= 0.0) {
        return NO_FIELD;
    }
    let d = distance_km.max(0.5);
    let alpha = 0.014 * pow(f64::from(frequency_khz.max(500)) / 1000.0, 1.1);
    // 300 sqrt(kW) mV/m at 1 km; compute in log space through deep attenuation.
    (20.0 * log10(300_000.0 * sqrt(kw) / d) - (20.0 * std::f64::consts::LOG10_E) * alpha * d)
        .max(NO_FIELD)
}

/// Median skywave alone. night is the fractional illumination loss in amplitude.
pub fn am_sky_dbu(kw: f64, distance_km: f64, night: f64) -> f64 {
    if !(kw.is_finite()
        && kw >= 0.5
        && distance_km.is_finite()
        && distance_km > 120.0
        && night > 0.0
        && night.is_finite())
    {
        return NO_FIELD;
    }
    let log_distance = log(distance_km / 700.0) / 0.8;
    let envelope = exp(-0.5 * log_distance * log_distance);
    let onset = ((distance_km - 120.0) / 250.0).min(1.0);
    (20.0 * log10(96.0 * sqrt(kw) * envelope * onset * night.min(1.0))).max(NO_FIELD)
}

pub(crate) fn am_field_dbu(kw: f64, khz: u32, km: f64, night: f64, sky_fade_db: f64) -> f64 {
    let ground = am_ground_dbu(kw, khz, km);
    let sky = am_sky_dbu(kw, km, night);
    if sky <= NO_FIELD {
        return ground;
    }
    let sky = sky + sky_fade_db;
    ground.max(sky)
        + 10.0 * libm::log1p(pow(10.0, -(ground - sky).abs() / 10.0)) * std::f64::consts::LOG10_E
}

pub fn quality(service: Service, field_dbu: f64, night: f64) -> f64 {
    let (lo, hi) = match service {
        Service::Fm => (34.0, 60.0),
        Service::Am => (42.0 + 1.5 * unit(night), 66.0),
        Service::Wb => (28.0, 52.0),
    };
    unit((field_dbu - lo) / (hi - lo))
}

pub(crate) fn unit(value: f64) -> f64 {
    if value.is_finite() {
        value.clamp(0.0, 1.0)
    } else {
        0.0
    }
}

/// Conservative pruning radius with 8 dB of shadowing headroom. Search the
/// falling side of the distant AM lobe separately from the local groundwave.
pub fn reach_km(service: Service, kw: f64, haat_m: f64, khz: u32) -> f64 {
    fn outer(start: f64, field: impl Fn(f64) -> f64, floor: f64) -> f64 {
        if field(start) < floor {
            return 0.0;
        }
        let (mut lo, mut hi) = (start, 4000.0);
        for _ in 0..32 {
            let mid = (lo + hi) * 0.5;
            if field(mid) < floor {
                hi = mid;
            } else {
                lo = mid;
            }
        }
        hi
    }
    match service {
        Service::Am if kw >= 0.5 => {
            // If each component is below the power-sum half (−3.01 dB),
            // their sum is below the floor, including between the lobes.
            let half = 34.0 - 10.0 * std::f64::consts::LOG10_2;
            outer(0.0, |d| am_ground_dbu(kw, khz, d), half).max(outer(
                700.0,
                |d| am_sky_dbu(kw, d, 1.0),
                half,
            ))
        }
        Service::Am => outer(0.0, |d| am_ground_dbu(kw, khz, d), 34.0),
        _ => outer(
            0.0,
            |d| fm_field_dbu(kw, haat_m, d),
            if service == Service::Fm { 26.0 } else { 20.0 },
        ),
    }
}

// SplitMix64 finalizer. Inputs are fixed-width integers, independent of process hashes.
pub(crate) fn mix(mut x: u64) -> u64 {
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    x ^ (x >> 31)
}

/// Smooth station-specific shadow field sampled on a 2 km Earth-centred lattice.
/// The poles and the date line have no map seam. Full depth is reached 6.5 km out.
pub fn shadow_db(seed: u64, pos: Position, distance_km: f64) -> f64 {
    let mut cells = [(0_i64, 0.0); 3];
    for ((base, fraction), coordinate) in cells.iter_mut().zip(pos.xyz) {
        let x = coordinate * (EARTH_KM / 2.0);
        let lo = libm::floor(x);
        let t = x - lo;
        *base = lo as i64;
        *fraction = t * t * (3.0 - 2.0 * t);
    }
    let [(x, fx), (y, fy), (z, fz)] = cells;
    let blend = |a: f64, b: f64, t: f64| a + t * (b - a);
    let noise = |x: i64, y: i64, z: i64| {
        let h = mix(seed
            ^ mix(x as u64)
            ^ mix(y as u64).rotate_left(21)
            ^ mix(z as u64).rotate_left(42));
        (h >> 11) as f64 / (1_u64 << 53) as f64
    };
    let plane = |z| {
        let row = |y| blend(noise(x, y, z), noise(x + 1, y, z), fx);
        blend(row(y), row(y + 1), fy)
    };
    (16.0 * blend(plane(z), plane(z + 1), fz) - 8.0) * unit((distance_km - 1.5) / 5.0)
}
