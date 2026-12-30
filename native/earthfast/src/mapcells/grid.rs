//! Exact Web Mercator tile edges shared by the server and dev adapter.
pub const MAX_LAT: f64 = 85.0511287798066; // mapcells.MAX_LAT
pub const EDGE_EPS: f64 = 1e-6; // mapcells.EDGE_EPS (tile units)

/// mapcells.tile_xy for one point at n = 2^z tiles per axis (n as a float, the arrays' formula).
// (max and min, not clamp: a NaN latitude becomes the edge, as in the arrays' formula of the released module)
#[allow(clippy::manual_clamp)]
pub(crate) fn tile_xy(lat: f64, lon: f64, n: f64) -> (f64, f64) {
    let lat = lat.max(-MAX_LAT).min(MAX_LAT);
    let x = (lon / 360.0 + 0.5) * n;
    let y = (0.5 - libm::asinh(libm::tan(lat.to_radians())) / (2.0 * std::f64::consts::PI)) * n;
    (x, y)
}

fn lon_of(x: i64, n: i64) -> f64 {
    x as f64 / n as f64 * 360.0 - 180.0
}

fn lat_of(y: i64, n: i64) -> f64 {
    libm::atan(libm::sinh(
        std::f64::consts::PI * (1.0 - 2.0 * y as f64 / n as f64),
    ))
    .to_degrees()
}

pub(super) fn exact_col(xf: f64, lon: f64, n: i64) -> i64 {
    let mut x = xf.floor() as i64;
    if xf - (x as f64) < EDGE_EPS && lon < lon_of(x, n) {
        x -= 1;
    } else if (x + 1) as f64 - xf < EDGE_EPS && lon >= lon_of(x + 1, n) {
        x += 1;
    }
    x
}

pub(super) fn exact_row(yf: f64, lat: f64, n: i64) -> i64 {
    let mut y = (n - 1).min(0i64.max(yf.floor() as i64));
    if yf - (y as f64) < EDGE_EPS && y > 0 && lat > lat_of(y, n) {
        y -= 1;
    } else if (y + 1) as f64 - yf < EDGE_EPS && y < n - 1 && lat <= lat_of(y + 1, n) {
        y += 1;
    }
    y
}

/// One point's cell (x, y) at zoom z (cells_of: the tile formula; cell_of's exact rules within EDGE_EPS of an edge).
pub fn cell_xy(lat: f64, lon: f64, z: u32) -> (i64, i64) {
    let n = 1i64 << z;
    let nf = n as f64;
    let (x, y) = tile_xy(lat, lon, nf);
    let xi = x.floor();
    let yi = y.floor().max(0.0).min(nf - 1.0);
    let edge = x - xi < EDGE_EPS
        || xi + 1.0 - x < EDGE_EPS
        || y - yi < EDGE_EPS
        || yi + 1.0 - y < EDGE_EPS;
    if !edge {
        return ((xi as i64).rem_euclid(n), yi as i64);
    }
    // cell_of(lat, lon): its own tile_xy (the same formula), then the exact column and row
    (exact_col(x, lon, n).rem_euclid(n), exact_row(y, lat, n))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn edges_go_east_and_south() {
        let z = 14;
        let n = 1i64 << z;
        // a point exactly on a column's west edge belongs to that column
        let lon = lon_of(8000, n);
        assert_eq!(cell_xy(10.0, lon, z).0, 8000);
        // 180 E wraps to x = 0
        assert_eq!(cell_xy(10.0, 180.0, z).0, 0);
        // a point on a row's north edge belongs to that row (south of the edge)
        let lat = lat_of(6000, n);
        assert_eq!(cell_xy(lat, 0.0, z).1, 6000);
        // the poles clamp to the last rows
        assert_eq!(cell_xy(MAX_LAT, 0.0, z).1, 0);
        assert_eq!(cell_xy(-MAX_LAT, 0.0, z).1, n - 1);
    }
}
