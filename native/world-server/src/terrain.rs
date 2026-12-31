//! Physics terrain on the global height lattice. Rows start in the south.
//! The caller owns staging, atomic publication and Windows retry policy.
#[path = "../../earthfast/src/host/farstate/delivery.rs"]
pub mod far_delivery;
use std::io::{self, Write};
#[path = "../../earthfast/src/gutter/core.rs"]
pub mod gutter;
pub mod anchor;
#[path = "../../earthfast/src/farpvs/camera.rs"]
pub mod camera;
pub mod cover;
#[path = "../../earthfast/src/farcover/core.rs"]
pub mod far_overlap;
pub mod fold;
#[path = "../../earthfast/src/mapscreen/core.rs"]
pub mod mapscreen;
pub mod lattice;
#[path = "../../earthfast/src/tilevotes/core.rs"]
pub mod tilevotes;
pub mod read;
#[path = "../../earthfast/src/rockmask/core.rs"]
pub mod rockmask;
#[path = "../../earthfast/src/relief/core.rs"]
pub mod relief;
#[path = "../../earthfast/src/host/farstate/jobs.rs"]
pub mod far_jobs;
pub mod resident;
#[path = "../../earthfast/src/photobudget/core.rs"]
pub mod photobudget;
pub mod roads;
#[path = "../../earthfast/src/farhorizon/sight.rs"]
pub mod sight;
pub mod slope;
#[path = "../../earthfast/src/skirtuv/core.rs"]
pub mod skirtuv;
pub mod surface;
#[path = "../../earthfast/src/farpvs/prepare/core.rs"]
pub mod visibility;
pub mod zoom;
#[path = "../../earthfast/src/warm/core.rs"]
pub mod warm;

#[path = "../../earthfast/src/farpvs/sizing.rs"]
pub mod sizing;

#[derive(Clone, Copy)]
pub struct Quantizer {
    scale: f64,
    offset: f64,
}

#[path = "../../earthfast/src/clifftone/core.rs"]
pub mod clifftone;

impl Quantizer {
    pub fn new(q: f64, base: f64) -> Self {
        let scale = 1. / q;
        Self {
            scale,
            offset: (base * scale).round_ties_even(),
        }
    }
    pub fn sample(self, height: f64) -> u16 {
        ((height * self.scale).round_ties_even() - self.offset) as u16
    }
}

#[path = "../../earthfast/src/clifffar/selection.rs"]
pub mod cliff_selection;

pub fn params(
    lo: f64,
    hi: f64,
    minimum: f64,
    ladder: &[f64],
    step: f64,
    margin: f64,
) -> Result<(f64, f64, f64), &'static str> {
    let last = *ladder.last().ok_or("empty terrain quantum ladder")?;
    if !lo.is_finite() {
        return Err("terrain minimum must be finite");
    }
    let base = ((lo - margin) / step).floor() * step;
    let q = ladder
        .iter()
        .copied()
        .find(|&v| v >= minimum && hi - base <= 65534. * v)
        .unwrap_or(last);
    Ok((q, base, q * 65536.))
}

#[path = "../../earthfast/src/rockuv/core.rs"]
pub mod rockuv;

/// A row-major, strided or computed field. A contiguous little-endian
/// height field may supply its encoded bytes to skip a conversion pass.
pub trait Grid<T> {
    fn shape(&self) -> (usize, usize);
    fn at(&self, y: usize, x: usize) -> T;
    fn copy_row(&self, y: usize, out: &mut [T]) {
        for (x, sample) in out.iter_mut().enumerate() {
            *sample = self.at(y, x);
        }
    }
    fn little_endian(&self) -> Option<&[u8]> {
        None
    }
}

#[path = "../../earthfast/src/cliffweight/core.rs"]
pub mod cliffweight;

impl<T: Copy, const N: usize> Grid<T> for [[T; N]; N] {
    fn shape(&self) -> (usize, usize) {
        (N, N)
    }
    fn at(&self, y: usize, x: usize) -> T {
        self[y][x]
    }
}

#[path = "../../earthfast/src/rockgrid/core.rs"]
pub mod rockgrid;

const HOLE: u8 = 255;

#[path = "../../earthfast/src/rockbands/core.rs"]
pub mod rockbands;

/// Torque v9 writer. Validate all metadata before opening a destination.
pub struct Terrain<'a, H, L> {
    size: usize,
    grid: H,
    layers: Option<L>,
    materials: &'a [String],
    local_id: [u8; 256],
}

impl<'a, H: Grid<u16>, L: Grid<u8>> Terrain<'a, H, L> {
    pub fn new(
        grid: H,
        layers: Option<L>,
        materials: &'a [String],
        source_ids: Option<&[u8]>,
    ) -> Result<Self, &'static str> {
        let (size, w) = grid.shape();
        if size == 0
            || size > u32::MAX as usize
            || size != w
            || size
                .checked_mul(size)
                .and_then(|n| n.checked_mul(2))
                .is_none()
            || layers.as_ref().is_some_and(|v| v.shape() != (size, size))
        {
            return Err("terrain heights and layers must be matching square grids");
        }
        if materials.iter().any(|s| s.len() > 255) {
            return Err("terrain material name exceeds 255 bytes");
        }
        let mut local_id = [HOLE; 256];
        if let Some(ids) = source_ids {
            if ids.len() != materials.len() || ids.len() > 255 {
                return Err("material IDs must match the terrain file listing");
            }
            for (local, &id) in ids.iter().enumerate() {
                local_id[id as usize] = local as u8;
            }
        } else {
            local_id = std::array::from_fn(|i| i as u8);
        }
        Ok(Self {
            size,
            grid,
            layers,
            materials,
            local_id,
        })
    }

    /// Hand a committed file to the game only after the final material name.
    pub fn publish(&self, path: &std::path::Path) -> io::Result<()> {
        crate::staging::publish_game(path, |file| self.write(io::BufWriter::new(file)))
    }

    pub fn write(&self, mut out: impl Write) -> io::Result<()> {
        let n = self.size;
        out.write_all(&[9])?;
        out.write_all(&(n as u32).to_le_bytes())?;
        let mut row =
            if let Some(bytes) = self.grid.little_endian().filter(|b| b.len() == n * n * 2) {
                out.write_all(bytes)?;
                vec![HOLE; n]
            } else {
                let mut row = vec![0; n * 2];
                let mut heights = vec![0; n];
                for y in 0..n {
                    self.grid.copy_row(y, &mut heights);
                    for (value, dst) in heights.iter().zip(row.as_chunks_mut::<2>().0) {
                        *dst = value.to_le_bytes();
                    }
                    out.write_all(&row)?;
                }
                row.truncate(n);
                row.fill(HOLE);
                row
            };
        // First and last rows, and both outside columns, are always holes.
        out.write_all(&row)?;
        if n > 2 {
            let inside = &mut row[1..n - 1];
            if let Some(layers) = &self.layers {
                for y in 1..n - 1 {
                    for (x, dst) in row[1..n - 1].iter_mut().enumerate() {
                        *dst = self.local_id[layers.at(y, x + 1) as usize];
                    }
                    out.write_all(&row)?;
                }
            } else {
                inside.fill(0);
                for _ in 1..n - 1 {
                    out.write_all(&row)?;
                }
            }
            row.fill(HOLE);
        }
        if n > 1 {
            out.write_all(&row)?;
        }
        out.write_all(&(self.materials.len() as u32).to_le_bytes())?;
        for name in self.materials {
            out.write_all(&[name.len() as u8])?;
            out.write_all(name.as_bytes())?;
        }
        out.flush()
    }
}

// Visual rock mesh fields shared with the detailed terrain builder.
#[path = "../../earthfast/src/wallfield/core.rs"]
pub mod wallfield;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quantization_snaps_half_steps_before_subtracting_the_base() {
        let q = Quantizer::new(0.25, -1.);
        assert_eq!(
            [-2., -0.625, -0.375, 0.125, 0.375, 20000.].map(|n| q.sample(n)),
            [0, 2, 2, 4, 6, 65535]
        );
        assert_eq!(
            params(-1., 100., 1. / 1024., &[1. / 1024., 1. / 512.], 8., 8.),
            Ok((1. / 512., -16., 128.))
        );
        assert!(params(f64::NAN, 0., 1., &[1.], 8., 8.).is_err());
        assert!(params(0., 0., 1., &[], 8., 8.).is_err());
    }

    #[test]
    fn v9_preserves_height_order_and_remaps_only_the_interior() {
        let z = [
            [0u16, 1, 2, 3],
            [4, 5, 6, 7],
            [8, 9, 10, 11],
            [12, 13, 14, 65535],
        ];
        let ids = [[0u8; 4], [0, 3, 7, 0], [0, 22, 3, 0], [0; 4]];
        let mut data = Vec::new();
        Terrain::new(z, Some(ids), &["é".into(), "B".into()], Some(&[7, 3]))
            .unwrap()
            .write(&mut data)
            .unwrap();
        assert_eq!(&data[..5], &[9, 4, 0, 0, 0]);
        assert_eq!(
            &data[5..37],
            z.into_iter()
                .flatten()
                .flat_map(u16::to_le_bytes)
                .collect::<Vec<_>>()
        );
        assert_eq!(
            &data[37..53],
            &[255, 255, 255, 255, 255, 1, 0, 255, 255, 255, 1, 255, 255, 255, 255, 255]
        );
        assert_eq!(&data[53..], &[2, 0, 0, 0, 2, 0xc3, 0xa9, 1, b'B']);
    }

    #[test]
    fn preencoded_heights_skip_sample_reads_and_preserve_tiny_borders() {
        struct Encoded;
        impl Grid<u16> for Encoded {
            fn shape(&self) -> (usize, usize) {
                (1, 1)
            }
            fn at(&self, _: usize, _: usize) -> u16 {
                panic!("unnecessary sample read")
            }
            fn little_endian(&self) -> Option<&[u8]> {
                Some(&[0x34, 0x12])
            }
        }
        let mut data = Vec::new();
        Terrain::new(Encoded, None::<[[u8; 1]; 1]>, &[], None)
            .unwrap()
            .write(&mut data)
            .unwrap();
        assert_eq!(data, [9, 1, 0, 0, 0, 0x34, 0x12, 255, 0, 0, 0, 0]);
        for n in [2, 3] {
            let mut data = Vec::new();
            if n == 2 {
                Terrain::new([[0; 2]; 2], None::<[[u8; 2]; 2]>, &[], None)
                    .unwrap()
                    .write(&mut data)
                    .unwrap();
            } else {
                Terrain::new([[0; 3]; 3], None::<[[u8; 3]; 3]>, &[], None)
                    .unwrap()
                    .write(&mut data)
                    .unwrap();
            }
            let layers = &data[5 + 2 * n * n..5 + 3 * n * n];
            assert_eq!(
                layers.iter().filter(|&&x| x == 0).count(),
                (n - 2) * (n - 2)
            );
        }
    }

    #[test]
    fn invalid_metadata_and_short_writes_fail() {
        let z = [[0u16; 3]; 3];
        assert!(Terrain::new(z, Some([[0; 2]; 2]), &[], None).is_err());
        assert!(Terrain::new(z, Some([[0; 3]; 3]), &["é".repeat(128)], None).is_err());
        assert!(Terrain::new(z, Some([[0; 3]; 3]), &[], Some(&[1])).is_err());
        let t = Terrain::new(z, Some([[0; 3]; 3]), &[], None).unwrap();
        assert_eq!(
            t.write(&mut [0u8; 6][..]).unwrap_err().kind(),
            io::ErrorKind::WriteZero
        );
    }
}

#[path = "../../earthfast/src/rockridge/core.rs"]
pub mod rockridge;

/// Interpolation footprint inside the collidable part of the block.
/// The last north and east samples belong to the grid, the strip beyond
/// them does not. Avoid reading any heights for a point outside the block.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Contact {
    x: usize,
    y: usize,
    wx: f64,
    wy: f64,
}

#[path = "../../earthfast/src/cliffproject/core.rs"]
pub mod cliffproject;

impl Contact {
    pub fn locate(
        size: usize,
        center: (f64, f64),
        point: (f64, f64),
        square: f64,
    ) -> Result<Option<Self>, &'static str> {
        let Some(n) = size.checked_sub(1) else {
            return Err("invalid terrain grid");
        };
        let half = size as f64 * square / 2.;
        let fx = (point.0 - (center.0 - half)) / square;
        let fy = (point.1 - (center.1 - half)) / square;
        if !(0. <= fx && fx <= n as f64 && 0. <= fy && fy <= n as f64) {
            return Ok(None);
        }
        if n == 0 {
            return Err("terrain interpolation needs two samples");
        }
        let x = (fx as usize).min(n - 1);
        let y = (fy as usize).min(n - 1);
        Ok(Some(Self {
            x,
            y,
            wx: fx - x as f64,
            wy: fy - y as f64,
        }))
    }

    pub fn height<E>(
        self,
        base: f64,
        max_height: f64,
        read: impl Fn(usize, usize) -> Result<f64, E>,
    ) -> Result<f64, E> {
        let Self { x, y, wx, wy } = self;
        let h = |i, j| -> Result<f64, E> { Ok(base + read(i, j)? * (max_height / 65536.)) };
        Ok((h(y, x)? * (1. - wx) + h(y, x + 1)? * wx) * (1. - wy)
            + (h(y + 1, x)? * (1. - wx) + h(y + 1, x + 1)? * wx) * wy)
    }
}

#[path = "../../earthfast/src/cliffjoin/core.rs"]
pub mod cliffjoin;

#[cfg(test)]
mod contact_tests {
    use super::*;
    #[test]
    fn valid_edge_and_center_match_the_stored_samples() {
        let grid = [[11u16, 12], [21, 22]];
        let at = |pt| {
            Contact::locate(2, (10., 4.), pt, 2.).unwrap().map(|c| {
                c.height(-1., 32768., |y, x| Ok::<_, ()>(f64::from(grid[y][x])))
                    .unwrap()
            })
        };
        assert_eq!(at((8., 2.)), Some(4.5));
        assert_eq!(at((10., 4.)), Some(10.));
        assert_eq!(at((9., 3.)), Some(7.25));
        assert_eq!(at((10.5, 3.)), None);
        assert_eq!(at((8., f64::NAN)), None);
        assert_eq!(Contact::locate(1, (0., 0.), (100., 1.), 1.), Ok(None));
        assert!(Contact::locate(1, (0., 0.), (-0.5, -0.5), 1.).is_err());
    }
}
