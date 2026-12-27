#![forbid(unsafe_code)]
use o3e_reader::{
    digest::sha256,
    error::Code,
    tile::{Options, Tile},
};
use o3e_reader_host::{area_name, hex, site, Error, Error::*, Result};
use std::{
    env,
    fs::{self, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};

fn report(err: Error) -> ExitCode {
    let (status, class, mut detail) = err.describe();
    if err == Usage {
        detail =
            "o3e-reader-host SITE AREA L_X_Y 0|2 OUT [--manifest HEX] [--frame sha256:HEX]".into();
    }
    let _ = writeln!(io::stderr().lock(), "{class} {detail}");
    ExitCode::from(status)
}

struct Request {
    site: PathBuf,
    area: String,
    id: String,
    layout: u8,
    output: PathBuf,
    manifest: Option<String>,
    frame: Option<String>,
}

impl Request {
    fn parse() -> Result<Self> {
        let mut args = env::args_os().skip(1);
        let mut next = || args.next().ok_or(Usage);
        let site = PathBuf::from(next()?).canonicalize()?;
        let area = next()?.into_string().map_err(|_| Usage)?;
        if !area_name(&area) {
            return Err(Usage);
        }
        let id = next()?.into_string().map_err(|_| Usage)?;
        let layout = match next()?.to_str() {
            Some("0") => 0,
            Some("2") => 2,
            _ => return Err(Usage),
        };
        let output = PathBuf::from(next()?);
        let mut manifest = None;
        let mut frame = None;
        while let Some(flag) = args.next() {
            let value = args.next().ok_or(Usage)?.into_string().map_err(|_| Usage)?;
            match flag.to_str() {
                Some("--manifest") if manifest.is_none() => manifest = Some(value),
                Some("--frame") if frame.is_none() => frame = Some(value),
                _ => return Err(Usage),
            }
        }
        Ok(Self {
            site,
            area,
            id,
            layout,
            output,
            manifest,
            frame,
        })
    }

    fn decode(&self) -> Result<(String, Vec<u8>)> {
        let release = site::resolve(
            &self.site,
            &self.area,
            &self.id,
            self.manifest.as_deref(),
            self.frame.as_deref(),
        )?;
        let object = &release.object;
        let bytes = object.read(&self.site)?;
        let opts = Options {
            level: object.level,
            layout: self.layout,
            max_groups: if self.layout == 2 { 24 } else { 0 },
            limit: 524288,
            no_fac: false,
            origin: object.origin,
        };
        let (tile, info) = Tile::read_at(&bytes, &object.root, opts, &release.tables, object.xy)?;
        if (info.flags & 4 != 0) != object.origin.is_some() || (info.flags & 3 != 0) != object.geo {
            return Err(Integrity("classes"));
        }
        Ok((release.pin, tile.finish()?))
    }

    fn publish(&self, pin: &str, blob: &[u8]) -> Result<()> {
        let parent = self.output.parent().ok_or(Usage)?;
        let parent = if parent.as_os_str().is_empty() {
            Path::new(".")
        } else {
            parent
        };
        let parent = parent.canonicalize()?;
        if parent.starts_with(&self.site) {
            return Err(Usage);
        }
        let output = parent.join(self.output.file_name().ok_or(Usage)?);
        // Link a closed, complete file. Unlike rename, this cannot overwrite
        // another host's result, even if it appeared during the write.
        let tmp = parent.join(format!(".o3e-{}.tmp", std::process::id()));
        if tmp == output {
            return Err(Usage);
        }
        let mut f = OpenOptions::new().write(true).create_new(true).open(&tmp)?;
        let result = (|| -> Result<()> {
            f.write_all(blob)?;
            f.sync_all()?;
            drop(f);
            if pin != site::latest(&self.site, &self.area)? {
                return Err(Integrity("changed"));
            }
            Ok(fs::hard_link(&tmp, output)?)
        })();
        let _ = fs::remove_file(tmp);
        result
    }
}

fn run() -> Result<()> {
    let request = Request::parse()?;
    let (pin, blob) = request.decode()?;
    request.publish(&pin, &blob)?;
    writeln!(io::stdout().lock(), "{}", hex(&sha256(&blob)))?;
    Ok(())
}

fn main() -> ExitCode {
    match std::panic::catch_unwind(run).unwrap_or(Err(Core(Code::Panic))) {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => report(err),
    }
}
