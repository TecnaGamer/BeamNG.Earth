//! Normalize a map destination exactly once before the preload queue sees it.
pub type Point = (f64, f64);

pub fn point(lat: f64, lon: f64) -> Option<Point> {
    if !(-90.0..=90.0).contains(&lat) || !lon.is_finite() {
        return None;
    }
    Some((lat, (lon + 180.).rem_euclid(360.) - 180.))
}

pub fn repeat(last: Option<Point>, (lat, lon): Point) -> bool {
    last.is_some_and(|(x, y)| (x - lat).abs() < 1e-3 && (y - lon).abs() < 1e-3)
}

use std::collections::BTreeSet;

pub type Cell = (u32, i64, i64);

/// The first grading pass reads roads in the neighbouring cells, and
/// infrastructure only inside the actual tile. Build the union directly:
/// ordering each tile separately is wasted when the final queue is sorted
/// relative to the destination, and building and water layers wait for it.
#[derive(Default)]
pub struct Coverage {
    pub roads: BTreeSet<Cell>,
    pub infrastructure: BTreeSet<Cell>,
    pub towns: BTreeSet<Cell>,
}

impl Coverage {
    pub fn include(&mut self, keys: &[Cell], grade: bool) -> Result<(), &'static str> {
        let Some(&(z, x, y)) = keys.first() else {
            return Ok(());
        };
        if z > 30 {
            return Err("invalid map zoom");
        }
        let n = 1i64 << z;
        let (mut x0, mut x1, mut y0, mut y1) = (x, x, y, y);
        for &(level, c, r) in keys {
            if level != z || !(0..n).contains(&c) || !(0..n).contains(&r) {
                return Err("invalid map cell");
            }
            x0 = x0.min(c);
            x1 = x1.max(c);
            y0 = y0.min(r);
            y1 = y1.max(r);
        }
        // cells_of_tile requests a non-wrapping bounding rectangle from
        // cells_for_bbox, which limits it to 4096 entries. Check the span
        // too so a malformed pair cannot expand into a world-sized ring.
        if (x1 - x0 + 1) * (y1 - y0 + 1) > 4096 {
            return Err("map tile exceeds the cell limit");
        }
        self.infrastructure.extend(keys);
        // The second ring includes the first. Clip north and south but
        // wrap east and west just as roads.tile_needs does.
        let radius = if grade { 2 } else { 1 };
        for col in x0 - radius..=x1 + radius {
            let c = col.rem_euclid(n);
            for r in (y0 - radius).max(0)..=(y1 + radius).min(n - 1) {
                self.roads.insert((z, c, r));
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn signed_and_wrapped_longitudes() {
        for lon in [-540., -180., 180., 540.] {
            assert_eq!(point(90., lon), Some((90., -180.)));
        }
        assert_eq!(point(-90., -721.25), Some((-90., -1.25)));
        assert_eq!(point(91., 1.), None);
        assert_eq!(point(f64::NAN, 0.), None);
        assert_eq!(point(1., f64::INFINITY), None);
    }
    #[test]
    fn legacy_tolerance_is_strict_on_both_axes() {
        let last = Some((0., 0.));
        assert!(repeat(last, (0.0009, -0.0009)));
        assert!(!repeat(last, (0., -0.001)));
        assert!(!repeat(last, (0.001, 0.)));
        assert!(!repeat(None, (0., 0.)));
    }

    #[test]
    fn rings_wrap_columns_and_clip_rows() {
        let mut plan = Coverage::default();
        plan.include(&[(4, 0, 0)], false).unwrap();
        assert_eq!(plan.roads.len(), 6);
        assert!(plan.roads.contains(&(4, 15, 1)));
        plan.include(&[(4, 0, 0)], true).unwrap();
        assert_eq!(plan.roads.len(), 15);
        assert_eq!(plan.infrastructure.len(), 1);
        assert!(plan.roads.contains(&(4, 14, 2)));
        assert!(plan.include(&[(20, 0, 0), (20, 10000, 0)], true).is_err());
        assert_eq!(plan.roads.len(), 15);
    }
}
