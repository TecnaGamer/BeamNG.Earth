//! Map requests for a rectangular road footprint. Cells inside the tile
//! come first. All neighbour passes share a single distance-ordered list.

pub type Cell = (u32, i64, i64);
const TILE: [&str; 6] = [
    "roads",
    "infrastructure",
    "land_use",
    "buildings",
    "building_parts",
    "water",
];

pub fn plan(
    mut cells: Vec<Cell>,
    buildings: bool,
    widths: bool,
    grade: bool,
    water: i64,
) -> Result<Vec<(Cell, &'static str)>, &'static str> {
    let Some(&(z, mut x0, mut y0)) = cells.first() else {
        return Ok(vec![]);
    };
    if z > 30 {
        return Err("invalid road tile zoom");
    }
    let n = 1_i64 << z;
    let (mut x1, mut y1) = (x0, y0);
    for &(zoom, x, y) in &cells {
        if zoom != z || !(0..n).contains(&x) || !(0..n).contains(&y) {
            return Err("invalid road tile cell");
        }
        x0 = x0.min(x);
        x1 = x1.max(x);
        y0 = y0.min(y);
        y1 = y1.max(y);
    }
    // cells_of_tile uses the min/max longitudes (no antimeridian split).
    // Its bounding box is a complete rectangle capped at 4096 cells.
    if cells.len() > 4096 || (x1 - x0 + 1) * (y1 - y0 + 1) != cells.len() as i64 {
        return Err("invalid road tile footprint");
    }
    let r = water.max(if grade || widths { 2 } else { 1 });
    if r > n || (x1 - x0 + 1 + 2 * r) * (y1 - y0 + 1 + 2 * r) > 1_048_576 {
        return Err("road tile ring too large");
    }
    let mut ring = Vec::new();
    for x in x0 - r..=x1 + r {
        let col = x.rem_euclid(n);
        // Twice the Manhattan distance avoids rounding half-cell centres.
        let dx = ((2 * col - x0 - x1 + n).rem_euclid(2 * n) - n).abs();
        for y in (y0 - r).max(0)..=(y1 + r).min(n - 1) {
            let depth = (x0 - x).max(x - x1).max(y0 - y).max(y - y1).max(0);
            if depth == 0 && (buildings || water <= 0) {
                continue;
            }
            ring.push((dx + (2 * y - y0 - y1).abs(), (z, col, y), depth));
        }
    }
    ring.sort_unstable();
    cells.sort_unstable();
    let layers = &TILE[..if buildings { 6 } else { 3 }];
    let mut out = Vec::with_capacity(cells.len() * layers.len() + ring.len());
    for key in cells {
        out.extend(layers.iter().map(|&layer| (key, layer)));
    }
    let mut add = |layer, lo, hi| {
        for &(_, key, depth) in &ring {
            if (lo..=hi).contains(&depth) {
                out.push((key, layer));
            }
        }
    };
    add("roads", 1, 1);
    if grade {
        add("roads", 2, 2);
    }
    if widths {
        add("buildings", 1, 2);
    }
    if water > 0 {
        add("water", i64::from(buildings), water);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wraps_columns_and_clips_rows() {
        let needs = plan(vec![(14, 0, 0)], false, false, false, 0).unwrap();
        assert_eq!(
            needs[3..],
            [
                ((14, 0, 1), "roads"),
                ((14, 1, 0), "roads"),
                ((14, 16383, 0), "roads"),
                ((14, 1, 1), "roads"),
                ((14, 16383, 1), "roads")
            ]
        );
    }

    #[test]
    fn disabled_buildings_still_need_local_water_in_distance_order() {
        let own = (14, 100, 100);
        let needs = plan(vec![own], false, true, true, 3).unwrap();
        assert_eq!(needs.len(), 3 + 8 + 16 + 24 + 49);
        assert_eq!(needs[51], (own, "water"));
        assert_eq!(needs.iter().filter(|&&(k, _)| k == own).count(), 4);
        assert_eq!(needs[10].1, "roads");
        assert_eq!(needs[11], ((14, 98, 100), "roads"));
    }

    #[test]
    fn budgets_before_allocation() {
        assert!(plan(vec![(14, 2, 3)], true, true, true, i64::MAX).is_err());
        assert!(plan(vec![(14, 0, 0), (14, 16383, 0)], false, true, false, 1).is_err());
        assert!(plan(vec![], true, true, true, 1).unwrap().is_empty());
    }
}
