//! Which cells a new block will want: those that it touches and one ring around
//! them. An error at an edge costs one question later, so the plain formula of
//! the map's tiles will do.
use super::{
    index::{TAGS_ZOOM, ZOOM},
    part::Cell,
};

/// In one order. A block of 2 km touches 4 cells at the equator, and 3 x 3 with
/// the ring make 16; near 85 degrees it would be 200.
const LIMIT: usize = 100;
const SIDE: i64 = 1 << ZOOM;

/// Column and row of a point, with parts of a cell. None: beyond the map.
fn place((lat, lon): (f64, f64)) -> Option<(f64, f64)> {
    let y = (1. - lat.to_radians().tan().asinh() / std::f64::consts::PI) / 2.;
    let on_map = lon.is_finite() && (0. ..1.).contains(&y);
    on_map.then_some(((lon + 180.) / 360. * SIDE as f64, y * SIDE as f64))
}

/// `outline` are points on the edge of the block, latitude and longitude. The
/// nearest cells come first.
pub fn around(outline: &[(f64, f64)]) -> Vec<Cell> {
    let side = SIDE as f64;
    let Some(points) = outline
        .iter()
        .map(|&p| place(p))
        .collect::<Option<Vec<_>>>()
    else {
        return Vec::new();
    };
    let Some(&(home, _)) = points.first() else {
        return Vec::new();
    };
    // Around the globe the short way: 180 degrees is no edge.
    let near = |x: f64| x - ((x - home) / side).round() * side;
    let ends = |all: &mut dyn Iterator<Item = f64>| {
        all.fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), v| {
            (a.min(v), b.max(v))
        })
    };
    let (west, east) = ends(&mut points.iter().map(|p| near(p.0)));
    let (north, south) = ends(&mut points.iter().map(|p| p.1));
    if east - west > LIMIT as f64 || south - north > LIMIT as f64 {
        return Vec::new(); // a block around a pole
    }
    let middle = ((west + east) / 2., (north + south) / 2.);
    let with_ring = |from: f64, to: f64| from.floor() as i64 - 1..=to.floor() as i64 + 1;
    let mut cells: Vec<(f64, Cell)> = with_ring(north, south)
        .filter(|y| (0..SIDE).contains(y))
        .flat_map(|y| with_ring(west, east).map(move |x| (x, y)))
        .map(|(x, y)| {
            let (dx, dy) = (x as f64 + 0.5 - middle.0, y as f64 + 0.5 - middle.1);
            (dx * dx + dy * dy, (x.rem_euclid(SIDE) as u16, y as u16))
        })
        .collect();
    cells.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
    cells.truncate(LIMIT);
    cells.into_iter().map(|(_, cell)| cell).collect()
}

/// The larger cells of the road tags that these lie in, the nearest first.
pub fn tags(cells: &[Cell]) -> Vec<Cell> {
    let mut out = Vec::new();
    for (x, y) in cells.iter().map(|&(x, y)| (x >> UP, y >> UP)) {
        if !out.contains(&(x, y)) {
            out.push((x, y));
        }
    }
    out
}
const UP: u8 = ZOOM - TAGS_ZOOM;

#[cfg(test)]
mod tests {
    use super::*;

    /// A square around a point, in degrees.
    fn square(lat: f64, lon: f64, half: f64) -> [(f64, f64); 4] {
        [(-1., -1.), (-1., 1.), (1., 1.), (1., -1.)].map(|(n, e)| (lat + n * half, lon + e * half))
    }

    /// First and last column and row, and how many.
    fn ends(cells: &[Cell]) -> (u16, u16, u16, u16, usize) {
        let x = || cells.iter().map(|c| c.0);
        let y = || cells.iter().map(|c| c.1);
        let ends = (x().min(), x().max(), y().min(), y().max());
        let (Some(a), Some(b), Some(c), Some(d)) = ends else {
            return (0, 0, 0, 0, 0);
        };
        (a, b, c, d, cells.len())
    }

    #[test]
    fn a_block_inside_a_cell_wants_the_nine_around_it() {
        // Rothenburg. Python's mapcells.cell_of has the same cell.
        let cells = around(&square(49.3771, 10.1786, 0.0001));
        assert_eq!(cells[0], (8655, 5600));
        assert_eq!(ends(&cells), (8654, 8656, 5599, 5601, 9));
    }

    #[test]
    fn four_by_four_cells_share_their_road_tags() {
        let cells = around(&square(49.3771, 10.1786, 0.0001));
        // The column 8656 is the first of the next one.
        assert_eq!(
            tags(&cells),
            [(2163, 1400), (2163, 1399), (2164, 1400), (2164, 1399)]
        );
        assert_eq!(tags(&[]), []);
    }

    #[test]
    fn a_block_over_a_corner_wants_sixteen() {
        assert_eq!(
            ends(&around(&square(0., 0., 0.009))),
            (8190, 8193, 8190, 8193, 16)
        );
    }

    #[test]
    fn the_map_has_no_edge_at_180_degrees() {
        for lon in [180., -180.] {
            let mut cells = around(&square(10., lon, 0.001));
            cells.sort_unstable();
            let columns: std::collections::BTreeSet<_> = cells.iter().map(|c| c.0).collect();
            assert_eq!(
                columns.into_iter().collect::<Vec<_>>(),
                [0, 1, 16382, 16383]
            );
        }
    }

    #[test]
    fn near_the_poles_there_are_few_or_none() {
        // The first row has no row above it.
        let cells = around(&square(85.0505, 10.1, 0.0001));
        assert_eq!(cells.iter().map(|c| c.1).min(), Some(0));
        assert_eq!(cells.iter().map(|c| c.1).max(), Some(1));
        let wide = around(&[(84.9, 10.), (84.92, 10.24)]);
        assert_eq!(wide.len(), LIMIT);
        for outline in [square(86., 10., 0.01), square(f64::NAN, 10., 0.01)] {
            assert!(around(&outline).is_empty());
        }
        let around_the_pole = [(85., 0.), (85., 90.), (85., 180.), (85., -90.)];
        assert!(around(&around_the_pole).is_empty());
        assert!(around(&[]).is_empty());
    }
}
