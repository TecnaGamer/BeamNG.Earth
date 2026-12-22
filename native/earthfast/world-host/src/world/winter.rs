//! Fixed scenarios are independent of player elevation and time. Compute
//! the window once before polling and only update coordinates per driver.
use super::{pose::number, Request};
use crate::weather::{
    present,
    snow_tracker::{Pose, State},
};
use earth_world::{gravity::location, host::blockfiles::ticket};
use serde_json::{value::to_raw_value, Value};
use std::time::SystemTime;

pub struct Preset {
    template: Value,
    bin: i64,
}

pub(crate) fn begin(r: &mut Request<'_>) -> Option<(crate::weather::snow_tracker::Job, bool)> {
    if r.client.unloaded {
        return None;
    }
    let anchor = r
        .msg
        .get("anchorId")
        .and_then(Value::as_f64)
        .and_then(ticket)?;
    let frame = r.resources.anchors.get(anchor)?;
    let (Some(x), Some(y), Some(z)) = (number(r.msg, "x"), number(r.msg, "y"), number(r.msg, "z"))
    else {
        return None;
    };
    let (lat, lon, altitude) = location(frame.frame(), (x, y, z))?;
    let at = SystemTime::UNIX_EPOCH
        .elapsed()
        .unwrap_or_default()
        .as_secs_f64();
    let tracker = r.client.snow.get_or_insert_with(Default::default);
    let update = tracker.begin(
        Pose {
            point: (lat, lon),
            altitude,
            anchor,
        },
        at,
    );
    update.job.map(|job| (job, update.check_table))
}
impl Preset {
    pub fn new(name: &str, roads: bool) -> Option<Self> {
        let state = present::preset_message(name, 0., 0., -1, None, roads).ok()?;
        Some(Self {
            template: state.message,
            bin: state.parts.ground[8],
        })
    }

    pub fn pose(&mut self, r: &mut Request<'_>) {
        let Some((job, _)) = begin(r) else { return };
        let (lat, lon) = job.pose.point;
        let tracker = r.client.snow.as_mut().unwrap();
        let at = SystemTime::UNIX_EPOCH
            .elapsed()
            .unwrap_or_default()
            .as_secs_f64();
        self.template["lat"] = lat.into();
        self.template["lon"] = lon.into();
        let state = to_raw_value(&self.template)
            .map(|message| State {
                message,
                depth_bin: self.bin,
                pack_pending: false,
            })
            .map_err(|_| 0.);
        if let Some(payload) = tracker.complete(job, at, state) {
            let _ = r.reply.send(payload);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn repeating_a_preset_preserves_bins_and_road_appearance() {
        assert!(Preset::new("real", true).is_none());
        for name in ["light", "heavy", "ice"] {
            for roads in [true, false] {
                let p = Preset::new(name, roads).unwrap();
                let banks = p.template["look"]["banks"].as_array().map(|rows| {
                    rows.iter()
                        .map(|row| row.as_i64().unwrap())
                        .collect::<Vec<_>>()
                });
                let next =
                    present::preset_message(name, 0., 0., p.bin, banks.as_deref(), roads).unwrap();
                assert_eq!(next.message, p.template);
                assert_eq!(p.template.get("look").is_some(), roads);
            }
        }
    }
}
