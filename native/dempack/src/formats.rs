//! BNGP and BNGI as in server/tilepack.py. Class12 stores four row-major tile classes
//! per byte, least-significant pair first. Mask BNGP payloads are lossless grayscale WebP (RGB replicated).
use crate::grid::{TILE, TILES, Z};
use crate::Result;
use image_webp::{ColorType, WebPDecoder, WebPEncoder};
use std::collections::BTreeMap;
use std::io::Cursor;

pub const K: u8 = 3;
pub const CLASS_RUN_MIN: usize = 32;
const ZSTD_BLOCK_MAX: usize = 128 * 1024;
pub const TERRARIUM_ZERO: i32 = 32768 * 256;
pub const TERRARIUM_SCALE: i32 = 256;
pub const TERRARIUM_MAX: i32 = (1 << 24) - 1;

#[derive(Clone, Copy, PartialEq, Eq, Debug, serde::Deserialize, serde::Serialize)]
#[repr(u8)]
pub enum Class {
    Sea,
    G,
    D,
    P,
}

pub struct Classes(Vec<u8>);

impl Classes {
    pub fn new() -> Self {
        Self(vec![0; TILES * TILES / 4])
    }

    pub fn set(&mut self, x: u32, y: u32, class: Class) {
        let i = y as usize * TILES + x as usize;
        let shift = (i & 3) * 2;
        self.0[i >> 2] = (self.0[i >> 2] & !(3 << shift)) | ((class as u8) << shift);
    }

    pub fn encode(&self) -> Vec<u8> {
        // A standard single-segment Zstandard frame with a 4-byte content size.
        // Raw and RLE blocks make the compressed bytes independent of native encoder
        // versions, vector implementations, word size and thread scheduling.
        let mut bytes = vec![0x28, 0xb5, 0x2f, 0xfd, 0xa0];
        bytes.extend_from_slice(&(self.0.len() as u32).to_le_bytes());
        let mut start = 0;
        let mut at = 0;
        while at < self.0.len() {
            let end = (at + ZSTD_BLOCK_MAX).min(self.0.len());
            let len = self.0[at..end]
                .iter()
                .take_while(|&&q| q == self.0[at])
                .count();
            if len >= CLASS_RUN_MIN {
                if start < at {
                    zstd_block(&mut bytes, &self.0[start..at], false, false);
                }
                zstd_block(
                    &mut bytes,
                    &self.0[at..at + len],
                    true,
                    at + len == self.0.len(),
                );
                at += len;
                start = at;
            } else {
                at = (at + len).min(start + ZSTD_BLOCK_MAX);
                if at == start + ZSTD_BLOCK_MAX || at == self.0.len() {
                    zstd_block(&mut bytes, &self.0[start..at], false, at == self.0.len());
                    start = at;
                }
            }
        }
        bytes
    }

    #[cfg(test)]
    pub fn decode(data: &[u8]) -> Result<Self> {
        let pixels = zstd::bulk::decompress(data, TILES * TILES / 4)?;
        if pixels.len() != TILES * TILES / 4 {
            return Err("class12 has the wrong length".into());
        }
        Ok(Self(pixels))
    }

    #[cfg(test)]
    pub fn get(&self, x: u32, y: u32) -> Class {
        let i = y as usize * TILES + x as usize;
        [Class::Sea, Class::G, Class::D, Class::P][(self.0[i >> 2] >> ((i & 3) * 2) & 3) as usize]
    }
}

fn zstd_block(out: &mut Vec<u8>, bytes: &[u8], rle: bool, last: bool) {
    let header = ((bytes.len() as u32) << 3) | (u32::from(rle) << 1) | u32::from(last);
    out.extend_from_slice(&header.to_le_bytes()[..3]);
    out.extend_from_slice(if rle { &bytes[..1] } else { bytes });
}

pub type Tiles = BTreeMap<usize, Vec<u8>>;
pub type PackKey = (u8, u32, u32);

pub fn pack_path((z, x, y): PackKey) -> String {
    format!("{z}/{x}/{y}.bngp")
}

pub fn slot(z: u8, x: u32, y: u32) -> usize {
    let k = z.min(K);
    let low = (1 << k) - 1;
    (((y & low) << k) + (x & low)) as usize
}

pub fn pack(key @ (z, x, y): PackKey, tiles: &Tiles) -> Result<Vec<u8>> {
    let k = z.min(K);
    let n = 1 << (2 * k);
    let size: usize = tiles.values().map(Vec::len).sum();
    if tiles.keys().any(|&i| i >= n) || size > u32::MAX as usize {
        return Err(format!("tile outside pack {}", pack_path(key)).into());
    }
    let mut out = Vec::with_capacity(16 + n * 8 + size);
    out.extend_from_slice(&[b'B', b'N', b'G', b'P', 1, k, z, 0]);
    out.extend_from_slice(&x.to_le_bytes());
    out.extend_from_slice(&y.to_le_bytes());
    let mut off = 0;
    for i in 0..n {
        let len = tiles.get(&i).map_or(0, Vec::len) as u32;
        out.extend_from_slice(&u32::to_le_bytes(off));
        out.extend_from_slice(&len.to_le_bytes());
        off += len;
    }
    for tile in tiles.values() {
        out.extend_from_slice(tile);
    }
    Ok(out)
}

pub fn unpack(key: PackKey, bytes: &[u8]) -> Result<BTreeMap<usize, &[u8]>> {
    let (z, x, y) = key;
    let k = z.min(K);
    let n = 1 << (2 * k);
    let start = 16 + n * 8;
    if bytes.len() < start
        || &bytes[..8] != [b'B', b'N', b'G', b'P', 1, k, z, 0]
        || bytes[8..12] != x.to_le_bytes()
        || bytes[12..16] != y.to_le_bytes()
    {
        return Err("invalid BNGP header".into());
    }
    let mut tiles = BTreeMap::new();
    let data = &bytes[start..];
    for (i, entry) in bytes[16..start].chunks_exact(8).enumerate() {
        let off = u32::from_le_bytes(entry[..4].try_into().unwrap()) as usize;
        let len = u32::from_le_bytes(entry[4..].try_into().unwrap()) as usize;
        if len != 0 {
            let body = data
                .get(off..)
                .and_then(|tail| tail.get(..len))
                .ok_or("invalid BNGP tile range")?;
            tiles.insert(i, body);
        }
    }
    Ok(tiles)
}

pub fn index(keys: impl IntoIterator<Item = PackKey>) -> Vec<u8> {
    let mut out = vec![b'B', b'N', b'G', b'I', 1, K, Z, 0];
    let offsets: Vec<_> = (0..=Z)
        .map(|z| {
            let n = 1usize << z.saturating_sub(K);
            let off = out.len();
            out.resize(off + (n * n).div_ceil(8), 0);
            (off, n)
        })
        .collect();
    for (z, x, y) in keys {
        let (off, n) = offsets[z as usize];
        let i = y as usize * n + x as usize;
        out[off + (i >> 3)] |= 1 << (i & 7);
    }
    out
}

fn webp(rgb: &[u8]) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    WebPEncoder::new(&mut out).encode(rgb, TILE as u32, TILE as u32, ColorType::Rgb8)?;
    Ok(out)
}

pub fn mask_webp(weights: &[u8]) -> Result<Vec<u8>> {
    let rgb: Vec<_> = weights.iter().flat_map(|&q| [q; 3]).collect();
    webp(&rgb)
}

pub fn ticks(metres: f32) -> Result<i32> {
    let ticks =
        libm::rint(f64::from(metres) * f64::from(TERRARIUM_SCALE)) + f64::from(TERRARIUM_ZERO);
    if !(0.0..=f64::from(TERRARIUM_MAX)).contains(&ticks) {
        return Err(format!("height {metres} outside Terrarium range").into());
    }
    Ok(ticks as i32)
}

pub fn metres(ticks: i32) -> f32 {
    (ticks - TERRARIUM_ZERO) as f32 / TERRARIUM_SCALE as f32
}

pub fn encode(heights: &[i32]) -> Result<Vec<u8>> {
    let rgb: Vec<_> = heights
        .iter()
        .flat_map(|n| {
            let [_, r, g, b] = n.to_be_bytes();
            [r, g, b]
        })
        .collect();
    webp(&rgb)
}

pub fn decode(bytes: &[u8]) -> Result<Vec<i32>> {
    let mut decoder = WebPDecoder::new(Cursor::new(bytes))?;
    if decoder.dimensions() != (TILE as u32, TILE as u32)
        || decoder.is_lossy()
        || decoder.is_animated()
    {
        return Err("expected 512x512 static lossless Terrarium WebP".into());
    }
    let len = decoder.output_buffer_size().ok_or("invalid WebP size")?;
    let mut rgb = vec![0; len];
    decoder.read_image(&mut rgb)?;
    let channels = if decoder.has_alpha() { 4 } else { 3 };
    if channels == 4 && rgb.chunks_exact(4).any(|p| p[3] != 255) {
        return Err("transparent Terrarium pixel".into());
    }
    Ok(rgb
        .chunks_exact(channels)
        .map(|p| i32::from_be_bytes([0, p[0], p[1], p[2]]))
        .collect())
}

pub fn downsample(child: &[i32], parent: &mut [i32], dx: usize, dy: usize) {
    let half = TILE / 2;
    for y in 0..half {
        for x in 0..half {
            let i = y * 2 * TILE + x * 2;
            let sum = ((child[i] + child[i + 1]) + child[i + TILE]) + child[i + TILE + 1];
            let q = sum / 4;
            let r = sum % 4;
            parent[(dy * half + y) * TILE + dx * half + x] =
                q + i32::from(r > 2 || (r == 2 && q & 1 != 0));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn class12_round_trip_and_byte_order() {
        let mut classes = Classes::new();
        for (x, class) in [Class::Sea, Class::G, Class::D, Class::P]
            .into_iter()
            .enumerate()
        {
            classes.set(x as u32, 0, class);
        }
        classes.set(4095, 4095, Class::P);
        let decoded = Classes::decode(&classes.encode()).unwrap();
        assert_eq!(decoded.0[0], 0b11100100);
        assert_eq!(decoded.get(4095, 4095), Class::P);
        assert_eq!(decoded.get(0, 1), Class::Sea);
        assert_eq!(decoded.0, classes.0);
    }

    #[test]
    fn pack_and_index_follow_bng_format() {
        let key = (1, 0, 0);
        let bytes = pack(key, &Tiles::from([(1, vec![33]), (3, vec![88, 99])])).unwrap();
        let mut expected = b"BNGP\x01\x01\x01\x00".to_vec();
        for v in [0u32, 0, 0, 0, 0, 1, 1, 0, 1, 2] {
            expected.extend(v.to_le_bytes());
        }
        expected.extend([33, 88, 99]);
        assert_eq!(bytes, expected);
        assert_eq!(
            unpack(key, &bytes).unwrap(),
            BTreeMap::from([(1, &[33][..]), (3, &[88, 99][..])])
        );
        let idx = index([key, (4, 1, 1)]);
        assert_eq!(&idx[..13], b"BNGI\x01\x03\x0c\x00\x00\x01\x00\x00\x08");
    }

    #[test]
    fn terrarium_roundtrip_and_pyramid() {
        let mut child = vec![TERRARIUM_ZERO; TILE * TILE];
        child[..2].copy_from_slice(&[ticks(-4.5).unwrap(), ticks(2.0).unwrap()]);
        let mut out = vec![TERRARIUM_ZERO; child.len()];
        downsample(&child, &mut out, 1, 1);
        assert_eq!(metres(out[TILE * TILE / 2 + TILE / 2]), -0.625);
        assert_eq!(decode(&encode(&child).unwrap()).unwrap(), child);
    }
}
