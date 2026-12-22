//! Region planning for imagery correction. Yield in row/column order
//! without materializing a grid or a list of every column per row.
use crate::{dm::Dm, mapcells::MAX_LAT, py_hypot};
use std::f64::consts::PI;

const TILE: f64 = 256.;
const EARTH_CIRC: f64 = 40075016.686;
const EXTRA: f64 = 6000.;
pub type Key = (i64, i64);

#[derive(Clone, Copy)]
pub struct Center {
    lat: f64,
    lon: f64,
    cos: f64,
    n: i64,
    wrap: bool,
}

impl Center {
    pub fn new(lat: f64, lon: f64, z: u32, wrap: bool) -> Self {
        Self {
            lat,
            lon,
            cos: lat.to_radians().dcos(),
            n: 1i64 << z,
            wrap,
        }
    }

    fn row_delta(&self, y: i64) -> f64 {
        let lat = (PI * (1. - 2. * (y as f64 + 0.5) / self.n as f64))
            .dsinh()
            .datan()
            .to_degrees();
        (lat - self.lat) * 111320.
    }

    fn distance_xy(&self, x: i64, dy: f64) -> f64 {
        let lon = (x as f64 + 0.5) / self.n as f64 * 360. - 180.;
        // The colour matcher takes the short way across the date line.
        // Shadow regions use the unwrapped longitude difference.
        if self.wrap {
            let dlon = (lon - self.lon + 180.).rem_euclid(360.) - 180.;
            py_hypot(dy, dlon * 111320. * self.cos)
        } else {
            py_hypot((lon - self.lon) * 111320. * self.cos, dy)
        }
    }

    pub fn distance(&self, (x, y): Key) -> f64 {
        self.distance_xy(x, self.row_delta(y))
    }

    pub fn scan(self, radius: f64, near: Option<f64>) -> Option<Scan> {
        if self.lat.abs() >= MAX_LAT {
            return None;
        }
        let scale = TILE * self.n as f64;
        let x = (self.lon / 360. + 0.5) * scale;
        let y = (0.5 - self.lat.to_radians().dtan().dasinh() / (2. * PI)) * scale;
        let resolution = EARTH_CIRC * self.cos / scale;
        let r = radius / resolution;
        let mut first = ((x - r) / TILE).floor() as i64;
        let mut last = ((x + r) / TILE).floor() as i64;
        if last.saturating_sub(first) >= self.n - 1 {
            first = 0;
            last = self.n - 1;
        }
        let row = (((y - r) / TILE).floor() as i64).max(0);
        let end = (((y + r) / TILE).floor() as i64).min(self.n - 1);
        if row > end || first > last {
            return None;
        }
        Some(Scan {
            center: self,
            x,
            y,
            first,
            last,
            col: first,
            row,
            end,
            dy: self.row_delta(row),
            limit: radius + EXTRA,
            near: near.map(|m| (m + EXTRA, m / resolution)),
        })
    }
}

pub struct Scan {
    center: Center,
    x: f64,
    y: f64,
    first: i64,
    last: i64,
    col: i64,
    row: i64,
    end: i64,
    dy: f64,
    limit: f64,
    near: Option<(f64, f64)>,
}

impl Iterator for Scan {
    type Item = (Key, bool);
    fn next(&mut self) -> Option<Self::Item> {
        while self.row <= self.end {
            let key = (self.col.rem_euclid(self.center.n), self.row);
            let d = self.center.distance_xy(key.0, self.dy);
            if self.col == self.last {
                self.row += 1;
                self.col = self.first;
                if self.row <= self.end {
                    self.dy = self.center.row_delta(self.row);
                }
            } else {
                self.col += 1;
            }
            if d > self.limit {
                continue;
            }
            let wait = self.near.is_some_and(|(cutoff, r)| {
                if d > cutoff {
                    return false;
                }
                let gap =
                    |i: i64, p: f64| (i as f64 * TILE - p).max(0.).max(p - (i + 1) as f64 * TILE);
                py_hypot(gap(key.0, self.x), gap(key.1, self.y)) <= r
            });
            return Some((key, wait));
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_duplicate_columns_on_full_turn() {
        let all: Vec<_> = Center::new(0., 0., 2, true)
            .scan(50_000_000., None)
            .unwrap()
            .collect();
        assert_eq!(all.len(), 16);
        for (i, (key, wait)) in all.iter().enumerate() {
            assert_eq!(*key, ((i % 4) as i64, (i / 4) as i64));
            assert!(!wait);
        }
    }
    #[test]
    fn distinct_date_line_rules() {
        let shadow = Center::new(0., 180., 12, false);
        let color = Center::new(0., 180., 12, true);
        assert!(shadow.distance((0, 2048)) > 39_000_000.);
        assert!(color.distance((0, 2048)) < 8000.);
        assert!(Center::new(MAX_LAT, 0., 12, true)
            .scan(8000., None)
            .is_none());
    }
    #[test]
    fn four_touching_tiles_wait() {
        let scan = Center::new(0., 0., 12, false)
            .scan(16000., Some(2000.))
            .unwrap();
        assert_eq!(scan.filter(|r| r.1).count(), 4);
    }
}
