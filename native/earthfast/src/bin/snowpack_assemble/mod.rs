//! Join the frozen J2a sources to the J3 land inventory and emit J2b inputs.
mod clock;
mod ground;
mod http;
mod regime;
mod weather;

use crate::snow::{F_DEPTH, NF, SNOW_LOOKAHEAD};
use crate::snowpack::{self, CELLS_X, CELLS_Y, SHARD_CELLS, WINDOW_HOURS};
use crate::{
    carry_check, encode_input, load_prev, ring_dist_to_shard, xy_path, InCell, Input, Obs, Prev,
    Rd, Wr, CARRY_AFTER, CARRY_MAX, CATCH_MAX, COLD_CATCH, SEED_RING,
};
use clock::Clock;
use ground::{Coord, Ground};
use serde_json::Value;
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::ops::Range;
use std::path::{Path, PathBuf};

fn io(e: std::io::Error) -> String {
    e.to_string()
}

fn sha(bytes: &[u8]) -> String {
    snowpack::hex(&snowpack::sha256(bytes))
}

fn read(path: &Path, cap: usize) -> Result<Vec<u8>, String> {
    let file = File::open(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut buf = Vec::new();
    file.take(cap as u64 + 1)
        .read_to_end(&mut buf)
        .map_err(io)?;
    if buf.len() > cap {
        return Err(format!("{} exceeds {cap} bytes", path.display()));
    }
    Ok(buf)
}

fn pinned(path: &Path, cap: usize, expected: &str) -> Result<Vec<u8>, String> {
    let want = snowpack::unhex32(expected).ok_or("invalid SHA-256 pin")?;
    let data = read(path, cap)?;
    if snowpack::sha256(&data) != want {
        return Err(format!("{} SHA-256 mismatch", path.display()));
    }
    Ok(data)
}

fn atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent).map_err(io)?;
    }
    let temp = path.with_extension(format!("part-{}", std::process::id()));
    let mut file = File::create(&temp).map_err(io)?;
    let result = file
        .write_all(bytes)
        .and_then(|_| fs::rename(&temp, path))
        .map_err(io);
    if result.is_err() {
        let _ = fs::remove_file(&temp);
    }
    result
}

#[derive(Default)]
struct Sources(BTreeMap<String, [u8; 32]>);

impl Sources {
    fn add(&mut self, key: &str, digest: [u8; 32]) -> Result<(), String> {
        if key.is_empty() || key.bytes().any(|b| !b.is_ascii_graphic()) {
            return Err(format!("invalid source key {key:?}"));
        }
        if self.0.get(key).is_some_and(|&old| old != digest) {
            return Err(format!("source changed for {key}"));
        }
        self.0.insert(key.into(), digest);
        Ok(())
    }

    fn write(&self, out: &Path, expected: Option<[u8; 32]>) -> Result<(), String> {
        let mut full = String::new();
        let mut manifest = String::new();
        for (key, digest) in &self.0 {
            let line = format!("{key} {}\n", snowpack::hex(digest));
            full.push_str(&line);
            if key
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
            {
                manifest.push_str(&line);
            }
        }
        let digest = snowpack::sha256(full.as_bytes());
        if expected.is_some_and(|want| want != digest) {
            return Err("source inventory SHA-256 differs from the replay pin".into());
        }
        manifest.push_str(&format!("source_inventory {}\n", snowpack::hex(&digest)));
        atomic(&out.join("source-files.txt"), full.as_bytes())?;
        atomic(&out.join("sources.txt"), manifest.as_bytes())
    }
}

struct Previous {
    dir: PathBuf,
    data: Prev,
}

impl Previous {
    fn open(dir: &Path, sources: &mut Sources) -> Result<Self, String> {
        let m = dir.join("manifest.json");
        let v = dir.join("validation.json");
        sources.add(
            "previous_manifest",
            snowpack::sha256(&read(&m, crate::VALIDATION_MAX)?),
        )?;
        sources.add(
            "previous_validation",
            snowpack::sha256(&read(&v, crate::VALIDATION_MAX)?),
        )?;
        Ok(Self {
            dir: dir.join("carry"),
            data: load_prev(&m, &v)?,
        })
    }

    fn start(
        &self,
        x: u16,
        y: u16,
        h0: u32,
        ground: &str,
        sources: &mut Sources,
    ) -> Result<Option<u32>, String> {
        let hour = self.data.h0 + CARRY_AFTER;
        let gap = h0
            .checked_sub(hour)
            .ok_or("last good carry hour follows H0")?;
        if gap > CATCH_MAX {
            return Ok(None);
        }
        let Ok(i) = self
            .data
            .carry
            .binary_search_by_key(&(y, x), |c| (c.1, c.0))
        else {
            return Ok(None);
        };
        let (_, _, want) = self.data.carry[i];
        let path = xy_path(&self.dir, x, y, "bsc");
        let bytes = pinned(&path, CARRY_MAX, &snowpack::hex(&want))?;
        sources.add(&format!("carry/{x}/{y}.bsc"), want)?;
        match carry_check(&bytes, ground) {
            Ok(start) if start == hour => Ok(Some(start)),
            Ok(_) => Err(format!(
                "carry {x}/{y} hour differs from its last good build"
            )),
            Err(e) => {
                eprintln!("carry {x}/{y}: cold {e}");
                Ok(None)
            }
        }
    }
}

struct Site {
    ci: u16,
    cj: u16,
    zone: usize,
    z: Option<i16>,
    rejected: Option<(u32, &'static str)>,
}

struct Plan {
    x: u16,
    y: u16,
    sites: Range<usize>,
    start: u32,
    warm: bool,
}

struct Layout {
    plans: Vec<Plan>,
    sites: Vec<Site>,
    by_coord: BTreeMap<Coord, usize>,
}

impl Layout {
    fn new(
        h0: u32,
        ground: &Ground,
        clock: &Clock,
        prev: Option<&Previous>,
        sources: &mut Sources,
    ) -> Result<Self, String> {
        let mut layout = Self {
            plans: vec![],
            sites: vec![],
            by_coord: BTreeMap::new(),
        };
        for (&(y, x), digest) in &ground.shards {
            let cells = ground.shard(x, y)?;
            sources.add(&format!("ground/{x}/{y}.bsg#inflated"), *digest)?;
            if cells.is_empty() {
                continue;
            }
            let warm = prev
                .map(|p| p.start(x, y, h0, &ground.id, sources))
                .transpose()?
                .flatten();
            let first = layout.sites.len();
            for c in cells {
                layout.by_coord.insert((c.cj, c.ci), layout.sites.len());
                layout.sites.push(Site {
                    ci: c.ci,
                    cj: c.cj,
                    zone: clock.zone(c.ci, c.cj),
                    z: None,
                    rejected: None,
                });
            }
            layout.plans.push(Plan {
                x,
                y,
                sites: first..layout.sites.len(),
                start: warm.unwrap_or(h0 - COLD_CATCH),
                warm: warm.is_some(),
            });
        }
        if layout.sites.is_empty() {
            return Err("ground pack has no land cells".into());
        }
        Ok(layout)
    }

    fn seeds(&self, plan: &Plan, depth: &[Option<i32>]) -> Vec<(u16, u16, i16, i32)> {
        let mut seeds = Vec::new();
        let width = i32::from(SHARD_CELLS);
        let left = i32::from(plan.x) * width;
        let top = i32::from(plan.y) * width;
        for j in (top - SEED_RING).max(0)..(top + width + SEED_RING).min(i32::from(CELLS_Y)) {
            for i in left - SEED_RING..left + width + SEED_RING {
                let ci = i.rem_euclid(i32::from(CELLS_X)) as u16;
                let cj = j as u16;
                if snowpack::shard_of(ci, cj) == (plan.x, plan.y) {
                    continue;
                }
                debug_assert!(ring_dist_to_shard(ci, cj, plan.x, plan.y) <= SEED_RING);
                if let Some(&idx) = self.by_coord.get(&(cj, ci)) {
                    let site = &self.sites[idx];
                    if let (None, Some(z), Some(d)) = (site.rejected, site.z, depth[idx]) {
                        seeds.push((ci, cj, z, d));
                    }
                }
            }
        }
        seeds.sort_unstable_by_key(|&(ci, cj, _, _)| (cj, ci));
        seeds
    }
}

const RECORD_BYTES: usize = NF * 2;

struct ForcingSpool {
    file: File,
    start: u32,
    end: u32,
    sites: usize,
    depths: BTreeMap<u32, Vec<Option<i32>>>,
}

impl ForcingSpool {
    fn new(file: File, layout: &Layout, end: u32) -> Self {
        let depths: BTreeMap<_, _> = layout.plans.iter().map(|p| (p.start, Vec::new())).collect();
        Self {
            file,
            start: *depths.keys().next().unwrap(),
            end,
            sites: layout.sites.len(),
            depths,
        }
    }

    fn offset(&self, valid: u32, site: usize) -> u64 {
        (u64::from(valid - self.start) * self.sites as u64 + site as u64) * RECORD_BYTES as u64
    }

    fn ingest(
        &mut self,
        layout: &mut Layout,
        reference: u32,
        valid: u32,
        local: &[(u8, u8)],
        mut cell: impl FnMut(
            u16,
            u16,
            u8,
            u8,
        ) -> Result<Option<crate::snowpack_inputs::GfsCell>, String>,
    ) -> Result<(), String> {
        let mut row = Wr(Vec::with_capacity(self.sites * RECORD_BYTES));
        let mut seeds = self
            .depths
            .contains_key(&valid)
            .then(|| vec![None; self.sites]);
        for p in &layout.plans {
            for idx in p.sites.clone() {
                let s = &mut layout.sites[idx];
                let mut fields = [crate::MISSING; NF];
                let needed = valid >= p.start;
                if s.rejected.is_none() && (needed || seeds.is_some()) {
                    let (hour, month) = local[s.zone];
                    let value = cell(s.ci, s.cj, hour, month)?;
                    if valid == reference {
                        s.z = value.as_ref().map(|v| v.forcing.z_cell);
                    }
                    match value {
                        Some(v) if Some(v.forcing.z_cell) == s.z => {
                            fields = v.forcing.fields;
                            if let Some(depths) = &mut seeds {
                                depths[idx] = Some(fields[F_DEPTH]);
                            }
                        }
                        _ if needed => {
                            let reason = if value.is_some() {
                                "orography_differs_from_h0"
                            } else {
                                "missing_gfs_cell"
                            };
                            s.rejected = Some((valid, reason));
                        }
                        _ => {}
                    }
                }
                for v in fields {
                    row.f(v)?;
                }
            }
        }
        if let Some(depths) = seeds {
            self.depths.insert(valid, depths);
        }
        self.file
            .seek(SeekFrom::Start(self.offset(valid, 0)))
            .map_err(io)?;
        self.file.write_all(&row.0).map_err(io)
    }

    fn records(&mut self, plan: &Plan) -> Result<Vec<Vec<crate::Rec>>, String> {
        let len = plan.sites.len();
        let mut cells: Vec<_> = (0..len)
            .map(|_| Vec::with_capacity((self.end - plan.start) as usize))
            .collect();
        let mut block = vec![0u8; len * RECORD_BYTES];
        for valid in plan.start..self.end {
            self.file
                .seek(SeekFrom::Start(self.offset(valid, plan.sites.start)))
                .map_err(io)?;
            self.file.read_exact(&mut block).map_err(io)?;
            let mut rd = Rd { b: &block, p: 0 };
            for c in &mut cells {
                let mut rec = [0; NF];
                for field in &mut rec {
                    *field = rd.f()?;
                }
                c.push(rec);
            }
        }
        Ok(cells)
    }
}

fn assemble(
    out: &Path,
    h0: u32,
    ground: &Ground,
    clock: &Clock,
    prev: Option<&Previous>,
    sources: &mut Sources,
    weather: &mut weather::Weather,
) -> Result<(), String> {
    let mut layout = Layout::new(h0, ground, clock, prev, sources)?;
    let spool_path = out.join("forcing.part");
    let end = h0 + u32::from(WINDOW_HOURS) + SNOW_LOOKAHEAD as u32;
    let mut spool = ForcingSpool::new(
        File::options()
            .read(true)
            .write(true)
            .create_new(true)
            .open(&spool_path)
            .map_err(io)?,
        &layout,
        end,
    );
    // Orography is static within a cycle. Use H0's f001 as the reference:
    // the forcing record valid at H0 belongs to the previous cycle's f006.
    let reference = h0 + 1;
    for valid in std::iter::once(reference).chain((spool.start..end).filter(|&v| v != reference)) {
        let grid = weather.grid(h0, valid, sources)?;
        spool.ingest(
            &mut layout,
            reference,
            valid,
            &clock.at(valid),
            |ci, cj, hour, month| grid.cell(ci, cj, hour, month),
        )?;
    }
    write_inputs(out, h0, ground, &layout, spool, |cell| {
        weather.observations(cell, sources)
    })?;
    fs::remove_file(spool_path).map_err(io)
}

fn write_inputs(
    out: &Path,
    h0: u32,
    ground: &Ground,
    layout: &Layout,
    mut spool: ForcingSpool,
    mut observations: impl FnMut(&ground::Cell) -> Result<(Obs, Obs, Obs, u8), String>,
) -> Result<(), String> {
    let mut expected = String::new();
    let mut decisions = String::new();
    let mut rejected = String::new();
    for p in &layout.plans {
        let (x, y) = (p.x, p.y);
        let mut input = Input {
            x,
            y,
            h0,
            hours: WINDOW_HOURS,
            start: p.start,
            ground: ground.id.clone(),
            seeds: layout.seeds(p, &spool.depths[&p.start]),
            cells: Vec::new(),
        };
        let records = spool.records(p)?;
        for ((idx, cell), forcing) in p.sites.clone().zip(ground.shard(x, y)?).zip(records) {
            let site = &layout.sites[idx];
            if let Some((valid, why)) = site.rejected {
                rejected.push_str(&format!(
                    "{} {} {} {why}\n",
                    site.ci,
                    site.cj,
                    snowpack::h0_text(valid)
                ));
                continue;
            }
            let (today, before, clear, clear_layer) = observations(&cell)?;
            let (ci, cj) = (cell.ci, cell.cj);
            let regime = regime::TABLE[usize::from(cj) * usize::from(CELLS_X) + usize::from(ci)];
            input.cells.push(InCell {
                ci,
                cj,
                z_cell: site.z.unwrap(),
                zmin: cell.zmin,
                zmax: cell.zmax,
                regime,
                today,
                before,
                clear,
                clear_layer,
                forcing,
            });
        }
        atomic(
            &xy_path(&out.join("inputs"), x, y, "bsi"),
            &encode_input(&input)?,
        )?;
        expected.push_str(&format!("{x} {y}\n"));
        decisions.push_str(&format!(
            "{x} {y} {} {}\n",
            if p.warm { "warm" } else { "cold" },
            p.start
        ));
    }
    atomic(&out.join("expect.txt"), expected.as_bytes())?;
    atomic(&out.join("starts.txt"), decisions.as_bytes())?;
    atomic(&out.join("rejected-cells.txt"), rejected.as_bytes())
}

struct Stage(PathBuf);
impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str, String> {
    v[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("missing {key}"))
}

pub fn command(args: &[String]) -> Result<(), String> {
    let [config, target] = args else {
        return Err("usage: snowpack_build assemble CONFIG.json OUTPUT_DIR".into());
    };
    let target = Path::new(target);
    let config = Path::new(config);
    let cfg: Value = serde_json::from_slice(&read(config, 1 << 20)?).map_err(|e| e.to_string())?;
    let root = config.parent().unwrap();
    let expected_sources = if cfg["source_inventory_sha256"].is_null() {
        None
    } else {
        Some(
            snowpack::unhex32(text(&cfg, "source_inventory_sha256")?)
                .ok_or("invalid source inventory SHA-256 pin")?,
        )
    };
    let h0 = snowpack::h0_parse(text(&cfg, "h0")?)
        .filter(|h| h % 6 == 0)
        .ok_or("invalid H0 cycle")?;
    let cold = h0
        .checked_sub(COLD_CATCH)
        .ok_or("invalid cold start hour")?;
    crate::snowpack_inputs::gfs_source_hour(h0, cold)?;
    if target.try_exists().map_err(io)? {
        return Err(format!("{} already exists", target.display()));
    }
    let mut sources = Sources::default();
    let ground = Ground::open(
        &root.join(text(&cfg, "ground_dir")?),
        text(&cfg, "ground_manifest_sha256")?,
        &mut sources,
    )?;
    let prev = cfg["previous"]
        .as_str()
        .map(|dir| Previous::open(&root.join(dir), &mut sources))
        .transpose()?;
    let clock = Clock::open(
        &root.join(text(&cfg, "tz_table")?),
        text(&cfg, "tz_table_sha256")?,
        cold,
        h0 + u32::from(WINDOW_HOURS) + SNOW_LOOKAHEAD as u32 - 1,
        &mut sources,
    )?;
    let digest = snowpack::sha256(regime::TABLE);
    if regime::TABLE_SHA.split_whitespace().next() != Some(&snowpack::hex(&digest)) {
        return Err("pinned regime table SHA-256 mismatch".into());
    }
    sources.add("koppen_regime", digest)?;
    let mut weather = weather::Weather::open(&cfg, root, h0, &mut sources)?;
    if let Some(parent) = target.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent).map_err(io)?;
    }
    let stage = target.with_extension(format!("assembly-part-{}", std::process::id()));
    fs::create_dir(&stage).map_err(io)?;
    let stage = Stage(stage);
    assemble(
        &stage.0,
        h0,
        &ground,
        &clock,
        prev.as_ref(),
        &mut sources,
        &mut weather,
    )?;
    sources.write(&stage.0, expected_sources)?;
    if target.try_exists().map_err(io)? {
        return Err(format!("{} already exists", target.display()));
    }
    fs::rename(&stage.0, target).map_err(io)
}

pub fn bake_regime_command(args: &[String]) -> Result<(), String> {
    let [png, output] = args else {
        return Err("usage: snowpack_build bake-regime INPUT.png OUTPUT.u8".into());
    };
    let table = regime::bake(&read(Path::new(png), 1 << 20)?)?;
    let output = Path::new(output);
    let name = output
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or("invalid regime output file")?;
    atomic(output, &table)?;
    atomic(
        &output.with_extension("u8.sha256"),
        format!("{}  {name}\n", sha(&table)).as_bytes(),
    )
}

#[cfg(test)]
mod tests;
