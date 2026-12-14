//! Join the frozen J2a sources to the J3 land inventory and emit J2b inputs.
//!
//! J4 must decide whether to bump ADAPTER_VERSION or force a cold start (omit
//! the previous-build inputs) when a GFS upgrade changes orography. A restart
//! can still span the model transition: the ingest fill limit applies to those
//! archived hours too.
//!
//! Replay requires source_files (the captured source-files.txt) and
//! source_inventory_sha256. A live capture uses live_gibs_cache and keeps its
//! responses directory for reruns of the same build. Use a fresh responses
//! directory to capture a new build. The eccodes.dependencies object pins
//! selected mapped libraries by ELF SONAME and SHA-256.
mod clock;
mod ground;
mod http;
mod regime;
mod weather;

use crate::snow::{F_DEPTH, F_HOUR, F_MONTH, MISSING, NF, SNOW_LOOKAHEAD};
use crate::snowpack::{self, CELLS_X, CELLS_Y, SHARD_CELLS, WINDOW_HOURS};
use crate::snowpack_inputs::{GfsCell, ADAPTER_VERSION};
use crate::{
    carry_check, encode_input, fill_gaps, load_prev, ring_dist_to_shard, xy_path, InCell, Input,
    Obs, Prev, Rd, Rec, Wr, CARRY_AFTER, CARRY_MAX, CATCH_MAX, COLD_CATCH, FILL_HOLD_H,
    FILL_PERMILLE, REQUIRED, SEED_RING,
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
    fn load(path: &Path, pin: &str) -> Result<Self, String> {
        let bytes = pinned(path, 32 << 20, pin)?;
        let text = std::str::from_utf8(&bytes).map_err(|e| e.to_string())?;
        let mut sources = Self::default();
        for (key, digest) in crate::parse_sources(text)? {
            if sources.0.contains_key(&key) {
                return Err(format!("duplicate source key {key}"));
            }
            sources.add(&key, digest)?;
        }
        Ok(sources)
    }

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
        match carry_check(&bytes, ground, ADAPTER_VERSION) {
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

/// Why a cell-hour is a gap, indexed by `Gap as usize` in `Site::gaps` and filled-cells.txt.
#[derive(Clone, Copy, Debug)]
enum Gap {
    /// J2a returned None, or a record without a required field.
    Missing,
    /// The record's z_cell differs from the cell's reference orography.
    Orography,
    /// The record's is_sea differs from the cell's reference.
    SeaFlag,
}

struct Site {
    ci: u16,
    cj: u16,
    zone: usize,
    /// The cell's orography and sea flag: from H0's f001, or the first valid record when that hour is a gap.
    z: Option<i16>,
    sea: Option<bool>,
    /// The last valid record in the ascending pass (it bounds a hold, so a gap without one fetches neighbours).
    last_ok: Option<u32>,
    /// Gaps in the cell's window (start .. end), by cause; fill_gaps fills each of them.
    gaps: [u32; 3],
}

impl Site {
    fn new(ci: u16, cj: u16, zone: usize) -> Self {
        Self {
            ci,
            cj,
            zone,
            z: None,
            sea: None,
            last_ok: None,
            gaps: [0; 3],
        }
    }
}

struct Plan {
    x: u16,
    y: u16,
    sites: Range<usize>,
    start: u32,
    warm: bool,
}

impl Plan {
    /// The first hour read for this shard: up to FILL_HOLD_H hours before its start, so that a gap at the start can
    /// hold an earlier record (J2b "Gaps"), never before the oldest hour J2a serves (`floor`, H0 - 240).
    fn first(&self, floor: u32) -> u32 {
        self.start.saturating_sub(FILL_HOLD_H as u32).max(floor)
    }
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
                layout.sites.push(Site::new(c.ci, c.cj, clock.zone(c.ci, c.cj)));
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
                    // A halo uses the original record at the receiving shard's start, which can precede
                    // its own input window. A gap contributes no halo seed. In-shard seeds use the filled
                    // beginning of their own window.
                    if let (Some(z), Some(d)) = (site.z, depth[idx]) {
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
const MAX_NEIGHBOUR_GAPS: usize = 1 << 21;

/// One cell's series from its plan's first hour: the records (None: a gap) and the local clock at every hour.
struct Series {
    own: Vec<Option<Rec>>,
    clock: Vec<(i32, i32)>,
}

/// A record is valid when J2a returned one with every required field (a gap otherwise).
fn usable(value: Option<GfsCell>) -> Option<GfsCell> {
    value.filter(|v| REQUIRED.iter().all(|&f| v.forcing.fields[f] != MISSING))
}

/// Pre-average the stored neighbours with fill_gaps' rounding and MISSING rule.
fn neighbour_mean(records: &[Rec]) -> Rec {
    let mut mean = [MISSING; NF];
    for (f, field) in mean.iter_mut().enumerate() {
        let (sum, n) = records
            .iter()
            .filter(|r| r[f] != MISSING)
            .fold((0i64, 0i64), |(sum, n), r| (sum + i64::from(r[f]), n + 1));
        if n != 0 {
            *field = (2 * sum + n).div_euclid(2 * n) as i32;
        }
    }
    mean
}

struct ForcingSpool {
    file: File,
    start: u32,
    end: u32,
    /// The oldest hour J2a serves (H0 - 240): no plan reads before it.
    floor: u32,
    sites: usize,
    depths: BTreeMap<u32, Vec<Option<i32>>>,
    cell_records: u64,
    filled: u64,
    /// One rounded ring-1 mean per gap without a record to hold, by (site, hour).
    neighbours: BTreeMap<(usize, u32), Rec>,
}

impl ForcingSpool {
    fn new(file: File, layout: &Layout, floor: u32, end: u32) -> Self {
        let depths: BTreeMap<_, _> = layout.plans.iter().map(|p| (p.start, Vec::new())).collect();
        let start = layout.plans.iter().map(|p| p.first(floor)).min().unwrap();
        let cell_records = layout
            .plans
            .iter()
            .map(|p| p.sites.len() as u64 * u64::from(end - p.start))
            .sum();
        Self {
            file,
            start,
            end,
            floor,
            sites: layout.sites.len(),
            depths,
            cell_records,
            filled: 0,
            neighbours: BTreeMap::new(),
        }
    }

    fn offset(&self, valid: u32, site: usize) -> u64 {
        (u64::from(valid - self.start) * self.sites as u64 + site as u64) * RECORD_BYTES as u64
    }

    /// Spools hour `valid`. A gap (no record, or orography or sea flag changed from the cell's reference) is spooled
    /// as MISSING fields with the cell's local clock and filled later by fill_gaps; no cell is ever dropped.
    /// The reference hour comes first, then the hours in ascending order.
    fn ingest(
        &mut self,
        layout: &mut Layout,
        reference: u32,
        valid: u32,
        local: &[(u8, u8)],
        mut cell: impl FnMut(u16, u16, u8, u8) -> Result<Option<GfsCell>, String>,
    ) -> Result<(), String> {
        let mut row = Wr(Vec::with_capacity(self.sites * RECORD_BYTES));
        let mut seeds = self
            .depths
            .contains_key(&valid)
            .then(|| vec![None; self.sites]);
        for p in &layout.plans {
            let needed = valid >= p.first(self.floor);
            for idx in p.sites.clone() {
                let s = &mut layout.sites[idx];
                let mut fields = [MISSING; NF];
                if needed || seeds.is_some() {
                    let (hour, month) = local[s.zone];
                    if needed {
                        fields[F_HOUR] = i32::from(hour);
                        fields[F_MONTH] = i32::from(month);
                    }
                    let value = usable(cell(s.ci, s.cj, hour, month)?);
                    if let (Some(v), true, None) = (&value, needed, s.z) {
                        s.z = Some(v.forcing.z_cell);
                        s.sea = Some(v.is_sea);
                    }
                    let gap = match &value {
                        None => Some(Gap::Missing),
                        Some(v) if Some(v.forcing.z_cell) != s.z => Some(Gap::Orography),
                        Some(v) if Some(v.is_sea) != s.sea => Some(Gap::SeaFlag),
                        Some(_) => None,
                    };
                    match (gap, value) {
                        (None, Some(v)) => {
                            fields = v.forcing.fields;
                            if let Some(depths) = &mut seeds {
                                depths[idx] = Some(fields[F_DEPTH]);
                            }
                            if needed && valid != reference {
                                s.last_ok = Some(valid);
                            }
                        }
                        // Lookback gaps are never filled, and only real records can be held.
                        (Some(why), _) if valid >= p.start => {
                            s.gaps[why as usize] += 1;
                            self.filled += 1;
                            if self.filled * 1000 > FILL_PERMILLE * self.cell_records {
                                return Err(format!(
                                    "{} of {} cell-records filled, over {FILL_PERMILLE} permille at {} (cell {},{}; {:?})",
                                    self.filled, self.cell_records, snowpack::h0_text(valid), s.ci, s.cj, why
                                ));
                            }
                            // The reference hour is out of order: last_ok does not bound it.
                            let held = valid != reference
                                && s.last_ok.is_some_and(|l| valid - l <= FILL_HOLD_H as u32);
                            if !held {
                                let mut found = [[MISSING; NF]; 8];
                                let mut n = 0;
                                for dj in [-1i32, 0, 1] {
                                    let cj = i32::from(s.cj) + dj;
                                    if !(0..i32::from(CELLS_Y)).contains(&cj) {
                                        continue;
                                    }
                                    for di in [-1i32, 0, 1] {
                                        if (di, dj) == (0, 0) {
                                            continue;
                                        }
                                        let ci =
                                            (i32::from(s.ci) + di).rem_euclid(i32::from(CELLS_X));
                                        if let Some(v) =
                                            usable(cell(ci as u16, cj as u16, hour, month)?)
                                        {
                                            found[n] = v.forcing.fields;
                                            n += 1;
                                        }
                                    }
                                }
                                if n != 0 {
                                    if self.neighbours.len() >= MAX_NEIGHBOUR_GAPS {
                                        return Err(format!("forcing neighbour map exceeds {MAX_NEIGHBOUR_GAPS} gaps"));
                                    }
                                    self.neighbours
                                        .insert((idx, valid), neighbour_mean(&found[..n]));
                                }
                            }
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

    fn records(&mut self, plan: &Plan) -> Result<Vec<Series>, String> {
        let len = plan.sites.len();
        let first = plan.first(self.floor);
        let hours = (self.end - first) as usize;
        let mut cells: Vec<_> = (0..len)
            .map(|_| Series {
                own: Vec::with_capacity(hours),
                clock: Vec::with_capacity(hours),
            })
            .collect();
        let mut block = vec![0u8; len * RECORD_BYTES];
        for valid in first..self.end {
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
                c.clock.push((rec[F_HOUR], rec[F_MONTH]));
                // A valid record always has its required fields; the spool marks a gap by leaving them MISSING.
                c.own.push((rec[REQUIRED[0]] != MISSING).then_some(rec));
            }
        }
        Ok(cells)
    }

    /// The pre-averaged ring-1 series. Averaging a single record in fill_gaps preserves its fields.
    fn neighbour_series(&self, idx: usize, first: u32) -> Vec<Vec<Option<Rec>>> {
        let mut found = self
            .neighbours
            .range((idx, first)..(idx, self.end))
            .peekable();
        if found.peek().is_none() {
            return Vec::new();
        }
        let mut series = vec![None; (self.end - first) as usize];
        for (&(_, valid), mean) in found {
            series[(valid - first) as usize] = Some(*mean);
        }
        vec![series]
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
        h0 - COLD_CATCH,
        end,
    );
    // Orography is static within a cycle. Use H0's f001 as the reference:
    // the forcing record valid at H0 belongs to the previous cycle's f006.
    let reference = h0 + 1;
    let mut hours = BTreeMap::new();
    for valid in std::iter::once(reference).chain((spool.start..end).filter(|&v| v != reference)) {
        let grid = weather.grid(h0, valid, sources)?;
        let c = grid.failure_counts();
        hours.insert(
            valid,
            format!(
                "{} {} {} {} {} {}\n",
                snowpack::h0_text(valid),
                c.bad_points,
                c.bad_cells,
                c.bad_sea_points,
                c.bad_sea_cells,
                c.sea_snod_zero_points
            ),
        );
        spool.ingest(
            &mut layout,
            reference,
            valid,
            &clock.at(valid),
            |ci, cj, hour, month| grid.cell(ci, cj, hour, month),
        )?;
    }
    atomic(
        &out.join("gfs-hours.txt"),
        hours.into_values().collect::<String>().as_bytes(),
    )?;
    write_inputs(out, h0, ground, &layout, spool, |cell| {
        weather.observations(cell, sources)
    })?;
    weather.finish(out, sources)?;
    fs::remove_file(spool_path).map_err(io)
}

/// Per-shard and build totals of the fills, in J2b's stats terms.
#[derive(Default)]
struct FillStats {
    cells: u64,
    cell_records: u64,
    filled: u64,
    filled_cells: u64,
    sea_forcing: u64,
}

impl FillStats {
    fn add(&mut self, o: &FillStats) {
        self.cells += o.cells;
        self.cell_records += o.cell_records;
        self.filled += o.filled;
        self.filled_cells += o.filled_cells;
        self.sea_forcing += o.sea_forcing;
    }

    fn line(&self, name: &str) -> String {
        format!(
            "{name} {} {} {} {} {}\n",
            self.cells, self.cell_records, self.filled, self.filled_cells, self.sea_forcing
        )
    }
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
    let mut stats = String::from("# x y cells cell_records filled filled_cells sea_forcing\n");
    let mut fills = String::from("# ci cj filled missing_gfs_cell orography_differs sea_flag_differs\n");
    let mut total = FillStats::default();
    for p in &layout.plans {
        let (x, y) = (p.x, p.y);
        let mut input = Input {
            x,
            y,
            h0,
            hours: WINDOW_HOURS,
            start: p.start,
            adapter: ADAPTER_VERSION,
            ground: ground.id.clone(),
            seeds: layout.seeds(p, &spool.depths[&p.start]),
            cells: Vec::new(),
        };
        let first = p.first(spool.floor);
        let lead = (p.start - first) as usize;
        let mut shard = FillStats::default();
        let records = spool.records(p)?;
        for ((idx, cell), series) in p.sites.clone().zip(ground.shard(x, y)?).zip(records) {
            let site = &layout.sites[idx];
            let (ci, cj) = (cell.ci, cell.cj);
            let at = || format!("shard {x}/{y} cell ({ci},{cj})");
            let (Some(z_cell), Some(sea)) = (site.z, site.sea) else {
                return Err(format!("{}: no valid GFS record in its window", at()));
            };
            let nb = spool.neighbour_series(idx, first);
            let (forcing, filled) = fill_gaps(&series.own, &nb, &series.clock, lead)
                .map_err(|e| format!("{}: {e}", at()))?;
            if u32::from(filled) != site.gaps.iter().sum::<u32>() {
                return Err(format!("{}: {filled} records filled, {:?} gaps spooled", at(), site.gaps));
            }
            if filled > 0 {
                let [missing, orography, sea_flag] = site.gaps;
                fills.push_str(&format!("{ci} {cj} {filled} {missing} {orography} {sea_flag}\n"));
            }
            shard.cells += 1;
            shard.cell_records += forcing.len() as u64;
            shard.filled += u64::from(filled);
            shard.filled_cells += u64::from(filled > 0);
            shard.sea_forcing += u64::from(sea);
            let (today, before, clear, clear_layer) = observations(&cell)?;
            let regime = regime::TABLE[usize::from(cj) * usize::from(CELLS_X) + usize::from(ci)];
            input.cells.push(InCell {
                ci,
                cj,
                z_cell,
                zmin: cell.zmin,
                zmax: cell.zmax,
                regime,
                clear_layer,
                sea,
                filled,
                today,
                before,
                clear,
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
        stats.push_str(&shard.line(&format!("{x} {y}")));
        total.add(&shard);
    }
    stats.push_str(&total.line("total -"));
    if (total.cell_records, total.filled) != (spool.cell_records, spool.filled) {
        return Err("forcing totals differ from ingest counts".into());
    }
    atomic(&out.join("expect.txt"), expected.as_bytes())?;
    atomic(&out.join("starts.txt"), decisions.as_bytes())?;
    atomic(&out.join("forcing-stats.txt"), stats.as_bytes())?;
    atomic(&out.join("filled-cells.txt"), fills.as_bytes())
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

fn replay_sources(cfg: &Value, root: &Path) -> Result<Option<(Sources, [u8; 32])>, String> {
    if cfg["source_inventory_sha256"].is_null()
        && cfg["live_gibs_cache"].is_string()
        && cfg["source_files"].is_null()
    {
        return Ok(None);
    }
    let pin = text(cfg, "source_inventory_sha256")?;
    let digest = snowpack::unhex32(pin).ok_or("invalid source inventory SHA-256 pin")?;
    let sources = Sources::load(&root.join(text(cfg, "source_files")?), pin)?;
    Ok(Some((sources, digest)))
}

pub fn command(args: &[String]) -> Result<(), String> {
    let [config, target] = args else {
        return Err("usage: snowpack_build assemble CONFIG.json OUTPUT_DIR".into());
    };
    let target = Path::new(target);
    let config = Path::new(config);
    let cfg: Value = serde_json::from_slice(&read(config, 1 << 20)?).map_err(|e| e.to_string())?;
    let root = config.parent().unwrap();
    let (replay, expected_sources) = match replay_sources(&cfg, root)? {
        Some((sources, digest)) => (Some(sources), Some(digest)),
        None => (None, None),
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
    let mut weather = weather::Weather::open(&cfg, root, h0, &mut sources, replay)?;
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
