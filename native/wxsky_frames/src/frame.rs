use core::ops::Range;

use sha2::{Digest, Sha256};
use zstd::bulk::Decompressor;

use crate::{
    compression,
    pixel::{ModPixel, Pixel},
    Error, Result,
};

pub const BLOCK_PX: usize = 64;
pub const TILE_PIXELS: usize = BLOCK_PX * BLOCK_PX;
pub const MAX_FILE_BYTES: usize = 32 << 20;
const HEADER_BYTES: usize = 128;
const INPUT_BYTES: usize = 40;
const ENTRY_BYTES: usize = 32;
const MAX_HEAD_BYTES: usize = 1 << 20;
const MAX_INPUTS: usize = 32;
const MAX_TILES: usize = 1024;
const VERSION: u8 = 1;
const ALGORITHM: u8 = 1;
const DEG: i64 = 1_000_000;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Grid {
    pub lat0: i32,
    pub lon0: i32,
    pub dlat: u32,
    pub dlon: u32,
    pub nx: u16,
    pub ny: u16,
}

/// One valid-hour MOD1 object or one 15-minute CLD1 super-tile object.
/// Header offsets (LE): 0 magic, 4 format, 5 algorithm, 6 length (u16),
/// 8 domain, 9 planes, 10 zero, 11 tile width, 12 aux width, 13 zstd level,
/// 14 bucket seconds (u16), 16 bucket (u32), 20/24 origin (i32),
/// 28/32 spacing (u32), 36/38 grid, 40/42 tiles, 44/46 aux (u16 pairs),
/// 48 input count, 49..52 zero, 52/56 table raw/stored and 60 data (u32),
/// 64 run initialization Unix seconds (u32) for MOD1 or zero for CLD1,
/// then 68..128 zero. Aux width is 64 for CLD1 and 0 for degree-based MOD1.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Header {
    pub domain: u8,
    pub bucket: u32,
    /// Nonzero and at or before the MOD1 valid hour. Zero for CLD1.
    /// The consumer's index policy governs run freshness and forecast lead-time limits.
    pub run_init_unix: u32,
    pub grid: Grid,
}

impl Header {
    /// (Columns, rows) of the auxiliary table.
    pub fn auxiliary_dimensions<P: Pixel>(&self) -> Result<(usize, usize)> {
        Ok(Geometry::of::<P>(self)?.aux)
    }
}

/// 40 bytes: source ID at 0, reserved zero at 1..4, valid Unix seconds
/// at 4 (u32 LE), input SHA-256 at 8. Ordered by (ID, valid Unix seconds).
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct SourceInput {
    pub source_id: u8,
    pub valid_unix: u32,
    pub sha256: [u8; 32],
}

/// A row-major 64 x 64 tile including edge padding. On wire, each field
/// is a separate 4096-byte row-major plane.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Tile<P> {
    pub pixels: Vec<P>,
}

impl<P: Pixel> Tile<P> {
    pub fn from_fn(mut pixel: impl FnMut(usize, usize) -> P) -> Self {
        let pixels = (0..TILE_PIXELS)
            .map(|i| pixel(i / BLOCK_PX, i % BLOCK_PX))
            .collect();
        Self { pixels }
    }
}

/// Wire entry: LE offset (0), LE stored length (4), zero (8), NOCOV=1
/// for an omitted tile or 0 (9), zero (10..16), SHA-256 prefix (16..32).
/// Omitted tiles have zero offset, length and hash.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct TileEntry {
    pub offset: u32,
    pub stored_len: u32,
    pub sha256_prefix: [u8; 16],
}

/// Two consecutive signed bytes. MOD1 (east,north) in m/s on the 1° grid.
/// CLD1 (east,south) in pixels per bucket on the 64-pixel grid.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Vector {
    pub x: i8,
    pub y: i8,
}

impl Vector {
    pub const MISSING: Self = Self { x: -128, y: -128 };

    fn validate<P: Pixel>(self) -> Result<()> {
        if self == Self::MISSING {
            return Ok(());
        }
        for v in [self.x, self.y] {
            if v == -128 || (is_satellite::<P>() && (!(-48..=48).contains(&v) || v % 4 != 0)) {
                return Err(Error::Vector);
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Frame<P> {
    pub header: Header,
    pub inputs: Vec<SourceInput>,
    pub tiles: Vec<Tile<P>>,
    pub vectors: Vec<Vector>,
}

#[derive(Debug)]
pub struct EncodedFrame {
    pub bytes: Vec<u8>,
    pub head_len: usize,
    pub head_sha256: [u8; 32],
}

#[derive(Debug)]
pub struct Head<P> {
    header: Header,
    inputs: Vec<SourceInput>,
    entries: Vec<TileEntry>,
    vectors: Vec<Vector>,
    geometry: Geometry,
    head_len: usize,
    file_len: usize,
    pixel: core::marker::PhantomData<P>,
}

#[derive(Debug)]
struct Geometry {
    tiles: (usize, usize),
    aux: (usize, usize),
}

fn is_satellite<P: Pixel>() -> bool {
    P::MAGIC == *b"CLD1"
}

impl Geometry {
    fn of<P: Pixel>(header: &Header) -> Result<Self> {
        let valid_unix = header
            .bucket
            .checked_mul(u32::from(P::BUCKET_SECONDS))
            .ok_or(Error::Header)?;
        let run_init = header.run_init_unix;
        let valid_run = if is_satellite::<P>() {
            run_init == 0
        } else {
            (1..=valid_unix).contains(&run_init)
        };
        if !(1..=254).contains(&header.domain) || !valid_run {
            return Err(Error::Header);
        }
        let Grid {
            lat0,
            lon0,
            dlat,
            dlon,
            nx,
            ny,
        } = header.grid;
        let (lat0, lon0, dlat, dlon) = (
            i64::from(lat0),
            i64::from(lon0),
            i64::from(dlat),
            i64::from(dlon),
        );
        let lat_end = lat0 - (i64::from(ny) - 1) * dlat;
        let lon_end = lon0 + (i64::from(nx) - 1) * dlon;
        if !(-90 * DEG..=90 * DEG).contains(&lat0)
            || !(-180 * DEG..180 * DEG).contains(&lon0)
            || !(1..=8192).contains(&nx)
            || !(1..=8192).contains(&ny)
            || ![dlat, dlon]
                .into_iter()
                .all(|step| (1000..=DEG).contains(&step) && step % 2 == 0)
            || lat_end < -90 * DEG
            || i64::from(nx) * dlon > 360 * DEG
        {
            return Err(Error::Grid);
        }
        let tiles = (
            usize::from(nx).div_ceil(BLOCK_PX),
            usize::from(ny).div_ceil(BLOCK_PX),
        );
        if tiles.0 * tiles.1 > MAX_TILES {
            return Err(Error::Size);
        }
        let aux = if is_satellite::<P>() {
            const STEP: i64 = 50_000;
            const BAND: i64 = 30 * DEG;
            if dlat != STEP
                || dlon != STEP
                || lat0.rem_euclid(STEP) != STEP / 2
                || lon0.rem_euclid(STEP) != STEP / 2
                || lat0 > 72 * DEG
                || lat_end < -72 * DEG
                || (lat0 + 90 * DEG) / BAND != (lat_end + 90 * DEG) / BAND
                || (lon0 + 180 * DEG) / BAND != (lon_end + 180 * DEG) / BAND
            {
                return Err(Error::Grid);
            }
            tiles
        } else {
            let west_band = (lon0 + 180 * DEG) / DEG;
            let east_band = (lon_end + 180 * DEG) / DEG;
            let north_band = ((90 * DEG - lat0) / DEG).min(179);
            let south_band = ((90 * DEG - lat_end) / DEG).min(179);
            (
                ((east_band - west_band + 1).min(360)) as usize,
                (south_band - north_band + 1) as usize,
            )
        };
        Ok(Self { tiles, aux })
    }

    fn tile_count(&self) -> usize {
        self.tiles.0 * self.tiles.1
    }

    fn vector_count(&self) -> usize {
        self.aux.0 * self.aux.1
    }

    fn raw_table_len(&self) -> usize {
        self.tile_count() * ENTRY_BYTES + self.vector_count() * 2
    }

    fn in_grid(&self, grid: Grid, tile: usize, pixel: usize) -> bool {
        let row = (tile / self.tiles.0) * BLOCK_PX + pixel / BLOCK_PX;
        let col = (tile % self.tiles.0) * BLOCK_PX + pixel % BLOCK_PX;
        row < usize::from(grid.ny) && col < usize::from(grid.nx)
    }
}

fn read_u16(bytes: &[u8], offset: usize) -> u16 {
    u16::from_le_bytes(bytes[offset..offset + 2].try_into().unwrap())
}

fn read_u32(bytes: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap())
}

fn write_u16(bytes: &mut [u8], offset: usize, value: u16) {
    bytes[offset..offset + 2].copy_from_slice(&value.to_le_bytes());
}

fn write_u32(bytes: &mut [u8], offset: usize, value: u32) {
    bytes[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
}

fn aux_width<P: Pixel>() -> u8 {
    if is_satellite::<P>() {
        BLOCK_PX as u8
    } else {
        0
    }
}

fn validate_inputs(inputs: &[SourceInput]) -> Result<()> {
    if !(1..=MAX_INPUTS).contains(&inputs.len()) {
        return Err(Error::Inputs);
    }
    let mut previous = (0, 0);
    for input in inputs {
        let key = (input.source_id, input.valid_unix);
        if !(1..=254).contains(&input.source_id) || key <= previous {
            return Err(Error::Inputs);
        }
        previous = key;
    }
    Ok(())
}

fn write_header<P: Pixel>(
    header: Header,
    geometry: &Geometry,
    n_inputs: usize,
    table_stored: usize,
    data_len: usize,
) -> [u8; HEADER_BYTES] {
    let mut bytes = [0; HEADER_BYTES];
    bytes[..4].copy_from_slice(&P::MAGIC);
    bytes[4] = VERSION;
    bytes[5] = ALGORITHM;
    write_u16(&mut bytes, 6, HEADER_BYTES as u16);
    bytes[8] = header.domain;
    bytes[9] = P::PLANES as u8;
    bytes[11] = BLOCK_PX as u8;
    bytes[12] = aux_width::<P>();
    bytes[13] = compression::LEVEL;
    write_u16(&mut bytes, 14, P::BUCKET_SECONDS);
    write_u32(&mut bytes, 16, header.bucket);
    write_u32(&mut bytes, 20, header.grid.lat0 as u32);
    write_u32(&mut bytes, 24, header.grid.lon0 as u32);
    write_u32(&mut bytes, 28, header.grid.dlat);
    write_u32(&mut bytes, 32, header.grid.dlon);
    for (offset, value) in [
        (36, header.grid.nx),
        (38, header.grid.ny),
        (40, geometry.tiles.0 as u16),
        (42, geometry.tiles.1 as u16),
        (44, geometry.aux.0 as u16),
        (46, geometry.aux.1 as u16),
    ] {
        write_u16(&mut bytes, offset, value);
    }
    bytes[48] = n_inputs as u8;
    write_u32(&mut bytes, 52, geometry.raw_table_len() as u32);
    write_u32(&mut bytes, 56, table_stored as u32);
    write_u32(&mut bytes, 60, data_len as u32);
    write_u32(&mut bytes, 64, header.run_init_unix);
    bytes
}

fn read_header<P: Pixel>(bytes: &[u8]) -> Result<(Header, Geometry)> {
    let bytes = bytes.get(..HEADER_BYTES).ok_or(Error::Length)?;
    if bytes[..4] != P::MAGIC {
        return Err(Error::Magic);
    }
    if bytes[4] != VERSION || bytes[5] != ALGORITHM {
        return Err(Error::Version);
    }
    let header = Header {
        domain: bytes[8],
        bucket: read_u32(bytes, 16),
        run_init_unix: read_u32(bytes, 64),
        grid: Grid {
            lat0: read_u32(bytes, 20) as i32,
            lon0: read_u32(bytes, 24) as i32,
            dlat: read_u32(bytes, 28),
            dlon: read_u32(bytes, 32),
            nx: read_u16(bytes, 36),
            ny: read_u16(bytes, 38),
        },
    };
    let geometry = Geometry::of::<P>(&header)?;
    if bytes
        != write_header::<P>(
            header,
            &geometry,
            usize::from(bytes[48]),
            read_u32(bytes, 56) as usize,
            read_u32(bytes, 60) as usize,
        )
    {
        return Err(Error::Header);
    }
    Ok((header, geometry))
}

fn head_size(bytes: &[u8]) -> Result<usize> {
    let prefix = bytes.get(..HEADER_BYTES).ok_or(Error::Length)?;
    let inputs = usize::from(prefix[48]);
    if !(1..=MAX_INPUTS).contains(&inputs) {
        return Err(Error::Inputs);
    }
    let table_stored = read_u32(prefix, 56) as usize;
    if !(1..=MAX_HEAD_BYTES - HEADER_BYTES - inputs * INPUT_BYTES).contains(&table_stored) {
        return Err(Error::Size);
    }
    Ok(HEADER_BYTES + inputs * INPUT_BYTES + table_stored)
}

fn exact_length(actual: usize, expected: usize) -> Result<()> {
    use core::cmp::Ordering;
    match actual.cmp(&expected) {
        Ordering::Less => Err(Error::Length),
        Ordering::Equal => Ok(()),
        Ordering::Greater => Err(Error::TrailingBytes),
    }
}

fn block_digest(bytes: &[u8]) -> [u8; 16] {
    Sha256::digest(bytes)[..16].try_into().unwrap()
}

impl<P: Pixel> Frame<P> {
    pub fn encode(&self) -> Result<EncodedFrame> {
        let geometry = Geometry::of::<P>(&self.header)?;
        validate_inputs(&self.inputs)?;
        if self.tiles.len() != geometry.tile_count()
            || self.vectors.len() != geometry.vector_count()
        {
            return Err(Error::Length);
        }
        let mut encoder = compression::compressor()?;
        let mut data = Vec::new();
        let mut table = vec![0; geometry.raw_table_len()];
        let mut raw = vec![0; P::PLANES * TILE_PIXELS];
        for (index, tile) in self.tiles.iter().enumerate() {
            if tile.pixels.len() != TILE_PIXELS {
                return Err(Error::Length);
            }
            let entry = &mut table[index * ENTRY_BYTES..][..ENTRY_BYTES];
            if tile.pixels.iter().all(|&pixel| pixel == P::NO_COVERAGE) {
                entry[9] = 1;
                continue;
            }
            for (i, &pixel) in tile.pixels.iter().enumerate() {
                let planes = pixel.to_planes();
                P::from_planes(planes)?;
                if pixel != P::NO_COVERAGE && !geometry.in_grid(self.header.grid, index, i) {
                    return Err(Error::Pixel);
                }
                for plane in 0..P::PLANES {
                    raw[plane * TILE_PIXELS + i] = planes[plane];
                }
            }
            let stored = encoder.compress(&raw).map_err(|_| Error::Compression)?;
            if stored.len() > compression::stored_cap(raw.len())
                || data.len() + stored.len() > MAX_FILE_BYTES
            {
                return Err(Error::Size);
            }
            write_u32(entry, 0, data.len() as u32);
            write_u32(entry, 4, stored.len() as u32);
            entry[16..32].copy_from_slice(&block_digest(&stored));
            data.extend_from_slice(&stored);
        }
        let aux = &mut table[geometry.tile_count() * ENTRY_BYTES..];
        for (vector, bytes) in self.vectors.iter().zip(aux.chunks_exact_mut(2)) {
            vector.validate::<P>()?;
            bytes.copy_from_slice(&[vector.x as u8, vector.y as u8]);
        }
        let table_stored = encoder.compress(&table).map_err(|_| Error::Compression)?;
        let head_len = HEADER_BYTES + self.inputs.len() * INPUT_BYTES + table_stored.len();
        let file_len = head_len + data.len();
        if table_stored.len() > compression::stored_cap(table.len())
            || head_len > MAX_HEAD_BYTES
            || file_len > MAX_FILE_BYTES
        {
            return Err(Error::Size);
        }
        let mut bytes = Vec::with_capacity(file_len);
        bytes.extend_from_slice(&write_header::<P>(
            self.header,
            &geometry,
            self.inputs.len(),
            table_stored.len(),
            data.len(),
        ));
        for input in &self.inputs {
            bytes.extend_from_slice(&[input.source_id, 0, 0, 0]);
            bytes.extend_from_slice(&input.valid_unix.to_le_bytes());
            bytes.extend_from_slice(&input.sha256);
        }
        bytes.extend_from_slice(&table_stored);
        let head_sha256 = Sha256::digest(&bytes).into();
        bytes.extend_from_slice(&data);
        Ok(EncodedFrame {
            bytes,
            head_len,
            head_sha256,
        })
    }

    /// Decode a complete object against the head hash from its verified index.
    pub fn decode(bytes: &[u8], expected_head_sha256: &[u8; 32]) -> Result<Self> {
        if bytes.len() > MAX_FILE_BYTES {
            return Err(Error::Size);
        }
        let head_bytes = bytes.get(..head_size(bytes)?).ok_or(Error::Length)?;
        let head = Head::<P>::open(head_bytes, expected_head_sha256)?;
        exact_length(bytes.len(), head.file_len)?;
        let mut decoder = compression::decoder()?;
        let mut tiles = Vec::with_capacity(head.entries.len());
        for index in 0..head.entries.len() {
            let range = head.stored_range(index)?;
            tiles.push(head.decode_tile_with(index, &bytes[range], &mut decoder)?);
        }
        Ok(Self {
            header: head.header,
            inputs: head.inputs,
            tiles,
            vectors: head.vectors,
        })
    }
}

impl<P: Pixel> Head<P> {
    /// Decode exactly the head bytes using the expected SHA-256 from a verified index.
    pub fn open(bytes: &[u8], expected_sha256: &[u8; 32]) -> Result<Self> {
        if bytes.len() > MAX_HEAD_BYTES {
            return Err(Error::Size);
        }
        exact_length(bytes.len(), head_size(bytes)?)?;
        if &<[u8; 32]>::from(Sha256::digest(bytes)) != expected_sha256 {
            return Err(Error::HeadHash);
        }
        let (header, geometry) = read_header::<P>(bytes)?;
        let n_inputs = usize::from(bytes[48]);
        let table_start = HEADER_BYTES + n_inputs * INPUT_BYTES;
        let table_stored = &bytes[table_start..];
        let data_len = read_u32(bytes, 60) as usize;
        if data_len > MAX_FILE_BYTES - bytes.len()
            || table_stored.len() > compression::stored_cap(geometry.raw_table_len())
        {
            return Err(Error::Size);
        }
        let mut inputs = Vec::with_capacity(n_inputs);
        for record in bytes[HEADER_BYTES..table_start].chunks_exact(INPUT_BYTES) {
            if record[1..4] != [0; 3] {
                return Err(Error::Inputs);
            }
            inputs.push(SourceInput {
                source_id: record[0],
                valid_unix: read_u32(record, 4),
                sha256: record[8..40].try_into().unwrap(),
            });
        }
        validate_inputs(&inputs)?;
        let table = compression::inflate(
            &mut compression::decoder()?,
            table_stored,
            geometry.raw_table_len(),
        )?;
        let (descriptors, aux) = table.split_at(geometry.tile_count() * ENTRY_BYTES);
        let mut entries = Vec::with_capacity(geometry.tile_count());
        let mut expected_offset = 0;
        for entry in descriptors.chunks_exact(ENTRY_BYTES) {
            let offset = read_u32(entry, 0);
            let stored_len = read_u32(entry, 4);
            let sha256_prefix = entry[16..32].try_into().unwrap();
            if entry[8] != 0 || entry[10..16] != [0; 6] {
                return Err(Error::Table);
            }
            if stored_len == 0 {
                if offset != 0 || entry[9] != 1 || sha256_prefix != [0; 16] {
                    return Err(Error::Table);
                }
            } else {
                if entry[9] != 0
                    || stored_len as usize > compression::stored_cap(P::PLANES * TILE_PIXELS)
                {
                    return Err(Error::Table);
                }
                if offset as usize != expected_offset {
                    return Err(Error::TileOrder);
                }
                expected_offset += stored_len as usize;
                if expected_offset > data_len {
                    return Err(Error::Length);
                }
            }
            entries.push(TileEntry {
                offset,
                stored_len,
                sha256_prefix,
            });
        }
        exact_length(data_len, expected_offset)?;
        let mut vectors = Vec::with_capacity(geometry.vector_count());
        for pair in aux.chunks_exact(2) {
            let vector = Vector {
                x: pair[0] as i8,
                y: pair[1] as i8,
            };
            vector.validate::<P>()?;
            vectors.push(vector);
        }
        Ok(Self {
            header,
            inputs,
            entries,
            vectors,
            geometry,
            head_len: bytes.len(),
            file_len: bytes.len() + data_len,
            pixel: core::marker::PhantomData,
        })
    }

    pub fn header(&self) -> Header {
        self.header
    }
    pub fn inputs(&self) -> &[SourceInput] {
        &self.inputs
    }
    pub fn entries(&self) -> &[TileEntry] {
        &self.entries
    }
    pub fn vectors(&self) -> &[Vector] {
        &self.vectors
    }
    pub fn file_len(&self) -> usize {
        self.file_len
    }

    /// Absolute object-byte range. An omitted tile has an empty range.
    pub fn stored_range(&self, index: usize) -> Result<Range<usize>> {
        let entry = self.entries.get(index).ok_or(Error::TileIndex)?;
        let start = self.head_len + entry.offset as usize;
        Ok(start..start + entry.stored_len as usize)
    }

    /// Decode just the tile whose bytes were fetched from stored_range.
    pub fn decode_tile(&self, index: usize, stored: &[u8]) -> Result<Tile<P>> {
        self.decode_tile_with(index, stored, &mut compression::decoder()?)
    }

    fn decode_tile_with(
        &self,
        index: usize,
        stored: &[u8],
        decoder: &mut Decompressor<'_>,
    ) -> Result<Tile<P>> {
        let entry = self.entries.get(index).ok_or(Error::TileIndex)?;
        exact_length(stored.len(), entry.stored_len as usize)?;
        if stored.is_empty() {
            return Ok(Tile {
                pixels: vec![P::NO_COVERAGE; TILE_PIXELS],
            });
        }
        if block_digest(stored) != entry.sha256_prefix {
            return Err(Error::TileHash);
        }
        let raw = compression::inflate(decoder, stored, P::PLANES * TILE_PIXELS)?;
        let mut pixels = Vec::with_capacity(TILE_PIXELS);
        let mut covered = false;
        for i in 0..TILE_PIXELS {
            let mut planes = [0; 6];
            for plane in 0..P::PLANES {
                planes[plane] = raw[plane * TILE_PIXELS + i];
            }
            let pixel = P::from_planes(planes)?;
            if pixel != P::NO_COVERAGE {
                if !self.geometry.in_grid(self.header.grid, index, i) {
                    return Err(Error::Pixel);
                }
                covered = true;
            }
            pixels.push(pixel);
        }
        if !covered {
            return Err(Error::Table);
        }
        Ok(Tile { pixels })
    }
}

impl Head<ModPixel> {
    /// Require adjacent valid hours from one run, domain and grid before CF1 interpolation.
    /// `self` is the earlier of the two authenticated heads.
    pub fn require_bracketing_run(&self, later: &Self) -> Result<()> {
        let earlier = self.header;
        let later = later.header;
        if earlier.bucket.checked_add(1) != Some(later.bucket)
            || earlier.run_init_unix != later.run_init_unix
            || earlier.domain != later.domain
            || earlier.grid != later.grid
        {
            return Err(Error::Header);
        }
        Ok(())
    }
}
