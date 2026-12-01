use std::collections::{BTreeMap, BTreeSet};

use super::bytes::{checked_metadata, name, unique, Bytes, UNDEFINED};
use super::{Hdf5, RangeReader, SampleType, MAX_AXIS};
use crate::{Error, Result};

const MAX_HEADER_BYTES: usize = 1 << 20;
const MAX_HEADER_BLOCKS: usize = 32;
const MAX_MESSAGES: usize = 4096;

#[derive(Default)]
pub(super) struct Object {
    pub datatype: Option<SampleType>,
    pub shape: Option<Vec<usize>>,
    pub layout: Option<Layout>,
    pub filters: Option<Filters>,
    pub symbols: Option<(u64, u64)>,
    pub links: BTreeMap<String, u64>,
    pub attrs: BTreeMap<String, Vec<u8>>,
}

pub(super) enum Layout {
    Contiguous { address: u64, bytes: u64 },
    Chunked { address: u64, dims: Vec<usize> },
}

pub(super) struct Filters {
    pub element_bytes: usize,
}

#[derive(Clone, Copy)]
struct HeaderFormat {
    legacy: bool,
    track_order: bool,
}

impl HeaderFormat {
    fn message_head(self) -> usize {
        if self.legacy {
            8
        } else if self.track_order {
            6
        } else {
            4
        }
    }
}

impl<R: RangeReader> Hdf5<R> {
    pub(super) fn object(&self, address: u64) -> Result<Object> {
        let prefix = self.fetch(address, 6)?;
        let (format, size, initial, declared_count) = if prefix.starts_with(b"OHDR") {
            let [version, flags] = prefix[4..6] else {
                return Err(Error::Malformed);
            };
            if version != 2 || flags & !0x3f != 0 || flags & 8 != 0 && flags & 4 == 0 {
                return Err(Error::Unsupported);
            }
            let width = 1 << (flags & 3);
            let header_len = 6
                + (if flags & 0x20 != 0 { 16 } else { 0 })
                + (if flags & 0x10 != 0 { 4 } else { 0 })
                + width;
            let head = self.fetch(address, header_len)?;
            let size = variable_uint(&head[header_len - width..])?;
            (
                HeaderFormat {
                    legacy: false,
                    track_order: flags & 4 != 0,
                },
                size,
                header_len,
                None,
            )
        } else {
            let head = self.fetch(address, 16)?;
            let mut b = Bytes(&head);
            if b.byte()? != 1 {
                return Err(Error::Unsupported);
            }
            b.zeros(1)?;
            let count = usize::from(b.u16()?);
            if b.u32()? == 0 {
                return Err(Error::Malformed);
            }
            let size = u64::from(b.u32()?);
            b.zeros(4)?;
            (
                HeaderFormat {
                    legacy: true,
                    track_order: false,
                },
                size,
                16,
                Some(count),
            )
        };

        let size = usize::try_from(size).map_err(|_| Error::Limit)?;
        let mut total = initial + size.min(MAX_HEADER_BYTES) + if format.legacy { 0 } else { 4 };
        if size > MAX_HEADER_BYTES || total > MAX_HEADER_BYTES {
            return Err(Error::Limit);
        }
        let mut object = Object::default();
        let mut count = 0;
        let mut pending = Vec::new();
        let body = if format.legacy {
            self.fetch(
                address.checked_add(initial as u64).ok_or(Error::Range)?,
                size,
            )?
        } else {
            self.fetch(address, total)?
        };
        let messages = if format.legacy {
            &body
        } else {
            &checked_metadata(&body)?[initial..]
        };
        parse_messages(messages, format, &mut object, &mut pending, &mut count)?;

        let mut spans = vec![self.span(address, total)?];
        let mut visited = BTreeSet::from([address]);
        while let Some((offset, len)) = pending.pop() {
            if !visited.insert(offset) {
                return Err(Error::Cycle);
            }
            if visited.len() > MAX_HEADER_BLOCKS || len == 0 || len > MAX_HEADER_BYTES - total {
                return Err(Error::Limit);
            }
            total += len;
            let span = self.span(offset, len)?;
            if spans
                .iter()
                .any(|other| span.start < other.end && other.start < span.end)
            {
                return Err(Error::Malformed);
            }
            spans.push(span);
            let body = self.fetch(offset, len)?;
            let messages = if format.legacy {
                &body
            } else {
                checked_metadata(&body)?
                    .strip_prefix(b"OCHK")
                    .ok_or(Error::Malformed)?
            };
            parse_messages(messages, format, &mut object, &mut pending, &mut count)?;
        }
        if declared_count.is_some_and(|expected| expected != count) {
            return Err(Error::Malformed);
        }
        Ok(object)
    }
}

fn parse_messages(
    data: &[u8],
    format: HeaderFormat,
    object: &mut Object,
    pending: &mut Vec<(u64, usize)>,
    count: &mut usize,
) -> Result<()> {
    let mut b = Bytes(data);
    while b.0.len() >= format.message_head() {
        *count += 1;
        if *count > MAX_MESSAGES {
            return Err(Error::Limit);
        }
        let tag = if format.legacy {
            b.u16()?
        } else {
            u16::from(b.byte()?)
        };
        let len = usize::from(b.u16()?);
        let flags = b.byte()?;
        if flags & 2 != 0 {
            return Err(Error::Unsupported);
        }
        if format.legacy {
            b.zeros(3)?;
            if len % 8 != 0 {
                return Err(Error::Malformed);
            }
        } else if format.track_order {
            b.take(2)?;
        }
        let raw = b.take(len)?;
        let mut msg = Bytes(raw);
        match tag {
            // Inert metadata. In particular, DIMENSION_LIST lives inside an
            // attribute and its variable-length references are never followed.
            0 | 4 | 5 | 10 | 13 | 14 | 18 | 22 => {}
            1 => unique(&mut object.shape, dataspace(msg)?)?,
            2 | 21 => storage_info(msg, tag == 21)?,
            3 => unique(&mut object.datatype, datatype(msg)?)?,
            6 => {
                let (key, address) = link(msg)?;
                if object.links.len() >= super::MAX_LINKS {
                    return Err(Error::Limit);
                }
                if object.links.insert(key.to_owned(), address).is_some() {
                    return Err(Error::Malformed);
                }
            }
            8 => unique(&mut object.layout, layout(msg)?)?,
            11 => unique(&mut object.filters, filters(msg)?)?,
            12 => {
                let (key, _, _, _) = attribute(raw)?;
                if object.attrs.insert(key.to_owned(), raw.to_vec()).is_some() {
                    return Err(Error::Malformed);
                }
            }
            16 => {
                let address = msg.u64()?;
                let len = usize::try_from(msg.u64()?).map_err(|_| Error::Limit)?;
                msg.finish()?;
                if pending.len() >= MAX_HEADER_BLOCKS {
                    return Err(Error::Limit);
                }
                pending.push((address, len));
            }
            17 => {
                let tree = msg.u64()?;
                let heap = msg.u64()?;
                msg.finish()?;
                unique(&mut object.symbols, (tree, heap))?;
            }
            _ => return Err(Error::Unsupported),
        }
    }
    if format.legacy {
        b.finish()
    } else {
        b.padding()
    }
}

pub(super) fn variable_uint(bytes: &[u8]) -> Result<u64> {
    let mut full = [0; 8];
    full.get_mut(..bytes.len())
        .ok_or(Error::Malformed)?
        .copy_from_slice(bytes);
    Ok(u64::from_le_bytes(full))
}

fn link(mut b: Bytes<'_>) -> Result<(&str, u64)> {
    if b.byte()? != 1 {
        return Err(Error::Unsupported);
    }
    let flags = b.byte()?;
    if flags & !31 != 0 || flags & 8 != 0 && b.byte()? != 0 {
        return Err(Error::Unsupported);
    }
    if flags & 4 != 0 {
        b.take(8)?;
    }
    if flags & 16 != 0 && b.byte()? > 1 {
        return Err(Error::Unsupported);
    }
    let len = variable_uint(b.take(1 << (flags & 3))?)?;
    if len > 255 {
        return Err(Error::Limit);
    }
    let key = name(b.take(len as usize)?)?;
    let address = b.u64()?;
    b.padding()?;
    Ok((key, address))
}

fn storage_info(mut b: Bytes<'_>, attribute: bool) -> Result<()> {
    let version = b.byte()?;
    let flags = b.byte()?;
    if version != 0 || flags > 3 || flags == 2 {
        return Err(Error::Unsupported);
    }
    if flags & 1 != 0 {
        b.take(if attribute { 2 } else { 8 })?;
    }
    if b.u64()? != UNDEFINED || b.u64()? != UNDEFINED {
        return Err(Error::Unsupported);
    }
    if flags & 2 != 0 && b.u64()? != UNDEFINED {
        return Err(Error::Unsupported);
    }
    b.padding()
}

fn dataspace(mut b: Bytes<'_>) -> Result<Vec<usize>> {
    let version = b.byte()?;
    let rank = usize::from(b.byte()?);
    let flags = b.byte()?;
    if rank > 2 || flags > 1 {
        return Err(Error::Unsupported);
    }
    match version {
        1 => b.zeros(5)?,
        2 if b.byte()? == u8::from(rank != 0) => {}
        _ => return Err(Error::Unsupported),
    }
    let mut shape = Vec::with_capacity(rank);
    for _ in 0..rank {
        let dim = b.u64()?;
        if dim == 0 || dim > MAX_AXIS as u64 {
            return Err(Error::Limit);
        }
        shape.push(dim as usize);
    }
    if flags == 1 {
        for &dim in &shape {
            let max = b.u64()?;
            if max < dim as u64 || max > MAX_AXIS as u64 {
                return Err(Error::Limit);
            }
        }
    }
    b.padding()?;
    Ok(shape)
}

fn datatype(mut b: Bytes<'_>) -> Result<SampleType> {
    let kind = b.byte()?;
    if !(1..=3).contains(&(kind >> 4)) {
        return Err(Error::Unsupported);
    }
    let flags = b.array::<3>()?;
    let size = b.u32()?;
    let bit_offset = b.u16()?;
    let precision = b.u16()?;
    if !matches!(size, 1 | 2 | 4 | 8) || bit_offset != 0 || u32::from(precision) != size * 8 {
        return Err(Error::Unsupported);
    }
    let ty = match (kind & 15, flags, size) {
        (0, [0, 0, 0], 1) => SampleType::U8,
        (0, [8, 0, 0], 1) => SampleType::I8,
        (0, [0, 0, 0], 2) => SampleType::U16,
        (0, [8, 0, 0], 2) => SampleType::I16,
        (0, [0, 0, 0], 4) => SampleType::U32,
        (0, [8, 0, 0], 4) => SampleType::I32,
        (1, [32, 31, 0], 4) if b.array::<8>()? == [23, 8, 0, 23, 127, 0, 0, 0] => SampleType::F32,
        (1, [32, 63, 0], 8) if b.array::<8>()? == [52, 11, 0, 52, 255, 3, 0, 0] => SampleType::F64,
        _ => return Err(Error::Unsupported),
    };
    b.padding()?;
    Ok(ty)
}

fn layout(mut b: Bytes<'_>) -> Result<Layout> {
    if b.byte()? != 3 {
        return Err(Error::Unsupported);
    }
    let layout = match b.byte()? {
        1 => Layout::Contiguous {
            address: b.u64()?,
            bytes: b.u64()?,
        },
        2 => {
            let rank = b.byte()?;
            if rank != 3 {
                return Err(Error::Unsupported);
            }
            let address = b.u64()?;
            let mut dims = Vec::with_capacity(usize::from(rank));
            for _ in 0..rank {
                let dim = b.u32()? as usize;
                if dim == 0 || dim > MAX_AXIS {
                    return Err(Error::Limit);
                }
                dims.push(dim);
            }
            Layout::Chunked { address, dims }
        }
        _ => return Err(Error::Unsupported),
    };
    b.padding()?;
    Ok(layout)
}

fn filters(mut b: Bytes<'_>) -> Result<Filters> {
    let version = b.byte()?;
    let count = b.byte()?;
    if !matches!(version, 1 | 2) || count != 2 {
        return Err(Error::Unsupported);
    }
    if version == 1 {
        b.zeros(6)?;
    }
    let mut values = [0; 2];
    for (i, id) in [2, 1].into_iter().enumerate() {
        if b.u16()? != id {
            return Err(Error::Unsupported);
        }
        let name_len = if version == 1 {
            usize::from(b.u16()?)
        } else {
            0
        };
        let flags = b.u16()?;
        if flags & !1 != 0 || b.u16()? != 1 || name_len > 8 || name_len % 8 != 0 {
            return Err(Error::Unsupported);
        }
        if name_len != 0 {
            let label = if id == 2 { b"shuffle\0" } else { b"deflate\0" };
            if b.take(name_len)? != label {
                return Err(Error::Unsupported);
            }
        }
        values[i] = b.u32()?;
        if version == 1 {
            b.zeros(4)?;
        }
    }
    if !matches!(values[0], 1 | 2 | 4) || values[1] > 9 {
        return Err(Error::Unsupported);
    }
    b.padding()?;
    Ok(Filters {
        element_bytes: values[0] as usize,
    })
}

type Attribute<'a> = (&'a str, &'a [u8], &'a [u8], &'a [u8]);

fn attribute(raw: &[u8]) -> Result<Attribute<'_>> {
    let mut b = Bytes(raw);
    let version = b.byte()?;
    let flags = b.byte()?;
    if !matches!(version, 1..=3) || flags != 0 {
        return Err(Error::Unsupported);
    }
    let sizes = [
        usize::from(b.u16()?),
        usize::from(b.u16()?),
        usize::from(b.u16()?),
    ];
    if version == 3 && b.byte()? > 1 {
        return Err(Error::Unsupported);
    }
    let mut fields = [&[][..]; 3];
    for (field, size) in fields.iter_mut().zip(sizes) {
        *field = b.take(size)?;
        if version == 1 {
            b.take(size.next_multiple_of(8) - size)?;
        }
    }
    let key = name(fields[0].strip_suffix(&[0]).ok_or(Error::Malformed)?)?;
    Ok((key, fields[1], fields[2], b.0))
}

pub(super) fn scalar_attribute(raw: &[u8]) -> Result<(SampleType, &[u8])> {
    let (_, ty, space, raw) = attribute(raw)?;
    let ty = datatype(Bytes(ty))?;
    let shape = dataspace(Bytes(space))?;
    if !shape.is_empty() && shape != [1] {
        return Err(Error::Unsupported);
    }
    let mut b = Bytes(raw);
    let value = b.take(ty.width())?;
    b.padding()?;
    Ok((ty, value))
}
