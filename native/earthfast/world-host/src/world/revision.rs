//! Worker-side publication of a private, ungraded terrain revision.
//! One allocator per session. No filesystem calls on the host thread.
use super::materials::{Material, Surface, DIRT, MATERIALS};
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

pub(crate) enum Paint {
    Slopes(bool),
    #[cfg(feature = "worldcover")]
    Cached {
        root: PathBuf,
        fold: bool,
        lanes: usize,
    },
}

pub struct Session {
    dir: PathBuf,
    prefix: String,
    next: AtomicU64,
    pub(super) paint: Option<Paint>,
    #[cfg(feature = "map-tiles")]
    pub(super) roads: Option<crate::map_store::Store>,
    pub(super) deep_snow: bool,
}

/// Keep private until the ready reply is accepted. Hand the absolute
/// paths to the host's file registry and the virtual paths to the game.
#[must_use]
pub struct Revision {
    pub heightmap: String,
    pub ter: String,
    pub paths: Vec<PathBuf>,
    pub(super) masks: Option<Masks>,
}

#[derive(Debug)]
pub(super) struct Masks {
    pub layers: Vec<String>,
    pub materials: Vec<Material>,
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
            paint: None,
            #[cfg(feature = "map-tiles")]
            roads: None,
            deep_snow: false,
        })
    }

    /// Read cached transportation tiles for provisional blocks only.
    /// The caller pins the release and supplies Overture credits in hello.
    #[cfg(feature = "map-tiles")]
    pub fn with_roads(mut self, store: crate::map_store::Store) -> Self {
        self.roads = Some(store);
        self
    }

    /// Limit this session to the no-WorldCover path, without imagery,
    /// or tunnel holes. An explicit false disables folding.
    pub fn with_slopes(mut self, fold: bool) -> Self {
        self.paint = Some(Paint::Slopes(fold));
        self
    }

    #[cfg(feature = "worldcover")]
    pub fn with_worldcover(mut self, root: PathBuf, fold: bool, lanes: usize) -> Self {
        self.paint = Some(Paint::Cached { root, fold, lanes });
        self
    }

    /// A fixed winter can need a snow slot even before any imagery is
    /// painted. Leave the original samples untouched.
    pub fn with_winter_slot(mut self) -> Self {
        self.deep_snow = true;
        self
    }

    /// Slope-only blocks use dirt and rock plus an optional snow slot.
    /// Check the reservation before any write.
    pub fn job_paths(&self) -> usize {
        match self.paint {
            Some(Paint::Slopes(_)) => 4 + usize::from(self.deep_snow),
            #[cfg(feature = "worldcover")]
            // Unpainted WorldCover emits up to thirteen IDs including
            // reserved replacements. Never depend on folding for safety.
            Some(Paint::Cached { .. }) => Self::COVER_PATHS,
            None => 2,
        }
    }

    /// A number that no other block of this session has in its file names.
    pub(super) fn serial(&self) -> io::Result<u64> {
        self.next
            .try_update(Ordering::Relaxed, Ordering::Relaxed, |i| i.checked_add(1))
            .map_err(|_| io::Error::other("terrain revision exhausted"))
    }

    /// The game's name of a file in the session's folder.
    pub(super) fn game_path(&self, name: &str) -> String {
        format!("{}{name}", self.prefix)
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
        self.publish(id, center, block, None, cancel)
    }

    /// Two base files and up to thirteen distinct unpainted materials.
    pub const COVER_PATHS: usize = 2 + 13;
    /// The maximum for arbitrary layers, including road paints.
    pub const MAX_PATHS: usize = 2 + MATERIALS.len();

    pub fn publish(
        &self,
        id: u64,
        center: (f64, f64),
        block: &Block,
        surface: Option<Surface<'_>>,
        cancel: impl Fn() -> bool,
    ) -> io::Result<Revision> {
        self.publish_tracked(id, center, block, surface, cancel, &mut Vec::new())
    }

    pub(super) fn publish_tracked(
        &self,
        id: u64,
        center: (f64, f64),
        block: &Block,
        surface: Option<Surface<'_>>,
        cancel: impl Fn() -> bool,
        retry: &mut Vec<String>,
    ) -> io::Result<Revision> {
        check(&cancel)?;
        if !center.0.is_finite() || !center.1.is_finite() {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let serial = self.serial()?;
        let stem = format!("hm_{id}_{}_{}_{serial}", center.0 as i64, center.1 as i64);
        let png = format!("{stem}.png");
        let ter = format!("{stem}.ter");
        let (layers, ids) = match surface {
            Some(surface) => {
                let (layers, ids) = surface.prepare(block.shape().0)?;
                (Some(layers), ids)
            }
            None => (None, vec![DIRT as u8]),
        };
        let materials: Vec<_> = ids.iter().map(|&id| MATERIALS[id as usize]).collect();
        let names: Vec<_> = materials.iter().map(|m| m.0.to_owned()).collect();
        let terrain = Terrain::new(block, layers, &names, Some(&ids)).map_err(io::Error::other)?;
        let mut paths = vec![self.dir.join(&png), self.dir.join(&ter)];
        let masks = layers.map(|_| {
            let layers = ids
                .iter()
                .map(|id| {
                    let name = format!("{stem}_m{id}.png");
                    paths.push(self.dir.join(&name));
                    self.game_path(&name)
                })
                .collect();
            Masks { layers, materials }
        });
        if self.paint.is_some() && paths.len() > self.job_paths() {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        for path in &paths {
            if path.try_exists()? {
                return Err(io::ErrorKind::AlreadyExists.into());
            }
        }

        // No path reaches the ticket registry until every file is complete.
        // Remove earlier successful publications on a late failure.
        for (index, path) in paths.iter().enumerate() {
            let result = check(&cancel).and_then(|_| match index {
                0 => staging::publish_game(path, |file| write_png(file, block, &cancel)),
                1 => terrain.publish(path),
                _ => staging::publish_game(path, |file| {
                    layers
                        .expect("mask requires surface")
                        .mask(file, ids[index - 2], &cancel)
                }),
            });
            if let Err(error) = result {
                rollback(&paths[..index], retry);
                return Err(error);
            }
        }
        if let Err(error) = check(&cancel) {
            rollback(&paths, retry);
            return Err(error);
        }
        Ok(Revision {
            heightmap: self.game_path(&png),
            ter: self.game_path(&ter),
            paths,
            masks,
        })
    }
}

// A Windows scanner can hold a newly published file. Keep every
// failed removal charged until the launcher's file worker can retry it.
fn rollback(paths: &[PathBuf], retry: &mut Vec<String>) {
    for path in paths {
        if let Err(error) = fs::remove_file(path) {
            if error.kind() != io::ErrorKind::NotFound {
                retry.push(
                    path.to_str()
                        .expect("session validated UTF-8 path")
                        .to_owned(),
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::world::{prepare, provisional};
    use earth_world::{geodesy::Frame, terrain::resident::Tiles};
    use serde_json::json;

    struct Scratch(PathBuf);
    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn rollback_preserves_unremoved_names_for_the_cleanup_worker() {
        let root = std::env::temp_dir().join(format!("earth-retry-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let _guard = Scratch(root.clone());
        let ordinary = root.join("hm_1.png");
        fs::write(&ordinary, b"test").unwrap();
        let mut retry = Vec::new();
        // A directory stands in for a file refusing deletion on either OS.
        rollback(
            &[root.join("missing.ter"), ordinary.clone(), root.clone()],
            &mut retry,
        );
        assert!(!ordinary.exists());
        assert_eq!(retry, [root.to_str().unwrap()]);
    }

    #[test]
    fn material_masks_follow_the_same_slots_and_ticket_as_torque() {
        let root = std::env::temp_dir().join(format!("earth-masks-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let _guard = Scratch(root.clone());
        let dir = root.join("game/temp/beamngEarth/parity");
        fs::create_dir_all(&dir).unwrap();
        let session = Session::new(&dir).unwrap();
        let pixels = vec![0.; 512 * 512];
        let mut tiles = Tiles::new(15).unwrap();
        tiles.insert(16383, 16383, &pixels).unwrap();
        let center = (-16., 24.);
        let block = tiles
            .block(&Frame::new(0., 0., 0.), center, 1., 8, 1. / 1024., || false)
            .unwrap();
        let mut indices = [8; 64];
        indices[8..16].fill(20);
        indices[18] = 5;
        let mut holes = [false; 64];
        holes[18] = true;
        let surface = Surface {
            indices: &indices,
            holes: Some(&holes),
            deep_snow: false,
        };
        let rev = session
            .publish(7, center, &block, Some(surface), || false)
            .unwrap();
        let stem = "/temp/beamngEarth/parity/hm_7_-16_24_0";
        assert_eq!(rev.paths.len(), 5);
        let ter = fs::read(&rev.paths[1]).unwrap();
        let local = &ter[5 + 128..5 + 192];
        assert_eq!(&local[..8], &[255; 8]);
        assert_eq!(&local[8..16], &[255, 1, 1, 1, 1, 1, 1, 255]);
        assert_eq!(&local[16..24], &[255, 0, 255, 0, 0, 0, 0, 255]);
        for (path, id) in rev.paths[2..].iter().zip([8, 20, 15]) {
            let mut reader = png::Decoder::new(fs::File::open(path).unwrap())
                .read_info()
                .unwrap();
            let mut pixels = [0; 64];
            let info = reader.next_frame(&mut pixels).unwrap();
            assert_eq!(info.bit_depth, png::BitDepth::Eight);
            assert_eq!(info.color_type, png::ColorType::Grayscale);
            for (i, p) in pixels.into_iter().enumerate() {
                assert_eq!(
                    p,
                    if indices[(7 - i / 8) * 8 + i % 8] == id {
                        255
                    } else {
                        0
                    }
                );
            }
        }
        let msg = json!({"requestId":12,"lat":0,"lon":0,"cx":-16,"cy":24,"px":-16,"py":24});
        let plan = prepare::parse(msg.as_object().unwrap(), 1., None).unwrap();
        let anchor = provisional::Terrain::from_block(
            &plan,
            &block,
            1.,
            rev.heightmap.clone(),
            rev.ter.clone(),
        )
        .unwrap();
        let ready = anchor
            .with_masks(rev.masks)
            .reply(&plan, 7, Some(71), None)
            .unwrap();
        let parsed: serde_json::Value = serde_json::from_str(ready.get()).unwrap();
        let t = &parsed["terrain"];
        assert_eq!(
            t["materials"],
            json!([
                ["bngEarthGroundLawn", "GRASS"],
                ["bngEarthGroundBush", "DIRT"],
                ["beamngEarthDirt", "DIRT"]
            ])
        );
        assert_eq!(
            t["layers"],
            json!([
                format!("{stem}_m8.png"),
                format!("{stem}_m20.png"),
                format!("{stem}_m15.png")
            ])
        );
        assert_eq!(t["terrainTicket"], 71);
        let next = session
            .publish(7, center, &block, Some(surface), || false)
            .unwrap();
        let follow =
            provisional::Terrain::follow(center, &block, 1., next.heightmap, next.ter).unwrap();
        let sent = follow
            .with_masks(next.masks)
            .follow_reply(&json!(23), 7, 72)
            .unwrap();
        let msg: serde_json::Value = serde_json::from_str(sent.get()).unwrap();
        assert_eq!(msg["materials"], t["materials"]);
        assert_eq!(msg["terrainTicket"], 72);
        let cancelled = session.publish(7, center, &block, Some(surface), || {
            dir.join("hm_7_-16_24_2_m8.png").exists()
        });
        assert!(matches!(cancelled,Err(e) if e.kind()==io::ErrorKind::Interrupted));
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 10);
        assert_eq!(
            fs::read_dir(root.join("beamngEarth_staging"))
                .unwrap()
                .count(),
            0
        );
    }
}
