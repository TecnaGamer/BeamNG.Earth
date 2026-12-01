//! Geostationary navigation over an oblate ellipsoid, on an integer Q50 grid.
//! Distances in the equations are divided by the equatorial radius. The only
//! rounding is integer rounding specified below. All public angles are integer
//! microdegrees (geodetic) or picoradians (scan).

use crate::hdf5::{CoordinateAxis, FloatBits, Hdf5, RangeReader};
use crate::{Error, Result};

const ONE: i128 = 1 << 50;
const PI: i128 = 3_537_118_876_014_220; // round(pi * 2^50)
const HALF_PI: i128 = PI / 2;
const QUARTER_PI: i128 = PI / 4;
const PICORAD: i128 = 1_000_000_000_000;
const HALF_TURN: i32 = 180_000_000;
const MAX_SCAN: i64 = 200_000_000_000;

pub const CLD1_STEP: i32 = 50_000;
pub const CLD1_ROWS: u16 = 2880;
pub const CLD1_COLS: u16 = 7200;
const CLD1_NORTH: i32 = 72_000_000;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct LatLon {
    pub lat: i32,
    pub lon: i32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Scan {
    /// Eastward scan angle in picoradians.
    pub x: i64,
    /// Northward scan angle in picoradians.
    pub y: i64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Pixel {
    pub row: u16,
    pub col: u16,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Cld1Cell {
    pub row: u16,
    pub col: u16,
}

impl Cld1Cell {
    /// Northern and western edges are included. Longitude wraps at ±180°.
    pub fn from_point(point: LatLon) -> Option<Self> {
        if !(-CLD1_NORTH + 1..=CLD1_NORTH).contains(&point.lat) {
            return None;
        }
        let row = (CLD1_NORTH - point.lat) / CLD1_STEP;
        let col = (wrap_lon(i64::from(point.lon)) + HALF_TURN) / CLD1_STEP;
        Some(Self {
            row: row as u16,
            col: col as u16,
        })
    }

    pub fn center(self) -> Option<LatLon> {
        if self.row >= CLD1_ROWS || self.col >= CLD1_COLS {
            return None;
        }
        Some(LatLon {
            lat: CLD1_NORTH - i32::from(self.row) * CLD1_STEP - CLD1_STEP / 2,
            lon: -HALF_TURN + i32::from(self.col) * CLD1_STEP + CLD1_STEP / 2,
        })
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Sweep {
    X,
    Y,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Goes {
    East,
    West,
}

#[derive(Clone, Copy, Debug)]
pub struct Geostationary {
    lon_origin: i32,
    satellite: i128,
    ellipsoid: i128,
    sweep: Sweep,
}

impl Geostationary {
    /// GOES-R geometry from the GOES-19 probe, with the GOES-18 longitude
    /// supplied by the same probe. Distances below are in 0.01 mm.
    pub fn goes(spacecraft: Goes) -> Self {
        let lon_origin = match spacecraft {
            Goes::East => -75_000_000,
            Goes::West => -137_000_000,
        };
        Self::from_radii(
            lon_origin,
            637_813_700_000,
            635_675_231_414,
            4_216_416_000_000,
            Sweep::X,
        )
    }

    /// AHI nominal HSD geometry for Himawari-9. Satellite distance is
    /// geocentric and the instrument sweeps along y.
    pub fn himawari9() -> Self {
        Self::from_radii(
            140_700_000,
            637_813_700_000,
            635_675_230_000,
            4_216_400_000_000,
            Sweep::Y,
        )
    }

    fn from_radii(lon_origin: i32, a: i128, b: i128, h: i128, sweep: Sweep) -> Self {
        let ratio = div(a, b);
        Self {
            lon_origin,
            satellite: div(h, a),
            ellipsoid: mul(ratio, ratio),
            sweep,
        }
    }

    /// Geodetic point to scan angles. The ellipsoid's limb is the visibility
    /// boundary. Longitude aliases are normalized before computing the ray.
    pub fn project(self, point: LatLon) -> Option<Scan> {
        if !(-90_000_000..=90_000_000).contains(&point.lat) {
            return None;
        }
        let relative_lon = wrap_lon(i64::from(point.lon) - i64::from(self.lon_origin));
        let (sin_lat, cos_lat) = sin_cos(to_radians(point.lat));
        let (sin_lon, cos_lon) = sin_cos(to_radians(relative_lon));
        let n = sqrt(mul(cos_lat, cos_lat) + div(mul(sin_lat, sin_lat), self.ellipsoid));
        let horizontal = div(cos_lat, n);
        let toward = mul(horizontal, cos_lon);
        if mul(self.satellite, toward) < ONE {
            return None;
        }
        let east = mul(horizontal, sin_lon);
        let north = div(sin_lat, mul(n, self.ellipsoid));
        let down = self.satellite - toward;
        let (x, y) = match self.sweep {
            Sweep::X => (atan2(east, hypot(down, north)), atan2(north, down)),
            Sweep::Y => (atan2(east, down), atan2(north, hypot(down, east))),
        };
        Some(Scan {
            x: to_picoradians(x),
            y: to_picoradians(y),
        })
    }

    /// Scan ray to geodetic point at the near ellipsoid intersection.
    pub fn unproject(self, scan: Scan) -> Option<LatLon> {
        if !(-MAX_SCAN..=MAX_SCAN).contains(&scan.x) || !(-MAX_SCAN..=MAX_SCAN).contains(&scan.y) {
            return None;
        }
        let (sx, cx) = sin_cos(rounded(i128::from(scan.x) * ONE, PICORAD));
        let (sy, cy) = sin_cos(rounded(i128::from(scan.y) * ONE, PICORAD));
        let down = mul(cx, cy);
        let (east, north) = match self.sweep {
            Sweep::X => (sx, mul(cx, sy)),
            Sweep::Y => (mul(cy, sx), sy),
        };
        let a = mul(down, down) + mul(east, east) + mul(self.ellipsoid, mul(north, north));
        let b = mul(self.satellite, down);
        let c = mul(self.satellite, self.satellite) - ONE;
        let discriminant = mul(b, b) - mul(a, c);
        if discriminant < 0 {
            return None;
        }
        // The near-root form c/(b+sqrt(D)) avoids subtractive cancellation.
        let distance = div(c, b + sqrt(discriminant));
        let x = self.satellite - mul(distance, down);
        let y = mul(distance, east);
        let z = mul(distance, north);
        let lat = from_radians(atan2(mul(self.ellipsoid, z), hypot(x, y)));
        let relative_lon = from_radians(atan2(y, x));
        Some(LatLon {
            lat,
            lon: wrap_lon(i64::from(relative_lon) + i64::from(self.lon_origin)),
        })
    }
}

/// Pixel-center origin and signed step, both in picoradians.
#[derive(Clone, Copy, Debug)]
pub struct ScanAxis {
    pub origin: i64,
    pub step: i64,
    pub len: u16,
}

impl ScanAxis {
    pub fn from_packed(axis: &CoordinateAxis) -> Result<Self> {
        let len = u16::try_from(axis.packed.len()).map_err(|_| Error::Grid)?;
        let &[first, second, ..] = axis.packed.as_slice() else {
            return Err(Error::Grid);
        };
        let stride = i128::from(second) - i128::from(first);
        if stride == 0
            || axis
                .packed
                .windows(2)
                .any(|pair| i128::from(pair[1]) - i128::from(pair[0]) != stride)
        {
            return Err(Error::Grid);
        }
        let scale = attr_fixed(axis.scale)?;
        let offset = attr_fixed(axis.offset)?;
        let origin = i64::try_from(rounded((i128::from(first) * scale + offset) * PICORAD, ONE))
            .map_err(|_| Error::Grid)?;
        let step =
            i64::try_from(rounded(stride * scale * PICORAD, ONE)).map_err(|_| Error::Grid)?;
        Ok(Self { origin, step, len })
    }

    fn angle(self, at: u16) -> i64 {
        self.origin + i64::from(at) * self.step
    }

    fn nearest(self, angle: i64) -> Option<u16> {
        let spacing = self.step.abs();
        let progress = (angle - self.origin) * self.step.signum();
        let index = (progress + spacing / 2).div_euclid(spacing);
        u16::try_from(index).ok().filter(|&index| index < self.len)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct GeoGrid {
    projection: Geostationary,
    x: ScanAxis,
    y: ScanAxis,
}

impl GeoGrid {
    pub fn new(projection: Geostationary, x: ScanAxis, y: ScanAxis) -> Result<Self> {
        for (axis, sign) in [(x, 1), (y, -1)] {
            let last = i128::from(axis.origin)
                + i128::from(axis.len.saturating_sub(1)) * i128::from(axis.step);
            if axis.len == 0
                || axis.len > 8192
                || axis.step.signum() != sign
                || !(-MAX_SCAN..=MAX_SCAN).contains(&axis.origin)
                || !(-i128::from(MAX_SCAN)..=i128::from(MAX_SCAN)).contains(&last)
                || axis.step.unsigned_abs() > 2 * MAX_SCAN as u64
            {
                return Err(Error::Grid);
            }
        }
        Ok(Self { projection, x, y })
    }

    /// GOES grids use the file's packed coordinates, including 10 km products.
    pub fn goes_from_file(file: &Hdf5<impl RangeReader>, spacecraft: Goes) -> Result<Self> {
        let x = ScanAxis::from_packed(&file.coordinate_axis("x")?)?;
        let y = ScanAxis::from_packed(&file.coordinate_axis("y")?)?;
        Self::new(Geostationary::goes(spacecraft), x, y)
    }

    /// Nominal AHI 5500 × 5500 grid. One-based COFF/LOFF = 2750.5 and
    /// CFAC/LFAC = 20466274, with positive column and north-positive angles.
    pub fn himawari9_2km() -> Self {
        // pi/180 * 65536/20466274, rounded to picoradians. Each axis starts
        // 2749.5 nominal steps from the center of the disk.
        let x = ScanAxis {
            origin: -153_664_036_826,
            step: 55_887_993,
            len: 5500,
        };
        let y = ScanAxis {
            origin: 153_664_036_826,
            step: -55_887_993,
            len: 5500,
        };
        Self {
            projection: Geostationary::himawari9(),
            x,
            y,
        }
    }

    pub fn shape(self) -> [u16; 2] {
        [self.y.len, self.x.len]
    }

    pub fn pixel_to_point(self, pixel: Pixel) -> Option<LatLon> {
        if pixel.row >= self.y.len || pixel.col >= self.x.len {
            return None;
        }
        self.projection.unproject(Scan {
            x: self.x.angle(pixel.col),
            y: self.y.angle(pixel.row),
        })
    }

    /// Nearest scan pixel for a visible ground point. Ties choose the greater
    /// index. Near the limb, the returned pixel can carry the source fill code.
    pub fn point_to_pixel(self, point: LatLon) -> Option<Pixel> {
        let scan = self.projection.project(point)?;
        Some(Pixel {
            row: self.y.nearest(scan.y)?,
            col: self.x.nearest(scan.x)?,
        })
    }

    pub fn cld1_to_pixel(self, cell: Cld1Cell) -> Option<Pixel> {
        self.point_to_pixel(cell.center()?)
    }

    pub fn pixel_to_cld1(
        self,
        pixel: Pixel,
        top_metres_msl: Option<i32>,
        parallax: &impl Parallax,
    ) -> Option<Cld1Cell> {
        let ground = self.pixel_to_point(pixel)?;
        Cld1Cell::from_point(parallax.correct(self.projection, ground, top_metres_msl)?)
    }
}

/// Receives the surface intersection and the observed top height in MSL metres.
pub trait Parallax {
    fn correct(
        &self,
        projection: Geostationary,
        surface: LatLon,
        top_metres_msl: Option<i32>,
    ) -> Option<LatLon>;
}

/// Pass-through hook for S-B1 prep.
pub struct Uncorrected;

impl Parallax for Uncorrected {
    fn correct(
        &self,
        _projection: Geostationary,
        surface: LatLon,
        _top_metres_msl: Option<i32>,
    ) -> Option<LatLon> {
        // TODO(S-B1): Intersect the same satellite ray at the measured top
        // height, then place its geodetic footprint in the CLD1 lattice.
        Some(surface)
    }
}

fn wrap_lon(lon: i64) -> i32 {
    let half_turn = i64::from(HALF_TURN);
    ((lon + half_turn).rem_euclid(2 * half_turn) - half_turn) as i32
}

// Internal products and quotients truncate toward zero. Wire conversions
// round nearest, with ties away from zero. isqrt returns the integer floor.
fn mul(a: i128, b: i128) -> i128 {
    a * b / ONE
}
fn div(a: i128, b: i128) -> i128 {
    a * ONE / b
}
fn sqrt(value: i128) -> i128 {
    ((value as u128) << 50).isqrt() as i128
}
fn hypot(a: i128, b: i128) -> i128 {
    sqrt(mul(a, a) + mul(b, b))
}
fn rounded(num: i128, den: i128) -> i128 {
    (num + num.signum() * (den / 2)) / den
}
fn to_picoradians(x: i128) -> i64 {
    rounded(x * PICORAD, ONE) as i64
}
fn to_radians(x: i32) -> i128 {
    rounded(i128::from(x) * PI, i128::from(HALF_TURN))
}
fn from_radians(x: i128) -> i32 {
    rounded(x * i128::from(HALF_TURN), PI) as i32
}

fn sin_cos(mut angle: i128) -> (i128, i128) {
    let mut cos_sign = 1;
    if angle > HALF_PI {
        angle = PI - angle;
        cos_sign = -1;
    } else if angle < -HALF_PI {
        angle = -PI - angle;
        cos_sign = -1;
    }
    let neg_square = -mul(angle, angle);
    let (mut sin, mut cos) = (angle, ONE);
    let (mut s, mut c) = (angle, ONE);
    for n in 1..=12 {
        s = mul(s, neg_square) / ((2 * n) * (2 * n + 1));
        c = mul(c, neg_square) / ((2 * n) * (2 * n - 1));
        sin += s;
        cos += c;
    }
    (sin, cos * cos_sign)
}

fn atan_unit(mut ratio: i128) -> i128 {
    let mut offset = 0;
    if ratio > 2 * ONE / 5 {
        ratio = div(ratio - ONE, ratio + ONE);
        offset = QUARTER_PI;
    }
    let neg_square = -mul(ratio, ratio);
    let mut power = ratio;
    let mut sum = power;
    for n in 1..=23 {
        power = mul(power, neg_square);
        sum += power / (2 * n + 1);
    }
    offset + sum
}

fn atan2(y: i128, x: i128) -> i128 {
    if x == 0 && y == 0 {
        return 0;
    }
    let a = x.abs();
    let b = y.abs();
    let acute = if b > a {
        HALF_PI - atan_unit(div(a, b))
    } else {
        atan_unit(div(b, a))
    };
    let magnitude = if x < 0 { PI - acute } else { acute };
    if y < 0 {
        -magnitude
    } else {
        magnitude
    }
}

// Convert an IEEE-754 binary attribute to Q50 from its exact dyadic value.
// Accepted magnitudes are at most one radian. NaNs and infinities fail.
fn attr_fixed(bits: FloatBits) -> Result<i128> {
    let (raw, fraction, bias, exp_mask) = match bits {
        FloatBits::F32(raw) => (u64::from(raw), 23, 127, 255),
        FloatBits::F64(raw) => (raw, 52, 1023, 2047),
    };
    let exponent = ((raw >> fraction) & exp_mask) as i32;
    let fraction_bits = raw & ((1 << fraction) - 1);
    if exponent > bias || exponent == bias && fraction_bits != 0 {
        return Err(Error::Grid);
    }
    let significand = i128::from(fraction_bits) + if exponent == 0 { 0 } else { 1 << fraction };
    let shift = exponent.max(1) - bias - fraction + 50;
    let value = if shift >= 0 {
        significand << shift
    } else if shift <= -64 {
        0
    } else {
        rounded(significand, 1 << -shift)
    };
    Ok(if raw >> (fraction + exp_mask.count_ones() as i32) == 0 {
        value
    } else {
        -value
    })
}
