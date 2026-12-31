//! Wire layout shared by the archive reader and writer. Offsets in the
//! directory are relative to the end of the JSON, not the start of the file.
pub(super) const COPY_CHUNK: usize = 1 << 20;
pub(super) const LENGTH_BYTES: usize = size_of::<u64>();

pub(super) fn prefix(magic: &[u8], index_len: u64) -> Vec<u8> {
    let mut out = Vec::with_capacity(magic.len() + LENGTH_BYTES);
    out.extend_from_slice(magic);
    out.extend_from_slice(&index_len.to_le_bytes());
    out
}

// The JSON directory can declare a length greater than the file itself.
// Preserve the declared offset. Short reads are rejected at item lookup.
pub(super) fn payload_start(magic_len: usize, index_len: u64) -> u128 {
    magic_len as u128 + LENGTH_BYTES as u128 + index_len as u128
}

pub(super) fn is_public_field(key: &str) -> bool {
    !matches!(key, "bbox" | "made")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wire_length_is_little_endian() {
        let bytes = prefix(b"BNGEBAKE1\n", 0x123456);
        assert_eq!(bytes, b"BNGEBAKE1\n\x56\x34\x12\0\0\0\0\0");
        assert_eq!(payload_start(10, 0x123456), bytes.len() as u128 + 0x123456);
    }

    #[test]
    fn oversized_index_does_not_wrap() {
        assert_eq!(payload_start(10, u64::MAX), u64::MAX as u128 + 18);
    }

    #[test]
    fn public_metadata_preserves_unknown_keys() {
        assert!(!is_public_field("made"));
        assert!(!is_public_field("bbox"));
        assert!(is_public_field("BBOX"));
        assert!(is_public_field("new_key"));
    }
}
