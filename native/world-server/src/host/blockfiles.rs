//! Ownership of immutable terrain revision paths. A ticket covers one delivery, including repeat
//! deliveries of the same revision. Eviction drops the cache's ownership; the last game to release
//! a retired path hands it back to the file remover. All mutations happen on the server loop.
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

pub type Centre = (i64, i64, i64);
// Repeated replies, overlapping layers and the legacy centre index share the path bytes.
type Paths = Vec<Arc<String>>;
type Revisions = BTreeMap<Paths, u64>;

/// JSON integers and Lua doubles must both identify exactly one positive ticket.
pub fn ticket(number: f64) -> Option<u64> {
    if number > 0.0 && number < (1u64 << 53) as f64 && number.trunc() == number {
        Some(number as u64)
    } else {
        None
    }
}

#[derive(Default)]
pub struct BlockFiles {
    next: u64,
    legacy: BTreeMap<String, BTreeMap<Centre, Revisions>>,
    leases: BTreeMap<String, BTreeMap<u64, Paths>>,
    paths: BTreeMap<Arc<String>, (usize, bool)>, // deliveries and retirement
}

impl BlockFiles {
    /// Distinct paths still covered by at least one delivery ticket.
    pub fn held_paths(&self) -> usize {
        self.paths.len()
    }

    pub fn holds(&self, lease: &str) -> bool {
        self.leases.contains_key(lease)
    }

    pub fn hold(&mut self, lease: String, paths: Vec<String>) -> u64 {
        let paths = paths.into_iter().map(Arc::new).collect();
        self.deliver(lease, paths)
    }

    fn deliver(&mut self, lease: String, mut paths: Paths) -> u64 {
        self.next += 1;
        for path in &mut paths {
            use std::collections::btree_map::Entry;
            match self.paths.entry(path.clone()) {
                Entry::Occupied(mut entry) => {
                    entry.get_mut().0 += 1;
                    *path = entry.key().clone();
                }
                Entry::Vacant(entry) => {
                    entry.insert((1, false));
                }
            }
        }
        self.leases
            .entry(lease)
            .or_default()
            .insert(self.next, paths);
        self.next
    }

    // Older games do not confirm which repaint succeeded. Repeated replies at
    // one centre must keep exactly one ticket per distinct revision.
    pub fn hold_legacy(&mut self, lease: String, centre: Centre, paths: Vec<String>) -> u64 {
        let paths: Paths = paths.into_iter().map(Arc::new).collect();
        if let Some(ticket) = self
            .legacy
            .get(&lease)
            .and_then(|c| c.get(&centre))
            .and_then(|r| r.get(&paths))
        {
            return *ticket;
        }
        let ticket = self.deliver(lease.clone(), paths);
        let revision = self.leases[&lease][&ticket].clone();
        self.legacy
            .entry(lease)
            .or_default()
            .entry(centre)
            .or_default()
            .insert(revision, ticket);
        ticket
    }

    // The game has moved on. Its pending follow and the first block of a future anchor can
    // still be installed. During a staged swap the caller holds the rollback set until commit.
    pub fn leave_legacy(
        &mut self,
        lease: &str,
        current: Option<Centre>,
        pending: Option<Centre>,
    ) -> Vec<String> {
        let Some(centres) = self.legacy.get_mut(lease) else {
            return Vec::new();
        };
        let mut gone = Vec::new();
        centres.retain(|centre, revisions| {
            let keep =
                current.is_some_and(|k| *centre == k || centre.0 > k.0 || Some(*centre) == pending);
            if !keep {
                gone.extend(revisions.values().copied());
            }
            keep
        });
        if centres.is_empty() {
            self.legacy.remove(lease);
        }
        self.release(lease, gone)
    }

    pub fn retire(&mut self, paths: Vec<String>) -> Vec<String> {
        paths
            .into_iter()
            .filter(|path| {
                if let Some(state) = self.paths.get_mut(path) {
                    state.1 = true;
                    false
                } else {
                    true
                }
            })
            .collect()
    }

    fn drop_paths(
        index: &mut BTreeMap<Arc<String>, (usize, bool)>,
        paths: Paths,
        ready: &mut Vec<String>,
    ) {
        for path in paths {
            let state = index.get_mut(&path).unwrap();
            state.0 -= 1;
            if state.0 == 0 {
                let retired = state.1;
                index.remove(&path);
                if retired {
                    ready.push(Arc::unwrap_or_clone(path));
                }
            }
        }
    }

    // Explicit acknowledgements release files in message order, including
    // the final occurrence of a path shared between different deliveries.
    pub fn release(&mut self, lease: &str, tickets: Vec<u64>) -> Vec<String> {
        let Some(deliveries) = self.leases.get_mut(lease) else {
            return Vec::new();
        };
        let mut ready = Vec::new();
        for ticket in tickets {
            if let Some(paths) = deliveries.remove(&ticket) {
                Self::drop_paths(&mut self.paths, paths, &mut ready);
            }
        }
        if deliveries.is_empty() {
            self.leases.remove(lease);
        }
        ready
    }

    // A reconnect snapshot is complete. Legacy centres remain pinned even
    // if the new transport understands tickets. Visit expired tickets in order.
    pub fn resume(&mut self, lease: &str, held: Vec<u64>) -> Vec<String> {
        let Some(deliveries) = self.leases.get_mut(lease) else {
            return Vec::new();
        };
        let mut keep: BTreeSet<_> = held.into_iter().collect();
        if let Some(centres) = self.legacy.get(lease) {
            for revisions in centres.values() {
                keep.extend(revisions.values().copied());
            }
        }
        let mut ready = Vec::new();
        deliveries.retain(|ticket, paths| {
            if keep.contains(ticket) {
                return true;
            }
            Self::drop_paths(&mut self.paths, std::mem::take(paths), &mut ready);
            false
        });
        if deliveries.is_empty() {
            self.leases.remove(lease);
        }
        ready
    }

    pub fn close(&mut self, lease: &str) -> Vec<String> {
        self.legacy.remove(lease);
        let mut ready = Vec::new();
        if let Some(deliveries) = self.leases.remove(lease) {
            for paths in deliveries.into_values() {
                Self::drop_paths(&mut self.paths, paths, &mut ready);
            }
        }
        ready
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lua_ticket_boundaries() {
        let limit = (1u64 << 53) as f64;
        for bad in [
            f64::NEG_INFINITY,
            -0.0,
            0.0,
            1.0_f64.next_down(),
            1.0_f64.next_up(),
            limit,
            limit.next_up(),
            f64::INFINITY,
            f64::NAN,
        ] {
            assert_eq!(ticket(bad), None);
        }
        assert_eq!(ticket(1.), Some(1));
        assert_eq!(ticket(limit.next_down()), Some((1 << 53) - 1));
    }

    #[test]
    fn share_only_identical_paths_and_release_in_message_order() {
        let mut files = BlockFiles::default();
        let a = files.hold(
            "first".into(),
            vec!["a".into(), "shared".into(), "a".into()],
        );
        let b = files.hold("first".into(), vec!["b".into(), "shared".into()]);
        let c = files.hold("second".into(), vec!["shared".into()]);
        let deliveries = &files.leases["first"];
        assert!(Arc::ptr_eq(
            &deliveries[&a][1],
            &files.leases["second"][&c][0]
        ));
        assert!(files
            .retire(vec!["a".into(), "b".into(), "shared".into()])
            .is_empty());
        assert_eq!(files.release("first", vec![c, b, b, a]), ["b", "a"]);
        assert!(!files.holds("first"));
        assert_eq!(files.close("second"), ["shared"]);
        assert!(files.close("second").is_empty());
        assert!(files.paths.is_empty());
    }

    #[test]
    fn reconnect_keeps_legacy_and_snapshot_until_final_release() {
        let mut files = BlockFiles::default();
        let old = files.hold_legacy("game".into(), (1, 0, 0), vec!["old".into()]);
        assert_eq!(
            old,
            files.hold_legacy("game".into(), (1, 0, 0), vec!["old".into()])
        );
        let first = files.hold("game".into(), vec!["first".into()]);
        files.hold("game".into(), vec!["z".into()]);
        files.hold("game".into(), vec!["a".into()]);
        assert!(files
            .retire(["a", "z", "first", "old"].map(String::from).into())
            .is_empty());
        assert_eq!(files.resume("game", vec![first, first]), ["z", "a"]);
        assert_eq!(files.leave_legacy("game", Some((2, 0, 0)), None), ["old"]);
        assert_eq!(files.close("game"), ["first"]);
        assert!(files.paths.is_empty());
        assert!(files.legacy.is_empty());
    }
}
