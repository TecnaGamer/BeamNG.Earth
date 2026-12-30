//! Per-process accounting and bit packing. No Python ownership or I/O.
#[derive(Default)]
pub struct State {
    pub chunks: u64,
    pub blocks: u64,
    pub bytes: u64,
    pub written: u64,
    pub pruning: bool,
}

impl State {
    /// Called only after the writes. Never hold the lock while compressing,
    /// waiting for disk, or running the prune. Count writes during a prune
    /// toward the next one without launching another thread.
    pub fn record(
        &mut self,
        chunks: usize,
        height_bytes: usize,
        block_bytes: usize,
        limit: f64,
    ) -> bool {
        let added = height_bytes as u64 + block_bytes as u64;
        self.chunks += chunks as u64;
        self.blocks += u64::from(block_bytes > 0);
        self.bytes += added;
        self.written += added;
        if self.written as f64 > limit / 10.0 && !self.pruning {
            self.pruning = true;
            self.written = 0;
            return true;
        }
        false
    }
}

/// Store newly opened tunnel holes in little-endian bit order. A hole
/// already in the folded index belongs to the material layer. Avoid two
/// full-sized temporary masks, and omit the optional bitset entirely when
/// there are no new holes, as required by block format 1.
pub fn append_holes(raw: &mut Vec<u8>, pre: Option<&[u8]>, terrain: &[u8], hole: u8) {
    let mut start = None;
    for (i, &v) in terrain.iter().enumerate() {
        if v != hole || pre.is_some_and(|a| a[i] == hole) {
            continue;
        }
        let offset = *start.get_or_insert_with(|| {
            let len = raw.len();
            raw[0] |= 2;
            raw.resize(len + terrain.len().div_ceil(8), 0);
            len
        });
        raw[offset + i / 8] |= 1 << (i % 8);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pruning_is_exclusive_and_preserves_concurrent_bytes() {
        let mut w = State::default();
        assert!(!w.record(1, 99, 1, 1000.));
        assert!(w.record(0, 0, 1, 1000.));
        assert!(!w.record(3, 120, 0, 1000.));
        assert_eq!(w.written, 120);
        w.pruning = false;
        assert!(w.record(0, 0, 0, 1000.));
        assert_eq!((w.chunks, w.blocks, w.bytes, w.written), (4, 2, 221, 0));
    }
    #[test]
    fn no_empty_hole_mask_and_no_duplicate_holes() {
        let mut raw = vec![1, 0, 0, 0, 0];
        let mut pre = [0; 17];
        pre[0] = 255;
        append_holes(&mut raw, Some(&pre), &pre, 255);
        assert_eq!(raw, [1, 0, 0, 0, 0]);
        let mut ter = pre;
        for i in [1, 7, 9, 16] {
            ter[i] = 255;
        }
        append_holes(&mut raw, Some(&pre), &ter, 255);
        assert_eq!(raw, [3, 0, 0, 0, 0, 130, 2, 1]);
    }
}
