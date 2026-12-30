//! Route reassurance stations. Keys are interned by the caller for this batch.
//! Station building compares routes without direction and checks the road axis.
//! Tile queries compare the full panel identity, including posted direction.
use crate::{dm::Dm, py_hypot};
use pyo3::prelude::*;
use std::collections::{BTreeMap, HashMap, HashSet};

type Point = (f64, f64); // lon, lat
type Bounds = (f64, f64, f64, f64);
type Marker = (i128, Point, Vec<usize>);
type Station = (Marker, bool, Point); // marker, explicitly mapped, travel axis
type Selection = Vec<(usize, Vec<usize>)>;

const METRES: f64 = 111320.;

#[pyfunction]
fn shield_distance(a: Point, b: Point) -> f64 {
    let scale = ((a.1 + b.1) / 2.).to_radians().dcos();
    METRES * py_hypot((a.0 - b.0) * scale, a.1 - b.1)
}

// Keep the last record of a repeated ID. Explicitly mapped signs have first
// choice, then smaller IDs. A partly covered sign only covers its surviving
// panels at subsequent stations.
fn select(rows: &[Station], separation: f64) -> Result<Selection, f64> {
    let mut order = BTreeMap::new();
    for (i, ((id, _, _), _, _)) in rows.iter().enumerate() {
        order.insert(*id, i);
    }
    let mut kept: Selection = Vec::new();
    let mut cells: HashMap<(i64, i64), Vec<usize>> = HashMap::new();
    let mut covered = HashSet::<usize>::new();
    let dy = (separation / METRES / 0.005).ceil() as i64;
    for mapped in [true, false] {
        for &i in order.values() {
            let ((_, p, routes), explicit, axis) = &rows[i];
            if *explicit != mapped {
                continue;
            }
            // Check after resolving duplicate IDs. Python floor/ceil raise
            // on nonfinite inputs, while float-to-integer casts saturate.
            let (cx, cy) = (p.0 / 0.02, p.1 / 0.005);
            for value in [cx, cy, separation] {
                if !value.is_finite() {
                    return Err(value);
                }
            }
            let x = cx.floor() as i64;
            let y = cy.floor() as i64;
            let dx =
                (separation / (METRES * p.1.to_radians().dcos().max(0.2)) / 0.02).ceil() as i64;
            covered.clear();
            let mut visit = |slot: usize| {
                let (j, present) = &kept[slot];
                let ((_, q, other), _, tangent) = &rows[*j];
                // dnp.dot's result (dmmatmul.rs, k <= 8): each product rounded, never fused.
                if axis.0 * tangent.0 + axis.1 * tangent.1 < 0.8 {
                    return;
                }
                if shield_distance(*q, *p) < separation {
                    covered.extend(present.iter().map(|&r| other[r]));
                }
            };
            // Stay sparse even for a caller-supplied, very large radius.
            if dx > 64 || dy > 64 {
                for (&(bx, by), slots) in &cells {
                    if bx.abs_diff(x) <= dx as u64 && by.abs_diff(y) <= dy as u64 {
                        slots.iter().copied().for_each(&mut visit);
                    }
                }
            } else if separation > 0. {
                for bx in x.saturating_sub(dx)..=x.saturating_add(dx) {
                    for by in y.saturating_sub(dy)..=y.saturating_add(dy) {
                        if let Some(slots) = cells.get(&(bx, by)) {
                            slots.iter().copied().for_each(&mut visit);
                        }
                    }
                }
            }
            let indices: Vec<_> = (0..routes.len())
                .filter(|&r| !covered.contains(&routes[r]))
                .collect();
            if !indices.is_empty() {
                cells.entry((x, y)).or_default().push(kept.len());
                kept.push((i, indices));
            }
        }
    }
    kept.sort_unstable_by_key(|&(i, _)| (rows[i].0).0);
    Ok(kept)
}

#[pyfunction]
fn shield_stations(py: Python<'_>, rows: Vec<Station>, separation: f64) -> PyResult<Selection> {
    py.detach(|| select(&rows, separation)).map_err(|v| {
        if v.is_nan() {
            pyo3::exceptions::PyValueError::new_err("cannot convert float NaN to integer")
        } else {
            pyo3::exceptions::PyOverflowError::new_err("cannot convert float infinity to integer")
        }
    })
}

// In a local query every competitor counts, even outside the bounds or
// itself suppressed. An existing inventory always wins regardless of ID.
fn visible(
    rows: &[Marker],
    bounds: Option<Bounds>,
    inventory: &[Marker],
    separation: f64,
) -> Vec<usize> {
    let mut index: HashMap<usize, Vec<&Marker>> = HashMap::new();
    for other in if bounds.is_some() { rows } else { inventory } {
        for &key in &other.2 {
            index.entry(key).or_default().push(other);
        }
    }
    let mut result = Vec::new();
    for (i, (id, p, routes)) in rows.iter().enumerate() {
        if let Some((x0, y0, x1, y1)) = bounds {
            if !(x0 <= p.0 && p.0 < x1 && y0 <= p.1 && p.1 < y1) {
                continue;
            }
        }
        let hidden = routes.iter().any(|key| {
            index.get(key).is_some_and(|others| {
                others.iter().any(|(oid, q, _)| {
                    (bounds.is_none() || oid < id)
                        && (p.1 - q.1).abs() * METRES < separation
                        && shield_distance(*p, *q) < separation
                })
            })
        });
        if !hidden {
            result.push(i);
        }
    }
    result
}

#[pyfunction]
#[pyo3(signature=(rows, bounds, inventory, separation))]
fn shield_visible(
    py: Python<'_>,
    rows: Vec<Marker>,
    bounds: Option<Bounds>,
    inventory: Vec<Marker>,
    separation: f64,
) -> Vec<usize> {
    py.detach(|| visible(&rows, bounds, &inventory, separation))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHIELD_SPACING_ABI", 1)?;
    m.add_function(wrap_pyfunction!(shield_distance, m)?)?;
    m.add_function(wrap_pyfunction!(shield_stations, m)?)?;
    m.add_function(wrap_pyfunction!(shield_visible, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mapped_first_partial_coverage_and_last_duplicate_win() {
        let row = |id, x, keys, mapped| ((id, (x, 0.), keys), mapped, (1., 0.));
        let rows = [
            row(1, 0., vec![9], false),
            row(9, 0., vec![1], true),
            row(1, 0.015, vec![1, 2, 2], false),
            row(2, 0.03, vec![1, 2], false),
        ];
        assert_eq!(
            select(&rows, 2400.).unwrap(),
            vec![(2, vec![1, 2]), (3, vec![0]), (1, vec![0])]
        );
    }

    #[test]
    fn halo_and_suppressed_competitors_still_count() {
        let rows = [
            (1, (-0.01, 0.), vec![1]),
            (2, (0.01, 0.), vec![1]),
            (3, (0.03, 0.), vec![1]),
            (4, (0.03, 0.), vec![2]),
            (5, (0.04, 0.), vec![]),
        ];
        assert_eq!(
            visible(&rows, Some((0., 0., 0.04, 1.)), &[], 2400.),
            vec![3]
        );
        assert_eq!(
            visible(&rows, None, &[(6, (0.03, 0.), vec![2])], 2400.),
            vec![0, 1, 2, 4]
        );
    }

    #[test]
    fn exact_boundary_is_not_suppressed() {
        let a = (1, (0., 0.), vec![1]);
        let b = (2, (0., 0.025), vec![1]);
        let threshold = shield_distance(a.1, b.1);
        assert_eq!(visible(&[a], None, &[b], threshold), vec![0]);
    }
}
