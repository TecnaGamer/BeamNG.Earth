//! Coordinates on the z12 512-pixel XYZ grid. X wraps, Y stops at the Mercator limits.
use std::f64::consts::PI;

pub const Z: u8 = 12;
pub const TILE: usize = 512;
pub const TILES: usize = 1 << Z;
pub const WORLD: i64 = (TILE * TILES) as i64;
pub const RADIUS: f64 = 6_378_137.0;
pub const DEG: f64 = PI / 180.0;

pub fn lon(x: f64) -> f64 {
    x * (360.0 / WORLD as f64) - 180.0
}

pub fn lat(y: f64) -> f64 {
    let m = PI * (1.0 - 2.0 * y / WORLD as f64);
    (2.0 * libm::atan(libm::exp(m)) - PI / 2.0) / DEG
}

pub fn x(lon: f64) -> f64 {
    (lon + 180.0) * (WORLD as f64 / 360.0)
}

pub fn y(lat: f64) -> f64 {
    // The Mercator latitude limit also prevents infinite vertices in polar coverage.
    let phi = lat.clamp(-85.051_128_779_806_6, 85.051_128_779_806_6) * DEG;
    let ordinate = libm::asinh(libm::tan(phi));
    (1.0 - ordinate / PI) * (WORLD as f64 / 2.0)
}

pub fn metres_per_pixel(row: i64) -> f64 {
    let m = PI * (1.0 - 2.0 * (row as f64 + 0.5) / WORLD as f64);
    (2.0 * PI * RADIUS / WORLD as f64) * (2.0 / (libm::exp(m) + libm::exp(-m)))
}

#[derive(Clone, Copy, Debug)]
pub struct Rect {
    pub x: i64,
    pub y: i64,
    pub w: usize,
    pub h: usize,
}

impl Rect {
    pub fn tile(x: u32, y: u32) -> Self {
        Self {
            x: i64::from(x) * TILE as i64,
            y: i64::from(y) * TILE as i64,
            w: TILE,
            h: TILE,
        }
    }

    pub fn pad(self, n: usize) -> Self {
        let n = n as i64;
        let y = (self.y - n).max(0);
        let end = (self.y + self.h as i64 + n).min(WORLD);
        Self {
            x: self.x - n,
            y,
            w: self.w + 2 * n as usize,
            h: (end - y) as usize,
        }
    }

    pub fn index(self, x: i64, y: i64) -> usize {
        (y - self.y) as usize * self.w + (x - self.x) as usize
    }

    // Pairs of patch columns and physical world columns. Used for COGs and XYZ tile reads.
    pub fn spans(self) -> impl Iterator<Item = (usize, i64, usize)> {
        let mut col = 0;
        std::iter::from_fn(move || {
            if col == self.w {
                return None;
            }
            let x = (self.x + col as i64).rem_euclid(WORLD);
            let width = (self.w - col).min((WORLD - x) as usize);
            let span = (col, x, width);
            col += width;
            Some(span)
        })
    }
}
