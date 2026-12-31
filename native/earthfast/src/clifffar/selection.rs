//! Selection and projection on the existing terrain mesh.
//! Input faces have three valid vertex IDs and one signed material label per face.
//! A negative label denotes ordinary terrain.
const MIN_SLOPE_DEG: f64 = 48.0;
const MIN_FACE_DROP_M: f64 = 8.0;
const REFERENCE_GRID_M: f64 = 8.0;
const MAX_GRID_SPACING_M: f64 = 128.0;
const FOREST_WALL_MIN_SLOPE_DEG: f64 = 75.0;
const MIN_PROJECTED_AREA: f64 = 1e-5;

/// Vertices shared by a cliff and real upward-facing terrain, never skirts.
pub fn boundaries(positions: &[[f64; 3]], triangles: &[[i64; 3]], labels: &[i8]) -> Vec<i64> {
    let mut membership = vec![0_u8; positions.len()];
    for (face, triangle) in triangles.iter().enumerate() {
        let indices = [
            triangle[0] as usize,
            triangle[1] as usize,
            triangle[2] as usize,
        ];
        let bit = if labels[face] >= 0 {
            1
        } else {
            let [a, b, c] = indices;
            let area = (positions[b][0] - positions[a][0]) * (positions[c][1] - positions[a][1])
                - (positions[b][1] - positions[a][1]) * (positions[c][0] - positions[a][0]);
            if area > MIN_PROJECTED_AREA {
                2
            } else {
                0
            }
        };
        for index in indices {
            membership[index] |= bit;
        }
    }
    membership
        .iter()
        .enumerate()
        .filter_map(|(i, &bits)| (bits == 3).then_some(i as i64))
        .collect()
}

/// None for terrain/skirt faces; otherwise whether this is a sheer forest rim.
pub fn eligible(v: [[f64; 3]; 3]) -> Option<bool> {
    if v.iter().flatten().any(|a| !a.is_finite()) {
        return None;
    }
    let a: [f64; 3] = std::array::from_fn(|i| v[1][i] - v[0][i]);
    let b: [f64; 3] = std::array::from_fn(|i| v[2][i] - v[0][i]);
    let normal = [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ];
    let horizontal = libm::hypot(normal[0], normal[1]);
    let z = normal[2];
    // Vertical stitching skirts have no projected area; reversed faces stay terrain.
    if z <= MIN_PROJECTED_AREA || horizontal <= z * libm::tan(MIN_SLOPE_DEG.to_radians()) {
        return None;
    }
    let mut span = 0.0_f64;
    for i in 0..3 {
        let j = (i + 1) % 3;
        let dx = v[i][0] - v[j][0];
        let dy = v[i][1] - v[j][1];
        span = span.max((dx * dx + dy * dy).sqrt());
    }
    // Scale the relief gate with footprint, so refinement cannot erase a wall.
    let drop = v.iter().map(|p| p[2]).fold(f64::NEG_INFINITY, f64::max)
        - v.iter().map(|p| p[2]).fold(f64::INFINITY, f64::min);
    let minimum = MIN_FACE_DROP_M * (span / (REFERENCE_GRID_M * 2.0_f64.sqrt())).min(1.0);
    (drop >= minimum).then_some(horizontal >= z * libm::tan(FOREST_WALL_MIN_SLOPE_DEG.to_radians()))
}

pub struct Candidates {
    pub indices: Vec<i64>,
    pub centers: Vec<[f64; 3]>,
    pub forest_wall: Vec<bool>,
}

/// Return only the centres that require land cover and climate lookups.
pub fn candidates(p: &[[f64; 3]], t: &[[i64; 3]], spacing: f64) -> Candidates {
    let mut out = Candidates {
        indices: Vec::new(),
        centers: Vec::new(),
        forest_wall: Vec::new(),
    };
    if spacing <= MAX_GRID_SPACING_M {
        for (row, tri) in t.iter().enumerate() {
            let v = tri.map(|i| p[i as usize]);
            if let Some(rim) = eligible(v) {
                out.indices.push(row as i64);
                out.centers
                    .push(std::array::from_fn(|a| (v[0][a] + v[1][a] + v[2][a]) / 3.));
                out.forest_wall.push(rim);
            }
        }
    }
    out
}

pub struct Rule {
    pub family: i16,
    pub slot: i8,
    pub unknown_cover: bool,
}

/// Scatter the winning family into original face order. A forest canopy can
/// hide a vertical rim. Other forest slopes keep their terrain texture.
#[allow(clippy::too_many_arguments)]
pub fn labels(
    count: usize,
    indices: &[i64],
    rim: &[bool],
    cover: &[u8],
    families: &[i16],
    rules: &[Rule],
    exposed: &[u8],
    forest: u8,
) -> Option<Vec<i8>> {
    let n = indices.len();
    if [rim.len(), cover.len(), families.len()] != [n; 3] {
        return None;
    }
    let mut out = vec![-1; count];
    for (i, &face) in indices.iter().enumerate() {
        let slot = out.get_mut(usize::try_from(face).ok()?)?;
        let class = cover[i];
        let allowed = if class == forest {
            rim[i]
        } else {
            exposed.contains(&class)
        };
        // Later entries for a family take precedence only when allowed.
        if let Some(rule) = rules.iter().rev().find(|r| {
            r.family == families[i] && r.slot >= 0 && (allowed || (class == 0 && r.unknown_cover))
        }) {
            *slot = rule.slot;
        }
    }
    Some(out)
}

/// Connected walls use one axis until a fold, material change or a face
/// with less than 35 percent alignment with the seed's projection.
pub fn projection_axes(p: &[[f64; 3]], t: &[[i64; 3]], labels: &[i8]) -> Vec<bool> {
    let mut direction = Vec::with_capacity(t.len());
    let mut dominant = Vec::with_capacity(t.len());
    let mut active = Vec::new();
    let mut edges = Vec::new();
    for (row, tri) in t.iter().enumerate() {
        let [origin, u, v] = tri.map(|i| p[i as usize]);
        let a: [f64; 3] = std::array::from_fn(|i| u[i] - origin[i]);
        let b: [f64; 3] = std::array::from_fn(|i| v[i] - origin[i]);
        let (x, y) = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2]);
        let length = (x * x + y * y).sqrt().max(1e-12);
        let d = [x / length, y / length];
        direction.push(d);
        dominant.push(d[0].abs() >= d[1].abs());
        if labels[row] >= 0 {
            active.push(row);
            for slot in 0..3 {
                let (a, b) = (tri[slot], tri[(slot + 1) % 3]);
                edges.push((a.min(b), a.max(b), 3 * row + slot));
            }
        }
    }
    if active.is_empty() {
        return dominant;
    }
    // Corner ID breaks equal-edge ties in source order. Each occurrence
    // may have a predecessor and a successor on a non-manifold edge.
    // The old two passes always gave the predecessor priority.
    edges.sort_unstable();
    let mut neighbours = vec![usize::MAX; 3 * t.len()];
    for pair in edges.windows(2) {
        let (a, b, left) = pair[0];
        let (c, d, right) = pair[1];
        if (a, b) != (c, d) {
            continue;
        }
        let (i, j) = (left / 3, right / 3);
        if labels[i] == labels[j]
            && direction[i][0] * direction[j][0] + direction[i][1] * direction[j][1] >= 0.
        {
            if neighbours[left] == usize::MAX {
                neighbours[left] = j;
            }
            neighbours[right] = i;
        }
    }
    drop(edges);
    let confidence = |i: usize| (direction[i][0].abs() - direction[i][1].abs()).abs();
    active.sort_unstable_by(|&a, &b| confidence(b).total_cmp(&confidence(a)).then(a.cmp(&b)));
    let mut assigned: Vec<bool> = labels.iter().map(|&v| v < 0).collect();
    let mut stack = Vec::new();
    for seed in active {
        if assigned[seed] {
            continue;
        }
        let axis = dominant[seed];
        let component = usize::from(!axis);
        let sign = if direction[seed][component] >= 0. {
            1.
        } else {
            -1.
        };
        assigned[seed] = true;
        stack.push(seed);
        while let Some(face) = stack.pop() {
            dominant[face] = axis;
            for &other in &neighbours[3 * face..3 * face + 3] {
                if other != usize::MAX
                    && !assigned[other]
                    && sign * direction[other][component] >= 0.35
                {
                    assigned[other] = true;
                    stack.push(other);
                }
            }
        }
    }
    dominant
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn spacing_and_centres() {
        let p = [[0., 0., 0.], [12., 0., 60.], [0., 12., 0.]];
        let t = [[0, 2, 1], [0, 1, 2]];
        let chosen = candidates(&p, &t, 128.);
        assert_eq!(chosen.indices, [1]);
        assert_eq!(chosen.centers, [[4., 4., 20.]]);
        assert_eq!(chosen.forest_wall, [true]);
        assert!(candidates(&p, &t, 129.).indices.is_empty());
    }
    #[test]
    fn protected_forest_and_unknown_cover() {
        let rules = [
            Rule {
                family: 0,
                slot: 0,
                unknown_cover: false,
            },
            Rule {
                family: 3,
                slot: 1,
                unknown_cover: true,
            },
        ];
        let out = labels(
            7,
            &[0, 2, 3, 4, 5, 6],
            &[false, true, false, true, true, true],
            &[10, 10, 0, 0, 60, 80],
            &[0, 0, 3, 0, 3, 3],
            &rules,
            &[20, 30, 60],
            10,
        );
        assert_eq!(out.unwrap(), [-1, -1, 0, 1, -1, 1, -1]);
    }
    #[test]
    fn invalid_face_ids() {
        assert!(labels(1, &[1], &[true], &[10], &[0], &[], &[], 10).is_none());
        assert!(labels(1, &[0], &[], &[10], &[0], &[], &[], 10).is_none());
    }
    #[test]
    fn boundary_skips_skirt() {
        let p = [
            [0., 0., 0.],
            [1., 0., 0.],
            [0., 1., 0.],
            [1., 1., 0.],
            [0., 0., -2.],
        ];
        assert_eq!(
            boundaries(&p, &[[0, 1, 2], [1, 3, 2], [0, 4, 1]], &[0, -1, -1]),
            [1, 2]
        );
    }
    #[test]
    fn material_break_stops_axis_propagation() {
        let p = [[0., 0., 0.], [0., 0., 1.], [0., 1., 0.], [1., -0.5, 0.]];
        let t = [[0, 1, 2], [1, 0, 3]];
        assert_eq!(projection_axes(&p, &t, &[0, 0]), [true, true]);
        assert_eq!(projection_axes(&p, &t, &[0, 1]), [true, false]);
        assert_eq!(projection_axes(&p, &t, &[0, -1]), [true, false]);
    }
}
