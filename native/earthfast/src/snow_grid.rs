//! Live weather groups quarter-degree cells by one-degree forcing block.
//! Pack weather uses the same distances but reads four-degree shards.
pub(super) mod py;
use crate::{dm::Dm, py_hypot};
use std::collections::BTreeMap;

type Cell = (i64, i64);
type Point = (f64, f64);
type Ranked = (f64, Cell);
const STEP: f64 = 0.25;
const COLS: i64 = 1440;
const ROWS: i64 = 720;
const KM: f64 = 111.2;

#[derive(Debug)]
enum CoordinateError {
    Nan,
    Infinite,
    Range,
}

fn index(v: f64) -> Result<i64, CoordinateError> {
    if v.is_nan() {
        return Err(CoordinateError::Nan);
    }
    if v.is_infinite() {
        return Err(CoordinateError::Infinite);
    }
    if v < i64::MIN as f64 || v >= -(i64::MIN as f64) {
        return Err(CoordinateError::Range);
    }
    Ok(v.floor() as i64)
}

fn cell(lat: f64, lon: f64) -> Result<Cell, CoordinateError> {
    Ok((index((lon + 180.) / STEP)?, index((90. - lat) / STEP)?))
}

fn pack((i, j): Cell) -> Cell {
    (i.rem_euclid(COLS), j.clamp(0, ROWS - 1))
}

fn bounds((i, j): Cell) -> (f64, f64, f64, f64) {
    let (west, north) = (i as f64 * STEP - 180., 90. - j as f64 * STEP);
    (north - STEP, west, north, west + STEP)
}

fn wrap(x: f64) -> f64 {
    (x + 180.).rem_euclid(360.) - 180.
}

fn distance((lat, lon): Point, (y, x): Point) -> f64 {
    let k = (0.5 * (lat + y)).to_radians().dcos();
    py_hypot((y - lat) * KM, wrap(x - lon) * KM * k)
}

#[derive(Default)]
struct Rings {
    near: Vec<Ranked>,
    blocks: Vec<(Point, Vec<Ranked>)>,
}

fn rank(a: &Ranked, b: &Ranked) -> std::cmp::Ordering {
    a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1))
}

/// Negative stops retain Python's slice behavior when tuning pack limits.
fn prefix<T>(v: &mut Vec<T>, limit: i64, cmp: impl Fn(&T, &T) -> std::cmp::Ordering) {
    let n = if limit < 0 {
        v.len().saturating_sub(limit.unsigned_abs() as usize)
    } else {
        limit as usize
    };
    if n < v.len() {
        v.select_nth_unstable_by(n, &cmp);
        v.truncate(n);
    }
    v.sort_unstable_by(cmp);
}

fn rings(
    (lat, lon): Point,
    near: f64,
    far: f64,
    whole: bool,
    limit: Option<i64>,
) -> Result<Rings, CoordinateError> {
    let dy = far / KM;
    let dx = far / (KM * lat.abs().min(89.).to_radians().dcos().max(0.05));
    let (mut left, top) = cell(lat + dy, lon - dx)?;
    let (mut right, bottom) = cell(lat - dy, lon + dx)?;
    if whole && lat.to_radians().dcos() < 0.05 {
        left = 0;
        right = COLS - 1;
    }
    let mut out = Rings::default();
    let mut blocks = BTreeMap::new();
    for j in top.max(0)..=bottom.min(ROWS - 1) {
        // Quarter-degree centres are exact. Hoist the cosine out of the longitude loop.
        let y = 89.875 - j as f64 * STEP;
        let k = (0.5 * (lat + y)).to_radians().dcos();
        let vertical = (y - lat) * KM;
        for column in left..=right {
            let i = column.rem_euclid(COLS);
            let x = i as f64 * STEP - 179.875;
            let d = py_hypot(vertical, wrap(x - lon) * KM * k);
            if d <= near {
                out.near.push((d, (i, j)));
            } else if d <= far {
                let key = (i / 4, j / 4);
                let slot = *blocks.entry(key).or_insert_with(|| {
                    out.blocks
                        .push(((89.5 - key.1 as f64, key.0 as f64 - 179.5), Vec::new()));
                    out.blocks.len() - 1
                });
                out.blocks[slot].1.push((d, (i, j)));
            }
        }
    }
    if let Some(n) = limit {
        prefix(&mut out.near, n, rank)
    } else {
        out.near.sort_unstable_by(rank)
    }
    for (_, v) in &mut out.blocks {
        v.sort_unstable_by(rank)
    }
    // Equal nearest distances keep the first block visited, even across the dateline.
    out.blocks.sort_by(|a, b| a.1[0].0.total_cmp(&b.1[0].0));
    Ok(out)
}

fn shards<E>(
    (lat, lon): Point,
    keys: impl Iterator<Item = Result<Cell, E>>,
    near: f64,
    far: f64,
    limit: i64,
) -> Result<Vec<(Cell, bool)>, E> {
    let scale = KM * lat.to_radians().dcos();
    let mut found = Vec::new();
    for key in keys {
        let (x, y) = key?;
        let dy = (lat - (88. - 4. * y as f64)).abs();
        if (dy - 2.) * KM > far {
            continue;
        }
        let dx = wrap(lon - (-178. + 4. * x as f64)).abs();
        let edge = py_hypot((dy - 2.).max(0.) * KM, (dx - 2.).max(0.) * scale);
        if edge <= far {
            found.push((edge, py_hypot(dy * KM, dx * scale), (x, y)))
        }
    }
    prefix(&mut found, limit, |a, b| {
        a.0.total_cmp(&b.0)
            .then_with(|| a.1.total_cmp(&b.1))
            .then_with(|| a.2.cmp(&b.2))
    });
    Ok(found
        .into_iter()
        .map(|(d, _, key)| (key, d <= near))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrap_at_east_and_clamp_at_south() {
        let raw = cell(-90., 180.).unwrap();
        assert_eq!(raw, (1440, 720));
        assert_eq!(pack(raw), (0, 719));
        assert_eq!(bounds(pack(raw)), (-90., -180., -89.75, -179.75));
        assert_eq!(distance((0., 180.), (0., -180.)), 0.);
    }

    #[test]
    fn live_and_packed_polar_rows() {
        let at = (89.875, 30.125);
        let live = rings(at, 90., 90., false, None).unwrap();
        let all = rings(at, 90., 90., true, None).unwrap();
        let roads = rings(at, 90., 90., true, Some(256)).unwrap();
        assert!(live.near.len() < all.near.len());
        assert_eq!(roads.near, all.near[..256]);
        assert_eq!(roads.near[0], (0., (840, 0)));
    }

    #[test]
    fn equal_distances_use_distinct_tie_rules() {
        let result = rings((0., 180.), 0., 30., false, None).unwrap();
        let order: Vec<_> = result.blocks.iter().map(|b| b.0).collect();
        assert_eq!(
            order,
            [(0.5, 179.5), (0.5, -179.5), (-0.5, 179.5), (-0.5, -179.5)]
        );
        let keys = [(89, 22), (0, 22)];
        assert_eq!(
            shards((0., 180.), keys.into_iter().map(Ok::<_, ()>), 0., 90., 1).unwrap(),
            [((0, 22), true)]
        );
    }
}
