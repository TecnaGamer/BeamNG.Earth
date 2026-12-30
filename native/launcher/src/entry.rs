//! Parse launcher requests without opening files, starting processes or
//! importing the server. Preserve OS arguments, including undecodable paths.
use crate::{
    cli::{self, Kind},
    multiplayer,
};
use earth_world::server_flags::lexical::{decimal_digits, numeric, quoted, suffix};
use std::ffi::{OsStr, OsString};
use std::path::PathBuf;

#[derive(Debug, PartialEq)]
pub enum Request {
    Help,
    Session(Box<Options>),
    Server(Vec<OsString>),
    Addon(Vec<OsString>),
    Worker(Vec<OsString>),
    CheckNumpy,
    #[cfg(feature = "bundled-mod")]
    StageMod(PathBuf),
}

#[derive(Debug, PartialEq)]
pub struct Options {
    pub no_game: bool,
    pub no_gcpatch: bool,
    pub keep_mod: bool,
    pub no_beammp: bool,
    pub beammp_wait: f64,
    pub cache_dir: Option<PathBuf>,
    pub clear_cache: bool,
    pub beammp_launcher: Option<PathBuf>,
    #[cfg(feature = "cached-world")]
    pub allow_addon: Option<OsString>,
    pub game_dir: Option<PathBuf>,
    pub choose_game: bool,
    pub launch: Option<&'static str>,
    pub user_dir: Option<PathBuf>,
    pub build: Option<&'static str>,
    pub gfx: &'static str,
    pub gpu: &'static str,
    pub no_terminal: bool,
    pub no_update_check: bool,
    /// Includes the original separator if supplied. Only the server handoff
    /// consumes it, as in the existing launcher.
    pub extra: Vec<OsString>,
    pub language: Option<OsString>,
}

impl Options {
    /// The launcher consumes one separator. Leave any additional separators
    /// to the server parser, exactly as they were supplied.
    pub fn forwarded(&self) -> &[OsString] {
        match self.extra.as_slice() {
            [first, rest @ ..] if first == "--" => rest,
            all => all,
        }
    }
}

impl Default for Options {
    fn default() -> Self {
        Self {
            no_game: false,
            no_gcpatch: false,
            keep_mod: false,
            no_beammp: false,
            beammp_wait: 30.,
            cache_dir: None,
            clear_cache: false,
            beammp_launcher: None,
            #[cfg(feature = "cached-world")]
            allow_addon: None,
            game_dir: None,
            choose_game: false,
            launch: None,
            user_dir: None,
            build: None,
            gfx: "",
            gpu: "auto",
            no_terminal: false,
            no_update_check: false,
            extra: Vec::new(),
            language: None,
        }
    }
}

fn option_like(arg: &OsStr) -> bool {
    let bytes = arg.as_encoded_bytes();
    if bytes.len() < 2 || bytes[0] != b'-' {
        return false;
    }
    if bytes.contains(&b' ') {
        // A quoted inline value can contain spaces. Unknown text containing
        // a space is a positional argument in the packaged parser.
        if bytes.starts_with(b"-h") {
            return true;
        }
        let text = arg.to_string_lossy();
        let Some((name, _)) = text.split_once('=') else {
            return false;
        };
        return name.starts_with("--")
            && ("--help".starts_with(name)
                || cli::arguments().any(|(key, _, _)| key.starts_with(name)));
    }
    if bytes[1] == b'-' {
        return true;
    }
    let Some(text) = arg.to_str() else {
        return true;
    };
    let normalized = decimal_digits(&text[1..]);
    let mut digits = normalized.as_bytes().split(|&b| b == b'.');
    let whole = digits.next().unwrap_or_default();
    let fraction = digits.next();
    let number = whole.iter().all(u8::is_ascii_digit)
        && fraction.is_none_or(|f| !f.is_empty() && f.iter().all(u8::is_ascii_digit))
        && digits.next().is_none();
    !number
}

fn choice(
    flag: &str,
    value: &OsStr,
    choices: &'static [&'static str],
) -> Result<&'static str, String> {
    choices
        .iter()
        .copied()
        .find(|&word| value == word)
        .ok_or_else(|| {
            format!(
                "argument {flag}: invalid choice: {} (choose from {})",
                quoted(value),
                choices.join(", ")
            )
        })
}

fn wait_seconds(value: &OsStr) -> Option<f64> {
    let seconds = numeric(value.to_str()?)?.parse().ok()?;
    multiplayer::valid_wait(seconds).then_some(seconds)
}

fn resolve(name: &str, full: &str) -> Result<Option<(&'static str, &'static Kind)>, String> {
    if !name.starts_with("--") {
        return Ok(None);
    }
    let mut matches = cli::arguments().filter(|(key, _, _)| key.starts_with(name));
    let Some((first, kind, _)) = matches.next() else {
        return Ok(None);
    };
    if let Some((second, _, _)) = matches.next() {
        let mut names = Vec::new();
        if name == "--" {
            names.push("--help");
        }
        names.extend([*first, *second]);
        names.extend(matches.map(|(key, _, _)| *key));
        return Err(format!(
            "ambiguous option: {full} could match {}",
            names.join(", ")
        ));
    }
    Ok(Some((*first, kind)))
}

/// Parse the argument tail (excluding argv[0]). A child mode in first
/// position owns its entire tail, even when it contains launcher flags.
pub fn parse(args: impl IntoIterator<Item = OsString>) -> Result<Request, String> {
    let mut args = args.into_iter().peekable();
    if let Some(first) = args.peek() {
        #[cfg(feature = "bundled-mod")]
        if first == "--stage-bundled-mod" {
            args.next();
            if let (Some(path), None) = (args.next(), args.next()) {
                return Ok(Request::StageMod(path.into()));
            }
            return Err("mod preparation requires one profile".into());
        }
        if first == "--server" {
            return Ok(Request::Server(args.skip(1).collect()));
        }
        if first == "--multiprocessing-fork" {
            return Ok(Request::Worker(args.skip(1).collect()));
        }
        if first == "--check-numpy" {
            return Ok(Request::CheckNumpy);
        }
        if first == "--run-addon" {
            args.next();
            if args.peek().is_some() {
                return Ok(Request::Addon(args.collect()));
            }
            return Err("unrecognized arguments: --run-addon".into());
        }
    }
    let mut config = Options::default();
    let mut unknown = Vec::new();
    while let Some(arg) = args.next() {
        if arg == "--" || !option_like(&arg) {
            config.extra.push(arg);
            config.extra.extend(args);
            break;
        }
        let text = arg.to_string_lossy();
        let (name, explicit) = text
            .split_once('=')
            .map_or((text.as_ref(), None), |(key, _)| (key, Some(key.len() + 1)));
        if (name.starts_with("--h") && "--help".starts_with(name)) || name.starts_with("-h") {
            if let Some(value) = explicit
                .filter(|_| name == "-h" || name.starts_with("--"))
                .map(|i| suffix(&arg, i))
                .or_else(|| name.starts_with("-h-").then(|| suffix(&arg, 2)))
            {
                return Err(format!(
                    "argument -h/--help: ignored explicit argument {}",
                    quoted(&value)
                ));
            }
            return Ok(Request::Help);
        }
        let Some((flag, kind)) = resolve(name, &text)? else {
            unknown.push(text.into_owned());
            continue;
        };
        if matches!(kind, Kind::Switch | Kind::Build(_)) {
            if let Some(i) = explicit {
                return Err(format!(
                    "argument {flag}: ignored explicit argument {}",
                    quoted(&suffix(&arg, i))
                ));
            }
            match flag {
                "--no-game" => config.no_game = true,
                "--no-gcpatch" => config.no_gcpatch = true,
                "--keep-mod" => config.keep_mod = true,
                "--no-beammp" => config.no_beammp = true,
                "--clear-cache" => config.clear_cache = true,
                "--choose-game" => config.choose_game = true,
                "--no-terminal" => config.no_terminal = true,
                "--no-update-check" => config.no_update_check = true,
                _ => {
                    if let Kind::Build(name) = kind {
                        config.build = Some(name)
                    } else {
                        return Err(format!("unsupported switch: {flag}"));
                    }
                }
            }
            continue;
        }
        let value = if let Some(i) = explicit {
            suffix(&arg, i)
        } else {
            args.next_if(|v| !option_like(v))
                .ok_or_else(|| format!("argument {flag}: expected one argument"))?
        };
        match flag {
            "--beammp-wait" => {
                let reason = "BeamMP wait must be seconds greater than 0 and at most 600";
                config.beammp_wait =
                    wait_seconds(&value).ok_or_else(|| format!("argument {flag}: {reason}"))?;
            }
            "--cache-dir" => config.cache_dir = Some(value.into()),
            "--beammp-launcher" => config.beammp_launcher = Some(value.into()),
            #[cfg(feature = "cached-world")]
            "--allow-addon" => config.allow_addon = Some(value),
            "--game-dir" => config.game_dir = Some(value.into()),
            "--user-dir" => config.user_dir = Some(value.into()),
            "--launch" => config.launch = Some(choice(flag, &value, cli::LAUNCH)?),
            "--gfx" => config.gfx = choice(flag, &value, cli::GRAPHICS)?,
            "--gpu" => config.gpu = choice(flag, &value, cli::GPU)?,
            "--language" => config.language = Some(value),
            _ => return Err(format!("unsupported option: {flag}")),
        }
    }
    if !unknown.is_empty() {
        return Err(format!("unrecognized arguments: {}", unknown.join(" ")));
    }
    Ok(Request::Session(Box::new(config)))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn request(args: &[&str]) -> Result<Request, String> {
        parse(args.iter().map(OsString::from))
    }

    fn options(args: &[&str]) -> Box<Options> {
        let Request::Session(config) = request(args).unwrap() else {
            panic!("expected a launch plan")
        };
        config
    }

    #[test]
    fn defaults_and_all_interactive_options() {
        assert_eq!(*options(&[]), Options::default());
        let config = options(&[
            "--no-game",
            "--no-gcpatch",
            "--keep-mod",
            "--no-beammp",
            "--beammp-wait=6_0.5",
            "--cache-dir=/external disk",
            "--clear-cache",
            "--beammp-launcher",
            "/mp",
            "--game-dir",
            "/drive",
            "--choose-game",
            "--launch",
            "direct",
            "--user-dir",
            "/users",
            "--proton",
            "--native",
            "--gfx=vk",
            "--gpu",
            "off",
            "--no-terminal",
            "--no-update-check",
            "--language",
            "de",
            "--",
            "--language",
            "fr",
            "--server",
        ]);
        assert!(config.no_game && config.no_gcpatch && config.keep_mod && config.no_beammp);
        assert!(
            config.clear_cache
                && config.choose_game
                && config.no_terminal
                && config.no_update_check
        );
        assert_eq!(config.beammp_wait, 60.5);
        assert_eq!(config.cache_dir, Some("/external disk".into()));
        assert_eq!(config.beammp_launcher, Some("/mp".into()));
        assert_eq!(config.game_dir, Some("/drive".into()));
        assert_eq!(config.user_dir, Some("/users".into()));
        assert_eq!(
            (config.launch, config.build),
            (Some("direct"), Some("native"))
        );
        assert_eq!((config.gfx, config.gpu), ("vk", "off"));
        assert_eq!(config.language, Some("de".into()));
        assert_eq!(config.extra, ["--", "--language", "fr", "--server"]);
    }

    #[test]
    fn first_position_child_routes_keep_their_tails() {
        assert_eq!(
            request(&["--server", "--help"]),
            Ok(Request::Server(vec!["--help".into()]))
        );
        assert_eq!(
            request(&["--run-addon", "x", "--server"]),
            Ok(Request::Addon(vec!["x".into(), "--server".into()]))
        );
        assert_eq!(
            request(&["--multiprocessing-fork", "parent_pid=42"]),
            Ok(Request::Worker(vec!["parent_pid=42".into()]))
        );
        assert_eq!(
            request(&["--check-numpy", "--help"]),
            Ok(Request::CheckNumpy)
        );
        assert!(request(&["--run-addon"]).is_err());
        assert!(request(&["--no-game", "--server"]).is_err());
        assert_eq!(options(&["world", "--help"]).extra, ["world", "--help"]);
    }

    #[test]
    fn abbreviations_and_errors_name_the_canonical_option() {
        assert_eq!(options(&["--gp=auto", "--no-gc"]).gpu, "auto");
        assert_eq!(
            request(&["--g=x"]).unwrap_err(),
            "ambiguous option: --g=x could match --game-dir, --gfx, --gpu"
        );
        assert_eq!(
            request(&["--no-game=yes"]).unwrap_err(),
            "argument --no-game: ignored explicit argument 'yes'"
        );
        assert_eq!(
            request(&["--gfx", "--no-game"]).unwrap_err(),
            "argument --gfx: expected one argument"
        );
        assert_eq!(
            request(&["--gp", "a'b"]).unwrap_err(),
            "argument --gpu: invalid choice: \"a'b\" (choose from auto, discrete, off)"
        );
        assert_eq!(
            request(&["--unknown", "--bad"]).unwrap_err(),
            "unrecognized arguments: --unknown --bad"
        );
        for help in ["--h", "--he", "--hel", "--help", "-h"] {
            assert_eq!(request(&[help]), Ok(Request::Help));
        }
    }

    #[test]
    fn finite_positive_wait_in_seconds() {
        for invalid in ["-1", "0", "NaN", "inf", "600.01", "6__0", "_1", "1_", ""] {
            assert!(request(&["--beammp-wait", invalid]).is_err(), "{invalid}");
        }
        assert_eq!(options(&["--beammp-wait", "٦٠٠"]).beammp_wait, 600.);
        assert_eq!(options(&["--beammp-wait", " 2.5e-1 "]).beammp_wait, 0.25);
    }

    #[test]
    #[cfg(unix)]
    fn inline_path_and_remainder_preserve_unix_bytes() {
        use std::os::unix::ffi::OsStrExt;
        let arg = OsStr::from_bytes(b"--user-dir=/drive a/\xff");
        let tail = OsStr::from_bytes(b"/server/\xfe");
        let Request::Session(plan) = parse([arg.to_owned(), "--".into(), tail.to_owned()]).unwrap()
        else {
            panic!("session")
        };
        assert_eq!(
            plan.user_dir.unwrap().as_os_str().as_bytes(),
            b"/drive a/\xff"
        );
        assert_eq!(plan.extra[1], tail);
    }

    #[test]
    #[cfg(windows)]
    fn inline_path_preserves_windows_code_units() {
        use std::os::windows::ffi::{OsStrExt, OsStringExt};
        let mut arg = OsString::from("--game-dir=");
        let path = OsString::from_wide(&[0x43, 0x3a, 0x5c, 0xd800, 0x20, 0x31]);
        arg.push(&path);
        let Request::Session(plan) = parse([arg]).unwrap() else {
            panic!("session")
        };
        assert_eq!(
            plan.game_dir
                .unwrap()
                .as_os_str()
                .encode_wide()
                .collect::<Vec<_>>(),
            path.encode_wide().collect::<Vec<_>>()
        );
    }
}
