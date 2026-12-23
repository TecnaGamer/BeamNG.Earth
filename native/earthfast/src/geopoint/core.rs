//! Shared by scalar points and whole tiles. Keep terms left to right, in
//! particular add the origin before the north and up offsets.
use crate::dm::Dm;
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
    let (p1, p2) = (lat1.to_radians(), lat2.to_radians());
    let y = ((p2 - p1) / 2.).dsin();
    let x = (delta_lon.to_radians() / 2.).dsin();
    let a = y * y + p1.dcos() * p2.dcos() * (x * x);
    // min(1, sqrt(NaN)) in Python returns 1. A negative argument instead
    // raises at sqrt, so reserve a NaN result for that domain error.
    if a < 0. {
        return f64::NAN;
    }
    2. * 6371008.8 * a.sqrt().min(1.).dasin()
}
#[cfg(test)]
mod tests {
    use super::*;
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
