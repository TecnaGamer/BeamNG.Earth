//! Offline snapshots. A processed tile always takes precedence. Read a
//! pinned raw tile only when the processed file is absent and its provider
//! does not need an additional regional layer.
use super::Roots;
use std::{
    fs::{self, File},
    io::Read,
    path::PathBuf,
};

const SIDE: usize = 512;
const MAX_BODY: u64 = 2 * 1024 * 1024;
const AGE: f64 = 30. * 86400.;

pub(super) struct Files {
    processed: PathBuf,
    original: Option<PathBuf>,
    zoom: u32,
    rounds: Option<u8>,
    probe: Option<Box<Probe>>,
}

struct Probe {
    root: PathBuf,
    x: i64,
    y: i64,
    radius: u8,
}

impl Probe {
    fn find(&self) -> Option<u8> {
        // dem_lidar looks at two diagonal children of the centre z12
        // tile. A local miss cannot establish absence from the release.
        let mut absent = true;
        for offset in [4, 5] {
            let path = self
                .root
                .join("13")
                .join((8 * self.x + offset).to_string())
                .join(format!("{}.webp", 8 * self.y + offset));
            if let Some(bytes) = raw_file(&path) {
                if earth_elevation::decode(&bytes, SIDE).is_some() {
                    return Some(self.radius);
                }
                absent = false;
            } else {
                absent &= super::miss::offline(&self.root, &path, 8 * self.y + offset);
            }
        }
        absent.then_some(0)
    }
}

#[derive(PartialEq)]
pub(super) enum Body {
    Processed(Vec<u8>),
    Original(Vec<u8>, Option<u8>),
}

impl Files {
    pub(super) fn new(root: &(impl Roots + ?Sized), zoom: u32, x: i64, y: i64) -> Self {
        let folder = PathBuf::from(zoom.to_string()).join(x.to_string());
        let raw = root.raw_directory(zoom, x, y);
        // At z13 and above even equatorial pixels are under 9.56 m
        // wide, so the 600 m radius always hits its 24 round cap.
        let rounds = if zoom == 10 {
            root.survey_rounds(x, y).filter(|&r| r <= 24)
        } else {
            Some(24)
        };
        let probe = if rounds.is_none() && (0..1024).contains(&x) && (0..1024).contains(&y) {
            raw.zip(root.probe_radius(y).filter(|r| (1..=24).contains(r)))
                .map(|(dir, radius)| {
                    Box::new(Probe {
                        root: dir.to_owned(),
                        x,
                        y,
                        radius,
                    })
                })
        } else {
            None
        };
        Self {
            processed: root
                .directory(zoom, x, y)
                .join(&folder)
                .join(format!("{y}.f32z")),
            original: raw.map(|p| p.join(&folder).join(format!("{y}.webp"))),
            zoom,
            rounds,
            probe,
        }
    }

    pub(super) fn read(&self, now: f64) -> Option<Body> {
        if let Some(bytes) = earth_float_cache::read_encoded_tile(&self.processed, SIDE, now, AGE) {
            return Some(Body::Processed(bytes));
        }
        // Do not disguise expired, unreadable or damaged processed files.
        let path = self.original.as_ref()?;
        if !now.is_finite()
            || self.processed.try_exists().ok()?
            || !matches!(self.zoom, 10 | 13..=16)
        {
            return None;
        }
        let raw = raw_file(path)?;
        // Recheck the probe outcome alongside source bytes when validating
        // overlap. It is the decision, not the child's heights, that matters.
        let rounds = self.rounds.or_else(|| self.probe.as_ref()?.find());
        Some(Body::Original(raw, rounds))
    }
}

fn raw_file(path: &std::path::Path) -> Option<Vec<u8>> {
    if !fs::metadata(path).ok()?.is_file() {
        return None;
    }
    let file = File::open(path).ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() || !(25..=MAX_BODY).contains(&meta.len()) {
        return None;
    }
    let mut raw = vec![0; meta.len() as usize];
    file.take(MAX_BODY).read_exact(&mut raw).ok()?;
    Some(raw)
}

impl Body {
    pub(super) fn capacity(&self) -> usize {
        match self {
            Self::Processed(b) | Self::Original(b, _) => b.capacity(),
        }
    }
    pub(super) fn decode(&self) -> Option<Vec<f32>> {
        match self {
            Self::Processed(b) => earth_float_cache::unpack(b).ok(),
            Self::Original(b, rounds) => {
                let mut pixels = earth_elevation::decode(b, SIDE)?;
                if pixels.contains(&0.) && !pixels.iter().all(|&z| z == 0.) {
                    // Uniform sea or a fully populated tile gives the
                    // same result for either source class.
                    let rounds = (*rounds)?;
                    if rounds != 0 {
                        fill(&mut pixels, SIDE, rounds);
                    }
                }
                Some(pixels)
            }
        }
    }
}

/// The round tag makes writes invisible to the rest of their own round.
/// 0 is original land, 1..=24 is the round a hole acquired a value.
/// Remaining sea (255) spreads back into original holes with descending tags.
/// This needs one byte per sample instead of a full float copy each round.
fn fill(pixels: &mut [f32], side: usize, rounds: u8) {
    const SEA: u8 = u8::MAX;
    let mut tags: Vec<_> = pixels
        .iter()
        .map(|&v| if v == 0. { SEA } else { 0 })
        .collect();
    let len = pixels.len();
    let neighbors = |i: usize| {
        [
            if i >= side { i - side } else { i },
            if i + side < len { i + side } else { i },
            if i.is_multiple_of(side) { i } else { i - 1 },
            if (i + 1).is_multiple_of(side) {
                i
            } else {
                i + 1
            },
        ]
    };
    for round in 1..=rounds {
        let mut pending = false;
        for i in 0..pixels.len() {
            if tags[i] != SEA {
                continue;
            }
            let mut sum = 0f32;
            let mut count = 0u8;
            for p in neighbors(i) {
                if tags[p] < round {
                    sum += pixels[p];
                    count += 1;
                }
            }
            if count != 0 {
                pixels[i] = sum / f32::from(count);
                tags[i] = round;
            } else {
                pending = true;
            }
        }
        if !pending {
            return;
        }
    }
    for round in 1..=rounds {
        let mark = SEA - round;
        let mut changed = false;
        for i in 0..pixels.len() {
            if (1..=rounds).contains(&tags[i]) && neighbors(i).into_iter().any(|p| tags[p] > mark) {
                tags[i] = mark;
                pixels[i] = 0.;
                changed = true;
            }
        }
        if !changed {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};
    #[test]
    fn simultaneous_fill_and_retreat_match_dev() {
        // dev 8c09ea1, earthfast 703. Islands, signed fractional heights,
        // edge holes, a wide sea and a repeating diagonal gap.
        for (rounds, expected) in [
            (
                1,
                "40b588d478e0cf1172741df87c996548e42e6ccdacc514d967696da329fb5c9c",
            ),
            (
                2,
                "132bbf8f79fb3e3444529cfd168e11d922a228d873d3b17caa6db20013cfdf40",
            ),
            (
                24,
                "41f3bc2fb6e1400cd99022c66afae6bb97562be27255853452d74a7a7f12ab85",
            ),
        ] {
            let mut heights = Vec::with_capacity(SIDE * SIDE);
            for y in 0..SIDE {
                for x in 0..SIDE {
                    heights.push(
                        if (x + 3 * y).is_multiple_of(17)
                            || (x.abs_diff(230) < 80 && y.abs_diff(242) < 50)
                            || (x < 3 && y < 3)
                        {
                            0.
                        } else {
                            (((x * 17 + y * 29) % 65535) as i32 - 32000) as f32 / 256.
                        },
                    );
                }
            }
            fill(&mut heights, SIDE, rounds);
            let mut hash = Sha256::new();
            for value in heights {
                hash.update(value.to_le_bytes());
            }
            assert_eq!(format!("{:x}", hash.finalize()), expected);
        }
    }
    #[test]
    fn missing_file_can_use_original_but_never_bypass_a_bad_processed_copy() {
        let dir = std::env::temp_dir().join(format!(
            "raw-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("original.webp");
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        encoder.set_depth(png::BitDepth::Eight);
        let mut rgb = [128, 100, 0].repeat(SIDE * SIDE);
        rgb[1] = 0;
        encoder
            .write_header()
            .unwrap()
            .write_image_data(&rgb)
            .unwrap();
        fs::write(&path, bytes).unwrap();
        let mut files = Files {
            processed: dir.join("new.f32z"),
            original: Some(path.clone()),
            zoom: 13,
            rounds: Some(24),
            probe: None,
        };
        let original = files.read(0.).unwrap();
        files.zoom = 10;
        files.rounds = None;
        assert!(files.read(0.).unwrap().decode().is_none());
        files.probe = Some(Box::new(Probe {
            root: dir.clone(),
            x: 7,
            y: 8,
            radius: 9,
        }));
        let child = dir.join("13/61/69.webp");
        let other = dir.join("13/60/68.webp");
        fs::create_dir_all(child.parent().unwrap()).unwrap();
        fs::create_dir_all(other.parent().unwrap()).unwrap();
        fs::write(&other, [0; 40]).unwrap();
        fs::copy(&path, dir.join("13/60/69.webp")).unwrap();
        assert!(files.read(0.).unwrap().decode().is_none());
        let index = dir.join("13/60/_misses");
        fs::write(&index, b"68 1\n").unwrap();
        fs::write(child.with_extension("404"), b"").unwrap();
        // Damaged originals override remembered misses.
        assert!(files.read(0.).unwrap().decode().is_none());
        fs::remove_file(&other).unwrap();
        assert_eq!(files.read(0.).unwrap().decode().unwrap()[0], 0.);
        fs::write(dir.join("_misses_migrated"), b"").unwrap();
        assert!(files.read(0.).unwrap().decode().is_none());
        fs::write(dir.join("13/61/_misses"), b"69 1\n").unwrap();
        assert_eq!(files.read(0.).unwrap().decode().unwrap()[0], 0.);
        fs::write(&index, b"68 1\n68 0\n").unwrap();
        assert!(files.read(0.).unwrap().decode().is_none());
        fs::copy(&path, &child).unwrap();
        let proven = files.read(0.).unwrap();
        assert_eq!(proven.decode().unwrap()[0], 100.);
        fs::remove_file(&child).unwrap();
        assert!(files.read(0.).unwrap() != proven);
        fs::copy(&path, &other).unwrap();
        assert!(files.read(0.).unwrap() == proven);
        files.rounds = Some(0);
        assert_eq!(files.read(0.).unwrap().decode().unwrap()[0], 0.);
        files.rounds = Some(8);
        assert_eq!(files.read(0.).unwrap().decode().unwrap()[0], 100.);
        assert!(original.decode().unwrap().iter().all(|&z| z == 100.));
        files.zoom = 12;
        assert!(files.read(0.).is_none());
        files.zoom = 13;
        fs::write(&files.processed, b"short").unwrap();
        assert!(files.read(0.).is_none());
        fs::write(
            &files.processed,
            earth_float_cache::pack(&vec![42.; SIDE * SIDE], 1).unwrap(),
        )
        .unwrap();
        assert!(files.read(1e12).is_none());
        let processed = files.read(0.).unwrap();
        assert!(processed != original);
        assert_eq!(processed.decode().unwrap()[0], 42.);
        fs::remove_file(&files.processed).unwrap();
        File::create(&path).unwrap().set_len(MAX_BODY + 1).unwrap();
        assert!(files.read(0.).is_none());
        fs::remove_dir_all(dir).unwrap();
    }
}
