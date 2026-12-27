//! Raw O3I container layer. Chunk combinations and stream semantics belong to tile.
use crate::{
    bytes::Reader,
    digest::{crc32, sha256},
    error::{Code, Result},
};
pub const MAX_OBJECT: usize = 64 << 20;

#[derive(Debug)]
pub struct Object<'a> {
    pub minor: u16,
    pub root: [u8; 32],
    pub chunks: Vec<Chunk<'a>>,
}
#[derive(Debug)]
pub struct Chunk<'a> {
    pub tag: [u8; 4],
    pub flags: u16,
    pub level: u8,
    pub x: i32,
    pub y: i32,
    pub raw: u64,
    pub offset: usize,
    pub stored_crc: u32,
    pub digest: [u8; 16],
    pub codec: u8,
    pub dictionary: u8,
    pub payload: Option<&'a [u8]>,
}

pub fn read<'a>(bytes: &'a [u8], expected: &[u8; 32]) -> Result<Object<'a>> {
    use Code::*;
    if bytes.len() > MAX_OBJECT {
        return Err(Length.at(24));
    }
    let (header, body) = bytes.split_at_checked(64).ok_or(Truncated.at(0))?;
    let mut h = Reader::new(header);
    if h.take(8)? != b"\x89O3I\r\n\x1a\n" {
        return Err(Magic.at(0));
    }
    if h.u16()? != 0 {
        return Err(Version.at(8));
    }
    let minor = h.u16()?;
    if h.u32()? != 0 {
        return Err(HeaderFlags.at(12));
    }
    let count = h.u32()? as usize;
    let crc = h.u32()?;
    if h.u64()? != bytes.len() as u64 {
        return Err(Length.at(24));
    }
    let claimed = h.array::<32>()?;
    let size = count.checked_mul(64).ok_or(Table.at(16))?;
    let table = body.get(..size).ok_or(Table.at(16))?;
    // The object cap implies count < 2^24.
    if crc32(&[
        header.get(..20).ok_or(Truncated.at(0))?,
        header.get(24..).ok_or(Truncated.at(24))?,
        table,
    ]) != crc
    {
        return Err(HeaderCrc.at(20));
    }
    let mut chunks = Vec::new();
    chunks
        .try_reserve_exact(count)
        .map_err(|_| Allocation.at(16))?;
    let mut root = crate::digest::Root::default();
    let mut entries = Reader::new(table);
    let mut end = 64usize.checked_add(size).ok_or(Table.at(16))?;
    let mut prev = None;
    while entries.remaining() != 0 {
        let pos = 64usize
            .checked_add(entries.position())
            .ok_or(Table.at(16))?;
        let entry = entries.array::<64>()?;
        root.add(entry);
        let mut r = Reader::new(&entry);
        let tag = r.array::<4>()?;
        let err = |code: Code| crate::error::Error {
            chunk: tag,
            ..code.at(pos)
        };
        let flags = r.u16()?;
        let codec = r.u8()?;
        let dictionary = r.u8()?;
        let level = r.u8()?;
        if r.array::<3>()? != [0; 3] {
            return Err(err(Reserved));
        }
        if flags > 1 {
            return Err(err(ChunkFlags));
        }
        let x = r.i32()?;
        let y = r.i32()?;
        let stored_crc = r.u32()?;
        let start = usize::try_from(r.u64()?).map_err(|_| err(Offset))?;
        let stored = usize::try_from(r.u64()?).map_err(|_| err(Offset))?;
        let raw = r.u64()?;
        let digest = r.array()?;
        let gap = bytes.get(end..start).ok_or(err(Offset))?;
        if start % 8 != 0 || gap.len() >= 8 {
            return Err(err(Offset));
        }
        if gap.iter().any(|&b| b != 0) {
            return Err(err(Padding));
        }
        end = start.checked_add(stored).ok_or(err(Offset))?;
        let data = bytes.get(start..end).ok_or(err(Offset))?;
        let key = (level, y, x, tag);
        if prev.is_some_and(|p| p >= key) {
            return Err(err(Order));
        }
        prev = Some(key);
        let payload = if matches!(
            &tag,
            b"FACD" | b"BSHL" | b"FMAT" | b"GEO2" | b"GMAT" | b"HGRD"
        ) {
            Some(data)
        } else {
            if flags == 1 {
                return Err(err(Critical));
            }
            (&tag == b"IDS ").then_some(data)
        };
        chunks.push(Chunk {
            tag,
            flags,
            level,
            x,
            y,
            raw,
            offset: start,
            stored_crc,
            digest,
            codec,
            dictionary,
            payload,
        });
    }
    if end != bytes.len() {
        return Err(Trailing.at(end));
    }
    let root = root.finish();
    if root != claimed {
        return Err(Root.at(32));
    }
    if &root != expected {
        return Err(Index.at(32));
    }
    // Validate bodies only after the table and index agree, in JS reader order.
    for chunk in &mut chunks {
        // IDS is ancillary. Never expose unchecked bytes, and never let
        // damage to this body discard an otherwise usable tile.
        if &chunk.tag == b"IDS " {
            chunk.payload = chunk.payload.filter(|data| {
                chunk.codec == 0
                    && chunk.dictionary == 0
                    && chunk.raw == data.len() as u64
                    && crc32(&[data]) == chunk.stored_crc
                    && sha256(data).starts_with(&chunk.digest)
            });
            continue;
        }
        let Some(data) = chunk.payload else { continue };
        let err = |code: Code| crate::error::Error {
            chunk: chunk.tag,
            ..code.at(chunk.offset)
        };
        if crc32(&[data]) != chunk.stored_crc {
            return Err(err(StoredCrc));
        }
        if chunk.codec != 0 || chunk.dictionary != 0 {
            return Err(err(Codec));
        }
        if chunk.raw != data.len() as u64 {
            return Err(err(RawLength));
        }
        if !sha256(data).starts_with(&chunk.digest) {
            return Err(err(Digest));
        }
    }
    Ok(Object {
        minor,
        root,
        chunks,
    })
}

/// Harness record, produced only after the entire container validates.
pub fn fingerprint(bytes: &[u8], expected: &[u8; 32]) -> Result<[u8; 68]> {
    let obj = read(bytes, expected)?;
    let mut out = [0; 68];
    out[..32].copy_from_slice(&obj.root);
    out[32..36].copy_from_slice(&crc32(&[bytes]).to_le_bytes());
    out[36..].copy_from_slice(&sha256(bytes));
    Ok(out)
}
