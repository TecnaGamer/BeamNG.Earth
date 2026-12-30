//! Standalone noninteractive mod update. The calling launcher has confirmed
//! the target and checked whether the game is running.
use std::{env, io, path::PathBuf};
fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let invalid = || {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            "Usage: earth-install MOD_ROOT USER_DIR [--running]",
        )
    };
    let bundle = PathBuf::from(args.next().filter(|v| !v.is_empty()).ok_or_else(invalid)?);
    let user = PathBuf::from(args.next().filter(|v| !v.is_empty()).ok_or_else(invalid)?);
    let running = match args.next() {
        None => false,
        Some(flag) if flag == "--running" => true,
        _ => return Err(invalid()),
    };
    if args.next().is_some() {
        return Err(invalid());
    }
    let vars = env::vars_os()
        .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
        .collect();
    let status = earth_texdds::install_mod(&bundle, &user, running, &vars, Default::default())?;
    println!("{}", serde_json::to_string(&status)?);
    Ok(())
}
