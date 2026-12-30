//! Direct launch from an explicitly selected, trusted game installation.
//! Only the server is owned by the supervisor. Never kill a player's game.
use super::{invalid, presence};
use earth_launcher::{
    arguments::Native,
    entry::Options,
    game_install,
    game_lifecycle::{Action, Timing, Watch},
    startup::{self, Preflight},
    steam_runtime,
};
use earth_world::server_flags::lexical::decimal_digits;
use std::{
    env,
    ffi::OsString,
    fs, io,
    path::{Path, PathBuf},
    process::{Child, Command},
    time::Instant,
};

const EARLY: f64 = 20.;
const PORT: u16 = 47613; // beamngEarth/net.lua

pub(super) struct Game {
    root: PathBuf,
    profile: PathBuf,
    command: Command,
    started: Option<Instant>,
    process: Option<Child>,
    watch: Watch,
    next_scan: f64,
}

fn arguments(
    exe: PathBuf,
    profile: &Path,
    gfx: &str,
    windows: bool,
    runtime: Option<PathBuf>,
) -> io::Result<Vec<OsString>> {
    let base = game_install::user_base(profile, |s| {
        !s.is_empty() && decimal_digits(s).bytes().all(|b| b.is_ascii_digit())
    });
    let direct = |args| Ok(game_install::direct_args(Some(base.into_os_string()), args));
    if windows {
        let mut result = vec![exe.into_os_string()];
        let mut args = Vec::new();
        if !gfx.is_empty() {
            args.push("-gfx".into());
            args.push(if gfx == "dx12" { "d3d12" } else { gfx }.into());
        }
        result.extend(direct(args)?);
        Ok(result)
    } else {
        Native {
            program: exe.into_os_string(),
            runtime: runtime.map(Into::into),
            shader_flag: "-noLoadShaderCache".into(),
            user: None,
        }
        .assemble([], [], [], OsString::from, Some(direct))
    }
}

#[cfg(unix)]
fn preload(raw: &std::ffi::OsStr) -> OsString {
    use std::os::unix::ffi::{OsStrExt, OsStringExt};
    let mut out = Vec::new();
    for part in raw
        .as_bytes()
        .split(|b| *b == b':' || b.is_ascii_whitespace())
    {
        let mut entry = part;
        while matches!(entry.first(), Some(b'"' | b'\'')) {
            entry = &entry[1..];
        }
        while matches!(entry.last(), Some(b'"' | b'\'')) {
            entry = &entry[..entry.len() - 1];
        }
        if entry.is_empty()
            || entry.rsplit(|&b| b == b'/').next() == Some(b"libbngearth_gcpatch.so")
        {
            continue;
        }
        if !out.is_empty() {
            out.push(b':');
        }
        out.extend(entry);
    }
    OsString::from_vec(out)
}

#[cfg(unix)]
fn linux(cmd: &mut Command) {
    use std::{os::unix::process::CommandExt, process::Stdio};
    for key in [
        "SteamAppId",
        "SteamGameId",
        "SteamOverlayGameId",
        "APPDIR",
        "APPIMAGE",
        "ARGV0",
        "OWD",
        "LD_LIBRARY_PATH_ORIG",
    ] {
        cmd.env_remove(key);
    }
    if env::var_os("APPIMAGE").is_some() {
        if let Some(orig) = env::var_os("LD_LIBRARY_PATH_ORIG") {
            cmd.env("LD_LIBRARY_PATH", orig);
        } else {
            cmd.env_remove("LD_LIBRARY_PATH");
        }
    }
    if let Some(raw) = env::var_os("LD_PRELOAD") {
        let clean = preload(&raw);
        if clean.is_empty() {
            cmd.env_remove("LD_PRELOAD");
        } else {
            cmd.env("LD_PRELOAD", clean);
        }
    }
    cmd.stdout(Stdio::null()).stderr(Stdio::null());
    // SAFETY: setsid is async-signal-safe. Do not allocate or acquire locks here.
    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() < 0 {
                Err(io::Error::last_os_error())
            } else {
                Ok(())
            }
        });
    }
}

fn executable(path: &Path) -> io::Result<bool> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        Ok(path.metadata()?.permissions().mode() & 0o111 != 0)
    }
    #[cfg(windows)]
    {
        Ok(path.is_file())
    }
}

impl Game {
    pub(super) fn root(&self) -> &Path {
        &self.root
    }

    pub(super) fn prepare(
        options: &Options,
        home: &Path,
        profile: &Path,
        port: u16,
    ) -> io::Result<Self> {
        if options.launch != Some("direct")
            || !options.no_gcpatch
            || !options.no_beammp
            || !options.no_update_check
        {
            return Err(invalid("direct offline sessions require --launch direct --no-gcpatch --no-beammp --no-update-check"));
        }
        if port == 0 {
            return Err(invalid(
                "the game needs a stable nonzero port across server restarts",
            ));
        }
        if options.build == Some("proton")
            || (!cfg!(target_os = "linux") && options.gpu == "discrete")
            || ["BNGE_GAME_ARGS", "BNGE_GAME_WRAPPER"]
                .iter()
                .any(|k| env::var_os(k).is_some_and(|v| !v.is_empty()))
            || steam_runtime::gamescope(|key| Ok::<_, io::Error>(env::var(key).ok()))?
        {
            return Err(invalid("this offline path requires native desktop launch without game arguments or wrappers; --gpu discrete requires Linux"));
        }
        let root = options
            .game_dir
            .as_ref()
            .filter(|p| p.is_absolute())
            .ok_or_else(|| invalid("give an absolute --game-dir for direct launch"))?
            .clone();
        let exe = game_install::executable(&root, cfg!(windows), true);
        match startup::check(
            cfg!(windows),
            root.is_dir(),
            || Ok::<_, io::Error>(exe.is_file() && executable(&exe)?),
            || {
                steam_runtime::sandboxed(&exe, home, |p| match fs::canonicalize(p) {
                    Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(p.to_owned()),
                    other => other,
                })
            },
        )? {
            Preflight::Missing => {
                return Err(invalid(
                    "the selected game executable is missing or not executable",
                ))
            }
            Preflight::Sandboxed => return Err(invalid(startup::SANDBOX_MESSAGE)),
            Preflight::Ready => (),
        }
        // A standalone copy could sit in a shared directory. Only look
        // for Steam's sibling runtime inside a Steam library.
        let library = root
            .parent()
            .filter(|path| path.ends_with("steamapps/common"));
        let runtime = if cfg!(windows) || library.is_none() {
            None
        } else {
            steam_runtime::runtime(&exe, executable)?
        };
        let argv = arguments(exe, profile, options.gfx, cfg!(windows), runtime)?;
        let mut command = Command::new(&argv[0]);
        command.args(&argv[1..]).current_dir(&root);
        // net.lua recognises -bngeport for a second local player.
        if port != PORT {
            command.arg("-bngeport").arg(port.to_string());
        }
        #[cfg(unix)]
        linux(&mut command);
        Ok(Self {
            root,
            profile: profile.to_owned(),
            command,
            started: None,
            process: None,
            watch: Watch::new(
                0.,
                cfg!(windows),
                Timing {
                    start: 180.,
                    gone: if cfg!(windows) { 8. } else { 30. },
                    restart_window: 120.,
                    closed: 5.,
                },
            ),
            next_scan: 0.,
        })
    }

    pub(super) fn start(&mut self, graphics: earth_launcher::gpu::Variables) -> io::Result<()> {
        // Readiness can repeat after a settings restart.
        if self.started.is_some() {
            return Ok(());
        }
        if presence::running() != Some(false) {
            return Err(invalid("cannot confirm that BeamNG.drive is closed"));
        }
        for name in ["beamngearth_gcpatch_on", "beamngearth_clouds_ctl"] {
            let _ = fs::remove_file(self.profile.join("temp").join(name));
        }
        self.process = Some(
            self.command
                .envs(graphics.iter().copied())
                .spawn()
                .map_err(|e| io::Error::new(e.kind(), format!("starting BeamNG.drive: {e}")))?,
        );
        self.started = Some(Instant::now());
        self.watch
            .step(0., true, Some(true), || Ok::<_, io::Error>(false))?;
        Ok(())
    }

    pub(super) fn finished(&mut self) -> io::Result<bool> {
        let Some(start) = self.started else {
            return Ok(false);
        };
        let now = start.elapsed().as_secs_f64();
        if let Some(child) = &mut self.process {
            let Some(status) = child.try_wait()? else {
                return Ok(false);
            };
            self.process = None;
            if now < EARLY {
                return Err(io::Error::other(format!(
                    "BeamNG.drive closed during startup ({status}). Check {}",
                    self.profile.join("beamng.log").display()
                )));
            }
        }
        // Only probe other processes once the original game has exited.
        // Allow the Steam Linux Runtime to replace its process.
        if now < self.next_scan {
            return Ok(false);
        }
        self.next_scan = now + f64::from(self.watch.interval());
        Ok(self.watch.step(now, false, presence::running(), || {
            Ok::<_, io::Error>(false)
        })? == Action::Closed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dev_profile_and_argument_order() {
        for name in ["current", "0.40", "0.39.1", "folder name"] {
            let profile = Path::new("player").join(name);
            let base = if name == "folder name" {
                profile.as_path()
            } else {
                Path::new("player")
            };
            let argv =
                arguments("game".into(), &profile, "vk", false, Some("runtime".into())).unwrap();
            assert_eq!(
                &argv[..7],
                [
                    "runtime",
                    "--verb=waitforexitandrun",
                    "--",
                    "game",
                    "-noLoadShaderCache",
                    "-nosteam",
                    "-userpath"
                ]
            );
            assert_eq!(&argv[7..], [base.as_os_str()]);
            for (gfx, flag) in [("dx11", "dx11"), ("dx12", "d3d12"), ("vk", "vk"), ("", "")] {
                let win = arguments("game.exe".into(), &profile, gfx, true, None).unwrap();
                assert_eq!(&win[..3], ["game.exe", "-nosteam", "-userpath"]);
                assert_eq!(win[3], base);
                if flag.is_empty() {
                    assert_eq!(win.len(), 4);
                } else {
                    assert_eq!(&win[4..], ["-gfx", flag]);
                }
            }
        }
    }

    #[cfg(unix)]
    #[test]
    fn strips_only_patch_from_preload() {
        use std::os::unix::ffi::OsStrExt;
        let input = std::ffi::OsStr::from_bytes(
            b"/one.so '/some/libbngearth_gcpatch.so':/two\xff.so::libbngearth_gcpatch.so",
        );
        assert_eq!(preload(input).as_bytes(), b"/one.so:/two\xff.so");
        assert!(preload("libbngearth_gcpatch.so".as_ref()).is_empty());
    }
}
