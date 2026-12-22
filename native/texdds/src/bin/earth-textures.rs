//! Standalone installer phase for a private mod staging tree.
use std::{env, io, path::PathBuf};
fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).map(PathBuf::from).collect();
    if !(2..=3).contains(&args.len()) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Usage: earth-textures SOURCE_DIR MOD_DIR [CACHE_DIR]",
        ));
    }
    let vars = env::vars_os()
        .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
        .collect();
    let counts = earth_texdds::prepare(
        &args[0],
        &args[1],
        args.get(2).map(PathBuf::as_path),
        &vars,
        Default::default(),
        0,
    )?;
    println!("{}", serde_json::to_string(&counts)?);
    Ok(())
}
