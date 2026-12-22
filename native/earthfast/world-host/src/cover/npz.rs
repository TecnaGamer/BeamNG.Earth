//! Read only the small, seekable NumPy archives written by mapdata._store.
//! The central directory must describe every local record in order. There
//! are no comments, data descriptors, paths, extra members or pickle data.
use flate2::{Decompress, FlushDecompress, Status};
use serde_json::Value;

pub(super) const MAX_FILE: usize = 512 * 1024;
const SIDE: usize = 266;
const HEADER: usize = 1024;
const JSON_CHARS: usize = 8192;

pub(super) enum Entry {
    Missing,
    Data {
        width: usize,
        height: usize,
        pixels: Vec<u8>,
        meta: Value,
    },
}

fn take<'a>(input: &mut &'a [u8], n: usize) -> Option<&'a [u8]> {
    let (part, rest) = input.split_at_checked(n)?;
    *input = rest;
    Some(part)
}

fn short(b: &[u8], i: usize) -> Option<usize> {
    Some(u16::from_le_bytes(b.get(i..i + 2)?.try_into().ok()?) as usize)
}

fn word(b: &[u8], i: usize) -> Option<u32> {
    Some(u32::from_le_bytes(b.get(i..i + 4)?.try_into().ok()?))
}

// numpy.savez and mapdata._savez_deflated force ZIP64 in the local
// header even for tiny arrays. Only the two size fields can be extended.
fn sizes(header: &[u8], extra: &[u8]) -> Option<(usize, usize)> {
    let packed = word(header, 0)?;
    let plain = word(header, 4)?;
    match (packed, plain) {
        (u32::MAX, u32::MAX) if extra.len() == 20 && extra.starts_with(&[1, 0, 16, 0]) => {
            let len = |b: &[u8]| usize::try_from(u64::from_le_bytes(b.try_into().ok()?)).ok();
            Some((len(&extra[12..])?, len(&extra[4..12])?))
        }
        _ if extra.is_empty() => Some((packed as usize, plain as usize)),
        _ => None,
    }
}

fn inflate(method: usize, src: &[u8], size: usize) -> Option<Vec<u8>> {
    if size > SIDE * SIDE + HEADER {
        return None;
    }
    match method {
        0 if src.len() == size => Some(src.to_vec()),
        8 => {
            let mut decoder = Decompress::new(false);
            // One spare byte allows the decoder to consume the end marker.
            let mut out = vec![0; size + 1];
            let status = decoder
                .decompress(src, &mut out, FlushDecompress::Finish)
                .ok()?;
            if status != Status::StreamEnd
                || decoder.total_in() != src.len() as u64
                || decoder.total_out() != size as u64
            {
                return None;
            }
            out.truncate(size);
            Some(out)
        }
        _ => None,
    }
}

fn member<'a>(
    directory: &mut &'a [u8],
    records: &mut &'a [u8],
    offset: usize,
) -> Option<(&'a [u8], Vec<u8>)> {
    let central = take(directory, 46)?;
    let local = take(records, 30)?;
    if !central.starts_with(b"PK\x01\x02")
        || !local.starts_with(b"PK\x03\x04")
        || central[6..20] != local[4..18] // version, flags, method, time, CRC
        || !matches!(short(local, 4)?, 10 | 20 | 45)
        || short(local, 6)? != 0
        || word(central, 32)? != 0 // comment length and disk number
        || word(central, 42)? as usize != offset
    {
        return None;
    }
    let name = take(directory, short(central, 28)?)?;
    let extra = take(directory, short(central, 30)?)?;
    let local_name = take(records, short(local, 26)?)?;
    let local_extra = take(records, short(local, 28)?)?;
    let (compressed, original) = sizes(&central[20..28], extra)?;
    let method = short(local, 8)?;
    if name != local_name
        || (!local_extra.is_empty() || !extra.is_empty()) && short(local, 4)? != 45
        || method == 8 && short(local, 4)? < 20
        || sizes(&local[18..26], local_extra)? != (compressed, original)
    {
        return None;
    }
    let body = inflate(method, take(records, compressed)?, original)?;
    (crc32fast::hash(&body) == word(local, 14)?).then_some((name, body))
}

// NumPy's canonical v1 and v2 headers are sorted Python literals, padded
// before the final newline. Match the entire grammar used by these arrays.
fn array(mut b: &[u8]) -> Option<(&str, &str, &[u8])> {
    let magic = take(&mut b, 8)?;
    let (n, start) = match magic {
        b"\x93NUMPY\x01\x00" => (short(take(&mut b, 2)?, 0)?, 10),
        b"\x93NUMPY\x02\x00" => (word(take(&mut b, 4)?, 0)? as usize, 12),
        _ => return None,
    };
    if n > HEADER - start || !(start + n).is_multiple_of(16) {
        return None;
    }
    let header = std::str::from_utf8(take(&mut b, n)?)
        .ok()?
        .strip_suffix('\n')?
        .trim_end_matches(' ')
        .strip_prefix("{'descr': '")?
        .strip_suffix("), }")?;
    let (dtype, shape) = header.split_once("', 'fortran_order': False, 'shape': (")?;
    Some((dtype, shape, b))
}

fn positive(s: &str, max: usize) -> Option<usize> {
    if s.starts_with('0') || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let n = s.parse::<usize>().ok()?;
    (n <= max).then_some(n)
}

fn scalar(dtype: &str, shape: &str, bytes: &[u8]) -> Option<Value> {
    let len = positive(dtype.strip_prefix("<U")?, JSON_CHARS)?;
    if !shape.is_empty() || bytes.len() != 4 * len {
        return None;
    }
    let mut text = String::with_capacity(len);
    for &word in bytes.as_chunks::<4>().0 {
        text.push(char::from_u32(u32::from_le_bytes(word))?);
    }
    // WorldCover JSON is a flat record with optional string arrays.
    // Count field separators outside strings before serde_json collapses
    // duplicate keys, including keys spelled with different escapes.
    let mut chars = text.bytes();
    let (mut quoted, mut fields, mut depth) = (false, 0usize, 0usize);
    while let Some(c) = chars.next() {
        match c {
            b'\\' if quoted => {
                chars.next()?;
            }
            b'"' => quoted = !quoted,
            b':' if !quoted => fields += 1,
            b'{' | b'[' if !quoted => {
                depth += 1;
                if depth > 2 || c == b'{' && depth != 1 {
                    return None;
                }
            }
            b'}' | b']' if !quoted => depth = depth.checked_sub(1)?,
            _ => {}
        }
    }
    let value: Value = serde_json::from_str(&text).ok()?;
    match &value {
        Value::Null => Some(value),
        Value::Object(obj) if obj.len() == fields => Some(value),
        _ => None,
    }
}

pub(super) fn decode(bytes: &[u8]) -> Option<Entry> {
    if bytes.len() > MAX_FILE {
        return None;
    }
    let (contents, end) = bytes.split_at_checked(bytes.len().checked_sub(22)?)?;
    let count = short(end, 10)?;
    if !end.starts_with(b"PK\x05\x06")
        || word(end, 4)? != 0
        || !matches!(count, 2 | 3)
        || short(end, 8)? != count
        || short(end, 20)? != 0
    {
        return None;
    }
    let start = word(end, 16)? as usize;
    let (mut records, mut directory) = contents.split_at_checked(start)?;
    if directory.len() != word(end, 12)? as usize {
        return None;
    }

    let (mut provenance, mut missing) = (false, false);
    let (mut data, mut meta) = (None, None);
    for _ in 0..count {
        let offset = start - records.len();
        let (name, body) = member(&mut directory, &mut records, offset)?;
        let (dtype, shape, payload) = array(&body)?;
        match name {
            b"provenance.npy" if !provenance => {
                scalar(dtype, shape, payload)?;
                provenance = true;
            }
            b"missing.npy" if !missing && count == 2 => {
                if dtype != "|b1" || !shape.is_empty() || payload != [1] {
                    return None;
                }
                missing = true;
            }
            b"meta.npy" if meta.is_none() => {
                let value = scalar(dtype, shape, payload)?;
                if !value.is_object() {
                    return None;
                }
                meta = Some(value);
            }
            b"data.npy" if data.is_none() && dtype == "|u1" => {
                let (h, w) = shape.split_once(", ")?;
                let (height, width) = (positive(h, SIDE)?, positive(w, SIDE)?);
                if payload.len() != height * width {
                    return None;
                }
                data = Some((width, height, payload.to_vec()));
            }
            _ => return None,
        }
    }
    if !provenance || !records.is_empty() || !directory.is_empty() {
        return None;
    }
    if missing {
        return Some(Entry::Missing);
    }
    let (width, height, pixels) = data?;
    Some(Entry::Data {
        width,
        height,
        pixels,
        meta: meta?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn npy(dtype: &str, shape: &str, data: &[u8], v2: bool) -> Vec<u8> {
        let dict = format!("{{'descr': '{dtype}', 'fortran_order': False, 'shape': ({shape}), }}");
        let mut out = if v2 {
            b"\x93NUMPY\x02\x00\x74\0\0\0".to_vec()
        } else {
            b"\x93NUMPY\x01\x00\x76\0".to_vec()
        };
        out.extend(dict.bytes());
        out.resize(127, b' ');
        out.push(b'\n');
        out.extend(data);
        out
    }

    fn json(s: &str) -> Vec<u8> {
        let data: Vec<_> = s.chars().flat_map(|c| (c as u32).to_le_bytes()).collect();
        npy(&format!("<U{}", data.len() / 4), "", &data, false)
    }

    fn archive(entries: &[(&str, &[u8])], deflate: bool) -> Vec<u8> {
        let mut out = Vec::new();
        let mut directory = Vec::new();
        for &(name, bytes) in entries {
            let body = if deflate {
                let mut writer =
                    flate2::write::DeflateEncoder::new(Vec::new(), flate2::Compression::fast());
                writer.write_all(bytes).unwrap();
                writer.finish().unwrap()
            } else {
                bytes.to_vec()
            };
            let mut local = [0u8; 30];
            local[..4].copy_from_slice(b"PK\x03\x04");
            local[4] = if deflate { 45 } else { 20 };
            local[8] = if deflate { 8 } else { 0 };
            local[14..18].copy_from_slice(&crc32fast::hash(bytes).to_le_bytes());
            local[18..22].copy_from_slice(&(body.len() as u32).to_le_bytes());
            local[22..26].copy_from_slice(&(bytes.len() as u32).to_le_bytes());
            local[26] = name.len() as u8;
            let mut central = [0u8; 46];
            central[..4].copy_from_slice(b"PK\x01\x02");
            central[6..30].copy_from_slice(&local[4..28]);
            central[42..].copy_from_slice(&(out.len() as u32).to_le_bytes());
            directory.extend(central);
            directory.extend(name.bytes());
            if deflate {
                local[18..26].fill(255);
                local[28] = 20;
            }
            out.extend(local);
            out.extend(name.bytes());
            if deflate {
                out.extend([1, 0, 16, 0]);
                out.extend((bytes.len() as u64).to_le_bytes());
                out.extend((body.len() as u64).to_le_bytes());
            }
            out.extend(body);
        }
        let mut end = [0u8; 22];
        end[..4].copy_from_slice(b"PK\x05\x06");
        end[8] = entries.len() as u8;
        end[10] = entries.len() as u8;
        end[12..16].copy_from_slice(&(directory.len() as u32).to_le_bytes());
        end[16..20].copy_from_slice(&(out.len() as u32).to_le_bytes());
        out.extend(directory);
        out.extend(end);
        out
    }

    #[test]
    fn real_cache_path_is_read_once_per_job_and_corruption_is_a_miss() {
        use crate::cover::{Sampler, STEP};
        use std::fs;
        let root = std::env::temp_dir().join(format!("earth-cover-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let folder = root.join("mapdata/v2/worldcover/v200-2021/landcover/14/8192");
        fs::create_dir_all(&folder).unwrap();
        let file = folder.join("8191.npz");
        let data = npy("|u1", "264, 264", &vec![60; 264 * 264], false);
        let meta = json(
            &serde_json::json!({"files":["N00E000"],"crs":"EPSG:4326",
            "x0":0.,"y0":90.-(90.*12000.-264.)/12000.,"dx":STEP,"dy":STEP,"nodata":0})
            .to_string(),
        );
        let bytes = archive(
            &[
                ("data.npy", &data),
                ("meta.npy", &meta),
                ("provenance.npy", &json("null")),
            ],
            true,
        );
        fs::write(&file, &bytes).unwrap();
        let mut first = Sampler::new(&root);
        assert_eq!(first.sample(0.01, 0.01), 60);
        assert!(first.complete());
        fs::write(&file, &bytes[..bytes.len() - 1]).unwrap();
        assert_eq!(first.sample(0.01, 0.01), 60);
        let mut second = Sampler::new(&root);
        assert_eq!(second.sample(0.01, 0.01), 0);
        assert!(!second.complete());
        fs::write(&file, &bytes).unwrap();
        assert_eq!(second.sample(0.01, 0.01), 0);
        assert_eq!(Sampler::new(&root).sample(0.01, 0.01), 60);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn stored_and_forced_zip64_round_trip() {
        let data = npy("|u1", "2, 3", &[10, 0, 20, 50, 80, 30], true);
        let meta = json(r#"{"files":["a:b"],"dx":0.5}"#);
        let provenance = json(r#"{"name":"© ESA"}"#);
        for compressed in [false, true] {
            let bytes = archive(
                &[
                    ("data.npy", &data),
                    ("meta.npy", &meta),
                    ("provenance.npy", &provenance),
                ],
                compressed,
            );
            let Some(Entry::Data {
                width,
                height,
                pixels,
                meta,
            }) = decode(&bytes)
            else {
                panic!()
            };
            assert_eq!((width, height), (3, 2));
            assert_eq!(pixels, [10, 0, 20, 50, 80, 30]);
            assert_eq!(meta["files"][0], "a:b");
            let mut damaged = bytes;
            damaged[38] ^= 1; // local ZIP64 extension or stored payload
            assert!(decode(&damaged).is_none());
        }
    }

    #[test]
    fn missing_requires_true_and_valid_provenance() {
        let flag = npy("|b1", "", &[1], false);
        let null = json("null");
        let bytes = archive(&[("missing.npy", &flag), ("provenance.npy", &null)], true);
        assert!(matches!(decode(&bytes), Some(Entry::Missing)));
        for len in 0..bytes.len() {
            assert!(decode(&bytes[..len]).is_none());
        }
        let bad = npy("|b1", "", &[0], false);
        assert!(decode(&archive(
            &[("missing.npy", &bad), ("provenance.npy", &null)],
            false
        ))
        .is_none());
        assert!(decode(&archive(
            &[("missing.npy", &flag), ("missing.npy", &flag)],
            false
        ))
        .is_none());
        assert!(decode(&vec![0; MAX_FILE + 1]).is_none());
    }

    #[test]
    fn reject_invalid_arrays_and_ambiguous_json() {
        let valid = |data: &[u8], meta: &[u8]| {
            decode(&archive(
                &[
                    ("data.npy", data),
                    ("meta.npy", meta),
                    ("provenance.npy", &json("null")),
                ],
                false,
            ))
            .is_some()
        };
        for (dtype, shape) in [
            ("|u1", "1, 267"),
            ("|u1", "1, 1"),
            ("|O", "1, 2"),
            ("|u1", "1, 2, 1"),
        ] {
            assert!(!valid(&npy(dtype, shape, &[0, 0], false), &json("{}")));
        }
        let data = npy("|u1", "1, 2", &[0, 0], false);
        for text in [r#"{"dx":1,"d\u0078":2}"#, "null", "{", "[]"] {
            assert!(!valid(&data, &json(text)));
        }
        assert!(!valid(
            &data,
            &npy("<U1", "", &0xd800u32.to_le_bytes(), false)
        ));
    }
}
