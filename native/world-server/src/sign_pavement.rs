//! Road neighbourhoods for signs. The host loads cells in query order and
//! retains the source arrays. This module only needs their keys and values.
use std::collections::{BTreeMap, HashMap};
pub type Point = [f64; 2];

pub fn padding(latitudes: impl Iterator<Item = f64>, margin: f64) -> (f64, f64) {
    let lat = margin / 110540.;
    let cos = latitudes
        .map(|deg| libm::cos(deg.to_radians()))
        .fold(1.0_f64, |a, b| if b.is_nan() || b < a { b } else { a });
    (lat, lat / cos.max(0.01))
}

/// A split feature can have several parts in its first cell. Keep all of
/// them, even if other features occur between them.
pub fn pavement_rows(cells: &[Vec<String>]) -> Vec<(usize, usize)> {
    let mut owner = HashMap::new();
    let mut rows = Vec::new();
    for (cell, ids) in cells.iter().enumerate() {
        for (row, id) in ids.iter().enumerate() {
            if *owner.entry(id).or_insert(cell) == cell {
                rows.push((cell, row));
            }
        }
    }
    rows
}

#[derive(Debug, PartialEq)]
pub struct Source {
    pub cell: usize,
    pub destinations: Vec<usize>,
    pub indices: Vec<usize>,
    pub remap: Vec<i32>,
}

/// Feature records are whole. Choose the first occurrence, sort by ID,
/// then group sources in first-destination order for attribute promotion.
pub fn features(cells: &[Vec<String>]) -> (Vec<(usize, usize)>, Vec<Source>) {
    let mut by_id = BTreeMap::new();
    for (cell, ids) in cells.iter().enumerate() {
        for (i, id) in ids.iter().enumerate() {
            by_id.entry(id).or_insert((cell, i));
        }
    }
    let mut order = Vec::with_capacity(by_id.len());
    let mut groups = Vec::new();
    let mut position = vec![None; cells.len()];
    for (dst, (cell, i)) in by_id.into_values().enumerate() {
        order.push((cell, i));
        let slot = *position[cell].get_or_insert_with(|| {
            groups.push(Source {
                cell,
                destinations: Vec::new(),
                indices: Vec::new(),
                remap: vec![-1; cells[cell].len()],
            });
            groups.len() - 1
        });
        let group = &mut groups[slot];
        group.destinations.push(dst);
        group.indices.push(i);
        group.remap[i] = dst as i32;
    }
    (order, groups)
}

/// The offsets form a hierarchy. Equal adjacent offsets represent an
/// empty feature, part or ring and must survive the merge.
#[derive(Debug, PartialEq)]
pub struct Geometry {
    pub kind: Vec<u8>,
    pub parts: Vec<usize>,
    pub rings: Vec<usize>,
    pub coordinates: Vec<usize>,
    pub points: Vec<Point>,
}

fn span(offsets: &[usize], i: usize) -> Option<std::ops::Range<usize>> {
    let start = *offsets.get(i)?;
    let end = *offsets.get(i + 1)?;
    (start <= end).then_some(start..end)
}

pub fn geometry(cells: &[Geometry], order: &[(usize, usize)]) -> Option<Geometry> {
    let mut out = Geometry {
        kind: Vec::with_capacity(order.len()),
        parts: vec![0],
        rings: vec![0],
        coordinates: vec![0],
        points: Vec::new(),
    };
    for &(cell, i) in order {
        let g = cells.get(cell)?;
        out.kind.push(*g.kind.get(i)?);
        for part in span(&g.parts, i)? {
            for ring in span(&g.rings, part)? {
                let points = g.points.get(span(&g.coordinates, ring)?)?;
                out.points.extend_from_slice(points);
                out.coordinates.push(out.points.len());
            }
            out.rings.push(out.coordinates.len() - 1);
        }
        out.parts.push(out.rings.len() - 1);
    }
    Some(out)
}

/// Skip invalid rows and features already taken from an earlier cell.
/// Return gather indices per source, followed by a stable permutation of
/// the gathered values. Empty columns still contribute their dtype.
pub fn rules(columns: &[(Vec<i32>, Vec<i64>)]) -> (Vec<i32>, Vec<Vec<usize>>, Vec<usize>) {
    let mut rows = Vec::new();
    let mut keep = Vec::with_capacity(columns.len());
    for (remap, features) in columns {
        let mut take = Vec::new();
        for (row, &id) in features.iter().enumerate() {
            if let Some(&dst) = usize::try_from(id).ok().and_then(|i| remap.get(i)) {
                if dst >= 0 {
                    take.push(row);
                    rows.push((dst, rows.len()));
                }
            }
        }
        keep.push(take);
    }
    rows.sort_unstable();
    let (dst, order) = rows.into_iter().unzip();
    (dst, keep, order)
}

/// offset_polyline's maths on xy points in place (k >= 2; d: one offset for all or one per point).
pub fn offset_xy(xy: &mut [[f64; 2]], dd: &[f64]) {
    let k = xy.len();
    if k < 2 {
        return;
    }
    // (the unit left normal of each segment: t / max(|t|, 1e-9) turned left)
    let nrm: Vec<(f64, f64)> = (0..k - 1)
        .map(|i| {
            let (tx, ty) = (xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1]);
            let mut l = libm::hypot(tx, ty);
            if l < 1e-9 {
                l = 1e-9;
            }
            let (tx, ty) = (tx / l, ty / l);
            (-ty, tx)
        })
        .collect();
    for i in 0..k {
        let (vx, vy) = if i == 0 {
            nrm[0]
        } else if i == k - 1 {
            nrm[k - 2]
        } else {
            let (a, b) = (nrm[i - 1], nrm[i]);
            let (mut mx, mut my) = (a.0 + b.0, a.1 + b.1);
            let mut ml = libm::hypot(mx, my);
            if ml < 1e-9 {
                ml = 1e-9;
            }
            mx /= ml;
            my /= ml;
            let c = (mx * b.0 + my * b.1).clamp(0.5, 1.0);
            (mx / c, my / c)
        };
        let di = if dd.len() == 1 { dd[0] } else { dd[i] };
        xy[i][0] += vx * di;
        xy[i][1] += vy * di;
    }
}

/// Use supplied cross vectors for already offset road strips. For ordinary
/// lines round the unit offset before subtracting the original coordinates.
pub fn polygon(
    points: &[Point],
    cross: Option<&[Point]>,
    widths: &[f64],
    single: bool,
) -> Option<Vec<Point>> {
    let n = points.len();
    let count = match (n, widths.len()) {
        (1, w) => w,
        (k, 1) => k,
        (k, w) if k == w => k,
        _ => return None,
    };
    if count == 0 {
        return Some(Vec::new());
    }
    let mut shifted;
    let axes = if let Some(given) = cross {
        if given.len() != n {
            return None;
        }
        given
    } else {
        shifted = points.to_vec();
        offset_xy(&mut shifted, &[1.]);
        for (axis, p) in shifted.iter_mut().zip(points) {
            axis[0] -= p[0];
            axis[1] -= p[1];
        }
        &shifted
    };
    let mut out = vec![[0.; 2]; 2 * count + 1];
    for i in 0..count {
        let j = if n == 1 { 0 } else { i };
        let width = widths[if widths.len() == 1 { 0 } else { i }];
        for dim in 0..2 {
            let x = points[j][dim];
            let c = axes[j][dim];
            let delta = if single {
                ((c as f32 * width as f32) / 2.) as f64
            } else {
                c * width / 2.
            };
            out[i][dim] = x + delta;
            out[2 * count - i - 1][dim] = x - delta;
        }
    }
    out[2 * count] = out[0];
    Some(out)
}

pub fn bounds(mut points: impl Iterator<Item = Point>) -> Option<(Point, Point)> {
    let mut lo = points.next()?;
    let mut hi = lo;
    for p in points {
        for i in 0..2 {
            // NumPy propagates NaNs and takes the later equal signed zero.
            if p[i] <= lo[i] || p[i].is_nan() {
                lo[i] = p[i];
            }
            if p[i] >= hi[i] || p[i].is_nan() {
                hi[i] = p[i];
            }
        }
    }
    Some((lo, hi))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn cells() -> Vec<Vec<String>> {
        vec![
            vec!["z".into(), "a".into(), "z".into()],
            vec!["a".into(), "b".into()],
        ]
    }
    #[test]
    fn reorder_parts_with_empty_ranges() {
        let cells = [Geometry {
            kind: vec![2, 1],
            parts: vec![0, 1, 3],
            rings: vec![0, 1, 1, 3],
            coordinates: vec![0, 1, 1, 2],
            points: vec![[3., 4.], [5., 6.]],
        }];
        let result = geometry(&cells, &[(0, 1), (0, 0)]).unwrap();
        assert_eq!(result.kind, [1, 2]);
        assert_eq!(result.parts, [0, 2, 3]);
        assert_eq!(result.rings, [0, 0, 2, 3]);
        assert_eq!(result.coordinates, [0, 0, 1, 2]);
        assert_eq!(result.points, [[5., 6.], [3., 4.]]);
        assert!(geometry(&cells, &[(0, 2)]).is_none());
    }
    #[test]
    fn parts_and_features_have_distinct_ownership() {
        assert_eq!(pavement_rows(&cells()), [(0, 0), (0, 1), (0, 2), (1, 1)]);
        let (order, s) = features(&cells());
        assert_eq!(order, [(0, 1), (1, 1), (0, 0)]);
        assert_eq!(s[0].remap, [2, 0, -1]);
        assert_eq!(s[1].destinations, [1]);
    }
    #[test]
    fn stable_rule_order() {
        let (ids, keep, order) = rules(&[
            (vec![2, -1, 0], vec![0, 1, 2, 0, -1, 5]),
            (vec![1], vec![0]),
        ]);
        assert_eq!(ids, [0, 1, 2, 2]);
        assert_eq!(keep, [vec![0, 2, 3], vec![0]]);
        assert_eq!(order, [1, 3, 0, 2]);
    }
    #[test]
    fn query_caps_at_poles() {
        assert_eq!(padding([0., 89.99].into_iter(), 110540.), (1., 100.));
    }
    #[test]
    fn varying_width_and_winding() {
        let p = [[0., 0.], [4., 0.]];
        assert_eq!(
            polygon(&p, None, &[2., 4.], false).unwrap(),
            [[0., 1.], [4., 2.], [4., -2.], [0., -1.], [0., 1.]]
        );
        assert!(polygon(&p, None, &[1., 2., 3.], false).is_none());
    }
    #[test]
    fn bent_and_repeated() {
        let mut p = [[0., 0.], [1., 0.], [1., 1.], [1., 1.]];
        offset_xy(&mut p, &[1.]);
        assert_eq!(p[1], [0., 1.]);
        assert_eq!(p[3], [1., 1.]);
    }
    #[test]
    fn bounds_keep_later_zero_and_nan() {
        let (lo, hi) = bounds([[0., 1.], [-0., f64::NAN]].into_iter()).unwrap();
        assert!(lo[0].is_sign_negative() && hi[1].is_nan());
        assert!(bounds(std::iter::empty()).is_none());
    }
}
