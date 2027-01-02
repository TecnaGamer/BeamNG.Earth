//! Connection-local lifetime of prepare requests. Several builds may run
//! at once, but the game can commit only the newest completed reply.
use super::progress::Waiting;
use std::collections::BTreeMap;

/// Pair with the connection ID on worker completions. The game's requestId
/// may be reused, so it cannot identify a particular build.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd)]
pub struct Sequence(u64);

#[derive(Default)]
pub struct Preparations {
    last: u64,
    closed: bool,
    running: BTreeMap<Sequence, Option<u64>>,
    owners: BTreeMap<u64, Sequence>,
    // The sole finished request still awaiting commit. Starting the next
    // request drops this pin without scanning or disturbing running builds.
    pending: Option<u64>,
    /// The newest request while it has no answer. An older one gets none.
    pub(super) waiting: Option<Waiting>,
}

impl Preparations {
    /// Call even for a request that subsequently fails validation.
    pub fn begin(&mut self) -> Option<Sequence> {
        if self.closed {
            return None;
        }
        self.last = self.last.checked_add(1)?;
        if let Some(aid) = self.pending.take() {
            self.owners.remove(&aid);
        }
        self.waiting = None;
        let seq = Sequence(self.last);
        self.running.insert(seq, None);
        Some(seq)
    }

    pub fn is_latest(&self, seq: Sequence) -> bool {
        !self.closed && seq.0 == self.last
    }

    /// Pin once, immediately after reserving an ID and before publication.
    pub fn pin(&mut self, seq: Sequence, aid: u64) -> bool {
        let Some(slot @ None) = self.running.get_mut(&seq) else {
            return false;
        };
        *slot = Some(aid);
        if self.pending == Some(aid) {
            self.pending = None;
        }
        self.owners.insert(aid, seq);
        true
    }

    /// Call on every exit. Only a successful anchor_ready accepted by
    /// the transport counts. Failure, cancellation and refusal all unpin.
    pub fn end(&mut self, seq: Sequence, ready_sent: bool) {
        if self.is_latest(seq) {
            self.waiting = None;
        }
        let Some(Some(aid)) = self.running.remove(&seq) else {
            return;
        };
        // A late completion cannot remove a newer pin or restore one
        // already released by a commit.
        if self.owners.get(&aid) != Some(&seq) {
            return;
        }
        if ready_sent && self.is_latest(seq) {
            self.pending = Some(aid);
        } else {
            self.owners.remove(&aid);
        }
    }

    /// Release after assigning client.active or confirming an unknown ID.
    /// An interrupted handoff must leave its pin in place.
    pub fn commit_unpin(&mut self, aid: u64) {
        self.owners.remove(&aid);
        if self.pending == Some(aid) {
            self.pending = None;
        }
    }

    pub fn pins(&self) -> impl Iterator<Item = u64> + '_ {
        self.owners.keys().copied()
    }

    /// Closing the socket invalidates every outstanding worker ticket.
    pub fn close(&mut self) {
        self.closed = true;
        self.waiting = None;
        self.running.clear();
        self.owners.clear();
        self.pending = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn start(p: &mut Preparations, aid: u64) -> Sequence {
        let seq = p.begin().unwrap();
        assert!(p.pin(seq, aid));
        seq
    }

    #[test]
    fn old_build_survives_a_new_reply_but_cannot_become_pending() {
        let mut p = Preparations::default();
        let slow = start(&mut p, 1);
        let view = start(&mut p, 2);
        p.end(view, true);
        assert_eq!(p.pins().collect::<Vec<_>>(), [1, 2]);
        let invalid = p.begin().unwrap();
        assert_eq!(p.pins().collect::<Vec<_>>(), [1]);
        p.end(invalid, false);
        p.end(slow, true);
        assert!(p.pins().next().is_none());
        assert!(!p.pin(slow, 3));
    }

    #[test]
    fn failed_and_late_completions_cannot_release_another_request() {
        let mut p = Preparations::default();
        let old = start(&mut p, 4);
        let new = start(&mut p, 4);
        p.end(old, false);
        p.end(new, true);
        p.end(new, false);
        p.commit_unpin(40);
        assert_eq!(p.pins().collect::<Vec<_>>(), [4]);
        p.commit_unpin(4);
        assert!(p.pins().next().is_none());
        let refused = start(&mut p, 5);
        p.end(refused, false);
        assert!(p.pins().next().is_none());
    }

    #[test]
    fn early_handoff_and_close_never_restore_a_pin() {
        let mut p = Preparations::default();
        let seq = start(&mut p, 1);
        p.commit_unpin(1);
        p.end(seq, true);
        assert!(p.pins().next().is_none());
        let late = p.begin().unwrap();
        let slow = start(&mut p, 2);
        let ready = start(&mut p, 3);
        p.end(ready, true);
        p.close();
        assert!(!p.pin(late, 4));
        p.end(slow, true);
        assert!(p.pins().next().is_none());
        assert!(p.begin().is_none());
    }
}
