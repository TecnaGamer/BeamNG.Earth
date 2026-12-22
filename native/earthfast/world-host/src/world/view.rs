//! Opening the 3D map with an active car requires a frame, not another
//! driveable block. Let the backend request terrain for the first anchor.
use super::{prepare, Description, Request};
use crate::SendError;
use earth_world::terrain::anchor::Anchor;
use serde_json::{value::RawValue, Value};
use std::sync::Arc;

impl Request<'_> {
    pub(super) fn progress(&self, request: &Value) -> Result<(), SendError> {
        let progress = RawValue::from_string(format!(
            r#"{{"type":"anchor_progress","requestId":{request},"stage":"preparing","elapsed":0.0}}"#
        ))
        .expect("validated request id");
        self.reply.send(&progress)
    }

    /// Try the map fast path before scheduling a terrain worker. A false
    /// result leaves the request untouched. The callback queues optional
    /// background effects (colour region preparation, horizon grids).
    pub fn try_map_view(
        &mut self,
        world: &Description,
        fine: u32,
        prepared: impl FnOnce(u64, &prepare::Plan, &Arc<Anchor>),
    ) -> Result<bool, SendError> {
        if self.kind != "prepare_anchor"
            || self.msg.get("purpose").and_then(Value::as_str) != Some("view")
        {
            return Ok(false);
        }
        let Some(car) = self
            .client
            .active
            .and_then(|a| self.resources.anchors.get(a))
        else {
            return Ok(false);
        };
        let request = self.msg.get("requestId").unwrap_or(&Value::Null);
        self.progress(request)?;
        let state = &mut self.client.preparations;
        let seq = state.begin().ok_or(SendError::Disconnected)?;
        let size = f64::from(world.block) * world.square;
        let old = Some((car.frame(), self.client.view.focus));
        let plan = match prepare::parse(self.msg, size / 8., old) {
            Ok(plan) => plan,
            Err(reply) => {
                state.end(seq, false);
                self.reply.send(&reply)?;
                return Ok(true);
            }
        };
        let anchor = Anchor::view(plan.lat, plan.lon, world.cells, fine, size);
        let Some((id, anchor)) = self.resources.anchors.begin(anchor) else {
            state.end(seq, false);
            let failure = RawValue::from_string(format!(
                r#"{{"type":"anchor_error","requestId":{request},"stage":"preparing","error":"anchor IDs exhausted"}}"#
            ))
            .expect("validated request id");
            self.reply.send(&failure)?;
            return Ok(true);
        };
        if !state.pin(seq, id) {
            self.resources.anchors.abandon(id);
            state.end(seq, false);
            return Err(SendError::Disconnected);
        }
        self.resources.anchors.publish(id);
        prepared(id, &plan, &anchor);
        let result = self.reply.send(&plan.view_reply(id));
        state.end(seq, result.is_ok());
        result.map(|()| true)
    }
}
