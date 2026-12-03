//! Beck et al. (2023), Scientific Data 10, 724, CC BY 4.0. The source raster
//! is indexed NW to SE, with class zero for water.
//! A cell uses the mode of its interior land centres, then the mode of all
//! land pixels with positive-area overlap. A modal tie goes to the lower class.
//! If neither has land, search up to three Chebyshev rings outside the overlap
//! rectangle (0.1° per ring). In the first ring with land, choose the closest
//! centre by squared distance in 1/40° units, then by north-to-south row and
//! west-to-east wrapped column. The search wraps longitude and clips latitude.
//! Only J3's land cells use the baked regimes.
use crate::{snow, snowpack};
use std::io::Cursor;
use std::ops::Range;

pub const TABLE: &[u8; 1440 * 720] = include_bytes!("regime.u8");
pub const TABLE_SHA: &str = include_str!("regime.u8.sha256");
const WIDTH: i32 = 3600;
const HEIGHT: i32 = 1800;
const LAND_RINGS: i32 = 3;

struct Axis {
    centre: i32,
    interior: Range<i32>,
    overlap: Range<i32>,
}

impl Axis {
    fn new(cell: i32) -> Self {
        // Bounds in 1/20° units, pixel centres at 2k+1. Convert the cell
        // centre to 1/40° units to keep the distance comparison integral.
        let start = 5 * cell;
        Self {
            centre: 2 * start + 5,
            interior: (start + 1) / 2..(start + 5) / 2,
            overlap: start / 2..(start + 6) / 2,
        }
    }
}

fn mode(classes: impl Iterator<Item = u8>) -> i64 {
    let mut counts = [0u8; 31];
    for class in classes.filter(|&v| v != 0) {
        counts[class as usize] += 1;
    }
    let mut best = 0;
    for class in 1..counts.len() {
        if counts[class] > counts[best] {
            best = class;
        }
    }
    best as i64
}

fn pixel(classes: &[u8], x: i32, y: i32) -> u8 {
    classes[(y * WIDTH + x) as usize]
}

fn rectangle_mode(classes: &[u8], x: Range<i32>, y: Range<i32>) -> i64 {
    mode(y.flat_map(|j| x.clone().map(move |i| pixel(classes, i, j))))
}

fn nearest_land(classes: &[u8], x: &Axis, y: &Axis) -> i64 {
    for ring in 1..=LAND_RINGS {
        let mut best = None;
        for j in (y.overlap.start - ring).max(0)..(y.overlap.end + ring).min(HEIGHT) {
            // Top and bottom rows include their corners. The interior rows
            // contribute only the west and east edges.
            let left = x.overlap.start - ring;
            let right = x.overlap.end - 1 + ring;
            let full_row = j == y.overlap.start - ring || j == y.overlap.end - 1 + ring;
            let middle = if full_row { left + 1..right } else { 0..0 };
            for i in std::iter::once(left)
                .chain(middle)
                .chain(std::iter::once(right))
            {
                let col = i.rem_euclid(WIDTH);
                let class = pixel(classes, col, j);
                if class != 0 {
                    let d = (4 * i + 2 - x.centre).pow(2) + (4 * j + 2 - y.centre).pow(2);
                    let candidate = (d, j, col, class);
                    best = Some(best.map_or(candidate, |old| candidate.min(old)));
                }
            }
        }
        if let Some((_, _, _, class)) = best {
            return i64::from(class);
        }
    }
    0
}

fn sample(classes: &[u8], x: &Axis, y: &Axis) -> i64 {
    let interior = rectangle_mode(classes, x.interior.clone(), y.interior.clone());
    if interior != 0 {
        return interior;
    }
    let overlap = rectangle_mode(classes, x.overlap.clone(), y.overlap.clone());
    if overlap != 0 {
        return overlap;
    }
    nearest_land(classes, x, y)
}

pub fn bake(png: &[u8]) -> Result<Vec<u8>, String> {
    let mut reader = png::Decoder::new(Cursor::new(png))
        .read_info()
        .map_err(|e| e.to_string())?;
    let info = reader.info();
    if (info.width, info.height, info.color_type, info.bit_depth)
        != (3600, 1800, png::ColorType::Grayscale, png::BitDepth::Eight)
    {
        return Err("wrong Köppen raster dimensions or format".into());
    }
    let mut classes = vec![0; 3600 * 1800];
    reader.next_frame(&mut classes).map_err(|e| e.to_string())?;
    if classes.iter().any(|&v| v > 30) {
        return Err("unknown Köppen class".into());
    }
    let cols: Vec<_> = (0..i32::from(snowpack::CELLS_X)).map(Axis::new).collect();
    let rows = (0..i32::from(snowpack::CELLS_Y)).map(Axis::new);
    let mut out = Vec::with_capacity(TABLE.len());
    for y in rows {
        for x in &cols {
            out.push(snow::regime_of_koppen(sample(&classes, x, &y)) as u8);
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn j2c_regime_golden() {
        let source = include_bytes!("../../../../../server/koppen_1991_2020_0p1.png");
        let actual = bake(source).unwrap();
        assert_eq!(actual, TABLE);
        assert_eq!(
            snowpack::hex(&snowpack::sha256(&actual)),
            TABLE_SHA.split_whitespace().next().unwrap()
        );
        assert_eq!(
            (0..4).map(|i| Axis::new(i).interior).collect::<Vec<_>>(),
            [0..2, 3..5, 5..7, 8..10]
        );
        assert_eq!(mode([0, 25, 7, 0].into_iter()), 7);
        assert_eq!(mode([0, 0].into_iter()), 0);
    }

    #[test]
    fn j2c_regime_overlap_and_nearest_land() {
        let mut classes = vec![0; (WIDTH * HEIGHT) as usize];
        let x = Axis::new(0);
        let y = Axis::new(0);
        classes[2] = 25; // centre on the common boundary, overlaps both cells
        assert_eq!(sample(&classes, &x, &y), 25);
        assert_eq!(sample(&classes, &Axis::new(1), &y), 25);
        classes[0] = 7; // interior takes priority
        assert_eq!(sample(&classes, &x, &y), 7);
        classes[0] = 0;
        classes[2] = 0;
        assert_eq!(sample(&classes, &x, &y), 0);

        let y = Axis::new(2);
        classes[(6 * WIDTH - 1) as usize] = 28; // wrapped (3599, 5)
        classes[(4 * WIDTH) as usize] = 25; // (0, 4)
        assert_eq!(sample(&classes, &x, &y), 25); // same distance, northern row wins
        classes[(7 * WIDTH - 1) as usize] = 15; // wrapped (3599, 6)
        assert_eq!(sample(&classes, &x, &y), 15); // same ring, shorter distance wins
    }
}
