#![forbid(unsafe_code)]

use std::ffi::OsString;
use std::path::PathBuf;
use std::process::ExitCode;

use wxrelay::{replay, Domain, Result};

const USAGE: &str = "Usage: wxrelay replay <in-dir> <out-dir> [--unsigned] [--domain conus|alaska|hawaii|carib|guam]";

fn run(mut args: impl Iterator<Item = OsString>) -> Result<()> {
    match args.next().as_deref().and_then(|s| s.to_str()) {
        Some("--help" | "-h") => {
            println!("{USAGE}");
            return Ok(());
        }
        Some("replay") => {}
        _ => return Err(USAGE.into()),
    }
    let input = PathBuf::from(args.next().ok_or(USAGE)?);
    let output = PathBuf::from(args.next().ok_or(USAGE)?);
    let mut domain = Domain::Conus;
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("--unsigned") => {}
            Some("--domain") => {
                domain = args
                    .next()
                    .as_deref()
                    .and_then(|s| s.to_str())
                    .ok_or(USAGE)?
                    .parse()?;
            }
            _ => return Err(format!("unknown replay option {arg:?}\n{USAGE}").into()),
        }
    }
    let stats = replay(&input, &output, domain, None)?;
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
