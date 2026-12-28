//! Pipes for compiler/instr/terrain_site.py. All numbers little-endian.
//! `o3e-terrain write K LEVELS ROOTS_X ROOTS_Y STEP FINER TOLERANCE`: heights in
//! (i32 mm, row by row), tiles out (level, x, y, length as u32, then the bytes).
//! `o3e-terrain draw ...` with the same arguments: tiles in, drawn heights out.
use o3e_terrain::set::{build, surface, Plan};
use std::{
    collections::BTreeMap,
    error::Error,
    io::{Read, Write},
};

fn run() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [mode, k, levels, x, y, step, finer, tolerance] = &args[..] else {
        return Err("write|draw K LEVELS ROOTS_X ROOTS_Y STEP FINER TOLERANCE".into());
    };
    let plan = Plan {
        k: k.parse()?,
        levels: levels.parse()?,
        roots: (x.parse()?, y.parse()?),
        step: step.parse()?,
        finer: finer.parse()?,
        tolerance: tolerance.parse()?,
    };
    let mut data = Vec::new();
    std::io::stdin().read_to_end(&mut data)?;
    let mut out = Vec::new();
    match mode.as_str() {
        "write" => {
            if data.len() % 4 != 0 {
                return Err("heights are not whole i32".into());
            }
            let heights: Vec<i32> = data
                .chunks_exact(4)
                .map(|b| i32::from_le_bytes([b[0], b[1], b[2], b[3]]))
                .collect();
            for ((level, x, y), tile) in build(&plan, &heights)? {
                for v in [usize::from(level), x, y, tile.len()] {
                    out.extend(u32::try_from(v)?.to_le_bytes());
                }
                out.extend(tile);
            }
        }
        "draw" => {
            let mut tiles = BTreeMap::new();
            let mut rest = &data[..];
            while !rest.is_empty() {
                let head = rest.get(..16).ok_or("short tile record")?;
                let [level, x, y, len] = [0, 4, 8, 12].map(|i| {
                    u32::from_le_bytes([head[i], head[i + 1], head[i + 2], head[i + 3]]) as usize
                });
                let tile = rest[16..].get(..len).ok_or("short tile")?;
                if tiles
                    .insert((u8::try_from(level)?, x, y), tile.to_vec())
                    .is_some()
                {
                    return Err("a tile twice".into());
                }
                rest = &rest[16 + len..];
            }
            out.extend(surface(&plan, &tiles)?.iter().flat_map(|v| v.to_le_bytes()));
        }
        _ => return Err("write or draw".into()),
    }
    std::io::stdout().write_all(&out)?;
    Ok(())
}

fn main() {
    if let Err(e) = run() {
        eprintln!("o3e-terrain: {e}");
        std::process::exit(1);
    }
}
