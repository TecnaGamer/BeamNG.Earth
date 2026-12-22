//! Select the installed DDS set from the same frozen environment as the server.
//! No source, cache or preferences file is read while choosing enabled entries.
use serde::Deserialize;
use serde_json::Value;
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    io,
};

#[derive(Debug, Deserialize)]
pub struct Entry {
    pub source: String,
    pub format: String,
    pub role: String,
    #[serde(default)]
    pub derive: String,
}

#[derive(Deserialize)]
struct Candidate {
    #[serde(default)]
    requires_any: Vec<String>,
    #[serde(flatten)]
    entry: Entry,
}

#[derive(Deserialize)]
struct Manifest {
    textures: BTreeMap<String, Candidate>,
}

fn enabled(env: &HashMap<String, String>, flag: &str) -> bool {
    env.get(flag).is_some_and(|v| {
        let v = v.trim();
        v == "1" || v.eq_ignore_ascii_case("true") || v.eq_ignore_ascii_case("on")
    })
}

fn cliffs(env: &HashMap<String, String>) -> bool {
    if !enabled(env, "BNE_CLIFFS") {
        return false;
    }
    // A malformed publication selects defaults, even if the older snapshot
    // would have disabled the maps. Missing and unknown choices default on.
    let parse = |s: &String| serde_json::from_str::<Value>(s).unwrap_or_default();
    let settings = if let Some(text) = env.get("BNGEARTH_CLIFF_CHOICES") {
        parse(text)
    } else if let Some(text) = env.get("BNGEARTH_START_SETTINGS") {
        parse(text).get("values").cloned().unwrap_or_default()
    } else {
        return true;
    };
    ["naturalCliffs", "cliffRoadCuts"].iter().any(|key| {
        let v = &settings[*key];
        v.as_bool() != Some(false) && v.as_str() != Some("false") && v.as_f64() != Some(0.)
    })
}

// Validate the same paths on Linux and Windows. A drive prefix, an alternate
// data stream or a device alias can otherwise escape an ordinary file join.
fn relative(path: &str) -> bool {
    path.split('/').all(|part| {
        if part.is_empty()
            || part.ends_with(['.', ' '])
            || part.contains(['\\', ':', '<', '>', '"', '|', '?', '*'])
            || part.chars().any(char::is_control)
        {
            return false;
        }
        let stem = part
            .split('.')
            .next()
            .unwrap()
            .trim_end()
            .to_ascii_uppercase();
        !matches!(
            stem.as_str(),
            "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
        ) && !stem
            .strip_prefix("COM")
            .or_else(|| stem.strip_prefix("LPT"))
            .is_some_and(|n| {
                matches!(
                    n,
                    "0" | "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
                )
            })
    })
}

pub fn select(data: &[u8], env: &HashMap<String, String>) -> io::Result<BTreeMap<String, Entry>> {
    let manifest: Manifest =
        serde_json::from_slice(data).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let mut result = BTreeMap::new();
    let mut outputs = HashSet::new();
    let mut cliff_choice = None;
    for (path, item) in manifest.textures {
        if !item.requires_any.is_empty() && !item.requires_any.iter().any(|flag| enabled(env, flag))
        {
            continue;
        }
        if path.contains("/cliff/") && !*cliff_choice.get_or_insert_with(|| cliffs(env)) {
            continue;
        }
        if !relative(&path)
            || !relative(&item.entry.source)
            || !path
                .rsplit_once('.')
                .is_some_and(|(_, ext)| ext.eq_ignore_ascii_case("dds"))
            || !outputs.insert(path.to_lowercase())
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("invalid or conflicting texture path for {path}"),
            ));
        }
        result.insert(path, item.entry);
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    const INPUT: &[u8] = br#"{"textures":{
        "base.dds":{"source":"base.webp","format":"BC4","role":"data"},
        "art/cliff/stone.dds":{"source":"stone.webp","format":"BC5","role":"normal","derive":"normal_fft:1"},
        "shared.dds":{"source":"shared.png","format":"BC7","role":"color","requires_any":["A","B"]}
    }}"#;

    #[test]
    fn requires_any_and_frozen_cliff_choice_are_independent() {
        let mut env = HashMap::from([("A".into(), "yes".into())]);
        let defaults = select(INPUT, &env).unwrap();
        assert_eq!(defaults.len(), 1);
        assert_eq!(defaults["base.dds"].derive, "");
        env.insert("B".into(), " On ".into());
        env.insert("BNE_CLIFFS".into(), " TRUE ".into());
        let all = select(INPUT, &env).unwrap();
        assert_eq!(all.len(), 3);
        assert_eq!(all["art/cliff/stone.dds"].derive, "normal_fft:1");
        env.insert("BNGEARTH_START_SETTINGS".into(), "[]".into());
        assert_eq!(select(INPUT, &env).unwrap().len(), 3);
        env.insert(
            "BNGEARTH_START_SETTINGS".into(),
            r#"{"values":{"naturalCliffs":"false","cliffRoadCuts":0}}"#.into(),
        );
        assert_eq!(select(INPUT, &env).unwrap().len(), 2);
        for (text, count) in [
            ("broken", 3),
            (r#"{"naturalCliffs":false}"#, 3),
            (r#"{"naturalCliffs":false,"cliffRoadCuts":"0"}"#, 3),
            (r#"{"naturalCliffs":false,"cliffRoadCuts":0.0}"#, 2),
        ] {
            env.insert("BNGEARTH_CLIFF_CHOICES".into(), text.into());
            assert_eq!(select(INPUT, &env).unwrap().len(), count);
        }
    }

    #[test]
    fn rejects_unsafe_inputs_and_case_collisions() {
        for part in [
            "",
            "../a",
            "./a",
            "a//b",
            r"C:\evil",
            "C:out",
            "NUL",
            "con .txt",
            "LPT3",
            "COM¹.txt",
            "a.",
            "a ",
            "trick:stream",
            "a\0b",
            "/a",
        ] {
            assert!(!relative(part), "{part:?}");
        }
        for name in ["../out.dds", "a.lua", "FILE.dds"] {
            let record = serde_json::json!({"source":"img.webp","format":"BC4","role":"data"});
            let input = serde_json::json!({"textures":{"file.dds":record, (name):record}});
            assert!(select(input.to_string().as_bytes(), &HashMap::new()).is_err());
        }
        let bad = std::str::from_utf8(INPUT)
            .unwrap()
            .replace("base.webp", "../base.webp");
        assert!(select(bad.as_bytes(), &HashMap::new()).is_err());
    }
}
