//! The raw z12 surface needs a 96-pixel border for morphology. Keep the
//! original compressed inputs for exact validation before reusing a block.
use super::local::{raw_file, SIDE};
use std::path::Path;

const M: usize = 96;
const WIDTH: usize = SIDE + 2 * M;
pub(super) const NEAR: [(i64, i64); 8] = [
    (-1, -1),
    (0, -1),
    (1, -1),
    (-1, 0),
    (1, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
];

#[derive(PartialEq)]
enum Edge {
    Ocean,
    Polar,
    Tile(Vec<u8>),
}

#[derive(PartialEq)]
pub(super) struct Surface {
    center: Vec<u8>,
    y: i64,
    edges: Vec<Edge>,
}

impl Surface {
    pub(super) fn read(root: &Path, x: i64, y: i64, center: Vec<u8>) -> Option<Box<Self>> {
        let mut edges = Vec::with_capacity(8);
        let level = root.join("12");
        for (dx, dy) in NEAR {
            let row = y + dy;
            if !(0..4096).contains(&row) {
                edges.push(Edge::Polar);
                continue;
            }
            let path = level
                .join((x + dx).rem_euclid(4096).to_string())
                .join(format!("{row}.webp"));
            edges.push(if let Some(tile) = raw_file(&path) {
                Edge::Tile(tile)
            } else if super::miss::offline(root, &path, row) {
                Edge::Ocean
            } else {
                return None;
            });
        }
        Some(Box::new(Self { center, y, edges }))
    }
    pub(super) fn capacity(&self) -> usize {
        std::mem::size_of::<Self>()
            + self.center.capacity()
            + self.edges.capacity() * std::mem::size_of::<Edge>()
            + self
                .edges
                .iter()
                .map(|e| {
                    if let Edge::Tile(bytes) = e {
                        bytes.capacity()
                    } else {
                        0
                    }
                })
                .sum::<usize>()
    }

    fn context(&self) -> Option<Vec<f32>> {
        let mut padded = vec![0f32; WIDTH * WIDTH];
        let center = earth_elevation::decode(&self.center, SIDE)?;
        for (r, row) in center.as_chunks::<SIDE>().0.iter().enumerate() {
            let start = (r + M) * WIDTH + M;
            padded[start..start + SIDE].copy_from_slice(row);
        }
        for ((dx, dy), edge) in NEAR.into_iter().zip(&self.edges) {
            let (x0, x1, sx) = range(dx);
            let (y0, y1, sy) = range(dy);
            match edge {
                Edge::Ocean => {}
                // Only the map boundaries replicate the centre's edge.
                // In a polar corner both coordinates are clamped.
                Edge::Polar => {
                    for y in y0..y1 {
                        let r = y.saturating_sub(M).min(SIDE - 1);
                        for x in x0..x1 {
                            padded[y * WIDTH + x] =
                                center[r * SIDE + x.saturating_sub(M).min(SIDE - 1)];
                        }
                    }
                }
                Edge::Tile(bytes) => {
                    let tile = earth_elevation::decode(bytes, SIDE)?;
                    for y in y0..y1 {
                        let start = (sy + y - y0) * SIDE + sx;
                        padded[y * WIDTH + x0..y * WIDTH + x1]
                            .copy_from_slice(&tile[start..start + x1 - x0]);
                    }
                }
            }
        }
        Some(padded)
    }
    pub(super) fn decode(&self) -> Option<Vec<f32>> {
        earth_world::terrain::surface::ground(&self.context()?, self.y)
    }
}

fn range(delta: i64) -> (usize, usize, usize) {
    match delta {
        -1 => (0, M, SIDE - M),
        0 => (M, M + SIDE, 0),
        _ => (M + SIDE, WIDTH, 0),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn polar_padding_wraps_only_in_range_rows_and_rechecks_edges() {
        let dir = std::env::temp_dir().join(format!(
            "surface-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let level = dir.join("12");
        for x in [4095, 0, 1] {
            let column = level.join(x.to_string());
            fs::create_dir_all(&column).unwrap();
            fs::write(column.join("1.404"), []).unwrap();
        }
        let east = level.join("1/0.404");
        fs::write(&east, []).unwrap();
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, 512, 512);
        encoder.set_color(png::ColorType::Rgb);
        encoder.set_depth(png::BitDepth::Eight);
        let rgb: Vec<_> = (0..SIDE * SIDE)
            .flat_map(|i| [128, (i % SIDE) as u8, (i / SIDE) as u8])
            .collect();
        encoder
            .write_header()
            .unwrap()
            .write_image_data(&rgb)
            .unwrap();
        let west = level.join("4095/0.webp");
        fs::write(&west, &bytes).unwrap();
        let read = || Surface::read(&dir, 0, 0, bytes.clone());
        let source = read().unwrap();
        let grid = source.context().unwrap();
        assert_eq!(grid[M + 73], 73.);
        assert_eq!(grid[M + SIDE], 255.);
        assert_eq!(grid[0], 0.);
        assert_eq!(grid[(M + 64) * WIDTH], 160.25);
        assert_eq!(grid[(M + 64) * WIDTH + M - 1], 255.25);
        assert_eq!(grid[(M + 64) * WIDTH + M + SIDE], 0.);
        assert_eq!(grid[(M + SIDE) * WIDTH + M + 1], 0.);
        fs::remove_file(&east).unwrap();
        assert!(read().is_none());
        fs::write(&east, []).unwrap();
        assert!(read().unwrap() == source);
        fs::write(&west, b"corrupt").unwrap();
        assert!(read().is_none());
        fs::write(&west, [0u8; 32]).unwrap();
        let changed = read().unwrap();
        assert!(changed != source);
        assert!(changed.context().is_none());
        fs::remove_dir_all(&dir).unwrap();
    }
}
