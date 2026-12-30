//! Fold the photo and repeating detail map down vertical terrain stitching strips.
//! Return sparse writes in assignment order. Shared run ends can appear twice.
type Point = [f64; 3];
type Pair = [f64; 2];
type Face = [i64; 3];

pub struct Mesh<'a> {
    pub positions: &'a [Point],
    pub triangles: &'a [Face],
    pub planar: &'a [Pair],
    pub photo: &'a [Pair],
    pub detail: &'a [Pair],
}

#[derive(Default)]
pub struct Writes {
    pub ids: Vec<i64>,
    pub photo: Vec<Pair>,
    pub detail: Vec<Pair>,
}

// Resolve Python-style indices only on access. A negative id and its
// positive alias are distinct normal accumulators on a clipped edge.
fn index(id: i64, n: usize) -> usize {
    if id < 0 {
        n.wrapping_sub(id.unsigned_abs() as usize)
    } else {
        id as usize
    }
}

fn regular(p: &[Point], sides: &[Face], depth: f64) -> Vec<(i64, Pair)> {
    let mut starts = Vec::new();
    let mut ends = Vec::with_capacity(sides.len() / 2);
    let mut previous = None;
    let sign = |d: f64| if d == 0. { 0. } else { d.signum() };
    for quad in sides.chunks_exact(2) {
        let [a, low, b] = quad[0];
        let end = quad[1][2];
        let a = p[index(a, p.len())];
        let b = p[index(b, p.len())];
        let delta = [-sign(b[1] - a[1]) * depth, sign(b[0] - a[0]) * depth];
        if previous != Some(low) {
            starts.push((low, delta));
        }
        ends.push((end, delta));
        previous = Some(end);
    }
    starts.extend(ends);
    starts
}

fn cut(p: &[Point], sides: &[Face]) -> Vec<(i64, Pair)> {
    // Sum each incident face in mesh order, including repeated ids.
    let mut normals = std::collections::BTreeMap::<i64, Pair>::new();
    for face in sides {
        let [a, b, c] = face.map(|i| p[index(i, p.len())]);
        let dx = (c[1] - a[1]) * (b[2] - a[2]) - (c[2] - a[2]) * (b[1] - a[1]);
        let dy = (c[2] - a[2]) * (b[0] - a[0]) - (c[0] - a[0]) * (b[2] - a[2]);
        for &id in face {
            let dir = normals.entry(id).or_default();
            dir[0] += dx;
            dir[1] += dy;
        }
    }
    // A cut can create several intermediate heights at exactly the same XY.
    let point = |id| p[index(id, p.len())];
    let vertices: Vec<_> = normals.into_iter().collect();
    let mut order: Vec<_> = (0..vertices.len()).collect();
    order.sort_unstable_by(|&i, &j| {
        let a = point(vertices[i].0);
        let b = point(vertices[j].0);
        a[..2]
            .partial_cmp(&b[..2])
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let mut tops = vec![0.; vertices.len()];
    for group in order.chunk_by(|&i, &j| point(vertices[i].0)[..2] == point(vertices[j].0)[..2]) {
        let top = group
            .iter()
            .map(|&i| point(vertices[i].0)[2])
            .fold(f64::NEG_INFINITY, f64::max);
        for &i in group {
            tops[i] = top;
        }
    }
    vertices
        .into_iter()
        .zip(tops)
        .filter_map(|((id, mut dir), top)| {
            let height = top - point(id)[2];
            let length = (dir[0] * dir[0] + dir[1] * dir[1]).sqrt();
            if height > 0. && length > 0. {
                let scale = height / length;
                dir[0] *= scale;
                dir[1] *= scale;
                Some((id, dir))
            } else {
                None
            }
        })
        .collect()
}

#[derive(Debug, PartialEq)]
pub enum Error {
    Vertex(i64),
    Channels,
}

/// Compute from the original channels before the caller applies any writes.
pub fn fold(
    mesh: Mesh<'_>,
    rows: usize,
    clipped: bool,
    depth: f64,
    size: f64,
    repeat: f64,
) -> Result<Writes, Error> {
    let Mesh {
        positions: p,
        triangles,
        planar,
        photo,
        detail,
    } = mesh;
    if depth <= 0. || size <= 0. {
        return Ok(Writes::default());
    }
    if [planar.len(), photo.len(), detail.len()]
        .iter()
        .any(|&n| n != p.len())
    {
        return Err(Error::Channels);
    }
    let start = if clipped || rows == 1 {
        0
    } else if rows == 0 {
        8.min(triangles.len())
    } else {
        triangles.len().saturating_sub((rows - 1).saturating_mul(8))
    };
    let faces = &triangles[start..];
    // Match the access order x[b], x[a], y[c] for invalid meshes.
    for col in [1, 0, 2] {
        for face in faces {
            let id = face[col];
            if id < -(p.len() as i64) || id >= p.len() as i64 {
                return Err(Error::Vertex(id));
            }
        }
    }
    let mut sides = Vec::new();
    for face in faces {
        let [a, b, c] = face.map(|i| p[index(i, p.len())]);
        let area = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]);
        if area.abs() < 1e-10 {
            sides.push(*face);
        }
    }
    if sides.is_empty() {
        return Ok(Writes::default());
    }
    let moves = if clipped || sides.len() % 2 == 1 {
        cut(p, &sides)
    } else {
        regular(p, &sides, depth)
    };
    let span = |channel: &[Pair]| {
        moves
            .iter()
            .flat_map(|&(id, _)| channel[index(id, p.len())])
            .map(|x| (2. * x - 1.).abs())
            .fold(0_f64, f64::max)
    };
    let width = span(planar);
    if width == 0. {
        return Ok(Writes::default());
    }
    let scale = span(photo) / width;
    let n = moves.len();
    let mut out = Writes {
        ids: Vec::with_capacity(n),
        photo: Vec::with_capacity(n),
        detail: Vec::with_capacity(n),
    };
    for (id, delta) in moves {
        let i = index(id, p.len());
        out.ids.push(id);
        out.photo.push(std::array::from_fn(|j| {
            0.5 + scale * ((planar[i][j] + delta[j] / size).clamp(0., 1.) - 0.5)
        }));
        out.detail
            .push(std::array::from_fn(|j| detail[i][j] + delta[j] / repeat));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn strip(faces: &[Face]) -> Mesh<'_> {
        Mesh {
            positions: &[[0., 0., 0.], [1., 0., 0.], [0., 0., -2.], [1., 0., -1.]],
            triangles: faces,
            planar: &[[0., 0.], [1., 0.], [0., 0.], [1., 0.]],
            photo: &[[0.25, 0.25], [0.75, 0.25], [0.25, 0.25], [0.75, 0.25]],
            detail: &[[0., 0.]; 4],
        }
    }
    const FACES: [Face; 2] = [[0, 2, 1], [1, 2, 3]];
    #[test]
    fn clamp_photo_only() {
        let w = fold(strip(&FACES), 2, false, 4., 1., 2.).unwrap();
        assert_eq!(w.ids, [2, 3]);
        assert_eq!(w.photo, [[0.25, 0.75], [0.75, 0.75]]);
        assert_eq!(w.detail, [[0., 2.]; 2]);
    }
    #[test]
    fn cut_uses_individual_drops() {
        let w = fold(strip(&FACES), 2, true, 4., 4., 2.).unwrap();
        assert_eq!(w.ids, [2, 3]);
        assert_eq!(w.detail, [[0., 1.], [0., 0.5]]);
    }
    #[test]
    fn opposing_faces_cancel() {
        let w = fold(strip(&[[0, 2, 1], [1, 2, 0]]), 2, true, 4., 4., 2.).unwrap();
        assert!(w.ids.is_empty());
    }
    #[test]
    fn first_bad_column() {
        assert_eq!(
            fold(strip(&[[8, -5, 9]]), 2, true, 4., 4., 2.).err(),
            Some(Error::Vertex(-5))
        );
    }
}
