//! Regenerate the shared EQ table from the crate directory with
//! `rustc --edition=2021 -O tools/generate_eq.rs -o /tmp/wxsky-generate-eq`
//! and `/tmp/wxsky-generate-eq > src/pixel/eq.bin`.

#[cfg(not(test))]
#[path = "../src/pixel/noise.rs"]
mod noise;

#[cfg(test)]
use super::noise;

pub(crate) fn generate_eq() -> [u8; noise::EQ_BINS] {
    // The same 4096 × 4096 window at each scale gives each scale equal
    // weight and samples all within-knot offsets equally often.
    let mut histogram = [0_u64; noise::EQ_BINS];
    for scale in [4, 16, 32] {
        for row in 8192..12288 {
            for col in -12288..-8192 {
                histogram[noise::bin(noise::value_noise(row, col, scale))] += 1;
            }
        }
    }
    let total: u64 = histogram.iter().sum();
    let mut below = 0;
    histogram.map(|count| {
        // Use the empirical CDF at each bin's midpoint. Double the
        // numerator and denominator to keep the half-count exact.
        let rank = 250 * (2 * below + count) / (2 * total);
        below += count;
        rank.min(249) as u8
    })
}

#[cfg(not(test))]
fn main() -> std::io::Result<()> {
    use std::io::Write;
    std::io::stdout().lock().write_all(&generate_eq())
}
