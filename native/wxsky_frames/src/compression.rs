use zstd::bulk::{Compressor, Decompressor};
use zstd::zstd_safe::{self, CParameter, DParameter};

use crate::{Error, Result};

pub(crate) const LEVEL: u8 = 19;

pub(crate) fn stored_cap(raw_len: usize) -> usize {
    raw_len + (raw_len >> 8) + 64
}

pub(crate) fn compressor() -> Result<Compressor<'static>> {
    if zstd_safe::version_number() != 10_507 {
        return Err(Error::Compression);
    }
    let mut encoder = Compressor::new(i32::from(LEVEL)).map_err(|_| Error::Compression)?;
    for parameter in [
        CParameter::ContentSizeFlag(true),
        CParameter::ChecksumFlag(false),
        CParameter::DictIdFlag(false),
        CParameter::NbWorkers(0),
    ] {
        encoder
            .set_parameter(parameter)
            .map_err(|_| Error::Compression)?;
    }
    Ok(encoder)
}

pub(crate) fn decoder() -> Result<Decompressor<'static>> {
    let mut decoder = Decompressor::new().map_err(|_| Error::Compression)?;
    decoder
        .set_parameter(DParameter::WindowLogMax(20))
        .map_err(|_| Error::Compression)?;
    Ok(decoder)
}

/// Check the ordinary frame magic, descriptor flags, stored length and declared
/// content size before allocating output. A second frame or skippable frame is invalid.
pub(crate) fn inflate(
    decoder: &mut Decompressor<'_>,
    stored: &[u8],
    raw_len: usize,
) -> Result<Vec<u8>> {
    if !stored.starts_with(&[0x28, 0xb5, 0x2f, 0xfd])
        || stored
            .get(4)
            .is_none_or(|descriptor| descriptor & 0x1f != 0)
    {
        return Err(Error::Compression);
    }
    let frame_len =
        zstd_safe::find_frame_compressed_size(stored).map_err(|_| Error::Compression)?;
    if frame_len != stored.len() {
        return Err(Error::TrailingBytes);
    }
    if !matches!(zstd_safe::get_frame_content_size(stored), Ok(Some(size)) if size == raw_len as u64)
    {
        return Err(Error::Length);
    }
    let mut output = vec![0; raw_len];
    let decoded = decoder
        .decompress_to_buffer(stored, &mut output)
        .map_err(|_| Error::Compression)?;
    if decoded != raw_len {
        return Err(Error::Length);
    }
    Ok(output)
}
