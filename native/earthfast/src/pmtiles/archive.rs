//! PMTiles v3 indexes shared by map and elevation providers. Offsets in
//! directories are relative to the leaf or tile data section, respectively.
use std::io::Read;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Header {
    pub root_offset: u64,
    pub root_length: u64,
    pub metadata_offset: u64,
    pub metadata_length: u64,
    pub leaf_offset: u64,
    pub leaf_length: u64,
    pub data_offset: u64,
    pub data_length: u64,
    pub addressed_tiles: u64,
    pub tile_entries: u64,
    pub tile_contents: u64,
    pub clustered: u8,
    pub internal_compression: u8,
    pub tile_compression: u8,
    pub tile_type: u8,
    pub min_zoom: u8,
    pub max_zoom: u8,
}

impl Header {
    /// Parse a prefix only. Sections outside the prefix can be read later.
    pub fn parse(data: &[u8]) -> Result<Self, String> {
        if data.len() < 127 || !data.starts_with(b"PMTiles") {
            return Err("not a PMTiles archive".into());
        }
        if data[7] != 3 {
            return Err(format!("PMTiles version {} (3 expected)", data[7]));
        }
        let field = |i: usize| u64::from_le_bytes(data[i..i + 8].try_into().unwrap());
        let h = Self {
            root_offset: field(8),
            root_length: field(16),
            metadata_offset: field(24),
            metadata_length: field(32),
            leaf_offset: field(40),
            leaf_length: field(48),
            data_offset: field(56),
            data_length: field(64),
            addressed_tiles: field(72),
            tile_entries: field(80),
            tile_contents: field(88),
            clustered: data[96],
            internal_compression: data[97],
            tile_compression: data[98],
            tile_type: data[99],
            min_zoom: data[100],
            max_zoom: data[101],
        };
        for (offset, length) in [
            (h.root_offset, h.root_length),
            (h.metadata_offset, h.metadata_length),
            (h.leaf_offset, h.leaf_length),
            (h.data_offset, h.data_length),
        ] {
            offset
                .checked_add(length)
                .ok_or("PMTiles section overflow")?;
        }
        Ok(h)
    }

    /// Preserve the insertion order and integer values of pmt_header.
    pub fn fields(&self) -> [(&'static str, u64); 17] {
        [
            ("root_offset", self.root_offset),
            ("root_length", self.root_length),
            ("metadata_offset", self.metadata_offset),
            ("metadata_length", self.metadata_length),
            ("leaf_offset", self.leaf_offset),
            ("leaf_length", self.leaf_length),
            ("data_offset", self.data_offset),
            ("data_length", self.data_length),
            ("addressed_tiles", self.addressed_tiles),
            ("tile_entries", self.tile_entries),
            ("tile_contents", self.tile_contents),
            ("clustered", self.clustered.into()),
            ("internal_compression", self.internal_compression.into()),
            ("tile_compression", self.tile_compression.into()),
            ("tile_type", self.tile_type.into()),
            ("min_zoom", self.min_zoom.into()),
            ("max_zoom", self.max_zoom.into()),
        ]
    }

    /// Absolute half-open range, checked against its own section even
    /// when the caller has only fetched the archive prefix.
    pub fn byte_range(&self, entry: Entry) -> Option<std::ops::Range<u64>> {
        let (base, len) = if entry.run == 0 {
            (self.leaf_offset, self.leaf_length)
        } else {
            (self.data_offset, self.data_length)
        };
        let end = entry.offset.checked_add(entry.length)?;
        if end > len {
            return None;
        }
        Some(base.checked_add(entry.offset)?..base.checked_add(end)?)
    }
}

/// Unsigned little-endian base-128 integer, also used by MVT protobufs.
/// Only one payload bit remains in byte ten, including for negative int64.
pub fn varint(b: &[u8], i: &mut usize) -> Result<u64, String> {
    let mut value = 0u64;
    for shift in (0..64).step_by(7) {
        let byte = *b.get(*i).ok_or("truncated varint")?;
        *i += 1;
        if shift == 63 && byte > 1 {
            return Err("varint too long".into());
        }
        value |= u64::from(byte & 0x7f) << shift;
        if byte < 128 {
            return Ok(value);
        }
    }
    Err("varint too long".into())
}

const GZIP: &[u8] = &[0x1f, 0x8b];

/// Accept either plain bytes or a stream of gzip members.
pub fn gunzip(b: &[u8]) -> Result<Vec<u8>, String> {
    gunzip_limited(b, usize::MAX)
}

/// Apply one combined output budget to all members. At the exact limit,
/// check EOF and the final CRC without growing the destination again.
pub fn gunzip_limited(b: &[u8], limit: usize) -> Result<Vec<u8>, String> {
    if !b.starts_with(GZIP) {
        if b.len() > limit {
            return Err("plain data exceeds size limit".into());
        }
        return Ok(b.to_vec());
    }
    let mut reader = flate2::read::MultiGzDecoder::new(b);
    let mut bytes = Vec::with_capacity(b.len().saturating_mul(4).min(limit).min(1 << 20));
    let err = |e| format!("gzip: {e}");
    reader
        .by_ref()
        .take(limit as u64)
        .read_to_end(&mut bytes)
        .map_err(err)?;
    if bytes.len() == limit && reader.read(&mut [0]).map_err(err)? != 0 {
        return Err("gzip: output exceeds size limit".into());
    }
    Ok(bytes)
}

/// Tile ID at a supported zoom. As in the original Hilbert transform,
/// only the low z bits of each coordinate participate.
pub fn tile_id(z: u8, x: u64, y: u64) -> u64 {
    if z > 31 {
        return u64::MAX;
    }
    let side = 1u64 << z;
    // 1 + 4 + ... + 4^(z-1) tiles at lower zooms.
    let mut id = (side * side - 1) / 3;
    let (mut tx, mut ty) = (x, y);
    let mut s = side / 2;
    while s > 0 {
        let rx = u64::from(tx & s != 0);
        let ry = u64::from(ty & s != 0);
        id += s * s * ((3 * rx) ^ ry);
        if ry == 0 {
            if rx == 1 {
                // The next step only reads bits below s.
                tx ^= s - 1;
                ty ^= s - 1;
            }
            std::mem::swap(&mut tx, &mut ty);
        }
        s /= 2;
    }
    id
}

/// A complete Hilbert level and all lower levels fit in u64 through z31.
pub fn checked_tile_id(z: u8, x: u64, y: u64) -> Option<u64> {
    (z <= 31 && x < 1u64 << z && y < 1u64 << z).then(|| tile_id(z, x, y))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Entry {
    pub tile_id: u64,
    pub offset: u64,
    pub length: u64,
    pub run: u64,
}

impl Entry {
    pub fn location(self) -> (u64, u64, bool) {
        (self.offset, self.length, self.run == 0)
    }
}

/// A decoded directory stores one varint column each for tile ID deltas,
/// run lengths, byte lengths and offsets. No per-column scratch arrays.
pub fn parse_dir(b: &[u8]) -> Result<Vec<Entry>, String> {
    parse_entries(b, usize::MAX)
}

fn parse_entries(b: &[u8], entry_bytes: usize) -> Result<Vec<Entry>, String> {
    let mut i = 0;
    let n = usize::try_from(varint(b, &mut i)?).map_err(|_| "directory count overflow")?;
    if n > (b.len() - i) / 4 {
        return Err("directory count past its bytes".into());
    }
    if n > entry_bytes / size_of::<Entry>() {
        return Err("decoded directory exceeds memory limit".into());
    }
    let mut entries = Vec::new();
    entries
        .try_reserve_exact(n)
        .map_err(|_| "directory too large")?;
    let mut tile_id = 0u64;
    for k in 0..n {
        let delta = varint(b, &mut i)?;
        if k > 0 && delta == 0 {
            return Err("duplicate directory tile id".into());
        }
        tile_id = tile_id
            .checked_add(delta)
            .ok_or("directory tile id overflow")?;
        entries.push(Entry {
            tile_id,
            offset: 0,
            length: 0,
            run: 0,
        });
    }
    for e in &mut entries {
        e.run = varint(b, &mut i)?;
        e.tile_id
            .checked_add(e.run)
            .ok_or("directory tile run overflow")?;
    }
    for e in &mut entries {
        e.length = varint(b, &mut i)?;
    }
    let mut end = 0;
    for e in &mut entries {
        let encoded = varint(b, &mut i)?;
        e.offset = encoded.checked_sub(1).unwrap_or(end);
        end = e
            .offset
            .checked_add(e.length)
            .ok_or("directory offset overflow")?;
    }
    Ok(entries)
}

/// Entries are sorted by tile ID. A leaf pointer covers up to the next
/// entry, while a data run covers a fixed number of consecutive IDs.
pub fn find(entries: &[Entry], t: u64) -> Option<Entry> {
    let n = entries.partition_point(|e| e.tile_id <= t);
    let e = entries[n.checked_sub(1)?];
    (e.run == 0 || t - e.tile_id < e.run).then_some(e)
}

// Bound decompression independently of the archive size. A typical PMTiles
// root fits in the 16 KiB prefix and leaves contain a few thousand entries.
const DIRECTORY_BYTES: usize = 64 << 20;

fn directory(dir: &[u8]) -> Result<Vec<Entry>, String> {
    directory_limited(dir, usize::MAX)
}

/// Limit both expanded varints and the resulting table. Four single-byte
/// varints per row can expand into four u64 values.
pub fn directory_limited(dir: &[u8], entry_bytes: usize) -> Result<Vec<Entry>, String> {
    if dir.len() > DIRECTORY_BYTES && !dir.starts_with(GZIP) {
        return Err("directory exceeds size limit".into());
    }
    if dir.starts_with(GZIP) {
        parse_entries(&gunzip_limited(dir, DIRECTORY_BYTES)?, entry_bytes)
    } else {
        parse_entries(dir, entry_bytes)
    }
}

pub fn lookup(dir: &[u8], t: u64) -> Result<Option<Entry>, String> {
    Ok(find(&directory(dir)?, t))
}

/// Decode once per batch and preserve input order, including duplicates.
pub fn lookup_many(dir: &[u8], ids: &[u64]) -> Result<Vec<Option<Entry>>, String> {
    let entries = directory(dir)?;
    Ok(ids.iter().map(|&t| find(&entries, t)).collect())
}

/// Plan half-open byte ranges, retaining the original indices in each read.
/// A single tile can exceed the cap. Sorting by the index last makes ties
/// deterministic without a separate stable-sort buffer.
pub fn ranges(
    offsets: &[u64],
    lengths: &[u64],
    gap: u64,
    max_len: u64,
) -> Vec<(u64, u64, Vec<usize>)> {
    let mut order: Vec<usize> = (0..offsets.len().min(lengths.len())).collect();
    order.sort_unstable_by_key(|&i| (offsets[i], lengths[i], i));
    let mut out: Vec<(u64, u64, Vec<usize>)> = Vec::new();
    for i in order {
        let (a, b) = (offsets[i], offsets[i].saturating_add(lengths[i]));
        if let Some(last) = out.last_mut() {
            let end = last.1.max(b);
            if a <= last.1.saturating_add(gap) && end - last.0 <= max_len.max(1) {
                last.1 = end;
                last.2.push(i);
                continue;
            }
        }
        out.push((a, b, vec![i]));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn gzip(bytes: &[u8]) -> Vec<u8> {
        let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        gz.write_all(bytes).unwrap();
        gz.finish().unwrap()
    }

    #[test]
    fn header_prefix_preserves_fields_and_section_ranges() {
        let mut raw = [0u8; 127];
        raw[..8].copy_from_slice(b"PMTiles\x03");
        let values = [127u64, 100, 227, 30, 257, 72, 329, 9000, 401, 100, 81];
        for (slot, v) in raw[8..96].as_chunks_mut::<8>().0.iter_mut().zip(values) {
            slot.copy_from_slice(&v.to_le_bytes());
        }
        raw[96..102].copy_from_slice(&[1, 2, 1, 4, 13, 16]);
        let h = Header::parse(&raw).unwrap();
        let fields = h.fields();
        assert_eq!(fields[0], ("root_offset", 127));
        assert_eq!(fields[16], ("max_zoom", 16));
        assert!(fields
            .iter()
            .map(|x| x.1)
            .eq(values.into_iter().chain([1, 2, 1, 4, 13, 16])));
        let mut e = Entry {
            tile_id: 0,
            offset: 65,
            length: 7,
            run: 0,
        };
        assert_eq!(h.byte_range(e), Some(322..329));
        e.length += 1;
        assert_eq!(h.byte_range(e), None);
        e.run = 1;
        assert_eq!(h.byte_range(e), Some(394..402));
        e.offset = u64::MAX;
        assert_eq!(h.byte_range(e), None);
        assert!(Header::parse(&raw[..126]).is_err());
        raw[7] = 1;
        assert_eq!(
            Header::parse(&raw).unwrap_err(),
            "PMTiles version 1 (3 expected)"
        );
        raw[7] = 3;
        raw[56..64].fill(255);
        assert!(Header::parse(&raw).is_err());
    }

    #[test]
    fn hilbert_ids_match_reference_at_several_zooms() {
        for (z, x, y, expected) in [
            (0, 0, 0, 0),
            (1, 0, 0, 1),
            (1, 0, 1, 2),
            (1, 1, 1, 3),
            (1, 1, 0, 4),
            (5, 31, 0, 1364),
            (13, 2353, 3122, 34_534_914),
            (14, 4706, 6245, 138_139_660),
            (14, 4824, 6157, 138_129_006),
            (31, 2_147_483_647, 0, 6_148_914_691_236_517_204),
        ] {
            assert_eq!(checked_tile_id(z, x, y), Some(expected));
        }
        assert_eq!(checked_tile_id(1, 0, 2), None);
        assert_eq!(checked_tile_id(32, 0, 0), None);
        assert_eq!(tile_id(255, 0, 0), u64::MAX);
    }

    #[test]
    fn find_many_answers_tiles_runs_and_leaves() {
        // Tile 5, a contiguous run 7..=9, a leaf at 20, then tile 41.
        let dir = [4, 5, 2, 13, 21, 1, 3, 0, 1, 10, 20, 99, 10, 1, 0, 1, 1];
        for raw in [&dir[..], &gzip(&dir)] {
            let ids = [5, 6, 8, 10, 25, 4, 9, 41, 5];
            let hits = lookup_many(raw, &ids).unwrap();
            assert_eq!(
                hits.iter()
                    .copied()
                    .map(|e| e.map(Entry::location))
                    .collect::<Vec<_>>(),
                [
                    Some((0, 10, false)),
                    None,
                    Some((10, 20, false)),
                    None,
                    Some((0, 99, true)),
                    None,
                    Some((10, 20, false)),
                    Some((0, 10, false)),
                    Some((0, 10, false))
                ]
            );
            for (id, hit) in ids.into_iter().zip(hits) {
                assert_eq!(lookup(raw, id).unwrap(), hit);
            }
        }
        assert_eq!(lookup(&[0], 0).unwrap(), None);
    }

    #[test]
    fn short_columns_and_overflows_are_rejected() {
        let dir = [1, 128, 1, 128, 1, 128, 1, 128, 1];
        assert_eq!(
            parse_dir(&dir).unwrap()[0],
            Entry {
                tile_id: 128,
                offset: 127,
                length: 128,
                run: 128
            }
        );
        for i in 0..dir.len() {
            assert!(parse_dir(&dir[..i]).is_err());
        }
        let max = [255, 255, 255, 255, 255, 255, 255, 255, 255, 1];
        assert_eq!(varint(&max, &mut 0).unwrap(), u64::MAX);
        assert!(varint(&[255; 10], &mut 0).is_err());
        assert!(varint(&[128, 128, 128, 128, 128, 128, 128, 128, 128, 2], &mut 0).is_err());
        assert!(parse_dir(&max).is_err());
        // Overflow the tile ID, run end, explicit offset or contiguous end.
        for (prefix, suffix) in [
            (&[2][..], &[1, 0, 0, 1, 1, 1, 1][..]),
            (&[1], &[1, 1, 1]),
            (&[1, 0, 1, 2], &[]),
            (&[2, 1, 1, 1, 1, 1, 1], &[0]),
        ] {
            assert!(parse_dir(&[prefix, &max, suffix].concat()).is_err());
        }
    }

    #[test]
    fn gzip_members_share_one_budget_and_validate_the_trailer() {
        let mut stream = gzip(b"abcd");
        stream.extend(gzip(b"ef"));
        assert_eq!(gunzip(&stream).unwrap(), b"abcdef");
        assert_eq!(gunzip_limited(&stream, 6).unwrap(), b"abcdef");
        assert!(gunzip_limited(&stream, 5).is_err());
        assert!(gunzip_limited(b"123", 2).is_err());
        assert_eq!(gunzip_limited(b"123", 3).unwrap(), b"123");
        assert!(gunzip_limited(&gzip(b""), 0).unwrap().is_empty());
        stream.pop();
        assert!(gunzip_limited(&stream, 6).is_err());
    }

    #[test]
    fn adjacent_tiles_merge_within_the_cap() {
        let off = [100, 150, 175, 10_000, 100];
        let len = [50, 25, 25, 10, 50];
        assert_eq!(
            ranges(&off, &len, 0, 1 << 20),
            [(100, 200, vec![0, 4, 1, 2]), (10_000, 10_010, vec![3])]
        );
        let capped = ranges(&off, &len, 0, 80);
        assert_eq!(capped[0], (100, 175, vec![0, 4, 1]));
        assert_eq!(capped[1], (175, 200, vec![2]));
        assert_eq!(
            ranges(&[0, 70], &[50, 10], 20, 1 << 20),
            [(0, 80, vec![0, 1])]
        );
        assert_eq!(
            ranges(&[u64::MAX - 1], &[10], 0, 10),
            [(u64::MAX - 1, u64::MAX, vec![0])]
        );
    }
}
