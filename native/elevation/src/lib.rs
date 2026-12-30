//! Decode a provider's native-size Terrarium tile directly to row-major metres.
//! Leave resampling, unusual formats and recovery from partial downloads to the caller.
use std::io::Cursor;

#[inline]
pub fn terrarium_value(r: u8, g: u8, b: u8) -> f32 {
    r as f32 * 256.0 + g as f32 + b as f32 / 256.0 - 32768.0
}

fn native_size(data: &[u8]) -> Option<(usize, usize)> {
    // The providers publish 8-bit RGB(A) PNG and single-frame lossless WebP.
    // Other modes use Pillow's colour conversion and alpha-aware resampling.
    if data.starts_with(b"\x89PNG\r\n\x1a\n")
        && data.get(12..16) == Some(b"IHDR")
        && data.get(24) == Some(&8)
        && matches!(data.get(25), Some(2 | 6))
    {
        let width = u32::from_be_bytes(data.get(16..20)?.try_into().ok()?);
        let height = u32::from_be_bytes(data.get(20..24)?.try_into().ok()?);
        return Some((width as usize, height as usize));
    }
    if data.starts_with(b"RIFF")
        && data.get(8..16) == Some(b"WEBPVP8L")
        && data.get(20) == Some(&0x2f)
    {
        // The final RIFF pad is part of the advertised download. A VP8L
        // decoder can recover all pixels even when that byte never arrived.
        let length = u32::from_le_bytes(data.get(4..8)?.try_into().ok()?) as usize;
        if length > data.len() - 8 {
            return None;
        }
        let header = u32::from_le_bytes(data.get(21..25)?.try_into().ok()?);
        return Some((
            ((header & 0x3fff) + 1) as usize,
            (((header >> 14) & 0x3fff) + 1) as usize,
        ));
    }
    None
}

/// A valid decode always has exactly size² entries. Reject unsupported sizes
/// and encodings before allocating an output proportional to the image header.
pub fn decode(data: &[u8], size: usize) -> Option<Vec<f32>> {
    if !(1..=4096).contains(&size) || native_size(data)? != (size, size) {
        return None;
    }
    if data.starts_with(b"RIFF") {
        let mut reader = image_webp::WebPDecoder::new(Cursor::new(data)).ok()?;
        if reader.is_animated() || reader.dimensions() != (size as u32, size as u32) {
            return None;
        }
        let channels = if reader.has_alpha() { 4 } else { 3 };
        let bytes = size * size * channels;
        if reader.output_buffer_size()? != bytes {
            return None;
        }
        let mut pixels = vec![0; bytes];
        reader.read_image(&mut pixels).ok()?;
        let mut out = Vec::with_capacity(size * size);
        append(&mut out, &pixels, channels);
        return Some(out);
    }

    let mut decoder = png::Decoder::new(Cursor::new(data));
    decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
    let mut reader = decoder.read_info().ok()?;
    let channels = match reader.output_color_type() {
        (png::ColorType::Rgb, png::BitDepth::Eight) => 3,
        (png::ColorType::Rgba, png::BitDepth::Eight) => 4,
        _ => return None,
    };
    if reader.output_buffer_size() != size * size * channels {
        return None;
    }
    // Adam7 emits sub-rows in pass order. Let the PNG reader scatter
    // those into the final raster. The normal provider path needs one row.
    if reader.info().interlaced {
        let mut pixels = vec![0; reader.output_buffer_size()];
        let info = reader.next_frame(&mut pixels).ok()?;
        if (info.width as usize, info.height as usize) != (size, size) {
            return None;
        }
        let mut out = Vec::with_capacity(size * size);
        append(&mut out, &pixels, channels);
        return Some(out);
    }
    let mut out = Vec::with_capacity(size * size);
    // Ask for the end-of-frame too, so an error after the last row still
    // reaches the same fallback as a failed full-raster decode.
    while let Some(row) = reader.next_row().ok()? {
        if row.data().len() != size * channels || out.len() == size * size {
            return None;
        }
        append(&mut out, row.data(), channels);
    }
    (out.len() == size * size).then_some(out)
}

// Native-size tiles never resample. Skip alpha directly, even for an
// entirely opaque image, without scanning and repacking it into RGB.
fn append(out: &mut Vec<f32>, bytes: &[u8], channels: usize) {
    if channels == 4 {
        out.extend(
            bytes
                .as_chunks::<4>()
                .0
                .iter()
                .map(|&[r, g, b, _]| terrarium_value(r, g, b)),
        );
    } else {
        out.extend(
            bytes
                .as_chunks::<3>()
                .0
                .iter()
                .map(|&[r, g, b]| terrarium_value(r, g, b)),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn png(data: &[u8], color: png::ColorType) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, 2, 2);
        encoder.set_color(color);
        encoder.set_depth(png::BitDepth::Eight);
        encoder
            .write_header()
            .unwrap()
            .write_image_data(data)
            .unwrap();
        bytes
    }

    const RGB: [u8; 12] = [0, 0, 0, 128, 0, 0, 128, 1, 128, 255, 255, 255];
    const HEIGHTS: [f32; 4] = [-32768., 0., 1.5, 32768. - 1. / 256.];

    #[test]
    fn png_rows_preserve_order_and_ignore_alpha() {
        let rgba: Vec<_> = RGB
            .as_chunks::<3>()
            .0
            .iter()
            .enumerate()
            .flat_map(|(i, t)| [t[0], t[1], t[2], i as u8 * 85])
            .collect();
        for image in [
            png(&RGB, png::ColorType::Rgb),
            png(&rgba, png::ColorType::Rgba),
        ] {
            assert_eq!(decode(&image, 2).unwrap(), HEIGHTS);
            for size in [0, 1, 3, 4097, usize::MAX] {
                assert!(decode(&image, size).is_none());
            }
            let idat = image.windows(4).position(|s| s == b"IDAT").unwrap();
            assert!(decode(&image[..idat + 6], 2).is_none());
        }
    }

    #[test]
    fn webp_dimensions_and_riff_length() {
        let mut bytes = Vec::new();
        image_webp::WebPEncoder::new(&mut bytes)
            .encode(&RGB, 2, 2, image_webp::ColorType::Rgb8)
            .unwrap();
        assert_eq!(decode(&bytes, 2).unwrap(), HEIGHTS);
        assert!(decode(&bytes, 1).is_none());
        for n in 0..bytes.len() {
            assert!(decode(&bytes[..n], 2).is_none());
        }
    }

    #[test]
    fn unsupported_color_and_headers_return_no_pixels() {
        assert!(decode(&png(&[1, 2, 3, 4], png::ColorType::Grayscale), 2).is_none());
        let bytes = png(&RGB, png::ColorType::Rgb);
        for n in 0..=26 {
            assert!(decode(&bytes[..n], 2).is_none());
        }
    }
}
