//! roads.TunnelProfiles: where a tunnel's end lies on another tunnel's line, between that one's own ends.
//!
//! The map joins a side exit, a ramp or a cavern's road to the middle of the road it branches from: no end of that road
//! is there, so the end looked like a portal and its floor climbed out of the hill to the ground over it (4.4 m over
//! the road it joins above Goeschenen, GitHub #1461 #1160). Comparisons, IEEE products, sums and sqrt only, no hash
//! order: the same on every machine.
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// Per part its two ends (start, end): the part whose line it lies on within tol, the segment and the share of it, or
/// None. xy flat [x0, y0, ...], starts n + 1 offsets, road per part its road's number: a road's own parts are no
/// branches of each other. Not where the end lies within `ends` of an end of that part: those are joined there already.
/// The nearest line, the first of equals; none between two parts that end on each other.
pub fn side_joins(xy: &[f64], starts: &[usize], road: &[i64], tol: f64, ends: f64) -> Vec<Option<(usize, usize, f64)>> {
    let n = starts.len().saturating_sub(1);
    let at = |i: usize| [xy[2 * i], xy[2 * i + 1]];
    let gap2 = |a: [f64; 2], b: [f64; 2]| (a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]);
    let boxes: Vec<[f64; 4]> = (0..n).map(|k| (starts[k]..starts[k + 1]).map(at)
        .fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
              |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])])).collect();
    let mut out: Vec<Option<(usize, usize, f64)>> = vec![None; 2 * n];
    for k in 0..n {
        if starts[k + 1] < starts[k] + 2 {
            continue;
        }
        for (e, i) in [starts[k], starts[k + 1] - 1].into_iter().enumerate() {
            let p = at(i);
            let mut best = tol * tol;
            for j in 0..n {
                let (a, b) = (starts[j], starts[j + 1]);
                let q = &boxes[j];
                if road[j] == road[k] || b < a + 2 || p[0] < q[0] - tol || p[1] < q[1] - tol || p[0] > q[2] + tol || p[1] > q[3] + tol
                    || gap2(p, at(a)) <= ends * ends || gap2(p, at(b - 1)) <= ends * ends {
                    continue;
                }
                for s in a..b - 1 {
                    let (u, v) = (at(s), at(s + 1));
                    let (dx, dy) = (v[0] - u[0], v[1] - u[1]);
                    let l2 = dx * dx + dy * dy;
                    let t = if l2 > 0.0 { (((p[0] - u[0]) * dx + (p[1] - u[1]) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
                    let d2 = gap2(p, [u[0] + t * dx, u[1] + t * dy]);
                    if d2 < best {
                        best = d2;
                        out[2 * k + e] = Some((j, s - a, t));
                    }
                }
            }
        }
    }
    // (two that each end on the other's line run past one another, merging: neither is the other's branch, and each
    // waited for the other's floor: Perth's Northbridge Tunnel ramps)
    let joins = |k: usize, j: usize| (0..2).any(|e| out[2 * k + e].is_some_and(|q| q.0 == j));
    let both: Vec<usize> = (0..2 * n).filter(|&i| out[i].is_some_and(|q| joins(q.0, i / 2))).collect();
    for i in both {
        out[i] = None;
    }
    out
}

/// Per part its two ends (start, end): the part's end 2 * j + f it belongs to across a gap in the map, or None. A loose
/// end (none other within `tol`) goes to the nearest end within `gap` that is a joint already (another end within tol
/// of it), of another road; the first of equals. xy, starts, road: as side_joins.
pub fn gap_joins(xy: &[f64], starts: &[usize], road: &[i64], tol: f64, gap: f64) -> Vec<Option<usize>> {
    let n = starts.len().saturating_sub(1);
    let ends: Vec<Option<[f64; 2]>> = (0..2 * n).map(|q| {
        let (a, b) = (starts[q / 2], starts[q / 2 + 1]);
        let i = if q % 2 == 0 { a } else { b.wrapping_sub(1) };
        (b >= a + 2).then(|| [xy[2 * i], xy[2 * i + 1]])
    }).collect();
    // (sorted by x: a chain can hold a thousand parts)
    let mut by_x: Vec<(f64, usize)> = ends.iter().enumerate().filter_map(|(q, p)| p.map(|p| (p[0], q))).collect();
    by_x.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
    let near = |q: usize, r: f64| -> Vec<(f64, usize)> {
        let Some(p) = ends[q] else { return Vec::new() };
        let from = by_x.partition_point(|v| v.0 < p[0] - r);
        by_x[from..].iter().take_while(|v| v.0 <= p[0] + r).filter(|v| v.1 != q).filter_map(|v| {
            let o = ends[v.1]?;
            let d2 = (o[0] - p[0]) * (o[0] - p[0]) + (o[1] - p[1]) * (o[1] - p[1]);
            (d2 <= r * r).then_some((d2, v.1))
        }).collect()
    };
    (0..2 * n).map(|q| {
        if !near(q, tol).is_empty() {
            return None;
        }
        near(q, gap).into_iter().filter(|o| road[o.1 / 2] != road[q / 2] && !near(o.1, tol).is_empty())
            .min_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1))).map(|o| o.1)
    }).collect()
}

/// Per node of a network (edges ea[e]-eb[e]): does it lie between two portals, so that the network's own floor is known
/// there without its branches? What is left once every end that is no portal is taken off, end after end, where two
/// portals or more hold it.
pub fn between(n: usize, ea: &[usize], eb: &[usize], portal: &[bool]) -> Vec<bool> {
    let (mut left, mut there) = (vec![true; ea.len()], vec![true; n]);
    loop {
        let mut deg = vec![0usize; n];
        for e in (0..ea.len()).filter(|&e| left[e]) {
            deg[ea[e]] += 1;
            deg[eb[e]] += 1;
        }
        let gone: Vec<usize> = (0..n).filter(|&k| there[k] && !portal[k] && deg[k] <= 1).collect();
        if gone.is_empty() {
            break;
        }
        for k in gone {
            there[k] = false;
        }
        for e in 0..ea.len() {
            left[e] = left[e] && there[ea[e]] && there[eb[e]];
        }
    }
    // (the least node number over what is left connected)
    let mut root: Vec<usize> = (0..n).collect();
    let mut moved = true;
    while moved {
        moved = false;
        for e in (0..ea.len()).filter(|&e| left[e]) {
            let m = root[ea[e]].min(root[eb[e]]);
            if root[ea[e]] != m || root[eb[e]] != m {
                root[ea[e]] = m;
                root[eb[e]] = m;
                moved = true;
            }
        }
    }
    let mut held = vec![0usize; n];
    for k in (0..n).filter(|&k| portal[k]) {
        held[root[k]] += 1;
    }
    (0..n).map(|k| there[k] && held[root[k]] >= 2).collect()
}

/// between, as arrays.
#[pyfunction]
pub fn tunnel_nodes_between<'py>(py: Python<'py>, ea: PyReadonlyArray1<'py, i64>, eb: PyReadonlyArray1<'py, i64>,
                                 portal: PyReadonlyArray1<'py, bool>) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let portal = portal.as_array().to_vec();
    let n = portal.len();
    let edge = |a: PyReadonlyArray1<'py, i64>| a.as_array().iter().map(|&v| usize::try_from(v).ok().filter(|&v| v < n)).collect();
    match (edge(ea), edge(eb)) {
        (Some::<Vec<usize>>(a), Some::<Vec<usize>>(b)) if a.len() == b.len() => Ok(between(n, &a, &b, &portal).into_pyarray(py)),
        _ => Err(pyo3::exceptions::PyValueError::new_err("tunnel_nodes_between: an edge past the nodes")),
    }
}

type Parts = (Vec<f64>, Vec<usize>, Vec<i64>);

/// The parts' points, offsets and roads, checked.
fn parts_of(xy: PyReadonlyArray1<f64>, starts: PyReadonlyArray1<i64>, road: PyReadonlyArray1<i64>) -> PyResult<Parts> {
    let (xy, st, road) = (xy.as_array().to_vec(), starts.as_array().to_vec(), road.as_array().to_vec());
    let bad = st.is_empty() || st[0] < 0 || st.windows(2).any(|w| w[1] < w[0]) || 2 * st[st.len() - 1] as usize > xy.len()
        || road.len() + 1 != st.len();
    if bad {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel joins: the parts' offsets do not fit"));
    }
    Ok((xy, st.into_iter().map(|v| v as usize).collect(), road))
}

/// Per tunnel end inside the hill the height it is brought to where a road survey measured one of the ends it meets:
/// ends that carry the same node (< 0: no joint) at the mean of their measured heights, an end on another tunnel's
/// middle at that one's (on, NaN: none), never over the lowest floor `own` solved for them (its cover stays). NaN: left
/// at its own floor (nothing measured there).
pub fn joint_heights(node: &[i64], measured: &[f64], own: &[f64], on: &[f64]) -> Vec<f64> {
    let mut at = std::collections::BTreeMap::<i64, (f64, f64, f64)>::new();
    for ((&k, &m), &h) in node.iter().zip(measured).zip(own).filter(|((&k, _), _)| k >= 0) {
        let e = at.entry(k).or_insert((0.0, 0.0, f64::INFINITY));
        if m.is_finite() {
            *e = (e.0 + m, e.1 + 1.0, e.2);
        }
        if h.is_finite() {
            e.2 = e.2.min(h);
        }
    }
    (0..node.len()).map(|i| {
        if on[i].is_finite() {
            return if own[i].is_finite() { on[i].min(own[i]) } else { on[i] };
        }
        match at.get(&node[i]) {
            Some(&(sum, n, low)) if n > 0.0 => (sum / n).min(low),
            _ => f64::NAN,
        }
    }).collect()
}

/// joint_heights: 2 n ends in, 2 n heights out.
#[pyfunction]
pub fn tunnel_joint_heights<'py>(py: Python<'py>, node: PyReadonlyArray1<'py, i64>, measured: PyReadonlyArray1<'py, f64>,
                                 own: PyReadonlyArray1<'py, f64>, on: PyReadonlyArray1<'py, f64>)
                                 -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (k, m, h, o) = (node.as_array().to_vec(), measured.as_array().to_vec(), own.as_array().to_vec(), on.as_array().to_vec());
    if m.len() != k.len() || h.len() != k.len() || o.len() != k.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("tunnel_joint_heights: the ends' arrays do not fit"));
    }
    Ok(joint_heights(&k, &m, &h, &o).into_pyarray(py))
}

/// gap_joins as (2 n,): the end 2 * part + (0 its start, 1 its end) each end belongs to, -1 none.
#[pyfunction]
pub fn tunnel_gap_joins<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                             road: PyReadonlyArray1<'py, i64>, tol: f64, gap: f64) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let (xy, st, road) = parts_of(xy, starts, road)?;
    let got: Vec<i64> = gap_joins(&xy, &st, &road, tol, gap).into_iter().map(|q| q.map_or(-1, |v| v as i64)).collect();
    Ok(got.into_pyarray(py))
}

/// side_joins as (2 n, 3): (the part, the segment of its line, the share of it), -1 where the end lies on none.
#[pyfunction]
pub fn tunnel_side_joins<'py>(py: Python<'py>, xy: PyReadonlyArray1<'py, f64>, starts: PyReadonlyArray1<'py, i64>,
                              road: PyReadonlyArray1<'py, i64>, tol: f64, ends: f64) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (xy, st, road) = parts_of(xy, starts, road)?;
    let got = side_joins(&xy, &st, &road, tol, ends);
    let flat = got.iter().flat_map(|q| q.map_or([-1.0, -1.0, -1.0], |(j, s, t)| [j as f64, s as f64, t])).collect();
    Ok(numpy::ndarray::Array2::from_shape_vec((got.len(), 3), flat)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?.into_pyarray(py))
}

/// Is a pair of tunnel parts "side by side" only a fork at a junction inside a hill (a roundabout's ring and the arm that
/// leaves it)? Their lines come within `touch` of each other (gap: how far apart they lie at each step), they run together
/// for no more than twice the width of a tube round both, and each of their ends (own) lies within `reach` of another
/// part's (others): neither has a portal here that one shared face would be built round.
pub fn is_fork(gap: &[f64], shared: f64, width: f64, own: &[[f64; 2]], others: &[[f64; 2]], touch: f64, reach: f64) -> bool {
    shared <= 2.0 * width && gap.iter().any(|&d| d <= touch)
        && own.iter().all(|p| others.iter().any(|q| {
            let (dx, dy) = (p[0] - q[0], p[1] - q[1]);
            dx * dx + dy * dy <= reach * reach
        }))
}

/// is_fork for own (k, 2) and others (n, 2).
#[pyfunction]
pub fn tunnel_is_fork(gap: PyReadonlyArray1<f64>, shared: f64, width: f64, own: PyReadonlyArray2<f64>,
                      others: PyReadonlyArray2<f64>, touch: f64, reach: f64) -> PyResult<bool> {
    let pts = |a: &PyReadonlyArray2<f64>| -> PyResult<Vec<[f64; 2]>> {
        let a = a.as_array();
        if a.ncols() != 2 {
            return Err(pyo3::exceptions::PyValueError::new_err("tunnel_is_fork: points of two coordinates"));
        }
        Ok(a.rows().into_iter().map(|r| [r[0], r[1]]).collect())
    };
    Ok(is_fork(&gap.as_array().to_vec(), shared, width, &pts(&own)?, &pts(&others)?, touch, reach))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_fork_inside_a_hill_is_no_pair_of_bores() {
        let own = [[0.0, 0.0], [20.0, 0.0], [0.0, 2.0], [20.0, 11.0]];
        let others = [[-1.0, 0.0], [20.0, 0.5], [21.0, 11.0]];
        assert!(is_fork(&[2.0, 6.0, 11.0], 20.0, 13.0, &own, &others, 3.0, 2.5));
        // (apart all along; long; a portal at one end: one tube round both)
        assert!(!is_fork(&[5.0, 6.0, 11.0], 20.0, 13.0, &own, &others, 3.0, 2.5));
        assert!(!is_fork(&[2.0, 6.0, 11.0], 60.0, 13.0, &own, &others, 3.0, 2.5));
        assert!(!is_fork(&[2.0, 6.0, 11.0], 20.0, 13.0, &own, &others[..2], 3.0, 2.5));
    }

    #[test]
    fn ends_that_meet_come_to_one_measured_height() {
        let no = f64::NAN;
        // (a ring's joint, two ends measured and an arm's none; an arm on the ring's middle; a portal; a joint nobody measured)
        let got = joint_heights(&[4, 4, 4, -1, -1, 7, 7], &[6.0, 6.2, no, 6.5, 5.0, no, no],
                                &[7.7, 7.7, 7.7, 7.7, 9.0, 3.0, 3.0], &[no, no, no, 6.3, no, no, no]);
        assert!(got[..3].iter().all(|&v| (v - 6.1).abs() < 1e-12));
        assert_eq!(got[3], 6.3);
        assert!(got[4..].iter().all(|v| v.is_nan()));
        assert_eq!(joint_heights(&[1, 1], &[8.0, no], &[7.0, 7.5], &[no, no]), vec![7.0, 7.0]);    // (the cover stays)
    }

    #[test]
    fn a_branch_from_the_middle_is_a_join_and_a_shared_end_is_not() {
        let xy = [0.0, 0.0, 50.0, 0.0, 100.0, 0.0,   70.0, 0.1, 70.0, 40.0,   100.0, 0.5, 130.0, 20.0,   20.0, 3.0, 20.0, 40.0];
        let got = side_joins(&xy, &[0, 3, 5, 7, 9], &[0, 1, 2, 3], 0.5, 2.0);
        let (j, s, t) = got[2].unwrap();
        assert_eq!((j, s), (0, 1));
        assert!((t - 0.4).abs() < 1e-12);
        assert_eq!(got.iter().flatten().count(), 1);
    }

    #[test]
    fn two_that_end_on_each_other_are_no_branches() {
        let xy = [0.0, 0.0, 100.0, 0.0,   96.0, 0.2, 200.0, 0.0];
        assert!(side_joins(&xy, &[0, 2, 4], &[0, 1], 0.5, 2.0).iter().all(|q| q.is_none()));
    }

    #[test]
    fn a_loose_end_short_of_a_joint_belongs_to_it() {
        // a ring of two halves (roads 0, 1) and an arm 2 m short of one of their joints; another arm 4 m short
        let ring = [0.0, 0.0, 10.0, 10.0, 20.0, 0.0,   20.0, 0.0, 10.0, -10.0, 0.0, 0.0];
        let xy = [&ring[..], &[22.0, 0.0, 60.0, 0.0, -4.0, 0.0, -60.0, 0.0]].concat();
        let got = gap_joins(&xy, &[0, 3, 6, 8, 10], &[0, 1, 2, 3], 1.5, 2.5);
        assert_eq!(got, [None, None, None, None, Some(1), None, None, None]);
    }

    #[test]
    fn two_loose_ends_side_by_side_are_two_tunnels() {
        // twin bores 2 m apart, and a road's own joint
        let xy = [0.0, 0.0, 50.0, 0.0,   0.0, 2.0, 50.0, 2.0];
        assert!(gap_joins(&xy, &[0, 2, 4], &[0, 1], 1.5, 2.5).iter().all(|q| q.is_none()));
        let xy = [0.0, 0.0, 50.0, 0.0,   50.0, 0.0, 90.0, 0.0,   50.0, 2.0, 50.0, 40.0];
        assert!(gap_joins(&xy, &[0, 2, 4, 6], &[5, 5, 5], 1.5, 2.5).iter().all(|q| q.is_none()));
    }

    #[test]
    fn only_what_two_portals_hold_is_known_without_the_branches() {
        // 0 - 1 - 2 a tunnel, 1 - 3 - 4 a branch to a free end; 5 - 6 one portal and a free end; 7 = 8 a ring
        let got = between(9, &[0, 1, 1, 3, 5, 7, 7], &[1, 2, 3, 4, 6, 8, 8],
                          &[true, false, true, false, false, true, false, false, false]);
        assert_eq!(got, [true, true, true, false, false, false, false, false, false]);
    }

    #[test]
    fn a_roads_own_parts_are_not_its_branches() {
        let xy = [0.0, 0.0, 100.0, 0.0, 50.0, 0.0, 50.0, 40.0];
        assert!(side_joins(&xy, &[0, 2, 4], &[7, 7], 0.5, 2.0).iter().all(|q| q.is_none()));
    }
}
