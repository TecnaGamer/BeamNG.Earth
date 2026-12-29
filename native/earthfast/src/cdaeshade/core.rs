//! Shared by the standalone array functions and the fused mesh writer.
//! Keep corner-major accumulation and left-to-right dot products for byte parity.

pub fn normals(
    n: usize,
    m: usize,
    point: impl Fn(usize) -> [f64; 3],
    triangle: impl Fn(usize) -> [usize; 3],
) -> Vec<f64> {
    let mut fnrm = vec![[0.0f64; 3]; m];
    for i in 0..m {
        let [a, b, c] = triangle(i);
        let (a, b, c) = (point(a), point(b), point(c));
        let e1 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
        let e2 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
        let f = [
            e1[1] * e2[2] - e1[2] * e2[1],
            e1[2] * e2[0] - e1[0] * e2[2],
            e1[0] * e2[1] - e1[1] * e2[0],
        ];
        let l = (f[0] * f[0] + f[1] * f[1] + f[2] * f[2]).sqrt();
        let d = if l > 0.0 { l } else { 1.0 };
        fnrm[i] = [f[0] / d, f[1] / d, f[2] / d];
    }
    let mut acc = vec![0.0f64; n * 3];
    for k in 0..3 {
        for i in 0..m {
            let v = triangle(i)[k];
            for c in 0..3 {
                acc[v * 3 + c] += fnrm[i][c];
            }
        }
    }
    for v in 0..n {
        let (x, y, z) = (acc[v * 3], acc[v * 3 + 1], acc[v * 3 + 2]);
        let l = (x * x + y * y + z * z).sqrt();
        let d = if l > 0.0 { l } else { 1.0 };
        acc[v * 3] = x / d;
        acc[v * 3 + 1] = y / d;
        acc[v * 3 + 2] = z / d;
    }
    acc
}

pub fn tangents<T>(
    n: usize,
    m: usize,
    point: impl Fn(usize) -> [f64; 3],
    uv: impl Fn(usize) -> [f64; 2],
    normal: impl Fn(usize) -> [f64; 3],
    triangle: impl Fn(usize) -> [usize; 3],
    cast: impl Fn(f64) -> T,
) -> Vec<T> {
    let mut sd = vec![[0f64; 3]; m];
    let mut td = vec![[0f64; 3]; m];
    for k in 0..m {
        let [i0, i1, i2] = triangle(k);
        let (a, b, c) = (point(i0), point(i1), point(i2));
        let (s, t, u) = (uv(i0), uv(i1), uv(i2));
        let e1 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
        let e2 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
        let d1 = [t[0] - s[0], t[1] - s[1]];
        let d2 = [u[0] - s[0], u[1] - s[1]];
        let den = d1[0] * d2[1] - d2[0] * d1[1];
        let r = if den.abs() > 0.0 { 1.0 / den } else { 0.0 };
        for c in 0..3 {
            sd[k][c] = (e1[c] * d2[1] - e2[c] * d1[1]) * r;
            td[k][c] = (e2[c] * d1[0] - e1[c] * d2[0]) * r;
        }
    }
    let mut t1 = vec![[0f64; 3]; n];
    let mut t2 = vec![[0f64; 3]; n];
    for corner in 0..3 {
        for k in 0..m {
            let i = triangle(k)[corner];
            for c in 0..3 {
                t1[i][c] += sd[k][c];
                t2[i][c] += td[k][c];
            }
        }
    }
    drop((sd, td));
    let mut out = Vec::with_capacity(n * 4);
    for i in 0..n {
        let nn = normal(i);
        let d = nn[0] * t1[i][0] + nn[1] * t1[i][1] + nn[2] * t1[i][2];
        let mut t = [
            t1[i][0] - nn[0] * d,
            t1[i][1] - nn[1] * d,
            t1[i][2] - nn[2] * d,
        ];
        let mut tl = (t[0] * t[0] + t[1] * t[1] + t[2] * t[2]).sqrt();
        for axis in 0..2 {
            if !(tl < 1e-12) {
                break;
            }
            let mut e = [0f64; 3];
            e[axis] = 1.0;
            t = [
                e[0] - nn[0] * nn[axis],
                e[1] - nn[1] * nn[axis],
                e[2] - nn[2] * nn[axis],
            ];
            tl = (t[0] * t[0] + t[1] * t[1] + t[2] * t[2]).sqrt();
        }
        let dv = if tl > 0.0 { tl } else { 1.0 };
        for c in 0..3 {
            t[c] /= dv;
        }
        let cr = [
            nn[1] * t[2] - nn[2] * t[1],
            nn[2] * t[0] - nn[0] * t[2],
            nn[0] * t[1] - nn[1] * t[0],
        ];
        let s = cr[0] * t2[i][0] + cr[1] * t2[i][1] + cr[2] * t2[i][2];
        out.extend([t[0], t[1], t[2], if s < 0.0 { -1.0 } else { 1.0 }].map(&cast));
    }
    out
}

pub struct Source<'a> {
    pub positions: &'a [f64],
    pub tris: &'a [i64],
    pub normals: Option<&'a [f64]>,
    pub uv: Option<&'a [f64]>,
    pub uv2: Option<&'a [f64]>,
    pub tangent_uv: Option<&'a [f64]>,
    pub colors: Option<&'a [u8]>,
}

pub struct Shaded {
    pub positions: Vec<f32>,
    pub normals: Vec<f32>,
    pub uv: Vec<f32>,
    pub uv2: Option<Vec<f32>>,
    pub colors: Option<Vec<u8>>,
    pub tangents: Vec<f32>,
    pub indices: Vec<i64>,
}

fn triplet<T: Copy>(v: &[T], i: usize) -> [T; 3] {
    [v[i * 3], v[i * 3 + 1], v[i * 3 + 2]]
}

fn texcoord(data: Option<&[f64]>, i: usize) -> [f32; 2] {
    data.map_or([0., 1.], |v| [v[i * 2] as f32, 1.0 - v[i * 2 + 1] as f32])
}

/// Assign the first-use order in the source winding and emit the reversed
/// winding as each index is assigned. All attributes share the same order.
pub fn shade(s: Source<'_>) -> Result<Shaded, &'static str> {
    let n = s.positions.len() / 3;
    let m = s.tris.len() / 3;
    if m == 0 || s.tris.len() != m * 3 || s.positions.len() != n * 3 {
        return Err("expected triangles and positions");
    }
    let mut remap = vec![-1i64; n];
    let mut order = Vec::with_capacity(n.min(3 * m));
    let mut indices = vec![0; 3 * m];
    let mut used = 0usize;
    for (tri, out) in s.tris.chunks_exact(3).zip(indices.chunks_exact_mut(3)) {
        for j in 0..3 {
            let v = usize::try_from(tri[j]).map_err(|_| "triangle index outside positions")?;
            let slot = remap.get_mut(v).ok_or("triangle index outside positions")?;
            if *slot < 0 {
                *slot = order.len() as i64;
                order.push(v);
                used = used.max(v + 1);
            }
            out[2 - j] = *slot;
        }
    }
    drop(remap);
    if s.normals.is_some_and(|a| a.len() / 3 < used)
        || s.colors.is_some_and(|a| a.len() / 4 < used)
        || [s.uv, s.uv2, s.tangent_uv]
            .into_iter()
            .flatten()
            .any(|a| a.len() / 2 < used)
    {
        return Err("missing vertex attribute");
    }
    let generated;
    let source_normals = match s.normals {
        Some(a) => a,
        None => {
            generated = normals(
                used,
                m,
                |i| triplet(s.positions, i),
                |i| triplet(s.tris, i).map(|k| k as usize),
            );
            &generated
        }
    };
    let count = order.len();
    let mut positions = Vec::with_capacity(count * 3);
    let mut nn = Vec::with_capacity(count * 3);
    let mut uv = Vec::with_capacity(count * 2);
    for &i in &order {
        positions.extend(triplet(s.positions, i).map(|x| x as f32));
        nn.extend(triplet(source_normals, i).map(|x| x as f32));
        uv.extend(texcoord(s.uv, i));
    }
    // Shading reads the rounded float32 positions/normals but flips UVs in
    // float64. Stored texture coordinates above are flipped in float32.
    let texture = s.tangent_uv.or(s.uv);
    let tg = tangents(
        count,
        m,
        |i| triplet(&positions, i).map(f64::from),
        |i| {
            texture.map_or([0., 1.], |v| {
                let j = 2 * order[i];
                [v[j], 1.0 - v[j + 1]]
            })
        },
        |i| triplet(&nn, i).map(f64::from),
        |i| triplet(&indices, i).map(|j| j as usize),
        |x| x as f32,
    );
    let uv2 = s
        .uv2
        .map(|v| order.iter().flat_map(|&i| texcoord(Some(v), i)).collect());
    let colors = s.colors.map(|v| {
        order
            .iter()
            .flat_map(|&i| v[i * 4..i * 4 + 4].iter().copied())
            .collect()
    });
    Ok(Shaded {
        positions,
        normals: nn,
        uv,
        uv2,
        colors,
        tangents: tg,
        indices,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn triangle() -> Source<'static> {
        Source {
            positions: &[0., 0., 0., 1., 0., 0., 0., 1., 0.],
            tris: &[2, 0, 1],
            normals: None,
            uv: None,
            uv2: None,
            tangent_uv: None,
            colors: None,
        }
    }

    #[test]
    fn stable_winding_and_channels() {
        let a = shade(Source {
            colors: Some(&[1, 0, 0, 0, 2, 0, 0, 0, 3, 0, 0, 0]),
            uv2: Some(&[0., 0., 1., 1., 0., 1.]),
            ..triangle()
        })
        .unwrap();
        assert_eq!(a.indices, [2, 1, 0]);
        assert_eq!(a.positions, [0., 1., 0., 0., 0., 0., 1., 0., 0.]);
        assert_eq!(a.normals, [0., 0., 1.].repeat(3));
        assert_eq!(a.uv, [0., 1.].repeat(3));
        assert_eq!(a.uv2.unwrap(), [0., 0., 0., 1., 1., 0.]);
        assert_eq!(a.colors.unwrap(), [3, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0]);
        assert_eq!(a.tangents, [1., 0., 0., 1.].repeat(3));
    }
    #[test]
    fn bad_indices_and_short_channels() {
        assert!(shade(Source {
            tris: &[3, 0, 1],
            ..triangle()
        })
        .is_err());
        assert!(shade(Source {
            tris: &[0, -1, 0],
            ..triangle()
        })
        .is_err());
        assert!(shade(Source {
            tangent_uv: Some(&[0., 0.]),
            ..triangle()
        })
        .is_err());
    }
}
