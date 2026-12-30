//! Where the Python server asks for Canada's lidar mosaic (server/hrdem.py):
//! in a box, and there no further south than about 17 km beyond the border.

/// For each half degree of longitude from 141.5 west on the latitude that a
/// tile has to reach beyond.
#[rustfmt::skip]
const SOUTH: [f64; 150] = [
    60.10, 60.05, 60.00, 60.00, 59.75, 59.40, 59.15, 58.75, 58.75, 58.85, 59.00, 59.35, 59.10, 58.70, 58.45,
    53.20, 52.70, 52.35, 51.95, 51.60, 51.35, 51.05, 50.80, 50.50, 50.40, 49.90, 49.65, 49.45, 49.05, 48.80,
    48.60, 48.35, 48.30, 48.20, 48.10, 48.05, 48.05, 48.10, 48.80, 48.80, 48.80, 48.85, 48.80, 48.80, 48.85,
    48.85, 48.85, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80,
    48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80,
    48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.80, 48.85, 48.85, 48.85, 48.85,
    48.80, 48.80, 48.80, 48.50, 48.35, 48.35, 48.35, 48.05, 48.00, 47.85, 47.85, 47.90, 47.80, 47.80, 47.80,
    47.85, 47.90, 47.70, 47.50, 47.30, 47.10, 46.90, 46.45, 46.30, 45.90, 45.50, 41.60, 41.60, 41.60, 41.60,
    41.80, 42.05, 42.10, 42.20, 42.35, 42.55, 43.45, 43.45, 43.45, 43.45, 43.55, 44.05, 44.35, 44.70, 44.80,
    44.80, 44.85, 44.85, 44.85, 44.85, 44.85, 45.05, 45.20, 45.75, 46.80, 47.00, 45.50, 44.95, 44.10, 43.10,
];

/// Whether the mosaic can change this tile (hrdem.covers).
pub fn covers(zoom: u32, x: i64, y: i64) -> bool {
    let n = (1_i64 << zoom) as f64;
    let lat = |y: i64| {
        let turn = std::f64::consts::PI * (1. - 2. * y as f64 / n);
        libm::atan(libm::sinh(turn)).to_degrees()
    };
    let lon = |x: i64| x as f64 / n * 360. - 180.;
    let (north, west, east) = (lat(y), lon(x), lon(x + 1));
    if !(lat(y + 1) < 62. && north > 41.6 && west < -52.5 && east > -141.1) {
        return false;
    }
    let column = |lon: f64| ((lon + 141.5) / 0.5).floor() as i64;
    let (first, last) = (column(west), column(east));
    if first < 0 || last >= SOUTH.len() as i64 {
        // Beyond the table all of the box counts, as east of Maine.
        return true;
    }
    let limits = &SOUTH[first as usize..=last as usize];
    limits.iter().any(|&limit| north > limit)
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    #[test]
    fn the_outline_is_the_python_servers() {
        // The number of tiles inside and the digest of the map, from
        // hrdem.covers. Together they see each limit that moves by 0.05.
        let map = |samples: &[(u32, usize, usize)]| {
            let (mut inside, mut digest) = (0, Sha256::new());
            for &(zoom, down, along) in samples {
                let n = 1_i64 << zoom;
                for y in (n * 24 / 100..=n * 39 / 100).step_by(down) {
                    let row = (n / 10 - 2..n * 36 / 100 + 2).step_by(along);
                    let row: Vec<_> = row.map(|x| u8::from(covers(zoom, x, y))).collect();
                    inside += row.iter().filter(|&&tile| tile == 1).count();
                    digest.update(row);
                }
            }
            (inside, format!("{:x}", digest.finalize()))
        };
        for (samples, inside, digest) in [
            (
                &[(12, 1, 1), (13, 7, 7), (14, 23, 23)][..],
                321627,
                "878f47f31648d089db1f3ad02677acaa4c48eab31be42455e619acfe171dce42",
            ),
            (
                &[(14, 1, 11)],
                418476,
                "e5e0386ecc2edb4d75a35ae6052f2410ce82e458fd8209adbdc2e8168819ed2d",
            ),
        ] {
            assert_eq!(map(samples), (inside, digest.to_owned()));
        }
    }
}
