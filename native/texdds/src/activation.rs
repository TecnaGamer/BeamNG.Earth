//! Mirror the game's mod enable controls. Preserve unrelated settings verbatim.
use serde_json::value::RawValue;
use std::{
    collections::HashMap,
    fs,
    io::{self, Write},
    path::Path,
};

fn ordinary(path: &Path, directory: bool) -> bool {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return false;
    };
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    if directory {
        meta.is_dir()
    } else {
        meta.is_file()
    }
}

// Parsing each level as a map rejects arrays and resolves escaped field names.
// RawValue borrows the original token, leaving other numbers and strings intact.
fn token<'a>(data: &'a str, fields: &[&str]) -> Option<&'a str> {
    fields.iter().try_fold(data, |text, key| {
        let object: HashMap<String, &RawValue> = serde_json::from_str(text).ok()?;
        let value = *object.get(*key)?;
        Some(value.get())
    })
}

fn flip(user: &Path, folder: &str, file: &str, fields: &[&str], desired: bool) -> io::Result<bool> {
    let dir = user.join(folder);
    let path = dir.join(file);
    let safe = || ordinary(user, true) && ordinary(&dir, true) && ordinary(&path, false);
    if !safe() {
        return Ok(false);
    }
    let Ok(data) = fs::read_to_string(&path) else {
        return Ok(false);
    };
    let Some(old) = token(&data, fields) else {
        return Ok(false);
    };
    let (before, after) = if desired {
        ("false", "true")
    } else {
        ("true", "false")
    };
    if old != before || !safe() {
        return Ok(false);
    }
    let start = old.as_ptr() as usize - data.as_ptr() as usize;
    let bytes = data.as_bytes();
    crate::texture_output::publish(&path, |mut out| {
        out.write_all(&bytes[..start])?;
        out.write_all(after.as_bytes())?;
        out.write_all(&bytes[start + old.len()..])
    })?;
    Ok(true)
}

/// Return changes to the mod entry and the post-update setting respectively.
/// BeamNG owns the latter while running. Clearing it is best effort at startup.
pub(crate) fn enable(user: &Path, game_running: bool) -> io::Result<(bool, bool)> {
    let cleared = !game_running
        && flip(
            user,
            "settings",
            "settings.json",
            &["disableModsAfterUpdate"],
            false,
        )
        .unwrap_or(false);
    let enabled = flip(
        user,
        "mods",
        "db.json",
        &["mods", "beamng_earth", "active"],
        true,
    )?;
    Ok((enabled, cleared))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn profile(tag: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("earth-activation-{}-{tag}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        fs::create_dir(dir.join("mods")).unwrap();
        fs::create_dir(dir.join("settings")).unwrap();
        dir
    }

    #[test]
    fn changes_only_requested_booleans_and_respects_running_game() {
        let user = profile("flags");
        let db = user.join("mods/db.json");
        let settings = user.join("settings/settings.json");
        let original = r#"{ "mods":{"other":{"active":false},"beamng_earth":{"name":"π","act\u0069ve" : false }}, "large":1234567890123456789012345 }"#;
        let options = "{\r\n  \"disableModsAfterUpdate\": true, \"other\":true\r\n}\r\n";
        fs::write(&db, original).unwrap();
        fs::write(&settings, options).unwrap();
        assert_eq!(enable(&user, true).unwrap(), (true, false));
        assert_eq!(
            fs::read_to_string(&db).unwrap(),
            original.replace(" : false", " : true")
        );
        assert_eq!(fs::read_to_string(&settings).unwrap(), options);
        assert_eq!(enable(&user, false).unwrap(), (false, true));
        assert_eq!(
            fs::read_to_string(&settings).unwrap(),
            options.replacen("true", "false", 1)
        );
        assert_eq!(enable(&user, false).unwrap(), (false, false));
        fs::remove_dir_all(user).unwrap();
    }

    #[test]
    fn missing_malformed_and_non_boolean_values_are_ignored() {
        let user = profile("invalid");
        assert_eq!(enable(&user, false).unwrap(), (false, false));
        for (db, settings) in [
            ("{", "garbage"),
            ("[[[false]]]", "[true]"),
            (
                r#"{"mods":{"beamng_earth":{"active":0}}}"#,
                r#"{"disableModsAfterUpdate":1}"#,
            ),
            (
                r#"{"mods":{"beamng_earth":{"active":"false"}}}"#,
                r#"{"disableModsAfterUpdate":"true"}"#,
            ),
        ] {
            fs::write(user.join("mods/db.json"), db).unwrap();
            fs::write(user.join("settings/settings.json"), settings).unwrap();
            assert_eq!(enable(&user, false).unwrap(), (false, false));
            assert_eq!(fs::read_to_string(user.join("mods/db.json")).unwrap(), db);
            assert_eq!(
                fs::read_to_string(user.join("settings/settings.json")).unwrap(),
                settings
            );
        }
        fs::remove_dir_all(user).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn refuses_linked_files_and_parents() {
        use std::os::unix::fs::symlink;
        let user = profile("links");
        let db = user.join("outside.json");
        let original = r#"{"mods":{"beamng_earth":{"active":false}}}"#;
        fs::write(&db, original).unwrap();
        symlink(&db, user.join("mods/db.json")).unwrap();
        fs::rename(user.join("settings"), user.join("other")).unwrap();
        let options = r#"{"disableModsAfterUpdate":true}"#;
        fs::write(user.join("other/settings.json"), options).unwrap();
        symlink(user.join("other"), user.join("settings")).unwrap();
        assert_eq!(enable(&user, false).unwrap(), (false, false));
        assert!(user.join("mods/db.json").is_symlink());
        assert_eq!(fs::read_to_string(db).unwrap(), original);
        assert_eq!(
            fs::read_to_string(user.join("other/settings.json")).unwrap(),
            options
        );
        fs::remove_dir_all(user).unwrap();
    }
}
