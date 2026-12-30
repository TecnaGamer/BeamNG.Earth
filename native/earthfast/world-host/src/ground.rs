//! Ground-height requests beyond the loaded block. Validate on the host,
//! then send the owned job to a worker with the original connection ID.
//! Responses are ready for Reply::send or Server::send on completion.
use crate::Message;
use earth_ground_query::{heights, validate, Error};
use earth_world::geodesy::Frame;
use serde::{ser::SerializeMap, Serialize, Serializer};
use serde_json::{
    value::{to_raw_value, RawValue},
    Value,
};

#[derive(Debug)]
pub struct Job {
    id: Value,
    anchor: Value,
    frame: Frame,
    cap: u32,
    points: Vec<(f64, f64)>,
}

/// Snapshot the anchor at receipt. A later teleport or a session ending
/// cannot retarget work already in the queue.
pub fn prepare(
    msg: &Message,
    anchor: impl FnOnce(u64) -> Option<(Frame, u32)>,
    has_elevation: bool,
) -> Result<Job, Box<RawValue>> {
    let id = msg.get("id").unwrap_or(&Value::Null);
    let aid = msg.get("anchorId").unwrap_or(&Value::Null);
    let fail = |error| encode(id, aid, &[], Some(error));
    let raw = msg.get("pts").and_then(Value::as_array);
    validate(raw.map(Vec::len)).map_err(fail)?;
    // The existing protocol allows bool as an integer anchor key,
    // but excludes it from point coordinates.
    let key = match aid {
        Value::Bool(b) => Some(u64::from(*b)),
        v => v.as_u64(),
    };
    let (frame, cap) = key.and_then(anchor).ok_or_else(|| fail("no such anchor"))?;
    if !has_elevation {
        return Err(fail("no elevation data"));
    }
    let number = |v: &Value| v.as_f64().unwrap_or(f64::NAN);
    let points = raw
        .expect("validated array")
        .as_chunks::<2>()
        .0
        .iter()
        .map(|[x, y]| (number(x), number(y)))
        .collect();
    Ok(Job {
        id: id.clone(),
        anchor: aid.clone(),
        frame,
        cap,
        points,
    })
}

impl Job {
    pub(crate) fn anchor(&self) -> &Value {
        &self.anchor
    }

    /// Sample once per zoom, in ascending order. A provider may call
    /// Tiles::points, then retry missing or polar data from its fallback.
    /// Only a final failure (the protocol error name) discards all heights.
    pub fn resolve(
        self,
        mut sample: impl FnMut(u32, &[f64], &[f64]) -> Result<Vec<f64>, &'static str>,
    ) -> Box<RawValue> {
        let mut lat = Vec::new();
        let mut lon = Vec::new();
        let result = heights(
            &self.points,
            self.cap,
            |x, y| self.frame.coordinates(x, y),
            |zoom, batch| {
                lat.clear();
                lon.clear();
                lat.extend(batch.iter().map(|p| p.lat));
                lon.extend(batch.iter().map(|p| p.lon));
                sample(zoom, &lat, &lon)
            },
            |la, lo, h| self.frame.up(la, lo, h),
        );
        match result {
            Ok(z) => encode(&self.id, &self.anchor, &z, None),
            Err(e) => {
                let reason = match e {
                    Error::Count => "ValueError",
                    Error::Provider(reason) => reason,
                };
                encode(&self.id, &self.anchor, &[], Some(reason))
            }
        }
    }
}

// Keep wire order while writing the numeric slots directly to JSON. A
// null would create a hole in Lua's array, changing its reported length.
struct Slots<'a>(&'a [Option<f64>]);
impl Serialize for Slots<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_seq(self.0.iter().map(|v| match v {
            Some(z) if z.is_finite() => Value::from(*z),
            _ => Value::Bool(false),
        }))
    }
}

struct Response<'a> {
    id: &'a Value,
    anchor: &'a Value,
    z: Slots<'a>,
    error: Option<&'a str>,
}
impl Serialize for Response<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut m = serializer.serialize_map(None)?;
        m.serialize_entry("type", "ground_result")?;
        m.serialize_entry("id", self.id)?;
        m.serialize_entry("anchorId", self.anchor)?;
        m.serialize_entry("z", &self.z)?;
        if let Some(error) = self.error {
            m.serialize_entry("error", error)?;
        }
        m.end()
    }
}

fn encode(id: &Value, anchor: &Value, z: &[Option<f64>], error: Option<&str>) -> Box<RawValue> {
    to_raw_value(&Response {
        id,
        anchor,
        z: Slots(z),
        error,
    })
    .expect("JSON IDs, finite heights and string fields")
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world::terrain::resident::Tiles;
    use serde_json::json;

    fn prepare_json(request: &str) -> Result<Job, Box<RawValue>> {
        let msg = serde_json::from_str(request).unwrap();
        prepare(
            &msg,
            |id| (id == 1).then(|| (Frame::new(43.2965, 5.3698, 0.), 15)),
            true,
        )
    }

    #[test]
    fn ordinary_matches_dev_coordinates_batches_and_reply() {
        // Captured on b648dc3 with a synthetic elevation provider.
        let request = r#"{"type":"ground","id":10,"anchorId":1,"pts":[0,0,2000,300,15000,-9000,0,0,-2000,-300]}"#;
        let mut calls = Vec::new();
        let reply = prepare_json(request).unwrap().resolve(|zoom, lat, lon| {
            calls.push((zoom, lat.to_vec(), lon.to_vec()));
            Ok(lat
                .iter()
                .zip(lon)
                .enumerate()
                .map(|(i, (&a, &b))| {
                    a * 1.25 - b * 0.375 + 1600.125 + f64::from(zoom) * 0.125 + i as f64 * 0.25
                })
                .collect())
        });
        assert_eq!(
            calls,
            [
                (8, vec![43.215341358393815], vec![5.5544022138236535]),
                (
                    11,
                    vec![43.299197649987484, 43.293797038258774],
                    vec![5.3944474767043396, 5.345154704448204]
                ),
                (12, vec![43.2965; 2], vec![5.369800000000001; 2])
            ]
        );
        assert_eq!(
            reply.get(),
            r#"{"type":"ground_result","id":10,"anchorId":1,"z":[1653.73,1653.28,1629.08,1653.98,1653.54]}"#
        );
    }

    #[test]
    fn reject_before_scheduling() {
        for (pts, error) in [
            (json!(null), "bad request"),
            (json!({}), "bad request"),
            (json!([1]), "bad points"),
            (json!(vec![1; 1026]), "bad points"),
        ] {
            let msg = serde_json::from_value(json!({"anchorId":1,"pts":pts})).unwrap();
            let rejected = prepare(&msg, |_| unreachable!(), false).unwrap_err();
            let values: Value = serde_json::from_str(rejected.get()).unwrap();
            assert_eq!(
                values,
                json!({"type":"ground_result","id":null,"anchorId":1,"z":[],"error":error})
            );
        }
        for key in ["1.0", "false", "null", "-1", r#""1""#] {
            let rejected = prepare_json(&format!(r#"{{"anchorId":{key},"pts":[]}}"#)).unwrap_err();
            assert!(rejected.get().contains("no such anchor"));
        }
        let msg = serde_json::from_str(r#"{"anchorId":1,"pts":[]}"#).unwrap();
        assert!(prepare(&msg, |_| None, false)
            .unwrap_err()
            .get()
            .contains("no such anchor"));
        assert!(prepare(&msg, |_| Some((Frame::new(0., 0., 0.), 1)), false)
            .unwrap_err()
            .get()
            .contains("no elevation data"));
    }

    #[test]
    fn real_tiles_preserve_bool_anchor_and_bad_slots() {
        let pixels = vec![42.125; 512 * 512];
        let mut tiles = Tiles::new(0).unwrap();
        tiles.insert(0, 0, &pixels).unwrap();
        let msg=serde_json::from_str(r#"{"type":"ground","id":"a","anchorId":true,"pts":[false,1,0,0,1,"5",20000000,0,null,1,0,0]}"#).unwrap();
        let job = prepare(
            &msg,
            |key| (key == 1).then(|| (Frame::new(0., 0., 10.), 0)),
            true,
        )
        .unwrap();
        let reply = job.resolve(|zoom, lat, lon| {
            assert_eq!(zoom, 0);
            assert_eq!(lat, [0., 0.]);
            assert_eq!(lon, [0., 0.]);
            tiles.points(lat, lon, || false).map_err(|_| "OSError")
        });
        assert_eq!(
            reply.get(),
            r#"{"type":"ground_result","id":"a","anchorId":true,"z":[false,32.12,false,false,false,32.12]}"#
        );
    }

    #[test]
    fn nonfinite_missing_and_failed_batches() {
        let msg = r#"{"anchorId":1,"pts":[0,0,0,0]}"#;
        let reply = prepare_json(msg)
            .unwrap()
            .resolve(|_, _, _| Ok(vec![f64::NAN, f64::INFINITY]));
        assert_eq!(
            reply.get(),
            r#"{"type":"ground_result","id":null,"anchorId":1,"z":[false,false]}"#
        );
        let reply = prepare_json(msg).unwrap().resolve(|_, _, _| Ok(vec![]));
        assert!(reply.get().contains("ValueError"));
        let reply = prepare_json(r#"{"anchorId":1,"pts":[0,0,15000,-9000]}"#)
            .unwrap()
            .resolve(|zoom, _, _| {
                if zoom == 8 {
                    Ok(vec![1.])
                } else {
                    Err("OSError")
                }
            });
        assert_eq!(
            reply.get(),
            r#"{"type":"ground_result","id":null,"anchorId":1,"z":[],"error":"OSError"}"#
        );
    }
}
