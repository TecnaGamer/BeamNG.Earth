//! Manual sessions with an already installed game adapter. Keep all
//! installation changes, updates and game launch out of this offline path.
use super::{invalid, platform::Shutdown};
use earth_launcher::{
    app_settings::{self, AppSettings},
    command::{Installation, Plan, Program},
    entry::Options,
    monitor,
    server_env::Inputs,
    service::{self, Config, Event, Generation, Host, Outcome},
};
use earth_world::{server_flags::Error, startup::Settings};
use std::{
    env, fs,
    io::{self, Write},
    path::Path,
    process::{Child, Command, Stdio},
};

struct Manual<'a> {
    install: Installation<'a>,
    first: Option<(Plan, AppSettings)>,
    home: &'a Path,
    app: &'a Path,
    shutdown: Shutdown,
    port: u16,
}

fn invalid_option(err: Error) -> io::Error {
    match err {
        Error::Help => invalid("request server help with --server --help"),
        Error::Invalid(message) => invalid(&message),
    }
}

impl Host for Manual<'_> {
    fn prepare(&mut self, generation: Generation<'_>) -> io::Result<Command> {
        let (plan, saved) = if let Some(initial) = self.first.take() {
            initial
        } else {
            let saved = AppSettings::read(self.app);
            let plan = self
                .install
                .prepare(generation, false, |_| {
                    Ok(saved.cache_dir().map(Path::to_owned))
                })
                .map_err(invalid_option)?;
            (plan, saved)
        };
        let cache = saved.cache_dir();
        let snapshot = plan.snapshot();
        let mut command = plan.into_command(
            env::vars_os(),
            Inputs {
                settings: snapshot.settings(),
                ..Default::default()
            },
            |selected| Ok(selected.or(cache).unwrap_or(self.app).into()),
            // Keep the installed mod intact. This mode produces only terrain.
            |_| Ok(()),
        )?;
        // Resolve the child's actual grid and filters before rotating logs.
        let args = command
            .get_args()
            .skip(1)
            .map(|arg| arg.to_owned())
            .collect::<Vec<_>>();
        let settings = Settings::read(self.home, cache, |key| {
            command
                .get_envs()
                .find(|(name, _)| *name == key)
                .and_then(|(_, v)| v.map(|s| s.to_owned()))
        });
        let resolved = settings.resolve(&args).map_err(invalid_option)?;
        super::validate(&resolved)?;
        command.stdin(Stdio::null());
        Ok(command)
    }

    fn notify(&mut self, event: Event<'_>) -> io::Result<()> {
        if let Event::Phase(text) = event {
            writeln!(io::stderr().lock(), "{text}")?;
        }
        Ok(())
    }
    fn ready(&mut self, tail: &[u8]) -> io::Result<()> {
        let line = tail
            .split(|&b| matches!(b, b'\r' | b'\n'))
            .find(|line| monitor::listening(line, i64::from(self.port)))
            .ok_or_else(|| invalid("missing ready line"))?;
        let mut out = io::stdout().lock();
        out.write_all(line)?;
        out.write_all(b"\n")?;
        out.flush()
    }
    fn cancelled(&self) -> bool {
        self.shutdown.requested()
    }
    fn request_stop(&mut self, child: &mut Child) -> io::Result<bool> {
        request_stop(child)
    }
}

#[cfg(unix)]
fn request_stop(child: &Child) -> io::Result<bool> {
    let pid = i32::try_from(child.id()).map_err(|_| invalid("invalid child PID"))?;
    // SAFETY: The supervisor owns the unreaped child. Never signal a group.
    Ok(pid > 0 && unsafe { libc::kill(pid, libc::SIGTERM) } == 0)
}

#[cfg(windows)]
fn request_stop(child: &Child) -> io::Result<bool> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn OpenEventW(access: u32, inherit: i32, name: *const u16) -> RawHandle;
        fn SetEvent(event: RawHandle) -> i32;
    }
    let name: Vec<_> = format!(r"Local\BeamNGEarth-stop-{}", child.id())
        .encode_utf16()
        .chain([0])
        .collect();
    // SAFETY: Borrow a terminated UTF-16 name. Own the event handle for
    // the SetEvent call and automatically close it on all return paths.
    unsafe {
        let handle = OpenEventW(0x0002, 0, name.as_ptr());
        if handle.is_null() {
            return Ok(false);
        }
        let event = OwnedHandle::from_raw_handle(handle);
        Ok(SetEvent(event.as_raw_handle()) != 0)
    }
}

pub(crate) fn run(options: &Options, parsed: &earth_world::server_flags::Parsed) -> io::Result<()> {
    if options.clear_cache
        || options.cache_dir.is_some()
        || options.choose_game
        || options.game_dir.is_some()
        || options.beammp_launcher.is_some()
        || options.launch.is_some()
        || options.language.is_some()
    {
        return Err(invalid("offline manual mode leaves preferences and files intact. Pass --cache-dir after -- for this session"));
    }
    let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
        .map(std::path::PathBuf::from)
        .unwrap_or_default();
    let app = app_settings::data_dir(&home, env::var_os("LOCALAPPDATA").as_deref(), cfg!(windows))
        .filter(|path| path.is_absolute())
        .ok_or_else(|| invalid("missing app data directory"))?;
    let saved = AppSettings::read(&app);
    let cwd = env::current_dir()?;
    let exe = env::current_exe()?;
    let user = parsed
        .path("--user-dir")
        .or(options.user_dir.as_deref())
        .or_else(|| saved.user_dir())
        .filter(|p| !p.as_os_str().is_empty())
        .ok_or_else(|| invalid("choose a game profile with --user-dir"))?
        .to_owned();
    let install = Installation {
        program: Program::Launcher(&exe),
        root: &cwd,
        cwd: &cwd,
        user_dir: &user,
    };
    let first = install
        .prepare(
            Generation {
                options,
                first: true,
                forwarded: options.forwarded(),
            },
            false,
            |_| Ok(saved.cache_dir().map(Path::to_owned)),
        )
        .map_err(invalid_option)?;
    if !first.profile.is_dir() {
        return Err(invalid("--user-dir must name the existing game profile"));
    }
    if first.parsed.boolean("--offline") != Some(true) {
        return Err(invalid("manual cached terrain requires --offline"));
    }
    let port = first.port;
    let mut host = Manual {
        first: Some((first, saved)),
        install,
        home: &home,
        app: &app,
        shutdown: Shutdown::install()?,
        port,
    };
    let logs = app.join("logs");
    fs::create_dir_all(&logs)?;
    // Two manual launches must not rotate the same live server log.
    let lock = fs::File::options()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(logs.join("cached-server.lock"))?;
    lock.try_lock()
        .map_err(|e| io::Error::other(format!("cannot lock cached server log: {e}")))?;
    let config = Config::new(logs.join("cached-server.log"), port);
    match service::run(options, &config, &mut host)? {
        Outcome::Cancelled => Ok(()),
        Outcome::Exited(status) if status.success() => Ok(()),
        Outcome::Exited(status) => Err(io::Error::other(format!("server exited with {status}"))),
        Outcome::StartupFailed(message) => Err(io::Error::other(message)),
        Outcome::RestartLimit => Err(io::Error::other("server restart limit reached")),
    }
}
