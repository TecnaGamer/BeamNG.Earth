use sha2::{Digest, Sha256};
use zstd::{bulk::Compressor, zstd_safe::CParameter};

use crate::{Domain, Grid, Product, Quantized, Result, BUCKET_S};

const BLOCK: usize = 64;
const MOTION: usize = 128;
const BLOCK_PIXELS: usize = BLOCK * BLOCK;
const BLOCK_RAW: usize = BLOCK_PIXELS * 5;
const MAX_FILE: usize = 32 << 20;
pub(crate) const ZLEVEL: i32 = 19;
const NO_VECTOR: [u8; 2] = [128, 128];
const SEARCH: usize = 12;
const SOURCE: u8 = 1;
// Proposed FORMAT.md §3.4 behavior, pending the r1 format ruling.
const ALLOW_UNKNOWN_ECHO_TOP_ON_COVERED_PIXELS: bool = true;

pub struct EncodedFrame {
    pub bytes: Vec<u8>,
    pub head_len: usize,
    pub head_sha256: [u8; 32],
    pub echo_pixels: u32,
    pub history: MotionHistory,
}

pub struct MotionHistory {
    domain: Domain,
    grid: Grid,
    bucket: u32,
    reduced: Reduced,
}

pub(crate) fn compressor() -> Result<Compressor<'static>> {
    if zstd::zstd_safe::version_number() != 10_507 {
        return Err("wxrelay requires libzstd 1.5.7".into());
    }
    let mut encoder = Compressor::new(ZLEVEL)?;
    encoder.set_parameter(CParameter::ContentSizeFlag(true))?;
    encoder.set_parameter(CParameter::ChecksumFlag(false))?;
    encoder.set_parameter(CParameter::DictIdFlag(false))?;
    encoder.set_parameter(CParameter::NbWorkers(0))?;
    Ok(encoder)
}

pub fn encode_frame(
    domain: Domain,
    bucket: u32,
    inputs: &[Quantized],
    previous: Option<&MotionHistory>,
) -> Result<EncodedFrame> {
    let mut products = [None; 3];
    for input in inputs {
        if input.meta.valid_unix / u32::from(BUCKET_S) != bucket {
            return Err("frame input belongs to a different bucket".into());
        }
        if products[input.meta.product.slot()].replace(input).is_some() {
            return Err("duplicate product in frame".into());
        }
    }
    let reflectivity =
        products[Product::Reflectivity.slot()].ok_or("frame requires reflectivity")?;
    let grid = reflectivity.meta.grid;
    for product in &mut products[1..] {
        if product.is_some_and(|input| input.meta.grid != grid) {
            *product = None;
        }
    }
    let [_, top, kind] = products.map(|item| item.map(|input| input.pixels()));
    let mut present = 0;
    let mut records = Vec::new();
    for input in products.into_iter().flatten() {
        present |= 1 << input.meta.product.slot();
        records.extend([input.meta.product as u8, 0, 0, 0]);
        records.extend(input.meta.valid_unix.to_le_bytes());
        records.extend(input.sha256);
    }

    let nx = usize::from(grid.nx);
    let ny = usize::from(grid.ny);
    let bx = nx.div_ceil(BLOCK);
    let by = ny.div_ceil(BLOCK);
    let mx = nx.div_ceil(MOTION);
    let my = ny.div_ceil(MOTION);
    let mut table = Vec::with_capacity(bx * by * 32 + mx * my * 2);
    let mut data = Vec::new();
    let mut encoder = compressor()?;
    let mut max_dbz = 0;
    let mut echo_pixels = 0u32;
    let dbz = reflectivity.pixels();
    for row in 0..by {
        for col in 0..bx {
            let mut block = Block::new(top.is_some(), kind.is_some());
            let y = row * BLOCK;
            let x = col * BLOCK;
            let width = (nx - x).min(BLOCK);
            let height = (ny - y).min(BLOCK);
            for r in 0..height {
                for c in 0..width {
                    let i = (y + r) * nx + x + c;
                    if dbz[i] != 255 {
                        let echo_top = top.map_or(255, |plane| {
                            if !ALLOW_UNKNOWN_ECHO_TOP_ON_COVERED_PIXELS && plane[i] == 255 {
                                0
                            } else {
                                plane[i]
                            }
                        });
                        block.set(
                            r * BLOCK + c,
                            dbz[i],
                            echo_top,
                            kind.map_or(255, |plane| plane[i]),
                        );
                    }
                }
            }
            echo_pixels += u32::from(block.echo);
            max_dbz = max_dbz.max(block.max_dbz);
            table.extend(block.encode(width * height, &mut data, &mut encoder)?);
        }
    }

    let reduced = Reduced::new(grid, dbz, mx, my);
    let prev = previous.filter(|p| {
        p.domain == domain && p.grid == grid && Some(p.bucket) == bucket.checked_sub(1)
    });
    for row in 0..my {
        for col in 0..mx {
            let in_grid = (nx - col * MOTION).min(MOTION) * (ny - row * MOTION).min(MOTION);
            let vector = match prev {
                Some(p)
                    if usize::from(reduced.echo[row * mx + col]) >= (in_grid * 2).div_ceil(100) =>
                {
                    reduced.vector(&p.reduced, row, col)
                }
                _ => NO_VECTOR,
            };
            table.extend(vector);
        }
    }

    let stored_table = encoder.compress(&table)?;
    if stored_table.len() > table.len() + (table.len() >> 8) + 64 {
        return Err("compressed block table exceeds the r1 size limit".into());
    }
    let head_len = 128 + records.len() + stored_table.len();
    let len = head_len + data.len();
    if len > MAX_FILE {
        return Err("radar frame exceeds 32 MiB".into());
    }
    let mut header = [0u8; 128];
    header[..4].copy_from_slice(b"BNRF");
    header[4..14].copy_from_slice(&[
        1,
        1,
        128,
        0,
        domain.num(),
        5,
        present,
        64,
        128,
        ZLEVEL as u8,
    ]);
    header[14..16].copy_from_slice(&BUCKET_S.to_le_bytes());
    header[16..20].copy_from_slice(&bucket.to_le_bytes());
    header[20..24].copy_from_slice(&grid.lat0.to_le_bytes());
    header[24..28].copy_from_slice(&grid.lon0.to_le_bytes());
    header[28..32].copy_from_slice(&grid.dlat.to_le_bytes());
    header[32..36].copy_from_slice(&grid.dlon.to_le_bytes());
    for (field, value) in header[36..48]
        .chunks_exact_mut(2)
        .zip([nx, ny, bx, by, mx, my])
    {
        field.copy_from_slice(&(value as u16).to_le_bytes());
    }
    header[48] = (records.len() / 40) as u8;
    for (field, value) in header[52..68].chunks_exact_mut(4).zip([
        table.len() as u32,
        stored_table.len() as u32,
        data.len() as u32,
        echo_pixels,
    ]) {
        field.copy_from_slice(&value.to_le_bytes());
    }
    header[68] = max_dbz;

    let mut bytes = Vec::with_capacity(len);
    bytes.extend(header);
    bytes.extend(records);
    bytes.extend(stored_table);
    let head_sha256 = Sha256::digest(&bytes).into();
    bytes.extend(data);
    Ok(EncodedFrame {
        bytes,
        head_len,
        head_sha256,
        echo_pixels,
        history: MotionHistory {
            domain,
            grid,
            bucket,
            reduced,
        },
    })
}

struct Block {
    pixels: [u8; BLOCK_RAW],
    dry_top: u8,
    dry_kind: u8,
    dry: bool,
    covered: usize,
    echo: u16,
    max_dbz: u8,
}

impl Block {
    fn new(top: bool, kind: bool) -> Self {
        let mut pixels = [255; BLOCK_RAW];
        pixels[3 * BLOCK_PIXELS..].fill(0);
        Self {
            pixels,
            dry_top: if top { 0 } else { 255 },
            dry_kind: if kind { 0 } else { 255 },
            dry: true,
            covered: 0,
            echo: 0,
            max_dbz: 0,
        }
    }

    fn set(&mut self, index: usize, dbz: u8, top: u8, kind: u8) {
        for (plane, value) in [dbz, top, kind, SOURCE, 255].into_iter().enumerate() {
            self.pixels[plane * BLOCK_PIXELS + index] = value;
        }
        self.covered += 1;
        self.echo += u16::from(dbz != 0);
        self.max_dbz = self.max_dbz.max(dbz);
        self.dry &= dbz == 0 && top == self.dry_top && kind == self.dry_kind;
    }

    fn encode(
        &self,
        in_grid: usize,
        data: &mut Vec<u8>,
        encoder: &mut Compressor<'_>,
    ) -> Result<[u8; 32]> {
        let mut entry = [0; 32];
        if self.covered == 0 {
            entry[9] = 1;
        } else if self.dry && self.covered == in_grid {
            entry[9..12].copy_from_slice(&[2, SOURCE, 255]);
        } else {
            let stored = encoder.compress(&self.pixels)?;
            if stored.len() > 21_504 || data.len() + stored.len() > MAX_FILE {
                return Err("radar block exceeds the r1 block or frame size limit".into());
            }
            entry[..4].copy_from_slice(&(data.len() as u32).to_le_bytes());
            entry[4..8].copy_from_slice(&(stored.len() as u32).to_le_bytes());
            entry[8] = self.max_dbz;
            entry[12..14].copy_from_slice(&self.echo.to_le_bytes());
            entry[16..].copy_from_slice(&Sha256::digest(&stored)[..16]);
            data.extend(stored);
        }
        Ok(entry)
    }
}

/// Zero padding makes the same SAD loop apply at the grid's edges.
struct Reduced {
    width: usize,
    height: usize,
    stride: usize,
    pixels: Vec<u8>,
    echo: Vec<u16>,
}

impl Reduced {
    fn new(grid: Grid, dbz: &[u8], mx: usize, my: usize) -> Self {
        let nx = usize::from(grid.nx);
        let width = nx.div_ceil(4);
        let height = usize::from(grid.ny).div_ceil(4);
        let stride = width + 2 * SEARCH;
        let mut pixels = vec![0; stride * (height + 2 * SEARCH)];
        let mut echo = vec![0; mx * my];
        for (row, line) in dbz.chunks_exact(nx).enumerate() {
            for (col, &value) in line.iter().enumerate() {
                if (74..=254).contains(&value) {
                    let i = (row / 4 + SEARCH) * stride + col / 4 + SEARCH;
                    pixels[i] = pixels[i].max(value);
                    echo[row / MOTION * mx + col / MOTION] += 1;
                }
            }
        }
        Self {
            width,
            height,
            stride,
            pixels,
            echo,
        }
    }

    fn vector(&self, previous: &Self, row: usize, col: usize) -> [u8; 2] {
        let x = col * (MOTION / 4);
        let y = row * (MOTION / 4);
        let width = (self.width - x).min(MOTION / 4);
        let height = (self.height - y).min(MOTION / 4);
        let base = (y + SEARCH) * self.stride + x + SEARCH;
        let mut best = (u32::MAX, i32::MAX, 0, 0);
        for dy in -(SEARCH as i32)..=SEARCH as i32 {
            for dx in -(SEARCH as i32)..=SEARCH as i32 {
                let mut sad = 0;
                let prev_y = (y as i32 + SEARCH as i32 - dy) as usize;
                let prev_x = (x as i32 + SEARCH as i32 - dx) as usize;
                let prev_base = prev_y * self.stride + prev_x;
                for row in 0..height {
                    let cur_start = base + row * self.stride;
                    let prev_start = prev_base + row * self.stride;
                    let cur = &self.pixels[cur_start..cur_start + width];
                    let prev = &previous.pixels[prev_start..prev_start + width];
                    sad += cur
                        .iter()
                        .zip(prev)
                        .map(|(&a, &b)| u32::from(a.abs_diff(b)))
                        .sum::<u32>();
                    if sad > best.0 {
                        break;
                    }
                }
                best = best.min((sad, dx * dx + dy * dy, dy, dx));
            }
        }
        [(best.3 * 4) as i8 as u8, (best.2 * 4) as i8 as u8]
    }
}
