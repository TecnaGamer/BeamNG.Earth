//! Offline launcher preferences. Reading a language must not install a mod,
//! create a game profile or change the profile selected for the server.
use super::{settings_file, Catalog, Source};
use std::collections::BTreeMap;
use std::path::Path;

fn game_id(text: &str) -> Option<String> {
    let id = text.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
    (!id.is_empty()).then(|| id.to_lowercase())
}

// Only deserialize the chosen field. An unrelated damaged Unicode escape
// in another setting should not discard a usable language.
fn user_language(path: &Path) -> Option<(String, String)> {
    let bytes = settings_file::read(path).ok()?;
    let obj: BTreeMap<String, &serde_json::value::RawValue> =
        serde_json::from_slice(&bytes).ok()?;
    let raw = obj.get("userLanguage")?.get();
    if !raw.starts_with('"') {
        return None;
    }
    // An isolated surrogate is a nonempty selection Python cannot match to
    // any file tag. Use English without consulting legacy or system settings.
    let text = serde_json::from_str::<String>(raw).unwrap_or_else(|_| "en".to_owned());
    game_id(&text).map(|id| (text, id))
}

impl Catalog {
    /// Only the launcher profile (not a server override after the separator)
    /// supplies a game preference. Launcher overrides are ordinary locale tags.
    pub fn manual<'a>(
        options: &crate::entry::Options,
        saved: impl FnOnce() -> Option<&'a Path>,
    ) -> Self {
        if let Some(cli) = options.language.as_deref().filter(|s| !s.is_empty()) {
            return Self::load(Source::Manual, &cli.to_string_lossy(), None);
        }
        if let Some(lang) = std::env::var_os("BNE_LANGUAGE").filter(|s| !s.is_empty()) {
            return Self::load(Source::Manual, &lang.to_string_lossy(), None);
        }
        let profile = options
            .user_dir
            .as_deref()
            .filter(|p| !p.as_os_str().is_empty())
            .or_else(|| saved().filter(|dir| dir.join("mods").is_dir()));
        from_profile(profile, system_language)
    }
}

fn from_profile(profile: Option<&Path>, system: impl FnOnce() -> Option<String>) -> Catalog {
    if let Some(dir) = profile {
        for file in ["settings/cloud/settings.json", "settings/settings.json"] {
            if let Some((raw, id)) = user_language(&dir.join(file)) {
                return Catalog::load(Source::Manual, &raw, Some(&id));
            }
        }
    }
    Catalog::load(Source::Manual, &system().unwrap_or_default(), None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn settings_priority_and_community_ids() {
        let root = std::env::temp_dir().join(format!("bne-language-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let cloud = root.join("settings/cloud/settings.json");
        fs::create_dir_all(cloud.parent().unwrap()).unwrap();
        let chosen = || from_profile(Some(&root), || Some("de_DE".into())).language;
        assert_eq!(chosen(), "de-DE");
        fs::write(
            root.join("settings/settings.json"),
            r#"{"userLanguage":"uk"}"#,
        )
        .unwrap();
        for invalid in [
            "not json",
            r#"{"userLanguage":1}"#,
            r#"{"userLanguage":" "}"#,
        ] {
            fs::write(&cloud, invalid).unwrap();
            assert_eq!(chosen(), "uk-UA");
        }
        fs::write(&cloud, r#"{"userLanguage":"  RU_Community  "}"#).unwrap();
        assert_eq!(chosen(), "ru-RU");
        fs::write(&cloud, r#"{"userLanguage":"unknown"}"#).unwrap();
        assert_eq!(chosen(), "en");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn explicit_tags_skip_game_discovery() {
        let mut options = crate::entry::Options::default();
        for (locale, expected) in [("cs", "cs-CZ"), ("ru_community", "en")] {
            options.language = Some(locale.into());
            assert_eq!(
                Catalog::manual(&options, || panic!("profile lookup")).language,
                expected
            );
        }
    }
}

fn system_language() -> Option<String> {
    for key in ["LC_ALL", "LC_MESSAGES", "LANG"] {
        if let Some(s) = std::env::var_os(key).filter(|s| !s.is_empty()) {
            return Some(s.to_string_lossy().into_owned());
        }
    }
    #[cfg(windows)]
    return windows_language();
    #[cfg(not(windows))]
    None
}

#[cfg(windows)]
fn windows_language() -> Option<String> {
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetUserDefaultUILanguage() -> u16;
        fn LCIDToLocaleName(id: u32, name: *mut u16, size: i32, flags: u32) -> i32;
        fn GetUserDefaultLocaleName(name: *mut u16, size: i32) -> i32;
    }
    // Windows LOCALE_NAME_MAX_LENGTH includes the terminating NUL.
    let mut buffer = [0u16; 85];
    let capacity = buffer.len() as i32;
    // SAFETY: Both calls write at most capacity UTF-16 units to the local buffer.
    let n = unsafe {
        let id = u32::from(GetUserDefaultUILanguage());
        let count = LCIDToLocaleName(id, buffer.as_mut_ptr(), capacity, 0);
        if count > 1 {
            count
        } else {
            GetUserDefaultLocaleName(buffer.as_mut_ptr(), capacity)
        }
    };
    (2..=capacity)
        .contains(&n)
        .then(|| String::from_utf16_lossy(&buffer[..n as usize - 1]))
}
