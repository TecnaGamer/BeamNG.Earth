//! Local PMTiles v3 archives. Only metadata, directories and requested tile ranges are read.
use crate::Result;
use flate2::read::GzDecoder;
use std::collections::VecDeque;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

pub fn zoom_start(z: u8) -> u64 {
    ((1u64 << (2 * z)) - 1) / 3
}

pub fn tile_id(z: u8, x: u32, y: u32) -> u64 {
    let (mut x, mut y) = (u64::from(x), u64::from(y));
    let mut s = (1 << z) >> 1;
    let mut d = zoom_start(z);
    while s > 0 {
        let rx = u64::from(x & s != 0);
        let ry = u64::from(y & s != 0);
        d += s * s * ((3 * rx) ^ ry);
        if ry == 0 {
            if rx == 1 {
                x = (s - 1).wrapping_sub(x);
                y = (s - 1).wrapping_sub(y);
            }
            std::mem::swap(&mut x, &mut y);
        }
        s /= 2;
    }
    d
}

pub fn hilbert_xy(z: u8, mut d: u64) -> (u32, u32) {
    let (mut x, mut y) = (0, 0);
    for i in 0..z {
        let s = 1 << i;
        let rx = ((d >> 1) & 1) as u32;
        let ry = ((d ^ u64::from(rx)) & 1) as u32;
        if ry == 0 {
            if rx == 1 {
                (x, y) = (s - 1 - x, s - 1 - y);
            }
            std::mem::swap(&mut x, &mut y);
        }
        x += s * rx;
        y += s * ry;
        d >>= 2;
    }
    (x, y)
}

fn varint(bytes: &mut &[u8]) -> Result<u64> {
    let mut value = 0;
    for shift in (0..64).step_by(7) {
        let (&byte, rest) = bytes.split_first().ok_or("short PMTiles varint")?;
        *bytes = rest;
        if shift == 63 && byte > 1 {
            break;
        }
        value |= u64::from(byte & 127) << shift;
        if byte < 128 {
            return Ok(value);
        }
    }
    Err("PMTiles varint overflow".into())
}

#[derive(Clone, Copy)]
pub struct Entry {
    pub id: u64,
    pub run: u64,
    offset: u64,
    len: u64,
}

fn directory(mut raw: &[u8]) -> Result<Vec<Entry>> {
    const MAX_ENTRIES: usize = 1 << 20;
    let n = usize::try_from(varint(&mut raw)?)?;
    if n > MAX_ENTRIES || n > raw.len() / 4 {
        return Err("PMTiles directory entry count exceeds limit or data".into());
    }
    let mut entries = vec![
        Entry {
            id: 0,
            run: 0,
            offset: 0,
            len: 0
        };
        n
    ];
    let mut id: u64 = 0;
    for e in &mut entries {
        id = id
            .checked_add(varint(&mut raw)?)
            .ok_or("PMTiles tile id overflow")?;
        e.id = id;
    }
    for e in &mut entries {
        e.run = varint(&mut raw)?;
    }
    for e in &mut entries {
        e.len = varint(&mut raw)?;
        if e.len == 0 {
            return Err("empty PMTiles directory entry".into());
        }
    }
    let mut next = 0;
    for e in &mut entries {
        let offset = varint(&mut raw)?;
        e.offset = if offset == 0 { next } else { offset - 1 };
        next = e
            .offset
            .checked_add(e.len)
            .ok_or("PMTiles offset overflow")?;
    }
    if !raw.is_empty()
        || entries
            .windows(2)
            .any(|es| es[0].id >= es[1].id || es[0].run > es[1].id - es[0].id)
    {
        return Err("invalid PMTiles directory".into());
    }
    Ok(entries)
}

fn unpack(bytes: Vec<u8>, codec: u8, limit: u64) -> Result<Vec<u8>> {
    let mut result = Vec::new();
    match codec {
        0 | 1 => result = bytes,
        2 => {
            GzDecoder::new(bytes.as_slice())
                .take(limit + 1)
                .read_to_end(&mut result)?;
        }
        _ => return Err(format!("unsupported PMTiles compression {codec}").into()),
    }
    if result.len() as u64 > limit {
        return Err("PMTiles entry exceeds decoded size limit".into());
    }
    Ok(result)
}

type DirCache = VecDeque<((u64, u64), Vec<Entry>)>;

pub struct Archive {
    file: File,
    leaves: (u64, u64),
    data: (u64, u64),
    internal_codec: u8,
    tile_codec: u8,
    pub tile_type: u8,
    root: Vec<Entry>,
    recent: DirCache,
}

fn range(file: &mut File, section: (u64, u64), off: u64, len: u64, limit: u64) -> Result<Vec<u8>> {
    if off > section.1 || len > section.1 - off || len > limit {
        return Err("PMTiles range exceeds bounds".into());
    }
    file.seek(SeekFrom::Start(
        section.0.checked_add(off).ok_or("PMTiles range overflow")?,
    ))?;
    let mut out = vec![0; usize::try_from(len)?];
    file.read_exact(&mut out)?;
    Ok(out)
}

fn lookup(entries: &[Entry], id: u64) -> Option<Entry> {
    let i = entries.partition_point(|e| e.id <= id);
    let e = *entries.get(i.checked_sub(1)?)?;
    (e.run == 0 || id - e.id < e.run).then_some(e)
}

const DIR_LIMIT: u64 = 64 << 20;
const TILE_LIMIT: u64 = 8 << 20;

impl Archive {
    pub fn open(path: &Path) -> Result<Self> {
        let mut file = File::open(path)?;
        let size = file.metadata()?.len();
        let mut h = [0; 127];
        file.read_exact(&mut h)?;
        if &h[..8] != b"PMTiles\x03" {
            return Err("expected PMTiles v3".into());
        }
        let u64_at = |i| u64::from_le_bytes(h[i..i + 8].try_into().unwrap());
        let section = |i| -> Result<(u64, u64)> {
            let (off, len) = (u64_at(i), u64_at(i + 8));
            if off > size || len > size - off {
                return Err("PMTiles section exceeds file".into());
            }
            Ok((off, len))
        };
        let root = section(8)?;
        let leaves = section(40)?;
        let data = section(56)?;
        let internal_codec = h[97];
        let tile_codec = h[98];
        let tile_type = h[99];
        let root = directory(&unpack(
            range(&mut file, root, 0, root.1, DIR_LIMIT)?,
            internal_codec,
            DIR_LIMIT,
        )?)?;
        Ok(Self {
            file,
            leaves,
            data,
            internal_codec,
            tile_codec,
            tile_type,
            root,
            recent: VecDeque::new(),
        })
    }

    fn leaf(&mut self, e: Entry) -> Result<&[Entry]> {
        let key = (e.offset, e.len);
        if let Some(i) = self.recent.iter().position(|(k, _)| *k == key) {
            let cached = self.recent.remove(i).unwrap();
            self.recent.push_front(cached);
        } else {
            let bytes = range(&mut self.file, self.leaves, e.offset, e.len, DIR_LIMIT)?;
            let entries = directory(&unpack(bytes, self.internal_codec, DIR_LIMIT)?)?;
            self.recent.push_front((key, entries));
            self.recent.truncate(8);
        }
        Ok(&self.recent[0].1)
    }

    pub fn entry(&mut self, id: u64) -> Result<Option<Entry>> {
        let mut current = lookup(&self.root, id);
        for _ in 0..4 {
            match current {
                Some(e) if e.run == 0 => current = lookup(self.leaf(e)?, id),
                _ => return Ok(current),
            }
        }
        Err("PMTiles directory nesting exceeds four".into())
    }

    pub fn scan(
        &mut self,
        start: u64,
        end: u64,
        mut visit: impl FnMut(&mut Self, Entry) -> Result<()>,
    ) -> Result<()> {
        self.scan_directory(self.root.clone(), start, end, 0, &mut visit)
    }

    fn scan_directory(
        &mut self,
        entries: Vec<Entry>,
        start: u64,
        end: u64,
        depth: u8,
        visit: &mut impl FnMut(&mut Self, Entry) -> Result<()>,
    ) -> Result<()> {
        if depth > 4 {
            return Err("PMTiles directory nesting exceeds four".into());
        }
        for (i, &e) in entries.iter().enumerate() {
            if e.id >= end {
                break;
            }
            if e.run == 0 {
                let limit = entries.get(i + 1).map_or(end, |next| end.min(next.id));
                if start < limit {
                    let leaf = self.leaf(e)?.to_vec();
                    self.scan_directory(leaf, start.max(e.id), limit, depth + 1, visit)?;
                }
            } else {
                let lo = e.id.max(start);
                let hi = e.id.saturating_add(e.run).min(end);
                if lo < hi {
                    visit(
                        self,
                        Entry {
                            id: lo,
                            run: hi - lo,
                            ..e
                        },
                    )?;
                }
            }
        }
        Ok(())
    }

    pub fn payload_key(e: Entry) -> (u64, u64) {
        (e.offset, e.len)
    }

    pub fn payload(&mut self, e: Entry) -> Result<Vec<u8>> {
        let bytes = range(&mut self.file, self.data, e.offset, e.len, TILE_LIMIT)?;
        unpack(bytes, self.tile_codec, TILE_LIMIT)
    }
}

#[cfg(test)]
pub(crate) mod fixture {
    use super::*;
    use std::io::Write;

    fn vint(out: &mut Vec<u8>, mut n: u64) {
        while n >= 128 {
            out.push(n as u8 | 128);
            n >>= 7;
        }
        out.push(n as u8);
    }

    pub fn write(path: &Path, tile_type: u8, mut entries: Vec<(u64, u64, Vec<u8>)>) -> Result<()> {
        entries.sort_by_key(|e| e.0);
        let mut dir = Vec::new();
        vint(&mut dir, entries.len() as u64);
        let mut prev = 0;
        for &(id, _, _) in &entries {
            vint(&mut dir, id - prev);
            prev = id;
        }
        for &(_, run, _) in &entries {
            vint(&mut dir, run);
        }
        for (_, _, bytes) in &entries {
            vint(&mut dir, bytes.len() as u64);
        }
        for i in 0..entries.len() {
            vint(&mut dir, u64::from(i == 0));
        }
        let (dir, leaves, internal_codec) = if tile_type == 0 {
            let gzip = |bytes: &[u8]| -> Result<Vec<u8>> {
                let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
                gz.write_all(bytes)?;
                Ok(gz.finish()?)
            };
            let leaf = gzip(&dir)?;
            let mut root = Vec::new();
            for n in [1, entries[0].0, 0, leaf.len() as u64, 1] {
                vint(&mut root, n);
            }
            (gzip(&root)?, leaf, 2)
        } else {
            (dir, Vec::new(), 1)
        };
        let mut header = [0; 127];
        header[..8].copy_from_slice(b"PMTiles\x03");
        let mut put = |off, value: u64| {
            header[off..off + 8].copy_from_slice(&value.to_le_bytes());
        };
        put(8, 127);
        put(16, dir.len() as u64);
        put(40, 127 + dir.len() as u64);
        put(48, leaves.len() as u64);
        put(56, 127 + dir.len() as u64 + leaves.len() as u64);
        put(64, entries.iter().map(|e| e.2.len() as u64).sum());
        header[97..102].copy_from_slice(&[internal_codec, 1, tile_type, 12, 12]);
        let mut file = File::create(path)?;
        file.write_all(&header)?;
        file.write_all(&dir)?;
        file.write_all(&leaves)?;
        for (_, _, bytes) in entries {
            file.write_all(&bytes)?;
        }
        Ok(())
    }

    #[test]
    fn hilbert_mapping_round_trip() {
        for z in 0..=7 {
            for d in 0..1 << (2 * z) {
                let (x, y) = hilbert_xy(z, d);
                assert_eq!(tile_id(z, x, y), zoom_start(z) + d);
            }
        }
    }
}
