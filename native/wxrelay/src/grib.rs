use std::io::Read;

use flate2::{bufread::GzDecoder, Decompress, FlushDecompress, Status};
use png::{BitDepth, ColorType};
use sha2::{Digest, Sha256};

use crate::Result;

const MAX_MESSAGE: usize = 64 << 20;
pub(crate) const MAX_DOWNLOAD: usize = 65 << 20;
const MAX_DIM: u16 = 8192;
const PNG_MAGIC: &[u8] = b"\x89PNG\r\n\x1a\n";

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Grid {
    pub lat0: i32,
    pub lon0: i32,
    pub dlat: u32,
    pub dlon: u32,
    pub nx: u16,
    pub ny: u16,
}

impl Grid {
    pub(crate) fn pixels(self) -> usize {
        usize::from(self.nx) * usize::from(self.ny)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u8)]
pub enum Product {
    Reflectivity = 1,
    EchoTop18 = 2,
    PrecipFlag = 3,
}

impl Product {
    pub(crate) fn slot(self) -> usize {
        self as usize - 1
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) struct Packing {
    pub reference: u32,
    pub binary: i32,
    pub decimal: i32,
    pub depth: u8,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) struct Metadata {
    pub grid: Grid,
    pub product: Product,
    pub valid_unix: u32,
    pub packing: Packing,
}

#[derive(Debug)]
pub struct Grib2 {
    pub(crate) meta: Metadata,
    pub(crate) packed: Vec<u8>,
    pub(crate) sha256: [u8; 32],
}

impl Grib2 {
    pub fn grid(&self) -> Grid {
        self.meta.grid
    }

    pub fn product(&self) -> Product {
        self.meta.product
    }

    pub fn valid_unix(&self) -> u32 {
        self.meta.valid_unix
    }

    /// Samples in scan order, one or two bytes each. Two-byte samples are big-endian.
    pub fn packed_samples(&self) -> &[u8] {
        &self.packed
    }

    pub fn download_sha256(&self) -> [u8; 32] {
        self.sha256
    }
}

pub fn decode_gzip(download: &[u8]) -> Result<Grib2> {
    let raw = gunzip(download)?;
    let (meta, png) = sections(&raw)?;
    let packed = decode_png(png, meta.grid, meta.packing.depth)?;
    Ok(Grib2 {
        meta,
        packed,
        sha256: Sha256::digest(download).into(),
    })
}

pub(crate) fn inspect_gzip(download: &[u8]) -> Result<(Metadata, [u8; 32])> {
    let raw = gunzip(download)?;
    let (meta, _) = sections(&raw)?;
    Ok((meta, Sha256::digest(download).into()))
}

fn gunzip(download: &[u8]) -> Result<Vec<u8>> {
    if download.len() > MAX_DOWNLOAD {
        return Err("gzip object exceeds 65 MiB".into());
    }
    let mut gz = GzDecoder::new(download);
    let raw = read_capped(&mut gz, MAX_MESSAGE, "gzip output exceeds 64 MiB")?;
    if !gz.into_inner().is_empty() {
        return Err("expected one gzip member with no trailing bytes".into());
    }
    Ok(raw)
}

pub(crate) fn read_capped(mut reader: impl Read, limit: usize, error: &str) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    let mut buffer = [0; 16 << 10];
    loop {
        let room = (limit - bytes.len() + 1).min(buffer.len());
        let n = match reader.read(&mut buffer[..room]) {
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            result => result?,
        };
        if n == 0 {
            return Ok(bytes);
        }
        let len = bytes.len() + n;
        if len > limit {
            return Err(error.to_owned().into());
        }
        if len > bytes.capacity() {
            let capacity = (bytes.capacity() * 2).max(len).min(limit);
            bytes.try_reserve_exact(capacity - bytes.len())?;
        }
        bytes.extend_from_slice(&buffer[..n]);
    }
}

fn be16(bytes: &[u8]) -> u16 {
    u16::from_be_bytes([bytes[0], bytes[1]])
}

fn be32(bytes: &[u8]) -> u32 {
    u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]])
}

fn signed(value: u32, sign: u32) -> i32 {
    let magnitude = (value & (sign - 1)) as i32;
    if value & sign == 0 {
        magnitude
    } else {
        -magnitude
    }
}

fn section<'a>(tail: &mut &'a [u8], number: u8, min_size: usize) -> Result<&'a [u8]> {
    if tail.len() < 5 || tail[4] != number {
        return Err(format!("expected GRIB2 section {number}").into());
    }
    let len = be32(tail) as usize;
    if len < min_size || len > tail.len() {
        return Err(format!("invalid GRIB2 section {number} length {len}").into());
    }
    let (section, remaining) = tail.split_at(len);
    *tail = remaining;
    Ok(section)
}

fn sections(raw: &[u8]) -> Result<(Metadata, &[u8])> {
    if raw.len() < 20 || &raw[..4] != b"GRIB" || raw[7] != 2 {
        return Err("expected a GRIB edition 2 message".into());
    }
    let message_len = u64::from_be_bytes(raw[8..16].try_into()?);
    if message_len != raw.len() as u64 || !raw.ends_with(b"7777") {
        return Err("GRIB2 length or end marker does not describe exactly one message".into());
    }
    let mut tail = &raw[16..raw.len() - 4];
    let identification = section(&mut tail, 1, 21)?;
    if identification.len() != 21 {
        return Err("invalid GRIB2 section 1 length".into());
    }
    if tail.get(4) == Some(&2) {
        section(&mut tail, 2, 5)?;
    }
    let grid = section(&mut tail, 3, 14)?;
    if be16(&grid[12..]) != 0 {
        return Err("unsupported GRIB2 grid template (expected 3.0)".into());
    }
    let grid = parse_grid(grid)?;

    let product = section(&mut tail, 4, 9)?;
    if be16(&product[7..]) != 0 {
        return Err("unsupported GRIB2 product template (expected 4.0)".into());
    }
    if product.len() != 34 || be16(&product[5..]) != 0 {
        return Err("GRIB2 template 4.0 requires 34 bytes and no vertical coordinates".into());
    }
    let valid_unix = valid_time(identification, product)?;
    let product = match (raw[6], product[9], product[10]) {
        (209, 10, 0) => Product::Reflectivity,
        (209, 3, 44) => Product::EchoTop18,
        (209, 6, 0) => Product::PrecipFlag,
        (d, c, p) => {
            return Err(
                format!("unsupported MRMS discipline/category/parameter {d}/{c}/{p}").into(),
            )
        }
    };

    let packing = section(&mut tail, 5, 11)?;
    if be16(&packing[9..]) != 41 {
        return Err("unsupported GRIB2 packing template (expected 5.41 PNG)".into());
    }
    if packing.len() != 21 || be32(&packing[5..]) as usize != grid.pixels() {
        return Err("invalid GRIB2 template 5.41 length or sample count".into());
    }
    let packing = Packing {
        reference: be32(&packing[11..]),
        binary: signed(u32::from(be16(&packing[15..])), 0x8000),
        decimal: signed(u32::from(be16(&packing[17..])), 0x8000),
        depth: packing[19],
    };
    if !matches!(packing.depth, 8 | 16) {
        return Err("GRIB2 PNG packing requires 8 or 16 bits per sample".into());
    }

    if section(&mut tail, 6, 6)? != [0, 0, 0, 6, 6, 255] {
        return Err("GRIB2 bitmap must be absent (indicator 255)".into());
    }
    let png = &section(&mut tail, 7, 5)?[5..];
    if !tail.is_empty() {
        return Err("GRIB2 contains extra sections after section 7".into());
    }
    Ok((
        Metadata {
            grid,
            product,
            valid_unix,
            packing,
        },
        png,
    ))
}

fn parse_grid(bytes: &[u8]) -> Result<Grid> {
    if bytes.len() != 72 || bytes[5] != 0 || bytes[10..12] != [0, 0] || bytes[71] != 0 {
        return Err("GRIB2 template 3.0 requires a regular grid with scan mode 0x00".into());
    }
    match (be32(&bytes[38..]), be32(&bytes[42..])) {
        (0, 0 | u32::MAX) | (1, 1_000_000) => {}
        _ => return Err("GRIB2 grid angles must be in microdegrees".into()),
    }
    let nx = be32(&bytes[30..]);
    let ny = be32(&bytes[34..]);
    if !(1..=u32::from(MAX_DIM)).contains(&nx) || !(1..=u32::from(MAX_DIM)).contains(&ny) {
        return Err("GRIB2 grid dimensions must be in 1..8192".into());
    }
    if nx * ny != be32(&bytes[6..]) {
        return Err("GRIB2 grid point count does not match its dimensions".into());
    }
    let lon0 = signed(be32(&bytes[50..]), 0x8000_0000);
    let grid = Grid {
        lat0: signed(be32(&bytes[46..]), 0x8000_0000),
        lon0: wrap_lon(i64::from(lon0)),
        dlat: be32(&bytes[67..]),
        dlon: be32(&bytes[63..]),
        nx: nx as u16,
        ny: ny as u16,
    };
    if !(-90_000_000..=90_000_000).contains(&grid.lat0)
        || [grid.dlat, grid.dlon]
            .into_iter()
            .any(|d| !(1000..=1_000_000).contains(&d) || d % 2 != 0)
        || i64::from(grid.lat0) - i64::from(ny - 1) * i64::from(grid.dlat) < -90_000_000
        || u64::from(nx) * u64::from(grid.dlon) > 360_000_000
        || !(-360_000_000..360_000_000).contains(&lon0)
    {
        return Err("GRIB2 grid is outside the r1 coordinate or spacing limits".into());
    }
    Ok(grid)
}

pub(crate) fn wrap_lon(lon: i64) -> i32 {
    ((lon + 180_000_000).rem_euclid(360_000_000) - 180_000_000) as i32
}

fn valid_time(reference: &[u8], product: &[u8]) -> Result<u32> {
    let year = i64::from(be16(&reference[12..]));
    let month = usize::from(reference[14]);
    let day = i64::from(reference[15]);
    let hour = i64::from(reference[16]);
    let minute = i64::from(reference[17]);
    let second = i64::from(reference[18]);
    let leap = |y: i64| y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    let days = [
        31,
        28 + i64::from(leap(year)),
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    if year == 0
        || !(1..=12).contains(&month)
        || !(1..=days[month - 1]).contains(&day)
        || hour >= 24
        || minute >= 60
        || second >= 60
    {
        return Err("invalid GRIB2 reference date/time".into());
    }
    let years_to_days = |y: i64| 365 * y + (y - 1) / 4 - (y - 1) / 100 + (y - 1) / 400;
    let days_since_epoch =
        years_to_days(year) - years_to_days(1970) + days[..month - 1].iter().sum::<i64>() + day - 1;
    let step = signed(be32(&product[18..]), 0x8000_0000);
    let unit_s = match product[17] {
        0 => 60,
        1 => 3600,
        2 => 86_400,
        10 => 10_800,
        11 => 21_600,
        12 => 43_200,
        13 => 1,
        _ if step == 0 => 0,
        _ => return Err("unsupported GRIB2 forecast time unit".into()),
    };
    let unix =
        days_since_epoch * 86_400 + hour * 3600 + minute * 60 + second + i64::from(step) * unit_s;
    u32::try_from(unix).map_err(|_| "GRIB2 valid time is outside the r1 Unix time range".into())
}

fn decode_png(bytes: &[u8], grid: Grid, depth: u8) -> Result<Vec<u8>> {
    let width = usize::from(grid.nx);
    let height = usize::from(grid.ny);
    if bytes.len() < 33
        || !bytes.starts_with(PNG_MAGIC)
        || &bytes[8..16] != b"\0\0\0\rIHDR"
        || be32(&bytes[16..]) as usize != width
        || be32(&bytes[20..]) as usize != height
        || bytes[24..28] != [depth, 0, 0, 0]
        || bytes[28] > 1
    {
        return Err(
            "GRIB2 PNG must be grayscale at the section 3 dimensions and section 5 depth".into(),
        );
    }
    let sample_bytes = usize::from(depth / 8);
    let raw_len = grid.pixels() * sample_bytes;
    let filtered_len = if bytes[28] == 0 {
        raw_len + height
    } else {
        // Adam7 adds one filter byte per nonempty pass row.
        const PASSES: [(usize, usize, usize, usize); 7] = [
            (0, 0, 8, 8),
            (4, 0, 8, 8),
            (0, 4, 4, 8),
            (2, 0, 4, 4),
            (0, 2, 2, 4),
            (1, 0, 2, 2),
            (0, 1, 1, 2),
        ];
        PASSES
            .into_iter()
            .filter(|&(x, _, _, _)| width > x)
            .map(|(x, y, dx, dy)| {
                let pass_width = (width - x).div_ceil(dx);
                let pass_height = height.saturating_sub(y).div_ceil(dy);
                (pass_width * sample_bytes + 1) * pass_height
            })
            .sum()
    };
    check_png_stream(&bytes[33..], filtered_len)?;

    let mut decoder = png::Decoder::new(bytes);
    decoder.set_ignore_text_chunk(true);
    decoder.set_ignore_iccp_chunk(true);
    decoder.ignore_checksums(false);
    decoder.set_limits(png::Limits { bytes: 1 << 20 });
    let mut reader = decoder.read_info()?;
    let mut packed = vec![0; raw_len];
    let output = reader.next_frame(&mut packed)?;
    reader.finish()?;
    if output.buffer_size() != raw_len
        || output.color_type != ColorType::Grayscale
        || !matches!(output.bit_depth, BitDepth::Eight | BitDepth::Sixteen)
    {
        return Err("unexpected GRIB2 PNG output layout".into());
    }
    Ok(packed)
}

/// Bound the IDAT stream before calling png. Its decoder can discard excess scanline
/// data, so a dimension check alone does not enforce the inflate limit.
fn check_png_stream(mut chunks: &[u8], limit: usize) -> Result<()> {
    let mut inflater = Decompress::new(true);
    let mut scratch = [0; 8192];
    let mut finished = false;
    let mut seen_idat = false;
    let mut ended_idat = false;
    while chunks.len() >= 12 {
        let len = be32(chunks) as usize;
        if len > chunks.len() - 12 {
            return Err("invalid GRIB2 PNG chunk length".into());
        }
        let (chunk, rest) = chunks.split_at(12 + len);
        chunks = rest;
        match &chunk[4..8] {
            b"IEND"
                if len == 0
                    && rest.is_empty()
                    && finished
                    && inflater.total_out() == limit as u64 =>
            {
                return Ok(())
            }
            b"IEND" => return Err("invalid PNG end or inflated scanline length".into()),
            b"IHDR" | b"acTL" | b"fcTL" | b"fdAT" => {
                return Err("GRIB2 requires a single PNG image".into())
            }
            b"IDAT" if !ended_idat => {
                seen_idat = true;
                let mut data = &chunk[8..8 + len];
                // The inflater can consume a whole IDAT while it still has output buffered.
                loop {
                    if finished {
                        if !data.is_empty() {
                            return Err("trailing bytes in GRIB2 PNG zlib stream".into());
                        }
                        break;
                    }
                    let before_in = inflater.total_in();
                    let before_out = inflater.total_out();
                    let room = (limit as u64 - before_out + 1).min(scratch.len() as u64) as usize;
                    let status =
                        inflater.decompress(data, &mut scratch[..room], FlushDecompress::None)?;
                    let consumed = (inflater.total_in() - before_in) as usize;
                    if inflater.total_out() > limit as u64 {
                        return Err("GRIB2 PNG exceeds its scanline inflate limit".into());
                    }
                    finished = status == Status::StreamEnd;
                    if consumed == 0 && inflater.total_out() == before_out && !finished {
                        if data.is_empty() {
                            break;
                        }
                        return Err("GRIB2 PNG zlib decoder made no progress".into());
                    }
                    data = &data[consumed..];
                }
            }
            b"IDAT" => return Err("nonconsecutive GRIB2 PNG IDAT chunks".into()),
            _ => ended_idat |= seen_idat,
        }
    }
    Err("missing GRIB2 PNG end chunk".into())
}
