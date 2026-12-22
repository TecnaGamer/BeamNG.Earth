use super::*;
use numpy::ndarray::Array2;

/// A pedestrian area's indexed top and its exposed kerbs, relative to the
/// same origin as the adjoining walks. The skin samples the final road ground.
#[pyfunction]
pub fn town_area_mesh<'py>(
    py: Python<'py>,
    points: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>,
    materials: Vec<i64>,
    edges: Vec<[usize; 2]>,
    origin: [f64; 3],
) -> PyResult<MeshOut<'py>> {
    let (p, t) = (points.as_array(), tris.as_array());
    if p.ncols() != 3
        || t.ncols() != 3
        || t.nrows() != materials.len()
        || t.iter().any(|&i| i < 0 || i as usize >= p.nrows())
        || edges.iter().flatten().any(|&i| i >= p.nrows())
    {
        return Err(PyValueError::new_err("invalid town paving mesh"));
    }
    let mut m = Mesh::default();
    for q in p.rows() {
        m.p.push([
            q[0] - origin[0],
            q[1] - origin[1],
            q[2] + CURB_H - origin[2],
        ]);
        m.uv.push([q[0] / BRICK_REPEAT_M, q[1] / BRICK_REPEAT_M]);
    }
    m.t.extend(t.rows().into_iter().map(|r| [r[0], r[1], r[2]]));
    m.m = materials;
    for [a, b] in edges {
        let (qa, qb) = (m.p[a], m.p[b]);
        let bottom = |p: [f64; 3]| [p[0], p[1], p[2] - CURB_H - SINK];
        let u = (qb[0] - qa[0]).dhypot(qb[1] - qa[1]) / CURB_REPEAT_M;
        let k = m.add(
            vec![qa, bottom(qa), bottom(qb), qb],
            vec![
                [0., v_light_low()],
                [0., v_band_low()],
                [u, v_band_low()],
                [u, v_light_low()],
            ],
        );
        m.t.extend([[k, k + 1, k + 2], [k, k + 2, k + 3]]);
        m.m.extend([0, 0]);
    }
    Ok(mesh_out(py, m))
}

/// Weld on the serialized vertex precision. Collision has no texture seams.
/// The drawn mesh keeps independent texture coordinates at atlas boundaries.
#[pyfunction]
pub fn town_weld<'py>(
    py: Python<'py>,
    points: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>,
    uv: PyReadonlyArray2<'py, f64>,
    materials: PyReadonlyArray1<'py, i64>,
    collision: bool,
    origin: [f64; 3],
) -> PyResult<MeshOut<'py>> {
    use std::collections::BTreeMap;
    let (p, t, uv, mat) = (
        points.as_array(),
        tris.as_array(),
        uv.as_array(),
        materials.as_array(),
    );
    if p.ncols() != 3
        || t.ncols() != 3
        || mat.len() != t.nrows()
        || uv.ncols() != 2
        || p.nrows() != uv.nrows()
    {
        return Err(PyValueError::new_err("invalid town mesh"));
    }
    let mut m = Mesh::default();
    let mut known = BTreeMap::new();
    for (i, face) in t.rows().into_iter().enumerate() {
        let mut tri = [0; 3];
        for j in 0..3 {
            let k = face[j] as usize;
            if k >= p.nrows() {
                return Err(PyValueError::new_err("town vertex out of bounds"));
            }
            let v = [p[[k, 0]], p[[k, 1]], p[[k, 2]]];
            let u = if collision {
                [0.; 2]
            } else if matches!(mat[i], 3 | 19 | 20) {
                let repeat = match mat[i] {
                    19 => 3.6,
                    20 => 2.5,
                    _ => BRICK_REPEAT_M,
                };
                [(v[0] + origin[0]) / repeat, (v[1] + origin[1]) / repeat]
            } else {
                [uv[[k, 0]], uv[[k, 1]]]
            };
            let key = (
                v.map(|x| (x * 1e6).round() as i64),
                u.map(|x| (x as f32).to_bits()),
                mat[i],
            );
            tri[j] = *known.entry(key).or_insert_with(|| {
                m.p.push(v);
                m.uv.push(u);
                m.p.len() as i64 - 1
            });
        }
        if tri[0] != tri[1] && tri[1] != tri[2] && tri[0] != tri[2] {
            m.t.push(tri);
            m.m.push(mat[i]);
        }
    }
    Ok(mesh_out(py, m))
}

/// Exterior edges at the exact width breaks used by the slab, for collision
/// bounds and clipping adjoining pedestrian areas in the same district.
#[pyfunction]
pub fn town_outline<'py>(
    py: Python<'py>,
    curb: PyReadonlyArray2<'py, f64>,
    normals: PyReadonlyArray2<'py, f64>,
    profile: Vec<(f64, f64)>,
) -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>)> {
    let (c, n) = (curb.as_array(), normals.as_array());
    if c.ncols() != 3
        || c.nrows() < 2
        || n.nrows() != c.nrows()
        || n.ncols() != 2
        || profile.is_empty()
    {
        return Err(PyValueError::new_err("invalid town outline"));
    }
    let arc = arclen(&pts3(&c, 0..c.nrows()));
    let width_station: Vec<_> = profile.iter().map(|p| p.0 * arc.last().unwrap()).collect();
    let widths: Vec<_> = profile.iter().map(|p| p.1).collect();
    let mut stations = arc.clone();
    stations.extend_from_slice(&width_station);
    stations.sort_by(f64::total_cmp);
    stations.dedup();
    let mut front = Array2::zeros((stations.len(), 3));
    let mut back = front.clone();
    for k in 0..3 {
        let values = c.column(k).to_vec();
        for (j, &s) in stations.iter().enumerate() {
            front[[j, k]] = interp(s, &arc, &values);
        }
    }
    for k in 0..2 {
        let dirs = n.column(k).to_vec();
        for (j, &s) in stations.iter().enumerate() {
            back[[j, k]] =
                front[[j, k]] + interp(s, &width_station, &widths) * interp(s, &arc, &dirs);
        }
    }
    back.column_mut(2).assign(&front.column(2));
    Ok((front.into_pyarray(py), back.into_pyarray(py)))
}

const FIT_JOIN_M: f64 = 0.10; // m from a walk's back edge a paved area's point meets it at the walk's own top
const FIT_REACH_M: f64 = 2.0; // m the area then takes to ease back to its own height
const FIT_MOST_M: f64 = 0.10; // m apart at most: a walk on another level is none of its
const FIT_RAISE_M: f64 = 0.06; // m up at most away from the walk itself: the area's open edge is a kerb there, 15 cm as built

/// The heights of a paved area's points (n, 3), z its top, met with the back edges of the walks beside it: edges their
/// tops (m, 3), off where each edge starts (k + 1). A point within FIT_JOIN_M of one takes its top there, one farther
/// off a share of the difference that is gone at FIT_REACH_M, at most FIT_RAISE_M up. The nearest edge counts, on a tie the first.
pub fn fit_to_walks(points: &[[f64; 3]], edges: &[[f64; 3]], off: &[usize]) -> Vec<f64> {
    use std::collections::BTreeMap;
    let cell = |v: f64| (v / FIT_REACH_M).floor() as i64;
    let mut grid: BTreeMap<(i64, i64), Vec<usize>> = BTreeMap::new();
    for w in off.windows(2) {
        for i in w[0]..w[1].saturating_sub(1) {
            let (a, b) = (edges[i], edges[i + 1]);
            for x in cell(a[0].min(b[0]) - FIT_REACH_M)..=cell(a[0].max(b[0]) + FIT_REACH_M) {
                for y in cell(a[1].min(b[1]) - FIT_REACH_M)..=cell(a[1].max(b[1]) + FIT_REACH_M) {
                    grid.entry((x, y)).or_default().push(i);
                }
            }
        }
    }
    points
        .iter()
        .map(|p| {
            let mut best = (FIT_REACH_M, p[2]);
            for &i in grid.get(&(cell(p[0]), cell(p[1]))).map_or(&[][..], |v| v) {
                let (a, b) = (edges[i], edges[i + 1]);
                let d = [b[0] - a[0], b[1] - a[1]];
                let n = d[0] * d[0] + d[1] * d[1];
                let t = if n > 1e-12 {
                    (((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / n).clamp(0., 1.)
                } else {
                    0.
                };
                let far = (p[0] - a[0] - t * d[0]).dhypot(p[1] - a[1] - t * d[1]);
                let z = a[2] + t * (b[2] - a[2]);
                if far < best.0 && (z - p[2]).abs() <= FIT_MOST_M {
                    best = (far, z);
                }
            }
            let t = ((best.0 - FIT_JOIN_M) / (FIT_REACH_M - FIT_JOIN_M)).clamp(0., 1.);
            let dz = (best.1 - p[2]) * (1. - t * t * (3. - 2. * t));
            p[2] + if best.0 > FIT_JOIN_M { dz.min(FIT_RAISE_M) } else { dz }
        })
        .collect()
}

const SLIVER_M: f64 = 0.01; // m: a triangle no higher than this is not split
const ON_EDGE_M: f64 = 3e-4; // m from an edge a vertex lies on it

/// The triangles and border edges of a paved area split at the vertices that lie on their sides (xy), each piece with
/// its source's index: the patches were cut side by side, a corner of one on the side of the next, and put on the
/// ground the corner left that side by up to 5 cm. A split keeps the winding and the covered area.
pub fn conform(
    points: &[[f64; 2]],
    tris: &[[usize; 3]],
    edges: &[[usize; 2]],
) -> (Vec<([usize; 3], usize)>, Vec<[usize; 2]>) {
    use std::collections::BTreeMap;
    let cell = |v: f64| v.floor() as i64;
    let mut used = vec![false; points.len()];
    tris.iter().flatten().for_each(|&i| used[i] = true);
    let mut grid: BTreeMap<(i64, i64), Vec<usize>> = BTreeMap::new();
    for (i, p) in points.iter().enumerate().filter(|(i, _)| used[*i]) {
        grid.entry((cell(p[0]), cell(p[1]))).or_default().push(i);
    }
    // the first vertex (lowest index) strictly inside side a-b, away from both ends
    let on = |a: usize, b: usize, not: &[usize]| -> Option<usize> {
        let (p, q) = (points[a], points[b]);
        let d = [q[0] - p[0], q[1] - p[1]];
        let len = d[0].dhypot(d[1]);
        if len <= 0.004 {
            return None;
        }
        let mut found: Option<usize> = None;
        let steps = len.ceil() as i64;
        let mut seen = (i64::MIN, i64::MIN);
        for k in 0..=steps {
            let f = k as f64 / steps as f64;
            let c = (cell(p[0] + f * d[0]), cell(p[1] + f * d[1]));
            if c == seen {
                continue;
            }
            seen = c;
            for x in c.0 - 1..=c.0 + 1 {
                for y in c.1 - 1..=c.1 + 1 {
                    for &i in grid.get(&(x, y)).map_or(&[][..], |v| v) {
                        let r = [points[i][0] - p[0], points[i][1] - p[1]];
                        let t = (r[0] * d[0] + r[1] * d[1]) / len;
                        if t > 0.002
                            && t < len - 0.002
                            && ((r[0] * d[1] - r[1] * d[0]) / len).abs() <= ON_EDGE_M
                            && found.is_none_or(|j| i < j)
                            && !not.contains(&i)
                        {
                            found = Some(i);
                        }
                    }
                }
            }
        }
        found
    };
    let mut out = Vec::with_capacity(tris.len());
    for (source, &tri) in tris.iter().enumerate() {
        let mut open = vec![tri];
        // (never its own corners, nor a corner twice: near-flat pieces would go round)
        let mut not = tri.to_vec();
        while let Some(t) = open.pop() {
            // (a sliver has its corners on its own sides: kept as it is)
            let [a, b, c] = t.map(|i| points[i]);
            let twice = ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])).abs();
            let longest = [(a, b), (b, c), (c, a)]
                .iter()
                .map(|(p, q)| (p[0] - q[0]).dhypot(p[1] - q[1]))
                .fold(0., f64::max);
            if twice <= SLIVER_M * longest {
                out.push((t, source));
                continue;
            }
            match (0..3).find_map(|k| on(t[k], t[(k + 1) % 3], &not).map(|i| (k, i))) {
                Some((k, i)) => {
                    let (a, b, c) = (t[k], t[(k + 1) % 3], t[(k + 2) % 3]);
                    not.push(i);
                    open.push([i, b, c]);
                    open.push([a, i, c]);
                }
                None => out.push((t, source)),
            }
        }
    }
    let mut border = Vec::with_capacity(edges.len());
    for &edge in edges {
        let mut open = vec![edge];
        while let Some([a, b]) = open.pop() {
            match on(a, b, &[]) {
                Some(i) => open.extend([[i, b], [a, i]]),
                None => border.push([a, b]),
            }
        }
    }
    (out, border)
}

/// conform over town_paving's arrays: (tris, materials, edges).
#[pyfunction]
pub fn town_conform<'py>(
    py: Python<'py>,
    points: PyReadonlyArray2<'py, f64>,
    tris: PyReadonlyArray2<'py, i64>,
    materials: Vec<i64>,
    edges: Vec<[usize; 2]>,
) -> PyResult<(Bound<'py, PyArray2<i64>>, Vec<i64>, Vec<[usize; 2]>)> {
    let (p, t) = (points.as_array(), tris.as_array());
    if p.ncols() != 2
        || t.ncols() != 3
        || t.nrows() != materials.len()
        || t.iter().any(|&i| i < 0 || i as usize >= p.nrows())
        || edges.iter().flatten().any(|&i| i >= p.nrows())
        || p.iter().any(|v| !v.is_finite() || v.abs() > 1e9)
    {
        return Err(PyValueError::new_err("invalid town paving"));
    }
    let xy: Vec<_> = p.rows().into_iter().map(|q| [q[0], q[1]]).collect();
    let tri: Vec<_> = t
        .rows()
        .into_iter()
        .map(|r| [r[0] as usize, r[1] as usize, r[2] as usize])
        .collect();
    let (tri, edges) = conform(&xy, &tri, &edges);
    let mats = tri.iter().map(|&(_, k)| materials[k]).collect();
    let tri = Array2::from_shape_fn((tri.len(), 3), |(i, j)| tri[i].0[j] as i64);
    Ok((tri.into_pyarray(py), mats, edges))
}

/// fit_to_walks over arrays.
#[pyfunction]
pub fn town_fit<'py>(
    py: Python<'py>,
    points: PyReadonlyArray2<'py, f64>,
    edges: PyReadonlyArray2<'py, f64>,
    off: Vec<usize>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (p, e) = (points.as_array(), edges.as_array());
    if p.ncols() != 3
        || e.ncols() != 3
        || off.first() != Some(&0)
        || off.last() != Some(&e.nrows())
        || off.windows(2).any(|w| w[0] > w[1])
        || p.iter()
            .chain(e.iter())
            .any(|v| !v.is_finite() || v.abs() > 1e9)
    {
        return Err(PyValueError::new_err("invalid town paving heights"));
    }
    let rows = |a: &numpy::ndarray::ArrayView2<f64>| {
        a.rows()
            .into_iter()
            .map(|q| [q[0], q[1], q[2]])
            .collect::<Vec<_>>()
    };
    Ok(fit_to_walks(&rows(&p), &rows(&e), &off).into_pyarray(py))
}

#[cfg(test)]
mod fit_tests {
    use super::*;

    #[test]
    fn an_area_meets_the_walk_beside_it_and_keeps_its_height_away_from_it() {
        let edges = [[0., 0., 1.0], [10., 0., 1.1], [0., 50., 9.], [10., 50., 9.]];
        let points = [
            [5., 0., 1.],
            [5., 0.05, 1.],
            [5., 1., 1.],
            [5., 2.1, 1.],
            [5., 25., 1.],
        ];
        let z = fit_to_walks(&points, &edges, &[0, 2, 4]);
        assert!((z[0] - 1.05).abs() < 1e-12 && (z[1] - 1.05).abs() < 1e-12);
        assert!(z[2] > 1.01 && z[2] < 1.04);
        assert_eq!(&z[3..], &[1., 1.]); // (nor the line between the two walks' ends)
    }

    #[test]
    fn an_area_away_from_a_higher_walk_is_raised_by_a_part_only() {
        let edges = [[0., 0., 1.09], [10., 0., 1.09], [0., 50., 0.91], [10., 50., 0.91]];
        let points = [[5., 0., 1.], [5., 0.2, 1.], [5., 50., 1.], [5., 49.8, 1.]];
        let z = fit_to_walks(&points, &edges, &[0, 2, 4]);
        assert!((z[0] - 1.09).abs() < 1e-12 && (z[1] - 1.06).abs() < 1e-12);
        assert!((z[2] - 0.91).abs() < 1e-12 && z[3] < 0.92); // (down: all the way)
    }

    #[test]
    fn a_patch_corner_on_the_next_patch_s_side_splits_it() {
        let p = [[0., 0.], [4., 0.], [4., 4.], [1., 0.], [3., 0.], [2., -2.]];
        let tris = [[0, 1, 2], [4, 3, 5]];
        let (got, border) = conform(&p, &tris, &[[0, 1], [1, 2]]);
        let area = |t: &[usize; 3]| {
            let (a, b, c) = (p[t[0]], p[t[1]], p[t[2]]);
            ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2.
        };
        assert_eq!(got.iter().filter(|t| t.1 == 0).count(), 3);
        assert_eq!(got.iter().filter(|t| t.1 == 1).count(), 1);
        assert!(got.iter().filter(|t| t.1 == 0).all(|t| area(&t.0) > 0.));
        assert_eq!(
            got.iter()
                .filter(|t| t.1 == 0)
                .map(|t| area(&t.0))
                .sum::<f64>(),
            8.
        );
        assert_eq!(border, vec![[0, 3], [3, 4], [4, 1], [1, 2]]);
    }

    #[test]
    fn no_walk_no_change() {
        assert_eq!(fit_to_walks(&[[0., 0., 3.]], &[], &[0]), vec![3.]);
        assert_eq!(
            fit_to_walks(&[[0., 0., 3.]], &[[0., 0., 9.]], &[0, 1]),
            vec![3.]
        );
    }
}
