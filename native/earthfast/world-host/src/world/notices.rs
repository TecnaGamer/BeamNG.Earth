//! Advisory messages in the same order as the existing connection handler.
//! A mismatched client still receives its world, including in multiplayer.
use super::{Client, Message, Reply};
use crate::streams::version as wire_version;
use serde::{ser::SerializeMap, Serialize, Serializer};
use serde_json::Value;

fn numeric(v: &Value) -> Option<f64> {
    match v {
        Value::Bool(b) => Some(u8::from(*b) as f64),
        _ => v.as_f64(),
    }
}

fn display(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => "None".into(),
        Some(Value::Bool(true)) => "True".into(),
        Some(Value::Bool(false)) => "False".into(),
        Some(Value::String(s)) => s.clone(),
        Some(other) => other.to_string(),
    }
}

pub(super) fn compatibility(msg: &Message, format: u32) -> Option<String> {
    if msg.get("protocol").and_then(numeric) != Some(4.) {
        return Some(format!(
            "protocol mismatch: mod {}, server 4",
            display(msg.get("protocol"))
        ));
    }
    let v = msg.get("format")?;
    if numeric(v).is_some_and(|n| n >= f64::from(format)) {
        return None;
    }
    Some(format!(
        "format mismatch: mod {}, server {format}",
        display(Some(v))
    ))
}

pub(super) fn version(msg: &Message, mine: &str, guarded: bool) -> Option<String> {
    msg.get("modVersion")?.as_str()?;
    msg.get("vegFlat")?;
    let theirs = msg
        .get("release")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if !mine.is_empty() && !theirs.is_empty() && mine != theirs {
        return Some(format!("The BeamNG.Earth mod in your game is {theirs}, your app is {mine}. On a BeamMP server its owner should run the same version as the players (the server's mod replaces yours): mismatched versions load the world slower."));
    }
    if ["geoTiles", "roadGeo"]
        .iter()
        .any(|&k| msg.get(k).and_then(numeric) != Some(f64::from(wire_version(k))))
    {
        return Some("The BeamNG.Earth mod in your game is much older than your app (1.7.1 or older), so the world loads the slow way. On a BeamMP server: ask its owner to update the server's BeamNG.Earth mod.".into());
    }
    (!guarded).then(|| "The BeamNG.Earth mod in your game is older than your app: the world loads, but its underwater tunnels may flood. On a BeamMP server: ask its owner to update the server's BeamNG.Earth mod.".into())
}

struct Status<'a>(&'a Client);
impl Serialize for Status<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let c = self.0;
        let mut m = serializer.serialize_map(None)?;
        m.serialize_entry("type", "status")?;
        match (c.last_status.is_empty(), c.network_note.is_empty()) {
            (true, _) => m.serialize_entry("text", &c.network_note)?,
            (_, true) => m.serialize_entry("text", &c.last_status)?,
            _ => m.serialize_entry(
                "text",
                &format_args!("{} | {}", c.last_status, c.network_note),
            )?,
        }
        m.serialize_entry("backlog", &c.backlog)?;
        if let Some(radius) = c.radius {
            m.serialize_entry("radius", &(radius.round_ties_even() as i64))?;
        }
        m.end()
    }
}
impl Client {
    pub fn status(&mut self, text: String, reply: Reply<'_>) -> serde_json::Result<()> {
        self.last_status = text;
        reply.encode(&Status(self))
    }
}
