//! Distant cliff selection on the terrain's existing triangles. No geometry is
//! added: Python supplies cached land cover at the returned candidate centres.
mod selection;
#[cfg(test)]
use selection::eligible;
use numpy::{
    ndarray::{Array2, Array3, ArrayView1, ArrayView2},
    IntoPyArray, PyArray1, PyArray2, PyArray3, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3,
};
use pyo3::{exceptions::PyValueError, prelude::*};

use std::borrow::Cow;

// Borrow the normal C layout. Strided callers still supply rows in logical order.
fn triples<'a, T: Copy>(a: ArrayView2<'a, T>) -> Cow<'a, [[T; 3]]> {
    if let Some(s) = a.to_slice() {
        return Cow::Borrowed(s.as_chunks::<3>().0);
    }
    Cow::Owned(
        a.rows()
            .into_iter()
            .map(|row| [row[0], row[1], row[2]])
            .collect(),
    )
}
fn values<'a, T: Copy>(a: ArrayView1<'a, T>) -> Cow<'a, [T]> {
    match a.to_slice() {
        Some(s) => Cow::Borrowed(s),
        None => Cow::Owned(a.to_vec()),
    }
}

fn boundary_vertices(
    positions: ArrayView2<f64>,
    triangles: ArrayView2<i64>,
    labels: ArrayView1<i8>,
) -> Vec<i64> {
    selection::boundaries(&triples(positions), &triples(triangles), &values(labels))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn cliff_far_labels<'py>(
    py: Python<'py>,
    count: usize,
    ids: PyReadonlyArray1<'py, i64>,
    rim: PyReadonlyArray1<'py, bool>,
    cover: PyReadonlyArray1<'py, u8>,
    families: PyReadonlyArray1<'py, i16>,
    rules: Vec<(i16, i8, bool)>,
    exposed: Vec<u8>,
    forest: u8,
) -> PyResult<Bound<'py, PyArray1<i8>>> {
    let rules: Vec<_> = rules
        .into_iter()
        .map(|(family, slot, unknown_cover)| selection::Rule {
            family,
            slot,
            unknown_cover,
        })
        .collect();
    let (ids, rim, cover, families) = (
        ids.as_array(),
        rim.as_array(),
        cover.as_array(),
        families.as_array(),
    );
    let out = py
        .detach(|| {
            selection::labels(
                count,
                &values(ids),
                &values(rim),
                &values(cover),
                &values(families),
                &rules,
                &exposed,
                forest,
            )
        })
        .ok_or_else(|| {
            PyValueError::new_err(
                "valid face IDs and one rim flag, cover and family per candidate required",
            )
        })?;
    Ok(out.into_pyarray(py))
}

#[pyfunction]
pub fn cliff_far_boundaries<'py>(
    py: Python<'py>,
    positions: PyReadonlyArray2<'py, f64>,
    triangles: PyReadonlyArray2<'py, i64>,
    labels: PyReadonlyArray1<'py, i8>,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let (positions, triangles, labels) = (positions.as_array(), triangles.as_array(), labels.as_array());
    if positions.ncols() != 3
        || triangles.ncols() != 3
        || labels.len() != triangles.nrows()
        || triangles.iter().any(|&v| v < 0 || v as usize >= positions.nrows())
    {
        return Err(PyValueError::new_err(
            "(N,3) positions and valid (M,3) triangles with M labels required",
        ));
    }
    Ok(py
        .detach(|| boundary_vertices(positions, triangles, labels))
        .into_pyarray(py))
}

/// Compact each material/projection chart in deterministic source-index order.
/// Absolute UV1 is derived before rebasing either chart, preserving tile phase.
#[pyfunction]
pub fn cliff_far_layout<'py>(
    py: Python<'py>,
    triangles: PyReadonlyArray2<'py, i64>,
    labels: PyReadonlyArray1<'py, i8>,
    axes: PyReadonlyArray1<'py, bool>,
    chart: PyReadonlyArray2<'py, f64>,
    terrain_uv: PyReadonlyArray2<'py, f64>,
    terrain_uv2: PyReadonlyArray2<'py, f64>,
    terrain_tangent: PyReadonlyArray2<'py, f64>,
    scales: PyReadonlyArray2<'py, f64>,
) -> PyResult<
    Vec<(
        i32,
        Bound<'py, PyArray1<i64>>,
        Bound<'py, PyArray2<i64>>,
        Bound<'py, PyArray2<f64>>,
        Bound<'py, PyArray2<f64>>,
        Bound<'py, PyArray2<f64>>,
    )>,
> {
    let (triangles, labels, axes, chart) = (
        triangles.as_array(),
        labels.as_array(),
        axes.as_array(),
        chart.as_array(),
    );
    let (uv, uv2, tangent, scales) = (
        terrain_uv.as_array(),
        terrain_uv2.as_array(),
        terrain_tangent.as_array(),
        scales.as_array(),
    );
    let n = chart.nrows();
    if triangles.ncols() != 3
        || labels.len() != triangles.nrows()
        || axes.len() != labels.len()
        || chart.ncols() != 3
        || uv.dim() != (n, 2)
        || uv2.dim() != (n, 2)
        || tangent.dim() != (n, 2)
        || scales.dim() != (3, 4)
        || scales.iter().any(|v| !v.is_finite() || *v <= 0.0)
        || labels.iter().any(|v| !(-1..=2).contains(v))
        || triangles.iter().any(|&v| v < 0 || v as usize >= n)
    {
        return Err(PyValueError::new_err(
            "matching triangle labels/axes, vertex charts and positive (3,4) scales required",
        ));
    }
    let groups = py.detach(|| {
        let mut groups = Vec::new();
        let mut offset = 0_i64;
        for group in 0..7 {
            let material = if group == 0 { 0 } else { (group + 1) / 2 };
            let axis = group > 0 && group % 2 == 0;
            let selected: Vec<usize> = (0..labels.len())
                .filter(|&i| {
                    if group == 0 {
                        labels[i] < 0
                    } else {
                        labels[i] as i32 == material - 1 && axes[i] == axis
                    }
                })
                .collect();
            if selected.is_empty() {
                continue;
            }
            let mut used: Vec<i64> = selected
                .iter()
                .flat_map(|&i| [triangles[[i, 0]], triangles[[i, 1]], triangles[[i, 2]]])
                .collect();
            used.sort_unstable();
            used.dedup();
            let mut remap = vec![0_i64; n];
            for (i, &source) in used.iter().enumerate() {
                remap[source as usize] = offset + i as i64;
            }
            let tris = Array2::from_shape_fn((selected.len(), 3), |(i, c)| {
                remap[triangles[[selected[i], c]] as usize]
            });
            let mut out_uv = Array2::zeros((used.len(), 2));
            let mut out_uv2 = Array2::zeros((used.len(), 2));
            let mut out_tangent = Array2::zeros((used.len(), 2));
            let mut origin = [0.0; 2];
            let mut origin2 = [0.0; 2];
            for (i, &source) in used.iter().enumerate() {
                let source = source as usize;
                for c in 0..2 {
                    if group == 0 {
                        out_uv[[i, c]] = uv[[source, c]];
                        out_uv2[[i, c]] = uv2[[source, c]];
                        out_tangent[[i, c]] = tangent[[source, c]];
                    } else {
                        let family = material as usize - 1;
                        let coordinate = if c == 0 { axis as usize } else { 2 };
                        let value = chart[[source, coordinate]] / scales[[family, c]];
                        let value2 = value / scales[[family, c + 2]];
                        if i == 0 {
                            origin[c] = value.floor();
                            origin2[c] = value2.floor();
                        }
                        out_uv[[i, c]] = value - origin[c];
                        out_uv2[[i, c]] = value2 - origin2[c];
                        out_tangent[[i, c]] = out_uv2[[i, c]];
                    }
                }
            }
            offset += used.len() as i64;
            groups.push((material, used, tris, out_uv, out_uv2, out_tangent));
        }
        groups
    });
    Ok(groups
        .into_iter()
        .map(|(material, used, tris, uv, uv2, tangent)| {
            (
                material,
                used.into_pyarray(py),
                tris.into_pyarray(py),
                uv.into_pyarray(py),
                uv2.into_pyarray(py),
                tangent.into_pyarray(py),
            )
        })
        .collect())
}

/// Filter satellite macro color with the upstream photo filter, then convert to
/// linear light. Keep decoding in Python; no full-sized float temporaries there.
#[pyfunction]
pub fn cliff_far_photo_field<'py>(
    py: Python<'py>,
    pixels: PyReadonlyArray3<'py, u8>,
    radius: f64,
) -> PyResult<Bound<'py, PyArray3<f32>>> {
    let pixels = pixels.as_array();
    let (h, w, channels) = pixels.dim();
    if h == 0 || w == 0 || channels != 3 || !radius.is_finite() || radius < 0.0 || radius > i32::MAX as f64 / 4.0 {
        return Err(PyValueError::new_err(
            "nonempty RGB image and finite nonnegative blur radius required",
        ));
    }
    let result = py.detach(|| {
        let input: Vec<u8> = pixels.iter().copied().collect();
        let filtered = crate::photofill::gaussian_blur(&input, h, w, 3, radius as f32);
        let linear: [f32; 256] = std::array::from_fn(|i| crate::cliffappearance::linear(i as f64 / 255.0) as f32);
        Array3::from_shape_vec((h, w, 3), filtered.into_iter().map(|v| linear[v as usize]).collect()).unwrap()
    });
    Ok(result.into_pyarray(py))
}

/// Reduce one image strip to a row of shader gains, in linear light. Python
/// decodes strips so a 4K source never needs a full-resolution float copy.
#[pyfunction]
pub fn cliff_far_detail_row<'py>(
    py: Python<'py>,
    pixels: PyReadonlyArray3<'py, u8>,
    columns: usize,
    strength: f64,
    factor: [f64; 3],
) -> PyResult<Bound<'py, PyArray2<f32>>> {
    let pixels = pixels.as_array();
    let (h, w, channels) = pixels.dim();
    if columns == 0
        || h == 0
        || w == 0
        || w % columns != 0
        || channels != 3
        || !strength.is_finite()
        || factor.iter().any(|v| !v.is_finite())
    {
        return Err(PyValueError::new_err(
            "RGB strip width must divide into nonzero columns, with finite shader parameters",
        ));
    }
    let result = py.detach(|| {
        let gain: [f64; 256] = std::array::from_fn(|i| {
            (1.0 + (2.0 * crate::cliffappearance::linear(i as f64 / 255.0) - 1.0) * strength).clamp(0.0, 1.0)
        });
        let mut sums = Array2::<f64>::zeros((columns, 3));
        let block = w / columns;
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    sums[[x / block, c]] += gain[pixels[[y, x, c]] as usize];
                }
            }
        }
        Array2::from_shape_fn((columns, 3), |(x, c)| {
            (sums[[x, c]] / (h * block) as f64 * factor[c]) as f32
        })
    });
    Ok(result.into_pyarray(py))
}

/// Sample linear RGB fields at texel centres. Satellite fields clamp at their
/// gutter and use north-first rows; authored detail fields wrap in wall UV space.
#[pyfunction]
pub fn cliff_far_sample_colors<'py>(
    py: Python<'py>,
    colors: PyReadonlyArray3<'py, f32>,
    uv: PyReadonlyArray2<'py, f64>,
    periodic: bool,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (colors, uv) = (colors.as_array(), uv.as_array());
    let (h, w, channels) = colors.dim();
    if h == 0 || w == 0 || channels != 3 || uv.ncols() != 2 || uv.iter().any(|x| !x.is_finite()) {
        return Err(PyValueError::new_err(
            "nonempty RGB field and finite (N, 2) UV coordinates required",
        ));
    }
    let result = py.detach(|| {
        let mut result = Array2::zeros((uv.nrows(), 3));
        for (i, point) in uv.outer_iter().enumerate() {
            let axis = |value: f64, count: usize| {
                let x = if periodic {
                    value.rem_euclid(1.0)
                } else {
                    value.clamp(0.0, 1.0)
                };
                let x = x * count as f64 - 0.5;
                let x = if periodic { x } else { x.clamp(0.0, (count - 1) as f64) };
                let base = x.floor() as isize;
                let index = |n: isize| {
                    if periodic {
                        n.rem_euclid(count as isize) as usize
                    } else {
                        n.clamp(0, count as isize - 1) as usize
                    }
                };
                (index(base), index(base + 1), x - base as f64)
            };
            let (x0, x1, fx) = axis(point[0], w);
            let (y0, y1, fy) = axis(if periodic { point[1] } else { 1.0 - point[1] }, h);
            for c in 0..3 {
                let top = (1.0 - fx) * colors[[y0, x0, c]] as f64 + fx * colors[[y0, x1, c]] as f64;
                let bottom = (1.0 - fx) * colors[[y1, x0, c]] as f64 + fx * colors[[y1, x1, c]] as f64;
                result[[i, c]] = (1.0 - fy) * top + fy * bottom;
            }
        }
        result
    });
    Ok(result.into_pyarray(py))
}

#[pyfunction]
pub fn cliff_far_candidates<'py>(
    py: Python<'py>,
    positions: PyReadonlyArray2<'py, f64>,
    triangles: PyReadonlyArray2<'py, i64>,
    grid_spacing: f64,
) -> PyResult<(
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray1<bool>>,
)> {
    let (p, t) = (positions.as_array(), triangles.as_array());
    if p.ncols() != 3
        || t.ncols() != 3
        || !grid_spacing.is_finite()
        || grid_spacing <= 0.0
        || t.iter().any(|&i| i < 0 || i as usize >= p.nrows())
    {
        return Err(PyValueError::new_err(
            "Nx3 vertices, valid triangle indices and positive grid spacing required",
        ));
    }
    let out = py.detach(|| selection::candidates(&triples(p), &triples(t), grid_spacing));
    let centers = Array2::from_shape_vec((out.indices.len(), 3), out.centers.into_flattened()).unwrap();
    Ok((
        out.indices.into_pyarray(py),
        centers.into_pyarray(py),
        out.forest_wall.into_pyarray(py),
    ))
}

#[cfg(test)]
mod tests {
    #[test]
    fn boundaries_exclude_skirts_reversed_faces_and_unshared_vertices() {
        use numpy::ndarray::array;
        let positions = array![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [1., 1., 0.], [0., 0., -2.]];
        let faces = array![[0, 1, 2], [1, 3, 2], [0, 4, 1]];
        let labels = array![1_i8, -1, -1];
        assert_eq!(
            super::boundary_vertices(positions.view(), faces.view(), labels.view()),
            vec![1, 2]
        );
        let reversed = array![[0, 1, 2], [1, 2, 3], [0, 4, 1]];
        assert!(super::boundary_vertices(positions.view(), reversed.view(), labels.view()).is_empty());
        let all_rock = array![0_i8, 1, 2];
        assert!(super::boundary_vertices(positions.view(), faces.view(), all_rock.view()).is_empty());
    }

    use super::*;
    #[test]
    fn refinement_preserves_wall_eligibility() {
        for spacing in [0.5, 1.0, 2.0, 4.0, 8.0, 16.0] {
            assert_eq!(
                eligible([[0., 0., 0.], [spacing, 0., spacing * 1.5], [0., spacing, 0.]]),
                Some(false)
            );
        }
    }
    #[test]
    fn skirts_flat_faces_and_missing_vertices_stay_terrain() {
        assert_eq!(eligible([[0., 0., 0.], [0., 0., -10.], [1., 0., 0.]]), None);
        assert_eq!(eligible([[0., 0., 0.], [16., 0., 2.], [0., 16., 0.]]), None);
        assert_eq!(eligible([[0., 0., 0.], [16., 0., f64::NAN], [0., 16., 0.]]), None);
        assert_eq!(eligible([[0., 0., 0.], [16., 0., 100.], [0., 16., 0.]]), Some(true));
    }
}

/// Connected wall charts stop at material changes, opposing folds or faces
/// poorly aligned with the seed's projection. Confidence ties keep face order.
#[pyfunction]
pub fn cliff_far_projection_axes<'py>(
    py: Python<'py>,
    positions: PyReadonlyArray2<'py, f64>,
    triangles: PyReadonlyArray2<'py, i64>,
    labels: numpy::PyReadonlyArray1<'py, i8>,
) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (p, t, labels) = (positions.as_array(), triangles.as_array(), labels.as_array());
    if p.ncols() != 3
        || t.ncols() != 3
        || labels.len() != t.nrows()
        || t.iter().any(|&i| i < 0 || i as usize >= p.nrows())
    {
        return Err(PyValueError::new_err(
            "Nx3 vertices, valid triangle indices and one label per face required",
        ));
    }
    let out = py.detach(|| selection::projection_axes(&triples(p), &triples(t), &values(labels)));
    Ok(out.into_pyarray(py))
}
