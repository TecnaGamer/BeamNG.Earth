//! Source-only native entry point. Package wiring stays with the existing
//! launcher until the process, server and installation hosts are ready.
#[cfg(feature = "cached-world")]
mod cached_world;

use earth_launcher::{
    app_settings::{self, AppSettings},
    entry::{self, Request},
    help, player, server_env,
};
use earth_world::{
    server_flags::{self, Error},
    startup::Settings,
};
use std::{
    env,
    ffi::OsStr,
    io::{self, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};

fn display(text: &str) -> ExitCode {
    match io::stdout().write_all(text.as_bytes()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) if e.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(_) => ExitCode::FAILURE,
    }
}

fn server_message(error: Error, columns: usize, square: u32, forwarded: bool) -> ExitCode {
    use server_flags::help::{help, usage};
    match error {
        Error::Help => display(&help("earthd", columns, square)),
        Error::Invalid(message) => {
            let text = format!(
                "{}earthd: error: {message}\n",
                usage("earthd", columns, square)
            );
            // The interactive supervisor prints a refusal to its console.
            // A direct server invocation uses the parser's error stream.
            if forwarded {
                let _ = display(&text);
            } else {
                let _ = io::stderr().write_all(text.as_bytes());
            }
            ExitCode::from(2)
        }
    }
}

fn main() -> ExitCode {
    let mut argv = env::args_os();
    let exe = argv.next().unwrap_or_default();
    let program = Path::new(&exe)
        .file_name()
        .unwrap_or(OsStr::new("earth-launcher"))
        .to_string_lossy();
    let columns = env::var("COLUMNS")
        .ok()
        .and_then(|v| v.parse().ok())
        .filter(|n| *n > 0)
        .unwrap_or(80);
    let route = match entry::parse(argv) {
        Ok(Request::Help) => return display(&help::help(&program, columns)),
        Err(message) => {
            let _ = writeln!(
                io::stderr(),
                "{}{program}: error: {message}",
                help::usage(&program, columns)
            );
            return ExitCode::from(2);
        }
        Ok(Request::Session(options)) => {
            // As in the installation preflight, use the lightweight grid
            // before applying game-specific settings or creating files.
            let _parsed = match server_flags::parse(options.forwarded()) {
                Ok(parsed) => parsed,
                Err(error) => return server_message(error, columns, 1, true),
            };
            #[cfg(feature = "cached-world")]
            let direct = cfg!(feature = "bundled-mod")
                && !options.no_game
                && options.launch == Some("direct")
                && _parsed.boolean("--offline") == Some(true);
            #[cfg(feature = "cached-world")]
            if direct
                || options.no_game
                    && (options.keep_mod
                        || (cfg!(feature = "bundled-mod")
                            && _parsed.boolean("--offline") == Some(true)))
            {
                return match cached_world::manual::run(&options, &_parsed) {
                    Ok(()) => ExitCode::SUCCESS,
                    Err(e) => {
                        eprintln!("{program}: offline session: {e}");
                        ExitCode::FAILURE
                    }
                };
            }
            "game sessions"
        }
        Ok(Request::Server(args)) => {
            let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
                .map(PathBuf::from)
                .unwrap_or_default();
            let app = app_settings::data_dir(
                &home,
                env::var_os("LOCALAPPDATA").as_deref(),
                cfg!(windows),
            )
            .map(|dir| AppSettings::read(&dir))
            .unwrap_or_default();
            let mut vars = server_env::environment(env::vars_os());
            let settings = Settings::read(&home, app.cache_dir(), |key| {
                vars.get(OsStr::new(key)).cloned()
            });
            let plan = match settings.resolve(&args) {
                Ok(plan) => plan,
                Err(error) => return server_message(error, columns, settings.square(), false),
            };
            let _performance = player::prepare(&plan, &mut vars);
            #[cfg(feature = "cached-world")]
            if env::var_os("BNGE_PINNED_DEM").is_some()
                || env::var_os(earth_world_host::jobs::PROGRAM).is_some()
                || cached_world::elevation::asked(|key| env::var_os(key))
                || cached_world::validate(&plan).is_ok()
            {
                return match cached_world::run(&plan, &_performance, vars) {
                    Ok(()) => ExitCode::SUCCESS,
                    Err(e) => {
                        eprintln!("{program}: ERROR cached world: {e}");
                        ExitCode::FAILURE
                    }
                };
            }
            "the world server"
        }
        #[cfg(feature = "bundled-mod")]
        Ok(Request::StageMod(profile)) => {
            return match cached_world::manual::stage_child(&profile) {
                Ok(()) => ExitCode::SUCCESS,
                Err(e) => {
                    eprintln!("{program}: mod preparation: {e}");
                    ExitCode::FAILURE
                }
            };
        }
        Ok(Request::Worker(_)) => "worker processes",
        Ok(Request::Addon(_)) => "add-ons",
        Ok(Request::CheckNumpy) => "the packaged NumPy check",
    };
    let _ = writeln!(
        io::stderr(),
        "{program}: this source build cannot run {route} yet. Use --help to see the options."
    );
    ExitCode::FAILURE
}
