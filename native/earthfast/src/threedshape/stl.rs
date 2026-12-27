//! The header can begin with "solid" even on a binary file. Check the
//! declared length before allocation. Vertex records are only byte aligned.
pub(super) enum Invalid {
    Short,
    Length,
}

pub(super) fn records(data: &[u8]) -> Result<&[u8], Invalid> {
    let header = data.get(..84).ok_or(Invalid::Short)?;
    let count = u32::from_le_bytes(header[80..84].try_into().unwrap()) as u64;
    if data.len() as u64 != 84 + 50 * count {
        return Err(Invalid::Length);
    }
    Ok(&data[84..])
}

/// Fill the caller's output directly. Nonfinite models require the host's
/// floating-point warning policy during normalization.
pub(super) fn vertices(records: &[u8], dst: &mut [f64]) -> bool {
    let mut finite = true;
    for (record, points) in records.chunks_exact(50).zip(dst.chunks_exact_mut(9)) {
        for (value, bytes) in points.iter_mut().zip(record[12..48].chunks_exact(4)) {
            *value = f32::from_le_bytes(bytes.try_into().unwrap()) as f64;
            finite &= value.is_finite();
        }
    }
    finite
}

/// STL faces do not share vertices. Compute and broadcast the face normal
/// without allocating two edge arrays or an array of reciprocals.
pub(super) fn normals(src: &[f64], dst: &mut [f64]) {
    for (v, out) in src.chunks_exact(9).zip(dst.chunks_exact_mut(9)) {
        let [x, y, z] = [v[3] - v[0], v[4] - v[1], v[5] - v[2]];
        let [a, b, c] = [v[6] - v[0], v[7] - v[1], v[8] - v[2]];
        let n = [y * c - z * b, z * a - x * c, x * b - y * a];
        let len = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
        let divisor = if len == 0.0 { 1.0 } else { len };
        let normalized = n.map(|q| q / divisor);
        for row in out.chunks_exact_mut(3) {
            row.copy_from_slice(&normalized);
        }
    }
}
