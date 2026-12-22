//! Worker-side publication of a private, ungraded terrain revision.
//! One allocator per session. No filesystem calls on the host thread.
use earth_world::{
    staging,
    terrain::{resident::Block, Grid, Terrain},
};
use std::{
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
};

/// Borrow the block row by row. The engine's PNG import starts in the
/// north. Torque v9 instead reads the native south-first little-endian grid.
fn write_png(out: impl Write, block: &Block, cancel: &impl Fn() -> bool) -> io::Result<()> {
    let (n, _) = block.shape();
    let mut encoder = png::Encoder::new(out, n as u32, n as u32);
    encoder.set_depth(png::BitDepth::Sixteen);
    encoder.set_color(png::ColorType::Grayscale);
    encoder.set_compression(png::Compression::Fast);
    encoder.set_filter(png::FilterType::Sub);
    let mut writer = encoder.write_header()?;
    let mut stream = writer.stream_writer_with_size(64 * 1024)?;
    let mut row = vec![0; 2 * n];
    let mut heights = vec![0; n];
    for y in (0..n).rev() {
        check(cancel)?;
        block.copy_row(y, &mut heights);
        for (bytes, h) in row.as_chunks_mut::<2>().0.iter_mut().zip(&heights) {
            *bytes = h.to_be_bytes();
        }
        stream.write_all(&row)?;
    }
    stream.finish()?;
    writer.finish()?;
    Ok(())
}

fn check(cancel: &impl Fn() -> bool) -> io::Result<()> {
    if cancel() {
        return Err(io::ErrorKind::Interrupted.into());
    }
    Ok(())
}

pub struct Session {
    dir: PathBuf,
    prefix: String,
    next: AtomicU64,
}

/// Keep private until the ready reply is accepted. Hand the absolute
/// paths to the host's file registry and the virtual paths to the game.
#[must_use]
pub struct Revision {
    pub heightmap: String,
    pub ter: String,
    pub paths: [PathBuf; 2],
}

impl Session {
    /// The caller owns a newly created game session directory.
    pub fn new(dir: &Path) -> io::Result<Self> {
        let invalid = || io::Error::from(io::ErrorKind::InvalidInput);
        let sid = dir
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or_else(invalid)?;
        if dir.to_str().is_none()
            || !dir.is_absolute()
            || !dir.ends_with(Path::new("temp/beamngEarth").join(sid))
            || !sid
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
            return Err(invalid());
        }
        Ok(Self {
            dir: dir.to_owned(),
            prefix: format!("/temp/beamngEarth/{sid}/"),
            next: AtomicU64::new(0),
        })
    }

    /// Only for the no-mask, single dirt material mode. Never reuse the
    /// name of an earlier revision after a failed or cancelled build.
    pub fn publish_raw(
        &self,
        id: u64,
        center: (f64, f64),
        block: &Block,
        cancel: impl Fn() -> bool,
    ) -> io::Result<Revision> {
        check(&cancel)?;
        if !center.0.is_finite() || !center.1.is_finite() {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let serial = self
            .next
            .try_update(Ordering::Relaxed, Ordering::Relaxed, |i| i.checked_add(1))
            .map_err(|_| io::Error::other("terrain revision exhausted"))?;
        let stem = format!("hm_{id}_{}_{}_{serial}", center.0 as i64, center.1 as i64);
        let png = format!("{stem}.png");
        let ter = format!("{stem}.ter");
        let paths = [self.dir.join(&png), self.dir.join(&ter)];
        if paths[0].try_exists()? || paths[1].try_exists()? {
            return Err(io::ErrorKind::AlreadyExists.into());
        }
        let materials = ["beamngEarthDirt".to_owned()];
        let terrain = Terrain::new(block, None::<[[u8; 1]; 1]>, &materials, None)
            .map_err(io::Error::other)?;
        staging::publish_game(&paths[0], |file| write_png(file, block, &cancel))?;
        if let Err(error) = check(&cancel).and_then(|_| terrain.publish(&paths[1])) {
            let _ = fs::remove_file(&paths[0]);
            return Err(error);
        }
        if let Err(error) = check(&cancel) {
            for path in &paths {
                let _ = fs::remove_file(path);
            }
            return Err(error);
        }
        Ok(Revision {
            heightmap: format!("{}{png}", self.prefix),
            ter: format!("{}{ter}", self.prefix),
            paths,
        })
    }
}
