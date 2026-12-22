//! Sea raster cache payload. Five little-endian i32 header words, an
//! m-by-m i32 index and dense block slots of nine-byte pixel records.
//! The first slot is shared by all bitwise-identical dry blocks.
pub const HEAD: usize = 5;
const PIXEL: usize = 9;

pub struct Format {
    pub magic: i32,
    pub block: usize,
    pub nan: u32,
}

fn slot_bytes(b: usize) -> Option<usize> {
    b.checked_mul(b)?.checked_mul(PIXEL)
}

fn offset(m: usize) -> Option<usize> {
    m.checked_mul(m)?.checked_add(HEAD)?.checked_mul(4)
}

fn capacity(bytes: usize) -> Option<Vec<u8>> {
    let mut v = Vec::new();
    v.try_reserve_exact(bytes).ok()?;
    Some(v)
}

impl Format {
    pub fn pack(
        &self,
        n: usize,
        depth: &[u32],
        level: &[u32],
        outline: &[u8],
    ) -> Option<(Vec<u8>, usize)> {
        let b = self.block;
        if b == 0
            || b > i32::MAX as usize
            || n > i32::MAX as usize
            || n.checked_mul(n)? != depth.len()
            || depth.len() != level.len()
            || level.len() != outline.len()
        {
            return None;
        }
        let m = n.div_ceil(b);
        let start = offset(m)?;
        let slot = slot_bytes(b)?;
        let mut index = vec![0i32; m * m];
        let mut count = 1i32;
        // Pass 1: inspect only the real input pixels. Never stage a
        // padded interleaved raster or one boolean mask per field.
        for (k, id) in index.iter_mut().enumerate() {
            let y = k / m * b;
            let x = k % m * b;
            let width = b.min(n - x);
            let used = (y..(y + b).min(n)).any(|j| {
                let i = j * n + x;
                let (d, l, o) = (
                    &depth[i..i + width],
                    &level[i..i + width],
                    &outline[i..i + width],
                );
                let mut bits = 0;
                for off in 0..width {
                    bits |= d[off] | (l[off] ^ self.nan) | u32::from(o[off]);
                }
                bits != 0
            });
            if used {
                *id = count;
                count = count.checked_add(1)?;
            }
        }
        let mut bytes = capacity(start.checked_add(slot.checked_mul(count as usize)?)?)?;
        for word in [self.magic, b as i32, m as i32, count, n as i32]
            .iter()
            .chain(&index)
        {
            bytes.extend_from_slice(&word.to_le_bytes());
        }
        bytes.resize(start + slot * count as usize, 0);
        let (land, slots) = bytes[start..].split_at_mut(slot);
        for pixel in land.chunks_exact_mut(PIXEL) {
            pixel[4..8].copy_from_slice(&self.nan.to_le_bytes());
        }
        // Pass 2: write live slots in raster order directly into the
        // final allocation, padding only partial edge blocks from slot 0.
        for (k, &id) in index.iter().enumerate() {
            if id == 0 {
                continue;
            }
            let y = k / m * b;
            let x = k % m * b;
            let (h, w) = (b.min(n - y), b.min(n - x));
            let at = (id as usize - 1) * slot;
            let data = &mut slots[at..at + slot];
            if h < b || w < b {
                data.copy_from_slice(land);
            }
            for (j, row) in data.chunks_exact_mut(b * PIXEL).take(h).enumerate() {
                let i = (j + y) * n + x;
                let (d, l, o) = (&depth[i..i + w], &level[i..i + w], &outline[i..i + w]);
                for (t, record) in row[..w * PIXEL].chunks_exact_mut(PIXEL).enumerate() {
                    record[0..4].copy_from_slice(&d[t].to_le_bytes());
                    record[4..8].copy_from_slice(&l[t].to_le_bytes());
                    record[8] = o[t];
                }
            }
        }
        Some((bytes, m))
    }

    /// Check all arithmetic and bounds before exposing a memory-mapped
    /// cache entry to the existing point lookup. Only copy the small index.
    pub fn parse(&self, bytes: &[u8]) -> Result<Header, String> {
        let prefix = bytes.get(..HEAD * 4).ok_or("short raster header")?;
        let word = |i: usize| i32::from_le_bytes(prefix[4 * i..4 * i + 4].try_into().unwrap());
        let (magic, b, m, k, n) = (word(0), word(1), word(2), word(3), word(4));
        let bad = || {
            format!(
                "not a raster: {}{:#x} {b} {m} {k} {n}",
                if magic < 0 { "-" } else { "" },
                magic.unsigned_abs()
            )
        };
        if magic != self.magic
            || b <= 0
            || b as usize != self.block
            || m <= 0
            || k <= 0
            || n < 2
            || n as i64 > m as i64 * b as i64
        {
            return Err(bad());
        }
        let m = m as usize;
        let start = offset(m).ok_or_else(bad)?;
        let size = slot_bytes(self.block)
            .and_then(|slot| slot.checked_mul(k as usize))
            .and_then(|v| v.checked_add(start));
        if size != Some(bytes.len()) {
            return Err(bad());
        }
        let mut index = Vec::with_capacity(m * m);
        for raw in bytes[HEAD * 4..start].chunks_exact(4) {
            let id = i32::from_le_bytes(raw.try_into().unwrap());
            if id < 0 || id >= k {
                return Err("raster index out of range".into());
            }
            index.push(id);
        }
        Ok(Header {
            index,
            m,
            start,
            n: n as usize,
        })
    }
}

pub struct Header {
    pub index: Vec<i32>,
    pub m: usize,
    pub start: usize,
    pub n: usize,
}

pub struct Raster<'a> {
    pub index: &'a [i32],
    pub m: usize,
    pub block: usize,
    pub raw: &'a [u8],
}

impl Raster<'_> {
    fn layout(&self, field: usize) -> Option<(usize, usize)> {
        if self.block == 0 || self.index.len() != self.m.checked_mul(self.m)? {
            return None;
        }
        let width = match field {
            0 | 4 => 4,
            8 => 1,
            _ => return None,
        };
        Some((slot_bytes(self.block)?, width))
    }

    fn slot(&self, k: usize, size: usize) -> Option<&[u8]> {
        let start = usize::try_from(*self.index.get(k)?)
            .ok()?
            .checked_mul(size)?;
        self.raw.get(start..start.checked_add(size)?)
    }

    pub fn plane(&self, n: usize, field: usize) -> Option<Vec<u8>> {
        let (size, width) = self.layout(field)?;
        let b = self.block;
        if n > self.m.checked_mul(b)? {
            return None;
        }
        let mut out = capacity(n.checked_mul(n)?.checked_mul(width)?)?;
        // Decode the shared land slot once, then copy each row directly
        // for the (usually dominant) dry blocks.
        let mut land = Vec::with_capacity(size / PIXEL * width);
        for p in self.raw.get(..size)?.chunks_exact(PIXEL) {
            land.extend_from_slice(&p[field..field + width]);
        }
        for y in 0..n {
            let line = (y % b) * b;
            for x in (0..n).step_by(b) {
                let k = y / b * self.m + x / b;
                let w = (n - x).min(b);
                if self.index[k] == 0 {
                    out.extend_from_slice(&land[line * width..(line + w) * width]);
                } else {
                    let row = &self.slot(k, size)?[line * PIXEL..(line + w) * PIXEL];
                    if width == 4 {
                        for p in row.chunks_exact(PIXEL) {
                            out.extend_from_slice(&p[field..field + 4]);
                        }
                    } else {
                        out.extend(row.chunks_exact(PIXEL).map(|p| p[8]));
                    }
                }
            }
        }
        Some(out)
    }

    pub fn gather(
        &self,
        field: usize,
        points: impl ExactSizeIterator<Item = (i64, i64)>,
    ) -> Option<Vec<u8>> {
        let (size, width) = self.layout(field)?;
        let b = self.block;
        let full = i64::try_from(self.m.checked_mul(b)?).ok()?;
        // NumPy's negative indices refer to the padded block grid.
        let wrap = |v: i64| {
            (-full..full)
                .contains(&v)
                .then(|| v.rem_euclid(full) as usize)
        };
        let mut out = capacity(points.len().checked_mul(width)?)?;
        for (j, i) in points {
            let (y, x) = (wrap(j)?, wrap(i)?);
            let slot = self.slot(y / b * self.m + x / b, size)?;
            let i = ((y % b) * b + x % b) * PIXEL + field;
            out.extend_from_slice(&slot[i..i + width]);
        }
        Some(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const NAN: u32 = 0x7fc00000;
    const F: Format = Format {
        magic: 0x53424b31,
        block: 2,
        nan: NAN,
    };

    #[test]
    fn bitwise_land_and_partial_edges() {
        let mut depth = [0; 9];
        let mut level = [NAN; 9];
        depth[2] = 0x80000000;
        level[8] = NAN + 1;
        let (bytes, m) = F.pack(3, &depth, &level, &[0; 9]).unwrap();
        let h = F.parse(&bytes).unwrap();
        assert_eq!(h.index, [0, 1, 0, 2]);
        let r = Raster {
            index: &h.index,
            m,
            block: 2,
            raw: &bytes[h.start..],
        };
        assert_eq!(r.plane(3, 0).unwrap(), depth.map(u32::to_le_bytes).concat());
        assert_eq!(r.plane(3, 4).unwrap(), level.map(u32::to_le_bytes).concat());
        assert_eq!(
            r.gather(4, [(-1, -1), (2, 2)].into_iter()).unwrap(),
            [NAN, NAN + 1].map(u32::to_le_bytes).concat()
        );
    }

    #[test]
    fn reject_corrupt_index_and_overflows() {
        let (mut bytes, _) = F.pack(2, &[0; 4], &[NAN; 4], &[0; 4]).unwrap();
        let n = bytes.len();
        assert!(F.parse(&bytes[..n - 1]).is_err());
        bytes[20] = 1;
        assert_eq!(F.parse(&bytes).err().unwrap(), "raster index out of range");
        bytes[8..12].copy_from_slice(&i32::MAX.to_le_bytes());
        assert!(F.parse(&bytes).is_err());
    }

    #[test]
    fn small_rasters_write_but_cannot_be_sampled() {
        let (bytes, _) = F.pack(1, &[0], &[NAN], &[0]).unwrap();
        assert!(F.parse(&bytes).is_err());
    }
}
