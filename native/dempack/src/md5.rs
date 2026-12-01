//! RFC 1321, used for pack manifests and pin verification.
use std::io::{self, Read};

const SHIFT: [[u32; 4]; 4] = [
    [7, 12, 17, 22],
    [5, 9, 14, 20],
    [4, 11, 16, 23],
    [6, 10, 15, 21],
];
const K: [u32; 64] = [
    0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613, 0xfd469501,
    0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193, 0xa679438e, 0x49b40821,
    0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d, 0x02441453, 0xd8a1e681, 0xe7d3fbc8,
    0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed, 0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a,
    0xfffa3942, 0x8771f681, 0x6d9d6122, 0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70,
    0x289b7ec6, 0xeaa127fa, 0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665,
    0xf4292244, 0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
    0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb, 0xeb86d391,
];

fn block(state: &mut [u32; 4], bytes: &[u8]) {
    let mut words = [0; 16];
    for (word, chunk) in words.iter_mut().zip(bytes.chunks_exact(4)) {
        *word = u32::from_le_bytes(chunk.try_into().unwrap());
    }
    let [mut a, mut b, mut c, mut d] = *state;
    for (i, constant) in K.into_iter().enumerate() {
        let (f, g) = match i / 16 {
            0 => ((b & c) | (!b & d), i),
            1 => ((d & b) | (!d & c), (5 * i + 1) % 16),
            2 => (b ^ c ^ d, (3 * i + 5) % 16),
            _ => (c ^ (b | !d), (7 * i) % 16),
        };
        let sum = a
            .wrapping_add(f)
            .wrapping_add(constant)
            .wrapping_add(words[g]);
        (a, b, c, d) = (
            d,
            b.wrapping_add(sum.rotate_left(SHIFT[i / 16][i % 4])),
            b,
            c,
        );
    }
    for (v, add) in state.iter_mut().zip([a, b, c, d]) {
        *v = v.wrapping_add(add);
    }
}

pub fn digest(mut source: impl Read) -> io::Result<String> {
    let mut state = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476];
    let mut data = vec![0u8; 1 << 17];
    let mut used = 0usize;
    let mut size = 0u64;
    loop {
        let n = source.read(&mut data[used..])?;
        if n == 0 {
            break;
        }
        size += n as u64;
        used += n;
        let consumed = used / 64 * 64;
        for bytes in data[..consumed].chunks_exact(64) {
            block(&mut state, bytes);
        }
        data.copy_within(consumed..used, 0);
        used -= consumed;
    }
    data[used..128].fill(0);
    data[used] = 0x80;
    let end = if used < 56 { 64 } else { 128 };
    data[end - 8..end].copy_from_slice(&(size * 8).to_le_bytes());
    for bytes in data[..end].chunks_exact(64) {
        block(&mut state, bytes);
    }
    Ok(state
        .into_iter()
        .flat_map(u32::to_le_bytes)
        .map(|b| format!("{b:02x}"))
        .collect())
}

#[cfg(test)]
mod tests {
    #[test]
    fn rfc_vectors() {
        for (input, expected) in [
            ("", "d41d8cd98f00b204e9800998ecf8427e"),
            ("abc", "900150983cd24fb0d6963f7d28e17f72"),
            (
                "12345678901234567890123456789012345678901234567890123456789012345678901234567890",
                "57edf4a22be3c955ac49da2e2107b67a",
            ),
        ] {
            assert_eq!(super::digest(input.as_bytes()).unwrap(), expected);
        }
    }
}
