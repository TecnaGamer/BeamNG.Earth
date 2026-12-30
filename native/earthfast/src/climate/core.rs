//! Beck et al. (2023), CC BY 4.0. Bundled 1991-2020 Koppen-Geiger
//! classes at 0.1 degrees. Zero is water and 1 through 30 are land.
use std::{collections::HashMap, fs::File, io, path::Path};
pub const WIDTH: usize = 3600;
pub const HEIGHT: usize = 1800;
pub const RES: f64 = 0.1;
const NEAR: i64 = 3;

pub fn read_grid(path: &Path) -> io::Result<Vec<u8>> {
    let mut reader = png::Decoder::new(std::io::BufReader::new(File::open(path)?)).read_info()?;
    let info = reader.info();
    if info.width != WIDTH as u32
        || info.height != HEIGHT as u32
        || info.color_type != png::ColorType::Grayscale
        || info.bit_depth != png::BitDepth::Eight
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid climate map dimensions or pixel format",
        ));
    }
    let mut grid = vec![0; WIDTH * HEIGHT];
    reader.next_frame(&mut grid)?;
    if grid.iter().any(|&k| k > 30) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid climate class",
        ));
    }
    Ok(grid)
}

/// Sea pixels use the most frequent land class within three pixels.
/// Wrap east/west, clip at the poles and choose the lowest class on ties.
pub fn point(grid: &[u8], lat: f64, lon: f64) -> u8 {
    let y = (((90. - lat) / RES) as i64).clamp(0, HEIGHT as i64 - 1);
    let x = ((lon + 180.).rem_euclid(360.) / RES) as i64 % WIDTH as i64;
    let class = grid[y as usize * WIDTH + x as usize];
    if class != 0 {
        return class;
    }
    let mut counts = [0u8; 256];
    let mut best = 0;
    for row in (y - NEAR).max(0)..=(y + NEAR).min(HEIGHT as i64 - 1) {
        let start = row as usize * WIDTH;
        for col in x - NEAR..=x + NEAR {
            let k = grid[start + col.rem_euclid(WIDTH as i64) as usize] as usize;
            if k == 0 {
                continue;
            }
            counts[k] += 1;
            if counts[k] > counts[best] || (counts[k] == counts[best] && k < best) {
                best = k;
            }
        }
    }
    best as u8
}

/// Preserve the original signed, flattened cell identity and sample its
/// centre so adjacent cliff tiles agree even on a cell edge. Most points
/// along a row repeat the last key. No sort or inverse array is needed.
pub fn cliff_cells(grid: &[u8], lat: &[f64], lon: &[f64]) -> Vec<i64> {
    let mut classes = HashMap::new();
    let mut result = Vec::with_capacity(lat.len());
    let mut last = None;
    for (&la, &lo) in lat.iter().zip(lon) {
        let row = ((90. - la) / RES).floor() as i64;
        let col = ((lo + 180.) / RES).floor() as i64;
        let key = row.wrapping_mul(WIDTH as i64).wrapping_add(col);
        if let Some((prev, value)) = last {
            if key == prev {
                result.push(value);
                continue;
            }
        }
        let value = *classes.entry(key).or_insert_with(|| {
            let center_lat = 90. - (key.div_euclid(WIDTH as i64) as f64 + 0.5) * RES;
            let center_lon = (key.rem_euclid(WIDTH as i64) as f64 + 0.5) * RES - 180.;
            i64::from(point(grid, center_lat, center_lon))
        });
        result.push(value);
        last = Some((key, value));
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wraps_longitude_clips_latitude_and_breaks_ties() {
        let mut g = vec![0; WIDTH * HEIGHT];
        g[WIDTH - 1] = 9;
        g[1] = 3;
        g[(HEIGHT - 1) * WIDTH] = 7;
        assert_eq!(point(&g, 90., 180.), 3);
        g[2] = 9;
        assert_eq!(point(&g, 90., -180.), 9);
        assert_eq!(point(&g, -91., -180.), 7);
        assert_eq!(point(&g, 0., 0.), 0);
    }
    #[test]
    fn cliff_keys_keep_their_input_order() {
        let mut g = vec![0; WIDTH * HEIGHT];
        g[0] = 2;
        g[WIDTH] = 3;
        assert_eq!(
            cliff_cells(&g, &[90., 90., 90., 90.], &[180., -180., -180., 180.]),
            [3, 2, 2, 3]
        );
    }
}
