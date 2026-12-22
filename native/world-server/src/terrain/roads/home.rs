//! A road uses the lane solve of its first point's map cell. Copying the
//! result prevents width steps between neighbouring sections of one road.
#[path = "../../../../earthfast/src/mapcells/grid.rs"]
mod grid;

use super::{
    flow::{Correction, Segment},
    Bounds,
};
use crate::geodesy::Frame;
use std::collections::{BTreeSet, HashMap};

const ZOOM: u32 = 14;
const SIDE: i32 = 1 << ZOOM;
const MAX_CELLS: usize = 4096;

#[derive(Clone, Copy, Debug, Hash, PartialEq, Eq)]
pub struct Cell {
    x: u16,
    y: u16,
}

impl Cell {
    pub fn new(x: u16, y: u16) -> Option<Self> {
        (i32::from(x) < SIDE && i32::from(y) < SIDE).then_some(Self { x, y })
    }

    pub fn xy(self) -> [u16; 2] {
        [self.x, self.y]
    }

    pub fn at([lon, lat]: [f64; 2]) -> Result<Self, &'static str> {
        if !(-grid::MAX_LAT..=grid::MAX_LAT).contains(&lat) || !lon.is_finite() {
            return Err("point outside Web Mercator");
        }
        // Allow unwrapped longitudes around the dateline. Reduce only if
        // the raw column would not fit the signed tile index.
        let lon = if (lon / 360. * f64::from(SIDE)).abs() >= i64::MAX as f64 / 2. {
            lon % 360.
        } else {
            lon
        };
        let (x, y) = grid::cell_xy(lat, lon, ZOOM);
        Ok(Self {
            x: x as u16,
            y: y as u16,
        })
    }

    /// Fixed north-west to south-east scan, wrapping only the X axis.
    pub fn neighbours(self) -> impl Iterator<Item = Self> {
        (-1..=1).flat_map(move |dy| {
            (-1..=1).filter_map(move |dx| {
                let y = i32::from(self.y) + dy;
                if (dx == 0 && dy == 0) || !(0..SIDE).contains(&y) {
                    return None;
                }
                let x = (i32::from(self.x) + dx).rem_euclid(SIDE);
                Some(Self {
                    x: x as u16,
                    y: y as u16,
                })
            })
        })
    }
}

/// Cells under an unpadded provisional grid. Pass the raw latitude and
/// longitude extrema already accumulated while sampling the terrain.
/// As in mapcells.cells_for_points, only an oversized bounding box needs
/// another projection pass (typically a block crossing the dateline).
pub fn footprint(
    block: Bounds,
    frame: &Frame,
    xs: &[f64],
    ys: &[f64],
    cancel: impl Fn() -> bool,
) -> Result<Vec<Cell>, &'static str> {
    if cancel() {
        return Err("cancelled");
    }
    if xs.is_empty() || ys.is_empty() {
        return Ok(Vec::new());
    }
    let Bounds {
        west,
        east,
        south,
        north,
    } = block;
    if ![west, east, south, north].into_iter().all(f64::is_finite) {
        return Err("non-finite road footprint");
    }
    let (south, north) = (south.min(north), south.max(north));
    if south > grid::MAX_LAT || north < -grid::MAX_LAT {
        return Ok(Vec::new());
    }

    // Use the fractional grid directly. The east and south edges are
    // exclusive, except that a point-sized box has at least one cell.
    let n = f64::from(SIDE);
    let (x0, y0) = grid::tile_xy(north, west, n);
    let (mut x1, y1) = grid::tile_xy(south, east, n);
    if x1 < x0 {
        x1 += n;
    }
    let first = x0.floor().rem_euclid(n) as i32;
    let columns = (x1.ceil() - x0.floor()).clamp(1., n) as i32;
    let top = y0.floor().clamp(0., n - 1.) as i32;
    let bottom = (y1.ceil() - 1.).clamp(f64::from(top), n - 1.) as i32;
    let count = (columns * (bottom - top + 1)) as usize;
    if count <= MAX_CELLS {
        let mut cells = Vec::with_capacity(count);
        for y in top..=bottom {
            for x in first..first + columns {
                cells.push(Cell {
                    x: (x % SIDE) as u16,
                    y: y as u16,
                });
            }
        }
        return Ok(cells);
    }

    // cells_near_points uses floor on both axes, without the near-edge
    // correction in Cell::at. Keep only distinct (row, column) pairs.
    let mut seen = BTreeSet::new();
    let mut last = None;
    for &y in ys {
        if cancel() {
            return Err("cancelled");
        }
        for &x in xs {
            let (lat, lon) = frame.coordinates(x, y);
            if !lat.is_finite() || !lon.is_finite() {
                return Err("non-finite road footprint");
            }
            if lat.abs() > grid::MAX_LAT {
                continue;
            }
            let (col, row) = grid::tile_xy(lat, lon, n);
            let key = (
                row.floor().clamp(0., n - 1.) as u16,
                (col.floor() as i32).rem_euclid(SIDE) as u16,
            );
            if last != Some(key) {
                seen.insert(key);
                if seen.len() > MAX_CELLS {
                    return Err("road footprint exceeds 4096 cells");
                }
                last = Some(key);
            }
        }
    }
    Ok(seen.into_iter().map(|(y, x)| Cell { x, y }).collect())
}

/// Look up each requested cell once, in order of its first counted road.
/// Pass a missing layer as None to retain the local solution. An error
/// invalidates the result so a partial neighbour read need not be cached.
/// A matching home ID overrides both fields, even when a count is absent.
pub fn reconcile<'id, I>(
    me: Cell,
    local: &[Segment<'_>],
    mut values: Vec<Correction>,
    mut lookup: impl FnMut(Cell) -> Result<Option<I>, &'static str>,
) -> Result<Vec<Correction>, &'static str>
where
    I: IntoIterator<Item = (&'id str, Correction)>,
{
    if values.len() != local.len() {
        return Err("lane result length differs from road layer");
    }
    let mut groups: Vec<(Cell, Vec<usize>)> = Vec::new();
    let mut index = HashMap::new();
    for (i, s) in local.iter().enumerate() {
        if s.direction == 0 {
            continue;
        }
        let Some([lon, lat, _, _]) = s.ends else {
            continue;
        };
        let home = Cell::at([lon, lat])?;
        if home == me {
            continue;
        }
        let group = *index.entry(home).or_insert_with(|| {
            groups.push((home, Vec::new()));
            groups.len() - 1
        });
        groups[group].1.push(i);
    }
    // Index only names sought in this cell, borrowing from local inputs.
    // Repeated remote IDs use their last row, as in the dev ID index.
    let mut wanted = HashMap::new();
    for (cell, rows) in groups {
        let Some(remote) = lookup(cell)? else {
            continue;
        };
        wanted.clear();
        for &i in &rows {
            wanted.insert(local[i].id, None);
        }
        for (id, result) in remote {
            if let Some(slot) = wanted.get_mut(id) {
                *slot = Some(result);
            }
        }
        for i in rows {
            if let Some(result) = wanted[local[i].id] {
                values[i] = result;
            }
        }
    }
    Ok(values)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn footprint_uses_fractional_edges_and_excludes_east_and_south() {
        let frame = Frame::new(0., 0., 0.);
        let cells = |block| {
            footprint(block, &frame, &[0.], &[0.], || false)
                .unwrap()
                .into_iter()
                .map(Cell::xy)
                .collect::<Vec<_>>()
        };
        let block = Bounds {
            west: -0.03,
            east: 0.,
            south: 0.,
            north: 0.03,
        };
        assert_eq!(
            cells(block),
            [[8190, 8190], [8191, 8190], [8190, 8191], [8191, 8191]]
        );
        // At this north edge the forward projection rounds just below
        // row 6008. The dev bbox rule differs from cell_of's correction.
        let edge = 43.197167282501276;
        assert_eq!(Cell::at([0., edge]).unwrap().xy(), [8192, 6008]);
        assert_eq!(
            cells(Bounds {
                west: 0.,
                east: 0.,
                north: edge,
                south: edge
            }),
            [[8192, 6007]]
        );
        assert!(cells(Bounds {
            north: 88.,
            south: 86.,
            ..block
        })
        .is_empty());
        assert_eq!(
            cells(Bounds {
                west: 179.99,
                east: -179.99,
                north: 0.,
                south: 0.
            }),
            [[16383, 8192], [0, 8192]]
        );
    }

    #[test]
    fn seam_uses_only_sampled_cells_in_row_major_order() {
        let frame = Frame::new(84.9, 179.9999, 0.);
        let block = Bounds {
            west: -179.96990040962086,
            east: 179.96970040962088,
            south: 84.89731317001369,
            north: 84.90268541881606,
        };
        let xs = [-300., 300., -300.];
        let ys = [-300., 300.];
        let cells = footprint(block, &frame, &xs, &ys, || false).unwrap();
        assert_eq!(
            cells.into_iter().map(Cell::xy).collect::<Vec<_>>(),
            [[1, 77], [16382, 77], [1, 79], [16382, 79]]
        );
        let polls = std::cell::Cell::new(0);
        assert_eq!(
            footprint(block, &frame, &xs, &ys, || {
                polls.set(polls.get() + 1);
                polls.get() == 3
            }),
            Err("cancelled")
        );
    }

    #[test]
    fn footprint_bounds_both_paths() {
        let frame = Frame::new(0., 0., 0.);
        let block = Bounds {
            west: 0.,
            east: 90.,
            north: 0.,
            south: 0.,
        };
        assert_eq!(
            footprint(block, &frame, &[0.], &[0.], || false)
                .unwrap()
                .len(),
            MAX_CELLS
        );
        // Sample once in the middle of each of 4097 consecutive columns.
        let step = std::f64::consts::TAU / f64::from(SIDE);
        let xs: Vec<_> = (-2048..=2048)
            .map(|i| 6378137. * libm::tan((f64::from(i) + 0.5) * step))
            .collect();
        let wide = Bounds {
            west: -45.,
            east: 45.02,
            ..block
        };
        assert!(footprint(wide, &frame, &xs, &[0.], || false).is_err());
        assert!(footprint(wide, &frame, &[], &[0.], || false)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn poles_dateline_and_exact_boundaries() {
        let equator = Cell::at([0., 0.]).unwrap();
        assert_eq!(equator.xy(), [8192, 8192]);
        assert_eq!(Cell::at([180., 0.]), Cell::at([-180., 0.]));
        assert_eq!(Cell::at([540., 0.]).unwrap().xy(), [0, 8192]);
        let north = Cell::at([-180., grid::MAX_LAT]).unwrap();
        let cells = north.neighbours().map(Cell::xy).collect::<Vec<_>>();
        assert_eq!(cells, [[16383, 0], [1, 0], [16383, 1], [0, 1], [1, 1]]);
        assert_eq!(equator.neighbours().count(), 8);
        assert!(Cell::new(16384, 0).is_none());
        assert!(Cell::at([0., 90.]).is_err());
        assert!(Cell::at([f64::NAN, 0.]).is_err());
    }
    #[test]
    fn solve_once_per_home_and_only_for_counted_roads() {
        let me = Cell::at([0., 0.]).unwrap();
        let a = Segment {
            id: "a",
            ends: Some([1., 0., 0., 0.]),
            direction: -1,
            count: None,
            link: false,
            default: None,
            check_ramp: false,
        };
        let b = Segment { id: "b", ..a };
        let initial = Correction {
            flow: Some(2),
            ramp: Some(1),
        };
        let update = Correction {
            flow: Some(4),
            ramp: None,
        };
        let rows = [a, b, Segment { direction: 0, ..a }, a];
        let mut calls = 0;
        let got = reconcile(me, &rows, vec![initial; 4], |key| {
            calls += 1;
            assert_eq!(key, Cell::at([1., 0.]).unwrap());
            Ok(Some([
                ("a", initial),
                ("a", update),
                ("b", Correction::default()),
            ]))
        })
        .unwrap();
        assert_eq!(calls, 1);
        assert_eq!(got, [update, Correction::default(), initial, update]);
        assert_eq!(
            reconcile::<[(&str, Correction); 0]>(me, &[a], vec![initial], |_| Ok(None)).unwrap(),
            [initial]
        );
        assert!(
            reconcile::<[(&str, Correction); 0]>(me, &[a], vec![initial], |_| Err("stale"))
                .is_err()
        );
    }
}
