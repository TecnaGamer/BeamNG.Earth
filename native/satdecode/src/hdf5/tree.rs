use std::collections::{BTreeMap, BTreeSet};
use std::ops::Range;

use super::bytes::{name, Bytes, UNDEFINED};
use super::{Chunk, Hdf5, RangeReader, MAX_LINKS};
use crate::{Error, Result};

const MAX_NODES: usize = 512;
const MAX_LEVEL: u8 = 8;
const MAX_CHUNKS: usize = 8192;
const MAX_HEAP: u64 = 64 << 10;
const TREE_HEADER: usize = 24;
const CHUNK_KEY: usize = 32;

struct Node {
    level: u8,
    count: usize,
    body: Vec<u8>,
    span: Range<u64>,
    siblings: [u64; 2],
}

#[derive(Clone, Copy)]
struct Key {
    stored: usize,
    mask: u32,
    origin: [u64; 3],
}

impl Key {
    fn read(b: &mut Bytes<'_>) -> Result<Self> {
        Ok(Self {
            stored: b.u32()? as usize,
            mask: b.u32()?,
            origin: [b.u64()?, b.u64()?, b.u64()?],
        })
    }
}

impl<R: RangeReader> Hdf5<R> {
    fn tree_node(&self, address: u64, kind: u8, k: usize, key_bytes: usize) -> Result<Node> {
        let head = self.fetch(address, TREE_HEADER)?;
        let mut b = Bytes(&head);
        if b.array::<4>()? != *b"TREE" || b.byte()? != kind {
            return Err(Error::Malformed);
        }
        let level = b.byte()?;
        let count = usize::from(b.u16()?);
        if level > MAX_LEVEL || count > 2 * k || count == 0 {
            return Err(Error::Malformed);
        }
        let siblings = [b.u64()?, b.u64()?];
        for sibling in siblings {
            if sibling == address {
                return Err(Error::Cycle);
            }
            if sibling != UNDEFINED {
                self.span(sibling, TREE_HEADER)?;
            }
        }
        let size = count * (key_bytes + 8) + key_bytes;
        let span = self.span(address, TREE_HEADER + size)?;
        let body = self.fetch(address + TREE_HEADER as u64, size)?;
        Ok(Node {
            level,
            count,
            body,
            span,
            siblings,
        })
    }

    pub(super) fn chunk_index(
        &self,
        address: u64,
        shape: [usize; 2],
        chunk_shape: [usize; 2],
        chunk_bytes: usize,
    ) -> Result<BTreeMap<[usize; 2], Chunk>> {
        let expected = shape[0].div_ceil(chunk_shape[0]) * shape[1].div_ceil(chunk_shape[1]);
        if expected > MAX_CHUNKS {
            return Err(Error::Limit);
        }
        let mut chunks = BTreeMap::new();
        let mut seen = BTreeSet::from([address]);
        let mut spans = Vec::new();
        let mut siblings = BTreeMap::new();
        let mut pending = vec![(address, None)];
        while let Some((offset, parent)) = pending.pop() {
            let node = self.tree_node(offset, 1, self.chunk_k, CHUNK_KEY)?;
            siblings.insert(offset, (node.level, node.siblings));
            spans.push(node.span);
            let mut b = Bytes(&node.body);
            let mut left = Key::read(&mut b)?;
            let first = left.origin;
            if let Some((level, low, _)) = parent {
                if node.level != level || first < low {
                    return Err(Error::Malformed);
                }
            }
            for _ in 0..node.count {
                let child = b.u64()?;
                let right = Key::read(&mut b)?;
                if left.origin >= right.origin {
                    return Err(Error::Malformed);
                }
                if node.level != 0 {
                    Self::visit_tree(&mut seen, child)?;
                    pending.push((child, Some((node.level - 1, left.origin, right.origin))));
                } else {
                    let [y, x, lane] = left.origin;
                    if lane != 0
                        || y >= shape[0] as u64
                        || x >= shape[1] as u64
                        || y % chunk_shape[0] as u64 != 0
                        || x % chunk_shape[1] as u64 != 0
                    {
                        return Err(Error::Malformed);
                    }
                    if left.mask != 0 {
                        return Err(Error::Unsupported);
                    }
                    // zlib's compressBound plus a small allowance for encoders
                    // that divide a stream differently than zlib does.
                    if left.stored < 6 || left.stored > chunk_bytes + chunk_bytes / 256 + 64 {
                        return Err(Error::Limit);
                    }
                    spans.push(self.span(child, left.stored)?);
                    let chunk = Chunk {
                        address: child,
                        stored: left.stored,
                    };
                    if chunks.insert([y as usize, x as usize], chunk).is_some() {
                        return Err(Error::Malformed);
                    }
                }
                left = right;
            }
            if parent.is_some_and(|(_, _, high)| left.origin > high) {
                return Err(Error::Malformed);
            }
        }
        spans.sort_unstable_by_key(|span| span.start);
        if spans.windows(2).any(|pair| pair[0].end > pair[1].start) {
            return Err(Error::Malformed);
        }
        validate_siblings(&siblings)?;
        Ok(chunks)
    }

    fn visit_tree(seen: &mut BTreeSet<u64>, address: u64) -> Result<()> {
        if !seen.insert(address) {
            return Err(Error::Cycle);
        }
        if seen.len() > MAX_NODES {
            return Err(Error::Limit);
        }
        Ok(())
    }

    pub(super) fn symbols(&self, tree: u64, heap: u64) -> Result<BTreeMap<String, u64>> {
        let head = self.fetch(heap, 32)?;
        let mut b = Bytes(&head);
        if b.array::<4>()? != *b"HEAP" {
            return Err(Error::Malformed);
        }
        b.zeros(4)?;
        let len = b.u64()?;
        if len == 0 || len > MAX_HEAP {
            return Err(Error::Limit);
        }
        b.take(8)?; // Free-list pointer, never followed.
        let heap = self.fetch(b.u64()?, len as usize)?;
        if heap.first() != Some(&0) {
            return Err(Error::Malformed);
        }

        let mut links = BTreeMap::new();
        let mut seen = BTreeSet::from([tree]);
        let mut siblings = BTreeMap::new();
        let mut pending = vec![(tree, None)];
        while let Some((address, expected_level)) = pending.pop() {
            let node = self.tree_node(address, 0, self.group_k, 8)?;
            siblings.insert(address, (node.level, node.siblings));
            if expected_level.is_some_and(|level| level != node.level) {
                return Err(Error::Malformed);
            }
            let mut b = Bytes(&node.body);
            let mut left = heap_string(&heap, b.u64()?)?;
            for _ in 0..node.count {
                let child = b.u64()?;
                let right = heap_string(&heap, b.u64()?)?;
                if left >= right {
                    return Err(Error::Malformed);
                }
                Self::visit_tree(&mut seen, child)?;
                if node.level == 0 {
                    self.symbol_node(child, &heap, left, right, &mut links)?;
                } else {
                    pending.push((child, Some(node.level - 1)));
                }
                left = right;
            }
        }
        validate_siblings(&siblings)?;
        Ok(links)
    }

    fn symbol_node(
        &self,
        address: u64,
        heap: &[u8],
        low: &[u8],
        high: &[u8],
        links: &mut BTreeMap<String, u64>,
    ) -> Result<()> {
        let head = self.fetch(address, 8)?;
        let mut b = Bytes(&head);
        if b.array::<4>()? != *b"SNOD" || b.byte()? != 1 {
            return Err(Error::Malformed);
        }
        b.zeros(1)?;
        let count = usize::from(b.u16()?);
        if count == 0 || count > 2 * self.leaf_k || links.len() + count > MAX_LINKS {
            return Err(Error::Limit);
        }
        let body = self.fetch(address + 8, count * 40)?;
        let mut b = Bytes(&body);
        let mut last = low;
        for _ in 0..count {
            let key = heap_string(heap, b.u64()?)?;
            if key <= last || key > high {
                return Err(Error::Malformed);
            }
            last = key;
            let (address, _) = symbol_entry(&mut b)?;
            if links.insert(name(key)?.to_owned(), address).is_some() {
                return Err(Error::Malformed);
            }
        }
        Ok(())
    }
}

fn validate_siblings(nodes: &BTreeMap<u64, (u8, [u64; 2])>) -> Result<()> {
    for (&address, &(level, siblings)) in nodes {
        for (side, sibling) in siblings.into_iter().enumerate() {
            if sibling != UNDEFINED {
                let &(neighbor_level, neighbor) = nodes.get(&sibling).ok_or(Error::Malformed)?;
                if neighbor_level != level || neighbor[1 - side] != address {
                    return Err(Error::Malformed);
                }
            }
        }
    }
    let mut visited = BTreeSet::new();
    for (&address, &(_, [left, _])) in nodes {
        if left == UNDEFINED {
            let mut next = address;
            while let Some(&(_, [_, right])) = nodes.get(&next) {
                if !visited.insert(next) {
                    return Err(Error::Cycle);
                }
                next = right;
            }
        }
    }
    if visited.len() != nodes.len() {
        return Err(Error::Cycle);
    }
    Ok(())
}

/// HDF5 v1 symbol entry after the already-read local-heap name offset.
pub(super) fn symbol_entry(b: &mut Bytes<'_>) -> Result<(u64, Option<(u64, u64)>)> {
    let address = b.u64()?;
    let cache = b.u32()?;
    b.zeros(4)?;
    let scratch = (b.u64()?, b.u64()?);
    match cache {
        0 => Ok((address, None)),
        1 => Ok((address, Some(scratch))),
        _ => Err(Error::Unsupported),
    }
}

fn heap_string(heap: &[u8], offset: u64) -> Result<&[u8]> {
    let offset = usize::try_from(offset).map_err(|_| Error::Range)?;
    let tail = heap.get(offset..).ok_or(Error::Range)?;
    let end = tail
        .iter()
        .take(256)
        .position(|&byte| byte == 0)
        .ok_or(Error::Malformed)?;
    Ok(&tail[..end])
}
