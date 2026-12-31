//! Offline sessions. With bundled-mod the launcher prepares the
//! installed copy from its own bundle unless --keep-mod was selected.
mod status;
use super::{invalid, platform::Shutdown, preference::Change};
use earth_launcher::{
    app_settings::{self, AppSettings},
    catalogs::Catalog,
    command::{Installation, Plan, Program},
    entry::Options,
    gpu, monitor,
    server_env::Inputs,
    service::{self, Config, Event, Generation, Host, Outcome},
};
use earth_world::{server_flags::Error, startup::Settings};
use status::Status;
use std::{
    env, fs,
    io::{self, Write},
    path::Path,
    process::{Child, Command, Stdio},
};

struct Manual<'a> {
    install: Installation<'a>,
    graphics: gpu::Variables,
    first: Option<(Plan, AppSettings)>,
    preference: Change,
    home: &'a Path,
    app: &'a Path,
    status: Status,
    shutdown: Shutdown,
    port: u16,
    #[cfg(feature = "bundled-mod")]
    game: Option<super::direct::Game>,
}

fn invalid_option(err: Error) -> io::Error {
    match err {
        Error::Help => invalid("request server help with --server --help"),
        Error::Invalid(message) => invalid(&message),
    }
}

impl Host for Manual<'_> {
    fn prepare(&mut self, generation: Generation<'_>) -> io::Result<Command> {
        let first = generation.first;
        #[cfg(feature = "bundled-mod")]
        let install = first && !generation.options.keep_mod;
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
        let cache = self.preference.selected(saved.cache_dir());
        let snapshot = plan.snapshot();
        #[cfg(feature = "bundled-mod")]
        let running = (install || self.game.is_some())
            .then(super::presence::running)
            .flatten();
        #[cfg(feature = "bundled-mod")]
        if self.game.is_some() && first && running != Some(false) {
            return Err(invalid("cannot confirm that BeamNG.drive is closed"));
        }
        let mut command = plan.into_command(
            env::vars_os().chain(self.graphics.iter().map(|&(k, v)| (k.into(), v.into()))),
            Inputs {
                settings: snapshot.settings(),
                #[cfg(feature = "bundled-mod")]
                running,
                #[cfg(feature = "bundled-mod")]
                game: self.game.as_ref().map(|g| g.root()),
                ..Default::default()
            },
            |selected| Ok(selected.or(cache).unwrap_or(self.app).into()),
            // Validate the effective child settings before changing the game profile.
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
        if first {
            self.preference.commit(self.app)?;
            self.preference = Change::Keep;
        }
        #[cfg(feature = "bundled-mod")]
        if install && !self.cancelled() {
            prepare_mod(&command, &resolved, &self.shutdown)?;
        }
        command.stdin(Stdio::null());
        Ok(command)
    }

    fn notify(&mut self, event: Event<'_>) -> io::Result<()> {
        self.status.notify(&mut io::stderr().lock(), event);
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
        out.flush()?;
        drop(out);
        self.notify(Event::Ready)?;
        #[cfg(feature = "bundled-mod")]
        if let Some(game) = &mut self.game {
            if !self.shutdown.requested() {
                game.start(self.graphics)?;
            }
        }
        Ok(())
    }
    #[cfg(feature = "bundled-mod")]
    fn direct_session(&self) -> bool {
        self.game.is_some()
    }
    #[cfg(feature = "bundled-mod")]
    fn game_finished(&mut self) -> io::Result<bool> {
        match &mut self.game {
            Some(game) => game.finished(),
            None => Ok(false),
        }
    }
    fn cancelled(&self) -> bool {
        self.shutdown.requested()
    }
    fn request_stop(&mut self, child: &mut Child) -> io::Result<bool> {
        self.status.stopping(&mut io::stderr().lock());
        request_stop(child)
    }
}

#[cfg(feature = "bundled-mod")]
fn prepare_mod(
    command: &Command,
    resolved: &earth_world::startup::Plan,
    shutdown: &Shutdown,
) -> io::Result<()> {
    use earth_world::server_flags::Value;
    let Some(Value::Path(profile)) = resolved.get("--user-dir") else {
        return Err(invalid("--user-dir"));
    };
    let Some(Value::Path(cache)) = resolved.get("--cache-dir") else {
        return Err(invalid("--cache-dir"));
    };
    if !profile.is_dir() {
        return Err(invalid("--user-dir must name the existing game profile"));
    }
    let vars = command
        .get_envs()
        .filter_map(|(k, v)| Some((k, v?)))
        .collect::<std::collections::HashMap<_, _>>();
    super::layout::Layout::resolve(cache, |key| {
        vars.get(std::ffi::OsStr::new(key))
            .map(|v| v.to_os_string())
    })?;
    // The installer owns the large codec allocations. Reap it before
    // spawning the server so the supervisor retains no image buffers or
    // free allocator arenas while the game runs.
    let mut installer = Command::new(command.get_program())
        .arg("--stage-bundled-mod")
        .arg(std::path::absolute(profile)?)
        .env_clear()
        .envs(vars)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .spawn()?;
    // Forward cancellation cooperatively. Killing the helper between
    // activation renames could strand the only live copy in the backup.
    let mut delay = 2;
    let mut sent = false;
    let status = loop {
        if let Some(status) = installer.try_wait()? {
            break status;
        }
        if !sent && shutdown.requested() {
            sent = request_stop(&installer).unwrap_or(false);
        }
        std::thread::sleep(std::time::Duration::from_millis(delay));
        delay = (delay * 2).min(25);
    };
    if shutdown.requested() {
        return Ok(());
    }
    if !status.success() {
        return Err(io::Error::other(format!(
            "Mod preparation exited with {status}"
        )));
    }
    Ok(())
}

#[cfg(feature = "bundled-mod")]
pub(crate) fn stage_child(profile: &Path) -> io::Result<()> {
    if !profile.is_absolute()
        || !profile.is_dir()
        || env::var("BNGEARTH_PARENT")
            .ok()
            .and_then(|s| s.parse::<u32>().ok())
            .is_none_or(|id| id == 0)
    {
        return Err(invalid(
            "mod preparation requires a supervisor and an absolute profile",
        ));
    }
    let shutdown = Shutdown::install()?;
    if shutdown.requested() {
        return Err(invalid("supervisor unavailable"));
    }
    let running = super::presence::running();
    // Neither the working directory nor server environment overrides choose
    // the package. Use the resolved executable that will run the child.
    #[cfg(all(feature = "embedded-mod", windows))]
    let assets = super::embedded::extract(&env::current_exe()?, &profile.join("temp"), || {
        shutdown.requested()
    })?;
    #[cfg(all(feature = "embedded-mod", windows))]
    let bundle = assets.path().to_owned();
    #[cfg(not(all(feature = "embedded-mod", windows)))]
    let bundle = env::current_exe()?
        .parent()
        .ok_or_else(|| invalid("missing launcher directory"))?
        .join("mod");
    for name in [
        "beamng_earth/scripts/beamng_earth/modScript.lua",
        "beamng_earth/levels/beamng_earth/info.json",
        "texture_sources/textures.json",
    ] {
        if !bundle
            .join(name)
            .metadata()
            .is_ok_and(|m| m.is_file() && m.len() > 0)
        {
            return Err(invalid(&format!(
                "missing bundled mod file {}. Use --keep-mod for a preinstalled adapter",
                bundle.join(name).display()
            )));
        }
    }
    let frozen = env::vars_os()
        .filter_map(|(k, v)| Some((k.to_str()?.to_owned(), v.to_str()?.to_owned())))
        .collect();
    let status = earth_texdds::install_while(
        &bundle,
        profile,
        running.unwrap_or(true),
        &frozen,
        Default::default(),
        || !shutdown.requested(),
    )?;
    eprintln!("Mod: {}", status.status);
    if status.packed_copy {
        eprintln!("A packed copy of BeamNG.Earth is also installed.");
    }
    if status.settings_changed {
        eprintln!("Re-enabled mods after a game update.");
    }
    if running != Some(false) && earth_launcher::session::changed(status.status) {
        eprintln!("Restart BeamNG.drive to load the updated mod if the game is already running.");
    }
    Ok(())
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
        || options.choose_game
        || (options.no_game && options.game_dir.is_some())
        || options.beammp_launcher.is_some()
        || (options.no_game && options.launch.is_some())
    {
        return Err(invalid("offline manual mode cannot change launch preferences or clear the cache. Pass --cache-dir after -- for this session"));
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
    let mut preference = Change::Keep;
    let first = install
        .prepare(
            Generation {
                options,
                first: true,
                forwarded: options.forwarded(),
            },
            false,
            |given| {
                if let Some(raw) = given {
                    preference = Change::parse(raw, &home, &cwd)
                        .map_err(|err| Error::Invalid(format!("--cache-dir: {err}")))?;
                }
                Ok(preference.selected(saved.cache_dir()).map(Path::to_owned))
            },
        )
        .map_err(invalid_option)?;
    if !first.profile.is_dir() {
        return Err(invalid("--user-dir must name the existing game profile"));
    }
    if first.parsed.boolean("--offline") != Some(true) {
        return Err(invalid("manual cached terrain requires --offline"));
    }
    // Both children inherit the same choice, even across server restarts.
    // The offline host does not read Steam launch options.
    let (graphics, note) = if cfg!(target_os = "linux") {
        gpu::session(
            options.gpu,
            |key| env::var_os(key).is_some_and(|v| !v.is_empty()),
            || gpu::scan(Path::new("/sys/class/drm")),
        )
    } else {
        (gpu::Variables::default(), String::new())
    };
    let port = first.port;
    let status = Status::new(
        Catalog::manual(options, || saved.user_dir()),
        options.no_game,
    );
    let mut host = Manual {
        status,
        #[cfg(feature = "bundled-mod")]
        game: if options.no_game {
            None
        } else {
            Some(super::direct::Game::prepare(
                options,
                &home,
                &first.profile,
                port,
            )?)
        },
        first: Some((first, saved)),
        preference,
        install,
        graphics,
        home: &home,
        app: &app,
        shutdown: Shutdown::install()?,
        port,
    };
    // Process an explicit player request once, after validating the
    // session. Never forward it or grant again on a server restart.
    if let Some(message) = super::grant::apply(
        options.allow_addon.as_deref(),
        &app,
        std::process::id(),
        super::platform::local_date,
    ) {
        // Stdout is the supervisor's ready line.
        let _ = writeln!(io::stderr().lock(), "{message}");
    }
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
    if !note.is_empty() {
        eprintln!("  {:<14}{note}", "GPU");
    }
    let config = Config::new(logs.join("cached-server.log"), port);
    host.status.starting(&mut io::stderr().lock());
    match service::run(options, &config, &mut host)? {
        Outcome::Cancelled => Ok(()),
        Outcome::Exited(status) if status.success() => Ok(()),
        Outcome::Exited(status) => Err(io::Error::other(format!("server exited with {status}"))),
        Outcome::StartupFailed(message) => Err(io::Error::other(message)),
        Outcome::RestartLimit => Err(io::Error::other("server restart limit reached")),
    }
}
