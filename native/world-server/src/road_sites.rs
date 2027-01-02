//! Static road weather sites. A provider reads one block per direction.
use crate::dm::Dm;

/// The state key's elevation band (m), as the snow state's re-fetch step (snow.py REZ_M).
pub const BAND_M: i32 = 25;
/// A tile's slope (rise over run, permille) below which it is flat for the aspect.
pub const FLAT_PERMILLE: i64 = 50;

/// Centre, north, south, east, west in separate contiguous blocks per axis.
pub fn samples(
    centres: impl ExactSizeIterator<Item = (f64, f64)>,
    step_m: f64,
) -> (Vec<f64>, Vec<f64>) {
    let n = centres.len();
    let mut lat = vec![0.0; 5 * n];
    let mut lon = vec![0.0; 5 * n];
    let dy = step_m / 111320.0;
    for (i, (y, x)) in centres.enumerate() {
        let dx = dy / y.to_radians().dcos().max(0.05);
        lat[i] = y;
        lat[n + i] = y + dy;
        lat[2 * n + i] = y - dy;
        lat[3 * n + i] = y;
        lat[4 * n + i] = y;
        lon[i] = x;
        lon[n + i] = x;
        lon[2 * n + i] = x;
        lon[3 * n + i] = x + dx;
        lon[4 * n + i] = x - dx;
    }
    (lat, lon)
}

/// A tile's state key parts from the DEM at its centre and four points `step_m` north, south, east and west (m):
/// (band index, aspect -1 facing the pole / 0 flat / +1 facing the equator). north: the latitude is north of the
/// equator (the pole is north).
pub fn site_key(
    zc: f64,
    zn: f64,
    zs: f64,
    ze: f64,
    zw: f64,
    step_m: f64,
    north: bool,
) -> (i32, i32) {
    let band = if zc.is_finite() {
        (zc / BAND_M as f64).floor() as i32
    } else {
        0
    };
    let ok = [zn, zs, ze, zw].iter().all(|v| v.is_finite()) && step_m > 0.0;
    if !ok {
        return (band, 0);
    }
    // (permille rise over run; the ground falling toward the pole faces it)
    let gy = ((zn - zs) * 1000.0 / (2.0 * step_m)).round() as i64;
    let gx = ((ze - zw) * 1000.0 / (2.0 * step_m)).round() as i64;
    let toward_pole = if north { -gy } else { gy };
    if gx * gx + gy * gy < FLAT_PERMILLE * FLAT_PERMILLE {
        return (band, 0);
    }
    // (facing the pole or the equator by more than it faces east or west: else flat)
    if toward_pole.abs() * 2 < gx.abs() {
        return (band, 0);
    }
    (band, if toward_pole > 0 { -1 } else { 1 })
}

#[derive(Debug, PartialEq, Eq)]
pub struct Site {
    pub band: i32,
    pub aspect: i32,
    pub built: i32,
    pub cacheable: bool,
}

/// A tentative result is usable now but must be sampled again on the next tick.
pub fn classify(
    lat: f64,
    z: [f64; 5],
    step_m: f64,
    cover: Option<f64>,
    urban: f64,
    complete: bool,
) -> Site {
    let [c, n, s, e, w] = z;
    let (band, aspect) = site_key(c, n, s, e, w, step_m, lat >= 0.0);
    Site {
        band,
        aspect,
        built: if cover == Some(urban) { 1000 } else { 0 },
        cacheable: complete && z.iter().all(|v| v.is_finite()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sample_order_and_polar_limit() {
        let (la, lo) = samples([(0., 1.), (90., 10.)].into_iter(), 111320.);
        assert_eq!(la, [0., 90., 1., 91., -1., 89., 0., 90., 0., 90.]);
        assert_eq!(lo, [1., 10., 1., 10., 1., 10., 2., 30., 0., -10.]);
    }
    #[test]
    fn retain_only_complete_finite_sites() {
        let z = [-7., 990., 1015.6, 1000., 1000.];
        assert_eq!(
            classify(0., z, 64., Some(50.), 50., true),
            Site {
                band: -1,
                aspect: -1,
                built: 1000,
                cacheable: true
            }
        );
        assert_eq!(
            classify(-1., z, 64., None, 50., false),
            Site {
                band: -1,
                aspect: 1,
                built: 0,
                cacheable: false
            }
        );
        for i in 0..5 {
            let mut bad = z;
            bad[i] = f64::NAN;
            assert!(!classify(1., bad, 64., Some(12.), 50., true).cacheable);
        }
    }
}
