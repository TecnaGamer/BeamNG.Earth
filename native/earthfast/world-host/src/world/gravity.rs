mod worker;
use super::{anchors::Anchors, pose::number, Client};
use crate::{Message, Reply};
use earth_world::{
    geodesy::Point,
    gravity::{location, Reading, Source},
    host::blockfiles::ticket,
};
use serde_json::value::RawValue;
pub use worker::Pool;

fn encode(reading: Reading) -> Box<RawValue> {
    let (lat, lon, h) = reading.position;
    let source = match reading.source {
        Source::Normal => "normal",
        Source::Egm2008 => "egm2008",
    };
    // Decimal formatting rounds the exact binary value ties-to-even like
    // Python round. Scaling and rounding in binary would lose half steps.
    RawValue::from_string(format!(
        r#"{{"type":"gravity","v":1,"g":{:.7},"lat":{lat:.6},"lon":{lon:.6},"h":{h:.1},"source":"{source}"}}"#,
        reading.g
    )).expect("finite gravity reading")
}

impl Client {
    /// Only after update_pose accepts the player's motion.
    pub fn gravity_due(&self, anchors: &Anchors, msg: &Message, source: Source) -> Option<Point> {
        let aid = ticket(msg.get("anchorId")?.as_f64()?)?;
        let xyz = (number(msg, "x")?, number(msg, "y")?, number(msg, "z")?);
        let point = location(anchors.get(aid)?.frame(), xyz)?;
        self.gravity
            .is_none_or(|last| last.due(point, source))
            .then_some(point)
    }

    pub fn normal_gravity(&mut self, position: Point, reply: Reply<'_>) {
        if let Some(value) = Reading::normal(position) {
            if reply.send(&encode(value)).is_ok() {
                self.gravity = Some(value);
            }
        }
    }
    pub(super) fn replay_gravity(&self, reply: Reply<'_>) {
        if let Some(value) = self.gravity {
            let _ = reply.send(&encode(value));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn round_exact_floats_and_keep_protocol_order() {
        let reading = Reading {
            position: (-0.0000001, 105.0000001, 15.25),
            g: 9.7803253359,
            source: Source::Normal,
        };
        assert_eq!(
            encode(reading).get(),
            r#"{"type":"gravity","v":1,"g":9.7803253,"lat":-0.000000,"lon":105.000000,"h":15.2,"source":"normal"}"#
        );
    }
}
