//! Web Mercator coverage. Box east and south limits are exclusive, while a
//! padded vertex includes both endpoints. Keep the columns unwrapped for
//! grading and wrap only at the point of emitting keys.
use super::{exact_col, exact_row, tile_xy, MAX_LAT};

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub struct Span {
    pub west: i64,
    pub east: i64,
    pub north: i64,
    pub south: i64,
}

impl Span {
    pub fn count(self) -> i64 {
        (self.east - self.west + 1) * (self.south - self.north + 1)
    }

    #[cfg(test)]
    pub fn cells(self, n: i64) -> impl Iterator<Item = (i64, i64)> {
        (self.north..=self.south)
            .flat_map(move |row| (self.west..=self.east).map(move |col| (col.rem_euclid(n), row)))
    }
}

pub fn bounds(a: f64, west: f64, b: f64, east: f64, n: i64) -> Span {
    let nf = n as f64;
    let (x0, y0) = tile_xy(a.max(b), west, nf);
    let (mut x1, y1) = tile_xy(a.min(b), east, nf);
    if x1 < x0 {
        x1 += nf;
    }
    let west = x0.floor() as i64;
    let east = (x1.ceil() as i64)
        .saturating_sub(1)
        .clamp(west, west.saturating_add(n - 1));
    let north = (y0.floor() as i64).clamp(0, n - 1);
    let south = if a.min(b) > MAX_LAT || a.max(b) < -MAX_LAT {
        north - 1
    } else {
        (y1.ceil() as i64 - 1).clamp(north, n - 1)
    };
    Span {
        west,
        east,
        north,
        south,
    }
}

/// A feature ending at +180 belongs to the last listed column, unlike a
/// point query which wraps back to the first.
pub fn owner(lat: f64, lon: f64, n: i64) -> (i64, i64) {
    let lat = lat.clamp(-MAX_LAT, MAX_LAT);
    let (x, y) = tile_xy(lat, lon, n as f64);
    let col = if x.is_finite() && x.abs() < i64::MAX as f64 {
        exact_col(x, lon, n)
    } else {
        0
    };
    let row = if lat.is_nan() {
        0
    } else {
        exact_row(y, lat, n)
    };
    (if col == n { n - 1 } else { col.rem_euclid(n) }, row)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrap_once_and_preserve_box_order() {
        let cells = |a, b| bounds(0., a, 0., b, 4).cells(4).collect::<Vec<_>>();
        assert_eq!(cells(179., -179.), [(3, 2), (0, 2)]);
        assert_eq!(cells(0., 720.), [(2, 2), (3, 2), (0, 2), (1, 2)]);
        assert_eq!(bounds(87., 0., 89., 0., 4).count(), 0);
        assert_eq!(bounds(-90., -180., 90., 180., 1 << 30).count(), 1 << 60);
    }

    #[test]
    fn feature_ownership_at_date_line() {
        assert_eq!(owner(0., 180., 4), (3, 2));
        assert_eq!(owner(0., -180., 4), (0, 2));
    }
}
