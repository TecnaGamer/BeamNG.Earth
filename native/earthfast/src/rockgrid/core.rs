//! Detailed rock wall triangles and the address in their second UV channel.
const MIN_CELLS: usize = 24;
const ADDRESS_SCALE: f64 = 1_048_576.0;

#[derive(Debug, PartialEq)]
pub struct Mesh {
    pub vertices: Vec<i64>,
    pub faces: Vec<[i32; 3]>,
}

/// The mask has one fewer row and column than the elevation grid.
/// A small patch has no mesh. Inconsistent dimensions are an error.
pub fn triangulate<T: Copy + std::ops::Add<Output = T> + PartialOrd>(
    heights: &[T],
    width: usize,
    keep: &[bool],
) -> Result<Option<Mesh>, &'static str> {
    if width < 2
        || heights.len() < width
        || !heights.len().is_multiple_of(width)
        || heights.len() > i32::MAX as usize
        || (heights.len() / width - 1) * (width - 1) != keep.len()
    {
        return Err("inconsistent rock grid dimensions");
    }
    let n = keep.iter().filter(|&&v| v).count();
    if n < MIN_CELLS {
        return Ok(None);
    }
    // Mark only used corners. Number them in ascending source order, independent
    // of which adjacent cell first referenced them.
    let mut lookup = vec![-1i32; heights.len()];
    let cells = || {
        keep.chunks_exact(width - 1)
            .enumerate()
            .flat_map(|(row, cols)| {
                cols.iter()
                    .enumerate()
                    .filter(|(_, v)| **v)
                    .map(move |(col, _)| row * width + col)
            })
    };
    let corners = |a| [a, a + 1, a + width + 1, a + width];
    for a in cells() {
        for k in corners(a) {
            lookup[k] = 0;
        }
    }
    let mut vertices = Vec::with_capacity((4 * n).min(heights.len()));
    for (id, v) in lookup.iter_mut().enumerate() {
        if *v == 0 {
            *v = vertices.len() as i32;
            vertices.push(id as i64);
        }
    }
    let mut faces = Vec::with_capacity(2 * n);
    for start in cells() {
        let ids = corners(start);
        let [a, b, c, d] = ids.map(|i| lookup[i]);
        let [sw, se, ne, nw] = ids.map(|i| heights[i]);
        // The lower saddle diagonal can expose the terrain photo. Preserve
        // ties and the source precision of the two sums.
        if sw + ne >= se + nw {
            faces.extend([[a, b, c], [a, c, d]]);
        } else {
            faces.extend([[a, b, d], [b, c, d]]);
        }
    }
    Ok(Some(Mesh { vertices, faces }))
}

/// A single corner needs both lift and opacity. Fully buried triangles can
/// still write depth when translucent.
pub fn visible(faces: &[[i32; 3]], weight: &[f64], lift: &[f64]) -> Option<Vec<[i32; 3]>> {
    if lift.len() != weight.len() {
        return None;
    }
    let mut out = Vec::with_capacity(faces.len());
    for face in faces {
        let mut show = false;
        for &id in face {
            let i = id as usize;
            show |= *weight.get(i)? > 0. && lift[i] > 0.;
        }
        if show {
            out.push(*face);
        }
    }
    Some(out)
}

/// Repeated chart vertices share the same address. The binary fraction
/// survives float32 storage and the CDAE writer's V flip.
pub fn fade(vertices: &[i64], weight: &[f64]) -> Option<Vec<[f64; 2]>> {
    if vertices.len() != weight.len() {
        return None;
    }
    Some(
        vertices
            .iter()
            .zip(weight)
            .map(|(&id, &w)| [0.5 * w, 0.5 - id as f64 / ADDRESS_SCALE])
            .collect(),
    )
}

/// Edge order follows cliffedge.lua. Grid rows grow north, tile Y grows south.
pub fn edge_mask(uv: &[[f32; 2]], cells: i32, band: i32) -> Option<u8> {
    if cells <= 0 || cells == i32::MAX || band < 0 {
        return None;
    }
    let mut mask = 0;
    for &[u, v] in uv {
        if u <= 0. || u.is_nan() {
            continue;
        }
        let address = ((v - 0.5) * ADDRESS_SCALE as f32) as i32;
        let i = address.rem_euclid(cells + 1);
        let j = address.div_euclid(cells + 1);
        let (w, e, s, n) = (i < band, i > cells - band, j < band, j > cells - band);
        for (bit, set) in [
            i == 0,
            i == cells,
            j == 0,
            j == cells,
            w && s,
            e && s,
            w && n,
            e && n,
        ]
        .into_iter()
        .enumerate()
        {
            mask |= u8::from(set) << bit;
        }
    }
    Some(mask)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn small_patch_or_invalid_mask() {
        assert_eq!(
            triangulate(&[0.; 48], 8, &[true; 34]),
            Err("inconsistent rock grid dimensions")
        );
        assert_eq!(triangulate(&[0.; 48], 8, &[false; 35]), Ok(None));
    }
    #[test]
    fn higher_diagonal_and_tie() {
        let mut h = [0.; 35];
        let mut keep = [true; 24];
        let first = triangulate(&h, 7, &keep).unwrap().unwrap();
        assert_eq!(first.faces[..2], [[0, 1, 8], [0, 8, 7]]);
        h[1] = 9.;
        assert_eq!(
            triangulate(&h, 7, &keep).unwrap().unwrap().faces[..2],
            [[0, 1, 7], [1, 8, 7]]
        );
        keep[1] = false;
        assert_eq!(triangulate(&h, 7, &keep).unwrap(), None);
    }
    #[test]
    fn isolated_row_preserves_index_order() {
        let mut keep = [true; 36];
        keep[6..18].fill(false);
        let mesh = triangulate(&[0.; 49], 7, &keep).unwrap().unwrap();
        assert_eq!(mesh.vertices[14], 21);
        assert_eq!(mesh.faces[12], [14, 15, 22]);
    }
    #[test]
    fn same_corner_must_be_visible() {
        let faces = [[0, 1, 2], [2, 1, 3]];
        assert_eq!(
            visible(&faces, &[1., 0., 1., 1.], &[0., 1., -1., 1.]),
            Some(vec![[2, 1, 3]])
        );
        assert_eq!(visible(&faces, &[1.; 3], &[1.; 3]), None);
    }
    #[test]
    fn flipped_addresses() {
        let uv = fade(&[0, 32, 33 * 32, 33 * 33 - 1], &[1., 0., 0., 1.]).unwrap();
        let flipped: Vec<_> = uv
            .iter()
            .map(|&[u, v]| [u as f32, (1. - v) as f32])
            .collect();
        assert_eq!(edge_mask(&flipped, 32, 6), Some(0b10011111));
    }
}
