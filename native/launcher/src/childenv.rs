//! Child process name rules. Fold only ASCII. Unicode case conversion
//! would let a different name (e.g. a ligature) become a launcher setting.
pub const WORKER_ONLY: &[&str] = &["BNGE_DEM_LEDGER_KEY"];

pub fn worker_only(key: &[u8]) -> bool {
    WORKER_ONLY
        .iter()
        .any(|n| key.eq_ignore_ascii_case(n.as_bytes()))
}

/// Preserve the position of the last occurrence of a name. Scan the
/// source backwards so building a Windows environment needs one pass
/// over the names instead of rescanning all earlier names on each put.
pub fn canonical<V>(items: Vec<(Vec<u8>, V)>) -> Vec<(Vec<u8>, V)> {
    let mut seen = std::collections::HashSet::with_capacity(items.len());
    let mut out = Vec::with_capacity(items.len());
    for (mut name, value) in items.into_iter().rev() {
        name.make_ascii_uppercase();
        if seen.insert(name.clone()) {
            out.push((name, value));
        }
    }
    out.reverse();
    out
}

/// Split each whitespace-delimited assignment only at its first '='.
/// Names are bytes so Unix surrogate-escaped names survive unchanged.
pub fn assignment(item: &[u8]) -> Option<(&[u8], &[u8])> {
    let sep = item.iter().position(|&b| b == b'=')?;
    (sep != 0).then(|| (&item[..sep], &item[sep + 1..]))
}

/// Programs that must use system libraries rather than the bundled copies.
/// The audio helper and the browser additionally run outside the worker ledger.
#[derive(Clone, Copy)]
pub enum Program {
    GameOrTool,
    Audio { windows: bool },
    Browser,
}

pub const SAVED_PATH: &str = "LD_LIBRARY_PATH_ORIG";
pub const LIBRARY_PATH: &str = "LD_LIBRARY_PATH";

impl Program {
    pub fn exclude_workers(self) -> bool {
        matches!(self, Self::Audio { .. } | Self::Browser)
    }

    /// Only touch a saved loader path when this child consumes it. In
    /// particular a browser retains OWD and the saved path, while the audio
    /// helper inherits its loader settings on Windows and in source runs.
    pub fn changes<V>(
        self,
        packaged: bool,
        original: Option<V>,
    ) -> impl Iterator<Item = (&'static str, Option<V>)> {
        let (remove, restore): (&[&str], bool) = match self {
            Self::GameOrTool => (
                &["APPDIR", "APPIMAGE", "ARGV0", "OWD", SAVED_PATH],
                packaged,
            ),
            Self::Audio { windows: false } if packaged => (&[SAVED_PATH], true),
            Self::Audio { .. } => (&[], false),
            Self::Browser => (
                &[
                    LIBRARY_PATH,
                    "LD_PRELOAD",
                    "PYTHONHOME",
                    "PYTHONPATH",
                    "APPDIR",
                    "APPIMAGE",
                    "ARGV0",
                ],
                false,
            ),
        };
        remove
            .iter()
            .map(|&name| (name, None))
            .chain(restore.then_some((LIBRARY_PATH, original)))
    }
}

/// Apply exactly the game changes, without clearing unrelated inherited variables
/// or converting arbitrary Unix path bytes to text.
pub fn game_environment(
    cmd: &mut std::process::Command,
    packaged: bool,
    original: Option<std::ffi::OsString>,
) {
    for (key, value) in Program::GameOrTool.changes(packaged, original) {
        if let Some(value) = value {
            cmd.env(key, value);
        } else {
            cmd.env_remove(key);
        }
    }
}

#[cfg(test)]
mod child_tests {
    use super::*;
    use std::{ffi::OsStr, process::Command};

    #[test]
    fn game_restores_even_an_empty_path() {
        for (packaged, original, result) in [
            (false, Some("saved"), None),
            (true, None, Some(None)),
            (true, Some(""), Some(Some(""))),
            (true, Some("saved"), Some(Some("saved"))),
        ] {
            let mut cmd = Command::new("game");
            game_environment(&mut cmd, packaged, original.map(Into::into));
            let change = |name: &str| cmd.get_envs().find(|(k, _)| *k == name).map(|(_, v)| v);
            assert_eq!(change(LIBRARY_PATH), result.map(|v| v.map(OsStr::new)));
            for key in ["APPIMAGE", "APPDIR", "OWD", "ARGV0", SAVED_PATH] {
                assert_eq!(change(key), Some(None));
            }
            assert_eq!(change("LD_PRELOAD"), None);
        }
    }

    #[test]
    fn audio_and_browser_have_distinct_boundaries() {
        for (windows, packaged) in [(true, true), (false, false), (true, false)] {
            let audio = Program::Audio { windows };
            assert!(audio.exclude_workers());
            assert_eq!(audio.changes(packaged, Some("orig")).count(), 0);
        }
        assert_eq!(
            Program::Audio { windows: false }
                .changes(true, Some("lib"))
                .collect::<Vec<_>>(),
            [(SAVED_PATH, None), (LIBRARY_PATH, Some("lib"))]
        );
        assert!(Program::Browser.exclude_workers());
        assert_eq!(
            Program::Browser
                .changes(false, Some("saved"))
                .collect::<Vec<_>>(),
            [
                LIBRARY_PATH,
                "LD_PRELOAD",
                "PYTHONHOME",
                "PYTHONPATH",
                "APPDIR",
                "APPIMAGE",
                "ARGV0"
            ]
            .map(|k| (k, None))
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn last_insertion_wins_and_ligature_stays_distinct() {
        let got = canonical(vec![
            (b"Ab".to_vec(), 1),
            ("ﬀ".as_bytes().to_vec(), 2),
            (b"AB".to_vec(), 3),
            (b"ff".to_vec(), 4),
        ]);
        assert_eq!(
            got,
            vec![
                ("ﬀ".as_bytes().to_vec(), 2),
                (b"AB".to_vec(), 3),
                (b"FF".to_vec(), 4)
            ]
        );
    }
    #[test]
    fn values_can_include_equals_or_be_empty() {
        assert_eq!(assignment(b"key=a=b"), Some((&b"key"[..], &b"a=b"[..])));
        assert_eq!(assignment(b"key="), Some((&b"key"[..], &b""[..])));
        for bad in [b"=ignored".as_slice(), b"not-a-pair", b""] {
            assert_eq!(assignment(bad), None);
        }
    }
    #[test]
    fn never_inherit_worker_variables_as_aliases() {
        assert!(worker_only(b"BnGe_deM_ledger_key"));
        assert!(!worker_only(format!("{}_EXTRA", WORKER_ONLY[0]).as_bytes()));
    }
}
