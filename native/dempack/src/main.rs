mod archive;
mod builder;
mod cog;
mod coverage;
#[path = "../../earthfast/src/dsm_kernel.rs"]
mod dsm_kernel;
mod formats;
mod grid;
mod md5;
mod terrain;

use std::error::Error;
use std::path::Path;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let result = match args.as_slice() {
        [command, config, output] if command == "build" => {
            builder::build(Path::new(config), Path::new(output))
        }
        _ => Err("usage: dempack build INPUTS.json OUTPUT_RELEASE_DIRECTORY".into()),
    };
    if let Err(error) = result {
        eprintln!("dempack: {error:#}");
        std::process::exit(1);
    }
}
