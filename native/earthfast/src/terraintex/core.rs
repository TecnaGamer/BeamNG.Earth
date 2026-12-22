//! Stock terrain material transforms, independent of the archive and image codecs.
//! Input pixels are packed RGB in scanline order. Keep the floating-point
//! operations in the same order as the original terraintex conversion.

pub(super) fn recentre(rgb: &mut [u8]) {
    let mut sums = [0u64; 3];
    for pixel in rgb.chunks_exact(3) {
        for c in 0..3 {
            sums[c] += u64::from(pixel[c]);
        }
    }
    // The offset is uniform. Compute the rounded, clamped value just once
    // per channel and byte instead of allocating float64 images.
    let count = (rgb.len() / 3) as f64;
    let lut = sums.map(|sum| {
        let shift = 127.5 - sum as f64 / count;
        std::array::from_fn::<_, 256, _>(|v| (v as f64 + shift + 0.5).floor() as u8)
    });
    for pixel in rgb.chunks_exact_mut(3) {
        for c in 0..3 {
            pixel[c] = lut[c][pixel[c] as usize];
        }
    }
}

pub(super) fn normal(rgb: &mut [u8]) {
    for p in rgb.chunks_exact_mut(3) {
        let x = p[0] as f32 / 127.5 - 1.0;
        let y = p[1] as f32 / 127.5 - 1.0;
        let z = (1.0 - x * x - y * y).clamp(0.0, 1.0).sqrt();
        p[2] = ((z + 1.0) * 127.5 + 0.5) as u8;
    }
}

fn luminance(p: &[u8]) -> f64 {
    p[0] as f64 / 255.0 * 0.2126 + p[1] as f64 / 255.0 * 0.7152 + p[2] as f64 / 255.0 * 0.0722
}

fn white_point(rgb: &[u8]) -> f64 {
    // Select adjacent order statistics without sorting the entire image.
    // NumPy's linear percentile interpolates from the closer endpoint.
    let mut values: Vec<_> = rgb.chunks_exact(3).map(luminance).collect();
    let rank = (values.len() - 1) as f64 * 0.95;
    let i = rank as usize;
    let frac = rank - i as f64;
    let (_, &mut lo, rest) = values.select_nth_unstable_by(i, f64::total_cmp);
    if frac == 0.0 {
        return lo;
    }
    let hi = rest.iter().copied().fold(f64::INFINITY, f64::min);
    if frac < 0.5 {
        lo + (hi - lo) * frac
    } else {
        hi - (hi - lo) * (1.0 - frac)
    }
}

// The terrain shader adds (2t - 1) times the strength to the flat base
// (tools/make_level_assets.py). Encode the inverse at strength 1, so the
// original roughness and occlusion fade towards the base with distance.
pub(super) fn detail(rgb: &[u8], kind: &str) -> Vec<f32> {
    let base = if matches!(kind, "ao" | "luma_ao") {
        251.0 / 255.0
    } else {
        240.0 / 255.0
    };
    let encode = |value: f64| (0.5 + (value - base) / 2.0).clamp(0.0, 1.0) as f32;
    if kind == "luma_ao" {
        let white = white_point(rgb).max(1e-6);
        return rgb
            .chunks_exact(3)
            .map(|p| encode((luminance(p) / white).clamp(0.0, 1.0)))
            .collect();
    }
    let lut = std::array::from_fn::<_, 256, _>(|v| {
        let value = v as f64 / 255.0;
        encode(if kind == "spec_rough" {
            1.0 - value / 2.0
        } else {
            value
        })
    });
    rgb.chunks_exact(3).map(|p| lut[p[0] as usize]).collect()
}

pub(super) fn quantize(values: &[f32]) -> Vec<u8> {
    values
        .iter()
        .map(|&v| (v as f64 * 255.0 + 0.5) as u8)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn channel_offsets_clip_and_round_independently() {
        let mut rgb = [0, 255, 1, 0, 255, 2, 255, 0, 3];
        recentre(&mut rgb);
        assert_eq!(rgb, [43, 213, 127, 43, 213, 128, 255, 0, 129]);
    }

    #[test]
    fn percentile_has_both_interpolation_directions_and_black_floor() {
        for n in [1, 2, 12, 21, 32] {
            let rgb: Vec<_> = (0..n).rev().flat_map(|v| [v; 3]).collect();
            let expected = 0.95 * (n - 1) as f64 / 255.0;
            assert!((white_point(&rgb) - expected).abs() < 1e-15);
        }
        assert_eq!(quantize(&detail(&[0, 0, 0], "luma_ao")), [2]);
        assert_eq!(quantize(&[0.0, 0.5, 1.0]), [0, 128, 255]);
    }
}
