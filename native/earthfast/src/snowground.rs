//! Static snowground/v2. A 4° shard is a single zstd frame. Its inflated layout,
//! all little-endian, is "BSGR", version:u8=2, shard_x:u8, shard_y:u8, cells:u16,
//! then the 32 raw bytes of manifest.json's ground_id (SHA-256, including the DEM
//! and kernel identity). J5 must check this ID against its pinned manifest.
//! Every cell uses S1 near ground (zoom 9, 0.002°). S1 far ground uses zoom 8,
//! 0.004°. Whether to use the pack there is an open J5 decision.
//! Each land cell in (cj,ci) order: ci:u16, cj:u16, zmin:i16, zmax:i16 (metres),
//! followed by IMS then GIBS. Each layer: runs:u16, then for every contiguous
//! horizontal run in row-major order: global_row:u16, first_col:u32, len:u16,
//! then len pairs (absolute 150 m band:i8, aspect:i8). Flat aspect (0) counts in
//! both columns. An empty IMS layer is valid. Omitted cells have no S1 land.

use crate::snowobs::{band_of, ims_pixel, pixel_ground, GIBS_L7_DEG, GIBS_TILE_PX, IMS_N};

pub const SIDE: usize = 129; // 125 inner samples, 2 halo samples on each side
pub const RES: f64 = 0.002;
const HALO_SAMPLES: usize = 2;
pub const HALO: f64 = HALO_SAMPLES as f64 * RES;

#[derive(Clone, Copy)]
struct Window {
    row: i32,
    col: i32,
    rows: usize,
    cols: usize,
}

impl Window {
    fn inclusive(r0: i32, r1: i32, c0: i32, c1: i32) -> Self {
        Self {
            row: r0,
            col: c0,
            rows: (r1 - r0 + 1) as usize,
            cols: (c1 - c0 + 1) as usize,
        }
    }

    fn index(self, r: i32, c: i32) -> Option<usize> {
        let (i, j) = (
            usize::try_from(r - self.row).ok()?,
            usize::try_from(c - self.col).ok()?,
        );
        (i < self.rows && j < self.cols).then(|| i * self.cols + j)
    }
}

struct Pixel {
    row: u16,
    col: u32,
    band: i8,
    aspect: i8,
}

struct Cell {
    south: f64,
    west: f64,
    north: f64,
    east: f64,
}

impl Cell {
    fn ims_window(&self) -> Option<Window> {
        // S1 asks all four corners and the centre. Even a single off-map corner disables IMS.
        let points = [
            (self.south, self.west),
            (self.south, self.east),
            (self.north, self.west),
            (self.north, self.east),
            ((self.south + self.north) / 2., (self.west + self.east) / 2.),
        ];
        let (mut r0, mut r1, mut c0, mut c1) = (IMS_N, 0, IMS_N, 0);
        for (lat, lon) in points {
            let (r, c) = ims_pixel(lat, lon)?;
            r0 = r0.min(r);
            r1 = r1.max(r);
            c0 = c0.min(c);
            c1 = c1.max(c);
        }
        Some(Window::inclusive(
            r0 as i32 - 2,
            r1 as i32 + 2,
            c0 as i32 - 2,
            c1 as i32 + 2,
        ))
    }

    fn layer(
        &self,
        dem: &[f32],
        w: Window,
        locate: impl Fn(f64, f64) -> Option<usize>,
        out: &mut Vec<u8>,
    ) -> Result<(), String> {
        let ground = pixel_ground(
            dem,
            SIDE,
            SIDE,
            self.north + HALO,
            self.west - HALO,
            RES,
            w.rows * w.cols,
            locate,
        );
        let bounds = |degrees: f64| (degrees * 1e5).round() as i32;
        let lat = bounds(self.south)..bounds(self.north);
        let lon = bounds(self.west)..bounds(self.east);
        let mut pixels = Vec::new();
        for (ix, g) in ground.iter().enumerate() {
            if g.n > 0 && lat.contains(&g.lat_e5) && lon.contains(&g.lon_e5) {
                let row = w.row + (ix / w.cols) as i32;
                let col = w.col + (ix % w.cols) as i32;
                pixels.push(Pixel {
                    row: u16::try_from(row).map_err(|_| "global pixel row out of range")?,
                    col: u32::try_from(col).map_err(|_| "global pixel column out of range")?,
                    band: i8::try_from(band_of(g.z))
                        .map_err(|_| "pixel band outside snowground/v2")?,
                    aspect: g.aspect,
                });
            }
        }
        let count_at = out.len();
        out.extend(0u16.to_le_bytes());
        let mut count = 0u16;
        for run in pixels.chunk_by(|a, b| a.row == b.row && a.col + 1 == b.col) {
            count += 1;
            out.extend(run[0].row.to_le_bytes());
            out.extend(run[0].col.to_le_bytes());
            out.extend((run.len() as u16).to_le_bytes());
            for p in run {
                out.extend([p.band as u8, p.aspect as u8]);
            }
        }
        out[count_at..count_at + 2].copy_from_slice(&count.to_le_bytes());
        Ok(())
    }
}

/// Append one land record. Ocean produces zero bytes. The caller checks key order.
/// The DEM is the same float32 sample lattice as both near-ring S1 ground calls.
pub fn append_cell(out: &mut Vec<u8>, ci: u16, cj: u16, dem: &[f32]) -> Result<bool, String> {
    if ci >= 1440 || cj >= 720 || dem.len() != SIDE * SIDE {
        return Err("invalid cell or DEM shape".into());
    }
    let mut lo = f32::INFINITY;
    let mut hi = f32::NEG_INFINITY;
    let inner = HALO_SAMPLES..SIDE - HALO_SAMPLES;
    for (i, row) in dem.chunks_exact(SIDE).enumerate() {
        for (j, &z) in row.iter().enumerate() {
            if !z.is_finite() {
                continue;
            }
            // Bound the input before rounding or band_of's integer arithmetic.
            if z < i16::MIN as f32 || z > i16::MAX as f32 {
                return Err("DEM height outside snowground/v2".into());
            }
            if inner.contains(&i) && inner.contains(&j) && z > 0.5 {
                lo = lo.min(z);
                hi = hi.max(z);
            }
        }
    }
    if lo > hi {
        return Ok(false);
    }
    out.extend(ci.to_le_bytes());
    out.extend(cj.to_le_bytes());
    out.extend((lo.floor() as i16).to_le_bytes());
    out.extend((hi.ceil() as i16).to_le_bytes());

    let north = 90. - f64::from(cj) * 0.25;
    let west = f64::from(ci) * 0.25 - 180.;
    let cell = Cell {
        south: north - 0.25,
        west,
        north,
        east: west + 0.25,
    };
    if let Some(w) = cell.ims_window() {
        cell.layer(
            dem,
            w,
            |la, lo| {
                let (r, c) = ims_pixel(la, lo)?;
                w.index(r as i32, c as i32)
            },
            out,
        )?;
    } else {
        out.extend(0u16.to_le_bytes());
    }
    // Retain S1's window-local subtraction before floor (ties at exact boundaries).
    let px = GIBS_L7_DEG / GIBS_TILE_PX as f64;
    let row = |lat: f64| ((90. - lat) / px).floor() as i32;
    let col = |lon: f64| ((lon + 180.) / px).floor() as i32;
    let w = Window::inclusive(
        row(north + HALO),
        row(cell.south - HALO),
        col(west - HALO),
        col(cell.east + HALO),
    );
    let (gn, gw) = (90. - f64::from(w.row) * px, -180. + f64::from(w.col) * px);
    cell.layer(
        dem,
        w,
        |la, lo| {
            let r = ((gn - la) / px).floor() as i32;
            let c = ((lo - gw) / px).floor() as i32;
            w.index(w.row + r, w.col + c)
        },
        out,
    )?;
    Ok(true)
}
