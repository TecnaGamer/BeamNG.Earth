//! PMTiles archive reads for a single immutable release. Directory
//! offsets and compressed tile bodies never cross archive instances.
use crate::{
    map_bytes::{Source, MAX_READ},
    map_layers::Layer,
    pmtiles::{
        archive::{self as codec, Entry, Header},
        Key, Output,
    },
    tile_plan::{self, Span},
};
use std::{
    collections::{BTreeMap, HashMap},
    ops::Range,
    sync::Arc,
};

pub(crate) const HEAD: u64 = 16384;
const GAP: u64 = 64 << 10;
const TABLE_LIMIT: usize = 16 << 20;
const MERGED_LIMIT: u64 = 8 << 20;

struct Cache<T> {
    entries: HashMap<Span, (Arc<Vec<T>>, u64)>,
    ages: BTreeMap<u64, Span>,
    tick: u64,
    bytes: usize,
    limit: usize,
    count: usize,
}

impl<T> Cache<T> {
    fn new(limit: usize, count: usize) -> Self {
        Self {
            entries: HashMap::new(),
            ages: BTreeMap::new(),
            tick: 0,
            bytes: 0,
            limit,
            count,
        }
    }
    fn get(&mut self, key: Span) -> Option<Arc<Vec<T>>> {
        let (data, age) = self.entries.get_mut(&key)?;
        self.ages.remove(age);
        self.tick = self.tick.wrapping_add(1);
        *age = self.tick;
        self.ages.insert(*age, key);
        Some(Arc::clone(data))
    }
    fn put(&mut self, key: Span, data: Vec<T>) -> Arc<Vec<T>> {
        let value = Arc::new(data);
        let cost = value.capacity() * size_of::<T>();
        if self.count == 0 || self.limit == 0 || cost > self.limit {
            return value;
        }
        // Calls follow a miss and no cache lock is held across external I/O.
        while self.bytes > self.limit - cost || self.entries.len() >= self.count {
            let (_, old) = self.ages.pop_first().unwrap();
            let (v, _) = self.entries.remove(&old).unwrap();
            self.bytes -= v.capacity() * size_of::<T>();
        }
        self.tick = self.tick.wrapping_add(1);
        self.entries.insert(key, (Arc::clone(&value), self.tick));
        self.ages.insert(self.tick, key);
        self.bytes += cost;
        value
    }
}

/// What an archive has to hold.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// Vector tiles, plain or gzip.
    Vector,
    /// WebP heights, not compressed, as server/mtarchive.py reads them: an
    /// entry of length 0 is an absent tile, and leaves are read in file order.
    Elevation,
    /// The project's map cells (server/bnwt.py, Part), not compressed again.
    Cells,
}

/// Read header, directories and data through the same source. Supply
/// a separate reader per archive and discard it after a revision change.
pub struct Archive<S> {
    source: S,
    kind: Kind,
    prefix: Vec<u8>,
    header: Header,
    root: Arc<Vec<Entry>>,
    leaves: Cache<Entry>,
    bodies: Cache<u8>,
}

fn read<S: Source>(source: &mut S, prefix: &[u8], range: Range<u64>) -> Result<Vec<u8>, String> {
    let size = range
        .end
        .checked_sub(range.start)
        .ok_or("invalid archive range")?;
    if size > MAX_READ {
        return Err("archive range exceeds budget".into());
    }
    if range.end <= prefix.len() as u64 {
        return Ok(prefix[range.start as usize..range.end as usize].to_vec());
    }
    let data = source.read(range, false)?;
    if data.len() as u64 != size {
        return Err("incomplete archive range".into());
    }
    Ok(data)
}

impl<S: Source> Archive<S> {
    pub fn open(source: S) -> Result<Self, String> {
        Self::with_limits(source, 16 << 20, 24 << 20)
    }
    /// The two byte limits cover retained decoded leaf entries and stored
    /// tile bodies. The header prefix, root and active requests are separate.
    pub fn with_limits(source: S, leaf_bytes: usize, tile_bytes: usize) -> Result<Self, String> {
        Self::of_kind(Kind::Vector, source, leaf_bytes, tile_bytes)
    }
    pub fn of_kind(
        kind: Kind,
        mut source: S,
        leaf_bytes: usize,
        tile_bytes: usize,
    ) -> Result<Self, String> {
        let prefix = source.read(0..HEAD, true)?;
        if prefix.len() > HEAD as usize {
            return Err("archive prefix too large".into());
        }
        let h = Header::parse(&prefix)?;
        let (tiles, what) = match kind {
            Kind::Vector => (
                matches!(h.tile_compression, 1 | 2) && h.tile_type == 1,
                "vector",
            ),
            Kind::Elevation => ((h.tile_compression, h.tile_type) == (1, 4), "elevation"),
            Kind::Cells => ((h.tile_compression, h.tile_type) == (1, 0), "cell"),
        };
        if !matches!(h.internal_compression, 1 | 2) || !tiles {
            return Err(format!("unsupported {what} archive"));
        }
        let end = h
            .root_offset
            .checked_add(h.root_length)
            .ok_or("root offset overflow")?;
        let root = if end <= prefix.len() as u64 {
            codec::directory_limited(&prefix[h.root_offset as usize..end as usize], TABLE_LIMIT)?
        } else {
            codec::directory_limited(
                &read(&mut source, &prefix, h.root_offset..end)?,
                TABLE_LIMIT,
            )?
        };
        Ok(Self {
            source,
            kind,
            prefix,
            header: h,
            root: Arc::new(root),
            leaves: Cache::new(leaf_bytes, 256),
            bodies: Cache::new(tile_bytes, 4096),
        })
    }

    pub fn source(&self) -> &S {
        &self.source
    }

    pub fn header(&self) -> &Header {
        &self.header
    }

    pub fn cached_bytes(&self) -> (usize, usize) {
        (self.leaves.bytes, self.bodies.bytes)
    }

    pub fn clear(&mut self) {
        self.leaves = Cache::new(self.leaves.limit, self.leaves.count);
        self.bodies = Cache::new(self.bodies.limit, self.bodies.count);
    }

    /// Locate duplicate and absent keys in their original order. Read
    /// each distinct leaf once per level, including when retention is off.
    pub fn locate(&mut self, keys: &[Key]) -> Result<Vec<Option<Span>>, String> {
        if !self.source.valid() {
            return Err("archive changed".into());
        }
        let ids = keys
            .iter()
            .map(|&(z, x, y)| {
                codec::checked_tile_id(z, x as u64, y as u64).ok_or("invalid tile key")
            })
            .collect::<Result<Vec<_>, _>>()?;
        let (h, kind) = (self.header, self.kind);
        tile_plan::locate(
            ids,
            Arc::clone(&self.root),
            h.data_offset,
            |dir, requests| {
                requests
                    .iter()
                    .map(|&(_, id)| {
                        let Some(entry) = codec::find(dir, id) else {
                            return Ok(None);
                        };
                        if kind == Kind::Elevation && entry.length == 0 {
                            return Ok(None);
                        }
                        h.byte_range(entry).ok_or("entry outside archive section")?;
                        if !(1..=MAX_READ).contains(&entry.length) {
                            return Err("archive entry exceeds budget".into());
                        }
                        Ok(Some(entry.location()))
                    })
                    .collect::<Result<Vec<_>, String>>()
            },
            |wanted| {
                let mut order: Vec<(usize, Span)> = wanted.into_iter().enumerate().collect();
                if kind != Kind::Vector {
                    order.sort_by_key(|&(_, span)| span);
                }
                let tables: Result<BTreeMap<_, _>, String> = order
                    .into_iter()
                    .map(|(i, key)| {
                        if let Some(hit) = self.leaves.get(key) {
                            return Ok((i, hit));
                        }
                        // Each span already passed the leaf section bounds check.
                        let start = h.leaf_offset + key.0;
                        let stored = read(&mut self.source, &self.prefix, start..start + key.1)?;
                        let table = codec::directory_limited(&stored, TABLE_LIMIT)?;
                        Ok((i, self.leaves.put(key, table)))
                    })
                    .collect();
                Ok(tables?.into_values().collect())
            },
        )
        .map_err(|e| match e {
            tile_plan::Error::Callback(e) => e,
            tile_plan::Error::Depth => "archive directories exceed four levels".into(),
            tile_plan::Error::Offset => "archive data offset overflow".into(),
            tile_plan::Error::Count => "wrong archive response count".into(),
        })
    }

    /// Compressed bodies, shared by reference for duplicate keys and
    /// different tile IDs that point into the same data run.
    pub fn shared(&mut self, keys: &[Key]) -> Result<Vec<Arc<Vec<u8>>>, String> {
        let mut spans = self.locate(keys)?;
        let absent = Arc::new(Vec::new());
        let mut output = vec![absent; spans.len()];
        // Deduplicate before merging ranges. An individual tile can exceed
        // both the merge limit and the retention budget.
        let mut unique = HashMap::new();
        let mut duplicates = Vec::new();
        for (idx, span) in spans.iter_mut().enumerate() {
            let Some(key) = *span else {
                continue;
            };
            if let Some(&j) = unique.get(&key) {
                duplicates.push((idx, j));
                *span = None;
            } else {
                unique.insert(key, idx);
                if let Some(hit) = self.bodies.get(key) {
                    output[idx] = hit;
                    *span = None;
                }
            }
        }
        let runs = tile_plan::plan(&spans, GAP, |o, l, g, _| {
            codec::ranges(o, l, g, MERGED_LIMIT)
        });
        for (lo, hi, indices) in runs {
            let bytes = read(&mut self.source, &self.prefix, lo..hi)?;
            if let [i] = indices[..] {
                output[i] = self.bodies.put(spans[i].unwrap(), bytes);
                continue;
            }
            for i in indices {
                let key = spans[i].unwrap();
                let start = (key.0 - lo) as usize;
                output[i] = self
                    .bodies
                    .put(key, bytes[start..start + key.1 as usize].to_vec());
            }
        }
        for (i, j) in duplicates {
            output[i] = Arc::clone(&output[j]);
        }
        Ok(output)
    }

    pub fn tiles(&mut self, keys: &[Key]) -> Result<Vec<Vec<u8>>, String> {
        Ok(self
            .shared(keys)?
            .into_iter()
            .map(Arc::unwrap_or_clone)
            .collect())
    }

    /// Use the archive for layer.theme(). PMTiles headers carry the tile
    /// format but no authoritative Overture theme identifier.
    pub fn query(&mut self, cell: Key, layer: Layer) -> Result<Output, String> {
        layer.query(cell, String::new(), &mut |keys| self.tiles(keys))
    }

    pub fn roads(&mut self, cell: Key) -> Result<Output, String> {
        self.query(cell, Layer::Roads)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::map_bytes::{RangeSource, Response};

    const FIRST: Key = (0, 0, 0);
    const ALIAS: Key = (1, 0, 0);
    const NEXT: Key = (1, 0, 1);
    const ABSENT: Key = (1, 1, 1);
    const LEAF: &[u8] = &[2, 0, 2, 2, 1, 3, 2, 1, 0];

    fn field(archive: &mut [u8], at: usize, value: u64) {
        archive[at..at + 8].copy_from_slice(&value.to_le_bytes());
    }
    fn build(at: usize) -> Vec<u8> {
        let mut f = vec![0; at];
        f[..8].copy_from_slice(b"PMTiles\x03");
        f[97..100].copy_from_slice(&[1, 1, 1]);
        f[127..132].copy_from_slice(&[1, 0, 0, 9, 1]);
        field(&mut f, 8, 127);
        field(&mut f, 16, 5);
        field(&mut f, 40, at as u64);
        field(&mut f, 48, 9);
        field(&mut f, 56, at as u64 + 9);
        field(&mut f, 64, 5);
        f.extend(LEAF);
        f.extend(b"abcde");
        f
    }
    #[test]
    fn one_leaf_and_one_payload_read_for_aliases_even_without_cache() {
        let f = build(16384);
        let mut reads = Vec::new();
        let src = RangeSource::new(|r| {
            reads.push(r.clone());
            Ok(Response {
                status: 206,
                etag: None,
                body: f[r.start as usize..r.end as usize].to_vec(),
            })
        });
        let mut a = Archive::with_limits(src, 0, 0).unwrap();
        let out = a.shared(&[NEXT, ALIAS, ABSENT, FIRST, ALIAS]).unwrap();
        assert_eq!(out[0].as_slice(), b"de");
        assert_eq!(out[1].as_slice(), b"abc");
        assert!(out[2].is_empty());
        assert!(Arc::ptr_eq(&out[1], &out[3]));
        assert!(Arc::ptr_eq(&out[1], &out[4]));
        assert_eq!(a.cached_bytes(), (0, 0));
        assert_eq!(reads, [0..HEAD, HEAD..HEAD + 9, HEAD + 9..HEAD + 14]);
    }

    #[test]
    fn inline_data_reuses_prefix_and_obeys_retention_limits() {
        let f = build(132);
        let mut calls = 0;
        let src = RangeSource::new(|_| {
            calls += 1;
            Ok(Response {
                status: 206,
                etag: None,
                body: f.clone(),
            })
        });
        let mut a = Archive::with_limits(src, 2 * size_of::<Entry>(), 3).unwrap();
        let out = a.shared(&[FIRST]).unwrap();
        assert!(Arc::ptr_eq(&out[0], &a.shared(&[ALIAS]).unwrap()[0]));
        assert_eq!(a.cached_bytes(), (2 * size_of::<Entry>(), 3));
        assert_eq!(a.tiles(&[NEXT]).unwrap()[0], b"de");
        assert_eq!(a.cached_bytes(), (2 * size_of::<Entry>(), 2));
        a.clear();
        assert_eq!(a.cached_bytes(), (0, 0));
        assert_eq!(out[0].as_slice(), b"abc");
        assert_eq!(calls, 1);
    }
    #[test]
    fn changed_revision_cannot_serve_hot_tiles() {
        let f = build(16384);
        let src = RangeSource::new(|r| {
            Ok(Response {
                status: 206,
                etag: Some(if r.start == HEAD + 12 { "new" } else { "old" }.into()),
                body: f[r.start as usize..r.end as usize].to_vec(),
            })
        });
        let mut a = Archive::open(src).unwrap();
        assert_eq!(a.tiles(&[FIRST]).unwrap()[0], b"abc");
        assert!(a.tiles(&[NEXT]).unwrap_err().contains("ETag"));
        assert!(a.tiles(&[FIRST]).is_err());
        a.clear();
        assert!(a.locate(&[NEXT]).is_err());
    }
    #[test]
    fn reject_cycles_section_escapes_truncation_and_bad_coordinates() {
        let mut f = build(132);
        f[132..137].copy_from_slice(&[1, 0, 0, 9, 1]);
        let mut a = Archive::open(f.as_slice()).unwrap();
        assert!(a.locate(&[FIRST]).unwrap_err().contains("four levels"));
        for (i, n) in [(48, 8), (64, 4)] {
            let mut f = build(132);
            field(&mut f, i, n);
            let mut a = Archive::open(f.as_slice()).unwrap();
            assert!(a.locate(&[NEXT]).unwrap_err().contains("outside"));
        }
        let mut f = build(132);
        f.pop();
        let mut a = Archive::open(f.as_slice()).unwrap();
        assert!(a.tiles(&[NEXT]).is_err());
        for key in [(32, 0, 0), (1, -1, 0), (1, 0, 2)] {
            assert!(a.locate(&[key]).is_err());
        }
        assert_eq!(a.tiles(&[FIRST]).unwrap()[0], b"abc");
    }
    #[test]
    fn heights_are_a_kind_of_their_own() {
        // A tile of no bytes, and one of two.
        let with = |compression, tiles| {
            let mut f = build(132);
            f[98..100].copy_from_slice(&[compression, tiles]);
            f[137] = 0;
            f
        };
        let (heights, packed, vector) = (with(1, 4), with(2, 4), with(1, 1));
        let open = |f| Archive::of_kind(Kind::Elevation, f, 0, 0);
        let mut a = open(heights.as_slice()).unwrap_or_else(|e| panic!("{e}"));
        let found = a.locate(&[FIRST, ABSENT, NEXT]);
        assert_eq!(found, Ok(vec![None, None, Some((141, 2))]));
        assert!(open(packed.as_slice()).is_err());
        assert!(open(vector.as_slice()).is_err());
        assert!(Archive::open(heights.as_slice()).is_err());
        assert!(Archive::open(with(2, 1).as_slice()).is_ok());
        let mut a = Archive::open(vector.as_slice()).unwrap();
        assert!(a.locate(&[FIRST]).unwrap_err().contains("budget"));
    }
    #[test]
    fn table_limit_applies_before_entry_allocation() {
        let bytes = 2 * size_of::<Entry>();
        assert_eq!(codec::directory_limited(LEAF, bytes).unwrap().len(), 2);
        assert!(codec::directory_limited(LEAF, bytes - 1).is_err());
    }
    #[test]
    fn eviction_refreshes_age_and_charges_capacity() {
        let mut c = Cache::<u8>::new(8, 2);
        c.put((0, 1), vec![1]);
        c.put((1, 1), vec![2]);
        assert!(c.get((0, 1)).is_some());
        c.put((2, 1), vec![3]);
        assert!(c.get((1, 1)).is_none());
        c.put((3, 1), Vec::with_capacity(9));
        assert_eq!(c.bytes, 2);
        assert!(c.get((3, 1)).is_none());
        c.put((4, 1), Vec::with_capacity(8));
        assert_eq!(c.bytes, 8);
        assert_eq!(c.entries.len(), 1);
    }
}
