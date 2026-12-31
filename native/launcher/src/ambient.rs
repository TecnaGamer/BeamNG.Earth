//! Distance meshes for the launcher's local traffic cache. No archive or game I/O.
use std::collections::HashMap;

type Point = [f64; 3];
const BOUNDS: &str = "stock vertex outside vehicle bounds";

fn area<T>(p: [[T; 3]; 3]) -> [T; 3]
where
    T: Copy + std::ops::Sub<Output = T> + std::ops::Mul<Output = T>,
{
    let b: [T; 3] = std::array::from_fn(|i| p[1][i] - p[0][i]);
    let c: [T; 3] = std::array::from_fn(|i| p[2][i] - p[0][i]);
    [
        b[1] * c[2] - b[2] * c[1],
        b[2] * c[0] - b[0] * c[2],
        b[0] * c[1] - b[1] * c[0],
    ]
}

fn dot(a: Point, b: Point) -> f64 {
    // NumPy's three-channel einsum accumulates the even lanes first.
    a[0] * b[0] + a[2] * b[2] + a[1] * b[1]
}

#[derive(Default)]
struct Centre {
    point: Point,
    count: usize,
    split: bool,
}

struct Grid {
    centres: Vec<Centre>,
    ids: Vec<usize>,
}

impl Grid {
    fn build(xyz: &[Point], key: impl Fn(usize, Point) -> i64) -> Self {
        // Cell numbers are private. Accumulate in corner order, even for
        // pieces on different panels. Hash iteration order is never used.
        let mut map = HashMap::new();
        let mut centres = Vec::new();
        let mut ids = Vec::with_capacity(xyz.len());
        for (i, &p) in xyz.iter().enumerate() {
            let id = *map.entry(key(i, p)).or_insert_with(|| {
                centres.push(Centre::default());
                centres.len() - 1
            });
            let c = &mut centres[id];
            for (sum, v) in c.point.iter_mut().zip(p) {
                *sum += v;
            }
            c.count += 1;
            ids.push(id);
        }
        for c in &mut centres {
            for x in &mut c.point {
                *x /= c.count as f64;
            }
        }
        Self { centres, ids }
    }

    fn alignment(&self, tri: usize, source: Point) -> f64 {
        let ids = self.ids.as_chunks::<3>().0[tri];
        dot(source, area(ids.map(|i| self.centres[i].point)))
    }

    fn repair(&mut self, xyz: &[Point], source: &[Point]) -> bool {
        let mut bad = false;
        for (i, &normal) in source.iter().enumerate() {
            if self.alignment(i, normal) < -1e-13 {
                bad = true;
                for &id in &self.ids[3 * i..3 * i + 3] {
                    self.centres[id].split = true;
                }
            }
        }
        if bad {
            // Refine only cells touching an inverted face. Restore all
            // corners of each affected cell together, including seams.
            *self = Self::build(xyz, |i, p| {
                let id = self.ids[i];
                let c = &self.centres[id];
                let mut key = 8 * id as i64;
                if c.split {
                    for (axis, v) in p.iter().enumerate() {
                        if *v > c.point[axis] {
                            key |= 4 >> axis;
                        }
                    }
                }
                key
            });
        }
        bad
    }
}

pub struct Reduced {
    pub points: Vec<Point>,
    pub keep: Vec<bool>,
}

/// Group distant corners. Source triangles from COLLADA use double precision.
/// Single precision callers round the cell division and source cross in f32.
pub fn simplify(xyz: &[Point], cell: f64, single: bool) -> Result<Reduced, &'static str> {
    if !(cell.is_finite() && cell > 0.) || !xyz.len().is_multiple_of(3) {
        return Err("invalid stock triangle grid");
    }
    let mut grid = Grid::build(xyz, |_, p| {
        let [x, y, z] = p.map(|x| {
            if single {
                (x as f32 / cell as f32).round_ties_even() as i64
            } else {
                (x / cell).round_ties_even() as i64
            }
        });
        x.wrapping_mul(4096)
            .wrapping_add(y)
            .wrapping_mul(4096)
            .wrapping_add(z)
    });
    let source: Vec<_> = xyz
        .as_chunks::<3>()
        .0
        .iter()
        .map(|&p| {
            if !single {
                return area(p);
            }
            let q = p.map(|v| v.map(|a| a as f32));
            area(q).map(f64::from)
        })
        .collect();
    for _ in 0..if cell >= 0.2 { 1 } else { 2 } {
        if !grid.repair(xyz, &source) {
            break;
        }
    }
    let keep = source
        .iter()
        .enumerate()
        .map(|(i, &a)| grid.alignment(i, a) > 1e-14)
        .collect();
    let points = grid.ids.iter().map(|&id| grid.centres[id].point).collect();
    Ok(Reduced { points, keep })
}

pub struct Detail {
    pub corners: Vec<[f32; 8]>,
    pub triangles: Vec<[i64; 3]>,
    pub materials: Vec<i32>,
}

/// Weld exactly equal packed corners, including the normal and texture seam.
/// The near level keeps degenerate faces just as they appear in the source.
pub fn detail(
    xyz: &[Point],
    normals: &[Point],
    uv: &[[f64; 2]],
    materials: &[i32],
    cell: Option<f64>,
    single: bool,
) -> Result<Detail, &'static str> {
    if !xyz.len().is_multiple_of(3)
        || xyz.len() / 3 != materials.len()
        || xyz.len() != normals.len()
        || xyz.len() != uv.len()
    {
        return Err("inconsistent stock mesh channels");
    }
    if xyz
        .as_flattened()
        .iter()
        .any(|x| !x.is_finite() || x.abs() > 10.)
    {
        return Err(BOUNDS);
    }
    let reduced = cell.map(|c| simplify(xyz, c, single)).transpose()?;
    let points = reduced.as_ref().map_or(xyz, |r| &r.points);
    let count = reduced
        .as_ref()
        .map_or(materials.len(), |r| r.keep.iter().filter(|&&k| k).count());
    let mut keys = Vec::with_capacity(3 * count);
    let mut kept = Vec::with_capacity(count);
    for (i, &m) in materials.iter().enumerate() {
        if reduced.as_ref().is_some_and(|r| !r.keep[i]) {
            continue;
        }
        kept.push(m);
        for j in 3 * i..3 * i + 3 {
            let [x, y, z] = points[j];
            let [a, b, c] = normals[j];
            let [u, v] = uv[j];
            let corner = [x, y, z, a, b, c, u, v].map(|f| f as f32);
            if !corner.iter().all(|x| x.is_finite()) {
                return Err("invalid UV or normal");
            }
            // The original V32 order compares unsigned bytes, not floats.
            let key = corner.map(f32::to_le_bytes);
            keys.push((key, keys.len()));
        }
    }
    drop(reduced);
    if kept.is_empty() {
        return Err("empty stock LOD");
    }
    keys.sort_unstable_by_key(|a| a.0);
    let mut corners = Vec::new();
    let mut triangles = vec![[0; 3]; kept.len()];
    let mut prev = None;
    for (key, idx) in keys {
        if prev != Some(key) {
            corners.push(key.map(f32::from_le_bytes));
            prev = Some(key);
        }
        triangles[idx / 3][idx % 3] = corners.len() as i64 - 1;
    }
    Ok(Detail {
        corners,
        triangles,
        materials: kept,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repairs_both_panels_sharing_an_inverted_cell() {
        let xyz = [
            [-0.1, -0.35, -0.35],
            [-0.25, 0.15, -0.1],
            [-0.15, -0.2, -0.25],
            [-0.1, -0.3, -0.2],
            [0.25, 0.35, 0.1],
            [-0.2, -0.3, 0.1],
        ];
        let r = simplify(&xyz, 0.26, false).unwrap();
        assert_eq!(r.keep, [true, true]);
        assert_eq!(r.points, xyz);
    }
    #[test]
    fn keep_the_even_cell_for_both_half_steps() {
        let p = [[-0.125, 0., 0.], [0.125, 0., 0.], [0.375, 0., 0.]];
        let r = simplify(&p, 0.25, false).unwrap();
        assert_eq!(r.points, [[0.; 3], [0.; 3], p[2]]);
        assert_eq!(r.keep, [false]);
    }
    #[test]
    fn near_weld_distinguishes_signed_zero_and_atlas_seams() {
        let mut xyz = [[0.; 3]; 6];
        xyz[1][0] = -0.;
        let mut uv = [[0.; 2]; 6];
        uv[4][0] = 1.;
        let d = detail(&xyz, &[[0.; 3]; 6], &uv, &[9, 2], None, false).unwrap();
        assert_eq!(d.triangles, [[0, 2, 0], [0, 1, 0]]);
        assert_eq!(d.corners[2][0].to_bits(), (-0_f32).to_bits());
        assert_eq!(d.materials, [9, 2]);
    }
    #[test]
    fn distant_materials_follow_survivors_before_normal_validation() {
        let mut normals = [[0.; 3]; 6];
        normals[0][2] = f64::NAN;
        let mut xyz = [[0.; 3]; 6];
        xyz[4][0] = 1.;
        xyz[5][1] = 1.;
        let run = |cell| detail(&xyz, &normals, &[[0.; 2]; 6], &[7, 11], cell, false);
        assert_eq!(run(None).err(), Some("invalid UV or normal"));
        assert_eq!(run(Some(0.26)).unwrap().materials, [11]);
    }
    #[test]
    fn malformed_input_is_refused() {
        assert!(simplify(&[[0.; 3]; 2], 0.1, false).is_err());
        assert!(simplify(&[[0.; 3]; 3], 0., false).is_err());
        assert!(detail(&[[0.; 3]; 3], &[], &[], &[], None, false).is_err());
        assert_eq!(
            detail(
                &[[11.; 3]; 3],
                &[[0.; 3]; 3],
                &[[0.; 2]; 3],
                &[0],
                None,
                false
            )
            .err(),
            Some(BOUNDS)
        );
    }
}
