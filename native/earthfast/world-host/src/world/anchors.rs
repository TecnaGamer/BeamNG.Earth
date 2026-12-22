//! Session-thread ownership of ENU frames. Only published anchors may be
//! named by a game frame. Workers hold their own references during builds.
use super::{Backend, Client, World};
use crate::Server;
use earth_world::{geodesy::Frame, host::pruning, terrain::anchor::Anchor};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

#[derive(Default)]
pub struct Anchors {
    last: u64,
    preparing: BTreeMap<u64, Arc<Anchor>>,
    live: BTreeMap<u64, Arc<Anchor>>,
    ready: BTreeSet<u64>,
}

impl Anchors {
    /// Reserve on the session thread before dispatch to any worker.
    /// Game numbers have 53 significant bits. Never alias an older ID.
    pub fn begin(&mut self, anchor: Anchor) -> Option<(u64, Arc<Anchor>)> {
        if self.last >= (1 << 53) - 1 {
            return None;
        }
        self.last += 1;
        let anchor = Arc::new(anchor);
        self.preparing.insert(self.last, anchor.clone());
        Some((self.last, anchor))
    }
    /// A cancelled build must never publish through a stale completion.
    pub fn abandon(&mut self, id: u64) -> bool {
        self.preparing.remove(&id).is_some()
    }
    pub fn publish(&mut self, id: u64) -> bool {
        let Some(anchor) = self.preparing.remove(&id) else {
            return false;
        };
        self.live.insert(id, anchor);
        true
    }
    pub fn get(&self, id: u64) -> Option<&Arc<Anchor>> {
        self.live.get(&id)
    }

    /// A delayed cutoff has elapsed. Coalesce duplicates before the pass.
    pub fn due(&mut self, cutoff: u64) {
        if self.live.range(..cutoff).next().is_some()
            || self.preparing.range(..cutoff).next().is_some()
        {
            self.ready.insert(cutoff);
        }
    }
    pub fn needs_retry(&self) -> bool {
        !self.ready.is_empty()
    }

    fn retire(&mut self, held: &BTreeSet<u64>, mut busy: BTreeSet<u64>) -> Vec<u64> {
        if self.ready.is_empty() {
            return vec![];
        }
        let mut retired = vec![];
        if let Some(cutoff) = pruning::take_ready(&mut self.ready, held) {
            let pins = self.preparing.keys().copied().collect();
            busy.extend(
                self.live
                    .range(..cutoff)
                    .filter(|(_, a)| Arc::strong_count(a) > 1)
                    .map(|(&id, _)| id),
            );
            let (ids, retry) = pruning::retire(
                cutoff,
                self.live.range(..cutoff).map(|(&id, _)| id),
                &pins,
                &busy,
            );
            for id in &ids {
                self.live.remove(id);
            }
            retired = ids;
            if retry {
                self.ready.insert(cutoff);
            }
        }
        if !self.ready.is_empty() {
            let known = self
                .preparing
                .keys()
                .chain(self.live.keys())
                .copied()
                .collect();
            pruning::compact(&mut self.ready, held, &known);
        }
        retired
    }
}

impl<B: Backend> World<B> {
    /// Anchor lookup for Server::enable_ground. The worker receives a
    /// snapshot, so an in-flight answer never reads a replaced frame.
    pub fn ground_anchor(&self, _: &Client, id: u64) -> Option<(Frame, u32)> {
        let a = self.resources.anchors.get(id)?;
        Some((*a.frame(), a.zooms().levels[0]))
    }
}

impl<B: Backend> Server<World<B>> {
    /// Run after any cutoff becomes due or on the retry timer. The backend
    /// adds slots, file deletes and outstanding swap holds. Only returned IDs
    /// are eligible for cache eviction and file cleanup.
    pub fn retire_anchors(&mut self, mut busy: BTreeSet<u64>) -> Vec<u64> {
        let r = &mut self.service.resources;
        if !r.anchors.needs_retry() {
            return vec![];
        }
        for socket in self.clients.values() {
            busy.extend(socket.session.active);
            busy.extend(socket.session.preparations.pins());
        }
        r.anchors.retire(&r.leases.held_anchors().collect(), busy)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn begin(a: &mut Anchors) -> (u64, Arc<Anchor>) {
        a.begin(Anchor::new(42., 0., 32, 16, 1024.)).unwrap()
    }
    #[test]
    fn cancellation_late_publication_and_worker_pin() {
        let mut a = Anchors::default();
        let (cancelled, _) = begin(&mut a);
        let (first, job) = begin(&mut a);
        let (second, _) = begin(&mut a);
        assert_eq!(first, 2);
        assert!(a.abandon(cancelled));
        assert!(!a.publish(cancelled));
        assert!(a.get(first).is_none());
        a.due(second);
        assert!(a.retire(&BTreeSet::new(), BTreeSet::new()).is_empty());
        assert!(a.needs_retry());
        assert!(a.publish(first));
        assert!(!a.publish(first));
        assert!(a.retire(&BTreeSet::new(), BTreeSet::new()).is_empty());
        drop(job);
        assert_eq!(a.retire(&BTreeSet::new(), BTreeSet::new()), [first]);
        assert!(!a.needs_retry());
        assert!(a.publish(second));
    }

    #[test]
    fn preparation_pin_hands_off_to_active_without_a_retirement_gap() {
        let mut a = Anchors::default();
        let mut client = Client::default();
        let seq = client.preparations.begin().unwrap();
        let (view, _) = begin(&mut a);
        assert!(client.preparations.pin(seq, view));
        assert!(a.publish(view));
        client.preparations.end(seq, true);
        let (other, _) = begin(&mut a);
        assert!(a.publish(other));
        a.due(other);
        let retire = |a: &mut Anchors, c: &Client| {
            a.retire(
                &BTreeSet::new(),
                c.preparations.pins().chain(c.active).collect(),
            )
        };
        assert!(retire(&mut a, &client).is_empty());
        client.active = Some(view);
        client.preparations.commit_unpin(view);
        assert!(client.preparations.pins().next().is_none());
        assert!(retire(&mut a, &client).is_empty());
        client.active = Some(other);
        assert_eq!(retire(&mut a, &client), [view]);
        assert!(!a.needs_retry());
    }

    #[test]
    fn blocked_cutoffs_and_busy_anchors_are_rechecked() {
        let mut a = Anchors::default();
        for _ in 0..5 {
            let (id, _) = begin(&mut a);
            assert!(a.publish(id));
        }
        for id in 2..=5 {
            a.due(id);
        }
        let held = BTreeSet::from([3]);
        assert_eq!(a.retire(&held, BTreeSet::from([2])), [1]);
        assert!(a.needs_retry());
        assert_eq!(a.retire(&held, BTreeSet::new()), [2]);
        assert!(a.needs_retry());
        assert_eq!(a.retire(&BTreeSet::new(), BTreeSet::new()), [3, 4]);
        assert!(a.get(5).is_some());
        assert!(!a.needs_retry());
    }
}
