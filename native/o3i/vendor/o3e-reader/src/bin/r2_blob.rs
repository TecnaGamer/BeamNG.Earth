#![forbid(unsafe_code)]
use o3e_reader::{
    bytes::Reader,
    digest::sha256,
    error::Result,
    tile::{Facade, Tile},
};
use std::io::{self, BufRead, Read, Write};
fn field<'a>(r: &mut Reader<'a>) -> Result<&'a [u8]> {
    let n = r.u32()?;
    r.take(n as usize)
}
fn run(data: &[u8], raw: bool, groups: Option<u16>) -> Result<[u8; 32]> {
    let mut r = Reader::new(data);
    let level = r.u8()?;
    let limit = r.u32()?;
    let root = r.array()?;
    let (mut tile, _) = Tile::begin_layout(
        field(&mut r)?,
        &root,
        level,
        limit,
        false,
        if groups.is_some() { 2 } else { 0 },
        groups.unwrap_or_default(),
    )?;
    while r.remaining() != 0 {
        if raw {
            let name = field(&mut r)?;
            let p = rows(field(&mut r)?, f32::from_bits)?;
            let n = rows(field(&mut r)?, f32::from_bits)?;
            let uv = rows(field(&mut r)?, f32::from_bits)?;
            let idx = rows(field(&mut r)?, |i| i)?;
            tile.add_raw(o3e_reader::pack::Raw {
                name,
                pos: &p,
                nrm: &n,
                uv: &uv,
                idx: &idx,
            })?;
            continue;
        }
        let mut lo = [0.; 3];
        for x in &mut lo {
            *x = f64::from_bits(r.u64()?)
        }
        tile.add(Facade {
            lo,
            step: f64::from_bits(r.u64()?),
            half: r.u8()? != 0,
            name: field(&mut r)?,
            pos: field(&mut r)?,
            nrm: field(&mut r)?,
            uv: field(&mut r)?,
            idx: field(&mut r)?,
        })?;
    }
    Ok(sha256(&tile.finish()?))
}
fn rows<T: Copy + Default, const N: usize>(
    bytes: &[u8],
    decode: impl Fn(u32) -> T,
) -> Result<Vec<[T; N]>> {
    let mut r = Reader::new(bytes);
    let mut rows = Vec::new();
    while r.remaining() != 0 {
        let mut row = [T::default(); N];
        for x in &mut row {
            *x = decode(r.u32()?);
        }
        rows.push(row);
    }
    Ok(rows)
}
fn main() -> io::Result<()> {
    let raw = std::env::args().nth(1).as_deref() == Some("--raw");
    let groups = std::env::args()
        .nth(2)
        .map(|s| s.parse())
        .transpose()
        .map_err(|_| io::ErrorKind::InvalidInput)?;
    let mut r = io::stdin().lock();
    let mut out = io::stdout().lock();
    while !r.fill_buf()?.is_empty() {
        let mut n = [0; 4];
        r.read_exact(&mut n)?;
        let len = u32::from_le_bytes(n) as usize;
        if len > 128 << 20 {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut data = vec![0; len];
        r.read_exact(&mut data)?;
        match run(&data, raw, groups) {
            Ok(hash) => {
                out.write_all(&0u32.to_le_bytes())?;
                out.write_all(&hash)?
            }
            Err(e) => out.write_all(&(e.code as u32).to_le_bytes())?,
        }
    }
    Ok(())
}
