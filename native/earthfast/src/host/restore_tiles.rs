//! Bulk far-tile restore policy. The host owns the pack reader, workers and leases.
//! It can issue one more lookup before writing the batch it has just received.
use std::ops::Range;

pub struct Batches {
    end: usize,
    next: usize,
    chunk: usize,
    probing: bool,
}

impl Batches {
    /// Reserve the nearest tiles first. There must be progress even for the last partial chunk.
    pub fn start(len: usize, first: usize, chunk: usize) -> Option<(Self, Range<usize>)> {
        if first == 0 || chunk == 0 {
            return None;
        }
        let next = first.min(len);
        Some((
            Self {
                end: len,
                next,
                chunk,
                probing: true,
            },
            0..next,
        ))
    }

    /// Only the initial probe can end a cold search early. This is a lookup hit,
    /// even if a later stamp, side file or publication fails.
    pub fn advance(&mut self, hit: bool) -> Option<Range<usize>> {
        if self.next == self.end || (self.probing && !hit) {
            return None;
        }
        self.probing = false;
        let start = self.next;
        self.next = self.end.min(start.saturating_add(self.chunk));
        Some(start..self.next)
    }

    /// The caller releases these untried slots after publishing a cold probe.
    pub fn untried(&self) -> Range<usize> {
        self.next..self.end
    }
}

/// Try the requested size, two sharper sizes, then up to three coarser sizes.
/// A global shape lookup must use just the first cached texture and its photo identity.
pub fn sizes(px: usize, min: usize, max: usize) -> Vec<usize> {
    let mut sizes = Vec::with_capacity(6);
    sizes.push(px);
    sizes.extend((1..=2).map(|k| px << k).filter(|&p| p <= max));
    sizes.extend((1..=3).map(|k| px >> k).filter(|&p| p >= min));
    sizes
}

/// The base level and pieces use the anchor quantum. Higher levels use a finer reference.
pub fn zoom_indices(level: i64) -> (usize, Option<usize>) {
    let index = level.max(0) as usize;
    (index, index.checked_sub(1))
}

/// The worker's mask must follow the texture revision, even for names without an extension.
pub fn prepare(texture: &str) -> String {
    let stem = texture.strip_suffix(".dds").unwrap_or(texture);
    format!("{stem}_road.dds")
}

/// Only use sides recorded in the kept entry. A file from an abandoned revision
/// may still exist on disk. Never consult the filesystem to select a mask.
pub fn write(global: bool, masks: bool, provided: &[String]) -> (bool, Option<&'static str>) {
    if !provided.iter().any(|s| s == "tex.dds") {
        return (false, None);
    }
    let name = "mask.dds";
    let mask = !global && masks && provided.iter().any(|s| s == name);
    (true, mask.then_some(name))
}

pub fn complete(required: &[String], supplied: &[String]) -> bool {
    required.iter().all(|side| supplied.contains(side))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cold_releases_the_tail() {
        let (mut b, first) = Batches::start(10, 3, 4).unwrap();
        assert_eq!(first, 0..3);
        assert_eq!(b.advance(false), None);
        assert_eq!(b.untried(), 3..10);
    }

    #[test]
    fn later_miss_keeps_looking() {
        let (mut b, _) = Batches::start(10, 3, 4).unwrap();
        assert_eq!(b.advance(true), Some(3..7));
        assert_eq!(b.advance(false), Some(7..10));
        assert!(b.advance(true).is_none());
        assert!(b.untried().is_empty());
    }

    #[test]
    fn short_queue_and_limits() {
        assert!(Batches::start(8, 1, 0).is_none());
        assert!(Batches::start(8, 0, 1).is_none());
        for len in [0, 1, 32] {
            let (mut b, first) = Batches::start(len, 32, 96).unwrap();
            assert_eq!(first, 0..len);
            assert_eq!(b.advance(true), None);
            assert!(b.untried().is_empty());
        }
        let (mut b, _) = Batches::start(13, 3, usize::MAX).unwrap();
        assert_eq!(b.advance(true), Some(3..13));
    }

    #[test]
    fn search_order() {
        assert_eq!(sizes(256, 32, 1024), [256, 512, 1024, 128, 64, 32]);
        assert_eq!(sizes(64, 32, 128), [64, 128, 32]);
        assert_eq!(zoom_indices(-1), (0, None));
        assert_eq!(zoom_indices(0), (0, None));
        assert_eq!(zoom_indices(3), (3, Some(2)));
    }

    #[test]
    fn missing_and_foreign_sides() {
        let both = ["tex.dds".to_owned(), "extra".to_owned()];
        assert_eq!(write(false, true, &both[1..]), (false, None));
        assert_eq!(write(true, true, &both), (true, None));
        assert_eq!(write(false, false, &both), (true, None));
        assert!(complete(&both, &both));
        assert!(!complete(&both, &both[..1]));
        assert!(complete(&[], &both));
    }
}
