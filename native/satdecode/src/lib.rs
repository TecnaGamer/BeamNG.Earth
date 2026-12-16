//! Relay-side satellite cloud decoding from caller-supplied byte ranges.

#![forbid(unsafe_code)]

pub mod cloud;
pub mod hdf5;
pub mod projection;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    Range,
    Read,
    Limit,
    Malformed,
    Unsupported,
    Checksum,
    Cycle,
    NotFound,
    MissingChunk,
    Compression,
    Grid,
    Sample,
}

pub type Result<T> = core::result::Result<T, Error>;

impl core::fmt::Display for Error {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for Error {}
