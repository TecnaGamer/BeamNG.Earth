//! Standard CDAE mesh. MessagePack scalars are big-endian, while raw engine
//! vectors and indexed primitives are little-endian.
pub struct Mesh<'a> {
    pub vertices: &'a [f32],
    pub normals: &'a [f32],
    pub uv: &'a [f32],
    pub uv2: Option<&'a [f32]>,
    pub tangents: &'a [f32],
    pub colors: Option<&'a [u8]>,
    pub indices: &'a [i64],
    pub materials: &'a [i64],
}

pub struct Body {
    pub bytes: Vec<u8>,
    pub low: [f32; 3],
    pub high: [f32; 3],
}

fn uint(out: &mut Vec<u8>, x: u32) {
    match x {
        0..=127 => out.push(x as u8),
        128..=255 => out.extend([0xcc, x as u8]),
        256..=65535 => {
            out.push(0xcd);
            out.extend((x as u16).to_be_bytes());
        }
        _ => {
            out.push(0xce);
            out.extend(x.to_be_bytes());
        }
    }
}

fn number(out: &mut Vec<u8>, x: f32) -> Result<(), &'static str> {
    if !x.is_finite() {
        return Err("non-finite mesh bounds");
    }
    // The engine encodes integral float32s in the open signed 32-bit range as integers.
    if x.abs() >= 2147483648.0 || x.trunc() != x {
        out.push(0xca);
        out.extend(x.to_be_bytes());
    } else {
        let n = x as i32;
        match n {
            0.. => uint(out, n as u32),
            -32..=-1 => out.push(n as u8),
            -128..=-33 => out.extend([0xd0, n as u8]),
            -32768..=-129 => {
                out.push(0xd1);
                out.extend((n as i16).to_be_bytes());
            }
            _ => {
                out.push(0xd2);
                out.extend(n.to_be_bytes());
            }
        }
    }
    Ok(())
}

fn vector(out: &mut Vec<u8>, count: usize, size: u8) {
    // Counts are bounded by the vertex and triangle limits in encode.
    uint(out, count as u32);
    out.push(size);
    let len = count as u32 * size as u32;
    match len {
        0..=255 => out.extend([0xc4, len as u8]),
        256..=65535 => {
            out.push(0xc5);
            out.extend((len as u16).to_be_bytes());
        }
        _ => {
            out.push(0xc6);
            out.extend(len.to_be_bytes());
        }
    }
}

fn floats(out: &mut Vec<u8>, a: &[f32], width: usize) {
    vector(out, a.len() / width, (4 * width) as u8);
    for x in a {
        out.extend(x.to_le_bytes());
    }
}

const RANGE: &str = "standard mesh exceeds the 16-bit vertex range or references a missing vertex";

pub fn encode(m: Mesh<'_>, nmat: usize, limit: usize) -> Result<Body, &'static str> {
    let nv = m.vertices.len() / 3;
    let nt = m.materials.len();
    if nv == 0 || nv > limit.min(65535) || nt == 0 || nt > u32::MAX as usize / 12 {
        return Err(RANGE);
    }
    if m.vertices.len() != nv * 3
        || m.normals.len() != nv * 3
        || m.uv.len() != nv * 2
        || m.uv2.is_some_and(|x| x.len() != nv * 2)
        || m.tangents.len() != nv * 4
        || m.colors.is_some_and(|x| x.len() != nv * 4)
        || m.indices.len() != nt * 3
    {
        return Err("inconsistent mesh vector sizes");
    }
    let mut low = [f32::INFINITY; 3];
    let mut high = [f32::NEG_INFINITY; 3];
    for v in m.vertices.chunks_exact(3) {
        for j in 0..3 {
            let x = v[j];
            if !x.is_finite() {
                return Err("non-finite mesh bounds");
            }
            // Last equal element wins, including signed zero.
            if x <= low[j] {
                low[j] = x;
            }
            if x >= high[j] {
                high[j] = x;
            }
        }
    }
    let center: [f32; 3] = std::array::from_fn(|i| (low[i] + high[i]) * 0.5);
    let mut radius2 = 0.0f32;
    for v in m.vertices.chunks_exact(3) {
        let x = v[0] - center[0];
        let y = v[1] - center[1];
        let z = v[2] - center[2];
        radius2 = radius2.max(x * x + y * y + z * z);
    }

    // The stable material sort happens before splitting. Each occupied
    // material contributes exactly one run, even in a split mesh.
    let mut primitives = Vec::new();
    let mut start = 0;
    while start < nt {
        let k = m.materials[start];
        if !(0..=0x0fff_ffff).contains(&k)
            || k as usize >= nmat
            || (start > 0 && k < m.materials[start - 1])
        {
            return Err("mesh materials must be sorted and in range");
        }
        let mut end = start + 1;
        while end < nt && m.materials[end] == k {
            end += 1;
        }
        for field in [
            (start * 3) as u32,
            ((end - start) * 3) as u32,
            0x2000_0000 | k as u32,
        ] {
            primitives.extend(field.to_le_bytes());
        }
        start = end;
    }

    let uv2 = m.uv2.unwrap_or_default();
    let colors = m.colors.unwrap_or_default();
    let mut out = Vec::with_capacity(
        192 + 48 * nv + 4 * uv2.len() + colors.len() + primitives.len() + 12 * nt,
    );
    out.extend([0, 1, 1, 0xff, 0x96]); // standard, frames, matFrames, parent, bounds
    for x in low.into_iter().chain(high) {
        number(&mut out, x)?;
    }
    out.push(0x93);
    for x in center {
        number(&mut out, x)?;
    }
    number(&mut out, radius2.sqrt())?;
    floats(&mut out, m.vertices, 3);
    floats(&mut out, m.uv, 2);
    floats(&mut out, uv2, 2);
    vector(&mut out, colors.len() / 4, 4);
    out.extend_from_slice(colors);
    floats(&mut out, m.normals, 3);
    vector(&mut out, 0, 1); // encodedNormals
    vector(&mut out, primitives.len() / 12, 12);
    out.extend_from_slice(&primitives);
    vector(&mut out, m.indices.len(), 4);
    for &idx in m.indices {
        if idx < 0 || idx as usize >= nv {
            return Err(RANGE);
        }
        out.extend((idx as u32).to_le_bytes());
    }
    floats(&mut out, m.tangents, 4);
    uint(&mut out, nv as u32);
    out.push(0); // mesh flags
    Ok(Body {
        bytes: out,
        low,
        high,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scalar_boundaries() {
        let mut v = vec![];
        for x in [-0., -32., -33., -129., 127., 128., 256., 0.5] {
            number(&mut v, x).unwrap();
        }
        assert_eq!(
            v,
            [0, 224, 208, 223, 209, 255, 127, 127, 204, 128, 205, 1, 0, 202, 63, 0, 0, 0]
        );
        assert!(number(&mut v, f32::INFINITY).is_err());
    }
    fn sample() -> Mesh<'static> {
        Mesh {
            vertices: &[0., 1., 0., 1., 0., -0.],
            normals: &[0.; 6],
            uv: &[0.; 4],
            uv2: None,
            colors: None,
            tangents: &[0.; 8],
            indices: &[0, 0, 1, 1, 0, 0],
            materials: &[0, 2],
        }
    }
    #[test]
    fn signed_zero_and_sparse_materials() {
        let b = encode(sample(), 3, 2).unwrap();
        assert_eq!(b.low[2].to_bits(), (-0.0f32).to_bits());
        assert_eq!(b.high[2].to_bits(), (-0.0f32).to_bits());
        let runs = [0u32, 3, 0x20000000, 3, 3, 0x20000002]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect::<Vec<_>>();
        assert!(b.bytes.windows(24).any(|p| p == runs));
    }
    #[test]
    fn reject_invalid_vectors() {
        assert!(encode(sample(), 2, 2).is_err());
        assert!(encode(sample(), 3, 1).is_err());
        assert!(encode(
            Mesh {
                indices: &[0, 0, -1, 0, 0, 0],
                ..sample()
            },
            3,
            2
        )
        .is_err());
        assert!(encode(
            Mesh {
                materials: &[2, 0],
                ..sample()
            },
            3,
            2
        )
        .is_err());
        assert!(encode(
            Mesh {
                uv2: Some(&[0.]),
                ..sample()
            },
            3,
            2
        )
        .is_err());
    }
}
