//! Read-only US state index. The build script validates and packs the
//! Census rings. No GeoJSON parsing or per-point allocations at runtime.
mod grid;
use earth_world::terrain::roads::{
    levels::{Point, Ring},
    locations::{classify, Location},
};
use grid::{band, SCALE};

const ROWS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/states-rows"));
const EDGES: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/states-edges"));
const POINTS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/states-points"));

fn index(b: &[u8]) -> usize {
    u32::from_le_bytes(b[..4].try_into().unwrap()) as usize
}
fn coord(b: &[u8]) -> f64 {
    f64::from(i32::from_le_bytes(b[..4].try_into().unwrap())) / SCALE
}

fn lookup([x, y]: Point, rows: &[u8], edges: &[u8], points: &[u8]) -> Option<[u8; 2]> {
    if !(-90.0..=90.).contains(&y) || !x.is_finite() {
        return None;
    }
    let offsets = &rows[band(y) * 4..];
    let mut row = &edges[index(offsets)..index(&offsets[4..])];
    while !row.is_empty() {
        let count = u16::from_le_bytes([row[2], row[3]]) as usize;
        let (record, rest) = row.split_at(12 + count * 4);
        row = rest;
        if x < coord(&record[4..]) || x > coord(&record[8..]) {
            continue;
        }
        let mut odd = false;
        for edge in record[12..].as_chunks::<4>().0 {
            let p = &points[index(edge) * 8..];
            let (ay, by) = (coord(&p[4..]), coord(&p[12..]));
            if (ay > y) != (by > y) {
                let ax = coord(p);
                let bx = coord(&p[8..]);
                odd ^= x < ax + (y - ay) * (bx - ax) / (by - ay);
            }
        }
        if odd {
            return Some([record[0], record[1]]);
        }
    }
    None
}

pub fn at(point: Point) -> Option<[u8; 2]> {
    lookup(point, ROWS, EDGES, POINTS)
}
pub fn road(points: Ring<'_>) -> Location {
    classify(points, at)
}

/// European road details use the later midpoint. Ask the provider again
/// on each eligible request so a newly available border file is visible.
/// A damaged band is unknown, while errors opening the index propagate.
#[cfg(feature = "country-bands")]
pub fn road_with_borders<'a>(
    points: Ring<'_>,
    class: &str,
    enabled: bool,
    mut borders: impl FnMut() -> Result<Option<&'a crate::borders::Map>, &'static str>,
) -> Result<(Location, bool), &'static str> {
    let eu = earth_world::terrain::roads::europe::tertiary(enabled, class, points, |p| {
        Ok(borders()?.and_then(|map| map.country(p).ok().flatten()))
    })?;
    Ok((road(points), eu))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn states_and_islands() {
        for (p, c) in [
            ([-77.0365, 38.8977], *b"DC"),
            ([-157.8583, 21.3069], *b"HI"),
            ([-149.9, 61.22], *b"AK"),
            ([-73.98, 40.75], *b"NY"),
        ] {
            assert_eq!(at(p), Some(c));
        }
        assert_eq!(at([-123., 35.]), None);
        assert_eq!(at([0., f64::NAN]), None);
    }
}
