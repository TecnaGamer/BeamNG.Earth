//! Byte ranges are half-open everywhere except an HTTP Content-Range.
//! No network, cache writes or interpreter calls in this module.

#[derive(Debug, PartialEq, Clone, Copy)]
pub struct Window {
    pub first: usize,
    pub last: usize,
    pub skip: usize,
    pub count: usize,
}
pub fn window(start: usize, end: usize, size: Option<usize>, block: usize) -> Option<Window> {
    let end = size.map_or(end, |n| end.min(n));
    if start >= end {
        return None;
    }
    Some(Window {
        first: start / block,
        last: end.div_ceil(block),
        skip: start % block,
        count: end - start,
    })
}

/// Copy exactly the requested slice once, without a full-block join before
/// slicing. Short data must be reported to the caller, never zero-padded.
pub fn assemble(parts: &[&[u8]], mut skip: usize, out: &mut [u8]) -> usize {
    let mut written = 0;
    for part in parts {
        if skip >= part.len() {
            skip -= part.len();
            continue;
        }
        let n = (part.len() - skip).min(out.len() - written);
        out[written..written + n].copy_from_slice(&part[skip..skip + n]);
        written += n;
        skip = 0;
        if written == out.len() {
            break;
        }
    }
    written
}

pub type Run = (usize, usize);

/// Blocks are visited in ascending order. Only fan out large reads when
/// the file size is known, otherwise the first request can discover EOF.
pub fn batches(pending: &[usize], known: bool, max_run: usize, parallel: usize) -> Vec<Run> {
    let cap = if known && pending.len() > parallel {
        parallel
    } else {
        max_run
    };
    let mut out: Vec<Run> = Vec::new();
    for &idx in pending {
        if let Some((start, end)) = out.last_mut() {
            if *end == idx && idx - *start < cap {
                *end += 1;
                continue;
            }
        }
        out.push((idx, idx + 1));
    }
    out
}

pub fn mirror(first: usize, max_run: usize, n: usize) -> usize {
    ((first / max_run) % n + first % n) % n
}

#[derive(Debug, PartialEq)]
pub struct Reply {
    pub size: Option<usize>,
    pub count: usize,
}
#[derive(Debug, PartialEq)]
pub enum Invalid {
    ContentRange,
    Beyond(usize),
    Size(usize, usize),
    Coverage(usize, usize),
    Status(u16),
    Length(usize, usize, usize),
}

pub type ContentRange = (usize, usize, Option<usize>);

/// A size learned from the response is publishable only once both its
/// Content-Range and its actual byte count agree with the request.
pub fn validate(
    start: usize,
    mut end: usize,
    known: Option<usize>,
    status: u16,
    range: Option<ContentRange>,
    mut count: usize,
) -> Result<Reply, Invalid> {
    let mut size = None;
    if status == 206 {
        let Some((lo, hi, total)) = range else {
            return Err(Invalid::ContentRange);
        };
        if lo != start || hi < start {
            return Err(Invalid::ContentRange);
        }
        if let Some(total) = total {
            if hi >= total {
                return Err(Invalid::Beyond(total));
            }
            if let Some(expected) = known {
                if total != expected {
                    return Err(Invalid::Size(total, expected));
                }
            } else {
                size = Some(total);
                end = end.min(total);
            }
        }
        if end.checked_sub(1) != Some(hi) {
            return Err(Invalid::Coverage(start, end));
        }
    } else if status == 200 && start == 0 && known == Some(count) {
        count = count.min(end);
    } else {
        return Err(Invalid::Status(status));
    }
    if end.checked_sub(start) != Some(count) {
        return Err(Invalid::Length(count, start, end));
    }
    Ok(Reply { size, count })
}

pub fn retry_multiplier(failures: u32) -> u32 {
    1u32 << failures.min(30)
}

use std::collections::{BTreeMap, HashMap};
use std::sync::Arc;

struct Block<T> {
    value: T,
    bytes: usize,
    stamp: u64,
}

/// One byte budget for all files. Borrow the path on lookups, own it once
/// per resident file. The age index holds one entry per block, even for a
/// footer read millions of times without triggering eviction.
pub struct Cache<T> {
    files: HashMap<Arc<[u8]>, HashMap<usize, Block<T>>>,
    ages: BTreeMap<u64, (Arc<[u8]>, usize)>,
    clock: u64,
    pub used: usize,
}

impl<T> Cache<T> {
    pub fn new() -> Self {
        Self {
            files: HashMap::new(),
            ages: BTreeMap::new(),
            clock: 0,
            used: 0,
        }
    }

    pub fn entries(&self) -> impl Iterator<Item = (&[u8], usize, &T, usize)> {
        self.ages.values().map(|(path, i)| {
            let b = &self.files[path][i];
            (path.as_ref(), *i, &b.value, b.bytes)
        })
    }

    pub fn remove_if(&mut self, should_drop: impl Fn(&T) -> bool) -> usize {
        let before = self.ages.len();
        self.files.retain(|_, blocks| {
            blocks.retain(|_, item| {
                if !should_drop(&item.value) {
                    return true;
                }
                self.ages.remove(&item.stamp);
                self.used -= item.bytes;
                false
            });
            !blocks.is_empty()
        });
        before - self.ages.len()
    }

    #[cfg(test)]
    pub fn get(&mut self, path: &[u8], i: usize) -> Option<&T> {
        self.get_mut(path, i).map(|v| &*v)
    }

    pub fn get_mut(&mut self, path: &[u8], i: usize) -> Option<&mut T> {
        let item = self.files.get_mut(path)?.get_mut(&i)?;
        if item.stamp != self.clock {
            let key = self.ages.remove(&item.stamp)?;
            self.clock += 1;
            self.ages.insert(self.clock, key);
            item.stamp = self.clock;
        }
        Some(&mut item.value)
    }

    pub fn put(&mut self, path: &[u8], i: usize, value: T, bytes: usize, limit: usize) {
        let path = self
            .files
            .get_key_value(path)
            .map_or_else(|| Arc::from(path), |(p, _)| p.clone());
        let file = self.files.entry(path.clone()).or_default();
        self.clock += 1;
        let block = Block {
            value,
            bytes,
            stamp: self.clock,
        };
        if let Some(old) = file.insert(i, block) {
            self.ages.remove(&old.stamp);
            self.used -= old.bytes;
        }
        self.ages.insert(self.clock, (path, i));
        self.used += bytes;
        while self.used > limit {
            let Some((_, (path, i))) = self.ages.pop_first() else {
                break;
            };
            if let Some(file) = self.files.get_mut(&path) {
                if let Some(block) = file.remove(&i) {
                    self.used -= block.bytes;
                }
                if file.is_empty() {
                    self.files.remove(&path);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn recency_and_byte_budget_cross_file_boundaries() {
        let mut cache = Cache::new();
        cache.put(b"a", 0, "first", 4, 8);
        cache.put(b"b", 0, "second", 3, 8);
        for _ in 0..100 {
            assert_eq!(cache.get(b"a", 0), Some(&"first"));
        }
        assert_eq!(cache.ages.len(), 2);
        cache.put(b"a", 1, "third", 4, 8);
        assert_eq!(cache.used, 8);
        assert!(cache.get(b"b", 0).is_none());
        assert_eq!(cache.files.len(), 1);
        cache.put(b"a", 0, "changed", 1, 8);
        assert_eq!(cache.used, 5);
        assert_eq!(cache.get(b"a", 0), Some(&"changed"));
        cache.put(b"x", 1, "oversized", 9, 8);
        assert_eq!(cache.used, 0);
        assert!(cache.files.is_empty() && cache.ages.is_empty());
    }
    #[test]
    fn idle_eviction_preserves_recency_and_budget() {
        let mut cache = Cache::new();
        cache.put(b"a", 0, None, 3, 10);
        cache.put(b"b", 0, Some(1), 2, 10);
        cache.put(b"b", 1, Some(2), 5, 10);
        *cache.get_mut(b"b", 0).unwrap() = Some(3);
        assert_eq!(cache.remove_if(|t| t.is_some_and(|at| at <= 2)), 1);
        assert_eq!(cache.used, 5);
        assert_eq!(
            cache.entries().map(|(_, _, t, _)| *t).collect::<Vec<_>>(),
            [None, Some(3)]
        );
        cache.put(b"c", 0, None, 7, 10);
        assert_eq!(cache.used, 9);
        assert_eq!(cache.remove_if(Option::is_some), 1);
        assert_eq!(cache.used, 7);
        assert_eq!(cache.files.len(), 1);
        assert_eq!(cache.ages.len(), 1);
    }
    #[test]
    fn bounded_runs_and_gaps() {
        let src = [0, 1, 2, 5, 6, 7, 8];
        assert_eq!(batches(&src, true, 64, 2), [(0, 2), (2, 3), (5, 7), (7, 9)]);
        assert_eq!(batches(&src, false, 64, 2), [(0, 3), (5, 9)]);
        assert_eq!(batches(&src, true, 64, 0).len(), 7);
        assert_eq!(
            (mirror(0, 64, 2), mirror(1, 64, 2), mirror(64, 64, 2)),
            (0, 1, 1)
        );
    }
    #[test]
    fn partial_reads_match_slicing_including_short_last_block() {
        let data = (0..39).collect::<Vec<u8>>();
        for n in 1..=11 {
            let parts = data.chunks(n).collect::<Vec<_>>();
            for start in 0..44 {
                for end in 0..44 {
                    let Some(w) = window(start, end, Some(data.len()), n) else {
                        assert!(start >= end.min(data.len()));
                        continue;
                    };
                    let mut out = vec![0; w.count];
                    assert_eq!(assemble(&parts[w.first..w.last], w.skip, &mut out), w.count);
                    assert_eq!(&out, &data[start..end.min(data.len())]);
                }
            }
        }
        assert_eq!(assemble(&[b"abc", b"de"], 1, &mut [0; 8]), 4);
    }
    #[test]
    fn learn_only_after_full_validation() {
        assert_eq!(
            validate(8, 16, None, 206, Some((8, 10, Some(11))), 3),
            Ok(Reply {
                count: 3,
                size: Some(11)
            })
        );
        assert_eq!(
            validate(8, 16, None, 206, Some((8, 10, Some(11))), 2),
            Err(Invalid::Length(2, 8, 11))
        );
        assert_eq!(
            validate(8, 16, None, 206, Some((8, 15, Some(15))), 8),
            Err(Invalid::Beyond(15))
        );
        assert_eq!(
            validate(8, 16, Some(18), 206, Some((8, 15, Some(16))), 8),
            Err(Invalid::Size(16, 18))
        );
        assert_eq!(
            validate(8, 16, None, 206, Some((8, 14, None)), 7),
            Err(Invalid::Coverage(8, 16))
        );
        assert_eq!(
            validate(8, 16, None, 206, Some((0, 15, None)), 8),
            Err(Invalid::ContentRange)
        );
    }
    #[test]
    fn full_reply_only_allowed_at_start_and_known_size() {
        assert_eq!(
            validate(0, 4, Some(10), 200, None, 10),
            Ok(Reply {
                count: 4,
                size: None
            })
        );
        assert_eq!(
            validate(0, 4, None, 200, None, 10),
            Err(Invalid::Status(200))
        );
        assert_eq!(
            validate(2, 4, Some(10), 200, None, 10),
            Err(Invalid::Status(200))
        );
        assert_eq!(retry_multiplier(1), 2);
        assert_eq!(retry_multiplier(u32::MAX), 1 << 30);
    }
}
