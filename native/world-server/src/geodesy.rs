//! Shared by scalar points and whole tiles. Keep terms left to right, in
//! particular add the origin before the north and up offsets.
use libm::{asin, atan2, cbrt, cos, sin};
pub type Point = (f64, f64, f64);
pub type Origin = [f64; 3];
pub type Rotation = [[f64; 3]; 3];

#[inline]
pub fn to_ecef(e: f64, n: f64, u: f64, o: &Origin, r: &Rotation) -> Point {
    let axis = |i: usize| o[i] + r[0][i] * e + r[1][i] * n + r[2][i] * u;
    (axis(0), axis(1), axis(2))
}
#[inline]
pub fn to_enu(x: f64, y: f64, z: f64, o: &Origin, r: &Rotation) -> Point {
    let (x, y, z) = (x - o[0], y - o[1], z - o[2]);
    let axis = |i: usize| r[i][0] * x + r[i][1] * y + r[i][2] * z;
    (axis(0), axis(1), axis(2))
}

/// Haversine on the WGS84 mean sphere. The input subtraction stays in
/// the caller's dtype, including when the two longitudes are float32.
pub fn distance(lat1: f64, lat2: f64, delta_lon: f64) -> f64 {
    metres(haversine(lat1, lat2, delta_lon))
}

/// Gravity's Python API raises on a negative square-root argument, while
/// geodesy.distance historically clamps that case to the antipodal distance.
pub fn checked_distance(lat1: f64, lat2: f64, delta_lon: f64) -> Option<f64> {
    let a = haversine(lat1, lat2, delta_lon);
    if a < 0. {
        None
    } else {
        Some(metres(a))
    }
}

fn haversine(lat1: f64, lat2: f64, delta_lon: f64) -> f64 {
    let (p1, p2) = (lat1.to_radians(), lat2.to_radians());
    let y = sin((p2 - p1) / 2.);
    let x = sin(delta_lon.to_radians() / 2.);
    y * y + cos(p1) * cos(p2) * (x * x)
}

fn metres(a: f64) -> f64 {
    2. * 6371008.8 * asin(a.sqrt().min(1.))
}
/// geodesy.EnuFrame.geodetic_to_enu's maths for one point (lat, lon degrees, h m): WGS84 to ECEF, then into the frame
/// (origin (3,) ECEF, rot (3, 3) rows E, N, U). The one copy every entry below uses (their numbers the same).
#[inline]
pub fn g2e_one(lat: f64, lon: f64, hv: f64, o: &[f64; 3], r: &[[f64; 3]; 3]) -> (f64, f64, f64) {
    if !lat.is_finite() || !lon.is_finite() {
        return nonfinite_projection(lat, lon, hv);
    }
    let (phi, lam) = (lat.to_radians(), lon.to_radians());
    let (x, y, z) = ecef(sin(phi), cos(phi), sin(lam), cos(lam), hv);
    to_enu(x, y, z, o, r)
}

// A nonfinite angle contaminates every row of the rotation, even at
// zero coefficients. Which operand supplies the NaN sign and payload
// would otherwise depend on LLVM's register allocation. Preserve the
// original projection's precedence on each axis. sin quiets signalling
// NaNs and produces the invalid-operation NaN for infinite angles.
#[cold]
fn nonfinite_projection(lat: f64, lon: f64, height: f64) -> Point {
    let quiet_height = || f64::from_bits(height.to_bits() | (1_u64 << 51));
    let east = if !lat.is_finite() {
        sin(lat)
    } else if height.is_nan() {
        quiet_height()
    } else if height.is_infinite() {
        // Zero times the infinite vertical component.
        -f64::NAN
    } else {
        sin(lon)
    };
    let north_up = if !lon.is_finite() {
        sin(lon)
    } else if height.is_nan() {
        quiet_height()
    } else {
        east
    };
    (east, north_up, north_up)
}

#[inline]
fn ecef(sl: f64, cl: f64, slo: f64, clo: f64, hv: f64) -> Point {
    const A: f64 = 6378137.0;
    const F: f64 = 1.0 / 298.257223563;
    const E2: f64 = F * (2.0 - F);
    let nr = A / (1.0 - E2 * sl * sl).sqrt();
    let rr = (nr + hv) * cl;
    (rr * clo, rr * slo, (nr * (1.0 - E2) + hv) * sl)
}

/// geodesy.EnuFrame.enu_to_geodetic's maths for one point: ENU (e, n, u) -> ECEF through the frame -> (lat, lon, h)
/// by Heikkinen's closed form (the polar axis included).
#[inline]
pub fn e2g_one(ev: f64, nv: f64, uv: f64, o: &[f64; 3], r: &[[f64; 3]; 3]) -> (f64, f64, f64) {
    const A: f64 = 6378137.0;
    const F: f64 = 1.0 / 298.257223563;
    const B: f64 = A * (1.0 - F);
    const E2: f64 = F * (2.0 - F);
    const EP2: f64 = E2 / (1.0 - E2);
    let (x, y, z) = to_ecef(ev, nv, uv, o, r);
    let p2 = x * x + y * y;
    let p = p2.sqrt();
    let z2 = z * z;
    let (la, h);
    if p < 1e-6 {
        la = if z >= 0.0 { 90.0 } else { -90.0 };
        h = z.abs() - B;
    } else {
        let f_ = 54.0 * B * B * z2;
        let g = p2 + (1.0 - E2) * z2 - E2 * (A * A - B * B);
        let c = E2 * E2 * f_ * p2 / (g * g * g);
        let s = cbrt(1.0 + c + (c * c + 2.0 * c).sqrt());
        let k = s + 1.0 + 1.0 / s;
        let pp = f_ / (3.0 * k * k * g * g);
        let q = (1.0 + 2.0 * E2 * E2 * pp).sqrt();
        let r0 = -pp * E2 * p / (1.0 + q)
            + (0.5 * A * A * (1.0 + 1.0 / q)
                - pp * (1.0 - E2) * z2 / (q * (1.0 + q))
                - 0.5 * pp * p2)
                .max(0.0)
                .sqrt();
        let t = (p - E2 * r0) * (p - E2 * r0);
        let uu = (t + z2).sqrt();
        let vv = (t + (1.0 - E2) * z2).sqrt();
        let z0 = B * B * z / (A * vv);
        h = uu * (1.0 - B * B / (A * vv));
        la = atan2(z + EP2 * z0, p).to_degrees();
    }
    (la, atan2(y, x).to_degrees(), h)
}

/// Reuse one local frame for every sample in an anchor. Keep the origin
/// operations in the same order as an identity-frame projection, including
/// the signs of zero on the axes.
#[derive(Clone, Copy, Debug)]
pub struct Frame {
    pub origin: Origin,
    pub rotation: Rotation,
}

impl Frame {
    pub fn new(lat: f64, lon: f64, height: f64) -> Self {
        const IDENTITY: Rotation = [[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]];
        let (la, lo) = (lat.to_radians(), lon.to_radians());
        let (sla, cla, slo, clo) = (sin(la), cos(la), sin(lo), cos(lo));
        let (x, y, z) = ecef(sla, cla, slo, clo, height);
        let (x, y, z) = to_enu(x, y, z, &[0.; 3], &IDENTITY);
        Self {
            origin: [x, y, z],
            rotation: [
                [-slo, clo, 0.],
                [-sla * clo, -sla * slo, cla],
                [cla * clo, cla * slo, sla],
            ],
        }
    }

    #[inline]
    pub fn coordinates(&self, east: f64, north: f64) -> (f64, f64) {
        let (lat, lon, _) = e2g_one(east, north, 0., &self.origin, &self.rotation);
        (lat, lon)
    }

    #[inline]
    pub fn up(&self, lat: f64, lon: f64, height: f64) -> f64 {
        g2e_one(lat, lon, height, &self.origin, &self.rotation).2
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn terrain_frame() {
        for (lat, lon) in [
            (0., 0.),
            (89.9999, -179.999),
            (-43., 180.),
            (90., 0.),
            (-90., 0.),
        ] {
            let f = Frame::new(lat, lon, 123.);
            for (x, y) in [(0., 0.), (-15000., 15000.), (128., -256.)] {
                let (a, b, h) = e2g_one(x, y, 0., &f.origin, &f.rotation);
                assert_eq!(f.coordinates(x, y), (a, b));
                let (e, n, u) = g2e_one(a, b, h, &f.origin, &f.rotation);
                assert!((e - x).abs() < 1e-7 && (n - y).abs() < 1e-7 && u.abs() < 1e-7);
                assert_eq!(u, f.up(a, b, h));
            }
        }
    }

    #[test]
    fn projection_preserves_nonfinite_operands() {
        let o = [0.; 3];
        let r = [[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]];
        let payload = f64::from_bits(0x7ff8_0000_0000_00b5);
        let invalid = -f64::NAN;
        for (lat, lon, h, expected) in [
            (
                f64::INFINITY,
                payload,
                f64::NAN,
                [invalid, payload, payload],
            ),
            (0., f64::INFINITY, payload, [payload, invalid, invalid]),
            (payload, 0., invalid, [payload, invalid, invalid]),
        ] {
            let (x, y, z) = g2e_one(lat, lon, h, &o, &r);
            assert_eq!([x, y, z].map(f64::to_bits), expected.map(f64::to_bits));
        }
    }

    #[test]
    fn origin_then_offsets() {
        let o = [1e18, 1., 2.];
        let r = [[1., 0., 0.], [1., 1., 0.], [0., 0., 1.]];
        assert_eq!(to_ecef(-1e18, 3., 4., &o, &r), (3., 4., 6.));
        assert_eq!(to_enu(1e18, 1., 2., &o, &r), (0., 0., 0.));
    }
    #[test]
    fn antipodes_and_coincident_points() {
        assert_eq!(distance(37., 37., 0.), 0.);
        assert_eq!(distance(0., 0., 180.), 6371008.8 * std::f64::consts::PI);
    }
}
