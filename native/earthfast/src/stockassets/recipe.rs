//! Stock source paths and material bindings. Only the caller accesses ZIPs.
use crate::cdaereader::core::{Reader, Value};
use std::collections::HashSet;

pub const MODEL_RECIPE: &str = "cliff-models-2";
pub const INDEX: &str = "models.json";
pub const TERRAIN: &str = "content/assets/materials/terrain.zip";

pub type Level = (String, Vec<(String, String)>);

pub fn models(levels: Vec<(String, Vec<String>)>) -> (Vec<Level>, Vec<String>) {
    let mut expected = vec![INDEX.to_owned()];
    let mut groups = Vec::new();
    for (level, names) in levels {
        let mut entries = Vec::new();
        for name in names {
            let path = format!("levels/{level}/art/shapes/rocks/{name}.cdae");
            expected.push(format!("{name}.cdae"));
            entries.push((name, path));
        }
        groups.push((format!("content/levels/{level}.zip"), entries));
    }
    (groups, expected)
}

pub struct Maps {
    pub method: &'static str,
    pub recipe: String,
    pub copies: Vec<(String, String)>,
    pub sources: &'static [&'static str],
    pub derived: [&'static str; 3],
}

pub fn maps(ground: bool, contact: String, copies: Vec<(String, String)>) -> Maps {
    if ground {
        Maps {
            method: "cliff_ground_maps",
            recipe: "cliff-ground-1".into(),
            copies: vec![("_nm.normal.dds".into(), "normal.dds".into())],
            sources: &["_b.png", "_ao.png", "_r.png"],
            derived: ["detail.data.dds", "ao.data.dds", "roughness.data.dds"],
        }
    } else {
        Maps {
            method: "cliff_contact_color_factor",
            recipe: contact,
            copies,
            sources: &["_h.png", "_b.png"],
            derived: [
                "coverage.data.dds",
                "threshold.data.dds",
                "contact.materials.json",
            ],
        }
    }
}

// Only top-level string values can be bindings. Vertex and collision buffers
// stay borrowed, even if their bytes happen to spell a material name.
pub fn slots(data: &[u8], names: &HashSet<String>) -> Result<Vec<(usize, String)>, String> {
    let mut reader = Reader { data, at: 8 };
    reader.next()?; // header
    let mut found = Vec::new();
    while reader.at < data.len() {
        if let Value::Text(bytes) = reader.next()? {
            let value = String::from_utf8_lossy(bytes);
            if names.contains(value.as_ref()) {
                // Lua indexes from one. Our allowed material names are ASCII.
                found.push((reader.at - bytes.len() + 1, value.into_owned()));
            }
        }
    }
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_top_level_text_binds_in_stream_order() {
        let data = b"12345678\x80\xc4\x03abc\x91\xa3abc\xa3abc\xa3abc";
        let names = HashSet::from(["abc".to_string()]);
        assert_eq!(
            slots(data, &names).unwrap(),
            [(21, "abc".into()), (25, "abc".into())]
        );
        assert!(slots(&data[..data.len() - 1], &names).is_err());
    }
    #[test]
    fn order_and_cache_keys_follow_the_recipe() {
        let (levels, expected) = models(vec![("Utah".into(), vec!["b".into(), "a".into()])]);
        assert_eq!(levels[0].0, "content/levels/Utah.zip");
        assert_eq!(levels[0].1[1].1, "levels/Utah/art/shapes/rocks/a.cdae");
        assert_eq!(expected, ["models.json", "b.cdae", "a.cdae"]);
        assert_eq!(
            maps(true, String::new(), vec![]).sources,
            ["_b.png", "_ao.png", "_r.png"]
        );
        assert_eq!(
            maps(false, String::new(), vec![]).sources,
            ["_h.png", "_b.png"]
        );
    }
}
