use crate::grib::{Metadata, Packing};
use crate::{Grib2, Product, Result};

#[derive(Debug)]
pub struct Quantized {
    pub(crate) meta: Metadata,
    pub(crate) sha256: [u8; 32],
    pub(crate) pixels: Vec<u8>,
    pub(crate) unknown_flags: usize,
}

impl Quantized {
    pub fn pixels(&self) -> &[u8] {
        &self.pixels
    }
}

pub fn quantize(grib: &Grib2) -> Result<Quantized> {
    let packed = grib.meta.packing;
    let scale = Scale::new(packed)?;
    // A PNG sample has at most 16 bits. Precompute the exact integer results
    // once per possible sample, rather than dividing per pixel.
    let codes: Vec<_> = (0..(1 << packed.depth))
        .map(|sample| scale.code(grib.meta.product, sample))
        .collect::<Result<_>>()?;
    let mut pixels = Vec::with_capacity(grib.meta.grid.pixels());
    let mut unknown_flags = 0;
    let mut append = |sample: usize| {
        let (code, unknown) = codes[sample];
        pixels.push(code);
        unknown_flags += usize::from(unknown);
    };
    if packed.depth == 8 {
        for &sample in &grib.packed {
            append(usize::from(sample));
        }
    } else {
        for pair in grib.packed.chunks_exact(2) {
            append(usize::from(u16::from_be_bytes([pair[0], pair[1]])));
        }
    }
    Ok(Quantized {
        meta: grib.meta,
        sha256: grib.sha256,
        pixels,
        unknown_flags,
    })
}

#[derive(Debug)]
struct Scale {
    origin: i128,
    step: i128,
    denominator: i128,
}

const OVERFLOW: &str = "GRIB2 packing exceeds the exact i128 scaling range";

impl Scale {
    fn new(packing: Packing) -> Result<Self> {
        let bits = packing.reference;
        let exponent = ((bits >> 23) & 255) as i32;
        let fraction = bits & 0x7f_ffff;
        let (mut mantissa, mut exp) = match exponent {
            255 => return Err("GRIB2 reference value must be finite".into()),
            0 => (fraction, -149),
            _ => (fraction | 0x80_0000, exponent - 150),
        };
        if mantissa == 0 {
            exp = packing.binary;
        } else {
            let zeros = mantissa.trailing_zeros();
            mantissa >>= zeros;
            exp += zeros as i32;
        }
        let common = exp.min(packing.binary);
        let pow2 = |n: i32| 2i128.checked_pow(n as u32).ok_or(OVERFLOW);
        let pow5 = |n: i32| 5i128.checked_pow(n as u32).ok_or(OVERFLOW);
        let mut origin = i128::from(mantissa)
            .checked_mul(pow2(exp - common)?)
            .ok_or(OVERFLOW)?;
        if bits >> 31 == 1 {
            origin = -origin;
        }
        let mut step = pow2(packing.binary - common)?;
        let mut denominator = 1i128;
        // Cancel the powers of two in 10^D before multiplying.
        let shift = common - packing.decimal;
        if shift >= 0 {
            let factor = pow2(shift)?;
            origin = origin.checked_mul(factor).ok_or(OVERFLOW)?;
            step = step.checked_mul(factor).ok_or(OVERFLOW)?;
        } else {
            denominator = pow2(-shift)?;
        }
        if packing.decimal >= 0 {
            denominator = denominator
                .checked_mul(pow5(packing.decimal)?)
                .ok_or(OVERFLOW)?;
        } else {
            let factor = pow5(-packing.decimal)?;
            origin = origin.checked_mul(factor).ok_or(OVERFLOW)?;
            step = step.checked_mul(factor).ok_or(OVERFLOW)?;
        }
        Ok(Self {
            origin,
            step,
            denominator,
        })
    }

    fn code(&self, product: Product, sample: i128) -> Result<(u8, bool)> {
        let y = self
            .step
            .checked_mul(sample)
            .and_then(|x| self.origin.checked_add(x))
            .ok_or(OVERFLOW)?;
        let d = self.denominator;
        let whole = y.div_euclid(d);
        let remainder = y.rem_euclid(d);
        let integer = (remainder == 0).then_some(whole);
        // floor(k*y + 1/2). Use the remainder to avoid doubling the denominator.
        let round = |k: i128| -> Result<i128> {
            let scaled = y.checked_mul(k).ok_or(OVERFLOW)?;
            let r = scaled.rem_euclid(d);
            Ok(scaled.div_euclid(d) + i128::from(r >= d - r))
        };
        let code = match product {
            Product::Reflectivity if integer == Some(-999) => 255,
            Product::Reflectivity if whole < 5 => 0,
            Product::Reflectivity if whole >= 95 => 254,
            Product::Reflectivity => (round(2)? + 64) as u8,
            // The CONUS EchoTop_18 fixture carries -1 in covered areas without
            // a top and -3 outside coverage. Other negatives give no usable top.
            Product::EchoTop18 if integer == Some(-1) => 0,
            Product::EchoTop18 if whole < 0 => 255,
            Product::EchoTop18 if whole >= 25 => 250,
            Product::EchoTop18 => round(10)? as u8,
            Product::PrecipFlag => match integer {
                Some(0) => 0,
                Some(1) => 1,
                Some(3) => 2,
                Some(6 | 96) => 3,
                Some(7) => 4,
                Some(10 | 91) => 5,
                Some(-3) => 255,
                _ => return Ok((255, true)),
            },
        };
        Ok((code, false))
    }
}
