use crate::cog::{Shares, BUILT, OPEN, TREE};
use crate::grid::{self, Rect, WORLD};

pub const FEATHER_M: f64 = 150.0;
pub const GATE_LOW: f64 = 0.15;
pub const GATE_HIGH: f64 = 0.40;
pub const GATE_RANGE: f64 = 0.25;
pub const OPEN_LOW: f64 = 0.50;
pub const OPEN_HIGH: f64 = 0.80;
pub const TREE_BUILT_LOW: f64 = 0.02;
pub const TREE_BUILT_HIGH: f64 = 0.10;
pub const WINDOW_M: f64 = 400.0;
pub const THRESHOLD_M: f32 = 2.0;
pub const SLOPE_K: f32 = 0.35;
pub const MAX_CUT_M: f32 = 45.0;
pub const RELIEF_M: f64 = 600.0;
pub const RELIEF_OPEN_M: f64 = 150.0;
pub const HILLS_M: f32 = 90.0;
pub const FLAT_M: f32 = 40.0;
pub const CUT_LO: f32 = 35.0;
pub const CUT_HI: f32 = 55.0;
pub const SHARE_DENOM: u64 = 2520; // lcm(1..=9): at most 3x3 WorldCover centres per grid cell.

fn smoothstep(t: f64) -> f64 {
    let t = t.clamp(0.0, 1.0);
    (t * t) * (3.0 - 2.0 * t)
}

pub fn gate(share: f64) -> f64 {
    smoothstep((share - GATE_LOW) / GATE_RANGE)
}

pub fn gate_radius(row: i64) -> usize {
    libm::rint(WINDOW_M / 2.0 / grid::metres_per_pixel(row)) as usize
}

pub fn quantize_weight(w: f64) -> u8 {
    libm::rint(w * f64::from(u8::MAX)) as u8
}

fn open_weight(open: f64, tree_built: f64) -> f64 {
    let open = smoothstep((open - OPEN_LOW) / (OPEN_HIGH - OPEN_LOW));
    let tree_built = smoothstep((tree_built - TREE_BUILT_LOW) / (TREE_BUILT_HIGH - TREE_BUILT_LOW));
    open * (1.0 - tree_built)
}

#[derive(Clone, Copy, Default)]
pub struct Gates {
    pub built: f64,
    pub open: f64,
}

pub fn gates(shares: &[Shares], patch: Rect, tile: Rect, use_open: bool) -> Vec<Gates> {
    let pitch = patch.w + 1;
    let mut sums = vec![[0u64; 3]; pitch * (patch.h + 1)];
    for row in 0..patch.h {
        let mut sum = [0; 3];
        for col in 0..patch.w {
            let share = shares[row * patch.w + col];
            let above = sums[row * pitch + col + 1];
            for i in 0..3 {
                sum[i] += u64::from(share[i]);
                sums[(row + 1) * pitch + col + 1][i] = sum[i] + above[i];
            }
        }
    }
    let mut output = Vec::with_capacity(tile.w * tile.h);
    for y in tile.y..tile.y + tile.h as i64 {
        let r = gate_radius(y) as i64;
        let top = ((y - r).max(0) - patch.y) as usize * pitch;
        let bottom = ((y + r + 1).min(WORLD) - patch.y) as usize * pitch;
        // Missing cells beyond the Mercator limits have zero share in every group.
        let denom = ((2 * r + 1) * (2 * r + 1)) as f64 * SHARE_DENOM as f64;
        for x in tile.x..tile.x + tile.w as i64 {
            let l = (x - r - patch.x) as usize;
            let h = (x + r + 1 - patch.x) as usize;
            let sum = |i: usize| {
                (sums[bottom + h][i] - sums[bottom + l][i]) - (sums[top + h][i] - sums[top + l][i])
            };
            let built = sum(BUILT);
            let open = if use_open {
                open_weight(sum(OPEN) as f64 / denom, (sum(TREE) + built) as f64 / denom)
            } else {
                0.0
            };
            output.push(Gates {
                built: gate(built as f64 / denom),
                open,
            });
        }
    }
    output
}

#[derive(Clone, Copy, Eq, PartialEq)]
pub struct Windows {
    w: usize,
    half: usize,
    relief: usize,
    small: usize,
}

impl Windows {
    pub fn at(row: i64) -> Self {
        let px = grid::metres_per_pixel(row);
        let odd = |m: f64| (libm::rint(m / px) as usize | 1).max(3);
        let w = odd(WINDOW_M);
        Self {
            w,
            half: (w / 2 | 1).max(3),
            relief: odd(RELIEF_M),
            small: odd(RELIEF_OPEN_M),
        }
    }

    pub fn halo(self) -> usize {
        (self.w - 1 + (self.w / 2).max(self.half / 2 + 1)).max(self.small - 1 + self.relief / 2)
    }

    pub fn ground(self, src: &[f32], rect: Rect) -> Vec<f32> {
        let scales: Vec<_> = (0..rect.h)
            .map(|i| grid::metres_per_pixel(rect.y + i as i64) as f32)
            .collect();
        crate::dsm_kernel::apply(
            src,
            rect.h,
            rect.w,
            |i| scales[i],
            WINDOW_M as f32,
            THRESHOLD_M,
            SLOPE_K,
            MAX_CUT_M,
            self.w,
            self.half,
            self.relief,
            self.small,
            HILLS_M,
            FLAT_M,
            CUT_LO,
            CUT_HI,
        )
    }
}

pub fn gated(base: f32, ground: f32, gate: f64) -> f32 {
    (f64::from(base) - gate * (f64::from(base) - f64::from(ground))) as f32
}

const INF: i64 = i64::MAX / 4;

// Lower envelope of sampled parabolas. Each start is the first integer cell at which
// its parabola wins. Skipping infinite inputs also handles an entirely empty row.
fn edt_line(input: &[i64], out: &mut [i64], envelope: &mut Vec<(i64, i64)>) {
    envelope.clear();
    for (q, &v) in input.iter().enumerate() {
        if v == INF {
            continue;
        }
        let q = q as i64;
        let mut start = i64::MIN;
        while let Some(&(p, p_start)) = envelope.last() {
            let numerator = (v + q * q) - (input[p as usize] + p * p);
            let denominator = 2 * (q - p);
            start = -(-numerator).div_euclid(denominator);
            if start > p_start {
                break;
            }
            envelope.pop();
            start = i64::MIN;
        }
        envelope.push((q, start));
    }
    if envelope.is_empty() {
        out.fill(INF);
        return;
    }
    let mut k = 0;
    for (x, value) in out.iter_mut().enumerate() {
        let x = x as i64;
        while k + 1 < envelope.len() && envelope[k + 1].1 <= x {
            k += 1;
        }
        let p = envelope[k].0;
        *value = (x - p) * (x - p) + input[p as usize];
    }
}

pub fn edt(mask: &[u16], rect: Rect) -> Vec<i64> {
    let mut tmp = vec![0; mask.len()];
    let mut dist = vec![0; mask.len()];
    let mut input = vec![0; rect.w.max(rect.h)];
    let mut output = input.clone();
    let mut envelope = Vec::with_capacity(input.len());
    for y in 0..rect.h {
        let start = y * rect.w;
        for x in 0..rect.w {
            input[x] = if mask[start + x] == 0 { INF } else { 0 };
        }
        edt_line(
            &input[..rect.w],
            &mut tmp[start..start + rect.w],
            &mut envelope,
        );
    }
    for x in 0..rect.w {
        for y in 0..rect.h {
            input[y] = tmp[y * rect.w + x];
        }
        edt_line(&input[..rect.h], &mut output[..rect.h], &mut envelope);
        for y in 0..rect.h {
            dist[y * rect.w + x] = output[y];
        }
    }
    dist
}

pub fn feather(distance_sq: i64, px: f64) -> f64 {
    1.0 - smoothstep(libm::sqrt(distance_sq as f64) * px / FEATHER_M)
}

pub fn feather_pad(tile: Rect) -> Rect {
    let last_y = tile.y + tile.h as i64 - 1;
    let px = grid::metres_per_pixel(tile.y).min(grid::metres_per_pixel(last_y));
    tile.pad(libm::ceil(FEATHER_M / px) as usize)
}

pub fn blend(source: f32, base: f32, weight: u8) -> f32 {
    match weight {
        0 => base,
        u8::MAX => source,
        _ => {
            let w = f32::from(weight) / f32::from(u8::MAX);
            let source = source * w;
            let base = base * (1.0 - w);
            source + base
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn smoothstep_and_exact_box_share() {
        assert_eq!(gate(0.15), 0.0);
        assert_eq!(gate(0.40), 1.0);
        assert!((gate(0.275) - 0.5).abs() <= f64::EPSILON);
        assert_eq!(gate(0.0), 0.0);
        assert_eq!(gate(1.0), 1.0);
        let tile = Rect {
            x: 42,
            y: WORLD / 2,
            w: 1,
            h: 1,
        };
        let patch = tile.pad(gate_radius(tile.y));
        let share = vec![[0, 0, (SHARE_DENOM / 3) as u16]; patch.w * patch.h];
        assert_eq!(gates(&share, patch, tile, true)[0].built, gate(1.0 / 3.0));
    }

    #[test]
    fn open_ground_smoothstep_edges_and_quantization() {
        assert_eq!(open_weight(OPEN_LOW, 0.0), 0.0);
        assert_eq!(open_weight(OPEN_HIGH, TREE_BUILT_LOW), 1.0);
        assert_eq!(open_weight(1.0, TREE_BUILT_HIGH), 0.0);
        assert!((open_weight(0.65, 0.06) - 0.25).abs() <= f64::EPSILON);
        assert_eq!(quantize_weight(open_weight(0.65, 0.06)), 64);
        assert_eq!(quantize_weight(0.5 / 255.0), 0);
        assert_eq!(quantize_weight(1.5 / 255.0), 2);
    }

    #[test]
    fn edt_matches_brute_force() {
        let rect = Rect {
            x: 0,
            y: 0,
            w: 13,
            h: 7,
        };
        for pattern in 0..31 {
            let mask: Vec<_> = (0..rect.w * rect.h)
                .map(|i| u16::from((i * i + i * pattern) % 31 < pattern % 7))
                .collect();
            let actual = edt(&mask, rect);
            for (i, &got) in actual.iter().enumerate() {
                let expected = mask
                    .iter()
                    .enumerate()
                    .filter(|(_, m)| **m > 0)
                    .map(|(p, _)| {
                        let dx = (p % rect.w) as i64 - (i % rect.w) as i64;
                        let dy = (p / rect.w) as i64 - (i / rect.w) as i64;
                        dx * dx + dy * dy
                    })
                    .min()
                    .unwrap_or(INF);
                assert_eq!(got, expected);
            }
        }
    }

    #[test]
    fn extracted_dsm_kernel_matches_legacy_constant_spacing() {
        // MD5 of the float32 output from earthfast.dem_ground (dev 676),
        // using the public wrapper's constants and window rounding.
        let (rows, cols) = (96, 112);
        let src: Vec<_> = (0..rows)
            .flat_map(|y| {
                (0..cols).map(move |x| {
                    let noise = ((x * 7 + y * 9) % 17) as f32 / 8.0;
                    let building = if (20..25).contains(&x) && (24..35).contains(&y) {
                        21.0
                    } else {
                        0.0
                    };
                    noise + y as f32 * 0.125 + x as f32 * 0.0625 + building
                })
            })
            .collect();
        let out = crate::dsm_kernel::apply(
            &src,
            rows,
            cols,
            |_| 16.0,
            WINDOW_M as f32,
            THRESHOLD_M,
            SLOPE_K,
            MAX_CUT_M,
            25,
            13,
            39,
            9,
            HILLS_M,
            FLAT_M,
            CUT_LO,
            CUT_HI,
        );
        assert_eq!(src.iter().zip(&out).filter(|(a, b)| a != b).count(), 373);
        let bytes: Vec<_> = out.into_iter().flat_map(f32::to_le_bytes).collect();
        assert_eq!(
            crate::md5::digest(bytes.as_slice()).unwrap(),
            "952b9dce064fbe17f544df339941e127"
        );
    }

    #[test]
    fn mask_and_open_ground_blend_use_exact_endpoints_and_separately_rounded_f32() {
        assert_eq!(blend(10.0, -0.0, 0).to_bits(), (-0.0_f32).to_bits());
        assert_eq!(blend(-0.0, 80.0, 255).to_bits(), (-0.0_f32).to_bits());
        let f32_round = |v: f64| (v as f32) as f64;
        let mut distinguishes_fma = false;
        for byte in 1..255u8 {
            let w = f32::from(byte) / 255.0;
            for (mt, base) in [
                (1043.59375_f32, -21.00390625_f32),
                (25.125, 26.875),
                (-157.375, 8133.125),
                (-0.0, -0.0),
            ] {
                let a = f32_round(f64::from(mt) * f64::from(w));
                let b = f32_round(f64::from(base) * f32_round(1.0 - f64::from(w)));
                let expected = ((a + b) as f32).to_bits();
                distinguishes_fma |= mt.mul_add(w, b as f32).to_bits() != expected;
                assert_eq!(blend(mt, base, byte).to_bits(), expected);
            }
        }
        assert!(distinguishes_fma);
    }
}
