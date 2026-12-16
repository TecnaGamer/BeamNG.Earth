//! A bounded reader for the flat, fixed-size netCDF4/HDF5 satellite files.
//! See the crate README for the accepted on-disk subset and resource limits.

mod bytes;
mod object;
mod tree;

use std::collections::BTreeMap;
use std::ops::Range;

use miniz_oxide::inflate::core::{decompress, inflate_flags, DecompressorOxide};
use miniz_oxide::inflate::TINFLStatus;

use self::bytes::{checked_metadata, name, Bytes, UNDEFINED};
use self::object::{scalar_attribute, Layout, Object};
use crate::{Error, Result};

const SIGNATURE: &[u8; 8] = b"\x89HDF\r\n\x1a\n";
const MAX_OBJECT: u64 = 1 << 30;
const MAX_AXIS: usize = 8192;
const MAX_LINKS: usize = 256;
const MAX_CHUNK: usize = 256 << 10;
const MAX_REGION: usize = 128 << 20;

/// A stable byte source. The caller pins the input version and supplies the
/// exact length. Successful reads must fill the whole supplied buffer.
pub trait RangeReader {
    fn len(&self) -> u64;

    fn is_empty(&self) -> bool {
        self.len() == 0
    }

    fn read_exact_at(&self, offset: u64, out: &mut [u8]) -> std::io::Result<()>;
}

impl RangeReader for &[u8] {
    fn len(&self) -> u64 {
        <[u8]>::len(self) as u64
    }

    fn read_exact_at(&self, offset: u64, out: &mut [u8]) -> std::io::Result<()> {
        let bytes = usize::try_from(offset)
            .ok()
            .and_then(|start| self.get(start..))
            .and_then(|tail| tail.get(..out.len()))
            .ok_or(std::io::ErrorKind::UnexpectedEof)?;
        out.copy_from_slice(bytes);
        Ok(())
    }
}

impl<T: RangeReader + ?Sized> RangeReader for &T {
    fn len(&self) -> u64 {
        (**self).len()
    }

    fn read_exact_at(&self, offset: u64, out: &mut [u8]) -> std::io::Result<()> {
        (**self).read_exact_at(offset, out)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SampleType {
    U8,
    I8,
    U16,
    I16,
    U32,
    I32,
    F32,
    F64,
}

impl SampleType {
    pub const fn width(self) -> usize {
        match self {
            Self::U8 | Self::I8 => 1,
            Self::U16 | Self::I16 => 2,
            Self::U32 | Self::I32 | Self::F32 => 4,
            Self::F64 => 8,
        }
    }
}

pub struct Hdf5<R> {
    reader: R,
    eof: u64,
    superblock_bytes: u64,
    chunk_k: usize,
    group_k: usize,
    leaf_k: usize,
    links: BTreeMap<String, u64>,
}

struct Chunk {
    address: u64,
    stored: usize,
}

pub struct Variable<'a, R> {
    file: &'a Hdf5<R>,
    sample_type: SampleType,
    shape: [usize; 2],
    chunk_shape: [usize; 2],
    chunk_bytes: usize,
    chunks: BTreeMap<[usize; 2], Chunk>,
    object: Object,
}

/// A GOES fixed-grid coordinate axis. Values are packed signed integers, with
/// exactly one affine scale and offset in the corresponding scalar attributes.
pub struct CoordinateAxis {
    pub packed: Vec<i16>,
    pub scale: FloatBits,
    pub offset: FloatBits,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum FloatBits {
    F32(u32),
    F64(u64),
}

impl<R: RangeReader> Hdf5<R> {
    pub fn open(reader: R) -> Result<Self> {
        let eof = reader.len();
        if !(9..=MAX_OBJECT).contains(&eof) {
            return Err(if eof < 9 { Error::Range } else { Error::Limit });
        }
        let prefix = read_at(&reader, 0, 9)?;
        if !prefix.starts_with(SIGNATURE) {
            return Err(Error::Malformed);
        }
        let version = prefix[8];
        let size = match version {
            0 => 96,
            1 => 100,
            2 | 3 => 48,
            _ => return Err(Error::Unsupported),
        };
        if eof < size as u64 {
            return Err(Error::Range);
        }
        let data = read_at(&reader, 0, size)?;
        let mut b = Bytes(&data[9..]);
        let mut file = Self {
            reader,
            eof,
            superblock_bytes: size as u64,
            chunk_k: 32,
            group_k: 16,
            leaf_k: 4,
            links: BTreeMap::new(),
        };
        let (root, cached_symbols) = if version <= 1 {
            b.zeros(4)?;
            if b.array::<2>()? != [8, 8] {
                return Err(Error::Unsupported);
            }
            b.zeros(1)?;
            file.leaf_k = k(b.u16()?)?;
            file.group_k = k(b.u16()?)?;
            b.zeros(4)?;
            if version == 1 {
                file.chunk_k = k(b.u16()?)?;
                b.zeros(2)?;
            }
            if b.u64()? != 0 || b.u64()? != UNDEFINED {
                return Err(Error::Unsupported);
            }
            let declared_eof = b.u64()?;
            if b.u64()? != UNDEFINED {
                return Err(Error::Unsupported);
            }
            if declared_eof != eof {
                return Err(Error::Range);
            }
            b.zeros(8)?;
            let (address, symbols) = tree::symbol_entry(&mut b)?;
            b.finish()?;
            (address, symbols)
        } else {
            checked_metadata(&data)?;
            if b.array::<3>()? != [8, 8, 0] || b.u64()? != 0 || b.u64()? != UNDEFINED {
                return Err(Error::Unsupported);
            }
            if b.u64()? != eof {
                return Err(Error::Range);
            }
            (b.u64()?, None)
        };
        let object = file.object(root)?;
        if object.datatype.is_some()
            || object.shape.is_some()
            || object.layout.is_some()
            || object.filters.is_some()
            || cached_symbols.is_some() && cached_symbols != object.symbols
        {
            return Err(Error::Malformed);
        }
        file.links = if let Some((tree, heap)) = object.symbols {
            if !object.links.is_empty() {
                return Err(Error::Unsupported);
            }
            file.symbols(tree, heap)?
        } else {
            object.links
        };
        for &address in file.links.values() {
            if address == root {
                return Err(Error::Cycle);
            }
            file.span(address, 1)?;
        }
        Ok(file)
    }

    /// Open a root-level rank-2 cloud variable and validate its bounded chunk index.
    pub fn variable(&self, key: &str) -> Result<Variable<'_, R>> {
        let mut object = self.named_object(key)?;
        let sample_type = object.datatype.ok_or(Error::Unsupported)?;
        let shape: [usize; 2] = object
            .shape
            .as_deref()
            .ok_or(Error::Malformed)?
            .try_into()
            .map_err(|_| Error::Unsupported)?;
        let Some(Layout::Chunked { address, dims }) = object.layout.take() else {
            return Err(Error::Unsupported);
        };
        let filters = object.filters.take().ok_or(Error::Unsupported)?;
        let width = sample_type.width();
        if dims[2] != width || filters.element_bytes != width {
            return Err(Error::Malformed);
        }
        let chunk_shape = [dims[0], dims[1]];
        let chunk_bytes = chunk_shape[0]
            .checked_mul(chunk_shape[1])
            .and_then(|samples| samples.checked_mul(width))
            .filter(|&bytes| bytes <= MAX_CHUNK)
            .ok_or(Error::Limit)?;
        let chunks = self.chunk_index(address, shape, chunk_shape, chunk_bytes)?;
        Ok(Variable {
            file: self,
            sample_type,
            shape,
            chunk_shape,
            chunk_bytes,
            chunks,
            object,
        })
    }

    /// Read a small, contiguous, rank-1 packed i16 coordinate axis named x or y.
    pub fn coordinate_axis(&self, key: &str) -> Result<CoordinateAxis> {
        if !matches!(key, "x" | "y") {
            return Err(Error::Unsupported);
        }
        let object = self.named_object(key)?;
        let Some(Layout::Contiguous { address, bytes }) = object.layout else {
            return Err(Error::Unsupported);
        };
        let Some([count]) = object.shape.as_deref() else {
            return Err(Error::Unsupported);
        };
        if object.datatype != Some(SampleType::I16)
            || object.filters.is_some()
            || bytes != (*count * 2) as u64
        {
            return Err(Error::Unsupported);
        }
        let scale = float_attr(&object, "scale_factor")?;
        let offset = float_attr(&object, "add_offset")?;
        let packed = self
            .fetch(address, *count * 2)?
            .chunks_exact(2)
            .map(|pair| i16::from_le_bytes([pair[0], pair[1]]))
            .collect();
        Ok(CoordinateAxis {
            packed,
            scale,
            offset,
        })
    }

    fn named_object(&self, key: &str) -> Result<Object> {
        name(key.as_bytes())?;
        let address = *self.links.get(key).ok_or(Error::NotFound)?;
        let object = self.object(address)?;
        if object.symbols.is_some() || !object.links.is_empty() {
            return Err(Error::Unsupported);
        }
        Ok(object)
    }

    fn span(&self, address: u64, count: usize) -> Result<Range<u64>> {
        let end = address.checked_add(count as u64).ok_or(Error::Range)?;
        if address < self.superblock_bytes || address == UNDEFINED || end > self.eof {
            return Err(Error::Range);
        }
        Ok(address..end)
    }

    fn fetch(&self, address: u64, count: usize) -> Result<Vec<u8>> {
        self.span(address, count)?;
        read_at(&self.reader, address, count)
    }
}

fn k(raw: u16) -> Result<usize> {
    if !(1..=64).contains(&raw) {
        return Err(Error::Unsupported);
    }
    Ok(usize::from(raw))
}

fn read_at(reader: &impl RangeReader, address: u64, count: usize) -> Result<Vec<u8>> {
    let mut out = vec![0; count];
    if !out.is_empty() {
        reader
            .read_exact_at(address, &mut out)
            .map_err(|_| Error::Read)?;
    }
    Ok(out)
}

fn float_attr(object: &Object, key: &str) -> Result<FloatBits> {
    let (sample_type, raw) = named_attribute(object, key)?;
    let mut b = Bytes(raw);
    match sample_type {
        SampleType::F32 => Ok(FloatBits::F32(b.u32()?)),
        SampleType::F64 => Ok(FloatBits::F64(b.u64()?)),
        _ => Err(Error::Unsupported),
    }
}

fn named_attribute<'a>(object: &'a Object, key: &str) -> Result<(SampleType, &'a [u8])> {
    scalar_attribute(object.attrs.get(key).ok_or(Error::NotFound)?)
}

impl<R: RangeReader> Variable<'_, R> {
    pub fn sample_type(&self) -> SampleType {
        self.sample_type
    }

    pub fn shape(&self) -> [usize; 2] {
        self.shape
    }

    pub fn chunk_shape(&self) -> [usize; 2] {
        self.chunk_shape
    }

    /// A supported inline scalar attribute as its little-endian wire bytes.
    pub fn attribute(&self, name: &str) -> Result<(SampleType, &[u8])> {
        named_attribute(&self.object, name)
    }

    /// Half-open rows and columns. Output is tightly packed row-major,
    /// little-endian sample bytes. Reads include only intersecting chunk data.
    pub fn read_region(&self, rows: Range<usize>, cols: Range<usize>) -> Result<Vec<u8>> {
        if rows.start >= rows.end
            || cols.start >= cols.end
            || rows.end > self.shape[0]
            || cols.end > self.shape[1]
        {
            return Err(Error::Range);
        }
        let [cy, cx] = self.chunk_shape;
        let width = self.sample_type.width();
        let stride = cols.len() * width;
        let bytes = rows
            .len()
            .checked_mul(stride)
            .filter(|&bytes| bytes <= MAX_REGION)
            .ok_or(Error::Limit)?;
        let mut out = vec![0; bytes];
        for chunk_y in (rows.start / cy)..=((rows.end - 1) / cy) {
            for chunk_x in (cols.start / cx)..=((cols.end - 1) / cx) {
                let y = chunk_y * cy;
                let x = chunk_x * cx;
                let chunk = self.chunks.get(&[y, x]).ok_or(Error::MissingChunk)?;
                let stored = self.file.fetch(chunk.address, chunk.stored)?;
                let raw = inflate_chunk(&stored, self.chunk_bytes, width)?;
                let left = x.max(cols.start);
                let right = (x + cx).min(cols.end);
                let bytes = (right - left) * width;
                for row in y.max(rows.start)..(y + cy).min(rows.end) {
                    let src = ((row - y) * cx + left - x) * width;
                    let dst = (row - rows.start) * stride + (left - cols.start) * width;
                    out[dst..dst + bytes].copy_from_slice(&raw[src..src + bytes]);
                }
            }
        }
        Ok(out)
    }
}

fn inflate_chunk(stored: &[u8], bytes: usize, width: usize) -> Result<Vec<u8>> {
    // One byte of headroom lets miniz finish processing the trailer, while a
    // bomb still cannot expand beyond the fixed tile bound plus one byte.
    let mut shuffled = vec![0; bytes + 1];
    let flags = inflate_flags::TINFL_FLAG_PARSE_ZLIB_HEADER
        | inflate_flags::TINFL_FLAG_USING_NON_WRAPPING_OUTPUT_BUF;
    let (status, used, written) = decompress(
        &mut DecompressorOxide::new(),
        stored,
        &mut shuffled,
        0,
        flags,
    );
    if status != TINFLStatus::Done || used != stored.len() || written != bytes {
        return Err(Error::Compression);
    }
    shuffled.truncate(bytes);
    if width == 1 {
        return Ok(shuffled);
    }
    let count = bytes / width;
    let mut raw = vec![0; bytes];
    for (index, sample) in raw.chunks_exact_mut(width).enumerate() {
        for (lane, byte) in sample.iter_mut().enumerate() {
            *byte = shuffled[lane * count + index];
        }
    }
    Ok(raw)
}
