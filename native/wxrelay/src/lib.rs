//! Offline MRMS radar writer for S2 FORMAT.md r1.
//!
//! ```text
//! pub fn decode_gzip(download: &[u8]) -> Result<Grib2>
//! pub fn quantize(grib: &Grib2) -> Result<Quantized>
//! pub fn encode_frame(domain: Domain, bucket: u32, inputs: &[Quantized],
//!                     previous: Option<&MotionHistory>) -> Result<EncodedFrame>
//! pub fn replay(input: &Path, output: &Path, domain: Domain,
//!               signing: Option<(&VerifyingKey, &EnvelopeSigner<'_>)>) -> Result<ReplayStats>
//! pub type EnvelopeSigner<'a> = dyn Fn(&[u8]) -> [u8; 64] + 'a;
//! pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
//! ```
//!
//! The decoder takes the original gzip object. Its digest goes into the frame input
//! record. A frame supplies the motion history for the next bucket of the same
//! domain and grid. Replay accepts a flat directory of `.grib2.gz` files and
//! publishes a fresh `radar/` tree. Passing no signer fills envelope signatures
//! with zeroes. Signed replay verifies each envelope against the supplied public key.

#![forbid(unsafe_code)]

mod frame;
mod grib;
mod quantize;
mod replay;

pub use frame::{encode_frame, EncodedFrame, MotionHistory};
pub use grib::{decode_gzip, Grib2, Grid, Product};
pub use quantize::{quantize, Quantized};
pub use replay::{replay, EnvelopeSigner, ReplayStats};

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

pub const BUCKET_S: u16 = 120;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Domain {
    Conus,
    Alaska,
    Hawaii,
    Carib,
    Guam,
}

impl Domain {
    pub(crate) fn expected_grid(self) -> Option<Grid> {
        match self {
            Self::Conus => Some(Grid {
                lat0: 54_995_000,
                lon0: -129_995_000,
                dlat: 10_000,
                dlon: 10_000,
                nx: 7000,
                ny: 3500,
            }),
            // Require a fixture-backed grid before enabling each additional domain.
            Self::Alaska | Self::Hawaii | Self::Carib | Self::Guam => None,
        }
    }

    pub fn id(self) -> &'static str {
        match self {
            Self::Conus => "conus",
            Self::Alaska => "alaska",
            Self::Hawaii => "hawaii",
            Self::Carib => "carib",
            Self::Guam => "guam",
        }
    }

    pub fn num(self) -> u8 {
        match self {
            Self::Conus => 1,
            Self::Alaska => 2,
            Self::Hawaii => 3,
            Self::Carib => 4,
            Self::Guam => 5,
        }
    }
}

impl std::str::FromStr for Domain {
    type Err = Box<dyn std::error::Error + Send + Sync>;

    fn from_str(id: &str) -> Result<Self> {
        [
            Self::Conus,
            Self::Alaska,
            Self::Hawaii,
            Self::Carib,
            Self::Guam,
        ]
        .into_iter()
        .find(|domain| domain.id() == id)
        .ok_or_else(|| format!("unknown MRMS domain {id:?}").into())
    }
}

fn hex(digest: &[u8]) -> String {
    use std::fmt::Write as _;
    let mut result = String::with_capacity(2 * digest.len());
    for byte in digest {
        let _ = write!(result, "{byte:02x}");
    }
    result
}

#[cfg(test)]
mod tests;
