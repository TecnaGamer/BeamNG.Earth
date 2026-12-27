//! Session-local FIFO of successful terrain maxima. Keep only the answer,
//! never the decoded DEM pixels. Workers retry missing tiles on a later pose.
use super::derive::Point;
use crate::elevation::mirror::{Roots, Window};
use earth_world::terrain::resident::CellPeak;
use std::collections::VecDeque;

const LIMIT: usize = 512;
#[derive(Default)]
pub struct Relief(VecDeque<(Point, i64)>);

impl Relief {
    pub const MAX_MIB: usize = CellPeak::MAX_TILES;

    pub fn pinned(&mut self, root: &impl Roots, cell: Point, mib: usize, now: f64) -> Option<i64> {
        self.lookup(cell, || {
            if mib == 0 {
                return None;
            }
            let peak = CellPeak::new(cell.0, cell.1).ok()?;
            let window = Window::pinned(
                root,
                CellPeak::ZOOM,
                peak.cells(),
                mib.min(Self::MAX_MIB),
                now,
            )
            .ok()?;
            peak.maximum(&window.tiles().ok()?).ok().flatten()
        })
    }

    fn lookup(&mut self, cell: Point, sample: impl FnOnce() -> Option<i64>) -> Option<i64> {
        if let Some((_, value)) = self.0.iter().rev().find(|(key, _)| *key == cell) {
            return Some(*value);
        }
        let value = sample()?;
        if self.0.len() == LIMIT {
            self.0.pop_front();
        }
        self.0.push_back((cell, value));
        Some(value)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn failed_reads_retry_and_hits_do_not_promote() {
        let mut cache = Relief::default();
        for _ in 0..3 {
            assert_eq!(cache.lookup((0., 0.), || None), None);
        }
        for i in 0..LIMIT {
            assert_eq!(
                cache.lookup((0., i as f64 / 10.), || Some(i as i64)),
                Some(i as i64)
            );
        }
        assert_eq!(cache.lookup((-0., 0.), || panic!()), Some(0));
        cache.lookup((0., -1.), || Some(1));
        assert_eq!(cache.lookup((0., 0.), || Some(100)), Some(100));
        assert_eq!(cache.0.len(), LIMIT);
    }

    /// A folder with original tiles only, all of one class.
    struct Raw(std::path::PathBuf, Option<bool>);

    impl Roots for Raw {
        fn directory(&self, _: u32, _: i64, _: i64) -> &std::path::Path {
            &self.0
        }
        fn raw_directory(&self, _: u32, _: i64, _: i64) -> Option<&std::path::Path> {
            Some(&self.0)
        }
        fn lidar12(&self, _: i64, _: i64) -> Option<bool> {
            self.1
        }
    }

    #[test]
    fn original_tiles_give_the_same_peak_as_in_python() {
        // Ridges of 10 to 249 m with holes between them, in every tile.
        let mut rgb = [128, 0, 0].repeat(512 * 512);
        for (i, pixel) in rgb.chunks_mut(3).enumerate() {
            let (x, y) = (i % 512, i / 512);
            if x % 12 == 0 || y % 40 == 0 {
                pixel[1] = ((3 * x + 5 * y) % 240 + 10) as u8;
            }
        }
        let mut image = Vec::new();
        let mut encoder = png::Encoder::new(&mut image, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&rgb).unwrap();
        writer.finish().unwrap();
        let dir = std::env::temp_dir().join(format!("earth-relief-{}", std::process::id()));
        // snow.cell_relief of dev c329067d with the class of the place: filled
        // in 9 and in 5 rounds, and as it is. Without a class there is no answer.
        for (cell, (x, y), class, peak) in [
            ((64.2, -21.9), (224, 135), Some(true), Some(249)),
            ((-38.7, 176.1), (506, 315), Some(true), Some(245)),
            ((38., 23.7), (289, 197), Some(false), Some(231)),
            ((38., 23.7), (289, 197), None, None),
        ] {
            for (x, y) in (-1..2).flat_map(|i| (-1..2).map(move |j| (x + i, y + j))) {
                let column = dir.join(format!("9/{x}"));
                std::fs::create_dir_all(&column).unwrap();
                std::fs::write(column.join(format!("{y}.webp")), &image).unwrap();
            }
            let root = Raw(dir.clone(), class);
            let found = Relief::default().pinned(&root, cell, Relief::MAX_MIB, 0.);
            assert_eq!(found, peak, "{cell:?} {class:?}");
        }
        std::fs::remove_dir_all(dir).unwrap();
    }
}
