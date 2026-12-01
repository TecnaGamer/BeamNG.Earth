use crate::{Error, Result};

pub const MISSING: u8 = 255;

fn fraction_or_missing(value: u8) -> bool {
    value <= 250 || value == MISSING
}

/// A fraction as a ratio of integer counts. Zero samples map to the missing code.
pub fn quantize_fraction(numerator: u32, denominator: u32) -> Result<u8> {
    if numerator > denominator {
        return Err(Error::Quantization);
    }
    if denominator == 0 {
        return Ok(MISSING);
    }
    let numerator = u64::from(numerator);
    let denominator = u64::from(denominator);
    Ok(((250 * numerator + denominator / 2) / denominator) as u8)
}

/// MSL metres to hectometres, rounded half up and clamped to 0..=250.
pub fn quantize_top(metres: Option<i32>) -> u8 {
    metres.map_or(MISSING, |m| ((m.clamp(0, 25_000) + 50) / 100) as u8)
}

/// MOD1 cv bits 0..1 CAPE, bit 2 convective, bits 3..4 precip, bits 5..7 zero.
pub fn model_flags(cape: u8, convective: bool, precip: u8) -> Result<u8> {
    if cape > 3 || precip > 3 {
        return Err(Error::Quantization);
    }
    Ok(cape | (u8::from(convective) << 2) | (precip << 3))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u8)]
pub enum Phase {
    Liquid = 0,
    Ice = 1,
    Mixed = 2,
    Unknown = 3,
}

/// CLD1 cls bits 0..1 phase, bits 2..4 L/M/H, bit 5 opaque, bits 6..7 zero.
pub fn classification(phase: Phase, layers: u8, opaque: bool) -> Result<u8> {
    if layers > 7 {
        return Err(Error::Quantization);
    }
    Ok(phase as u8 | (layers << 2) | (u8::from(opaque) << 5))
}

/// CLD1 sq bits 0..2 satellite ID, bits 3..7 quality. ID 0 means no satellite.
pub fn satellite_quality(satellite: u8, quality: u8) -> Result<u8> {
    if satellite > 5 || quality > 31 || (satellite == 0 && quality != 0) {
        return Err(Error::Quantization);
    }
    Ok(satellite | (quality << 3))
}

fn mix(mut value: u32) -> u32 {
    value ^= value >> 16;
    value = value.wrapping_mul(0x7feb_352d);
    value ^= value >> 15;
    value = value.wrapping_mul(0x846c_a68b);
    value ^ (value >> 16)
}

/// A world-locked rank in 0..249. Every aligned 10-row by 25-column patch
/// contains each rank once. A known fraction f places cloud where rank < f.
/// Pass canonical world lattice coordinates so longitude aliases agree.
pub fn dither_rank(row: i32, col: i32) -> u8 {
    let patch_row = row.div_euclid(10) as u32;
    let patch_col = col.div_euclid(25) as u32;
    let hash = mix(patch_row ^ mix(patch_col ^ 0xa511_e9b3));
    // Each multiplier is coprime with 250, so the affine map is a permutation.
    const STRIDES: [u32; 8] = [37, 63, 87, 113, 137, 163, 187, 213];
    let stride = STRIDES[(hash >> 29) as usize];
    let index = (row.rem_euclid(10) * 25 + col.rem_euclid(25)) as u32;
    ((index * stride + hash % 250) % 250) as u8
}

mod sealed {
    pub trait Sealed {}
}

/// The two supported pixel types. Each wire tile stores one 4096-byte plane
/// per field, in field order. Edge padding uses the type's missing tuple.
pub trait Pixel: sealed::Sealed + Copy + Eq {
    #[doc(hidden)]
    const MAGIC: [u8; 4];
    #[doc(hidden)]
    const PLANES: usize;
    #[doc(hidden)]
    const BUCKET_SECONDS: u16;
    const NO_COVERAGE: Self;

    #[doc(hidden)]
    fn to_planes(self) -> [u8; 6];
    #[doc(hidden)]
    fn from_planes(bytes: [u8; 6]) -> Result<Self>;
}

/// MOD1 plane order. Fractions are 0..250 or 255 missing.
/// Top is 0..250 hectometres MSL or 255 missing. cv packs model flags.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct ModPixel {
    pub low: u8,
    pub mid: u8,
    pub high: u8,
    pub tot: u8,
    pub top: u8,
    pub cv: u8,
}

impl sealed::Sealed for ModPixel {}

impl Pixel for ModPixel {
    const MAGIC: [u8; 4] = *b"MOD1";
    const PLANES: usize = 6;
    const BUCKET_SECONDS: u16 = 3600;
    const NO_COVERAGE: Self = Self {
        low: MISSING,
        mid: MISSING,
        high: MISSING,
        tot: MISSING,
        top: MISSING,
        cv: 0,
    };

    fn to_planes(self) -> [u8; 6] {
        [self.low, self.mid, self.high, self.tot, self.top, self.cv]
    }

    fn from_planes([low, mid, high, tot, top, cv]: [u8; 6]) -> Result<Self> {
        if ![low, mid, high, tot, top]
            .into_iter()
            .all(fraction_or_missing)
            || cv & 0xe0 != 0
        {
            return Err(Error::Pixel);
        }
        Ok(Self {
            low,
            mid,
            high,
            tot,
            top,
            cv,
        })
    }
}

/// CLD1 plane order. tcf is 0..250 or 255 missing. Top is in MOD1 units.
/// cls packs cloud classification and sq packs satellite ID and quality.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct CldPixel {
    pub tcf: u8,
    pub top: u8,
    pub cls: u8,
    pub sq: u8,
}

impl sealed::Sealed for CldPixel {}

impl Pixel for CldPixel {
    const MAGIC: [u8; 4] = *b"CLD1";
    const PLANES: usize = 4;
    const BUCKET_SECONDS: u16 = 900;
    const NO_COVERAGE: Self = Self {
        tcf: MISSING,
        top: MISSING,
        cls: Phase::Unknown as u8,
        sq: 0,
    };

    fn to_planes(self) -> [u8; 6] {
        [self.tcf, self.top, self.cls, self.sq, 0, 0]
    }

    fn from_planes([tcf, top, cls, sq, ..]: [u8; 6]) -> Result<Self> {
        let pixel = Self { tcf, top, cls, sq };
        if tcf == MISSING {
            return if pixel == Self::NO_COVERAGE {
                Ok(pixel)
            } else {
                Err(Error::Pixel)
            };
        }
        if tcf > 250 || !fraction_or_missing(top) || cls & 0xc0 != 0 || !(1..=5).contains(&(sq & 7))
        {
            return Err(Error::Pixel);
        }
        Ok(pixel)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fraction_and_top_rounding() {
        assert_eq!(quantize_fraction(0, 0), Ok(255));
        assert_eq!(quantize_fraction(1, 0), Err(Error::Quantization));
        assert_eq!(quantize_fraction(1, 4), Ok(63));
        assert_eq!(quantize_fraction(u32::MAX, u32::MAX), Ok(250));
        assert_eq!(quantize_fraction(0, 1), Ok(0));
        for (input, expected) in [
            (None, 255),
            (Some(i32::MIN), 0),
            (Some(49), 0),
            (Some(50), 1),
            (Some(24_950), 250),
            (Some(i32::MAX), 250),
        ] {
            assert_eq!(quantize_top(input), expected);
        }
    }

    #[test]
    fn packed_class_limits_and_missing_pixels() {
        assert_eq!(model_flags(3, true, 3), Ok(31));
        assert_eq!(model_flags(4, false, 0), Err(Error::Quantization));
        assert_eq!(classification(Phase::Mixed, 7, true), Ok(62));
        assert_eq!(
            classification(Phase::Unknown, 8, true),
            Err(Error::Quantization)
        );
        assert_eq!(satellite_quality(5, 31), Ok(253));
        assert_eq!(satellite_quality(0, 1), Err(Error::Quantization));
        assert_eq!(satellite_quality(6, 31), Err(Error::Quantization));
        assert_eq!(satellite_quality(2, 32), Err(Error::Quantization));
        assert_eq!(
            CldPixel::from_planes([255, 255, 3, 0, 0, 0]),
            Ok(CldPixel::NO_COVERAGE)
        );
        for invalid in [
            [255, 255, 3, 1, 0, 0],
            [10, 2, 64, 1, 0, 0],
            [2, 253, 3, 1, 0, 0],
        ] {
            assert_eq!(CldPixel::from_planes(invalid), Err(Error::Pixel));
        }
    }

    #[test]
    fn dither_preserves_every_fraction_over_10000_world_cells() {
        let mut histogram = [0usize; 250];
        for row in -20..60 {
            for col in -50..75 {
                histogram[usize::from(dither_rank(row, col))] += 1;
            }
        }
        assert_eq!(histogram, [40; 250]);
        assert_ne!(dither_rank(0, 0), dither_rank(10, 0));
        // Locked reference across a negative patch boundary and at the origin.
        assert_eq!(
            [dither_rank(-1, -1), dither_rank(0, 0), dither_rank(0, 1)],
            DITHER_WITNESS
        );
    }

    const DITHER_WITNESS: [u8; 3] = [135, 91, 54];
}
