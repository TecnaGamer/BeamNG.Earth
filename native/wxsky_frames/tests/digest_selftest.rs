mod support;

use sha2::{Digest, Sha256};
use wxsky_frames::{dither_ranks, DitherScale, DITHER_COLS, DITHER_ROWS};

fn check_digest(label: &str, hash: impl core::fmt::LowerHex, expected: &str) {
    let digest = format!("{hash:x}");
    assert_eq!(digest, expected, "{label}");
    println!("{label} SHA-256 {digest}");
}

fn main() {
    let model = support::model().encode().unwrap();
    let satellite = support::satellite().encode().unwrap();
    assert_eq!(model.bytes, support::MOD);
    assert_eq!(satellite.bytes, support::CLD);
    check_digest(
        "MOD1",
        Sha256::digest(&model.bytes),
        "df268edfb0aca0d4cd3d054712bacb2dc2c2a2c3cf02e8ecc5d77459e149e7c5",
    );
    check_digest(
        "CLD1",
        Sha256::digest(&satellite.bytes),
        "7adcae7559b32f19fb87d3b5c1894842a361a633d6c2692e421a6900ae4401d2",
    );
    let mut frames = Sha256::new();
    frames.update(model.bytes);
    frames.update(satellite.bytes);
    check_digest(
        "MOD1+CLD1",
        frames.finalize(),
        "93ac3eab83a4d2e88f740b0924258f34db7a8574271258ec435c6d14cf0a3f6f",
    );

    let mut eq = Sha256::new();
    for scale in [
        DitherScale::Cumulus,
        DitherScale::Stratocumulus,
        DitherScale::Stratus,
    ] {
        for row in (-20..60).step_by(DITHER_ROWS as usize) {
            for col in (-50..75).step_by(DITHER_COLS as usize) {
                eq.update(dither_ranks(row, col, scale));
            }
        }
    }
    // Preserve the sample coordinates and byte order from the previous golden.
    // One global table now maps the noise values in all 120 sampled cells.
    check_digest(
        "EQ",
        eq.finalize(),
        "5e699052bfe6ac212cce288a7b61210ba1c439834951974eae2ffec1de7fd42f",
    );
}
