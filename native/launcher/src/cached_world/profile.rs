//! An offline server never changes its output directory or saves preferences
//! based on a loopback peer's hello. Report a visible mismatch to that peer.
use earth_launcher::game_install::normalized;
use earth_world_host::Reply;
use serde::Serialize;
use std::{
    fs,
    path::{Path, PathBuf},
};

#[cfg(windows)]
fn local(path: &Path) -> bool {
    use std::path::{Component, Prefix};
    let Some(Component::Prefix(prefix)) = path.components().next() else {
        return false;
    };
    // No UNC shares, verbatim paths, devices or mapped network drives.
    let Prefix::Disk(letter) = prefix.kind() else {
        return false;
    };
    let root = [u16::from(letter), 58, 92, 0];
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetDriveTypeW(path: *const u16) -> u32;
    }
    // SAFETY: A live, NUL-terminated drive root (X:\) for this call.
    matches!(unsafe { GetDriveTypeW(root.as_ptr()) }, 2 | 3 | 6)
}

fn different(server: &Path, raw: &str) -> Option<PathBuf> {
    let raw = raw.trim();
    if raw.len() > 32768 || raw.chars().any(char::is_control) || raw.starts_with("//") {
        return None;
    }
    let path = Path::new(raw);
    // The usual case needs neither allocation nor metadata reads. Relative
    // paths (including a Proton C:/... on Linux) have no shared meaning.
    if path == server || !path.is_absolute() {
        return None;
    }
    #[cfg(windows)]
    if !local(path) {
        return None;
    }
    let game = normalized(path);
    if game == server {
        return None;
    }
    let meta = fs::metadata(&game).ok()?;
    if !meta.is_dir() {
        return None;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let ours = fs::metadata(server).ok()?;
        if (ours.dev(), ours.ino()) == (meta.dev(), meta.ino()) {
            return None;
        }
    }
    #[cfg(windows)]
    if fs::canonicalize(&game).ok()? == fs::canonicalize(server).ok()? {
        return None;
    }
    Some(game)
}

#[derive(Serialize)]
struct Mismatch<'a> {
    r#type: &'static str,
    game: &'a str,
    server: &'a str,
    saved: bool,
}

pub(super) fn check(server: &Path, raw: &str, reply: Reply<'_>) {
    if let Some(game) = different(server, raw) {
        let payload = serde_json::value::to_raw_value(&Mismatch {
            r#type: "user_dir_mismatch",
            game: &game.to_string_lossy(),
            server: &server.to_string_lossy(),
            saved: false,
        })
        .expect("serializable paths");
        let _ = reply.send(&payload);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ignore_unknown_or_inaccessible_names() {
        let server = std::env::temp_dir();
        for name in [
            "",
            "  ",
            ".",
            "unknown",
            "//share/path",
            r"\\share\path",
            r"\\?\C:\Windows",
            "/bad\0name",
            &"a".repeat(33000),
        ] {
            assert_eq!(different(&server, name), None);
        }
    }
}
