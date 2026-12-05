//! Grid lookups by footprint centre: the store and the open-heights record of a footprint (cell 1/5000 deg, reach 8 m,
//! nearest wins; of equally near, the first in cell order (south to north, then west to east), and in file order only
//! within one cell). What a store's format and chain make of its building is the pack's (pack.json `stores`).
use crate::dm::Dm;
use crate::citypack::tables::{OpenHeights, Store, Tables, CELL};

const REACH_M: f64 = 8.0; // m: a known point this near the footprint's centre is that footprint's
// m per degree of latitude for these lookups. Not corridor.rs' R·π/180 (111195 m): the Python engine uses each where
// it does, and one value for both scales these distances by 0.11%, so a record near the 8 m reach can be found or lost
// (the fixtures happen not to have one; the whole area is not checked).
const M_PER_DEG: f64 = 111320.0;

/// The archetype the pack gives a store of this format, if any.
pub fn archetype_of_format<'a>(t: &'a Tables, format: &str) -> Option<&'a str> {
    t.pack.stores.archetype.get(format).map(String::as_str)
}

fn nearest<'a, T>(grid: &'a std::collections::HashMap<(i64, i64), Vec<T>>, lat: f64, lon: f64, at: impl Fn(&T) -> (f64, f64)) -> Option<&'a T> {
    let (i, j) = ((lat / CELL).floor() as i64, (lon / CELL).floor() as i64);
    let kx = M_PER_DEG * lat.to_radians().dcos();
    // the cells within REACH_M: one each way in latitude; in longitude more where the cells are narrower than the
    // reach (beyond about 65 degrees north or south; one at mid latitudes)
    let nj = ((REACH_M / (CELL * kx)).ceil() as i64).clamp(1, 64);
    let (mut best, mut best_d) = (None, REACH_M);
    for di in -1..=1 {
        for dj in -nj..=nj {
            for r in grid.get(&(i + di, j + dj)).into_iter().flatten() {
                let (rlat, rlon) = at(r);
                let d = ((rlon - lon) * kx).dhypot((rlat - lat) * M_PER_DEG);
                if d < best_d {
                    best = Some(r);
                    best_d = d;
                }
            }
        }
    }
    best
}

/// The store whose footprint centre is nearest (lat, lon) within 8 m.
pub fn store_at(t: &Tables, lat: f64, lon: f64) -> Option<&Store> {
    nearest(&t.stores, lat, lon, |s| (s.lat, s.lon))
}

/// Open Buildings floors of the footprint at (lat, lon).
pub fn open_floors(t: &Tables, lat: f64, lon: f64) -> Option<i64> {
    let h: &OpenHeights = t.heights.as_ref()?;
    nearest(&h.grid, lat, lon, |&n| (h.lat[n], h.lon[n])).map(|&n| h.floors[n])
}
