//! Persisted surface indices and the subset visible to one BeamNG block.
//! A road tunnel cuts the Torque grid, never the fallback PNG masks.
use earth_world::terrain::Grid;
use std::io::{self, Write};

pub(super) type Material = (&'static str, &'static str);

// Indices are part of the on-disk cache format. Append only.
pub(super) const MATERIALS: [Material; 21] = [
    ("bngEarthGroundAsphalt", "ASPHALT_OLD"),
    ("bngEarthGroundGrass", "GRASS"),
    ("bngEarthGroundDusty", "DIRT_DUSTY"),
    ("bngEarthGroundLoose", "DIRT_DUSTY_LOOSE"),
    ("bngEarthGroundRock", "ROCK"),
    ("bngEarthGroundSnow", "SNOW"),
    ("bngEarthGroundMud", "MUD"),
    ("bngEarthGroundCobble", "COBBLESTONE"),
    ("bngEarthGroundLawn", "GRASS"),
    ("bngEarthGroundGolfRough", "GRASS"),
    ("bngEarthGroundGolfFairway", "GRASS"),
    ("bngEarthGroundGolfGreen", "GRASS"),
    ("bngEarthGroundGolfBunker", "SAND"),
    ("bngEarthGroundPavers", "ASPHALT_OLD"),
    ("bngEarthGroundBrick", "COBBLESTONE"),
    ("beamngEarthDirt", "DIRT"),
    ("bngEarthGroundForest", "GRASS"),
    ("bngEarthGroundDryGrass", "GRASS"),
    ("bngEarthGroundCrop", "DIRT"),
    ("bngEarthGroundSand", "SAND"),
    ("bngEarthGroundBush", "DIRT"),
];

const LOOSE: usize = 3;
const SNOW: usize = 5;
const LAWN: usize = 8;
pub(super) const DIRT: usize = 15;
const SNOW_FROM: [usize; 15] = [1, 2, 3, 4, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19, 20];

/// One sample per height, starting at the southwest corner. Borrow the
/// original indices even if the block contains tunnel holes.
#[derive(Clone, Copy)]
pub struct Surface<'a> {
    pub indices: &'a [u8],
    pub holes: Option<&'a [bool]>,
    pub deep_snow: bool,
}

#[derive(Clone, Copy)]
pub(super) struct Layers<'a> {
    side: usize,
    surface: Surface<'a>,
}

impl Grid<u8> for Layers<'_> {
    fn shape(&self) -> (usize, usize) {
        (self.side, self.side)
    }
    fn at(&self, y: usize, x: usize) -> u8 {
        let i = y * self.side + x;
        if self.surface.holes.is_some_and(|h| h[i]) {
            255
        } else {
            self.surface.indices[i]
        }
    }
}

impl<'a> Surface<'a> {
    pub(super) fn prepare(self, side: usize) -> io::Result<(Layers<'a>, Vec<u8>)> {
        let invalid = || io::Error::from(io::ErrorKind::InvalidInput);
        if side.checked_mul(side) != Some(self.indices.len())
            || self.holes.is_some_and(|h| h.len() != self.indices.len())
        {
            return Err(invalid());
        }
        let mut used = [false; MATERIALS.len()];
        for (i, &id) in self.indices.iter().enumerate() {
            let slot = used.get_mut(id as usize).ok_or_else(invalid)?;
            if !self.holes.is_some_and(|h| h[i]) {
                *slot = true;
            }
        }
        // The photo pass can replace lawn and snow later. Deep winter
        // adds snow *after* listing, so it doesn't itself introduce loose.
        used[DIRT] |= used[LAWN];
        used[LOOSE] |= used[SNOW];
        let snow = self.deep_snow && SNOW_FROM.iter().any(|&id| used[id]);
        if !used.contains(&true) {
            used[DIRT] = true;
        }
        if snow {
            used[SNOW] = true;
        }
        let ids = (0..MATERIALS.len())
            .filter(|&id| id != DIRT)
            .chain([DIRT])
            .filter(|&id| used[id])
            .map(|id| id as u8)
            .collect();
        Ok((
            Layers {
                side,
                surface: self,
            },
            ids,
        ))
    }
}

impl Layers<'_> {
    /// Only encode slots the game receives. Reuse one row, including for
    /// empty replacement masks, instead of allocating a full image per slot.
    pub(super) fn mask(
        &self,
        out: impl Write,
        id: u8,
        cancel: &impl Fn() -> bool,
    ) -> io::Result<()> {
        let n = self.side;
        let mut encoder = png::Encoder::new(out, n as u32, n as u32);
        encoder.set_color(png::ColorType::Grayscale);
        encoder.set_depth(png::BitDepth::Eight);
        encoder.set_compression(png::Compression::Fast);
        encoder.set_filter(png::FilterType::NoFilter);
        let mut writer = encoder.write_header()?;
        let mut stream = writer.stream_writer_with_size(64 * 1024)?;
        let mut row = vec![0; n];
        for source in self.surface.indices.rchunks_exact(n) {
            if cancel() {
                return Err(io::ErrorKind::Interrupted.into());
            }
            for (dst, &sample) in row.iter_mut().zip(source) {
                *dst = u8::from(sample == id).wrapping_neg();
            }
            stream.write_all(&row)?;
        }
        stream.finish()?;
        writer.finish()?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn post_hole_slots_reserve_only_reachable_replacements() {
        let listing = |indices: &[u8], holes: Option<&[bool]>, deep_snow: bool| {
            Surface {
                indices,
                holes,
                deep_snow,
            }
            .prepare(2)
            .map(|(_, ids)| ids)
        };
        assert_eq!(
            listing(&[5, 8, 20, 20], None, false).unwrap(),
            [3, 5, 8, 20, 15]
        );
        assert_eq!(
            listing(&[5, 8, 20, 20], Some(&[true, false, false, false]), true).unwrap(),
            [5, 8, 20, 15]
        );
        assert_eq!(listing(&[5; 4], Some(&[true; 4]), true).unwrap(), [15]);
        assert_eq!(
            listing(&[0, 7, 13, 14], None, true).unwrap(),
            [0, 7, 13, 14]
        );
        assert!(listing(&[255; 4], None, false).is_err());
        assert!(listing(&[0; 3], None, false).is_err());
        assert!(listing(&[0; 4], Some(&[]), false).is_err());
    }
}
