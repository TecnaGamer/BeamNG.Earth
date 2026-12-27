use sha2::{Digest, Sha256};

// Evaluated only at compile time. The loop stops before incrementing 255.
#[allow(clippy::indexing_slicing, clippy::arithmetic_side_effects)]
const fn crc_table() -> [u32; 256] {
    let mut table = [0; 256];
    let mut i = 0u8;
    loop {
        let mut c = i as u32;
        let mut k = 8u8;
        while k > 0 {
            c = if c & 1 != 0 {
                0xedb88320 ^ (c >> 1)
            } else {
                c >> 1
            };
            k -= 1;
        }
        // Index is a byte, table has 256 slots.
        table[i as usize] = c;
        if i == 255 {
            return table;
        }
        i += 1;
    }
}
const CRC: [u32; 256] = crc_table();
pub fn crc32(parts: &[&[u8]]) -> u32 {
    let mut crc = u32::MAX;
    for part in parts {
        for &b in *part {
            let index = usize::from((crc as u8) ^ b);
            #[allow(clippy::indexing_slicing)] // A byte indexes a complete 256-element table.
            let next = CRC[index];
            crc = next ^ (crc >> 8);
        }
    }
    !crc
}
pub fn sha256(bytes: &[u8]) -> [u8; 32] {
    Sha256::digest(bytes).into()
}

#[derive(Default)]
pub(crate) struct Root(Sha256);
impl Root {
    pub fn add(&mut self, mut entry: [u8; 64]) {
        // Exclude codec, dictionary, stored CRC, offset and stored length.
        entry[6..8].fill(0);
        entry[20..40].fill(0);
        self.0.update(entry);
    }
    pub fn finish(self) -> [u8; 32] {
        self.0.finalize().into()
    }
}
