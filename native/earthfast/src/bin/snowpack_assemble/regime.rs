//! Beck et al. (2023), Scientific Data 10, 724, CC BY 4.0. The source raster
//! is indexed NW to SE, with class zero for water.
use crate::{snow, snowpack};
use std::io::Cursor;

pub const TABLE: &[u8; 1440 * 720] = include_bytes!("regime.u8");
pub const TABLE_SHA: &str = include_str!("regime.u8.sha256");

fn source_axis(cells: usize) -> Vec<Vec<usize>> {
    (0..cells)
        .map(|j| {
            let start = 5 * j;
            (start / 2..=(start + 5) / 2)
                .filter(|k| start < 1 + 2 * k && 1 + 2 * k < start + 5)
                .collect()
        })
        .collect()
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
    let cols = source_axis(snowpack::CELLS_X as usize);
    let rows = source_axis(snowpack::CELLS_Y as usize);
    let mut out = Vec::with_capacity(TABLE.len());
    let classes = &classes;
    for y in rows {
        for x in &cols {
            let k = mode(
                y.iter()
                    .flat_map(|&j| x.iter().map(move |&i| classes[j * 3600 + i])),
            );
            out.push(snow::regime_of_koppen(k) as u8);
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
            source_axis(4),
            [vec![0, 1], vec![3, 4], vec![5, 6], vec![8, 9]]
        );
        assert_eq!(mode([0, 25, 7, 0].into_iter()), 7);
        assert_eq!(mode([0, 0].into_iter()), 0);
    }
}
