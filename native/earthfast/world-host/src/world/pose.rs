//! The caller handles anchor ownership and any implicit commit before a pose.
use super::{anchors::Anchors, handoff::View, prepare, Client};
use crate::Message;
use earth_world::{
    host::blockfiles::ticket,
    rebase::{Position, Shift},
};
use serde_json::Value;

const VIEW_AWAY_M: f64 = 50.;

fn camera(msg: &Message, (fx, fy): Position) -> Option<Position> {
    let cam = msg.get("cam")?.as_object()?;
    // A 3D map orbit can put the camera kilometres behind its target.
    // Fall back to the free camera only when the target pair is absent.
    let (x, y) = match (cam.get("tx"), cam.get("ty")) {
        (Some(x), Some(y)) if !x.is_null() && !y.is_null() => (x, y),
        _ => (cam.get("x")?, cam.get("y")?),
    };
    // Unlike the player fields, camera coordinates must be JSON numbers.
    let (x, y) = (x.as_f64()?, y.as_f64()?);
    (earth_ground_query::py_hypot(x - fx, y - fy) > VIEW_AWAY_M).then_some((x, y))
}

pub(super) fn number(msg: &Message, key: &str) -> Option<f64> {
    match msg.get(key) {
        None | Some(Value::Null) => Some(0.),
        Some(v) => prepare::number(v).filter(|n| n.is_finite()),
    }
}

impl Client {
    /// Validate motion before treating an incoming pose as an implicit
    /// acknowledgement. Malformed motion must not consume a pending frame.
    pub fn can_adopt_pose(msg: &Message) -> bool {
        ["x", "y", "vx", "vy", "z"]
            .iter()
            .all(|k| number(msg, k).is_some())
    }

    fn pose(&self, anchors: &Anchors, msg: &Message) -> Option<(View, f64)> {
        let active = self.active?;
        let dest = anchors.get(active)?;
        let aid = ticket(msg.get("anchorId")?.as_f64()?)?;
        let mut focus = (number(msg, "x")?, number(msg, "y")?);
        let velocity = (number(msg, "vx")?, number(msg, "vy")?);
        let (camera, z) = if aid == active {
            (camera(msg, focus), number(msg, "z")?)
        } else {
            // A late pose still moves the player. Project at zero elevation,
            // keep the new frame's height and discard the old visual focus.
            let shift = Shift {
                from: *anchors.get(aid)?.frame(),
                to: *dest.frame(),
            };
            focus = shift.project(focus);
            if !focus.0.is_finite() || !focus.1.is_finite() {
                return None;
            }
            (None, self.player_z)
        };
        Some((
            View {
                focus,
                velocity,
                camera,
            },
            z,
        ))
    }

    /// A malformed pose must not advance just one of position and velocity.
    pub fn update_pose(&mut self, anchors: &Anchors, msg: &Message) -> bool {
        let Some((view, z)) = self.pose(anchors, msg) else {
            return false;
        };
        self.view = view;
        self.player_z = z;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world::terrain::anchor::Anchor;
    use serde_json::json;

    fn frames() -> Anchors {
        let mut anchors = Anchors::default();
        for lon in [0., 0.001] {
            let (aid, _) = anchors.begin(Anchor::new(0., lon, 32, 15, 1024.)).unwrap();
            assert!(anchors.publish(aid));
        }
        anchors
    }

    #[test]
    fn player_numeric_compatibility_and_missing_defaults() {
        let anchors = frames();
        let mut c = Client {
            active: Some(1),
            ..Default::default()
        };
        let msg = json!({"anchorId":1.0,"x":" １_０ ","y":-4.5,"vx":true,"vy":"-2","z":1500});
        assert!(c.update_pose(&anchors, msg.as_object().unwrap()));
        assert_eq!(c.view.focus, (10., -4.5));
        assert_eq!(c.view.velocity, (1., -2.));
        assert_eq!(c.player_z, 1500.);
        let reset = json!({"anchorId":1,"vx":null,"z":null});
        assert!(c.update_pose(&anchors, reset.as_object().unwrap()));
        assert_eq!(c.view.focus, (0., 0.));
        assert_eq!(c.view.velocity, (0., 0.));
        assert_eq!(c.player_z, 0.);
    }

    #[test]
    fn orbit_precedes_free_camera_and_distance_is_strict() {
        let anchors = frames();
        let mut c = Client {
            active: Some(1),
            ..Default::default()
        };
        for (cam, expected) in [
            (json!({"x":5000,"y":0,"tx":200,"ty":0}), Some((200., 0.))),
            (json!({"x":5000,"y":0,"tx":40,"ty":60}), None),
            (
                json!({"x":40,"y":60.01,"tx":3,"ty":null}),
                Some((40., 60.01)),
            ),
            (json!({"x":200,"y":0}), Some((200., 0.))),
            (json!({"x":200,"y":0,"tx":"500","ty":1}), None),
            (json!({"x":true,"y":400}), None),
        ] {
            let msg = json!({"anchorId":1,"x":10,"y":20,"cam":cam});
            assert!(c.update_pose(&anchors, msg.as_object().unwrap()));
            assert_eq!(c.view.camera, expected);
        }
    }

    #[test]
    fn late_pose_projects_focus_only_and_does_not_reactivate_old_anchor() {
        let anchors = frames();
        let mut c = Client {
            active: Some(2),
            ..Default::default()
        };
        let current = json!({"anchorId":2,"z":1200,"cam":{"x":200,"y":0}});
        assert!(c.update_pose(&anchors, current.as_object().unwrap()));
        assert!(c.view.camera.is_some());
        let late =
            json!({"anchorId":1,"x":10,"y":5,"z":2000,"vx":12,"vy":-3,"cam":{"x":999,"y":0}});
        assert!(c.update_pose(&anchors, late.as_object().unwrap()));
        assert_eq!(c.active, Some(2));
        assert!((c.view.focus.0 + 101.31949).abs() < 1e-5);
        assert_eq!(c.view.focus.1, 5.);
        assert_eq!(c.view.velocity, (12., -3.));
        assert_eq!(c.player_z, 1200.);
        assert_eq!(c.view.camera, None);
    }

    #[test]
    fn missing_frames_and_invalid_motion_leave_every_field_unchanged() {
        let anchors = frames();
        let mut c = Client::default();
        let initial = json!({"anchorId":1,"x":10,"y":5,"z":3,"vx":4,"vy":2,"cam":{"x":300,"y":0}});
        assert!(!c.update_pose(&anchors, initial.as_object().unwrap()));
        c.active = Some(1);
        assert!(c.update_pose(&anchors, initial.as_object().unwrap()));
        for bad in [
            json!({}),
            json!({"anchorId":3}),
            json!({"anchorId":1.25}),
            json!({"anchorId":1,"x":"1e309"}),
            json!({"anchorId":1,"y":"NaN"}),
            json!({"anchorId":1,"vx":"-inf"}),
            json!({"anchorId":1,"vy":[]}),
            json!({"anchorId":1,"z":"bad"}),
        ] {
            assert!(!c.update_pose(&anchors, bad.as_object().unwrap()));
            assert_eq!(c.view.focus, (10., 5.));
            assert_eq!(c.view.velocity, (4., 2.));
            assert_eq!(c.view.camera, Some((300., 0.)));
            assert_eq!(c.player_z, 3.);
        }
    }
}
