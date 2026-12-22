//! The spatial portion of a commit. The world backend owns tile keys,
//! pending loads and the first block. Update only visible footprints.
use super::{anchors::Anchors, Client};
use earth_world::rebase::{Bounds, Position, Shift};

#[derive(Debug, PartialEq, Eq)]
pub enum Change {
    Unchanged,
    Unknown,
    Initial,
    Rebase,
    Teleport,
}

#[derive(Default)]
pub struct View {
    pub focus: Position,
    pub velocity: Position,
    pub camera: Option<Position>,
}

impl Client {
    /// The backend passes the first terrain centre and extent, or None for
    /// a map-only anchor. Its visible keys keep their original order.
    pub fn activate<K>(
        &mut self,
        anchors: &Anchors,
        aid: u64,
        first: Option<(Position, Bounds)>,
        shown: &mut Vec<(u64, K, Bounds)>,
    ) -> Change {
        if self.active == Some(aid) {
            return Change::Unchanged;
        }
        let Some(new) = anchors.get(aid) else {
            self.preparations.commit_unpin(aid);
            return Change::Unknown;
        };
        let change = if let Some(old) = self.active.and_then(|id| anchors.get(id)) {
            let shift = Shift {
                from: *old.frame(),
                to: *new.frame(),
            };
            let moved = shift.location(self.view.focus, self.view.camera, first);
            for (_, _, bb) in shown {
                *bb = shift.bounds(*bb);
            }
            self.view.focus = moved.focus;
            self.view.camera = moved.camera;
            if moved.teleport {
                self.view.velocity = (0., 0.);
                Change::Teleport
            } else {
                Change::Rebase
            }
        } else {
            shown.retain(|(id, _, _)| anchors.get(*id).is_some());
            self.view = View {
                focus: first.map(|v| v.0).unwrap_or_default(),
                ..Default::default()
            };
            Change::Initial
        };
        // A ready preparation remains pinned right up to this handoff.
        self.previous = self.active.replace(aid);
        self.blocks.reset(first.map(|(center, _)| center));
        self.preparations.commit_unpin(aid);
        change
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world::terrain::anchor::Anchor;
    fn add(anchors: &mut Anchors, lon: f64) -> u64 {
        let (id, _) = anchors.begin(Anchor::new(0., lon, 32, 15, 1024.)).unwrap();
        assert!(anchors.publish(id));
        id
    }

    #[test]
    fn first_rebase_and_teleport() {
        let mut client = Client::default();
        let mut anchors = Anchors::default();
        let a = add(&mut anchors, 0.);
        let b = add(&mut anchors, 0.001);
        let c = add(&mut anchors, 45.);
        let bb = (-512., -512., 512., 512.);
        let block = Some(((0., 0.), bb));
        let mut shown = vec![(99, "stale", bb), (a, "A", bb), (a, "B", bb)];
        assert_eq!(
            client.activate(&anchors, a, block, &mut shown),
            Change::Initial
        );
        assert_eq!(shown.len(), 2);
        client.view.camera = Some((60., 15.));
        client.view.velocity = (10., 0.);
        let seq = client.preparations.begin().unwrap();
        assert!(client.preparations.pin(seq, b));
        client.preparations.end(seq, true);
        assert_eq!(
            client.activate(&anchors, b, block, &mut shown),
            Change::Rebase
        );
        assert!(client.preparations.pins().next().is_none());
        assert_eq!(client.active, Some(b));
        assert_eq!(client.view.velocity, (10., 0.));
        assert!((client.view.focus.0 + 111.31949).abs() < 1e-4);
        assert!((client.view.camera.unwrap().0 + 51.31949).abs() < 1e-4);
        assert_eq!(shown[0].1, "A");
        assert!(shown[0].2 .0 < -623.);
        assert_eq!(shown[1].1, "B");
        let previous = shown.clone();
        assert_eq!(
            client.activate(&anchors, b, None, &mut shown),
            Change::Unchanged
        );
        assert_eq!(
            client.activate(&anchors, 99, None, &mut shown),
            Change::Unknown
        );
        assert_eq!(shown, previous);
        assert_eq!(client.active, Some(b));
        assert_eq!(
            client.activate(&anchors, c, block, &mut shown),
            Change::Teleport
        );
        assert_eq!(client.view.focus, (0., 0.));
        assert_eq!(client.view.velocity, (0., 0.));
        assert!(client.view.camera.is_none());
    }
}
