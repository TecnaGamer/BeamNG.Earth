//! Prepare one server generation from the host's checked settings.
//! All edits belong to the child. The supervisor's environment is untouched.
use crate::{command::Plan, preparation, restart::Ground, restart_view, snapshot::Snapshot};
use earth_world::server_flags::paths::space;
use std::{
    collections::BTreeMap,
    ffi::{OsStr, OsString},
    io,
    path::Path,
    process::Command,
};

pub(crate) const SNAPSHOT: &str = "BNGEARTH_SETTINGS_SNAPSHOT";
const CLIFFS: &str = "BNGEARTH_CLIFF_CHOICES";
pub(crate) const START: &str = "BNGEARTH_START_SETTINGS";
const TIMES: &str = "BNGEARTH_RESTART_TIMES";
pub(crate) const ENABLED: &str = "BNGEARTH_RESTARTABLE";
const PARENT: &str = "BNGEARTH_PARENT";
const OFFLINE: &str = "BNGEARTH_PREP_OFFLINE";
const OVERLAY: &str = "BNGE_SERVER_ENV";

/// Use the native snapshot or a validated view supplied by the host.
/// A missing restart view disables the restart button.
#[derive(Default)]
pub struct Settings<'a> {
    /// The native snapshot owns all settings when provided. The other fields
    /// are for hosts that supply precomputed choices and serialization.
    pub generation: Option<&'a Snapshot>,
    pub snapshot: Option<&'a str>,
    pub restart_view: Option<&'a str>,
    pub cliff_choices: Option<&'a str>,
    pub ground: Option<&'a Ground>,
    /// Switches from the checked settings, before developer overrides.
    pub experimental: &'a [(&'a str, &'a str)],
}

#[derive(Default)]
pub struct Inputs<'a> {
    pub game: Option<&'a Path>,
    pub running: Option<bool>,
    pub settings: Settings<'a>,
    pub overture_release: Option<&'a str>,
}

pub type Environment = BTreeMap<OsString, OsString>;

fn insert(env: &mut Environment, mut key: OsString, value: OsString, windows: bool) {
    if windows {
        key.make_ascii_uppercase();
    }
    env.insert(key, value);
}

fn collect(vars: impl IntoIterator<Item = (OsString, OsString)>, windows: bool) -> Environment {
    let mut env = Environment::new();
    for (key, value) in vars {
        insert(&mut env, key, value, windows);
    }
    env
}

/// Prepare the same case-normalized environment for the direct server and
/// the supervisor without writing to any process-global variables.
pub fn environment(vars: impl IntoIterator<Item = (OsString, OsString)>) -> Environment {
    collect(vars, cfg!(windows))
}

#[cfg(unix)]
fn overlay(env: &mut Environment, text: &OsStr, windows: bool) {
    use std::os::unix::ffi::OsStrExt;
    let bytes = text.as_bytes();
    let mut put = |word: &[u8]| {
        if let Some((key, value)) = crate::childenv::assignment(word) {
            insert(
                env,
                OsStr::from_bytes(key).to_owned(),
                OsStr::from_bytes(value).to_owned(),
                windows,
            );
        }
    };
    // Locate whitespace without decoding or replacing non-UTF-8 bytes.
    let (mut start, mut offset) = (0, 0);
    for chunk in bytes.utf8_chunks() {
        for (i, c) in chunk.valid().char_indices() {
            if space(c) {
                put(&bytes[start..offset + i]);
                start = offset + i + c.len_utf8();
            }
        }
        offset += chunk.valid().len() + chunk.invalid().len();
    }
    put(&bytes[start..]);
}

#[cfg(windows)]
fn overlay(env: &mut Environment, text: &OsStr, windows: bool) {
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    // All Unicode whitespace characters fit in one UTF-16 code unit.
    let wide: Vec<_> = text.encode_wide().collect();
    for word in wide.split(|&u| char::from_u32(u32::from(u)).is_some_and(space)) {
        if let Some(pos) = word
            .iter()
            .position(|&c| c == u16::from(b'='))
            .filter(|&i| i != 0)
        {
            insert(
                env,
                OsString::from_wide(&word[..pos]),
                OsString::from_wide(&word[pos + 1..]),
                windows,
            );
        }
    }
}

pub(crate) fn default(env: &mut Environment, key: &str, value: Option<&str>) {
    if env.get(OsStr::new(key)).is_none_or(|s| s.is_empty()) {
        if let Some(raw) = value {
            env.insert(key.into(), raw.into());
        }
    }
}

// Check the host's serialized object without allocating a second settings
// tree. The Windows limit counts UTF-16 code units, including surrogate pairs.
fn fits(text: &str) -> bool {
    text.starts_with('{')
        && text.ends_with('}')
        && !text.contains('\0')
        && text
            .encode_utf16()
            .take(crate::snapshot::MAX_UNITS + 1)
            .count()
            <= crate::snapshot::MAX_UNITS
        && serde_json::from_str::<&serde_json::value::RawValue>(text).is_ok()
}

fn prepare(
    vars: impl IntoIterator<Item = (OsString, OsString)>,
    inputs: Inputs<'_>,
    windows: bool,
    linux: bool,
) -> Environment {
    let mut env = collect(vars, windows);
    if linux {
        env.entry("DISABLE_GAMESCOPE_WSI".into())
            .or_insert_with(|| "1".into());
    }
    if let Some(game) = inputs.game.filter(|p| !p.as_os_str().is_empty()) {
        env.insert("BNGEARTH_GAME_DIR".into(), game.into());
    }
    if let Some(value) = preparation::running(inputs.running) {
        env.insert("BNGEARTH_GAME_AT_START".into(), value.into());
    }
    let settings = inputs.settings;
    let mut overrides = Environment::new();
    if let Some(text) = env.get(OsStr::new(OVERLAY)) {
        overlay(&mut overrides, text, windows);
    }
    let publication;
    let (snapshot, choice, view) = if let Some(saved) = settings.generation {
        (env, publication) = restart_view::apply(saved, env, overrides);
        (
            Some(saved.text()),
            publication.as_ref().and_then(|v| v.cliffs.as_deref()),
            publication.as_ref().map(|v| v.restart.as_str()),
        )
    } else {
        let snapshot = settings.snapshot.filter(|s| fits(s));
        if snapshot.is_some() {
            if let Some(ground) = settings.ground {
                default(&mut env, "BNGE_GROUND_SQUARE", ground.grid_override());
                default(&mut env, "BNE_GEN_GROUND", ground.source_override());
            }
            for &(key, value) in settings.experimental {
                insert(&mut env, key.into(), value.into(), windows);
            }
        }
        env.extend(overrides);
        (snapshot, settings.cliff_choices, settings.restart_view)
    };
    // Publish owned fields last. No earlier process or overlay may smuggle
    // in a stale restart budget, snapshot, parent or frozen cliff selection.
    for key in [START, TIMES, ENABLED] {
        env.remove(OsStr::new(key));
    }
    env.insert(PARENT.into(), std::process::id().to_string().into());
    env.insert(SNAPSHOT.into(), snapshot.unwrap_or("{}").into());
    env.insert(
        CLIFFS.into(),
        snapshot
            .and(choice)
            .filter(|s| fits(s))
            .unwrap_or("{}")
            .into(),
    );
    if let Some(view) = snapshot.and(view).filter(|s| fits(s)) {
        env.insert(START.into(), view.into());
    }
    env
}

impl Plan {
    /// Prepare assets against the same frozen settings as the child. The
    /// host expands the selected cache path (including an explicit empty
    /// path) using the installation root and its own home directory rules.
    /// Only a successful preparation produces a command ready to launch.
    pub fn into_command(
        self,
        vars: impl IntoIterator<Item = (OsString, OsString)>,
        inputs: Inputs<'_>,
        cache: impl FnOnce(Option<&Path>) -> io::Result<OsString>,
        assets: impl FnOnce(&Environment) -> io::Result<()>,
    ) -> io::Result<Command> {
        let release = inputs.overture_release;
        let mut env = prepare(vars, inputs, cfg!(windows), cfg!(target_os = "linux"));
        let cliffs = env
            .get(OsStr::new("BNE_CLIFFS"))
            .and_then(|s| s.to_str())
            .is_some_and(|s| preparation::cliffs_enabled(&s.trim().to_ascii_lowercase()));
        if cliffs {
            env.insert(
                "BNGE_CACHE_DIR".into(),
                cache(self.parsed.path("--cache-dir"))?,
            );
            if self.parsed.boolean("--offline") == Some(true) {
                env.insert(OFFLINE.into(), "1".into());
            }
        }
        assets(&env)?;
        env.remove(OsStr::new(OFFLINE));
        if let Some(value) = release.filter(|v| !v.is_empty()) {
            env.insert("BNGE_OVERTURE_RELEASE".into(), value.into());
        }
        let mut command = self.command;
        command.env_clear().envs(env);
        Ok(command)
    }
}

/// Only an explicit, checked view authorizes restart publication. The
/// supervisor owns parent identity and times, including for custom hosts.
pub(crate) fn publish(command: &mut Command, times: &[f64]) {
    command.env(PARENT, std::process::id().to_string());
    let enabled = command
        .get_envs()
        .any(|(key, value)| key == START && value.and_then(OsStr::to_str).is_some_and(fits));
    if enabled {
        let history = times
            .iter()
            .map(|t| format!("{t:.3}"))
            .collect::<Vec<_>>()
            .join(",");
        command.env(TIMES, history).env(ENABLED, "1");
    } else {
        for key in [START, TIMES, ENABLED] {
            command.env_remove(key);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        command::{Installation, Program},
        entry::Options,
        service::Generation,
    };

    fn vars<const N: usize>(input: [(&str, &str); N]) -> [(OsString, OsString); N] {
        input.map(|(k, v)| (k.into(), v.into()))
    }
    fn plan() -> Plan {
        let cwd = std::env::current_dir().unwrap();
        let host = Installation {
            program: Program::Server(&cwd.join("test")),
            root: &cwd,
            cwd: &cwd,
            user_dir: &cwd,
        };
        let options = Options {
            no_game: true,
            extra: vec!["--offline".into(), "--cache-dir=".into()],
            ..Default::default()
        };
        host.prepare(
            Generation {
                options: &options,
                first: true,
                forwarded: options.forwarded(),
            },
            false,
            |_| panic!(),
        )
        .unwrap()
    }
    #[test]
    fn windows_aliases_are_folded_before_reads_and_owned_values_win() {
        let env=prepare(vars([
            ("Path","one"),("PATH","two"),("bnge_server_env","bne_cliﬀs=bad BNE_CLIFFS=off bne_cliffs=1 x=a=b empty=\u{1c}bngearth_parent=old BnGeArTh_Start_Settings=bad BNGEARTH_SETTINGS_SNAPSHOT=spoof"),
            ("bngearth_cliff_choices","old"),("bnge_ground_square","1"),
        ]),Inputs{settings:Settings{
            snapshot:Some(r#"{"live":1}"#),ground:Some(&Ground::saved(Some(true),false,true,4.,4.)),
            experimental:&[("BNE_CLIFFS","on")],..Default::default()
        },..Default::default()},true,false);
        assert_eq!(env[OsStr::new("PATH")], "two");
        assert_eq!(env[OsStr::new("BNE_CLIﬀS")], "bad");
        assert_eq!(env[OsStr::new("BNE_CLIFFS")], "1");
        assert_eq!(env[OsStr::new("X")], "a=b");
        assert_eq!(env[OsStr::new("EMPTY")], "");
        assert_eq!(env[OsStr::new("BNGE_GROUND_SQUARE")], "1");
        assert_eq!(env[OsStr::new("BNE_GEN_GROUND")], "off");
        assert_eq!(env[OsStr::new(SNAPSHOT)], r#"{"live":1}"#);
        assert_eq!(env[OsStr::new(CLIFFS)], "{}");
        assert_eq!(
            env[OsStr::new(PARENT)],
            OsString::from(std::process::id().to_string())
        );
        assert!(!env.contains_key(OsStr::new(START)));
    }
    #[cfg(unix)]
    #[test]
    fn unix_non_unicode_overlay_and_values_are_lossless() {
        use std::os::unix::ffi::OsStrExt;
        let mut env = Environment::new();
        overlay(
            &mut env,
            OsStr::from_bytes(b"p\xff=v\xfe\xe2\x80\x83K=a=b k=two ignored =skip"),
            false,
        );
        assert_eq!(env.len(), 3);
        assert_eq!(env[OsStr::from_bytes(b"p\xff")].as_bytes(), b"v\xfe");
        assert_eq!(env[OsStr::new("K")], "a=b");
        assert_eq!(env[OsStr::new("k")], "two");
    }
    #[test]
    fn reject_incomplete_objects_without_reencoding() {
        for raw in ["{bad}", r#"{"x":}"#, "{}{}", r#"{"x":true,}"#] {
            assert!(!fits(raw), "{raw}");
        }
        assert!(fits(r#"{"grid":2,"path":"雪"}"#));
        assert!(!fits(&format!(r#"{{"v":"{}"}}"#, "🚙".repeat(15_000))));
    }

    #[test]
    fn missing_or_oversized_views_leave_no_partial_marks() {
        let large = format!("{{\"v\":\"{}\"}}", "a".repeat(30_000));
        for raw in [None, Some(large.as_str()), Some("[]"), Some("{\0}")] {
            let env = prepare(
                vars([(START, "stale"), (TIMES, "bad"), (ENABLED, "1")]),
                Inputs {
                    settings: Settings {
                        snapshot: raw,
                        restart_view: Some("{}"),
                        cliff_choices: Some(r#"{"old":1}"#),
                        experimental: &[("BNE_CUSTOM", "stale")],
                        ..Default::default()
                    },
                    ..Default::default()
                },
                false,
                true,
            );
            assert_eq!(env[OsStr::new("DISABLE_GAMESCOPE_WSI")], "1");
            assert_eq!(env[OsStr::new(SNAPSHOT)], "{}");
            assert_eq!(env[OsStr::new(CLIFFS)], "{}");
            for name in [START, TIMES, ENABLED, "BNE_CUSTOM"] {
                assert!(!env.contains_key(OsStr::new(name)));
            }
        }
    }
    #[test]
    fn asset_failure_cannot_publish_a_partial_environment() {
        let result = plan().into_command(
            vars([("BNE_CLIFFS", "true")]),
            Inputs::default(),
            |path| {
                assert_eq!(path, Some(Path::new("")));
                Ok("cache".into())
            },
            |env| {
                assert_eq!(env[OsStr::new(OFFLINE)], "1");
                assert_eq!(env[OsStr::new("BNGE_CACHE_DIR")], "cache");
                Err(io::Error::other("asset error"))
            },
        );
        assert_eq!(result.unwrap_err().to_string(), "asset error");
    }
    #[test]
    fn restart_publication_deletes_stale_or_missing_views() {
        let mut cmd = plan()
            .into_command(
                vars([(START, "stale"), (TIMES, "stale"), (ENABLED, "1")]),
                Inputs::default(),
                |_| panic!(),
                |_| Ok(()),
            )
            .unwrap();
        publish(&mut cmd, &[1.]);
        for key in [START, TIMES, ENABLED] {
            assert!(!cmd.get_envs().any(|(k, v)| k == key && v.is_some()));
        }
        cmd.env(START, r#"{"fixed":[],"values":{}}"#);
        publish(&mut cmd, &[1.2, 4.98765]);
        assert!(cmd
            .get_envs()
            .any(|(k, v)| k == TIMES && v == Some(OsStr::new("1.200,4.988"))));
        assert!(cmd
            .get_envs()
            .any(|(k, v)| k == ENABLED && v == Some(OsStr::new("1"))));
    }
}
