//! Cached, native-size Terrarium bodies supplied to world workers by the
//! provider. No I/O on the session thread or network fallback during sampling.
pub mod aside;
pub mod canada;
#[cfg(feature = "map-tiles")]
pub mod fetch;
pub mod mirror;

use earth_world::terrain::resident::TileSource;
use std::sync::OnceLock;

/// One immutable version of a tile. Keep this in the caller's bounded
/// working set for as long as neighbouring blocks can share its pixels.
/// A new download gets a fresh cell even if the previous body was corrupt.
pub struct Tile<'a> {
    body: &'a [u8],
    pixels: OnceLock<Option<Vec<f32>>>,
}

impl<'a> Tile<'a> {
    pub fn new(body: &'a [u8]) -> Self {
        Self {
            body,
            pixels: OnceLock::new(),
        }
    }
}

impl TileSource for Tile<'_> {
    fn heights(&self) -> Option<&[f32]> {
        self.pixels
            .get_or_init(|| earth_elevation::decode(self.body, 512))
            .as_deref()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world::{
        geodesy::Frame,
        terrain::resident::{Error, Tiles},
    };

    fn image(rgb: [u8; 3]) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        encoder.set_depth(png::BitDepth::Eight);
        encoder
            .write_header()
            .unwrap()
            .write_image_data(&rgb.repeat(512 * 512))
            .unwrap();
        bytes
    }

    #[test]
    fn decode_only_read_tiles_and_share_pixels_across_jobs() {
        let bodies = [0, 20, 10, 30].map(|g| image([128, g, 0]));
        let encoded = bodies.each_ref().map(|body| Tile::new(body));
        let unused = Tile::new(b"unrelated");
        let mut grid = Tiles::new(15).unwrap();
        for (i, t) in encoded.iter().enumerate() {
            grid.insert_source([32767, 0][i % 2], 16383 + (i / 2) as i64, t)
                .unwrap();
        }
        grid.insert_source(1, 16383, &unused).unwrap();
        let frame = Frame::new(0., 180., 0.);
        let run = || {
            grid.block(&frame, (0., 0.), 1., 4, 1. / 1024., || false)
                .unwrap()
        };
        assert!(matches!(
            grid.block(&frame, (0., 0.), 1., 4, 1. / 1024., || true),
            Err(Error::Cancelled)
        ));
        assert!(encoded.iter().all(|tile| tile.pixels.get().is_none()));
        std::thread::scope(|s| {
            let first = s.spawn(run);
            let second = run();
            let first = first.join().unwrap();
            assert_eq!(first.samples(), second.samples());
            // The independently captured dev block straddles four tiles.
            assert_eq!(
                first.samples(),
                [
                    18432, 20098, 28672, 37246, 17628, 19294, 27868, 36442, 13312, 14978, 23552,
                    32126, 8996, 10662, 19236, 27810
                ]
            );
        });
        assert!(unused.pixels.get().is_none());
        for tile in &encoded {
            let first = tile.pixels.get().unwrap().as_ref().unwrap();
            assert_eq!(first.as_ptr(), tile.heights().unwrap().as_ptr());
        }
    }

    #[test]
    fn truncated_input_never_becomes_sea_level() {
        let bad = Tile::new(b"partial");
        let mut grid = Tiles::new(10).unwrap();
        grid.insert_source(511, 512, &bad).unwrap();
        assert_eq!(
            grid.survey(&Frame::new(0., 0., 0.), 1024., || false),
            Err(Error::Missing {
                zoom: 10,
                x: 511,
                y: 512
            })
        );
        assert!(matches!(bad.pixels.get(), Some(None)));
    }
}
