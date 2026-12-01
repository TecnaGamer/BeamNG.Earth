#![forbid(unsafe_code)]

use std::ffi::OsString;
use std::fs::OpenOptions;
use std::io::{ErrorKind, Read, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ed25519_dalek::{Signer, SigningKey};
use wxrelay::{replay, Domain, Result};
use zeroize::Zeroizing;

const USAGE: &str = "Usage: wxrelay replay <in-dir> <out-dir> (--unsigned | --seed-file <path>) [--domain conus]\n       wxrelay keygen <seed-file>";
const REPLAY_MODE: &str = "replay requires exactly one of --unsigned or --seed-file <path>";
const SEED_LENGTH: &str = "seed file must contain exactly 32 bytes";

enum ReplayMode {
    Unsigned,
    Signed(PathBuf),
}

fn read_seed(path: &Path) -> Result<SigningKey> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt as _;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let mut file = options.open(path).map_err(|_| "cannot open seed file")?;
    let metadata = file.metadata().map_err(|_| "cannot inspect seed file")?;
    if !metadata.is_file() {
        return Err("seed file must be a regular file".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt as _;
        if metadata.permissions().mode() & 0o077 != 0 {
            return Err("seed file permissions must be owner-only".into());
        }
    }
    if metadata.len() != 32 {
        return Err(SEED_LENGTH.into());
    }
    let mut seed = Zeroizing::new([0; 32]);
    file.read_exact(&mut *seed).map_err(|e| match e.kind() {
        ErrorKind::UnexpectedEof => SEED_LENGTH,
        _ => "cannot read seed file",
    })?;
    let mut extra = Zeroizing::new([0; 1]);
    match file.read_exact(&mut *extra) {
        Ok(()) => Err(SEED_LENGTH.into()),
        Err(e) if e.kind() == ErrorKind::UnexpectedEof => Ok(SigningKey::from_bytes(&seed)),
        Err(_) => Err("cannot read seed file".into()),
    }
}

fn keygen(path: &Path) -> Result<()> {
    let mut seed = Zeroizing::new([0; 32]);
    getrandom::getrandom(&mut *seed).map_err(|_| "cannot obtain randomness for a seed")?;
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt as _;
        options.mode(0o600);
    }
    let mut file = options.open(path).map_err(|e| match e.kind() {
        ErrorKind::AlreadyExists => "seed file already exists",
        _ => "cannot create seed file",
    })?;
    file.write_all(&*seed)
        .map_err(|_| "cannot write seed file")?;
    file.sync_all().map_err(|_| "cannot sync seed file")?;
    let key = SigningKey::from_bytes(&seed).verifying_key();
    for byte in key.as_bytes() {
        print!("{byte:02x}");
    }
    println!();
    Ok(())
}

fn run(mut args: impl Iterator<Item = OsString>) -> Result<()> {
    match args.next().as_deref().and_then(|s| s.to_str()) {
        Some("--help" | "-h") => {
            println!("{USAGE}");
            return Ok(());
        }
        Some("keygen") => {
            let path = args.next().ok_or(USAGE)?;
            if args.next().is_some() {
                return Err(USAGE.into());
            }
            return keygen(Path::new(&path));
        }
        Some("replay") => {}
        _ => return Err(USAGE.into()),
    }
    let input = PathBuf::from(args.next().ok_or(USAGE)?);
    let output = PathBuf::from(args.next().ok_or(USAGE)?);
    let mut domain = Domain::Conus;
    let mut mode = None;
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("--unsigned" | "--seed-file") if mode.is_some() => {
                return Err(REPLAY_MODE.into());
            }
            Some("--unsigned") => mode = Some(ReplayMode::Unsigned),
            Some("--seed-file") => {
                mode = Some(ReplayMode::Signed(PathBuf::from(
                    args.next().ok_or(REPLAY_MODE)?,
                )));
            }
            Some("--domain") => {
                domain = args
                    .next()
                    .as_deref()
                    .and_then(|s| s.to_str())
                    .ok_or(USAGE)?
                    .parse()?;
            }
            _ => return Err(format!("unknown replay option\n{USAGE}").into()),
        }
    }
    let stats = match mode.ok_or(REPLAY_MODE)? {
        ReplayMode::Unsigned => replay(&input, &output, domain, None)?,
        ReplayMode::Signed(path) => {
            let key = read_seed(&path)?;
            let sign = |message: &[u8]| key.sign(message).to_bytes();
            replay(&input, &output, domain, Some((&key.verifying_key(), &sign)))?
        }
    };
    eprintln!(
        "wxrelay: {} frame(s), up to {} echo pixels, {} unknown PrecipFlag sample(s)",
        stats.frames, stats.max_echo_pixels, stats.unknown_flags
    );
    Ok(())
}

fn main() -> ExitCode {
    match run(std::env::args_os().skip(1)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("wxrelay: {error}");
            ExitCode::FAILURE
        }
    }
}
