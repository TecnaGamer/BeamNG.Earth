//! TIFF block planning and sampling without an interpreter or image codecs.
use std::collections::{HashMap, HashSet};

#[derive(Clone, Copy, Debug)]
pub struct Layout {
    pub width: usize,
    pub height: usize,
    pub tw: usize,
    pub th: usize,
    pub nx: usize,
    pub count: usize,
}

impl Layout {
    pub fn new(width: usize, height: usize, tw: usize, th: usize) -> Option<Self> {
        if tw == 0 || th == 0 {
            return None;
        }
        let nx = width.div_ceil(tw);
        let count = nx.checked_mul(height.div_ceil(th))?;
        Some(Self {
            width,
            height,
            tw,
            th,
            nx,
            count,
        })
    }

    #[inline]
    fn valid(&self, x: f64, y: f64, linear: bool) -> bool {
        let edge = usize::from(linear);
        x >= 0.
            && y >= 0.
            && x < self.width.saturating_sub(edge) as f64
            && y < self.height.saturating_sub(edge) as f64
    }

    /// Plan only the touched blocks. Add the neighbours at block seams;
    /// the same block often contains all four bilinear corners.
    pub fn needed(&self, xs: &[f64], ys: &[f64], linear: bool) -> Vec<usize> {
        let mut ids = Vec::new();
        // Keep the scratch space bounded for sparse samples of huge mosaics.
        let mut seen = vec![false; self.count.min(65536)];
        let mut extra = HashSet::new();
        let mut add = |id| {
            let first = match seen.get_mut(id) {
                Some(slot) => !std::mem::replace(slot, true),
                None => extra.insert(id),
            };
            if first {
                ids.push(id);
            }
        };
        for (&x, &y) in xs.iter().zip(ys) {
            if !self.valid(x, y, linear) {
                continue;
            }
            let (c, r) = (x as usize, y as usize);
            let id = r / self.th * self.nx + c / self.tw;
            add(id);
            if linear {
                let right = c % self.tw == self.tw - 1;
                if right {
                    add(id + 1);
                }
                if r % self.th == self.th - 1 {
                    add(id + self.nx);
                    if right {
                        add(id + self.nx + 1);
                    }
                }
            }
        }
        ids.sort_unstable();
        ids
    }

    /// One pass over points, without per-corner index arrays, a dense
    /// float tile stack, or one whole-point mask per block.
    pub fn sample<T: Pixel>(
        &self,
        xs: &[f64],
        ys: &[f64],
        linear: bool,
        nodata: Option<f32>,
        tiles: &Tiles<'_, T>,
    ) -> (Vec<f32>, Vec<bool>) {
        let mut out = vec![0.; xs.len()];
        let mut ok = vec![false; xs.len()];
        for (k, (&x, &y)) in xs.iter().zip(ys).enumerate() {
            if !self.valid(x, y, linear) {
                continue;
            }
            let (c, r) = (x as usize, y as usize);
            let id = r / self.th * self.nx + c / self.tw;
            let (u, v) = (c % self.tw, r % self.th);
            let Some(tile) = tiles.get(id) else { continue };
            let a = tile.get(u, v);
            if Some(a) == nodata {
                continue;
            }
            let value = if linear {
                let (b, d, e) = if u + 1 < self.tw && v + 1 < self.th {
                    (
                        tile.get(u + 1, v),
                        tile.get(u, v + 1),
                        tile.get(u + 1, v + 1),
                    )
                } else {
                    let point = |i: usize, j: usize| {
                        tiles
                            .get(j / self.th * self.nx + i / self.tw)
                            .map_or(f32::NAN, |block| block.get(i % self.tw, j % self.th))
                    };
                    (point(c + 1, r), point(c, r + 1), point(c + 1, r + 1))
                };
                // Even a zero-weight missing corner invalidates a sample.
                if Some(b) == nodata || Some(d) == nodata || Some(e) == nodata {
                    continue;
                }
                let fu = (x - c as f64) as f32;
                let fv = (y - r as f64) as f32;
                // Keep NumPy's float32 expression order, including its rounding.
                (a * (1. - fu) + b * fu) * (1. - fv) + (d * (1. - fu) + e * fu) * fv
            } else {
                a
            };
            if value.is_finite() {
                out[k] = value;
                ok[k] = true;
            }
        }
        (out, ok)
    }
}

/// Convert only sampled pixels, even for a sparse grid of points in
/// enormous integer or double-precision source tiles.
pub trait Pixel: Copy {
    fn to_f32(self) -> f32;
}
macro_rules! pixels {
    ($($ty:ty),+) => {$(impl Pixel for $ty {
        fn to_f32(self) -> f32 { self as f32 }
    })+}
}
pixels!(u8, i8, u16, i16, u32, i32, u64, i64, f32, f64);

/// Cached edge blocks can be cropped to the actual image extent.
#[derive(Clone, Copy)]
pub struct Tile<'a, T> {
    pub width: usize,
    pub data: &'a [T],
}

impl<T: Pixel> Tile<'_, T> {
    #[inline]
    fn get(&self, x: usize, y: usize) -> f32 {
        if x >= self.width || y >= self.data.len() / self.width {
            return f32::NAN;
        }
        self.data[y * self.width + x].to_f32()
    }
}

pub enum Tiles<'a, T> {
    Dense(Vec<Option<Tile<'a, T>>>),
    Sparse(HashMap<usize, Tile<'a, T>>),
}

impl<'a, T: Copy> Tiles<'a, T> {
    pub fn from_iter(
        count: usize,
        pairs: impl ExactSizeIterator<Item = (usize, Tile<'a, T>)>,
    ) -> Self {
        if count > 4096 && count > pairs.len().saturating_mul(4) {
            return Self::Sparse(pairs.collect());
        }
        let mut tiles = vec![None; count];
        for (id, tile) in pairs {
            if let Some(slot) = tiles.get_mut(id) {
                *slot = Some(tile);
            }
        }
        Self::Dense(tiles)
    }

    #[inline]
    fn get(&self, id: usize) -> Option<Tile<'a, T>> {
        match self {
            Self::Dense(v) => v.get(id).copied().flatten(),
            Self::Sparse(map) => map.get(&id).copied(),
        }
    }
}

pub type Part = (usize, i64, i64);
pub type Run = (i64, i64, Vec<Part>);

/// Stable offset ordering, including ties. Store each part's offset relative
/// to the read so callers never have to re-index lazy TIFF tables.
pub fn groups(mut blocks: Vec<Part>, gap: i64) -> Vec<Run> {
    blocks.retain(|&(_, off, n)| off > 0 && n > 0);
    blocks.sort_by_key(|&(_, off, _)| off);
    let mut runs: Vec<Run> = Vec::new();
    for (id, off, n) in blocks {
        let end = off.saturating_add(n);
        if let Some((base, limit, parts)) = runs.last_mut() {
            if off - *limit <= gap {
                *limit = (*limit).max(end);
                parts.push((id, off - *base, n));
                continue;
            }
        }
        runs.push((off, end, vec![(id, 0, n)]));
    }
    runs
}

/// A PackBits command is consumed whole, even when the last command
/// extends beyond the requested output length.
pub fn packbits(data: &[u8], size: usize) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(size.min(data.len()));
    let mut i = 0;
    while i < data.len() && out.len() < size {
        let code = data[i] as usize;
        i += 1;
        if code < 128 {
            let end = (i + code + 1).min(data.len());
            out.extend_from_slice(&data[i..end]);
            i = end;
        } else if code > 128 {
            out.resize(out.len() + 257 - code, *data.get(i)?);
            i += 1;
        }
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sparse_cropped_seams_and_nodata() {
        let g = Layout::new(3, 3, 2, 2).unwrap();
        let t = Tiles::from_iter(
            g.count,
            [
                (
                    0,
                    Tile {
                        width: 2,
                        data: &[0., 1., 3., 4.],
                    },
                ),
                (
                    1,
                    Tile {
                        width: 1,
                        data: &[2., 5.],
                    },
                ),
                (
                    2,
                    Tile {
                        width: 2,
                        data: &[6., 7.],
                    },
                ),
                (
                    3,
                    Tile {
                        width: 1,
                        data: &[8.],
                    },
                ),
            ]
            .into_iter(),
        );
        let x = [1.5, 1., 0.5, 2., f64::NAN];
        let y = [1.5, 0., 0.5, 2., 1.];
        assert_eq!(g.needed(&x, &y, true), [0, 1, 2, 3]);
        assert_eq!(
            g.sample(&x, &y, true, None, &t),
            (
                vec![6., 1., 2., 0., 0.],
                vec![true, true, true, false, false]
            )
        );
        assert_eq!(
            g.sample(&x, &y, true, Some(5.), &t).1,
            [false, false, true, false, false]
        );
        assert_eq!(g.sample(&x, &y, false, None, &t).0, [4., 1., 0., 8., 0.]);
    }
    #[test]
    fn sparse_mosaic() {
        let g = Layout::new(1_000_000, 4, 1, 1).unwrap();
        let x = [990_002., 990_001., 990_000., -1.];
        let y = [2.; 4];
        let t = Tiles::from_iter(
            g.count,
            [(
                2_990_001,
                Tile {
                    width: 1,
                    data: &[7.],
                },
            )]
            .into_iter(),
        );
        assert_eq!(g.needed(&x, &y, false), [2_990_000, 2_990_001, 2_990_002]);
        assert_eq!(g.sample(&x, &y, false, None, &t).0, [0., 7., 0., 0.]);
        assert_eq!(g.sample(&x, &y, true, None, &t).1, [false; 4]);
    }
    #[test]
    fn ordered_runs_with_overlap_ties_and_missing_data() {
        let runs = groups(
            vec![
                (2, 7, 1),
                (1, 7, 8),
                (3, 1, 6),
                (4, 18, 2),
                (5, 21, 2),
                (6, 0, 1),
                (7, 9, 0),
            ],
            1,
        );
        assert_eq!(
            runs,
            [
                (1, 15, vec![(3, 0, 6), (2, 6, 1), (1, 6, 8)]),
                (18, 23, vec![(4, 0, 2), (5, 3, 2)])
            ]
        );
    }
    #[test]
    fn packbits_commands_and_incomplete_data() {
        assert_eq!(packbits(b"\x02abc\x80\xfez", 6).unwrap(), b"abczzz");
        assert_eq!(packbits(b"\xff", 1), None);
        assert_eq!(packbits(b"\x03xy", 4).unwrap(), b"xy");
        assert_eq!(packbits(b"\x81a", 1).unwrap().len(), 128);
    }
}

/// A minimal classic TIFF header for one Pillow/libtiff decode. All strip
/// offsets are absolute in the temporary image, after the variable-size
/// fields. The compressed strips themselves need no intermediate buffer.
pub struct StripLayout {
    pub big_endian: bool,
    pub width: u32,
    pub rows: u32,
    pub bits: u16,
    pub bands: u16,
    pub format: u16,
    pub compression: u16,
    pub predictor: u16,
}

impl StripLayout {
    pub fn header(&self, counts: &[u32], last: u32) -> Option<(Vec<u8>, u32)> {
        let n = counts.len();
        let h = self
            .rows
            .checked_mul(u32::try_from(n.checked_sub(1)?).ok()?)?
            .checked_add(last)?;
        let nb = self.bands as usize;
        if !matches!(nb, 1 | 3 | 4) {
            return None;
        }
        let short = |n: u16| {
            if self.big_endian {
                n.to_be_bytes()
            } else {
                n.to_le_bytes()
            }
        };
        let long = |n: u32| {
            if self.big_endian {
                n.to_be_bytes()
            } else {
                n.to_le_bytes()
            }
        };
        let mut fields = vec![
            (256u16, 4u16, vec![self.width]),
            (257, 4, vec![h]),
            (258, 3, vec![self.bits as u32; nb]),
            (259, 3, vec![self.compression as u32]),
            (262, 3, vec![if nb > 1 { 2 } else { 1 }]),
            (273, 4, vec![0; n]),
            (277, 3, vec![nb as u32]),
            (278, 4, vec![if n > 1 { self.rows } else { last }]),
            (279, 4, counts.to_vec()),
            (284, 3, vec![1]),
            (317, 3, vec![self.predictor as u32]),
            (339, 3, vec![self.format as u32; nb]),
        ];
        if nb == 4 {
            fields.push((338, 3, vec![2]));
        } // Unassociated alpha.
        let base = 8 + 2 + fields.len() * 12 + 4;
        let size = |typ: u16, len: usize| if typ == 3 { 2 * len } else { 4 * len };
        let extra = fields
            .iter()
            .map(|(_, typ, vals)| size(*typ, vals.len()))
            .filter(|&n| n > 4)
            .sum::<usize>();
        let mut off = u32::try_from(base + extra).ok()?;
        let mut head = Vec::with_capacity(base + extra);
        head.extend_from_slice(if self.big_endian { b"MM" } else { b"II" });
        head.extend_from_slice(&short(42));
        head.extend_from_slice(&long(8));
        head.extend_from_slice(&short(fields.len() as u16));
        let mut tail = Vec::with_capacity(extra);
        for (tag, typ, mut values) in fields {
            if tag == 273 {
                for (o, &n) in values.iter_mut().zip(counts) {
                    *o = off;
                    off = off.checked_add(n)?;
                }
            }
            head.extend_from_slice(&short(tag));
            head.extend_from_slice(&short(typ));
            head.extend_from_slice(&long(values.len() as u32));
            let bytes = size(typ, values.len());
            let dest = if bytes > 4 {
                head.extend_from_slice(&long((base + tail.len()) as u32));
                &mut tail
            } else {
                &mut head
            };
            for v in values {
                if typ == 3 {
                    dest.extend_from_slice(&short(v as u16));
                } else {
                    dest.extend_from_slice(&long(v));
                }
            }
            if bytes < 4 {
                dest.resize(dest.len() + 4 - bytes, 0);
            }
        }
        head.extend_from_slice(&long(0));
        head.extend_from_slice(&tail);
        Some((head, h))
    }
}

#[test]
fn strip_header_offsets_and_bounds() {
    let mut layout = StripLayout {
        big_endian: false,
        width: 4,
        rows: 3,
        bits: 32,
        bands: 1,
        format: 3,
        compression: 5,
        predictor: 2,
    };
    let (head, height) = layout.header(&[13, 17], 2).unwrap();
    assert_eq!(&head[..8], b"II*\x00\x08\x00\x00\x00");
    assert_eq!(height, 5);
    let pos = 8 + 2 + 12 * 12 + 4;
    assert_eq!(head[pos..pos + 4], (head.len() as u32).to_le_bytes());
    assert_eq!(
        head[pos + 4..pos + 8],
        (head.len() as u32 + 13).to_le_bytes()
    );
    assert!(layout.header(&[u32::MAX], 2).is_none());
    layout.big_endian = true;
    layout.bands = 4;
    let (head, height) = layout.header(&[100], 2).unwrap();
    assert_eq!(&head[..8], b"MM\x00*\x00\x00\x00\x08");
    assert_eq!(height, 2);
}

/// Visit table pieces in ascending order and only once per query. Unlike
/// a full boolean mask for each piece, this never rescans all indices.
pub fn pieces(indices: &[i64], per: i64) -> std::collections::BTreeMap<i64, Vec<(usize, usize)>> {
    let mut map = std::collections::BTreeMap::new();
    for (dest, &i) in indices.iter().enumerate() {
        map.entry(i.div_euclid(per))
            .or_insert_with(Vec::new)
            .push((dest, i.rem_euclid(per) as usize));
    }
    map
}

/// The decoder may batch full strips. Only the image's final strip may
/// have fewer rows, in which case it is decoded and padded separately.
pub fn batch_positions(group: &[Part], height: usize, rows: usize) -> Vec<usize> {
    let full = height / rows;
    group
        .iter()
        .enumerate()
        .filter_map(|(k, &(id, _, _))| (id < full).then_some(k))
        .collect()
}

#[test]
fn grouped_table_queries_and_short_last_strip() {
    let buckets = pieces(&[6, 3, 3, 12, 0], 4);
    assert_eq!(buckets.keys().copied().collect::<Vec<_>>(), [0, 1, 3]);
    assert_eq!(buckets[&0], [(1, 3), (2, 3), (4, 0)]);
    let parts = [(2, 0, 5), (0, 5, 8), (1, 13, 8)];
    assert_eq!(batch_positions(&parts, 8, 3), [1, 2]);
    assert_eq!(batch_positions(&parts, 9, 3), [0, 1, 2]);
}
