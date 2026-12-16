//! Local single-band tiled TIFF/BigTIFF reads. The full-resolution IFD and only the
//! blocks intersecting the requested window are read. No GDAL or TIFF resampler.
use crate::grid::{self, Rect};
use crate::terrain::SHARE_DENOM;
use crate::Result;
use flate2::read::ZlibDecoder;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::Arc;

pub const GED_ORIGIN: (f64, f64) = (-180.00125, 85.00125);
pub const GED_SIZE: (usize, usize) = (1_296_009, 540_009);
pub const GED_CELL: f64 = 1.0 / 3600.0;
pub const GED_SCALE_TAG: f64 = 0.1;
pub const GED_RANGE: (f32, f32) = (-12_000.0, 10_000.0);
pub const WC_CELL: f64 = 1.0 / 12_000.0;
pub const WC_OPEN: [u8; 5] = [20, 30, 60, 70, 100];
pub const WC_TREE: u8 = 10;
pub const WC_BUILT: u8 = 50;
pub const WC_NODATA: u8 = 0;
pub const GED_MIN_VALID_CORNERS: usize = 2;
pub const OPEN: usize = 0;
pub const TREE: usize = 1;
pub const BUILT: usize = 2;
pub type Shares = [u16; 3];
const MAX_CACHE: usize = 512 * 1024 * 1024;
const MAX_FILES: usize = 16;
const ALLOWANCE: f64 = 1e-11;

#[derive(Clone, Copy)]
enum Endian {
    Le,
    Be,
}

impl Endian {
    fn int(self, bytes: &[u8]) -> u64 {
        let mut buffer = [0; 8];
        match self {
            Self::Le => {
                buffer[..bytes.len()].copy_from_slice(bytes);
                u64::from_le_bytes(buffer)
            }
            Self::Be => {
                buffer[8 - bytes.len()..].copy_from_slice(bytes);
                u64::from_be_bytes(buffer)
            }
        }
    }
}

#[derive(Clone)]
struct Tag {
    kind: u16,
    count: usize,
    bytes: Vec<u8>,
}

fn read(file: &mut File, off: u64, len: usize, max: usize) -> Result<Vec<u8>> {
    if len > max {
        return Err("TIFF field/block exceeds size limit".into());
    }
    file.seek(SeekFrom::Start(off))?;
    let mut out = vec![0; len];
    file.read_exact(&mut out)?;
    Ok(out)
}

fn ifd(
    file: &mut File,
    offset: u64,
    endian: Endian,
    big: bool,
) -> Result<(BTreeMap<u16, Tag>, u64)> {
    let (count_width, entry_width, inline) = if big { (8, 20, 8) } else { (2, 12, 4) };
    let count = usize::try_from(endian.int(&read(file, offset, count_width, 8)?))?;
    if count > 4096 {
        return Err("too many TIFF fields".into());
    }
    let data = read(
        file,
        offset
            .checked_add(count_width as u64)
            .ok_or("TIFF IFD overflow")?,
        count * entry_width + inline,
        1 << 20,
    )?;
    let mut tags = BTreeMap::new();
    for e in data[..count * entry_width].chunks_exact(entry_width) {
        let id = endian.int(&e[..2]) as u16;
        let kind = endian.int(&e[2..4]) as u16;
        let width = match kind {
            1 | 2 | 6 | 7 => 1,
            3 | 8 => 2,
            4 | 9 | 11 | 13 => 4,
            5 | 10 | 12 | 16 | 17 | 18 => 8,
            _ => continue,
        };
        // These fields suffice for all three rasters used by the design (GEDTM30,
        // WorldCover and a one-band reference fixture). Skip ICC/overview etc.
        if !matches!(
            id,
            254 | 256 | 257 | 258 | 259 | 262 | 274 | 277 | 317 | 322
                ..=325 | 339 | 33550 | 33922 | 34264 | 34735 | 42112 | 42113
        ) {
            continue;
        }
        let count = usize::try_from(endian.int(&e[4..4 + inline]))?;
        let len = count.checked_mul(width).ok_or("TIFF tag count overflow")?;
        let field = &e[4 + inline..];
        let bytes = if len <= inline {
            field[..len].to_vec()
        } else {
            // GEDTM30 with 256px blocks needs about 86 MB for its 64-bit offsets.
            let cap = if matches!(id, 324 | 325) {
                128 << 20
            } else {
                32 << 20
            };
            read(file, endian.int(field), len, cap)?
        };
        if tags.insert(id, Tag { kind, count, bytes }).is_some() {
            return Err("duplicate TIFF tag".into());
        }
    }
    Ok((tags, endian.int(&data[count * entry_width..])))
}

fn ints(tag: &Tag, endian: Endian) -> Result<Vec<u64>> {
    let width = match tag.kind {
        1 => 1,
        3 => 2,
        4 => 4,
        16 => 8,
        _ => return Err("expected integer TIFF field".into()),
    };
    Ok(tag
        .bytes
        .chunks_exact(width)
        .map(|c| endian.int(c))
        .collect())
}

fn doubles(tag: &Tag, endian: Endian) -> Result<Vec<f64>> {
    if tag.kind != 12 {
        return Err("expected double GeoTIFF field".into());
    }
    Ok(tag
        .bytes
        .chunks_exact(8)
        .map(|c| f64::from_bits(endian.int(c)))
        .collect())
}

fn ascii(tag: &Tag) -> Result<&str> {
    Ok(std::str::from_utf8(&tag.bytes)?
        .trim_matches(|c: char| c == '\0' || c.is_ascii_whitespace()))
}

fn scale_tag(metadata: &str) -> Option<f64> {
    metadata.split("<Item").skip(1).find_map(|item| {
        let (attrs, value) = item.split_once('>')?;
        let attrs = attrs.to_ascii_lowercase().replace('\'', "\"");
        if !(attrs.contains("role=\"scale\"") || attrs.contains("name=\"scale\"")) {
            return None;
        }
        value.split_once('<')?.0.trim().parse().ok()
    })
}

#[derive(Clone, Copy, PartialEq)]
enum Sample {
    Byte,
    Float,
}

pub struct Cog {
    pub path: PathBuf,
    id: usize,
    endian: Endian,
    dtype: Sample,
    compression: u64,
    predictor: u64,
    pub width: usize,
    pub height: usize,
    tw: usize,
    th: usize,
    offsets: Vec<u64>,
    lengths: Vec<u64>,
    pub west: f64,
    pub north: f64,
    pub sx: f64,
    pub sy: f64,
    nodata: Option<f32>,
    scale: Option<f64>,
}

impl Cog {
    pub fn open(path: &Path, id: usize) -> Result<Self> {
        let mut file = File::open(path)?;
        let h = read(&mut file, 0, 16, 16)?;
        let endian = match &h[..2] {
            b"II" => Endian::Le,
            b"MM" => Endian::Be,
            _ => return Err("expected TIFF byte order".into()),
        };
        let (big, mut off) = match endian.int(&h[2..4]) {
            42 => (false, endian.int(&h[4..8])),
            43 if endian.int(&h[4..6]) == 8 && endian.int(&h[6..8]) == 0 => {
                (true, endian.int(&h[8..16]))
            }
            _ => return Err("expected TIFF or BigTIFF".into()),
        };
        let mut tags = None;
        for _ in 0..32 {
            if off == 0 {
                break;
            }
            let (current, next) = ifd(&mut file, off, endian, big)?;
            let mut flags = 0;
            if let Some(t) = current.get(&254) {
                flags = ints(t, endian)?.first().copied().unwrap_or(0);
            }
            if flags & 5 == 0 {
                tags = Some(current);
                break;
            }
            off = next;
        }
        let tags = tags.ok_or("TIFF has no full-resolution IFD")?;
        let get = |id: u16| {
            tags.get(&id)
                .ok_or_else(|| format!("missing TIFF tag {id}"))
        };
        let single = |id, default: Option<u64>| -> Result<u64> {
            match tags.get(&id) {
                Some(t) if t.count == 1 => Ok(ints(t, endian)?[0]),
                None if default.is_some() => Ok(default.unwrap()),
                _ => Err(format!("missing or non-scalar TIFF tag {id}").into()),
            }
        };
        if single(277, Some(1))? != 1 || single(274, Some(1))? != 1 || tags.contains_key(&34264) {
            return Err("expected single-band north-up TIFF".into());
        }
        let keys = ints(get(34735)?, endian)?;
        if keys.len() < 4 || keys.len() < 4 + keys[3] as usize * 4 {
            return Err("invalid GeoKey directory".into());
        }
        let key_end = 4 + keys[3] as usize * 4;
        let key = |id| {
            keys[4..key_end]
                .chunks_exact(4)
                .find(|c| c[0] == id && c[1] == 0 && c[2] == 1)
                .map(|c| c[3])
        };
        if !matches!(key(2048), Some(4326) | Some(4979))
            || key(1025).unwrap_or(1) != 1
            || key(1024).is_some_and(|v| v != 2)
        {
            return Err("expected WGS84 geographic pixel-is-area TIFF".into());
        }
        let ps = doubles(get(33550)?, endian)?;
        let tp = doubles(get(33922)?, endian)?;
        if ps.len() < 2
            || tp.len() != 6
            || ps[..2].iter().any(|s| !s.is_finite() || *s <= 0.0)
            || tp.iter().any(|v| !v.is_finite())
        {
            return Err("invalid GeoTIFF origin or cell size".into());
        }
        let (sx, sy) = (ps[0], ps[1]);
        let (west, north) = (tp[3] - tp[0] * sx, tp[4] + tp[1] * sy);
        let dtype = match (single(258, None)?, single(339, Some(1))?) {
            (8, 1) => Sample::Byte,
            (32, 3) => Sample::Float,
            _ => return Err("unsupported TIFF sample format (expected uint8 or float32)".into()),
        };
        let dimension = |tag| -> Result<usize> {
            let value = usize::try_from(single(tag, None)?)?;
            if value == 0 || value > 10_000_000 {
                return Err("invalid TIFF dimension".into());
            }
            Ok(value)
        };
        let (width, height, tw, th) = (
            dimension(256)?,
            dimension(257)?,
            dimension(322)?,
            dimension(323)?,
        );
        let bytes_per_pixel = if dtype == Sample::Float { 4 } else { 1 };
        if tw
            .checked_mul(th)
            .is_none_or(|size| size > (64 << 20) / bytes_per_pixel)
        {
            return Err("TIFF tile exceeds size limit".into());
        }
        let offsets = ints(get(324)?, endian)?;
        let lengths = ints(get(325)?, endian)?;
        let cells = width
            .div_ceil(tw)
            .checked_mul(height.div_ceil(th))
            .ok_or("TIFF tile count overflow")?;
        if offsets.len() != cells || lengths.len() != cells {
            return Err("invalid TIFF tile offset/count table".into());
        }
        let nodata = tags
            .get(&42113)
            .map(|t| -> Result<_> { Ok(ascii(t)?.parse::<f32>()?) })
            .transpose()?;
        let scale = tags.get(&42112).map(ascii).transpose()?.and_then(scale_tag);
        let compression = single(259, Some(1))?;
        let predictor = single(317, Some(1))?;
        if !matches!(compression, 1 | 5 | 8 | 32946 | 50000)
            || !matches!(predictor, 1 | 2 | 3)
            || (predictor == 3 && dtype != Sample::Float)
        {
            return Err(format!(
                "unsupported TIFF compression {compression} or predictor {predictor}"
            )
            .into());
        }
        Ok(Self {
            path: path.to_path_buf(),
            id,
            endian,
            dtype,
            compression,
            predictor,
            width,
            height,
            tw,
            th,
            offsets,
            lengths,
            west,
            north,
            sx,
            sy,
            nodata,
            scale,
        })
    }

    pub fn assert_gedtm(&self, strict: bool) -> Result<()> {
        if self.dtype != Sample::Float
            || self.scale != Some(GED_SCALE_TAG)
            || (self.sx - GED_CELL).abs() > ALLOWANCE
            || (self.sy - GED_CELL).abs() > ALLOWANCE
            || (strict
                && ((self.width, self.height) != GED_SIZE
                    || (self.west - GED_ORIGIN.0).abs() > ALLOWANCE
                    || (self.north - GED_ORIGIN.1).abs() > ALLOWANCE))
        {
            return Err("GEDTM30 v1.2 must have its published one-arcsecond float32 grid and scale=0.1 metadata (samples are already metres)".into());
        }
        Ok(())
    }

    pub fn assert_wc(&self) -> Result<()> {
        if self.dtype != Sample::Byte
            || self.nodata.unwrap_or(0.0) != 0.0
            || (self.sx - WC_CELL).abs() > ALLOWANCE
            || (self.sy - WC_CELL).abs() > ALLOWANCE
            || self.width > 36_000
            || self.height > 36_000
            || ((self.west * 12_000.0) - libm::round(self.west * 12_000.0)).abs() > 1e-6
            || ((self.north * 12_000.0) - libm::round(self.north * 12_000.0)).abs() > 1e-6
        {
            return Err("WorldCover must be uint8 with nodata 0 on the native 10 m grid".into());
        }
        Ok(())
    }

    pub fn east(&self) -> f64 {
        self.west + self.width as f64 * self.sx
    }
    pub fn south(&self) -> f64 {
        self.north - self.height as f64 * self.sy
    }

    fn block(&self, cache: &mut Cache, index: usize) -> Result<Arc<Block>> {
        let key = (self.id, index);
        if let Some((used, block)) = cache.blocks.get_mut(&key) {
            cache.tick += 1;
            *used = cache.tick;
            return Ok(Arc::clone(block));
        }
        let pixels = self.tw * self.th;
        let size = pixels * if self.dtype == Sample::Float { 4 } else { 1 };
        let packed_len = usize::try_from(self.lengths[index])?;
        if packed_len == 0 && self.offsets[index] != 0 {
            return Err("invalid sparse TIFF block".into());
        }
        let block = if packed_len == 0 {
            match self.dtype {
                Sample::Byte => Block::Byte(vec![WC_NODATA; pixels]),
                Sample::Float => Block::Float(vec![self.nodata.unwrap_or(f32::NAN); pixels]),
            }
        } else {
            let compressed = read(
                cache.file(self)?,
                self.offsets[index],
                packed_len,
                128 << 20,
            )?;
            let mut decoded = Vec::new();
            match self.compression {
                1 => decoded = compressed,
                5 => decoded = lzw(&compressed, size)?,
                8 | 32946 => {
                    ZlibDecoder::new(compressed.as_slice())
                        .take(size as u64 + 1)
                        .read_to_end(&mut decoded)?;
                }
                50000 => decoded = zstd::bulk::decompress(&compressed, size)?,
                _ => unreachable!(),
            }
            if decoded.len() != size {
                return Err("wrong decoded TIFF tile length".into());
            }
            match self.dtype {
                Sample::Byte => {
                    if self.predictor == 2 {
                        for row in decoded.chunks_exact_mut(self.tw) {
                            for x in 1..row.len() {
                                row[x] = row[x].wrapping_add(row[x - 1]);
                            }
                        }
                    }
                    Block::Byte(decoded)
                }
                Sample::Float => Block::Float(float_block(
                    &mut decoded,
                    self.tw,
                    self.endian,
                    self.predictor,
                )),
            }
        };
        Ok(cache.insert(key, block, size))
    }

    fn window<T: Copy>(
        &self,
        cache: &mut Cache,
        cols: (usize, usize),
        rows: (usize, usize),
        sample: impl Fn(&Block) -> &[T],
        default: T,
    ) -> Result<Vec<T>> {
        let (x0, x1) = cols;
        let (y0, y1) = rows;
        let width = x1 - x0;
        let mut out = vec![default; width * (y1 - y0)];
        if width == 0 || y0 == y1 {
            return Ok(out);
        }
        let pitch = self.width.div_ceil(self.tw);
        for ty in y0 / self.th..=(y1 - 1) / self.th {
            let sy = ty * self.th;
            for tx in x0 / self.tw..=(x1 - 1) / self.tw {
                let sx = tx * self.tw;
                let block = self.block(cache, ty * pitch + tx)?;
                let data = sample(&block);
                let (left, right) = (x0.max(sx), x1.min(sx + self.tw));
                for y in y0.max(sy)..y1.min(sy + self.th) {
                    let a = (y - sy) * self.tw + left - sx;
                    let b = (y - y0) * width + left - x0;
                    out[b..b + right - left].copy_from_slice(&data[a..a + right - left]);
                }
            }
        }
        Ok(out)
    }

    pub fn ged_patch(&self, cache: &mut Cache, rect: Rect) -> Result<Vec<f32>> {
        let mut out = vec![f32::NAN; rect.w * rect.h];
        let ys: Vec<_> = (0..rect.h)
            .map(|i| {
                let lat = grid::lat(rect.y as f64 + i as f64 + 0.5);
                axis((self.north - lat) / self.sy - 0.5, self.height, None)
            })
            .collect();
        let Some(row_bounds) = bounds(ys.iter().flatten().flat_map(|v| v.0)) else {
            return Ok(out);
        };
        for (col, x, width) in rect.spans() {
            let wrap = (self.width >= libm::round(360.0 / self.sx) as usize).then(|| {
                let period = libm::rint(360.0 / self.sx) as i64;
                let start = libm::ceil(snap((-180.0 - self.west) / self.sx - 0.5)) as i64;
                (start, period)
            });
            let xs: Vec<_> = (0..width)
                .map(|i| {
                    let lon = grid::lon(x as f64 + i as f64 + 0.5);
                    axis((lon - self.west) / self.sx - 0.5, self.width, wrap)
                })
                .collect();
            let columns: BTreeSet<_> = xs.iter().flatten().flat_map(|v| v.0).collect();
            let mut groups: Vec<(usize, usize)> = Vec::new();
            for x in columns {
                match groups.last_mut() {
                    Some((_, end)) if *end == x => *end = x + 1,
                    _ => groups.push((x, x + 1)),
                }
            }
            let mut windows = Vec::new();
            for group in groups {
                let samples = self.window(cache, group, row_bounds, Block::floats, f32::NAN)?;
                windows.push((group, samples));
            }
            let at = |x, y| {
                windows
                    .iter()
                    .find_map(|&((l, r), ref samples)| {
                        (l <= x && x < r).then(|| samples[(y - row_bounds.0) * (r - l) + x - l])
                    })
                    .unwrap_or(f32::NAN)
            };
            for (j, ry) in ys.iter().enumerate() {
                let Some((rows, fy)) = *ry else {
                    continue;
                };
                for (i, cx) in xs.iter().enumerate() {
                    let Some((cols, fx)) = *cx else {
                        continue;
                    };
                    out[j * rect.w + col + i] =
                        bilinear(cols, rows, fx, fy, self.nodata, at)?.unwrap_or(f32::NAN);
                }
            }
        }
        Ok(out)
    }
}

fn float_block(bytes: &mut [u8], width: usize, endian: Endian, predictor: u64) -> Vec<f32> {
    let mut out = Vec::with_capacity(bytes.len() / 4);
    for row in bytes.chunks_exact_mut(width * 4) {
        if predictor == 3 {
            for i in 1..row.len() {
                row[i] = row[i].wrapping_add(row[i - 1]);
            }
            for i in 0..width {
                out.push(f32::from_be_bytes([
                    row[i],
                    row[i + width],
                    row[i + 2 * width],
                    row[i + 3 * width],
                ]));
            }
        } else {
            let mut prev = 0u32;
            for bytes in row.chunks_exact(4) {
                let bits = endian.int(bytes) as u32;
                prev = if predictor == 2 {
                    prev.wrapping_add(bits)
                } else {
                    bits
                };
                out.push(f32::from_bits(prev));
            }
        }
    }
    out
}

// TIFF 6.0 LZW, MSB-first with early change. Each dictionary entry is a prefix code
// and a byte. A stack reverses prefix chains without allocating for each code.
fn lzw(bytes: &[u8], size: usize) -> Result<Vec<u8>> {
    let (mut bit, mut width, mut next) = (0usize, 9usize, 258usize);
    let mut prev = None;
    let mut dict = [(0usize, 0u8); 4096];
    let mut out = Vec::with_capacity(size);
    let mut stack = Vec::with_capacity(4096);
    while bit + width <= bytes.len() * 8 {
        let mut code = 0;
        for i in bit..bit + width {
            code = code * 2 + usize::from((bytes[i / 8] >> (7 - i % 8)) & 1);
        }
        bit += width;
        match code {
            256 => {
                width = 9;
                next = 258;
                prev = None;
                continue;
            }
            257 => return Ok(out),
            _ => {}
        }
        if code > next || (code == next && (prev.is_none() || next == 4096)) {
            return Err("invalid TIFF LZW code".into());
        }
        let mut cur = if code == next { prev.unwrap() } else { code };
        stack.clear();
        while cur >= 258 {
            let (prefix, byte) = dict[cur];
            stack.push(byte);
            cur = prefix;
        }
        let first = cur as u8;
        stack.push(first);
        if out.len() + stack.len() + usize::from(code == next) > size {
            return Err("TIFF LZW output exceeds tile".into());
        }
        out.extend(stack.iter().rev());
        if code == next {
            out.push(first);
        }
        if next < 4096 {
            if let Some(p) = prev {
                dict[next] = (p, first);
                next += 1;
                if width < 12 && next == (1 << width) - 1 {
                    width += 1;
                }
            }
        }
        prev = Some(code);
    }
    Err("unterminated TIFF LZW stream".into())
}

fn snap(v: f64) -> f64 {
    let rounded = libm::rint(v);
    // The published angular origin is decimal and loses precision when differenced
    // against longitudes near 180 degrees. Exact source centres retain their value.
    if (v - rounded).abs() <= 1e-9 {
        rounded
    } else {
        v
    }
}

fn axis(value: f64, size: usize, wrap: Option<(i64, i64)>) -> Option<([usize; 2], f64)> {
    let value = snap(value);
    if wrap.is_none() && (value < -0.5 || value >= size as f64 - 0.5) {
        return None;
    }
    let left = libm::floor(value) as i64;
    let index = |i: i64| match wrap {
        Some((start, period)) => (start + (i - start).rem_euclid(period)) as usize,
        None => i.clamp(0, size as i64 - 1) as usize,
    };
    Some(([index(left), index(left + 1)], value - left as f64))
}

fn bounds(a: impl Iterator<Item = usize>) -> Option<(usize, usize)> {
    a.fold(None, |out, x| {
        Some(out.map_or((x, x + 1), |(l, h): (usize, usize)| {
            (l.min(x), h.max(x + 1))
        }))
    })
}

fn bilinear(
    cols: [usize; 2],
    rows: [usize; 2],
    fx: f64,
    fy: f64,
    nodata: Option<f32>,
    at: impl Fn(usize, usize) -> f32,
) -> Result<Option<f32>> {
    let mut sum = 0.0;
    let mut valid_weight = 0.0;
    let mut valid = 0;
    let mut missing = false;
    for (j, (y, wy)) in [(rows[0], 1.0 - fy), (rows[1], fy)].into_iter().enumerate() {
        for (i, (x, wx)) in [(cols[0], 1.0 - fx), (cols[1], fx)].into_iter().enumerate() {
            let w = wx * wy;
            if w == 0.0 {
                continue;
            }
            let v = at(x, y);
            if !v.is_finite() || nodata == Some(v) {
                missing = true;
                continue;
            }
            if !(GED_RANGE.0..=GED_RANGE.1).contains(&v) {
                return Err(format!("GEDTM30 sample {v} outside plausible range in metres").into());
            }
            sum += w * f64::from(v);
            valid_weight += w;
            // Clamped TIFF edges can point two corners at the same source cell.
            valid += usize::from((j == 0 || y != rows[0]) && (i == 0 || x != cols[0]));
        }
    }
    if !missing {
        Ok(Some(sum as f32))
    } else if valid >= GED_MIN_VALID_CORNERS {
        Ok(Some((sum / valid_weight) as f32))
    } else {
        Ok(None)
    }
}

enum Block {
    Byte(Vec<u8>),
    Float(Vec<f32>),
}

impl Block {
    fn bytes(&self) -> &[u8] {
        if let Self::Byte(v) = self {
            v
        } else {
            unreachable!()
        }
    }
    fn floats(&self) -> &[f32] {
        if let Self::Float(v) = self {
            v
        } else {
            unreachable!()
        }
    }
    fn size(&self) -> usize {
        match self {
            Self::Byte(v) => v.len(),
            Self::Float(v) => v.len() * 4,
        }
    }
}

#[derive(Default)]
pub struct Cache {
    blocks: BTreeMap<(usize, usize), (u64, Arc<Block>)>,
    files: VecDeque<(usize, File)>,
    bytes: usize,
    tick: u64,
}

impl Cache {
    fn file(&mut self, cog: &Cog) -> Result<&mut File> {
        let entry = match self.files.iter().position(|(id, _)| *id == cog.id) {
            Some(i) => self.files.remove(i).unwrap(),
            None => (cog.id, File::open(&cog.path)?),
        };
        self.files.push_front(entry);
        self.files.truncate(MAX_FILES);
        Ok(&mut self.files[0].1)
    }

    fn insert(&mut self, key: (usize, usize), block: Block, size: usize) -> Arc<Block> {
        while self.bytes + size > MAX_CACHE {
            let key = *self
                .blocks
                .iter()
                .min_by_key(|(_, (tick, _))| *tick)
                .unwrap()
                .0;
            let old = self.blocks.remove(&key).unwrap().1;
            self.bytes -= old.size();
        }
        self.bytes += size;
        self.tick += 1;
        let block = Arc::new(block);
        self.blocks.insert(key, (self.tick, Arc::clone(&block)));
        block
    }
}

pub struct WorldCover {
    cogs: Vec<Cog>,
    bins: BTreeMap<(i32, i32), Vec<usize>>,
}

fn bins(west: f64, east: f64, south: f64, north: f64) -> impl Iterator<Item = (i32, i32)> {
    let x = libm::floor(west / 3.0) as i32..libm::ceil(east / 3.0) as i32;
    let y = libm::floor(south / 3.0) as i32..libm::ceil(north / 3.0) as i32;
    y.flat_map(move |y| x.clone().map(move |x| (x, y)))
}

impl WorldCover {
    pub fn new(cogs: Vec<Cog>) -> Result<Self> {
        let mut result = Self {
            cogs,
            bins: BTreeMap::new(),
        };
        for (i, cog) in result.cogs.iter().enumerate() {
            cog.assert_wc()?;
            if cog.west < -180.0 - ALLOWANCE
                || cog.east() > 180.0 + ALLOWANCE
                || cog.south() < -90.0 - ALLOWANCE
                || cog.north > 90.0 + ALLOWANCE
            {
                return Err("WorldCover footprint outside WGS84".into());
            }
            for key in bins(cog.west, cog.east(), cog.south(), cog.north) {
                let bin = result.bins.entry(key).or_default();
                if bin.iter().any(|&j| {
                    let other = &result.cogs[j];
                    cog.east().min(other.east()) - cog.west.max(other.west) > ALLOWANCE
                        && cog.north.min(other.north) - cog.south().max(other.south()) > ALLOWANCE
                }) {
                    return Err("overlapping WorldCover COG footprints".into());
                }
                bin.push(i);
            }
        }
        Ok(result)
    }

    pub fn shares(&self, cache: &mut Cache, rect: Rect) -> Result<Option<Vec<Shares>>> {
        let north = grid::lat(rect.y as f64);
        let south = grid::lat((rect.y + rect.h as i64) as f64);
        let mut counts: Option<Vec<[u8; 4]>> = None;
        for (col, x, width) in rect.spans() {
            let west = grid::lon(x as f64);
            let east = grid::lon(x as f64 + width as f64);
            let candidates: BTreeSet<_> = bins(west, east, south, north)
                .flat_map(|key| self.bins.get(&key).into_iter().flatten().copied())
                .collect();
            for i in candidates {
                let c = &self.cogs[i];
                // Pad at most one source cell. Ownership is decided below using destination
                // boundary arrays and the source pixel centres, never by these bounds.
                let clamp = |v: f64, n: usize| (v as i64).clamp(0, n as i64) as usize;
                let l = clamp(libm::floor((west - c.west) / c.sx), c.width);
                let r = clamp(libm::ceil((east - c.west) / c.sx), c.width);
                let t = clamp(libm::floor((c.north - north) / c.sy), c.height);
                let b = clamp(libm::ceil((c.north - south) / c.sy), c.height);
                if l >= r || t >= b {
                    continue;
                }
                let lat_edges: Vec<_> = (0..=rect.h)
                    .map(|j| grid::lat(rect.y as f64 + j as f64))
                    .collect();
                let columns: Vec<_> = (l..r)
                    .map(|j| {
                        let lon = c.west + (j as f64 + 0.5) * c.sx;
                        let q = libm::floor(grid::x(lon)) as i64 - x;
                        (q >= 0 && q < width as i64).then_some(col + q as usize)
                    })
                    .collect();
                let data = c.window(cache, (l, r), (t, b), Block::bytes, 0)?;
                let counts = counts.get_or_insert_with(|| vec![[0; 4]; rect.w * rect.h]);
                for (j, src) in data.chunks_exact(r - l).enumerate() {
                    let lat = c.north - (t as f64 + j as f64 + 0.5) * c.sy;
                    let p = lat_edges.partition_point(|e| *e >= lat);
                    if p == 0 || p > rect.h {
                        continue;
                    }
                    let row = &mut counts[(p - 1) * rect.w..p * rect.w];
                    for (&val, &q) in src.iter().zip(&columns) {
                        if let Some(q) = q.filter(|_| val != WC_NODATA) {
                            row[q][3] += 1;
                            if row[q][3] > 9 {
                                return Err("too many WorldCover centres in a z12 pixel".into());
                            }
                            row[q][OPEN] += u8::from(WC_OPEN.contains(&val));
                            row[q][TREE] += u8::from(val == WC_TREE);
                            row[q][BUILT] += u8::from(val == WC_BUILT);
                        }
                    }
                }
            }
        }
        Ok(counts.map(|counts| {
            counts
                .into_iter()
                .map(|[open, tree, built, valid]| {
                    let scale = if valid == 0 {
                        0
                    } else {
                        SHARE_DENOM / u64::from(valid)
                    };
                    [open, tree, built].map(|n| (u64::from(n) * scale) as u16)
                })
                .collect()
        }))
    }
}

#[cfg(test)]
pub(crate) mod fixture {
    use super::*;
    use flate2::{write::ZlibEncoder, Compression};
    use std::io::Write;

    pub enum Pixels {
        Byte(Vec<u8>),
        Float(Vec<f32>),
    }

    pub fn write(
        path: &Path,
        rect: (usize, usize),
        geo: (f64, f64, f64),
        pixels: Pixels,
        big: bool,
    ) {
        let (w, h) = rect;
        let (west, north, cell) = geo;
        let (inline, entry, offset) = if big { (8, 20, 16) } else { (4, 12, 8) };
        let mut tags = BTreeMap::<u16, (u16, usize, Vec<u8>)>::new();
        let short = |n: u16| (3, 1, n.to_le_bytes().to_vec());
        let long = |n: usize| {
            if big {
                (16, 1, (n as u64).to_le_bytes().to_vec())
            } else {
                (4, 1, (n as u32).to_le_bytes().to_vec())
            }
        };
        let floats = |ns: &[f64]| {
            (
                12,
                ns.len(),
                ns.iter().flat_map(|&f| f.to_le_bytes()).collect(),
            )
        };
        let ascii = |s: &str| (2, s.len() + 1, [s.as_bytes(), &[0]].concat());
        let keys: [u16; 16] = [1, 1, 0, 3, 1024, 0, 1, 2, 1025, 0, 1, 1, 2048, 0, 1, 4326];
        tags.insert(256, long(w));
        tags.insert(257, long(h));
        tags.insert(259, short(8));
        tags.insert(277, short(1));
        tags.insert(317, short(2));
        tags.insert(322, long(w));
        tags.insert(323, long(h));
        tags.insert(324, long(0));
        tags.insert(33550, floats(&[cell, cell, 0.0]));
        tags.insert(33922, floats(&[0.0, 0.0, 0.0, west, north, 0.0]));
        tags.insert(
            34735,
            (
                3,
                keys.len(),
                keys.into_iter().flat_map(u16::to_le_bytes).collect(),
            ),
        );
        let mut encoder = ZlibEncoder::new(Vec::new(), Compression::fast());
        match pixels {
            Pixels::Byte(mut bytes) => {
                assert_eq!(bytes.len(), w * h);
                tags.insert(258, short(8));
                tags.insert(339, short(1));
                tags.insert(42113, ascii("0"));
                for row in bytes.chunks_exact_mut(w) {
                    for x in (1..w).rev() {
                        row[x] = row[x].wrapping_sub(row[x - 1]);
                    }
                }
                encoder.write_all(&bytes).unwrap();
            }
            Pixels::Float(values) => {
                assert_eq!(values.len(), w * h);
                tags.insert(258, short(32));
                tags.insert(339, short(3));
                tags.insert(42112, ascii("<GDALMetadata><Item name=\"SCALE\" sample=\"0\" role=\"scale\">0.1</Item></GDALMetadata>"));
                tags.insert(42113, ascii("-9999"));
                for row in values.chunks_exact(w) {
                    let mut prev = 0u32;
                    for f in row {
                        let bits = f.to_bits();
                        encoder
                            .write_all(&bits.wrapping_sub(prev).to_le_bytes())
                            .unwrap();
                        prev = bits;
                    }
                }
            }
        }
        let compressed = encoder.finish().unwrap();
        tags.insert(325, long(compressed.len()));

        let count_width = if big { 8 } else { 2 };
        let data_start = offset + count_width + tags.len() * entry + inline;
        let array_size: usize = tags
            .values()
            .filter(|t| t.2.len() > inline)
            .map(|t| t.2.len())
            .sum();
        tags.insert(324, long(data_start + array_size));
        let mut out = if big {
            b"II\x2b\x00\x08\x00\x00\x00\x10\x00\x00\x00\x00\x00\x00\x00".to_vec()
        } else {
            b"II\x2a\x00\x08\x00\x00\x00".to_vec()
        };
        out.extend_from_slice(&(tags.len() as u64).to_le_bytes()[..count_width]);
        let mut arrays = Vec::new();
        for (id, (kind, count, data)) in tags {
            out.extend_from_slice(&id.to_le_bytes());
            out.extend_from_slice(&kind.to_le_bytes());
            out.extend_from_slice(&(count as u64).to_le_bytes()[..inline]);
            if data.len() > inline {
                out.extend_from_slice(
                    &((data_start + arrays.len()) as u64).to_le_bytes()[..inline],
                );
                arrays.extend_from_slice(&data);
            } else {
                out.extend_from_slice(&data);
                out.resize(out.len() + inline - data.len(), 0);
            }
        }
        out.resize(out.len() + inline, 0);
        out.extend_from_slice(&arrays);
        out.extend_from_slice(&compressed);
        std::fs::write(path, out).unwrap();
    }

    #[test]
    fn arcsecond_centres_half_pixels_and_antimeridian() -> Result<()> {
        let col = |lon| (lon - GED_ORIGIN.0) / GED_CELL - 0.5;
        let row = |lat| (GED_ORIGIN.1 - lat) / GED_CELL - 0.5;
        let sample0 = axis(col(GED_ORIGIN.0 + GED_CELL / 2.0), GED_SIZE.0, None).unwrap();
        let row0 = axis(row(GED_ORIGIN.1 - GED_CELL / 2.0), GED_SIZE.1, None).unwrap();
        assert_eq!((sample0, row0), (([0, 1], 0.0), ([0, 1], 0.0)));
        let period = 360 * 3600;
        let at = |lon| axis(col(lon), GED_SIZE.0, Some((4, period))).unwrap();
        assert_eq!(at(-180.0), ([4, 5], 0.0));
        assert_eq!(at(180.0), ([4, 5], 0.0));
        let (east, fe) = at(-180.0 + GED_CELL / 2.0);
        let (west, fw) = at(180.0 - GED_CELL / 2.0);
        assert_eq!(east, [4, 5]);
        assert_eq!(west, [period as usize + 3, 4]);
        assert!((fe - 0.5).abs() < 1e-9 && (fw - 0.5).abs() < 1e-9);
        assert_eq!(
            bilinear(west, [0, 1], fw, 0.5, None, |x, y| {
                let base = if x == 4 { 20.0 } else { 10.0 };
                base + y as f32 * 2.0
            })?,
            Some(16.0)
        );
        Ok(())
    }

    #[test]
    fn bigtiff_predictor2_decodes_float_words_and_units_are_metres() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("elev.tif");
        write(
            &path,
            (2, 2),
            (GED_ORIGIN.0, GED_ORIGIN.1, GED_CELL),
            Pixels::Float(vec![2953.0, -17.75, -9999.0, 29530.0]),
            true,
        );
        let cog = Cog::open(&path, 0)?;
        cog.assert_gedtm(false)?;
        assert!(cog.assert_gedtm(true).is_err());
        let data = cog.window(
            &mut Cache::default(),
            (0, 2),
            (0, 2),
            Block::floats,
            f32::NAN,
        )?;
        assert_eq!(data, [2953.0, -17.75, -9999.0, 29530.0]);
        let at = |x, y| data[y * 2 + x];
        assert_eq!(
            bilinear([0, 1], [0, 1], 0.0, 0.0, cog.nodata, at)?,
            Some(2953.0)
        );
        assert_eq!(bilinear([0, 1], [0, 1], 0.0, 0.5, cog.nodata, at)?, None);
        assert!(bilinear([0, 1], [0, 1], 1.0, 1.0, cog.nodata, at).is_err());
        Ok(())
    }

    #[test]
    fn worldcover_uses_valid_centres_inside_the_destination_cell() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("wc.tif");
        write(
            &path,
            (4, 4),
            (0.0, 0.0, WC_CELL),
            Pixels::Byte(vec![
                20, 0, 30, 60, 10, 50, 70, 100, 80, 20, 50, 50, 30, 80, 10, 80,
            ]),
            false,
        );
        let wc = WorldCover::new(vec![Cog::open(&path, 1)?])?;
        let rect = Rect {
            x: grid::WORLD / 2,
            y: grid::WORLD / 2,
            w: 2,
            h: 2,
        };
        let shares = wc.shares(&mut Cache::default(), rect)?.unwrap();
        let unit = SHARE_DENOM as u16;
        assert_eq!(
            shares,
            [
                [unit / 3; 3],
                [unit, 0, 0],
                [unit / 2, 0, 0],
                [0, unit / 4, unit / 2]
            ]
        );
        Ok(())
    }

    #[test]
    fn bilinear_renormalizes_valid_positive_weight_corners() -> Result<()> {
        let nodata = -32_768.0;
        let samples = [[10.0, nodata], [50.0, nodata]];
        let get = |x: usize, y: usize| samples[y][x];
        assert_eq!(
            bilinear([0, 1], [0, 1], 0.25, 0.75, Some(nodata), get)?,
            Some(40.0)
        );
        assert_eq!(
            bilinear([0, 1], [0, 1], 0.25, 0.0, Some(nodata), get)?,
            None
        );
        assert_eq!(
            bilinear([0, 1], [0, 0], 0.25, 0.75, Some(nodata), get)?,
            None
        );
        assert_eq!(
            bilinear([0, 1], [0, 1], 0.0, 0.0, Some(nodata), get)?,
            Some(10.0)
        );
        Ok(())
    }

    #[test]
    fn lzw_reads_early_width_change_and_special_next_code() -> Result<()> {
        let pack = |codes: &[(usize, usize)]| {
            let mut data = vec![
                0;
                codes
                    .iter()
                    .map(|(_, width)| width)
                    .sum::<usize>()
                    .div_ceil(8)
            ];
            let mut bit = 0;
            for &(code, width) in codes {
                for i in (0..width).rev() {
                    data[bit / 8] |= (((code >> i) & 1) as u8) << (7 - bit % 8);
                    bit += 1;
                }
            }
            data
        };
        let bytes = pack(&[(256, 9), (50, 9), (258, 9), (257, 9)]);
        assert_eq!(lzw(&bytes, 3)?, [50, 50, 50]);
        let mut codes = vec![(256, 9)];
        codes.extend((0..254).map(|k| (k, 9)));
        codes.extend([(7, 10), (257, 10)]);
        let decoded = lzw(&pack(&codes), 255)?;
        assert_eq!(&decoded[..254], &(0..254u8).collect::<Vec<_>>());
        assert_eq!(decoded[254], 7);
        Ok(())
    }
}
