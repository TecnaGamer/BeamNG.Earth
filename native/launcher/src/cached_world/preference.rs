//! A launcher choice is previewed when parsing the first command. Commit it
//! only after validating that command, before installing or starting anything.
use super::ordered::{Fields, Item};
use earth_launcher::{app_paths, cache::Choice, settings_file};
use std::{
    fs, io,
    path::{Path, PathBuf},
};

pub(super) enum Change {
    Keep,
    Set(Option<PathBuf>),
}

impl Change {
    pub(super) fn parse(raw: &Path, home: &Path, cwd: &Path) -> io::Result<Self> {
        let text = raw
            .to_str()
            .ok_or_else(|| super::invalid("cache preference requires Unicode"))?;
        let text =
            text.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
        if Choice::parse(Some(text)) == Choice::Forget {
            return Ok(Self::Set(None));
        }
        if app_paths::drive_relative(text, char::is_alphabetic) {
            return Err(super::invalid(&app_paths::drive_message(text)));
        }
        // Quoting is removed after testing for reset. "default" names a folder.
        let text = text.trim_matches('"');
        let path = if let Ok(tail) = Path::new(text).strip_prefix("~") {
            if !home.is_absolute() {
                return Err(super::invalid("missing home directory for --cache-dir"));
            }
            home.join(tail)
        } else {
            #[cfg(unix)]
            if text.starts_with('~') {
                return Err(super::invalid(
                    "use an absolute path for another user's cache",
                ));
            }
            cwd.join(text)
        };
        // Lexical normalization works for a directory which does not exist.
        #[cfg(unix)]
        let path = {
            let mut clean = PathBuf::new();
            for part in path.components() {
                if part == std::path::Component::ParentDir {
                    clean.pop();
                } else {
                    clean.push(part);
                }
            }
            clean
        };
        #[cfg(windows)]
        let path = std::path::absolute(path)?;
        Ok(Self::Set(Some(path)))
    }

    pub(super) fn selected<'a>(&'a self, saved: Option<&'a Path>) -> Option<&'a Path> {
        match self {
            Self::Keep => saved,
            Self::Set(path) => path.as_deref(),
        }
    }

    pub(super) fn commit(&self, app: &Path) -> io::Result<()> {
        let Self::Set(choice) = self else {
            return Ok(());
        };
        let path = app.join("app.json");
        // Re-read after acquiring the supervisor lock. Never turn a failed
        // read of unrelated player settings into an empty document.
        // Replacing a link would detach settings shared with another installation.
        match path.symlink_metadata() {
            Ok(meta) if !meta.is_file() || meta.permissions().readonly() => {
                return Err(super::invalid("app.json must be a writable regular file"));
            }
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
            _ => {}
        }
        let mut fields = match settings_file::read(&path) {
            Ok(data) => serde_json::from_slice::<Fields>(&data)?,
            Err(e) if e.kind() == io::ErrorKind::NotFound => Fields::default(),
            Err(e) => return Err(e),
        };
        if let Some(folder) = choice {
            fields.insert(
                "cacheDir",
                Item::Scalar(serde_json::Value::from(
                    folder
                        .to_str()
                        .ok_or_else(|| super::invalid("cache path requires Unicode"))?,
                )),
            );
        }
        fields.0.retain(|(name, value)| {
            (choice.is_some() || name != "cacheDir")
                && !matches!(value, Item::Scalar(serde_json::Value::Null))
        });
        let document = fields.document()?;
        #[cfg(windows)]
        let document = document.replace('\n', "\r\n");
        if document.len() as u64 > settings_file::MAX_BYTES {
            return Err(io::ErrorKind::FileTooLarge.into());
        }
        if let Some(folder) = choice {
            fs::create_dir_all(folder)?;
        }
        // A partial write must leave the player's previous choice intact.
        use io::Write;
        let tmp = app.join(format!("app.json.{}.tmp", std::process::id()));
        let mut open = fs::OpenOptions::new();
        open.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut open, 0o600);
        let mut file = open.open(&tmp)?;
        let written = file.write_all(document.as_bytes());
        drop(file);
        let result = written.and_then(|()| fs::rename(&tmp, &path));
        if result.is_err() {
            let _ = fs::remove_file(tmp);
        }
        result
    }
}
