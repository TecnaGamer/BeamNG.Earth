//! Read-only launcher preferences. Keep the selected path strings from a
//! single app.json read and leave all other settings on disk untouched.
use crate::{app_paths, settings_file};
use serde_json::value::RawValue;
use std::{
    collections::BTreeMap,
    ffi::OsStr,
    path::{Path, PathBuf},
};

pub fn data_dir(home: &Path, local: Option<&OsStr>, windows: bool) -> Option<PathBuf> {
    let home = (!home.as_os_str().is_empty()).then_some(home);
    let base = if windows {
        match local.filter(|s| !s.is_empty()) {
            Some(path) => PathBuf::from(path),
            None => home?.join("AppData").join("Local"),
        }
    } else {
        home?.join(".cache")
    };
    Some(base.join("beamng-earth"))
}

#[derive(Default, Debug, PartialEq)]
pub struct AppSettings {
    cache: Option<PathBuf>,
    user: Option<PathBuf>,
    game: Option<PathBuf>,
    mode: Option<&'static str>,
}

impl AppSettings {
    /// Missing and unreadable files have the same defaults as the launcher.
    pub fn read(dir: &Path) -> Self {
        Self::load(&dir.join("app.json")).unwrap_or_default()
    }

    fn load(path: &Path) -> Option<Self> {
        let data = settings_file::read(path).ok()?;
        Self::parse(&data)
    }

    fn parse(data: &[u8]) -> Option<Self> {
        // Borrow unneeded JSON values. Unknown arrays and objects do not
        // need an allocated tree. Each recognized string is decoded once.
        let object: BTreeMap<String, &RawValue> = serde_json::from_slice(data).ok()?;
        let string = |key: &str| {
            serde_json::from_str::<String>(object.get(key)?.get())
                .ok()
                .filter(|text| !text.is_empty())
        };
        Some(Self {
            cache: string("cacheDir").map(Into::into),
            user: string("gameUserDir").map(Into::into),
            game: string("gameDir").map(Into::into),
            mode: string("launchMode")
                .as_deref()
                .and_then(app_paths::launch_mode),
        })
    }

    /// A cache choice is valid before its directory exists.
    pub fn cache_dir(&self) -> Option<&Path> {
        self.cache.as_deref()
    }

    pub fn user_dir(&self) -> Option<&Path> {
        self.user.as_deref().filter(|p| p.is_dir())
    }

    /// The host expands variables and the home directory. Check the nearby
    /// game executable only when discovery needs it, never on server startup.
    pub fn game_dir(&self, clean: impl FnOnce(&Path) -> PathBuf) -> Option<&Path> {
        self.game
            .as_deref()
            .filter(|path| app_paths::game_folder(&clean(path), cfg!(windows)).is_some())
    }

    pub fn launch_mode(&self) -> &'static str {
        self.mode.unwrap_or("auto")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn data_locations_match_both_platforms() {
        let home = Path::new("home");
        assert_eq!(
            data_dir(home, Some("other".as_ref()), false),
            Some(home.join(".cache/beamng-earth"))
        );
        assert_eq!(
            data_dir(home, Some("other".as_ref()), true),
            Some(Path::new("other").join("beamng-earth"))
        );
        assert_eq!(
            data_dir(home, Some("".as_ref()), true),
            Some(home.join("AppData").join("Local").join("beamng-earth"))
        );
        assert!(data_dir(Path::new(""), None, false).is_none());
    }

    #[test]
    fn independent_fields_and_last_occurrence_win() {
        let settings=AppSettings::parse(br#"{"cacheDir":"old","cacheDir":"a//b/../\u96ea","gameDir":[],"gameUserDir":false,"launchMode":"direct","other":[{},42]}"#).unwrap();
        assert_eq!(settings.cache_dir().unwrap().as_os_str(), "a//b/../雪");
        assert_eq!(settings.user_dir(), None);
        assert_eq!(settings.game_dir(|_| panic!()), None);
        assert_eq!(settings.launch_mode(), "direct");
        let invalid =
            AppSettings::parse(br#"{"cacheDir":"","gameDir":null,"launchMode":"Steam"}"#).unwrap();
        assert_eq!(invalid, AppSettings::default());
        assert_eq!(invalid.launch_mode(), "auto");
    }

    #[test]
    fn only_complete_utf8_objects_are_accepted() {
        for raw in [
            b"[]".as_slice(),
            b"null",
            b"{",
            b"{} trailing",
            b"{\"cacheDir\":\"bad\xff\"}",
        ] {
            assert!(AppSettings::parse(raw).is_none());
        }
    }

    #[test]
    fn read_only_and_discovery_is_lazy() {
        let root = std::env::temp_dir().join(format!("earth-app-settings-{}", std::process::id()));
        assert_eq!(AppSettings::read(&root), AppSettings::default());
        assert!(!root.exists());
        let game = root.join("game");
        let exe = if cfg!(windows) {
            game.join("BeamNG.drive.exe")
        } else {
            game.join("BinLinux/BeamNG.drive.x64")
        };
        std::fs::create_dir(&root).unwrap();
        std::fs::create_dir_all(exe.parent().unwrap()).unwrap();
        let path = root.join("app.json");
        let data=serde_json::json!({"cacheDir":"chosen","gameDir":"hint","gameUserDir":&root,"launchMode":"steam"}).to_string();
        std::fs::write(&path, &data).unwrap();
        let settings = AppSettings::read(&root);
        assert_eq!(settings.user_dir(), Some(root.as_path()));
        assert_eq!(settings.game_dir(|_| game.clone()), None);
        std::fs::write(&exe, b"").unwrap();
        assert_eq!(settings.game_dir(|_| game.clone()), Some(Path::new("hint")));
        assert_eq!(settings.launch_mode(), "steam");
        assert_eq!(std::fs::read_to_string(&path).unwrap(), data);
        std::fs::File::create(&path)
            .unwrap()
            .set_len(settings_file::MAX_BYTES + 1)
            .unwrap();
        assert_eq!(AppSettings::read(&root), AppSettings::default());
        std::fs::remove_dir_all(root).unwrap();
    }
}
