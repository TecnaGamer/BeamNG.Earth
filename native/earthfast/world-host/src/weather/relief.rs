//! Session-local FIFO of successful terrain maxima. Keep only the answer,
//! never the decoded DEM pixels. Workers retry missing tiles on a later pose.
use super::derive::Point;
use crate::elevation::mirror::{Roots, Window};
use earth_world::terrain::resident::CellPeak;
use std::collections::VecDeque;

const LIMIT: usize = 512;
#[derive(Default)]
pub struct Relief(VecDeque<(Point, i64)>);

impl Relief {
    pub const MAX_MIB: usize = CellPeak::MAX_TILES;

    pub fn pinned(&mut self, root: &impl Roots, cell: Point, mib: usize, now: f64) -> Option<i64> {
        self.lookup(cell, || {
            if mib == 0 {
                return None;
            }
            let peak = CellPeak::new(cell.0, cell.1).ok()?;
            let window = Window::pinned(
                root,
                CellPeak::ZOOM,
                peak.cells(),
                mib.min(Self::MAX_MIB),
                now,
            )
            .ok()?;
            peak.maximum(&window.tiles().ok()?).ok().flatten()
        })
    }

    fn lookup(&mut self, cell: Point, sample: impl FnOnce() -> Option<i64>) -> Option<i64> {
        if let Some((_, value)) = self.0.iter().rev().find(|(key, _)| *key == cell) {
            return Some(*value);
        }
        let value = sample()?;
        if self.0.len() == LIMIT {
            self.0.pop_front();
        }
        self.0.push_back((cell, value));
        Some(value)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn failed_reads_retry_and_hits_do_not_promote() {
        let mut cache = Relief::default();
        for _ in 0..3 {
            assert_eq!(cache.lookup((0., 0.), || None), None);
        }
        for i in 0..LIMIT {
            assert_eq!(
                cache.lookup((0., i as f64 / 10.), || Some(i as i64)),
                Some(i as i64)
            );
        }
        assert_eq!(cache.lookup((-0., 0.), || panic!()), Some(0));
        cache.lookup((0., -1.), || Some(1));
        assert_eq!(cache.lookup((0., 0.), || Some(100)), Some(100));
        assert_eq!(cache.0.len(), LIMIT);
    }
}
