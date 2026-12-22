//! Follow terrain shares its active anchor's survey and quantization.
//! A map-only frame cannot host driveable terrain.
use super::{prepare, Request};
use serde_json::{
    value::{to_raw_value, RawValue},
    Value,
};

pub(super) type Center = (f64, f64);

/// Only a client with an installed block can move to a follow block.
/// Keep two offers for out-of-order replies from the two worker credits.
#[derive(Default)]
pub(super) struct Blocks {
    current: Option<Center>,
    offered: [Option<Center>; 2],
}

impl Blocks {
    pub(super) fn reset(&mut self, first: Option<Center>) {
        self.current = first;
        self.offered = [None; 2];
    }

    pub(super) fn offer(&mut self, center: Center) {
        if self.offered[0] != Some(center) {
            self.offered = [Some(center), self.offered[0]];
        }
    }

    fn commit(&mut self, center: Center) {
        if self.offered.contains(&Some(center)) {
            self.current = Some(center);
            for slot in &mut self.offered {
                if *slot == Some(center) {
                    *slot = None;
                }
            }
        }
    }
}

fn snap(value: &Value, grid: f64) -> Option<f64> {
    let value = prepare::number(value)?;
    if !value.is_finite() || !(grid.is_finite() && grid > 0.) {
        return None;
    }
    // Both Lua and heightmap.snap round negative ties towards +infinity.
    let rounded = (value / grid + 0.5).floor() * grid + 0.;
    (rounded.abs() < (1u64 << 53) as f64).then_some(rounded)
}

pub(super) fn failure(request: &Value, aid: &Value, error: &str) -> Box<RawValue> {
    RawValue::from_string(format!(
        r#"{{"type":"terrain_error","requestId":{request},"anchorId":{aid},"error":{}}}"#,
        to_raw_value(error).expect("error string")
    ))
    .expect("JSON terrain request")
}

impl Request<'_> {
    /// A terrain commit may also acknowledge a new anchor. Confirm
    /// both coordinates before changing the active frame.
    pub fn commit_center(&self, world: &super::Description) -> Option<Center> {
        if self.kind != "commit_terrain" {
            return None;
        }
        let grid = f64::from(world.block) * world.square / 8.;
        Some((
            snap(self.msg.get("cx")?, grid)?,
            snap(self.msg.get("cy")?, grid)?,
        ))
    }

    pub(super) fn follow_target(&self, grid: f64) -> Option<(u64, Center)> {
        let id = self.client.active?;
        if self.client.unloaded
            || self.client.blocks.current.is_none()
            || !self.client.terrain_files
            || self.client.lease().is_none()
            || self.msg.get("anchorId")?.as_f64()? != id as f64
        {
            return None;
        }
        Some((
            id,
            (
                snap(self.msg.get("cx")?, grid)?,
                snap(self.msg.get("cy")?, grid)?,
            ),
        ))
    }

    pub fn refuse_follow(&self, error: &str) {
        let msg = failure(
            self.msg.get("requestId").unwrap_or(&Value::Null),
            self.msg.get("anchorId").unwrap_or(&Value::Null),
            error,
        );
        let _ = self.reply.send(&msg);
    }

    pub fn commit_follow(&mut self, world: &super::Description) {
        if self.kind == "commit_terrain" {
            if let Some((_, center)) =
                self.follow_target(f64::from(world.block) * world.square / 8.)
            {
                self.client.blocks.commit(center);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn snap_numeric_text_and_negative_ties() {
        for (v, expected) in [
            (json!("385"), 512.),
            (json!(-128), 0.),
            (json!(-128.01), -256.),
            (json!(128), 256.),
        ] {
            assert_eq!(snap(&v, 256.), Some(expected));
        }
        for v in [json!(null), json!("NaN"), json!({}), json!(1e50)] {
            assert_eq!(snap(&v, 256.), None);
        }
    }

    #[test]
    fn offer_lifetime_stops_at_a_frame_change() {
        let mut blocks = Blocks::default();
        blocks.reset(Some((0., 0.)));
        blocks.offer((512., 0.));
        blocks.offer((0., 512.));
        blocks.commit((256., 256.));
        assert_eq!(blocks.current, Some((0., 0.)));
        blocks.commit((512., 0.));
        assert_eq!(blocks.current, Some((512., 0.)));
        blocks.reset(None);
        blocks.commit((0., 512.));
        assert_eq!(blocks.current, None);
    }
}
