//! Offline route planning. The order of requests matters when demand
//! downloads are competing for the same provider's tokens.
use crate::dm::Dm;
use crate::mapcells::tile_xy;
use std::collections::{BTreeSet, HashSet};

type Point = (f64, f64);
type Key = (u32, i64, i64);
const METRES: f64 = 111320.;

pub fn samples(n: usize, point: impl Fn(usize) -> Point, max_m: f64, step: f64) -> Vec<Point> {
    if n == 0 {
        return vec![];
    }
    let mut a = point(0);
    let mut out = vec![a];
    let cos = a.0.to_radians().dcos();
    let xy = |(lat, lon): Point| (lon * METRES * cos, lat * METRES);
    let (mut next, mut cum) = (step, 0.);
    for i in 1..n {
        let b = point(i);
        let ((ax, ay), (bx, by)) = (xy(a), xy(b));
        let seg = (bx - ax).dhypot(by - ay);
        while step > 0. && next <= cum + seg && next <= max_m {
            let t = if seg > 0. { (next - cum) / seg } else { 0. };
            out.push((a.0 + (b.0 - a.0) * t, a.1 + (b.1 - a.1) * t));
            next += step;
        }
        cum += seg;
        if cum >= max_m {
            break;
        }
        a = b;
    }
    out
}

pub fn padding(lat: f64, radius: f64) -> Point {
    (
        radius / METRES,
        radius / (METRES * lat.to_radians().dcos().max(0.05)),
    )
}

/// Map layers visit each cell once, row major, even across the date line.
/// Use the raw tile floors for padded boxes, not cell_of's edge correction.
pub fn cells(points: impl Iterator<Item = Point>, dy: f64, dx: f64, z: u32) -> Vec<Key> {
    let n = 1i64 << z;
    let mut keys = BTreeSet::new();
    for (lat, lon) in points {
        let (x0, y1) = tile_xy(lat - dy, lon - dx, n as f64);
        let (x1, y0) = tile_xy(lat + dy, lon + dx, n as f64);
        let first = x0.floor() as i64;
        // At most one turn of the globe can add new columns.
        let last = (x1.floor() as i64).min(first.saturating_add(n - 1));
        // NumPy clipped the integer conversion of a NaN to row zero.
        // tile_xy alone would instead clamp a NaN latitude to the south.
        let row = |y: f64| {
            if lat.is_nan() || dy.is_nan() {
                0
            } else {
                (y.floor() as i64).clamp(0, n - 1)
            }
        };
        for y in row(y0)..=row(y1) {
            for x in first..=last {
                keys.insert((y, x.rem_euclid(n)));
            }
        }
    }
    keys.into_iter().map(|(y, x)| (z, x, y)).collect()
}

/// Nearest first. Keep equal distances in original row/column order.
/// The ground filter requests each coarse parent before any fine tile.
pub fn dem_keys(lat: f64, lon: f64, radius: f64, zoom: u32, parent: Option<u32>) -> Vec<Key> {
    let (dy, dx) = padding(lat, radius);
    let n = 1i64 << zoom;
    let (x0, y0) = tile_xy(lat + dy, lon - dx, n as f64);
    let (x1, y1) = tile_xy(lat - dy, lon + dx, n as f64);
    let (cx, cy) = tile_xy(lat, lon, n as f64);
    let mut keys = Vec::new();
    for y in (y0 as i64).max(0)..=(y1 as i64).min(n - 1) {
        for x in x0.floor() as i64..=x1.floor() as i64 {
            keys.push((zoom, x.rem_euclid(n), y));
        }
    }
    let distance = |&(_, x, y): &Key| {
        let (dx, dy) = (x as f64 + 0.5 - cx, y as f64 + 0.5 - cy);
        dx * dx + dy * dy
    };
    keys.sort_by(|a, b| distance(a).total_cmp(&distance(b)));
    if let Some(z) = parent.filter(|&z| z < zoom) {
        let shift = zoom - z;
        let mut seen = HashSet::new();
        let mut full = Vec::new();
        for &(_, x, y) in &keys {
            let key = (z, x >> shift, y >> shift);
            if seen.insert(key) {
                full.push(key);
            }
        }
        full.extend(keys);
        return full;
    }
    keys
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_coordinates_keep_the_original_wall_cell() {
        assert_eq!(
            cells([(f64::NAN, f64::NAN)].into_iter(), 0.01, 0.02, 14),
            [(14, 0, 0)]
        );
        assert_eq!(cells([(f64::NAN, 0.)].into_iter(), 0., 0., 3), [(3, 4, 0)]);
        assert_eq!(cells([(-90., 0.)].into_iter(), 0., 0., 3), [(3, 4, 7)]);
    }

    #[test]
    fn equatorial_ties_keep_scan_order() {
        let keys = dem_keys(0., 0., 300., 15, Some(12));
        for (chunk, z) in keys.chunks(4).zip([12, 15]) {
            let mid = 1 << (z - 1);
            assert_eq!(
                chunk,
                [
                    (z, mid - 1, mid - 1),
                    (z, mid, mid - 1),
                    (z, mid - 1, mid),
                    (z, mid, mid)
                ]
            );
        }
        assert_eq!(keys.len(), 8);
    }

    #[test]
    fn date_line_wraps_once_in_row_order() {
        let points = [(0., -180.), (0., 180.)];
        assert_eq!(
            cells(points.into_iter(), 0., 0.1, 2),
            [(2, 0, 2), (2, 3, 2)]
        );
        assert_eq!(cells(points.into_iter(), 0., 720., 2).len(), 4);
    }

    #[test]
    fn repeated_points_and_distance_limit() {
        let pts = [(0., 0.), (0., 0.), (1., 0.)];
        assert_eq!(samples(3, |i| pts[i], 500., 250.).len(), 3);
        assert_eq!(samples(3, |i| pts[i], 0., 250.), vec![(0., 0.)]);
    }
}
