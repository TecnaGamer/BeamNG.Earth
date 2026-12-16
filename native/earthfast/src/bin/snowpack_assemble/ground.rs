//! Read the manifest-pinned J3 BSGR v2 grid, with row-major IMS and GIBS pixels.
use super::{pinned, read, Sources};
use crate::snowobs::{GIBS_TILE_PX, IMS_N, OBS_BARE, OBS_NONE, OBS_SNOW};
use crate::snowpack::{self, SHARDS_X, SHARDS_Y, Z_MAX, Z_MIN};
use crate::{inflate, Obs, Rd};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

const GROUND_MAX: usize = 16 << 20;
pub type Coord = (u16, u16);

#[derive(Clone, Copy)]
pub struct Pixel {
    pub row: u16,
    pub col: u32,
    band: i8,
    aspect: i8,
}

pub struct Cell {
    pub ci: u16,
    pub cj: u16,
    pub zmin: i16,
    pub zmax: i16,
    pub ims: Vec<Pixel>,
    pub gibs: Vec<Pixel>,
}

pub struct Ground {
    root: PathBuf,
    pub id: String,
    pub shards: BTreeMap<(u16, u16), [u8; 32]>, // (y, x)
}

impl Ground {
    pub fn open(root: &Path, want: &str, sources: &mut Sources) -> Result<Self, String> {
        let data = pinned(&root.join("manifest.json"), 4 << 20, want)?;
        sources.add("ground_manifest", snowpack::sha256(&data))?;
        let manifest: serde_json::Value =
            serde_json::from_slice(&data).map_err(|e| e.to_string())?;
        if manifest["format"] != "BSGR-v2" {
            return Err("expected BSGR-v2 manifest".into());
        }
        let id = manifest["ground_id"].as_str().ok_or("missing ground_id")?;
        let names = manifest["inflated_sha256"]
            .as_object()
            .ok_or("missing ground shard inventory")?;
        if snowpack::unhex32(id).is_none() || names.is_empty() {
            return Err("bad ground ID or empty ground manifest".into());
        }
        let mut shards = BTreeMap::new();
        for (key, hash) in names {
            let (x, y) = key
                .strip_suffix(".bsg")
                .and_then(|s| s.split_once('/'))
                .and_then(|(x, y)| Some((x.parse::<u16>().ok()?, y.parse::<u16>().ok()?)))
                .filter(|&(x, y)| x < SHARDS_X && y < SHARDS_Y && *key == format!("{x}/{y}.bsg"))
                .ok_or_else(|| format!("invalid ground shard key {key}"))?;
            let sha = hash
                .as_str()
                .and_then(snowpack::unhex32)
                .ok_or("bad ground shard SHA-256")?;
            shards.insert((y, x), sha);
        }
        Ok(Self {
            root: root.into(),
            id: id.into(),
            shards,
        })
    }

    pub fn shard(&self, x: u16, y: u16) -> Result<Vec<Cell>, String> {
        let key = format!("{x}/{y}.bsg");
        let raw = inflate(&read(&self.root.join(&key), GROUND_MAX)?, GROUND_MAX)?;
        if snowpack::sha256(&raw) != self.shards[&(y, x)] {
            return Err(format!("ground shard {key} SHA-256 mismatch"));
        }
        parse(&raw, x, y, &snowpack::unhex32(&self.id).unwrap())
            .map_err(|e| format!("ground shard {key}: {e}"))
    }
}

pub fn parse(raw: &[u8], x: u16, y: u16, id: &[u8; 32]) -> Result<Vec<Cell>, String> {
    let mut rd = Rd { b: raw, p: 0 };
    if rd.take(4)? != b"BSGR" || rd.take(3)? != [2, x as u8, y as u8] {
        return Err("wrong BSGR header".into());
    }
    let n = usize::from(rd.u16()?);
    if n > 256 || rd.take(32)? != id {
        return Err("bad ground cell count or ground ID".into());
    }
    let mut cells = Vec::with_capacity(n);
    let mut prev = None;
    for _ in 0..n {
        let (ci, cj, zmin, zmax) = (rd.u16()?, rd.u16()?, rd.i16()?, rd.i16()?);
        if snowpack::shard_of(ci, cj) != (x, y)
            || prev >= Some((cj, ci))
            || !(Z_MIN..=Z_MAX).contains(&zmin)
            || !(zmin..=Z_MAX).contains(&zmax)
        {
            return Err(format!("bad ground cell ({ci},{cj})"));
        }
        prev = Some((cj, ci));
        let ims = pixels(&mut rd, IMS_N, IMS_N, 4096)?;
        let gibs = pixels(&mut rd, 80 * GIBS_TILE_PX, 160 * GIBS_TILE_PX, 58 * 58)?;
        cells.push(Cell {
            ci,
            cj,
            zmin,
            zmax,
            ims,
            gibs,
        });
    }
    rd.end()?;
    Ok(cells)
}

fn pixels(rd: &mut Rd<'_>, rows: usize, cols: usize, max: usize) -> Result<Vec<Pixel>, String> {
    let mut prev = None;
    let mut out = Vec::new();
    let runs = usize::from(rd.u16()?);
    if runs > max {
        return Err("too many ground pixel runs".into());
    }
    for _ in 0..runs {
        let (row, col, n) = (rd.u16()?, rd.u32()?, u32::from(rd.u16()?));
        if usize::from(row) >= rows
            || n == 0
            || u64::from(col) + u64::from(n) > cols as u64
            || prev >= Some((row, col))
            || out.len() + n as usize > max
        {
            return Err("bad ground pixel run".into());
        }
        for col in col..col + n {
            let (band, aspect) = (rd.u8()? as i8, rd.u8()? as i8);
            if !(-1..=1).contains(&aspect) {
                return Err("invalid ground pixel aspect".into());
            }
            out.push(Pixel {
                row,
                col,
                band,
                aspect,
            });
            prev = Some((row, col));
        }
    }
    Ok(out)
}

pub fn counts(
    cell: &Cell,
    day: u32,
    pixels: &[Pixel],
    mut obs: impl Iterator<Item = u8>,
) -> Result<Obs, String> {
    if day == 0 || pixels.is_empty() {
        return Ok(Obs::default());
    }
    // Match S1's padded band grid and its top-row limit for large relief.
    let (k0, n) = crate::snowfield::band_rows(i32::from(cell.zmin), i32::from(cell.zmax));
    let mut counts = vec![[0; 4]; n];
    for pixel in pixels {
        let snow = match obs.next() {
            Some(OBS_NONE) => continue,
            Some(OBS_BARE) => 0,
            Some(OBS_SNOW) => 1,
            _ => return Err("missing or invalid observation class".into()),
        };
        let Some(row) = counts.get_mut((i32::from(pixel.band) - k0) as usize) else {
            continue;
        };
        if pixel.aspect <= 0 {
            row[snow] += 1;
        }
        if pixel.aspect >= 0 {
            row[snow + 2] += 1;
        }
    }
    if obs.next().is_some() {
        return Err("too many observed pixels".into());
    }
    Ok(Obs { day, k0, counts })
}
