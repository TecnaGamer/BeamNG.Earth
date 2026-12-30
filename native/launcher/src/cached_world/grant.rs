//! The explicit player option is the only writer in a native offline session.
//! Keep approvals.json compatible with the launcher and the running server.
use earth_launcher::{
    app_paths::permission::{allow_addon, Grant},
    approvals::{self, FileError},
};
use earth_world::server_flags::lexical::quoted;
use serde::{
    de::{MapAccess, Visitor},
    Deserialize, Deserializer, Serialize, Serializer,
};
use std::{
    collections::HashMap,
    ffi::OsStr,
    fmt::{self, Write},
    io,
    path::Path,
};

// JSON object order matters here, including the position of a replaced
// grant. serde_json::Value's usual sorted map would rewrite unrelated keys.
#[derive(Default)]
struct Fields(Vec<(String, Item)>);

#[derive(Deserialize, Serialize)]
#[serde(untagged)]
enum Item {
    Object(Fields),
    Array(Vec<Item>),
    Scalar(serde_json::Value),
}

impl<'de> Deserialize<'de> for Fields {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Object;
        impl<'de> Visitor<'de> for Object {
            type Value = Fields;

            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an object")
            }

            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Fields, M::Error> {
                let mut entries = Vec::<(String, Item)>::new();
                let mut index = HashMap::<String, usize>::new();
                while let Some((key, value)) = map.next_entry::<String, Item>()? {
                    if let Some(&i) = index.get(&key) {
                        entries[i].1 = value;
                    } else {
                        index.insert(key.clone(), entries.len());
                        entries.push((key, value));
                    }
                }
                Ok(Fields(entries))
            }
        }
        d.deserialize_map(Object)
    }
}

impl Serialize for Fields {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_map(self.0.iter().map(|(k, v)| (k, v)))
    }
}

impl Fields {
    fn take(&mut self, name: &str) -> Self {
        match self.0.iter_mut().find(|(k, _)| k == name) {
            Some((_, Item::Object(o))) => std::mem::take(o),
            _ => Self::default(),
        }
    }

    fn insert(&mut self, key: &str, value: Item) {
        if let Some((_, old)) = self.0.iter_mut().find(|(k, _)| k == key) {
            *old = value;
        } else {
            self.0.push((key.into(), value));
        }
    }
}

fn document(text: &str, run: &str, key: &str, date: String) -> io::Result<String> {
    let mut old = match serde_json::from_str::<Fields>(text) {
        Ok(fields) => fields,
        // A corrupt document grants nothing, as in the desktop store.
        Err(err) if err.is_syntax() || err.is_eof() => Fields::default(),
        Err(_) if !text.trim_start().starts_with('{') => Fields::default(),
        Err(err) => return Err(io::Error::new(io::ErrorKind::InvalidData, err)),
    };
    let mut allowed = old.take("allowed");
    allowed.insert(key, Item::Scalar(date.into()));
    let mut refused = old.take("refused");
    let same_run = refused
        .0
        .iter()
        .any(|(k, v)| k == "run" && matches!(v, Item::Scalar(s) if s == run));
    let mut items = refused.take("items");
    items
        .0
        .retain(|(k, v)| same_run && k != key && matches!(v, Item::Array(_)));
    let result = Fields(vec![
        ("allowed".into(), Item::Object(allowed)),
        (
            "refused".into(),
            Item::Object(Fields(vec![
                ("run".into(), Item::Scalar(run.into())),
                ("items".into(), Item::Object(items)),
            ])),
        ),
    ]);
    // Match indent=2 and ensure_ascii, including DEL and surrogate pairs.
    let json = serde_json::to_string_pretty(&result)?;
    if json.bytes().all(|c| c < 127) {
        return Ok(json);
    }
    let mut ascii = String::with_capacity(json.len());
    for u in json.encode_utf16() {
        if u < 127 {
            ascii.push(u as u8 as char);
        } else {
            write!(ascii, "\\u{u:04x}").unwrap();
        }
    }
    Ok(ascii)
}

fn describe(err: FileError) -> String {
    let Some(n) = err.cause.raw_os_error() else {
        return err.cause.to_string();
    };
    let message = err.cause.to_string();
    let reason = message
        .strip_suffix(&format!(" (os error {n})"))
        .unwrap_or(&message);
    let label = if cfg!(windows) { "WinError" } else { "Errno" };
    let mut line = format!("[{label} {n}] {reason}: {}", quoted(err.path.as_os_str()));
    if let Some(dest) = err.destination {
        line.push_str(" -> ");
        line.push_str(&quoted(dest.as_os_str()));
    }
    line
}

pub(super) fn apply(
    option: Option<&OsStr>,
    app: &Path,
    pid: u32,
    today: impl FnOnce() -> io::Result<String>,
) -> Option<String> {
    let raw = option.filter(|s| !s.is_empty())?;
    let name = raw
        .to_str()
        .unwrap_or_default()
        .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
    let grant = allow_addon(name, |key| {
        let path = app.join("approvals.json");
        // Never replace another process's data after a lock timeout.
        let _lock = approvals::lock(&path).ok_or("could not lock approvals.json")?;
        // A read error on a valid store must not erase other approvals.
        let old = match std::fs::read_to_string(&path) {
            Ok(text) => text,
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::NotFound
                        | io::ErrorKind::InvalidData
                        | io::ErrorKind::IsADirectory
                ) =>
            {
                String::new()
            }
            Err(e) => return Err(describe(FileError::at(&path, e))),
        };
        let date = today().map_err(|e| e.to_string())?;
        let json = document(&old, &pid.to_string(), key, date).map_err(|e| e.to_string())?;
        approvals::publish(&path, pid, &json).map_err(describe)
    });
    Some(match grant {
        Grant::Invalid => format!(
            "    --allow-addon: {} is not a GitHub repository (OWNER/NAME)",
            quoted(raw)
        ),
        Grant::Failed(e) => format!("    --allow-addon: could not be saved ({e})"),
        Grant::Saved => format!(
            "    Add-on program from github.com/{name}: allowed to run (kept for the next starts)"
        ),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_launcher::entry::{parse, Request};

    #[test]
    fn option_belongs_to_the_supervisor_only() {
        let parse_args = |args: &[&str]| parse(args.iter().map(Into::into));
        let Request::Session(opts) = parse_args(&[
            "--allow-addon=First/Name",
            "--allow-addon",
            " Other/Name ",
            "--",
            "--offline",
        ])
        .unwrap() else {
            panic!()
        };
        assert_eq!(
            opts.allow_addon.as_deref(),
            Some(OsStr::new(" Other/Name "))
        );
        assert_eq!(opts.forwarded(), ["--offline"]);
        let Request::Session(opts) = parse_args(&["--", "--allow-addon", "First/Name"]).unwrap()
        else {
            panic!()
        };
        assert_eq!(opts.allow_addon, None);
        assert!(matches!(
            parse_args(&["--server", "--allow-addon", "First/Name"]),
            Ok(Request::Server(_))
        ));
        assert!(parse_args(&["--allow-addon"]).is_err());
        assert!(matches!(
            parse_args(&["--allow-addon=A/B", "--help"]),
            Ok(Request::Help)
        ));
    }

    #[test]
    fn invalid_requests_never_reach_the_clock() {
        let check = |name: &str| {
            apply(Some(OsStr::new(name)), Path::new(""), 119, || {
                panic!("unexpected grant")
            })
        };
        assert_eq!(check(""), None);
        for name in [
            "-x/y",
            "https://github.com/x/y",
            "x/../y",
            "Δ/foo",
            "a/b/c",
            " ",
        ] {
            assert!(check(name).unwrap().contains("is not a GitHub repository"));
        }
    }

    #[test]
    fn update_preserves_position_and_removes_only_the_current_refusal() {
        let old = r#"{"allowed":{"z":"🗺","addon:a/b":"old","a":"last"},"refused":{"run":"7","items":{"other":["no"],"addon:a/b":["timeout"],"bad":true}}}"#;
        let result = document(old, "7", "addon:a/b", "2026-12-30".into()).unwrap();
        assert_eq!(
            result,
            r#"{
  "allowed": {
    "z": "\ud83d\uddfa",
    "addon:a/b": "2026-12-30",
    "a": "last"
  },
  "refused": {
    "run": "7",
    "items": {
      "other": [
        "no"
      ]
    }
  }
}"#
        );
        let next = document(&result, "8", "addon:b/a", "2026-12-31".into()).unwrap();
        assert!(!next.contains("other"));
        assert!(next.contains("addon:a/b"));
    }
}
