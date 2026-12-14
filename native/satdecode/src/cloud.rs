//! Product sample decoding and CLD1 quantization for the relay.

use wxsky_frames::{
    classification, quantize_fraction, quantize_top, satellite_quality, CldPixel, Phase, Pixel,
    MISSING,
};

use crate::{Error, Result};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum MaskProduct {
    GoesAcm,
    HimawariCmsk,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Mask {
    Clear,
    ProbablyClear,
    ProbablyCloudy,
    Cloudy,
}

impl MaskProduct {
    /// Interpret the raw HDF5 byte, including Himawari's signed -128 fill.
    pub fn decode(self, raw: u8) -> Result<Option<Mask>> {
        let fill = match self {
            Self::GoesAcm => 255,
            Self::HimawariCmsk => 128,
        };
        match raw {
            0 => Ok(Some(Mask::Clear)),
            1 => Ok(Some(Mask::ProbablyClear)),
            2 => Ok(Some(Mask::ProbablyCloudy)),
            3 => Ok(Some(Mask::Cloudy)),
            value if value == fill => Ok(None),
            _ => Err(Error::Sample),
        }
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub struct MaskCount {
    weight: u32,
    denominator: u32,
}

impl MaskCount {
    /// Fill contributes neither weight nor denominator. Each observation
    /// contributes two denominator units.
    pub fn add(&mut self, sample: Option<Mask>) -> Result<()> {
        if let Some(sample) = sample {
            let denominator = self.denominator.checked_add(2).ok_or(Error::Limit)?;
            self.weight += match sample {
                Mask::Clear | Mask::ProbablyClear => 0,
                Mask::ProbablyCloudy => 1,
                Mask::Cloudy => 2,
            };
            self.denominator = denominator;
        }
        Ok(())
    }

    pub fn fraction(self) -> Result<u8> {
        quantize_fraction(self.weight, self.denominator).map_err(|_| Error::Sample)
    }
}

pub fn mask_fraction(product: MaskProduct, samples: &[u8]) -> Result<u8> {
    let mut count = MaskCount::default();
    for &sample in samples {
        count.add(product.decode(sample)?)?;
    }
    count.fraction()
}

/// CCLF CF1..CF5 are percent in u8, with 255 as fill.
pub fn cclf_layer_fraction(raw: u8) -> Result<u8> {
    match raw {
        0..=100 => quantize_fraction(u32::from(raw), 100).map_err(|_| Error::Sample),
        255 => Ok(MISSING),
        _ => Err(Error::Sample),
    }
}

/// CCLF TCF is packed in u16 at scale 1/65535, with 65535 as fill.
pub fn cclf_total_fraction(raw: u16) -> Result<u8> {
    match raw {
        0..=65530 => quantize_fraction(u32::from(raw), 65535).map_err(|_| Error::Sample),
        65535 => Ok(MISSING),
        _ => Err(Error::Sample),
    }
}

/// ACHAF HT in MSL metres, rounded from the measured 0.305204 m scale.
pub fn goes_top_metres(raw: u16) -> Result<Option<i32>> {
    match raw {
        0..=65530 => Ok(Some(
            ((i64::from(raw) * 305_204 + 500_000) / 1_000_000) as i32,
        )),
        65535 => Ok(None),
        _ => Err(Error::Sample),
    }
}

/// Himawari CHGT CldTopHght, read as the raw binary32 bit pattern.
/// Conversion to whole MSL metres rounds ties away from zero.
pub fn himawari_top_metres(raw: u32) -> Result<Option<i32>> {
    const NEG_999: u32 = (-999.0f32).to_bits();
    const NEG_300: u32 = (-300.0f32).to_bits();
    const POS_20000: u32 = 20_000.0f32.to_bits();
    if raw == NEG_999 {
        return Ok(None);
    }
    let sign = raw >> 31;
    if (sign == 0 && raw > POS_20000) || (sign == 1 && raw > NEG_300) {
        return Err(Error::Sample);
    }
    let exponent = ((raw >> 23) & 255) as i32 - 127;
    if exponent < -1 {
        return Ok(Some(0));
    }
    let significand = (raw & 0x7f_ffff) | (1 << 23);
    let shift = 23 - exponent;
    let magnitude = ((significand + (1 << (shift - 1))) >> shift) as i32;
    Ok(Some(if sign == 0 { magnitude } else { -magnitude }))
}

/// Relay-supplied cloud classification and quality for one CLD1 cell.
#[derive(Clone, Copy, Debug)]
pub struct CloudFields {
    pub top_metres_msl: Option<i32>,
    pub phase: Phase,
    /// Low, middle and high layer presence in the low three bits.
    pub layers: u8,
    pub opaque: bool,
    pub satellite: u8,
    pub quality: u8,
}

impl CloudFields {
    pub fn cld1_pixel(self, fraction: u8) -> Result<CldPixel> {
        if fraction == MISSING {
            return Ok(CldPixel::NO_COVERAGE);
        }
        if fraction > 250 || self.satellite == 0 {
            return Err(Error::Sample);
        }
        Ok(CldPixel {
            tcf: fraction,
            top: quantize_top(self.top_metres_msl),
            cls: classification(self.phase, self.layers, self.opaque).map_err(|_| Error::Sample)?,
            sq: satellite_quality(self.satellite, self.quality).map_err(|_| Error::Sample)?,
        })
    }
}
