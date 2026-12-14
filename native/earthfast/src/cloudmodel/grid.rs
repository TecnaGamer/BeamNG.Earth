use crate::dm::Dm;
use std::f64::consts::FRAC_PI_4;
use wxsky_frames::Grid;

pub(super) const GFS_NX: usize = 1440;
pub(super) const GFS_NY: usize = 721;
pub(super) const HRRR_NX: usize = 1799;
pub(super) const HRRR_NY: usize = 1059;

pub const GLOBAL_GRID: Grid = Grid {
    lat0: 90_000_000,
    lon0: -180_000_000,
    dlat: 250_000,
    dlon: 250_000,
    nx: GFS_NX as u16,
    ny: GFS_NY as u16,
};

/// CONUS centers from 50 N, 125 W to 23 N, 65 W.
pub const CONUS_GRID: Grid = Grid {
    lat0: 50_000_000,
    lon0: -125_000_000,
    dlat: 30_000,
    dlon: 30_000,
    nx: 2001,
    ny: 901,
};

// HRRR wgrib2 template 3.30 geometry from the CONUS surface product.
pub(super) const HRRR_FIRST_LAT: u32 = 21_138_123;
pub(super) const HRRR_FIRST_LON: u32 = 237_280_472;
pub(super) const HRRR_LAD: u32 = 38_500_000;
pub(super) const HRRR_LOV: u32 = 262_500_000;
pub(super) const HRRR_STEP_MM: i64 = 3_000_000;
const DEG: i64 = 1_000_000;
const TRIG_SCALE: i64 = 100_000_000;

pub(super) fn gfs_index(row: usize, col: usize) -> usize {
    row * GFS_NX + (col + GFS_NX / 2) % GFS_NX
}

pub(super) struct LambertLookup {
    radius: Vec<i64>,
    angles: Vec<(i64, i64)>,
    first_x: i64,
    first_y: i64,
}

impl LambertLookup {
    pub(super) fn new() -> Self {
        // Spherical tangent Lambert conformal. Use the repository's pinned,
        // deterministic math to build two 1-D tables. Per-cell work is integer.
        let parallel = radians(i64::from(HRRR_LAD));
        let (n, cos_parallel) = parallel.dsin_cos();
        // Shape of Earth 6, spherical radius 6,371,229 m.
        let scale =
            6_371_229_000.0 * cos_parallel / n * (FRAC_PI_4 + parallel / 2.0).dtan().dpowf(n);
        let radius_at =
            |lat| (scale / (FRAC_PI_4 + radians(lat) / 2.0).dtan().dpowf(n)).round() as i64;
        let angle_at = |lon: i64| {
            let diff = (lon - i64::from(HRRR_LOV) + 180 * DEG).rem_euclid(360 * DEG) - 180 * DEG;
            let (sin, cos) = (n * radians(diff)).dsin_cos();
            (
                (sin * TRIG_SCALE as f64).round() as i64,
                (cos * TRIG_SCALE as f64).round() as i64,
            )
        };
        let (first_x, first_y) = project(
            radius_at(i64::from(HRRR_FIRST_LAT)),
            angle_at(i64::from(HRRR_FIRST_LON)),
        );
        Self {
            radius: (0..CONUS_GRID.ny)
                .map(|row| {
                    radius_at(
                        i64::from(CONUS_GRID.lat0) - i64::from(row) * i64::from(CONUS_GRID.dlat),
                    )
                })
                .collect(),
            angles: (0..CONUS_GRID.nx)
                .map(|col| {
                    angle_at(
                        i64::from(CONUS_GRID.lon0) + i64::from(col) * i64::from(CONUS_GRID.dlon),
                    )
                })
                .collect(),
            first_x,
            first_y,
        }
    }

    pub(super) fn index(&self, row: usize, col: usize) -> Option<usize> {
        let (x, y) = project(self.radius[row], self.angles[col]);
        // Closest native grid point. A half-cell overhang is within its footprint.
        // Ties round towards the larger native index.
        let i = (x - self.first_x + HRRR_STEP_MM / 2).div_euclid(HRRR_STEP_MM);
        let j = (y - self.first_y + HRRR_STEP_MM / 2).div_euclid(HRRR_STEP_MM);
        if (0..HRRR_NX as i64).contains(&i) && (0..HRRR_NY as i64).contains(&j) {
            Some(j as usize * HRRR_NX + i as usize)
        } else {
            None
        }
    }
}

fn radians(microdegrees: i64) -> f64 {
    (microdegrees as f64 / DEG as f64).to_radians()
}

fn project(radius: i64, (sin, cos): (i64, i64)) -> (i64, i64) {
    (radius * sin / TRIG_SCALE, -radius * cos / TRIG_SCALE)
}
