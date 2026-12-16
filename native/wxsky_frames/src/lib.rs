//! Integer MOD1 and CLD1 frames. The wire specification is FORMAT_CLOUD.md.
//! Authenticate BNCI first, then pass its expected head digest to the frame reader.

#![forbid(unsafe_code)]

mod compression;
mod frame;
mod pixel;
mod signature;

pub use frame::{
    EncodedFrame, Frame, Grid, Head, Header, SourceInput, Tile, TileEntry, Vector, BLOCK_PX,
    MAX_FILE_BYTES, TILE_PIXELS,
};
pub use pixel::{
    classification, dither_ranks, equalised_noise_rank, model_flags, quantize_fraction,
    quantize_top, satellite_quality, CldPixel, DitherScale, ModPixel, Phase, Pixel, DITHER_COLS,
    DITHER_ROWS, MISSING,
};
pub use signature::{open_envelope, EnvelopeKind, SignatureVerifier, StrictEd25519};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    Size,
    Length,
    TrailingBytes,
    Magic,
    Version,
    Header,
    Grid,
    Inputs,
    Table,
    TileOrder,
    TileIndex,
    TileHash,
    HeadHash,
    Pixel,
    Vector,
    Quantization,
    Compression,
    Signature,
}

pub type Result<T> = core::result::Result<T, Error>;

impl core::fmt::Display for Error {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for Error {}
