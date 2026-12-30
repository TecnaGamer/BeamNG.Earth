//! Offline kernel driven by tools/snowground_build.py. One shard per invocation.
//! Input LE: 32-byte ground ID, u16 count, then (ci:u16, cj:u16, 129x129 f32 heights in row-major order).
//! Output: SHA-256 of the inflated bytes, then one snowground/v2 frame. No output is written on a malformed input.
#[allow(dead_code)]
#[path = "../dm.rs"]
mod dm;
#[allow(dead_code)]
#[path = "../par.rs"]
mod par;
#[path = "../snowground.rs"]
mod snowground;
#[allow(dead_code)]
#[path = "../snowobs.rs"]
mod snowobs;

use sha2::{Digest, Sha256};
use std::io::{Read, Write};

fn u16_from(input: &mut impl Read) -> std::io::Result<u16> {
    let mut b = [0; 2];
    input.read_exact(&mut b)?;
    Ok(u16::from_le_bytes(b))
}

const FORMAT: u8 = 2;
const ZSTD_LEVEL: i32 = 6;

fn metadata() -> serde_json::Value {
    // Hash the sources compiled into this binary, including shared snowobs constants.
    let mut code = Sha256::new();
    for source in [
        include_str!("../snowground.rs"),
        include_str!("../snowobs.rs"),
        include_str!("../snowobs/bands.rs"),
        include_str!("../dm.rs"),
        include_str!("../dm/ops.rs"),
    ] {
        code.update(source.replace("\r\n", "\n").as_bytes());
        code.update([0]);
    }
    serde_json::json!({
        "format": format!("BSGR-v{FORMAT}"),
        "kernel_sha256": format!("{:x}", code.finalize()),
        "constants": {
            "ASPECT_FLAT_TAN": snowobs::ASPECT_FLAT_TAN,
            "BAND_M": snowobs::BAND_M,
            "RES": snowground::RES,
            "HALO": snowground::HALO,
            "SIDE": snowground::SIDE,
        },
        "zstd": {"version": zstd::zstd_safe::version_string(), "level": ZSTD_LEVEL},
    })
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if args == ["--metadata"] {
        println!("{}", metadata());
        return Ok(());
    }
    if args.len() != 2 {
        return Err("expected shard x y".into());
    }
    let (x, y): (u8, u8) = (args[0].parse()?, args[1].parse()?);
    if x >= 90 || y >= 45 {
        return Err("shard outside planet".into());
    }
    let mut input = std::io::stdin().lock();
    let mut ground_id = [0; 32];
    input.read_exact(&mut ground_id)?;
    let n = u16_from(&mut input)?;
    if n > 256 {
        return Err("too many cells for shard".into());
    }
    let mut out = b"BSGR".to_vec();
    out.extend([FORMAT, x, y, 0, 0]);
    out.extend(ground_id);
    let mut land = 0u16;
    let mut previous = None;
    let mut grid = vec![0; snowground::SIDE * snowground::SIDE * 4];
    for _ in 0..n {
        let (ci, cj) = (u16_from(&mut input)?, u16_from(&mut input)?);
        if ci / 16 != u16::from(x) || cj / 16 != u16::from(y) || previous >= Some((cj, ci)) {
            return Err(format!("cell ({ci},{cj}) outside shard or out of order").into());
        }
        previous = Some((cj, ci));
        input.read_exact(&mut grid)?;
        let heights: Vec<_> = grid
            .chunks_exact(4)
            .map(|v| f32::from_le_bytes(v.try_into().unwrap()))
            .collect();
        if snowground::append_cell(&mut out, ci, cj, &heights)
            .map_err(|e| format!("cell ({ci},{cj}): {e}"))?
        {
            land += 1;
        }
    }
    if input.read(&mut [0])? != 0 {
        return Err("trailing DEM input".into());
    }
    out[7..9].copy_from_slice(&land.to_le_bytes());
    let frame = zstd::bulk::compress(&out, ZSTD_LEVEL)?;
    let mut stdout = std::io::stdout().lock();
    stdout.write_all(&Sha256::digest(&out))?;
    stdout.write_all(&frame)?;
    Ok(())
}
