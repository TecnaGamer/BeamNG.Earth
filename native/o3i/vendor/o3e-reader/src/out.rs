//! Sole O3TO layout writer. Plan all aligned arenas before allocating the blob.
use crate::{
    bytes::Reader,
    error::{Code::*, Result},
    pack::{Index, Packed},
    streams::*,
};
use std::io::Write;
pub(crate) struct Draw {
    pub owners: Vec<u32>,
    pub hi: [f64; 3],
    pub source: Vec<[f32; 3]>,
    pub error: f64,
    pub class: u8,
    pub src: usize,
    pub name: String,
    pub lo: [f64; 3],
    pub step: f64,
    pub half: bool,
    pub data: [Vec<u8>; 4],
}
impl Draw {
    pub fn geometry(class: u8, src: usize, name: String, p: Packed) -> Result<Self> {
        macro_rules! encode {
            ($a:expr) => {{
                let rows = $a;
                let mut bytes = vec_for(std::mem::size_of_val(rows.as_slice()))?;
                for x in rows.iter().flatten() {
                    bytes.extend_from_slice(&x.to_le_bytes())
                }
                bytes
            }};
        }
        let idx = match p.index {
            Index::Short(t) => encode!(t),
            Index::Long(t) => encode!(t),
        };
        Ok(Self {
            owners: Vec::new(),
            source: Vec::new(),
            hi: [0.; 3],
            error: p.error,
            class,
            src,
            name,
            lo: p.lo,
            step: p.step,
            half: false,
            data: [
                encode!(p.pos),
                encode!(p.nrm.unwrap_or_default()),
                encode!(p.uv.unwrap_or_default()),
                idx,
            ],
        })
    }
    // Every non-facade draw gets one sentinel run when FEAT is present.
    fn runs(&self) -> impl Iterator<Item = (usize, u32)> + '_ {
        let geo = (self.class != 2).then_some((self.ni() / 3, u32::MAX));
        geo.into_iter().chain(
            self.owners
                .chunk_by(|a, b| a == b)
                .filter_map(|r| r.first().map(|&row| (r.len(), row))),
        )
    }
    fn fmt(&self) -> u8 {
        u8::from(!self.data[1].is_empty())
            | (u8::from(!self.data[2].is_empty()) << 1)
            | (u8::from(self.half) << 2)
    }
    fn nv(&self) -> usize {
        self.data[0].len() / 8
    }
    fn width(&self) -> usize {
        if self.nv() > 65535 {
            4
        } else {
            2
        }
    }
    fn ni(&self) -> usize {
        if self.width() == 2 {
            self.data[3].len() / 2
        } else {
            self.data[3].len() / 4
        }
    }
    fn points(&self) -> impl Iterator<Item = [u16; 3]> + '_ {
        self.data[0].chunks_exact(8).map(|p| {
            let [a, b, c, d, e, f, _, _] = *p else {
                unreachable!()
            };
            [
                u16::from_le_bytes([a, b]),
                u16::from_le_bytes([c, d]),
                u16::from_le_bytes([e, f]),
            ]
        })
    }
}

#[derive(Clone, Copy)]
struct Bounds {
    low: [u16; 3],
    high: [u16; 3],
    radius: u64,
}
impl Bounds {
    const EMPTY: Self = Self {
        low: [u16::MAX; 3],
        high: [0; 3],
        radius: 0,
    };
    fn include(&mut self, p: [u16; 3]) {
        for ((l, h), q) in self.low.iter_mut().zip(&mut self.high).zip(p) {
            *l = (*l).min(q);
            *h = (*h).max(q);
        }
    }
    fn measure(&mut self, p: [u16; 3]) {
        let mut s = 0u64;
        for ((l, h), q) in self.low.into_iter().zip(self.high).zip(p) {
            // Signed delta has magnitude <= 131070. Squaring modulo
            // 2^64 gives the exact nonnegative square. Sum fits in 36 bits.
            let mid = u64::from(l).wrapping_add(h.into());
            let delta = (u64::from(q) << 1).wrapping_sub(mid);
            s = s.wrapping_add(delta.wrapping_mul(delta));
        }
        self.radius = self.radius.max(s);
    }
    fn write(self, frame: u8, w: &mut &mut [u8]) -> Result<()> {
        for q in self.low.into_iter().chain(self.high) {
            put(w, &q.to_le_bytes())?
        }
        put(w, &[frame, 0, 0, 0])?;
        put(w, &self.radius.to_le_bytes())
    }
}

#[derive(Default)]
struct Chunk {
    class: u8,
    fmt: u8,
    first: usize,
    count: usize,
    nv: usize,
    ni: usize,
    bytes: usize,
    lengths: [usize; 4],
    offsets: [usize; 4],
}
fn align(n: usize) -> Result<usize> {
    Ok(sum(n, 7)? & !7)
}
fn put(w: &mut &mut [u8], b: &[u8]) -> Result<()> {
    w.write_all(b).map_err(|_| Allocation.at(0))
}
fn words(w: &mut &mut [u8], values: &[usize]) -> Result<()> {
    for &v in values {
        put(
            w,
            &u32::try_from(v)
                .map_err(|_| Allocation.at(0))?
                .to_le_bytes(),
        )?
    }
    Ok(())
}
fn tail(b: &mut [u8], off: usize) -> Result<&mut [u8]> {
    b.get_mut(off..).ok_or(Allocation.at(off))
}
// Dictionary following the fixed-width runs. Bound expanded back-references
// as well as input size. A missing external key has two empty strings.
pub(crate) fn ids(data: &[u8], buildings: u32) -> Result<Vec<u8>> {
    let doc = crate::facade::records::ids(data)?;
    let rows = doc.list()?;
    if rows.len() != buildings as usize || rows.is_empty() {
        return Err(RecordMismatch.at(0));
    }
    let mut bytes = vec_for(4)?;
    bytes.extend(buildings.to_le_bytes());
    for row in rows {
        let [class, source, key] = row.list()? else {
            return Err(RecordShape.at(0));
        };
        if class.str()? != "building" || source.str()?.is_empty() != key.str()?.is_empty() {
            return Err(RecordShape.at(0));
        }
        for value in [class, source, key] {
            let s = value.str()?.as_bytes();
            let n = u16::try_from(s.len()).map_err(|_| Count.at(0))?;
            let extra = sum(2, s.len())?;
            if sum(bytes.len(), extra)? > crate::container::MAX_OBJECT {
                return Err(Budget.at(0));
            }
            bytes.try_reserve(extra).map_err(|_| Allocation.at(0))?;
            bytes.extend(n.to_le_bytes());
            bytes.extend(s);
        }
    }
    Ok(bytes)
}

pub(crate) fn write(
    mut draws: Vec<Draw>,
    level: u8,
    limit: usize,
    groups: Option<usize>,
    hybrid: bool,
    ids: &[u8],
) -> Result<Vec<u8>> {
    // Unique src within class makes this total order independent of sort stability.
    draws.sort_unstable_by_key(|d| (d.class, d.fmt(), d.src));
    let mut chunks: Vec<Chunk> = vec_for(draws.len().min(65535))?;
    let mut materials = std::collections::HashMap::new();
    materials
        .try_reserve(draws.len())
        .map_err(|_| Allocation.at(0))?;
    let mut names = vec_for(draws.len())?;
    let mut names_len = 0;
    let mut flags = 0u32;
    let mut triangles = 0;
    for (i, d) in draws.iter().enumerate() {
        if !materials.contains_key(&d.name) {
            if names.len() == 65535 {
                return Err(Allocation.at(0));
            }
            materials.insert(&d.name, names.len());
            names.push(&d.name);
            names_len = sum(names_len, sum(2, d.name.len())?)?;
        }
        flags |= match d.class {
            0 => 1,
            1 => 2,
            _ if hybrid => 12,
            _ => 4,
        };
        triangles = sum(triangles, d.ni() / 3)?;
        let bytes = d.data.iter().try_fold(0, |s, v| sum(s, v.len()))?;
        let split = match chunks.last() {
            None => true,
            Some(c) => {
                groups.is_some_and(|n| n != 0 && c.count >= n)
                    || c.class != d.class
                    || c.fmt != d.fmt()
                    || sum(c.bytes, bytes)? > limit
                    || sum(c.nv, d.nv())? > 65535
            }
        };
        if split {
            if chunks.len() == 65535 {
                return Err(Allocation.at(0));
            }
            chunks.push(Chunk {
                class: d.class,
                fmt: d.fmt(),
                first: i,
                ..Default::default()
            });
        }
        let c = chunks.last_mut().ok_or(Allocation.at(0))?;
        c.nv = sum(c.nv, d.nv())?;
        c.ni = sum(c.ni, d.ni())?;
        c.count = sum(c.count, 1)?;
        c.bytes = sum(c.bytes, bytes)?;
        for (n, a) in c.lengths.iter_mut().zip(&d.data) {
            *n = sum(*n, a.len())?
        }
    }
    let baked = groups.is_some();
    let (header, stride) = if baked { (72, 64) } else { (64, 40) };
    let frames = align(sum(header, names_len)?)?;
    let classes = || draws.chunk_by(|a, b| a.class == b.class);
    let co = if baked {
        sum(frames, sum(8, product(48, classes().count())?)?)?
    } else {
        frames
    };
    let dr = sum(co, product(stride, chunks.len())?)?;
    let data = sum(dr, product(88, draws.len())?)?;
    let mut end = data;
    let mut oversized = 0;
    for c in &mut chunks {
        oversized = sum(oversized, usize::from(c.bytes > limit))?;
        for (off, n) in c.offsets.iter_mut().zip(c.lengths) {
            if n != 0 {
                *off = end;
                end = align(sum(end, n)?)?
            }
        }
    }
    let mut feat = 0;
    if !ids.is_empty() {
        feat = end;
        let mut count = 0;
        for d in &draws {
            if d.class == 2 && d.owners.len() != d.ni() / 3 {
                return Err(Count.at(0));
            }
            count = sum(count, d.runs().count())?;
        }
        end = align(sum(sum(sum(end, 8)?, product(12, count)?)?, ids.len())?)?;
    }
    if end > 256 << 20 {
        return Err(Allocation.at(0));
    }
    let mut blob = filled(end, 0u8)?;
    let mut w = blob.as_mut_slice();
    put(&mut w, b"O3TO")?;
    put(
        &mut w,
        &if !hybrid {
            [4, 0, if baked { 2 } else { 0 }, level]
        } else if baked {
            [3, 0, 2, level]
        } else {
            [2, 0, 0, level]
        },
    )?;
    words(
        &mut w,
        &[
            end,
            flags as usize,
            if hybrid {
                0
            } else {
                crate::tables::RULES_ID as usize
            },
        ],
    )?;
    put(&mut w, &(chunks.len() as u16).to_le_bytes())?;
    put(&mut w, &(names.len() as u16).to_le_bytes())?;
    words(
        &mut w,
        &[
            draws.len(),
            oversized,
            limit,
            header,
            names_len,
            co,
            dr,
            data,
            triangles,
            feat,
        ],
    )?;
    if baked {
        words(&mut w, &[frames, 0])?;
    }
    for name in names {
        put(&mut w, &(name.len() as u16).to_le_bytes())?;
        put(&mut w, name.as_bytes())?;
    }
    let mut frame_ids = [0u8; 3];
    if baked {
        let mut w = tail(&mut blob, frames)?;
        words(&mut w, &[classes().count(), 0])?;
        for (id, class) in classes().enumerate() {
            let d = class.first().ok_or(Empty.at(0))?;
            *frame_ids.get_mut(d.class as usize).ok_or(Range.at(0))? = id as u8;
            words(&mut w, &[d.class as usize, 0])?;
            for x in d.lo.into_iter().chain([d.step]) {
                put(&mut w, &x.to_le_bytes())?;
            }
            let error = class.iter().map(|d| d.error).fold(0f64, f64::max);
            words(&mut w, &[(error * 1e6).ceil() as usize, 0])?;
        }
    }
    let mut run = 0;
    let mut cursor = sum(feat, 8)?;
    let mut boxes = vec_for(chunks.iter().map(|c| c.count).max().unwrap_or(0))?;
    for (k, c) in chunks.iter().enumerate() {
        let group = draws
            .get(c.first..sum(c.first, c.count)?)
            .ok_or(Allocation.at(0))?;
        let width = if c.nv > 65535 { 4 } else { 2 };
        let mut w = tail(&mut blob, sum(co, product(k, stride)?)?)?;
        put(&mut w, &[c.fmt, width])?;
        put(&mut w, &(c.count as u16).to_le_bytes())?;
        words(&mut w, &[c.first, c.nv, c.ni])?;
        words(&mut w, &c.offsets)?;
        words(&mut w, &[c.bytes, 0])?;
        boxes.clear();
        let mut chunk = Bounds::EMPTY;
        for d in group {
            let mut bounds = Bounds::EMPTY;
            for p in d.points() {
                bounds.include(p);
            }
            chunk.include(bounds.low);
            chunk.include(bounds.high);
            boxes.push(bounds);
        }
        for (d, bounds) in group.iter().zip(&mut boxes) {
            for p in d.points() {
                bounds.measure(p);
                if baked && group.len() > 1 {
                    chunk.measure(p);
                }
            }
        }
        if baked {
            if let [only] = boxes.as_slice() {
                chunk = *only;
            }
            chunk.write(*frame_ids.get(c.class as usize).ok_or(Range.at(0))?, &mut w)?;
        }
        for (a, &off) in c.offsets.iter().take(3).enumerate() {
            if off == 0 {
                continue;
            }
            let mut w = tail(&mut blob, off)?;
            for d in group {
                put(&mut w, d.data.get(a).ok_or(Allocation.at(0))?)?
            }
        }
        let mut base = 0;
        let mut start = 0;
        for (j, d) in group.iter().enumerate() {
            let first = run;
            let mut count = 0;
            if feat != 0 {
                let mut index = start;
                for (tris, owner) in d.runs() {
                    let n = product(tris, 3)?;
                    words(&mut tail(&mut blob, cursor)?, &[index, n, owner as usize])?;
                    index = sum(index, n)?;
                    cursor = sum(cursor, 12)?;
                    count = sum(count, 1)?;
                }
                run = sum(run, count)?;
            }
            let offset = sum(dr, product(sum(c.first, j)?, 88)?)?;
            let mut w = tail(&mut blob, offset)?;
            put(&mut w, &(k as u16).to_le_bytes())?;
            put(&mut w, &[d.class, 0])?;
            let mat = *materials.get(&d.name).ok_or(Material.at(0))?;
            words(&mut w, &[mat, d.src, base, d.nv(), start, d.ni(), first])?;
            for v in d.lo.into_iter().chain([d.step]) {
                put(&mut w, &v.to_le_bytes())?
            }
            boxes.get(j).ok_or(Range.at(j))?.write(0, &mut w)?;
            words(&mut tail(&mut blob, sum(offset, 76)?)?, &[count])?;
            let mut w = tail(&mut blob, sum(c.offsets[3], product(start, d.width())?)?)?;
            if base == 0 {
                put(&mut w, &d.data[3])?
            } else {
                let mut r = Reader::new(&d.data[3]);
                while r.remaining() > 0 {
                    let rebased =
                        u16::try_from(sum(base, r.u16()? as usize)?).map_err(|_| Vertex.at(0))?;
                    put(&mut w, &rebased.to_le_bytes())?;
                }
            }
            base = sum(base, d.nv())?;
            start = sum(start, d.ni())?;
        }
    }
    if feat != 0 {
        words(&mut tail(&mut blob, feat)?, &[run, 0])?;
        put(&mut tail(&mut blob, cursor)?, ids)?;
    }
    Ok(blob)
}
