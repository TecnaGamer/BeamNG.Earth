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
use std::num::NonZeroUsize;
use std::path::Path;

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    match args.as_slice() {
        [command, config, output] if command == "build" => {
            let threads = std::thread::available_parallelism().map_or(1, |n| n.get().min(4));
            builder::build(Path::new(config), Path::new(output), threads)
        }
        [command, config, output, flag, count] if command == "build" && flag == "--threads" => {
            let threads = count.to_str().ok_or("expected a thread count")?.parse::<NonZeroUsize>()?;
            builder::build(Path::new(config), Path::new(output), threads.get())
        }
        [command, config] if command == "validate-glo" => builder::validate_glo(Path::new(config), None),
        [command, config, flag, output] if command == "validate-glo" && flag == "--skipped-output" => {
            builder::validate_glo(Path::new(config), Some(Path::new(output)))
        }
        _ => Err("usage: dempack build INPUTS.json OUTPUT_RELEASE_DIRECTORY [--threads N]\n       dempack validate-glo INPUTS.json [--skipped-output FILE]".into()),
    }
}

fn main() {
    if let Err(error) = run() {
        eprintln!("dempack: {error:#}");
        std::process::exit(1);
    }
}
