//! WorldCover on a block lattice. Only lookup coordinates are warped;
//! climate, lawn patches and regional materials use the original location.
use super::slope::{Slope, CLIFF, STEEP};

const WATER: u8 = 80;
const METRES: f64 = 111_320.;
const GRASS: u8 = 1;
const DUSTY: u8 = 2;
const LOOSE: u8 = 3;
const ROCK: u8 = 4;
const SNOW: u8 = 5;
const MUD: u8 = 6;
const LAWN: u8 = 8;
const DIRT: u8 = 15;
const FOREST: u8 = 16;
const DRY_GRASS: u8 = 17;
const CROP: u8 = 18;
const SAND: u8 = 19;
const BUSH: u8 = 20;

#[inline]
fn corner(i: u64, j: u64, seed: u64) -> f64 {
    let mut h = i.wrapping_mul(0x9e37_79b1_85eb_ca87)
        ^ j.wrapping_mul(0xc2b2_ae3d_27d4_eb4f)
        ^ seed.wrapping_mul(0x1656_67b1_9e37_79f9);
    h ^= h >> 29;
    h = h.wrapping_mul(0xbf58_476d_1ce4_e5b9);
    h ^= h >> 32;
    (h >> 11) as f64 / (1u64 << 53) as f64 * 2. - 1.
}

// Adjacent samples often occupy the same noise square. Cache both
// displacement axes together, keeping the interpolation order unchanged.
#[derive(Default)]
struct Patch {
    key: Option<(u64, u64)>,
    values: [[f64; 4]; 2],
}
impl Patch {
    #[inline]
    fn offsets(&mut self, x: f64, y: f64, seed: u64) -> [f64; 2] {
        let (x0, y0) = (x.floor(), y.floor());
        let (i, j) = (x0 as i64 as u64, y0 as i64 as u64);
        if self.key != Some((i, j)) {
            let a = i.wrapping_add(1);
            let b = j.wrapping_add(1);
            for (s, v) in self.values.iter_mut().enumerate() {
                let k = seed + s as u64;
                *v = [
                    corner(i, j, k),
                    corner(a, j, k),
                    corner(i, b, k),
                    corner(a, b, k),
                ];
            }
            self.key = Some((i, j));
        }
        let smooth = |f: f64| f * f * (3. - 2. * f);
        let (fx, fy) = (smooth(x - x0), smooth(y - y0));
        self.values.map(|[a, b, c, d]| {
            let top = (b - a) * fx + a;
            let bottom = (d - c) * fx + c;
            (bottom - top) * fy + top
        })
    }
}
#[derive(Default)]
pub(super) struct Warp {
    broad: Patch,
    fine: Patch,
}
impl Warp {
    #[inline]
    pub(super) fn sample(&mut self, lat: f64, lon: f64) -> (f64, f64) {
        let scale = METRES * libm::cos(lat.to_radians());
        let (x, y) = (lon * scale, lat * METRES);
        let large = self.broad.offsets(x / 40., y / 40., 1);
        let small = self.fine.offsets(x / 12., y / 12., 3);
        let offset = |i: usize| 8. * large[i] + 3. * small[i];
        (lat + offset(1) / METRES, lon + offset(0) / scale.max(1e-6))
    }
}

// Preserve groundpaint::value_noise's wrapping integer arithmetic and
// interpolation order. A different order moves some raster boundaries.
#[inline]
fn noise(x: f64, y: f64, seed: u64) -> f64 {
    let hash = |i, j| corner(i, j, seed);
    let smooth = |f: f64| f * f * (3. - 2. * f);
    let (x0, y0) = (x.floor(), y.floor());
    let (fx, fy) = (smooth(x - x0), smooth(y - y0));
    let (i, j) = (x0 as i64 as u64, y0 as i64 as u64);
    let horizontal = |row| {
        let a = hash(i, row);
        (hash(i.wrapping_add(1), row) - a) * fx + a
    };
    let top = horizontal(j);
    (horizontal(j.wrapping_add(1)) - top) * fy + top
}

pub fn warp(lat: f64, lon: f64) -> (f64, f64) {
    let scale = METRES * libm::cos(lat.to_radians());
    let (x, y) = (lon * scale, lat * METRES);
    let offset = |seed| 8. * noise(x / 40., y / 40., seed) + 3. * noise(x / 12., y / 12., seed + 2);
    (lat + offset(2) / METRES, lon + offset(1) / scale.max(1e-6))
}

fn lawn(lat: f64, lon: f64) -> bool {
    let x = lon * METRES * libm::cos(lat.to_radians());
    let y = lat * METRES;
    let n = 0.65 * noise(x / 30., y / 30., 5) + 0.35 * noise(x / 10., y / 10., 6);
    let dry = lon < -102. && lat > 25. && lat < 46. && !(lon < -121. && lat > 37.);
    n > (0.5 - if dry { 0.75 } else { 0.9 }) * 1.1
}

// Before final classification the output bytes hold beach flags. Rolling
// column counts implement clipped square neighbourhoods. Each pass writes
// a distinct bit, so later rows can still read the input bit unchanged.
const OPEN: u8 = 1;
const SHORE: u8 = 2;
const BARE: u8 = 4;

fn mark(
    flags: &mut [u8],
    columns: &mut [usize],
    radius: usize,
    bit: u8,
    hit: impl Fn(usize, u8) -> bool,
) -> bool {
    let n = columns.len();
    let r = radius.min(n);
    columns.fill(0);
    for i in 0..r * n {
        columns[i % n] += usize::from(hit(i, flags[i]));
    }
    let mut any = false;
    for y in 0..n {
        if y > r {
            let start = (y - r - 1) * n;
            for (x, count) in columns.iter_mut().enumerate() {
                *count -= usize::from(hit(start + x, flags[start + x]));
            }
        }
        if y + r < n {
            let start = (y + r) * n;
            for (x, count) in columns.iter_mut().enumerate() {
                *count += usize::from(hit(start + x, flags[start + x]));
            }
        }
        let mut count: usize = columns[..r].iter().sum();
        for (x, f) in flags[y * n..][..n].iter_mut().enumerate() {
            if x > r {
                count -= columns[x - r - 1];
            }
            if x + r < n {
                count += columns[x + r];
            }
            // OPEN counts exceptions (every pixel must be water).
            if (count == 0) == (bit == OPEN) {
                *f |= bit;
                any = true;
            }
        }
    }
    any
}

fn beaches(flags: &mut [u8], n: usize, square: f64, classes: &[u8]) {
    if n < 2 || !classes.contains(&LOOSE) || !classes.contains(&WATER) {
        return;
    }
    let radius = |m: f64| (m / square).round_ties_even().max(1.) as usize;
    let mut columns = vec![0; n];
    // Water open for 20 m in each direction. Sand reaches 60 m past
    // its edge. Grass on the berm also needs bare land within 20 m.
    if mark(flags, &mut columns, radius(20.), OPEN, |i, _| {
        classes[i] != WATER
    }) {
        mark(flags, &mut columns, radius(80.), SHORE, |_, f| {
            f & OPEN != 0
        });
        if classes.contains(&GRASS) || classes.contains(&DRY_GRASS) {
            mark(flags, &mut columns, radius(20.), BARE, |i, _| {
                classes[i] == LOOSE
            });
        }
    }
}

/// Resolve per-point decisions on the original coordinates while they
/// are in registers. The source class was sampled at the warped location.
/// Only open water needs a separate tag until the coastal pass.
pub fn material(class: u8, lat: f64, lon: f64, dry: impl FnOnce(f64, f64) -> bool) -> u8 {
    match class {
        10 if (-47.6..=-34.).contains(&lat) && (166.0..=179.).contains(&lon) => BUSH,
        10 => FOREST,
        20 => DUSTY,
        30 if dry(lat, lon) => DRY_GRASS,
        30 => GRASS,
        40 => CROP,
        50 if lawn(lat, lon) => LAWN,
        60 => LOOSE,
        70 => SNOW,
        80 => WATER,
        90 | 95 => MUD,
        100 => MOSS,
        _ => DIRT,
    }
}

/// Use a separate tag for moss and lichen. Its grass texture does not
/// participate in the sandy berm test for grassland.
const MOSS: u8 = 100;

/// Reuse the slope byte for the coastal flags and final material. The
/// caller streams just two rows of raw heights and one byte per class.
pub fn finish(side: usize, square: f64, classes: &[u8], slope: Slope) -> Vec<u8> {
    let mut output = slope.grades();
    assert_eq!(classes.len(), output.len());
    assert_eq!(side * side, classes.len());
    beaches(&mut output, side, square, classes);
    for (v, &class) in output.iter_mut().zip(classes) {
        *v = match class {
            SNOW => SNOW,
            BUSH if *v & CLIFF == 0 => BUSH,
            _ if *v & STEEP != 0 => ROCK,
            GRASS | DRY_GRASS if *v & (SHORE | BARE) == (SHORE | BARE) => SAND,
            LOOSE if *v & SHORE != 0 => SAND,
            WATER => MUD,
            MOSS => GRASS,
            _ => class,
        };
    }
    output
}

#[cfg(test)]
fn classify(
    side: usize,
    square: f64,
    classes: &[u8],
    up: &[f64],
    coords: impl Fn(usize) -> (f64, f64),
    climate: impl Fn(f64, f64) -> u8,
) -> Vec<u8> {
    let mut slope = Slope::new(side, square);
    for row in up.chunks_exact(side) {
        slope.row(row);
    }
    let classes: Vec<_> = classes
        .iter()
        .enumerate()
        .map(|(i, &c)| {
            let (lat, lon) = coords(i);
            material(c, lat, lon, |a, b| matches!(climate(a, b), 4..=7))
        })
        .collect();
    finish(side, square, &classes, slope)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearby_warp_reuse_matches_independent_samples() {
        let mut warp_cache = Warp::default();
        for (a, b) in [(0., 0.), (-38., 175.), (84., -179.9), (0., 180.)] {
            for i in -1024..1024 {
                let lat = a + f64::from(i % 3) * 1e-6;
                let lon = b + f64::from(i) * 1e-5;
                assert_eq!(warp_cache.sample(lat, lon), warp(lat, lon));
            }
        }
    }

    #[test]
    fn world_locked_offsets_and_lawns() {
        for (lat, lon, a, b, green) in [
            (
                0.,
                0.,
                -5.8418611735963645e-05,
                3.175708443145616e-05,
                false,
            ),
            (35.125, 106.125, 35.12500665824261, 106.12507247278523, true),
            (45., -179.99, 45.00004782653016, -179.99003614139656, true),
            (-43.19, 170.4, -43.18998956899423, 170.3999987373557, true),
            (30., -117., 29.999983979164877, -117.00004910334212, false),
        ] {
            assert_eq!(warp(lat, lon), (a, b));
            assert_eq!(lawn(lat, lon), green);
        }
    }

    #[test]
    fn class_defaults_and_arid_grass() {
        let c = [
            0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100, 255, 30, 10, 50,
        ];
        let coords = |i| match i {
            13 => (44., 0.),
            14 => (-47.6, 166.),
            15 => (35.125, 106.125),
            _ => (0., 0.),
        };
        let got = classify(
            4,
            2.,
            &c,
            &[0.; 16],
            coords,
            |a, _| if a == 44. { 4 } else { 8 },
        );
        assert_eq!(got, [15, 16, 2, 1, 18, 15, 3, 5, 6, 6, 6, 1, 15, 17, 20, 8]);
    }

    #[test]
    fn nz_threshold_is_local_to_tree_cover() {
        let coords = |i| if i == 1 { (-33., 179.) } else { (-34., 179.) };
        for (dx, expected) in [
            (1.19175359259421_f64, BUSH),
            (1.19175359259421_f64.next_up(), ROCK),
        ] {
            let got = classify(
                2,
                1.,
                &[10, 10, 30, 70],
                &[0., dx, 0., dx],
                coords,
                |_, _| 0,
            );
            assert_eq!(got, [expected, ROCK, ROCK, SNOW]);
        }
    }

    #[test]
    fn clipped_shore_and_grass_berm() {
        let n = 128;
        for (width, sand) in [(10, false), (11, true)] {
            let mut c = vec![30; n * n];
            for row in c.chunks_mut(n) {
                row[..width].fill(80);
                row[width] = 60;
                row[width + 30..].fill(60);
            }
            let m = classify(n, 2., &c, &vec![0.; n * n], |_| (0., 0.), |_, _| 0);
            assert_eq!(m[width], if sand { SAND } else { LOOSE });
            assert_eq!(m[width + 10], if sand { SAND } else { GRASS });
            assert_eq!(m[width + 11], GRASS);
            assert_eq!(m[width + 30], LOOSE);
        }
    }
}
