//! TSShape records are little-endian, surrounded by MessagePack metadata.
//! Mesh bodies arrive in detail order but are written in object order.
use crate::cdaewrite::{number, uint, vector};

pub struct Mesh<'a> {
    pub data: &'a [u8],
    pub low: [f32; 3],
    pub high: [f32; 3],
    pub triangles: usize,
    /// Offset in `data` and vertex count of its second UV vector.
    pub uv2_span: Option<(usize, usize)>,
}

pub struct Shape<'a> {
    pub object_names: Vec<String>,
    pub slots: Vec<Option<usize>>,
    pub levels: Vec<Vec<Mesh<'a>>>,
    pub collisions: Vec<Mesh<'a>>,
    pub collision_only: bool,
    pub sizes: Vec<f64>,
    pub materials: Vec<String>,
}

fn text(out: &mut Vec<u8>, name: &str) -> Result<(), &'static str> {
    let len = u32::try_from(name.len()).map_err(|_| "name too long")?;
    match len {
        0..=31 => out.push(0xa0 | len as u8),
        32..=255 => out.extend([0xd9, len as u8]),
        256..=65535 => {
            out.push(0xda);
            out.extend((len as u16).to_be_bytes());
        }
        _ => {
            out.push(0xdb);
            out.extend(len.to_be_bytes());
        }
    }
    out.extend_from_slice(name.as_bytes());
    Ok(())
}

pub fn header(
    names: &[String],
    version: u32,
    info: &str,
    packed: bool,
    len: usize,
) -> Result<Vec<u8>, &'static str> {
    let mut h = Vec::with_capacity(256);
    h.extend(version.to_le_bytes());
    h.extend([0; 4]);
    h.push(0x84);
    text(&mut h, "info")?;
    text(&mut h, info)?;
    text(&mut h, "compression")?;
    h.push(if packed { 0xc3 } else { 0xc2 });
    text(&mut h, "bodysize")?;
    uint(&mut h, u32::try_from(len).map_err(|_| "shape too large")?);
    text(&mut h, "objectNames")?;
    match names.len() {
        0..=15 => h.push(0x90 | names.len() as u8),
        16..=65535 => {
            h.push(0xdc);
            h.extend((names.len() as u16).to_be_bytes());
        }
        n => {
            h.push(0xdd);
            h.extend((n as u32).to_be_bytes());
        }
    }
    for name in names {
        text(&mut h, name)?;
    }
    let len = u32::try_from(h.len() - 8).map_err(|_| "shape header too large")?;
    h[4..8].copy_from_slice(&len.to_le_bytes());
    Ok(h)
}

fn words(out: &mut Vec<u8>, values: &[i32]) {
    for v in values {
        out.extend(v.to_le_bytes());
    }
}

fn count(meshes: &[Mesh<'_>]) -> Result<i32, &'static str> {
    meshes
        .iter()
        .try_fold(0i32, |sum, m| {
            sum.checked_add(i32::try_from(m.triangles).ok()?)
        })
        .ok_or("too many triangles")
}

/// The body, and the offset in it and vertex count of each second UV vector.
pub fn body(shape: &Shape<'_>) -> Result<(Vec<u8>, Vec<(usize, usize)>), &'static str> {
    let mut sizes = shape.sizes.clone();
    if sizes.is_empty() || shape.levels.len() != sizes.len() || sizes.iter().any(|s| !s.is_finite())
    {
        return Err("invalid shape details");
    }
    let top = *sizes.last().unwrap() as f32;
    let smallest = sizes.len() - 1;
    let mut counts = shape
        .levels
        .iter()
        .map(|v| count(v))
        .collect::<Result<Vec<_>, _>>()?;
    let collision = shape.collision_only || !shape.collisions.is_empty();
    if collision {
        sizes.push(-1.);
        if shape.collision_only {
            counts.insert(0, 0);
        } else {
            counts.push(count(&shape.collisions)?);
        }
    }
    let n = shape.object_names.len();
    let d = sizes.len();
    if n == 0
        || n > u32::MAX as usize / 24
        || d > u32::MAX as usize / 52
        || n.checked_mul(d) != Some(shape.slots.len())
        || shape.slots.len() > i32::MAX as usize
    {
        return Err("invalid shape slots");
    }
    let meshes: Vec<_> = shape
        .levels
        .iter()
        .flatten()
        .chain(&shape.collisions)
        .collect();
    let mut low = [f32::INFINITY; 3];
    let mut high = [f32::NEG_INFINITY; 3];
    let mut capacity = 512 + 36 * n + 52 * d + shape.slots.len();
    for mesh in &meshes {
        for i in 0..3 {
            if !mesh.low[i].is_finite() || !mesh.high[i].is_finite() {
                return Err("non-finite mesh bounds");
            }
            low[i] = low[i].min(mesh.low[i]);
            high[i] = high[i].max(mesh.high[i]);
        }
        capacity = capacity
            .checked_add(mesh.data.len())
            .ok_or("shape too large")?;
    }
    let mut out = Vec::new();
    out.try_reserve_exact(capacity)
        .map_err(|_| "shape too large")?;
    let half: [f32; 3] = std::array::from_fn(|i| (high[i] - low[i]) * 0.5);
    let radius = (half[0] * half[0] + half[1] * half[1] + half[2] * half[2]).sqrt();
    number(&mut out, top)?;
    uint(&mut out, smallest as u32);
    number(&mut out, radius)?;
    number(&mut out, radius)?;
    out.push(0x93);
    for i in 0..3 {
        number(&mut out, (low[i] + high[i]) * 0.5)?;
    }
    out.push(0x96);
    for x in low.into_iter().chain(high) {
        number(&mut out, x)?;
    }

    vector(&mut out, 1, 20);
    words(&mut out, &[0, -1, 0, -1, -1]);
    vector(&mut out, n, 24);
    for i in 0..n {
        let next = if i + 1 < n { (i + 1) as i32 } else { -1 };
        words(&mut out, &[i as i32, d as i32, (i * d) as i32, 0, next, -1]);
    }
    for x in [0, 0, 1, n as i32] {
        vector(&mut out, 1, 4);
        words(&mut out, &[x]);
    }
    vector(&mut out, 1, 8);
    words(&mut out, &[0, 0x7fff0000]); // identity Quat16
    vector(&mut out, 1, 12);
    words(&mut out, &[0; 3]);
    for width in [8, 12, 4, 12, 12, 8, 12, 8] {
        vector(&mut out, 0, width);
    }
    vector(&mut out, n, 12);
    for _ in 0..n {
        words(&mut out, &[1f32.to_bits() as i32, 0, 0]);
    }
    vector(&mut out, 0, 8); // triggers
    vector(&mut out, d, 52);
    let error = (-1f32).to_bits() as i32;
    for (i, &size) in sizes.iter().enumerate() {
        words(
            &mut out,
            &[
                (n + i) as i32,
                0,
                i as i32,
                (size as f32).to_bits() as i32,
                error,
                error,
                counts[i],
                0,
                0,
                0,
                0,
                0,
                0,
            ],
        );
    }
    uint(&mut out, (n + d) as u32);
    for name in &shape.object_names {
        text(&mut out, name)?;
    }
    for size in &shape.sizes {
        let value = size.trunc();
        let name = if value == 0.0 {
            "detail0".to_owned()
        } else {
            format!("detail{value:.0}")
        };
        text(&mut out, &name)?;
    }
    if collision {
        text(&mut out, "Collision-1")?;
    }
    uint(&mut out, shape.slots.len() as u32);
    let mut spans = Vec::new();
    for slot in &shape.slots {
        match slot {
            Some(i) => {
                let mesh = meshes.get(*i).ok_or("missing mesh")?;
                spans.extend(mesh.uv2_span.map(|(at, n)| (out.len() + at, n)));
                out.extend_from_slice(mesh.data);
            }
            None => out.push(4),
        }
    }
    out.push(0); // sequences
    uint(&mut out, shape.materials.len() as u32);
    for name in &shape.materials {
        text(&mut out, name)?;
        out.extend([3, 0]); // S and T wrap, reflectance map
        uint(&mut out, u32::MAX);
        uint(&mut out, u32::MAX);
        out.extend([1, 1]);
    }
    Ok((out, spans))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn counts_and_header_lengths() {
        for n in [1, 15, 16, 256] {
            let names = vec!["üb".to_string(); n];
            let bytes = header(&names, 1234, "test", true, 65536).unwrap();
            assert_eq!(
                u32::from_le_bytes(bytes[4..8].try_into().unwrap()) as usize,
                bytes.len() - 8
            );
            assert_eq!(&bytes[bytes.len() - 4..], &[0xa3, 195, 188, 98]);
        }
    }
    #[test]
    fn reject_mismatched_slots() {
        let mut s = Shape {
            object_names: vec!["tile".into()],
            slots: vec![],
            levels: vec![vec![Mesh {
                data: b"mesh",
                low: [0.; 3],
                high: [1.; 3],
                triangles: 2,
                uv2_span: Some((1, 3)),
            }]],
            collisions: vec![],
            collision_only: false,
            sizes: vec![2.0],
            materials: vec![],
        };
        assert!(body(&s).is_err());
        s.slots.push(Some(1));
        assert!(body(&s).is_err());
        s.slots[0] = Some(0);
        let (bytes, spans) = body(&s).unwrap();
        assert!(bytes.ends_with(b"mesh\0\0"));
        assert_eq!(spans, [(bytes.len() - 5, 3)]);
    }
}
