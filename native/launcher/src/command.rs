//! Server process preparation. Only the installation host selects a program,
//! working directory, profile fallback and persisted cache policy. Forwarded
//! options never participate in selecting an executable.
use crate::{
    profile::{self, Profile},
    publication,
    service::Generation,
};
use earth_world::server_flags::{
    self,
    schema::{DefaultValue, Flag, OPTIONS},
    Error, Parsed,
};
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
    process::Command,
};

/// Match launcher.RECOMMENDED and start.RECOMMENDED. User overrides follow.
pub const RECOMMENDED: &[&str] = &[
    "--deshadow",
    "full",
    "--near-visual",
    "detail",
    "--airports",
    "on",
    "--sea",
    "on",
    "--trees",
    "on",
    "--buildings",
    "on",
    "--gas-stations",
    "on",
];

#[derive(Clone, Copy, Debug)]
pub enum Program<'a> {
    /// Same executable as the launcher. Route the arguments to --server.
    Launcher(&'a Path),
    /// A trusted world server which consumes its arguments directly.
    Server(&'a Path),
}

#[derive(Clone, Copy, Debug)]
pub struct Installation<'a> {
    pub program: Program<'a>,
    pub root: &'a Path,
    pub cwd: &'a Path,
    /// Folder selected by the host, after processing launcher options.
    pub user_dir: &'a Path,
}

#[derive(Debug)]
pub struct Plan {
    pub command: Command,
    pub profile: PathBuf,
    pub parsed: Parsed,
    pub port: u16,
}

fn join(base: &Path, path: &Path) -> PathBuf {
    if path.as_os_str().is_empty() {
        PathBuf::new()
    } else {
        base.join(path)
    }
}

fn drive_relative(path: &Path) -> bool {
    use std::path::{Component, Prefix};
    let Some(Component::Prefix(prefix)) = path.components().next() else {
        return false;
    };
    matches!(prefix.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_)) && !path.has_root()
}

fn port(parsed: &Parsed) -> Result<u16, Error> {
    let n = parsed.integer("--port").or_else(|| {
        OPTIONS.iter().find_map(|flag| match flag {
            Flag("--port", _, DefaultValue::Int(n), _) => Some(i64::from(*n)),
            _ => None,
        })
    });
    n.and_then(|value| u16::try_from(value).ok())
        .ok_or_else(|| Error::Invalid("--port must be between 0 and 65535".into()))
}

impl Installation<'_> {
    /// Build a command without starting it. The host supplies the default
    /// reporting policy after checking CI and opt-outs. The cache resolver
    /// receives the launcher's preference on the first generation only. On
    /// restart it should read the current setting, falling back to the first
    /// value if the settings are temporarily unavailable.
    pub fn prepare(
        &self,
        generation: Generation<'_>,
        telemetry: bool,
        cache: impl FnOnce(Option<&Path>) -> Result<Option<PathBuf>, Error>,
    ) -> Result<Plan, Error> {
        let executable = match self.program {
            Program::Launcher(p) | Program::Server(p) => p,
        };
        if !executable.is_absolute() || !self.root.is_absolute() || !self.cwd.is_absolute() {
            return Err(Error::Invalid(
                "the program, root and launcher working directory must be absolute".into(),
            ));
        }
        let mut argv =
            Vec::<OsString>::with_capacity(RECOMMENDED.len() + generation.forwarded.len() + 6);
        argv.push("--user-dir".into());
        argv.push(join(self.cwd, self.user_dir).into());
        argv.extend(RECOMMENDED.iter().map(OsString::from));
        let extra = argv.len();
        argv.extend_from_slice(generation.forwarded);
        let mut parsed = server_flags::parse(&argv)?;
        let port = port(&parsed)?;
        let selected = parsed
            .path("--user-dir")
            .expect("supervisor supplies --user-dir");
        let profile = profile::resolve(
            cfg!(windows),
            &self.user_dir,
            selected,
            |p| Ok::<_, Error>(drive_relative(p)),
            Ok,
        )?;
        let profile = match profile {
            Profile::Served(p) => join(self.root, p),
            Profile::DriveRelative(path) => return Err(Error::Invalid(format!(
                "--user-dir {}: a folder relative to a drive's current folder; give the full path",
                path.display()
            ))),
        };
        let initial = argv.len();
        if publication::refresh_cache(false, parsed.path("--cache-dir").is_some()) {
            let preference = if generation.first {
                generation.options.cache_dir.as_deref()
            } else {
                None
            };
            if let Some(path) = cache(preference)?.filter(|p| !p.as_os_str().is_empty()) {
                argv.splice(extra..extra, [OsString::from("--cache-dir"), path.into()]);
            }
        }
        if profile::append_telemetry(
            telemetry,
            parsed.boolean("--offline") == Some(true),
            parsed.text("--telemetry").is_some(),
        ) {
            argv.extend(["--telemetry".into(), "on".into()]);
        }
        if argv.len() != initial {
            // Validate the exact outgoing argv, including any host-provided
            // cache value. Empty explicit strings must remain distinguishable.
            parsed = server_flags::parse(&argv)?;
        }
        let mut command = Command::new(executable);
        if matches!(self.program, Program::Launcher(_)) {
            command.arg("--server");
        }
        command.args(argv).current_dir(self.root);
        Ok(Plan {
            profile,
            parsed,
            port,
            command,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::entry::Options;
    fn prepare(
        options: &Options,
        first: bool,
        bundled: bool,
        cache: impl FnOnce(Option<&Path>) -> Result<Option<PathBuf>, Error>,
    ) -> Result<Plan, Error> {
        let cwd = std::env::current_dir().unwrap();
        let exe = cwd.join("server program");
        let root = cwd.join("app");
        let host = Installation {
            cwd: &cwd,
            root: &root,
            user_dir: Path::new("user/../profile"),
            program: if bundled {
                Program::Launcher(&exe)
            } else {
                Program::Server(&exe)
            },
        };
        host.prepare(
            Generation {
                options,
                first,
                forwarded: &options.extra,
            },
            true,
            cache,
        )
    }
    fn options(args: &[&str]) -> Options {
        Options {
            cache_dir: Some("chosen".into()),
            extra: args.iter().map(Into::into).collect(),
            ..Default::default()
        }
    }
    #[test]
    fn launcher_keeps_separate_profile_and_raw_override() {
        let opts = options(&[
            "--user=relative/../world",
            "--port",
            "0",
            "--off",
            "--trees=off",
            "--cache-d=",
        ]);
        let plan = prepare(&opts, true, true, |_| panic!()).unwrap();
        let cwd = std::env::current_dir().unwrap();
        let root = cwd.join("app");
        assert_eq!(
            plan.profile.as_os_str(),
            root.join("relative/../world").as_os_str()
        );
        assert_eq!(plan.port, 0);
        assert_eq!(plan.parsed.text("--telemetry"), None);
        assert_eq!(plan.parsed.text("--trees"), Some("off"));
        assert_eq!(plan.parsed.path("--cache-dir"), Some(Path::new("")));
        assert_eq!(plan.command.get_current_dir(), Some(root.as_path()));
        assert_eq!(plan.command.get_program(), cwd.join("server program"));
        let argv: Vec<OsString> = plan.command.get_args().map(Into::into).collect();
        assert_eq!(argv[0], "--server");
        assert_eq!(argv[2], cwd.join("user/../profile").as_os_str());
        assert!(argv.ends_with(&opts.extra));
        assert_eq!(server_flags::parse(&argv[1..]).unwrap(), plan.parsed);
    }
    #[test]
    fn refresh_cache_without_reapplying_first_choice() {
        let opts = options(&[]);
        for first in [true, false] {
            let plan = prepare(&opts, first, false, |preference| {
                assert_eq!(preference, first.then_some(Path::new("chosen")));
                Ok(Some(if first { "first" } else { "current" }.into()))
            })
            .unwrap();
            assert_eq!(plan.command.get_args().next().unwrap(), "--user-dir");
            assert_eq!(plan.parsed.text("--telemetry"), Some("on"));
            assert_eq!(
                plan.parsed.path("--cache-dir"),
                Some(Path::new(if first { "first" } else { "current" }))
            );
            assert_eq!(plan.port, 47613);
        }
    }
    #[test]
    fn explicit_telemetry_and_early_refusals() {
        let opts = options(&["--tele=off"]);
        let plan = prepare(&opts, true, true, |_| Ok(None)).unwrap();
        assert_eq!(plan.parsed.text("--telemetry"), Some("off"));
        for bad in [
            "--help",
            "--port=-1",
            "--port=65536",
            "--bad",
            "--cache-dir=D:relative",
            "--server",
        ] {
            assert!(prepare(&options(&[bad]), true, true, |_| panic!()).is_err());
        }
    }
}
