//! Parse a prepare_anchor frame before allocating an ID or starting any jobs.
//! A map view can skip terrain only if the player already has a world frame.
use crate::Message;
use earth_world::{
    geodesy::{distance, Frame},
    server_flags::lexical::numeric,
};
use serde::{ser::SerializeMap, Serialize, Serializer};
use serde_json::{
    value::{to_raw_value, RawValue},
    Value,
};

const MAX_OFFSET: f64 = 21000.;
const PAUSE_DISTANCE: f64 = 20000.;

#[derive(Clone, Debug)]
pub struct Plan {
    pub request_id: Value,
    pub lat: f64,
    pub lon: f64,
    pub center: (f64, f64),
    /// BeamMP can put the car off the origin of the adopted frame.
    pub place: Option<(f64, f64)>,
    pub view: bool,
    pub declared: bool,
    pub carback: bool,
    /// A normal driving rebase or a resync after a transport change.
    pub rebase: bool,
    pub teleport: bool,
}

// Match float() for numeric fields, including older clients that send text.
pub(super) fn number(value: &Value) -> Option<f64> {
    match value {
        Value::String(s) => numeric(s)?.parse().ok(),
        Value::Bool(v) => Some(u8::from(*v).into()),
        v => v.as_f64(),
    }
}

fn bounded(v: f64) -> f64 {
    v.clamp(-MAX_OFFSET, MAX_OFFSET)
}

fn coordinates(msg: &Message, grid: f64, old: Option<(&Frame, (f64, f64))>) -> Option<Plan> {
    let lat = number(msg.get("lat")?)?;
    let lon = number(msg.get("lon")?)?;
    if !(-90. ..=90.).contains(&lat) || !lon.is_finite() || !grid.is_finite() || grid <= 0. {
        return None;
    }
    let lon = (lon + 180.).rem_euclid(360.) - 180.;
    let place = match msg.get("px") {
        None | Some(Value::Null) => None,
        Some(x) => Some((bounded(number(x)?), bounded(number(msg.get("py")?)?))),
    };
    let snap = |key| match msg.get(key) {
        None | Some(Value::Null) => Some(0.),
        Some(v) => {
            let x = number(v)?;
            // Lua rounds negative halves toward +infinity as well.
            x.is_finite()
                .then(|| bounded((x / grid + 0.5).floor() * grid + 0.))
        }
    };
    let center = (snap("cx")?, snap("cy")?);
    let purpose = msg.get("purpose").and_then(Value::as_str);
    let view = old.is_some() && purpose == Some("view");
    let declared = purpose == Some("teleport");
    let teleport = !view
        && (declared
            || old.is_none_or(|(frame, (x, y))| {
                let (player_lat, player_lon) = frame.coordinates(x, y);
                distance(player_lat, lat, lon - player_lon) > PAUSE_DISTANCE
            }));
    Some(Plan {
        request_id: msg.get("requestId").cloned().unwrap_or(Value::Null),
        lat,
        lon,
        center,
        place,
        view,
        declared,
        carback: old.is_some() && purpose == Some("carback"),
        rebase: old.is_some() && matches!(purpose, Some("rebase" | "resync")),
        teleport,
    })
}

/// Supply the active anchor and current player focus together. A missing
/// or stale anchor uses the first-join path, even for a map request.
pub fn parse(
    msg: &Message,
    grid: f64,
    old: Option<(&Frame, (f64, f64))>,
) -> Result<Plan, Box<RawValue>> {
    coordinates(msg, grid, old).ok_or_else(|| {
        to_raw_value(&Response::Invalid(
            msg.get("requestId").unwrap_or(&Value::Null),
        ))
        .expect("JSON request ID and a static error")
    })
}

impl Plan {
    /// After publishing a view-only anchor, pin it until this reply is
    /// accepted by the transport and the corresponding commit arrives.
    pub fn view_reply(&self, aid: u64) -> Box<RawValue> {
        to_raw_value(&Response::View(self, aid)).expect("finite coordinates and a JSON request ID")
    }
}

enum Response<'a> {
    Invalid(&'a Value),
    View(&'a Plan, u64),
}

// The existing game protocol writes these keys in insertion order.
impl Serialize for Response<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut out = serializer.serialize_map(None)?;
        match self {
            Self::Invalid(req) => {
                out.serialize_entry("type", "anchor_error")?;
                out.serialize_entry("requestId", req)?;
                out.serialize_entry("error", "invalid lat/lon/cx/cy")?;
            }
            Self::View(plan, aid) => {
                out.serialize_entry("type", "anchor_ready")?;
                out.serialize_entry("requestId", &plan.request_id)?;
                out.serialize_entry("anchorId", aid)?;
                out.serialize_entry("lat", &plan.lat)?;
                out.serialize_entry("lon", &plan.lon)?;
                out.serialize_entry("groundZ", &())?;
                out.serialize_entry("floorZ", &())?;
                out.serialize_entry("terrain", &())?;
                out.serialize_entry("provisional", &false)?;
                out.serialize_entry("view", &true)?;
            }
        }
        out.end()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn view_requires_an_active_anchor_and_preserves_wire_order() {
        let msg: Message = serde_json::from_str(
            r#"{"type":"prepare_anchor","requestId":"map","lat":-90,"lon":540,"purpose":"view"}"#,
        )
        .unwrap();
        let first = parse(&msg, 256., None).unwrap();
        assert!(!first.view && first.teleport && !first.declared);
        let frame = Frame::new(45., 10., 0.);
        let view = parse(&msg, 256., Some((&frame, (0., 0.)))).unwrap();
        assert!(view.view && !view.teleport);
        assert_eq!(
            view.view_reply(4).get(),
            r#"{"type":"anchor_ready","requestId":"map","anchorId":4,"lat":-90.0,"lon":-180.0,"groundZ":null,"floorZ":null,"terrain":null,"provisional":false,"view":true}"#
        );
    }

    #[test]
    fn invalid_coordinates_return_the_same_error_before_scheduling() {
        for msg in [
            json!({}),
            json!({"lat":1}),
            json!({"lat":null,"lon":0}),
            json!({"lat":-90.001,"lon":0}),
            json!({"lat":90.001,"lon":0}),
            json!({"lat":"NaN","lon":1}),
            json!({"lat":0,"lon":"inf"}),
            json!({"lat":0,"lon":1,"cx":"-inf"}),
            json!({"lat":0,"lon":1,"cy":[]}),
            json!({"lat":0,"lon":1,"px":0}),
            json!({"lat":0,"lon":1,"px":3,"py":null}),
            json!({"lat":"1__0","lon":1}),
        ] {
            let mut m = msg.as_object().unwrap().clone();
            m.insert("requestId".into(), json!(15));
            assert_eq!(
                parse(&m, 128., None).unwrap_err().get(),
                r#"{"type":"anchor_error","requestId":15,"error":"invalid lat/lon/cx/cy"}"#
            );
        }
    }

    #[test]
    fn multiplayer_offsets_are_clamped_but_unsnapped() {
        let msg =
            json!({"lat":" +４_５.5 ", "lon":-541.25, "cx":-64,"cy":64,"px":1.25,"py":-99999});
        let a = parse(msg.as_object().unwrap(), 128., None).unwrap();
        assert_eq!((a.lat, a.lon), (45.5, 178.75));
        assert_eq!(a.center, (0., 128.));
        assert_eq!(a.place, Some((1.25, -21000.)));
        let msg = json!({"lat":90,"lon":180,"cx":-1e8,"cy":1e8,"px":null,"py":"ignored"});
        let a = parse(msg.as_object().unwrap(), 256., None).unwrap();
        assert_eq!(a.center, (-21000., 21000.));
        assert_eq!(a.place, None);
        let msg = json!({"lat":false,"lon":true,"cx":null,"cy":-384});
        let a = parse(msg.as_object().unwrap(), 256., None).unwrap();
        assert_eq!((a.lat, a.lon), (0., 1.));
        assert_eq!(a.center, (0., -256.));
    }

    #[test]
    fn rebase_uses_current_player_focus_and_resync_can_be_a_first_join() {
        let frame = Frame::new(0., 0., 0.);
        for purpose in ["rebase", "resync"] {
            let msg = json!({"lat":0.,"lon":0.25,"purpose":purpose});
            let msg = msg.as_object().unwrap();
            let plan = parse(msg, 256., Some((&frame, (16500., 0.)))).unwrap();
            assert!(plan.rebase && !plan.teleport);
            let distant = parse(msg, 256., Some((&frame, (0., 0.)))).unwrap();
            assert!(distant.rebase && distant.teleport);
            let first = parse(msg, 256., None).unwrap();
            assert!(!first.rebase && first.teleport);
        }
    }

    #[test]
    fn teleport_uses_player_position_and_short_path_across_the_seam() {
        let frame = Frame::new(0., 179.99, 0.);
        let plan = |lon, x, purpose| {
            let msg = json!({"lat":0,"lon":lon,"purpose":purpose});
            parse(msg.as_object().unwrap(), 128., Some((&frame, (x, 0.)))).unwrap()
        };
        assert!(!plan(-179.99, 0., "drive").teleport);
        assert!(plan(-179.99, -19000., "drive").teleport);
        assert!(!plan(-179.831, 0., "drive").teleport);
        let far = plan(-179.83, 0., "drive");
        assert!(far.teleport && !far.declared);
        let explicit = plan(179.99, 0., "teleport");
        assert!(explicit.teleport && explicit.declared);
    }
}
