//! Unfiltered RGB scanlines, and a single IDAT carrying the existing
//! level-zero zlib stream. Write chunks directly into the final buffer.
use flate2::Crc;

pub(super) fn rows(rgb: &[u8], row: usize, raw: &mut [u8]) {
    for (src, dst) in rgb.chunks_exact(row).zip(raw.chunks_exact_mut(row + 1)) {
        dst[0] = 0;
        dst[1..].copy_from_slice(src);
    }
}

fn chunk<'a>(dst: &'a mut [u8], tag: &[u8; 4], data: &[u8]) -> &'a mut [u8] {
    let (out, rest) = dst.split_at_mut(data.len() + 12);
    out[..4].copy_from_slice(&(data.len() as u32).to_be_bytes());
    out[4..8].copy_from_slice(tag);
    let end = 8 + data.len();
    out[8..end].copy_from_slice(data);
    let mut crc = Crc::new();
    crc.update(&out[4..end]);
    out[end..].copy_from_slice(&crc.sum().to_be_bytes());
    rest
}

pub(super) const OVERHEAD: usize = 8 + 3 * 12 + 13;

pub(super) fn assemble(width: u32, height: u32, stream: &[u8], out: &mut [u8]) {
    out[..8].copy_from_slice(b"\x89PNG\r\n\x1a\n");
    let mut header = [0; 13];
    header[..4].copy_from_slice(&width.to_be_bytes());
    header[4..8].copy_from_slice(&height.to_be_bytes());
    header[8] = 8;
    header[9] = 2;
    let dst = chunk(&mut out[8..], b"IHDR", &header);
    let dst = chunk(dst, b"IDAT", stream);
    let tail = chunk(dst, b"IEND", &[]);
    debug_assert!(tail.is_empty());
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scanlines() {
        let mut raw = [255; 8];
        rows(&[1, 2, 3, 4, 5, 6], 3, &mut raw);
        assert_eq!(raw, [0, 1, 2, 3, 0, 4, 5, 6]);
    }
    #[test]
    fn crc_and_chunk_lengths() {
        let mut buf = [0; OVERHEAD + 3];
        assemble(1, 1, b"abc", &mut buf);
        assert_eq!(&buf[29..33], &[0x90, 0x77, 0x53, 0xde]);
        assert_eq!(&buf[33..44], b"\0\0\0\x03IDATabc");
        assert_eq!(&buf[48..], b"\0\0\0\0IEND\xaeB\x60\x82");
    }
}
