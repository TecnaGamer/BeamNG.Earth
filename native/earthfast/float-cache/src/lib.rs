//! Compressed float32 rasters for the server's disk caches (dem.py's decoded DEM mirror with BNGE_DEM_MIRROR_ZSTD=1):
//! the four bytes of every value split into four planes (the exponent bytes of neighbouring heights agree, so the
//! planes compress far better than the interleaved floats), then one zstd frame. A 512² decoded DEM tile (1 MB as an
//! .npy) packs to ~11 % and unpacks in ~3 ms; the .npy mirror was ~3.7 GB of SSD writes in a 13 km first visit
//! (2026-11-04). Lossless: f32_unpack gives back the same bits.

const MAGIC: &[u8; 4] = b"F32Z";
/// Largest supported raster, shared by direct and file-backed calls.
const MAX_SIDE: usize = 4096;
pub const MAX_VALUES: usize = MAX_SIDE * MAX_SIDE;

pub fn pack(v: &[f32], level: i32) -> Result<Vec<u8>, String> {
    let n = v.len();
    if n > MAX_VALUES {
        return Err("oversized F32Z raster".into());
    }
    let mut planes = vec![0u8; 4 * n];
    // Expose four equal-length slices to the vectorizer instead of computing
    // n, 2*n and 3*n offsets and checking their bounds for every pixel.
    let (a, rest) = planes.split_at_mut(n);
    let (b, rest) = rest.split_at_mut(n);
    let (c, d) = rest.split_at_mut(n);
    for (i, x) in v.iter().enumerate() {
        [a[i], b[i], c[i], d[i]] = x.to_le_bytes();
    }
    let body = zstd::bulk::compress(&planes, level).map_err(|e| format!("zstd: {e}"))?;
    let mut out = Vec::with_capacity(12 + body.len());
    out.extend_from_slice(MAGIC);
    out.extend_from_slice(&(n as u64).to_le_bytes());
    out.extend_from_slice(&body);
    Ok(out)
}

pub fn unpack(data: &[u8]) -> Result<Vec<f32>, String> {
    if data.len() < 12 || &data[..4] != MAGIC {
        return Err("not an F32Z raster".into());
    }
    let n = usize::try_from(u64::from_le_bytes(data[4..12].try_into().unwrap()))
        .map_err(|_| "oversized F32Z raster")?;
    // The bulk decoder allocates its destination before parsing the frame.
    if n > MAX_VALUES {
        return Err("oversized F32Z raster".into());
    }
    let size = n * 4;
    let planes = zstd::bulk::decompress(&data[12..], size).map_err(|e| format!("zstd: {e}"))?;
    if planes.len() != size {
        return Err("truncated F32Z raster".into());
    }
    let (a, rest) = planes.split_at(n);
    let (b, rest) = rest.split_at(n);
    let (c, d) = rest.split_at(n);
    Ok(a.iter()
        .zip(b)
        .zip(c)
        .zip(d)
        .map(|(((&a, &b), &c), &d)| f32::from_le_bytes([a, b, c, d]))
        .collect())
}

use std::{fs::File, io::Read, path::Path, time::UNIX_EPOCH};

/// Read a pinned decoded tile. Resolve freshness and length on the opened
/// file, since writers replace a previous entry by atomic rename. Do not
/// allocate from an untrusted count or read more than the writer can emit.
pub fn read_tile(path: &Path, side: usize, now: f64, max_age: f64) -> Option<Vec<f32>> {
    unpack(&read_encoded_tile(path, side, now, max_age)?).ok()
}

/// Take a length- and freshness-checked snapshot before decoding. The
/// caller must still use unpack to validate the header and compressed data.
pub fn read_encoded_tile(path: &Path, side: usize, now: f64, max_age: f64) -> Option<Vec<u8>> {
    if !(1..=MAX_SIDE).contains(&side) {
        return None;
    }
    let count = side * side;
    let limit = 12 + zstd::zstd_safe::compress_bound(count * 4);
    let file = File::open(path).ok()?;
    let info = file.metadata().ok()?;
    if !info.is_file() || !(12..=limit as u64).contains(&info.len()) {
        return None;
    }
    let time = match info.modified().ok()?.duration_since(UNIX_EPOCH) {
        Ok(dt) => dt.as_secs_f64(),
        Err(e) => -e.duration().as_secs_f64(),
    };
    if !now.is_finite() || !max_age.is_finite() || now - time > max_age {
        return None;
    }
    let mut data = vec![0; info.len() as usize];
    file.take(limit as u64).read_exact(&mut data).ok()?;
    if data[4..12] != (count as u64).to_le_bytes() {
        return None;
    }
    Some(data)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn direct_decoder_refuses_excessive_count_before_decompression() {
        let mut bytes = pack(&[1.], 1).unwrap();
        bytes[4..12].copy_from_slice(&(MAX_VALUES as u64 + 1).to_le_bytes());
        assert_eq!(unpack(&bytes).unwrap_err(), "oversized F32Z raster");
        assert_eq!(unpack(&pack(&[], 1).unwrap()).unwrap(), Vec::<f32>::new());
    }

    #[test]
    fn reads_only_fresh_complete_tiles_of_the_expected_size() {
        let root = std::env::temp_dir().join(format!("earth-f32z-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let file = root.join("0.f32z");
        let values = [0., -0., f32::from_bits(0x7fc00012), 129.5];
        let body = pack(&values, 1).unwrap();
        fs::write(&file, &body).unwrap();
        let now = fs::metadata(&file)
            .unwrap()
            .modified()
            .unwrap()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs_f64();
        let read = || read_tile(&file, 2, now + 60., 60.);
        assert_eq!(
            read()
                .unwrap()
                .iter()
                .map(|x| x.to_bits())
                .collect::<Vec<_>>(),
            values.map(f32::to_bits)
        );
        assert!(read_tile(&file, 2, now + 61., 60.).is_none());
        assert!(read_tile(&file, 3, now, 60.).is_none());
        assert!(read_tile(&file, usize::MAX, now, 60.).is_none());
        let mut huge = body.clone();
        huge[4..12].copy_from_slice(&u64::MAX.to_le_bytes());
        fs::write(&file, huge).unwrap();
        assert!(read().is_none());
        fs::write(&file, &body[..body.len() - 1]).unwrap();
        assert!(read().is_none());
        File::create(&file)
            .unwrap()
            .set_len(64 * 1024 * 1024)
            .unwrap();
        assert!(read().is_none());
        fs::remove_file(&file).unwrap();
        assert!(read().is_none());
        fs::remove_dir(root).unwrap();
    }
}
