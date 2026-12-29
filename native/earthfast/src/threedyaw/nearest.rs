//! Exact nearest neighbours for finite two-dimensional footprints.
use crate::dm::Dm;
use crate::dmmatmul::{collected, no_memory};
use pyo3::PyResult;

/// Return the bearing (radians) and length of each retained edge in input
/// order. np.argmin picks the earliest vertex at the same rounded length.
pub(super) fn edges(p: &[[f64; 2]], cutoff: f64) -> PyResult<(Vec<f64>, Vec<f64>)> {
    let mut order = collected(0..p.len())?;
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    for point in p {
        for k in 0..2 {
            lo[k] = lo[k].min(point[k]);
            hi[k] = hi[k].max(point[k]);
        }
    }
    let axis = usize::from(hi[1] - lo[1] > hi[0] - lo[0]);
    order.sort_unstable_by(|&a, &b| p[a][axis].total_cmp(&p[b][axis]).then(a.cmp(&b)));
    let mut nearest = collected(std::iter::repeat_n((usize::MAX, f64::INFINITY), p.len()))?;
    for (rank, &i) in order.iter().enumerate() {
        let point = p[i];
        // Search both sides independently. The projected separation is a
        // lower bound, and equality can still change the winning index.
        let mut best = (usize::MAX, f64::INFINITY);
        let mut visit = |&j: &usize| {
            let other = p[j];
            if (point[axis] - other[axis]).abs() > best.1 {
                return true;
            }
            let distance = (point[0] - other[0]).dhypot(point[1] - other[1]);
            if distance < best.1 || (distance == best.1 && j < best.0) {
                best = (j, distance);
            }
            false
        };
        order[..rank].iter().rev().any(&mut visit);
        order[rank + 1..].iter().any(visit);
        nearest[i] = best;
    }
    let (mut theta, mut weights) = (Vec::new(), Vec::new());
    theta.try_reserve_exact(p.len()).map_err(no_memory)?;
    weights.try_reserve_exact(p.len()).map_err(no_memory)?;
    for (point, (j, distance)) in p.iter().zip(nearest) {
        if distance <= cutoff && j != usize::MAX {
            let other = p[j];
            theta.push((other[1] - point[1]).datan2(other[0] - point[0]));
            weights.push(distance);
        }
    }
    Ok((theta, weights))
}
