//! Read and freeze settings once per server generation. The host may use
//! the same immutable data for asset choices and the restart-page view.
use crate::{command::Plan, publication, restart::Ground, server_env, settings_file};
use serde_json::{Map, Value};
use std::{fmt::Write, io, path::Path};

pub const MAX_UNITS: usize = 30_000;

pub struct Snapshot {
    values: Map<String, Value>,
    text: String,
    ground: Ground,
    fits: bool,
}

fn read(user: &Path) -> io::Result<Map<String, Value>> {
    if !user.as_os_str().is_empty() {
        let dir = user.join("settings");
        for name in ["beamngEarth.json", "beamngearth.json"] {
            match settings_file::read(&dir.join(name)) {
                Ok(bytes) => return Ok(serde_json::from_slice(&bytes).unwrap_or_default()),
                Err(error)
                    if matches!(
                        error.kind(),
                        io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
                    ) =>
                {
                    continue
                }
                Err(error) if error.kind() == io::ErrorKind::FileTooLarge => return Err(error),
                Err(_) => break,
            }
        }
    }
    Ok(Map::new())
}

pub(crate) fn inherited(raw: &std::ffi::OsStr) -> Map<String, Value> {
    raw.to_str()
        .filter(|text| text.encode_utf16().take(MAX_UNITS + 1).count() <= MAX_UNITS)
        .and_then(|text| serde_json::from_str(text).ok())
        .unwrap_or_default()
}

/// A present supervisor snapshot always wins, even if invalid. A direct
/// start reads the profile once without the supervisor's wire-size limit.
pub(crate) fn server_settings(
    user: &Path,
    snapshot: Option<&std::ffi::OsStr>,
) -> Map<String, Value> {
    match snapshot {
        Some(raw) => inherited(raw),
        None => read(user).unwrap_or_default(),
    }
}

pub(crate) fn boolean(value: Option<&Value>) -> Option<bool> {
    match value? {
        Value::Bool(v) => Some(*v),
        Value::String(s) if s == "true" => Some(true),
        Value::String(s) if s == "false" => Some(false),
        Value::Number(n) if n.as_f64() == Some(1.) => Some(true),
        Value::Number(n) if n.as_f64() == Some(0.) => Some(false),
        _ => None,
    }
}

fn ground(data: &Map<String, Value>) -> Ground {
    let grid = data
        .get("groundGrid")
        .filter(|v| !v.is_null())
        .map(|v| v.as_str() == Some("2"));
    let light = matches!(
        data.get("quality").and_then(Value::as_str),
        Some("low" | "medium")
    );
    let photos = data.get("groundSource").and_then(Value::as_str) == Some("photos");
    let version = data
        .get("version")
        .and_then(Value::as_f64)
        .filter(|v| v.is_finite())
        .unwrap_or(1.);
    Ground::saved(grid, light, photos, version, 4.)
}

// Match cpupin.snapshot_text's compact, sorted, ASCII JSON. Escaping UTF-16
// code units keeps the size decision identical for non-BMP characters.
fn string(out: &mut String, text: &str) -> Option<()> {
    if text.len() > MAX_UNITS.saturating_sub(out.len()) {
        return None;
    }
    let encoded = serde_json::to_string(text).ok()?;
    for c in encoded.chars() {
        if c.is_ascii() && c != '\u{7f}' {
            out.push(c);
        } else {
            for u in c.encode_utf16(&mut [0; 2]) {
                write!(out, "\\u{u:04x}").ok()?;
            }
        }
        if out.len() > MAX_UNITS {
            return None;
        }
    }
    Some(())
}

fn object(out: &mut String, values: &Map<String, Value>) -> Option<()> {
    out.push('{');
    for (i, (key, v)) in values.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        string(out, key)?;
        out.push(':');
        value(out, v)?;
    }
    out.push('}');
    (out.len() <= MAX_UNITS).then_some(())
}

pub(crate) fn float(out: &mut String, n: f64) -> Option<()> {
    let raw = format!("{n:?}");
    if let Some((base, exp)) = raw.split_once('e') {
        write!(out, "{base}e{:+03}", exp.parse::<i32>().ok()?).ok()?;
    } else {
        out.push_str(&raw);
    }
    Some(())
}

fn value(out: &mut String, v: &Value) -> Option<()> {
    match v {
        Value::Object(map) => return object(out, map),
        Value::String(text) => return string(out, text),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                value(out, item)?;
            }
            out.push(']');
        }
        Value::Number(n) if n.is_f64() => {
            float(out, n.as_f64()?)?;
        }
        other => write!(out, "{other}").ok()?,
    }
    (out.len() <= MAX_UNITS).then_some(())
}

impl Snapshot {
    pub fn read(user: &Path) -> Self {
        let pair = publication::read_snapshot(
            || read(user).map(Some),
            |data| {
                let mut text = String::new();
                Ok(object(&mut text, data).map(|_| text))
            },
        )
        .ok()
        .flatten();
        let fits = pair.is_some();
        let (values, text) = pair.unwrap_or_else(|| (Map::new(), "{}".into()));
        Self {
            ground: ground(&values),
            values,
            text,
            fits,
        }
    }

    /// Missing and malformed settings resolve to the normal defaults.
    /// Oversized snapshots must discard both the parsed view and the text.
    pub fn fits(&self) -> bool {
        self.fits
    }
    pub fn values(&self) -> &Map<String, Value> {
        &self.values
    }
    pub fn text(&self) -> &str {
        &self.text
    }
    pub fn ground(&self) -> &Ground {
        &self.ground
    }

    pub fn settings(&self) -> server_env::Settings<'_> {
        server_env::Settings {
            generation: Some(self),
            ..Default::default()
        }
    }
}

impl Plan {
    /// Read from the final server profile, including forwarded --user-dir.
    pub fn snapshot(&self) -> Snapshot {
        Snapshot::read(&self.profile)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        command::{Installation, Program},
        entry::Options,
        service::Generation,
    };
    use std::{ffi::OsStr, fs};

    #[test]
    fn low_quality_only_fills_an_unset_grid() {
        for (raw, grid, source) in [
            (r#"{"quality":"low"}"#, "2", "generated"),
            (
                r#"{"quality":"medium","groundGrid":null}"#,
                "2",
                "generated",
            ),
            (r#"{"quality":"low","groundGrid":2}"#, "1", "generated"),
            (
                r#"{"groundGrid":"2","groundSource":"photos","version":"5"}"#,
                "2",
                "generated",
            ),
            (
                r#"{"groundSource":"photos","version":3.9}"#,
                "1",
                "generated",
            ),
            (r#"{"groundSource":"photos","version":4}"#, "1", "photos"),
        ] {
            let actual = ground(&serde_json::from_str(raw).unwrap());
            assert_eq!((actual.grid, actual.source), (grid, source));
        }
    }

    #[test]
    fn numeric_tokens_are_rounded_like_the_server() {
        let raw = br#"{"n":[0.20565945765959914,{"inner":0.9392490108909861}],"zero":-0}"#;
        let values: Value = serde_json::from_slice(raw).unwrap();
        assert_eq!(values["n"][0].as_f64(), Some(0.20565945765959914));
        assert_eq!(values["n"][1]["inner"].as_f64(), Some(0.9392490108909861));
        assert_eq!(values["zero"].as_f64(), Some(0.));
        let deep = format!("{{\"a\":{}0{}}}", "[".repeat(150), "]".repeat(150));
        assert!(serde_json::from_str::<Value>(&deep).is_err());
    }

    #[test]
    fn compact_order_and_ascii_escapes() {
        let values =
            serde_json::from_str(r#"{"z":[false,1e-7,2.5,{"y":"雪","x":"🚗"}],"a":"\u007f"}"#)
                .unwrap();
        let mut text = String::new();
        object(&mut text, &values).unwrap();
        assert_eq!(
            text,
            r#"{"a":"\u007f","z":[false,1e-07,2.5,{"x":"\ud83d\ude97","y":"\u96ea"}]}"#
        );
        let mut values = Map::new();
        for count in [MAX_UNITS - 8, MAX_UNITS - 7] {
            values.insert("x".into(), Value::String("a".repeat(count)));
            let mut encoded = String::new();
            assert_eq!(
                object(&mut encoded, &values).is_some(),
                count == MAX_UNITS - 8
            );
        }
    }

    #[test]
    fn one_profile_read_drives_child_even_if_settings_change() {
        let dir = std::env::temp_dir().join(format!("earth-gen-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let settings = dir.join("forwarded/settings");
        fs::create_dir_all(&settings).unwrap();
        let path = settings.join("beamngearth.json");
        fs::write(
            &path,
            r#"{"groundGrid":"2","version":4,"groundSource":"photos"}"#,
        )
        .unwrap();
        let exe = dir.join("fixture");
        let host = Installation {
            program: Program::Server(&exe),
            root: &dir,
            cwd: &dir,
            user_dir: Path::new("supervisor"),
        };
        let options = Options {
            no_game: true,
            extra: vec!["--user-dir=forwarded".into()],
            ..Default::default()
        };
        let plan = host
            .prepare(
                Generation {
                    options: &options,
                    forwarded: options.forwarded(),
                    first: true,
                },
                false,
                |_| Ok(None),
            )
            .unwrap();
        let snapshot = plan.snapshot();
        assert!(snapshot.fits());
        assert_eq!(snapshot.values()["version"], 4);
        fs::write(&path, "{}").unwrap();
        let cmd = plan
            .into_command(
                [],
                server_env::Inputs {
                    settings: snapshot.settings(),
                    ..Default::default()
                },
                |_| panic!(),
                |_| Ok(()),
            )
            .unwrap();
        let value = |key: &str| cmd.get_envs().find(|(k, _)| *k == key).and_then(|(_, v)| v);
        assert_eq!(value("BNGE_GROUND_SQUARE"), Some(OsStr::new("2")));
        assert_eq!(value("BNE_GEN_GROUND"), Some(OsStr::new("off")));
        assert_eq!(
            value("BNGEARTH_SETTINGS_SNAPSHOT"),
            Some(OsStr::new(snapshot.text()))
        );
        assert_eq!(Snapshot::read(&dir.join("forwarded")).text(), "{}");
        fs::write(
            &path,
            serde_json::json!({"quality":"low","junk":"雪".repeat(5_000)}).to_string(),
        )
        .unwrap();
        let large = Snapshot::read(&dir.join("forwarded"));
        assert!(!large.fits());
        assert!(large.values().is_empty());
        assert_eq!(large.text(), "{}");
        assert_eq!(large.ground().grid, "1");
        fs::remove_dir_all(dir).unwrap();
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn unreadable_primary_never_probes_a_second_save() {
        let user = std::env::temp_dir().join(format!("earth-gen-case-{}", std::process::id()));
        fs::create_dir(&user).unwrap();
        let dir = user.join("settings");
        fs::create_dir(&dir).unwrap();
        fs::write(dir.join("beamngearth.json"), r#"{"quality":"low"}"#).unwrap();
        fs::write(dir.join("beamngEarth.json"), "{").unwrap();
        assert_eq!(Snapshot::read(&user).text(), "{}");
        fs::remove_dir_all(user).unwrap();
    }
}
