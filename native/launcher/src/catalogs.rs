//! Read the launcher subset of the game's translation catalogs. Keep the
//! source English disclosures even when a translation was selected.
use crate::{localization as locale, settings_file};
use serde::de::{Deserializer, MapAccess, Visitor};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fmt,
    path::{Path, PathBuf},
};

type Messages = BTreeMap<String, String>;
type Tags = Vec<(String, Vec<String>)>;

fn matches_game_id(wanted: &str, folder: &str) -> bool {
    if folder.is_ascii() {
        folder.eq_ignore_ascii_case(wanted)
    } else {
        folder.to_lowercase() == wanted
    }
}

/// Aliases are resolved in manifest order. An object parsed through a
/// sorted map would silently change the first registered alias.
struct Manifest<'a> {
    game_id: Option<&'a str>,
}
impl<'de> Visitor<'de> for Manifest<'_> {
    type Value = (Tags, Option<String>);
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a catalog manifest")
    }
    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
        let mut tags: Tags = Vec::new();
        let mut claims = Vec::new();
        let mut positions = BTreeMap::new();
        while let Some((name, meta)) = map.next_entry::<String, Value>()? {
            if !locale::file_tag(&name) {
                continue;
            }
            let aliases = meta
                .get("aliases")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect();
            let matches = self.game_id.is_some_and(|id| {
                meta.get("gameLocales")
                    .and_then(Value::as_array)
                    .is_some_and(|ids| {
                        ids.iter()
                            .filter_map(Value::as_str)
                            .any(|s| matches_game_id(id, s))
                    })
            });
            let index = *positions.entry(name.clone()).or_insert(tags.len());
            if index == tags.len() {
                claims.push(matches);
                tags.push((name, aliases))
            } else {
                claims[index] = matches;
                tags[index].1 = aliases
            }
        }
        // A duplicate key replaces the value without moving its position.
        let chosen = claims.iter().position(|&v| v).map(|i| tags[i].0.clone());
        Ok((tags, chosen))
    }
}

// Canonicalize existing files before reading. Missing files can still select
// their registered language and use the English fallback for all messages.
fn inside(root: &Path, name: &str) -> Option<PathBuf> {
    let file = root.join(name);
    match file.canonicalize() {
        Ok(real) => (real.parent() == Some(root)).then_some(real),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound && !file.is_symlink() => Some(file),
        _ => None,
    }
}

#[derive(Clone, Copy)]
enum Source<'a> {
    Directory(&'a Path),
    #[cfg(feature = "cached-world")]
    Manual,
}

impl Source<'_> {
    fn json(self, name: &str) -> Option<std::borrow::Cow<'static, [u8]>> {
        match self {
            Self::Directory(root) => settings_file::read(&inside(root, name)?)
                .ok()
                .map(Into::into),
            #[cfg(feature = "cached-world")]
            Self::Manual => {
                let text: &'static str = include!(concat!(env!("OUT_DIR"), "/manual-catalogs.rs"));
                Some(text.as_bytes().into())
            }
        }
    }

    fn available(self, tag: &str) -> bool {
        match self {
            Self::Directory(root) => inside(root, &format!("{tag}.json")).is_some(),
            #[cfg(feature = "cached-world")]
            Self::Manual => true,
        }
    }
}

fn tags(source: Source<'_>, game_id: Option<&str>) -> Option<(Tags, Option<String>)> {
    let raw = source.json("catalogs.json")?;
    let mut de = serde_json::Deserializer::from_slice(&raw);
    let (mut tags, chosen) = de.deserialize_map(Manifest { game_id }).ok()?;
    de.end().ok()?;
    tags.retain(|(tag, _)| source.available(tag));
    Some((tags, chosen))
}

/// Only retain keys owned by the launcher. In particular, do not build
/// an index for all the game's interface strings when a language loads.
struct LauncherText;
impl<'de> Visitor<'de> for LauncherText {
    type Value = Messages;

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a translation catalog")
    }

    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Messages, M::Error> {
        let mut out = Messages::new();
        while let Some((key, raw)) = map.next_entry::<String, &serde_json::value::RawValue>()? {
            if !locale::launcher_key(&key) {
                continue;
            }
            if let Ok(text) = serde_json::from_str::<String>(raw.get()) {
                out.insert(key, text);
            } else {
                // A later damaged duplicate must invalidate the earlier value.
                out.remove(&key);
            }
        }
        Ok(out)
    }
}

fn messages(source: Source<'_>, tag: &str) -> Option<Messages> {
    if !locale::file_tag(tag) {
        return None;
    }
    let raw = source.json(&format!("{tag}.json"))?;
    let mut de = serde_json::Deserializer::from_slice(&raw);
    let out = de.deserialize_map(LauncherText).ok()?;
    de.end().ok()?;
    Some(out)
}

#[cfg(feature = "cached-world")]
mod game;

pub struct Catalog {
    pub language: String,
    english: Messages,
    translations: Messages,
}
impl Catalog {
    pub fn read(root: &Path, language: &str) -> Self {
        let Ok(root) = root.canonicalize() else {
            return Self {
                language: "en".into(),
                english: Messages::new(),
                translations: Messages::new(),
            };
        };
        Self::load(Source::Directory(&root), language, None)
    }

    fn load(source: Source<'_>, language: &str, game_id: Option<&str>) -> Self {
        let (files, chosen) = tags(source, game_id).unwrap_or_default();
        let chain = locale::chain(chosen.as_deref().unwrap_or(language), &files);
        let mut english = messages(source, "en").unwrap_or_default();
        let mut translations = Messages::new();
        // A damaged English source cannot authorize translated text.
        english.retain(|key, text| locale::parameters(key, text).is_some());
        for tag in &chain {
            if tag == "en" {
                break;
            }
            for (key, text) in messages(source, tag).unwrap_or_default() {
                if translations.contains_key(&key) {
                    continue;
                }
                let Some(base) = english.get(&key) else {
                    continue;
                };
                if locale::parameters(&key, base) == locale::parameters(&key, &text) {
                    translations.insert(key, text);
                }
            }
        }
        Self {
            language: chain[0].clone(),
            english,
            translations,
        }
    }

    pub fn template(&self, key: &str) -> Option<&str> {
        self.translations
            .get(key)
            .or_else(|| self.english.get(key))
            .map(String::as_str)
    }

    pub fn english_disclosure(&self, key: &str, expected: &str) -> Option<&str> {
        self.english
            .get(key)
            .filter(|text| locale::disclosure(text, key, expected))
            .map(String::as_str)
    }

    pub fn render(&self, key: &str, values: &[(&str, &str)]) -> String {
        let Some(text) = self.template(key) else {
            return "—".into();
        };
        let Ok(out) = locale::render::<std::convert::Infallible>(text, |name| {
            Ok(values
                .iter()
                .find(|(k, _)| *k == name)
                .map(|(_, v)| v.to_string()))
        });
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    #[test]
    fn skip_ui_and_invalidate_damaged_duplicates() {
        let data = r#"{"ui.maps":{"labels":["a","b"]},"launcher.keep":"kept","launcher.bad":"old","launcher.bad":42}"#;
        let mut de = serde_json::Deserializer::from_str(data);
        assert_eq!(
            de.deserialize_map(LauncherText).unwrap(),
            Messages::from([("launcher.keep".into(), "kept".into())])
        );
    }

    #[test]
    fn alias_order_duplicates_and_template_validation() {
        let root = std::env::temp_dir().join(format!(
            "bne-catalogs-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        fs::write(root.join("catalogs.json"),r#"{"../evil":{"aliases":["xx"]},"zz-ZZ":{},"aa-AA":{"aliases":["xx"]},"zz-ZZ":{"aliases":["xx"]}}"#).unwrap();
        fs::write(root.join("en.json"),r#"{"launcher.g":"Hello {name}","launcher.note":"English","launcher.invalid":"\u001b","ui.skip":"UI"}"#).unwrap();
        fs::write(root.join("zz-ZZ.json"),r#"{"launcher.g":"Wrong {other}","launcher.note":"Local","launcher.invalid":"Question?"}"#).unwrap();
        let c = Catalog::read(&root, "xx.UTF-8");
        assert_eq!(c.language, "zz-ZZ");
        assert_eq!(
            c.render("launcher.g", &[("name", "{new}\0")]),
            "Hello {new}?"
        );
        assert_eq!(c.template("launcher.note"), Some("Local"));
        assert_eq!(
            c.english_disclosure("launcher.note", "English"),
            Some("English")
        );
        assert_eq!(c.english_disclosure("launcher.note", "Local"), None);
        assert_eq!(c.template("ui.skip"), None);
        assert_eq!(c.template("launcher.invalid"), None);
        fs::write(root.join("catalogs.json"), "{} trailing").unwrap();
        assert_eq!(Catalog::read(&root, "xx").language, "en");
        fs::remove_dir_all(&root).unwrap();
    }
}
