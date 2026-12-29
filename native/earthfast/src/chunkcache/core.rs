//! Independent height, coordinate and water mask LRU lists. The hash table is only an index.
//! Traversal and eviction follow explicit links from oldest to newest.
use std::collections::HashMap;
pub type Key = (i64, i64);
pub const HEIGHT_LIMIT: usize = 512;
pub const GEO_LIMIT: usize = 128;

struct Entry<T> {
    value: T,
    prev: Option<Key>,
    next: Option<Key>,
}
pub struct Lru<T> {
    by_key: HashMap<Key, Entry<T>>,
    first: Option<Key>,
    last: Option<Key>,
    limit: usize,
}

impl<T> Lru<T> {
    fn new(limit: usize) -> Self {
        Self {
            by_key: HashMap::new(),
            first: None,
            last: None,
            limit,
        }
    }

    fn unlink(&mut self, prev: Option<Key>, next: Option<Key>) {
        if let Some(k) = prev {
            self.by_key.get_mut(&k).unwrap().next = next;
        } else {
            self.first = next;
        }
        if let Some(k) = next {
            self.by_key.get_mut(&k).unwrap().prev = prev;
        } else {
            self.last = prev;
        }
    }

    fn append(&mut self, k: Key) {
        if let Some(last) = self.last {
            self.by_key.get_mut(&last).unwrap().next = Some(k);
        } else {
            self.first = Some(k);
        }
        let e = self.by_key.get_mut(&k).unwrap();
        e.prev = self.last;
        e.next = None;
        self.last = Some(k);
    }

    fn remove(&mut self, k: Key) -> Option<T> {
        let e = self.by_key.remove(&k)?;
        self.unlink(e.prev, e.next);
        Some(e.value)
    }

    fn put(&mut self, k: Key, value: T) -> Option<(Key, T)> {
        let old = self.by_key.insert(
            k,
            Entry {
                value,
                prev: None,
                next: None,
            },
        );
        if let Some(e) = &old {
            self.unlink(e.prev, e.next);
        }
        self.append(k);
        if self.by_key.len() > self.limit {
            let first = self.first.unwrap();
            return Some((first, self.remove(first).unwrap()));
        }
        old.map(|e| (k, e.value))
    }

    fn touch(&mut self, k: Key) {
        if self.last == Some(k) {
            return;
        }
        if let Some(e) = self.by_key.get(&k) {
            self.unlink(e.prev, e.next);
            self.append(k);
        }
    }

    pub fn entries(&self) -> impl Iterator<Item = (Key, &T)> {
        let mut cur = self.first;
        std::iter::from_fn(move || {
            let key = cur?;
            let entry = &self.by_key[&key];
            cur = entry.next;
            Some((key, &entry.value))
        })
    }
}

pub struct Cache<T> {
    pub chunks: Lru<(T, bool)>,
    pub geo: Lru<T>,
    pub wet: Lru<T>,
}
impl<T> Cache<T> {
    pub fn new(limit: usize) -> Self {
        Self {
            chunks: Lru::new(limit),
            geo: Lru::new(GEO_LIMIT),
            wet: Lru::new(usize::MAX), // trimmed after batch promotion
        }
    }

    /// Heights can be recomputed for underpasses. Sea masks do not depend
    /// on those heights, and live until their own eviction or a full reset.
    pub fn invalidate(&mut self, key: Key) -> (Option<T>, Option<T>) {
        (
            self.chunks.remove(key).map(|(v, _)| v),
            self.geo.remove(key),
        )
    }

    pub fn wet_at(&self, k: Key) -> Option<&T> {
        self.wet.by_key.get(&k).map(|item| &item.value)
    }

    pub fn wet_commit(&mut self, keys: &[Key], fresh: Vec<(Key, T)>) -> Vec<T> {
        // Promote the whole block in lattice order before trimming. A
        // retained hit might otherwise be evicted by an earlier miss.
        let mut old = Vec::new();
        for (k, mask) in fresh {
            if let Some((_, removed)) = self.wet.put(k, mask) {
                old.push(removed);
            }
        }
        for &k in keys {
            self.wet.touch(k);
        }
        while self.wet.by_key.len() > GEO_LIMIT {
            let k = self.wet.first.unwrap();
            old.push(self.wet.remove(k).unwrap());
        }
        old
    }

    /// A missed clean lookup must not promote a dirty chunk.
    pub fn get(&mut self, k: Key, clean: bool) -> Option<&T> {
        let e = self.chunks.by_key.get(&k)?;
        if clean && e.value.1 {
            return None;
        }
        self.chunks.touch(k);
        self.geo.touch(k);
        Some(&self.chunks.by_key[&k].value.0)
    }

    pub fn get_geo(&mut self, k: Key) -> Option<&T> {
        self.geo.touch(k);
        self.geo.by_key.get(&k).map(|entry| &entry.value)
    }

    pub fn dirty(&self, k: Key) -> bool {
        self.chunks.by_key.get(&k).is_some_and(|e| e.value.1)
    }
    pub fn mark(&mut self, k: Key) {
        if let Some(e) = self.chunks.by_key.get_mut(&k) {
            e.value.1 = true;
        }
    }

    /// Hand displaced buffers back to the owner to free after unlocking.
    pub fn put_geo(&mut self, k: Key, value: T) -> Option<T> {
        if !self.chunks.by_key.contains_key(&k) {
            return Some(value);
        }
        self.geo.put(k, value).map(|(_, v)| v)
    }
    pub fn put(&mut self, k: Key, value: T, geo: Option<T>) -> (Option<T>, Option<T>, Option<T>) {
        let old = self.chunks.put(k, (value, false));
        let mut stale = None;
        if let Some((evicted, _)) = &old {
            if !self.chunks.by_key.contains_key(evicted) {
                stale = self.geo.remove(*evicted);
            }
        }
        // Remove a height victim before enforcing the second cap. A
        // get_geo() may have made its coordinates more recent than its heights.
        let displaced = geo.and_then(|g| self.put_geo(k, g));
        (old.map(|(_, v)| v.0), displaced, stale)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn wet_promotion_precedes_eviction_and_survives_height_invalidation() {
        let mut c = Cache::new(2);
        let keys: Vec<_> = (0..GEO_LIMIT as i64).map(|i| (i, 0)).collect();
        c.wet_commit(&keys, keys.iter().map(|&k| (k, k.0)).collect());
        c.put(keys[0], 2, Some(4));
        c.mark(keys[0]);
        c.wet_commit(&[keys[0], (-1, 0)], vec![((-1, 0), 6)]);
        assert_eq!(c.wet_at(keys[1]), None);
        assert_eq!(c.invalidate(keys[0]), (Some(2), Some(4)));
        assert!(!c.dirty(keys[0]));
        assert_eq!(c.wet_at(keys[0]), Some(&0));
        assert_eq!(c.wet.entries().count(), GEO_LIMIT);
    }

    #[test]
    fn reinsert_promote_and_remove() {
        let mut c = Cache::new(2);
        c.put((1, 0), 1, Some(10));
        c.put((2, 0), 2, Some(20));
        c.mark((1, 0));
        assert_eq!(c.get((1, 0), true), None);
        assert_eq!(c.get((1, 0), false), Some(&1));
        c.put((3, 0), 3, Some(30));
        assert_eq!(c.get_geo((2, 0)), None);
        c.put((1, 0), 11, None);
        assert_eq!(c.get((1, 0), true), Some(&11));
        assert_eq!(c.get_geo((1, 0)), Some(&10));
        assert_eq!(
            c.chunks.entries().map(|(k, _)| k).collect::<Vec<_>>(),
            [(3, 0), (1, 0)]
        );
    }
    #[test]
    fn matches_a_linear_reference_across_evictions() {
        for cap in [0, 1, 7, 128, 512] {
            let mut cache = Cache::new(cap);
            let mut keys = Vec::new();
            for i in 0..4000 {
                let k = ((i * 97 + i / 3) % 203, 0);
                if i % 5 == 0 {
                    let hit = keys.contains(&k);
                    assert_eq!(cache.get(k, false).is_some(), hit);
                    if !hit {
                        continue;
                    }
                } else {
                    cache.put(k, i, Some(i));
                }
                keys.retain(|p| *p != k);
                keys.push(k);
                if keys.len() > cap {
                    keys.remove(0);
                }
                assert!(cache
                    .chunks
                    .entries()
                    .map(|(k, _)| k)
                    .eq(keys.iter().copied()));
                assert!(cache.geo.entries().count() <= cap.min(GEO_LIMIT));
            }
        }
    }
}
