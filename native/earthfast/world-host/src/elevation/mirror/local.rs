//! Offline snapshots. A processed tile always takes precedence. Read a
//! pinned raw tile only when the processed file is absent and its provider
//! does not need an additional regional layer.
use super::{ancestor::Plan, surface::NEAR, Key, Roots, Supply};
use std::{
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    sync::Arc,
};

pub(super) const SIDE: usize = 512;
pub(in crate::elevation) const MAX_BODY: u64 = 2 * 1024 * 1024;
const AGE: f64 = 30. * 86400.;

/// Here only asked for what its file list proves.
type Source<'a> = Option<&'a Arc<dyn Supply>>;

pub(super) struct Files {
    processed: PathBuf,
    original: Option<PathBuf>,
    zoom: u32,
    rounds: Option<u8>,
    probe: Option<Box<Probe>>,
    lineage: Option<(i64, i64)>,
    model: Option<(i64, i64, Option<bool>)>,
}

struct Probe {
    root: PathBuf,
    x: i64,
    y: i64,
    radius: u8,
}

impl Probe {
    fn find(&self, supply: Source<'_>) -> Option<u8> {
        let fill = lidar(&self.root, 4 * self.x + 2, 4 * self.y + 2, supply)?;
        Some(if fill { self.radius } else { 0 })
    }
}

/// Recorded as missing, or not in the release's file list. A file that is
/// there but cannot be read is never absent.
pub(super) fn proven(root: &Path, path: &Path, key: Key, supply: Source<'_>) -> bool {
    super::miss::offline(root, path, key.2)
        || (supply.is_some_and(|s| s.unlisted(key)) && matches!(path.try_exists(), Ok(false)))
}

fn lidar(root: &Path, x: i64, y: i64, supply: Source<'_>) -> Option<bool> {
    // dem_lidar looks at two diagonal children of the centre z12
    // tile. A local miss cannot establish absence from the release.
    let mut absent = true;
    for offset in [0, 1] {
        let path = root
            .join("13")
            .join((2 * x + offset).to_string())
            .join(format!("{}.webp", 2 * y + offset));
        if let Some(bytes) = raw_file(&path) {
            if earth_elevation::decode(&bytes, SIDE).is_some() {
                return Some(true);
            }
            absent = false;
        } else {
            absent &= proven(root, &path, (13, 2 * x + offset, 2 * y + offset), supply);
        }
    }
    absent.then_some(false)
}

/// The fill radius of a tile row, 600 m in its own pixels (dem.hole_px).
fn rounds(zoom: u32, y: i64) -> u8 {
    let n = f64::from(1u32 << zoom);
    let turn = std::f64::consts::PI * (1. - 2. * (y as f64 + 0.5) / n);
    let metres = 40075016.686 * libm::cos(libm::atan(libm::sinh(turn))) / n / SIDE as f64;
    (600. / metres).round_ties_even().clamp(2., 24.) as u8
}

/// Zooms 0 to 9 and 11. One zoom 12 tile decides about all of their pixels.
/// Zoom 10, the survey, has tables of its own.
fn coarse(zoom: u32) -> bool {
    zoom < 12 && zoom != 10
}

#[derive(PartialEq)]
pub(super) enum Body {
    Processed(Vec<u8>),
    Original(Vec<u8>, Option<u8>),
    Ancestor(Box<Body>, Plan),
    Ground(Box<super::surface::Surface>),
}

impl Files {
    pub(super) fn new(root: &(impl Roots + ?Sized), zoom: u32, x: i64, y: i64) -> Self {
        let folder = PathBuf::from(zoom.to_string()).join(x.to_string());
        let raw = root.raw_directory(zoom, x, y);
        // At z13 and above even equatorial pixels are under 9.56 m
        // wide, so the 600 m radius always hits its 24 round cap.
        let rounds = if zoom == 10 {
            root.survey_rounds(x, y).filter(|&r| r <= 24)
        } else if coarse(zoom) {
            Some(rounds(zoom, y))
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
        let processed = root.directory(zoom, x, y);
        // Only descend through the same release and filter. A regional
        // override can apply to a parent even if it skips the child.
        let lineage = (raw.is_some()
            && (13..=16).contains(&zoom)
            && (12..zoom).all(|z| {
                let (px, py) = (x >> (zoom - z), y >> (zoom - z));
                root.directory(z, px, py) == processed
                    && (z == 12 || root.raw_directory(z, px, py) == raw)
            }))
        .then_some((x, y));
        let model = if raw.is_some() && (12..=16).contains(&zoom) {
            let (mx, my) = (x >> (zoom - 12), y >> (zoom - 12));
            (root.raw_directory(12, mx, my) == raw).then(|| (mx, my, root.lidar12(mx, my)))
        } else if raw.is_some() && coarse(zoom) {
            // The one in the middle, as in the Python server.
            let (up, half) = (12 - zoom, (1 << (12 - zoom)) / 2);
            let (mx, my) = ((x << up) + half, (y << up) + half);
            Some((mx, my, root.lidar12(mx, my)))
        } else {
            None
        };
        Self {
            lineage,
            model,
            processed: processed.join(&folder).join(format!("{y}.f32z")),
            original: raw.map(|p| p.join(&folder).join(format!("{y}.webp"))),
            zoom,
            rounds,
            probe,
        }
    }

    #[cfg(test)]
    pub(super) fn read(&self, now: f64) -> Option<Body> {
        self.read_with(now, None)
    }

    pub(super) fn read_with(&self, now: f64, supply: Source<'_>) -> Option<Body> {
        if let Some(bytes) = earth_float_cache::read_encoded_tile(&self.processed, SIDE, now, AGE) {
            return Some(Body::Processed(bytes));
        }
        // Do not disguise expired, unreadable or damaged processed files.
        let path = self.original.as_ref()?;
        if !now.is_finite() || self.processed.try_exists().ok()? || self.zoom > 16 {
            return None;
        }
        let Some(raw) = raw_file(path) else {
            return self.read_parent(now, supply);
        };
        if self.zoom == 12 {
            return self.ground_with(path.ancestors().nth(3)?, raw, supply);
        }
        if coarse(self.zoom) {
            let (mx, my, kind) = self.model?;
            let root = path.ancestors().nth(3)?;
            let lidar = kind.or_else(|| lidar(root, mx, my, supply));
            // Without a class a tile that mixes heights and holes has no answer.
            let rounds = lidar.and_then(|fill| if fill { self.rounds } else { Some(0) });
            return Some(Body::Original(raw, rounds));
        }
        // Recheck the probe outcome alongside source bytes when validating
        // overlap. It is the decision, not the child's heights, that matters.
        let rounds = self.rounds.or_else(|| self.probe.as_ref()?.find(supply));
        Some(Body::Original(raw, rounds))
    }

    #[cfg(test)]
    fn ground(&self, root: &std::path::Path, bytes: Vec<u8>) -> Option<Body> {
        self.ground_with(root, bytes, None)
    }

    fn ground_with(&self, root: &Path, bytes: Vec<u8>, supply: Source<'_>) -> Option<Body> {
        let (x, y, kind) = self.model?;
        if kind.or_else(|| lidar(root, x, y, supply))? {
            // At z12 even an equatorial pixel is under 20 m wide.
            Some(Body::Original(bytes, Some(24)))
        } else {
            Some(Body::Ground(super::surface::Surface::read(
                root, x, y, bytes,
            )?))
        }
    }

    fn read_parent(&self, now: f64, supply: Source<'_>) -> Option<Body> {
        let (x, y) = self.lineage?;
        let path = self.original.as_ref()?;
        let raw = path.ancestors().nth(3)?;
        if !proven(raw, path, (self.zoom, x, y), supply) {
            return None;
        }
        let processed = self.processed.ancestors().nth(3)?;
        for source in (12..self.zoom).rev() {
            let (px, py) = (x >> (self.zoom - source), y >> (self.zoom - source));
            let dir = PathBuf::from(source.to_string()).join(px.to_string());
            let mirror = processed.join(&dir).join(format!("{py}.f32z"));
            let original = raw.join(&dir).join(format!("{py}.webp"));
            let derived = |body| {
                Some(Body::Ancestor(
                    Box::new(body),
                    Plan {
                        source,
                        target: self.zoom,
                        x,
                        y,
                    },
                ))
            };

            // z16 always loads z15, even when the latter is itself
            // derived. z12 needs a complete ground model. At other
            // depths dev probes original coverage before loading the
            // deepest available provider tile through the mirror.
            let direct = source == 15 || source == 12;
            if direct || original.try_exists().ok()? {
                if let Some(bytes) = earth_float_cache::read_encoded_tile(&mirror, SIDE, now, AGE) {
                    return derived(Body::Processed(bytes));
                }
                if mirror.try_exists().ok()? {
                    return None;
                }
                if source == 12 {
                    return derived(self.ground_with(raw, raw_file(&original)?, supply)?);
                }
                if let Some(bytes) = raw_file(&original) {
                    return derived(Body::Original(bytes, Some(24)));
                }
            }
            if !proven(raw, &original, (source, px, py), supply) {
                return None;
            }
        }
        None
    }

    /// The two tiles that `lidar` looks at, with the folder of the originals, if
    /// no table says what this tile is made from.
    pub(super) fn children(&self) -> Option<[(&Path, Key); 2]> {
        let (x, y) = match (&self.probe, self.model) {
            (Some(probe), _) => (4 * probe.x + 2, 4 * probe.y + 2),
            (None, Some((x, y, None))) => (x, y),
            _ => return None,
        };
        let root = self.original.as_ref()?.ancestors().nth(3)?;
        Some([0, 1].map(|i| (root, (13, 2 * x + i, 2 * y + i))))
    }

    /// The keys that a supply has to bring when `read_with` has no answer, and
    /// whether it needs the file list. Err: a processed file that is too old or
    /// damaged hides the original. None: a region with another source.
    pub(super) fn needs(&self, x: i64, y: i64, now: f64) -> Option<Result<(Vec<Key>, bool), Key>> {
        self.original.as_ref()?;
        let mut above = false;
        // `read_parent` takes a processed zoom 15 or 12 without looking further.
        for zoom in [self.zoom, 15, 12].into_iter().filter(|&z| z <= self.zoom) {
            let key = (zoom, x >> (self.zoom - zoom), y >> (self.zoom - zoom));
            let mirror = self.processed.ancestors().nth(3)?;
            let mirror = mirror.join(format!("{zoom}/{}/{}.f32z", key.1, key.2));
            if matches!(mirror.try_exists(), Ok(true)) {
                if earth_float_cache::read_encoded_tile(&mirror, SIDE, now, AGE).is_none() {
                    return Some(Err(key));
                }
                above = true;
            }
        }
        if self.zoom == 10 {
            return Some(Ok((vec![(10, x, y)], self.probe.is_some())));
        }
        let (mx, my, kind) = self.model?;
        if coarse(self.zoom) {
            return Some(Ok((vec![(self.zoom, x, y)], kind.is_none())));
        }
        let around = NEAR.map(|(dx, dy)| (12, (mx + dx).rem_euclid(4096), my + dy));
        let mut keys = vec![(12, mx, my)];
        keys.extend(around.iter().filter(|key| (0..4096).contains(&key.2)));
        let count = if kind == Some(true) { 1 } else { 9 };
        keys.truncate(if above { 0 } else { count });
        let whole = self.zoom == 12 || self.lineage.is_some();
        whole.then_some(Ok((keys, self.zoom > 12 || kind.is_none())))
    }
}

/// An original that is not cut short. No proof that it can be decoded.
pub(super) fn whole(meta: &fs::Metadata) -> bool {
    meta.is_file() && (25..=MAX_BODY).contains(&meta.len())
}

pub(in crate::elevation) fn raw_file(path: &std::path::Path) -> Option<Vec<u8>> {
    if !fs::metadata(path).ok()?.is_file() {
        return None;
    }
    let file = File::open(path).ok()?;
    let meta = file.metadata().ok()?;
    if !whole(&meta) {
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
            Self::Ground(surface) => surface.capacity(),
            Self::Ancestor(body, _) => std::mem::size_of::<Self>() + body.capacity(),
        }
    }
    pub(super) fn decode(&self) -> Option<Vec<f32>> {
        match self {
            Self::Processed(b) => earth_float_cache::unpack(b).ok(),
            Self::Ground(surface) => surface.decode(),
            Self::Ancestor(body, plan) => {
                let mut tile = body.decode()?;
                plan.apply(&mut tile);
                Some(tile)
            }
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
    fn ancestor_requires_an_unbroken_chain_and_a_matching_source() {
        struct Pack(PathBuf, bool);
        impl Roots for Pack {
            fn directory(&self, _: u32, _: i64, _: i64) -> &std::path::Path {
                &self.0
            }
            fn raw_directory(&self, z: u32, _: i64, _: i64) -> Option<&std::path::Path> {
                (!(self.1 && z == 14)).then_some(&self.0)
            }
        }
        let dir = std::env::temp_dir().join(format!(
            "anc-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let pack = Pack(dir.clone(), false);
        let leaf = Files::new(&pack, 16, 80, 48);
        let write = |path: &str, bytes: &[u8]| {
            let file = dir.join(path);
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(file, bytes).unwrap();
        };
        let mirror = |v: f32| earth_float_cache::pack(&vec![v; SIDE * SIDE], 1).unwrap();
        write("12/5/3.f32z", &mirror(12.));
        write("16/80/_misses", b"48 1\n");
        write("15/40/_misses", b"24 1\n");
        write("13/10/_misses", b"6 1\n");
        assert!(leaf.read(0.).is_none());
        write("14/20/_misses", b"12 1\n");
        let from_ground = leaf.read(0.).unwrap();
        assert!(from_ground.decode().unwrap().iter().all(|&z| z == 12.));
        assert!(leaf.read(1e12).is_none());
        assert!(Files::new(&Pack(dir.clone(), true), 16, 80, 48)
            .read(0.)
            .is_none());
        assert!(Files::new(&dir, 16, 80, 48).read(0.).is_none());
        // A mirrored intermediate tile is not proof of raw coverage.
        write("14/20/12.f32z", &mirror(14.));
        assert!(leaf.read(0.).unwrap() == from_ground);
        // z16 uses a loaded z15 unconditionally. Revalidation must
        // distinguish that from the previous two-stage path.
        write("15/40/24.f32z", &mirror(15.));
        let direct = leaf.read(0.).unwrap();
        assert!(direct != from_ground);
        assert_eq!(direct.decode().unwrap()[0], 15.);
        write("15/40/24.f32z", b"bad");
        assert!(leaf.read(0.).is_none());
        write("16/80/48.f32z", &mirror(16.));
        assert_eq!(leaf.read(0.).unwrap().decode().unwrap()[0], 16.);
        fs::remove_dir_all(dir).unwrap();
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
            lineage: None,
            model: None,
        };
        let original = files.read(0.).unwrap();
        files.zoom = 12;
        files.model = Some((5, 3, None));
        assert!(files.ground(&dir, fs::read(&path).unwrap()).is_none());
        fs::create_dir_all(dir.join("13/11")).unwrap();
        fs::copy(&path, dir.join("13/11/7.webp")).unwrap();
        assert!(files.ground(&dir, fs::read(&path).unwrap()).unwrap() == original);
        files.model = Some((5, 3, Some(false)));
        assert!(files.ground(&dir, fs::read(&path).unwrap()).is_none());
        files.model = None;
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

    #[test]
    fn every_fill_radius_matches_dev() {
        // dem.hole_px of dev c329067d for all rows of zoom 0, then 1, up to 11.
        let rows = (0..12).flat_map(|zoom| (0..1i64 << zoom).map(move |y| rounds(zoom, y)));
        assert_eq!(
            format!("{:x}", Sha256::digest(rows.collect::<Vec<_>>())),
            "5ccf4837bd9607c08c1a83a6e285fd76f2926fc131f789eb5727a041a04c713b"
        );
    }

    /// One folder, and the class of the zoom 12 tile in the middle. Every other
    /// one has the opposite class.
    struct Coarse(PathBuf, (i64, i64), Option<bool>);

    impl Roots for Coarse {
        fn directory(&self, _: u32, _: i64, _: i64) -> &Path {
            &self.0
        }
        fn raw_directory(&self, _: u32, _: i64, _: i64) -> Option<&Path> {
            Some(&self.0)
        }
        fn lidar12(&self, x: i64, y: i64) -> Option<bool> {
            if (x, y) == self.1 {
                self.2
            } else {
                Some(self.2 != Some(true))
            }
        }
    }

    /// A file list with these depths of all cells.
    struct Depth(u32);

    impl Supply for Depth {
        fn unlisted(&self, key: Key) -> bool {
            key.0 > self.0
        }
        fn prepare(
            &self,
            _: &[Key],
            _: bool,
            _: &dyn Fn() -> bool,
        ) -> Result<(), super::super::Refused> {
            panic!("the reader asks for nothing")
        }
        fn blocked(&self, _: Key) {}
    }

    #[test]
    fn a_coarse_tile_is_filled_only_as_its_middle_says() {
        // 100 m with three holes, 4, 32 and 36 pixels wide. The radius is 2 at
        // zoom 3 and 16 at zoom 11: a hole fills from both sides or not at all.
        let mut rgb = [128, 100, 0].repeat(SIDE * SIDE);
        for (i, pixel) in rgb.chunks_mut(3).enumerate() {
            if matches!(i % SIDE, 50..54 | 100..132 | 200..236) {
                pixel[1] = 0;
            }
        }
        let mut image = Vec::new();
        let mut encoder = png::Encoder::new(&mut image, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&rgb).unwrap();
        writer.finish().unwrap();

        let dir = std::env::temp_dir().join(format!("earth-coarse-{}", std::process::id()));
        // Left by a failed run of the same id, its zoom 13 would decide here.
        let _ = fs::remove_dir_all(&dir);
        let put = |name: &str, bytes: &[u8]| {
            let path = dir.join(name);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, bytes).unwrap();
        };
        for ((zoom, x, y), middle, filled) in [
            ((11, 1100, 1023), (2201, 2047), [100., 100., 0.]),
            ((3, 5, 4), (2816, 2304), [100., 0., 0.]),
        ] {
            put(&format!("{zoom}/{x}/{y}.webp"), &image);
            let read = |class, list: Option<u32>| {
                let list = list.map(|depth| Arc::new(Depth(depth)) as Arc<dyn Supply>);
                let files = Files::new(&Coarse(dir.clone(), middle, class), zoom, x, y);
                let tile = files.read_with(0., list.as_ref()).unwrap().decode();
                tile.map(|t| [t[52], t[116], t[218]])
            };
            let (raw, filled) = (Some([0.; 3]), Some(filled));
            let child = |i: i64| {
                let (cx, cy) = (2 * middle.0 + i, 2 * middle.1 + i);
                (
                    format!("13/{cx}/{cy}.webp"),
                    format!("13/{cx}/_misses"),
                    format!("{cy} 1\n"),
                )
            };
            let ((first, misses, row), (second, misses2, row2)) = (child(0), child(1));
            // Not known, or a list says that finer tiles exist: no answer.
            assert_eq!(read(None, None), None);
            assert_eq!(read(None, Some(13)), None);
            assert_eq!(read(None, Some(12)), raw);
            put(&misses, row.as_bytes());
            assert_eq!(read(None, None), None, "one of two");
            put(&misses2, row2.as_bytes());
            assert_eq!(read(None, None), raw);
            // A damaged one is neither there nor absent.
            put(&second, b"damaged");
            assert_eq!(read(None, None), None);
            assert_eq!(read(None, Some(12)), None);
            put(&second, &image);
            assert_eq!(read(None, None), filled);
            fs::remove_file(dir.join(&second)).unwrap();
            put(&first, &image);
            assert_eq!(read(None, None), filled);
            // The class counts more than what is on disk.
            assert_eq!(read(Some(false), None), raw);
            fs::remove_file(dir.join(&first)).unwrap();
            assert_eq!(read(Some(true), Some(12)), filled);
        }
        fs::remove_dir_all(dir).unwrap();
    }
}
