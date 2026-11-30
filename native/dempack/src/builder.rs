use crate::archive::{self, Archive};
use crate::cog::{self, Cache, Cog, WorldCover};
use crate::coverage::{self, Coverage, Inventory, Kind};
use crate::formats::{self, Class, Classes, PackKey, Tiles, K, TERRARIUM_ZERO};
use crate::grid::{self, Rect, TILE, Z};
use crate::terrain::{self, Windows, FEATHER_M};
use crate::{md5, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fs::{self, File};
use std::io::BufReader;
use std::path::{Path, PathBuf};
use std::sync::Arc;

const PIXELS: usize = TILE * TILE;
const GED_VERSION: &str = "1.2";
const WC_VERSION: &str = "2021-v200";
const GLO_ERROR_M: f64 = 1.0;
const GLO_MAX_G_DIFFERENT_PCT: u64 = 5;
const GLO_MIN_D_DIFFERENT_PCT: u64 = 5;
const WORST_SEAMS: usize = 32;
const SEAM_TARGET_PCT: f64 = 2.0;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    id: String,
    version: String,
    path: PathBuf,
    md5: String,
    #[serde(default)]
    etag: Option<String>,
}

impl Input {
    fn verify(&self, root: &Path, require_etag: bool) -> Result<Value> {
        if self.id.is_empty()
            || self.version.is_empty()
            || self.etag.as_ref().map_or(require_etag, |s| s.is_empty())
        {
            return Err("inputs require a source id, version and, for GEDTM30 and Mapterhorn, a pinned ETag".into());
        }
        let path = root.join(&self.path);
        let file = File::open(&path)?;
        let size = file.metadata()?.len();
        let actual = md5::digest(file)?;
        if self.md5 != actual {
            return Err(format!("input MD5 mismatch for {} ({})", self.id, path.display()).into());
        }
        Ok(
            json!({"id": self.id, "version": self.version, "etag": self.etag, "size": size, "md5": actual}),
        )
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PolygonInput {
    id: String,
    version: String,
    path: PathBuf,
    tarball_md5: String,
    export_md5: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    release: String,
    builder_commit: String,
    gedtm30: Input,
    mapterhorn: Input,
    coverage_index: Input,
    elevation_sources: Input,
    worldcover: Vec<Input>,
    polygons: Vec<PolygonInput>,
    glo_reference: Input,
}

#[derive(Deserialize)]
struct Source {
    id: String,
    #[serde(rename = "type")]
    kind: Kind,
}

fn recipe() -> Value {
    json!({
        "schema": 1,
        "zoom": Z, "tile_pixels": TILE, "pack_k": K,
        "earth_radius_m": grid::RADIUS, "grid": "EPSG:3857 XYZ pixel-centres", "vertical_datum": "EGM2008",
        "gedtm30": {"version": GED_VERSION, "origin": cog::GED_ORIGIN, "dimensions": cog::GED_SIZE,
            "angular_pixel_degrees": cog::GED_CELL, "metadata_scale": cog::GED_SCALE_TAG, "sample_scale": 1.0,
            "valid_metres": cog::GED_RANGE, "sampling": "f64 bilinear NW NE SW SE; nodata in a contributing corner falls back",
            "longitude": "360-degree periodic; one canonical copy of duplicate dateline columns"},
        "worldcover": {"version": WC_VERSION, "angular_pixel_degrees": cog::WC_CELL,
            "built_class": cog::WC_BUILT, "nodata": cog::WC_NODATA, "prefix_denominator": terrain::SHARE_DENOM,
            "share": "per-pixel fraction of valid source centres; zero for no valid centres",
            "gate": "smoothstep", "low": terrain::GATE_LOW, "high": terrain::GATE_HIGH,
            "window_m": terrain::WINDOW_M, "window": "2 * round_ties_even(200 / row_metres_per_pixel) + 1"},
        "dsmground": {"window_m": terrain::WINDOW_M, "threshold_m": terrain::THRESHOLD_M, "slope_k": terrain::SLOPE_K,
            "max_cut_m": terrain::MAX_CUT_M, "relief_m": terrain::RELIEF_M, "relief_open_m": terrain::RELIEF_OPEN_M,
            "relief_hills_m": terrain::HILLS_M, "relief_flat_m": terrain::FLAT_M,
            "terrain_cut_lo_m": terrain::CUT_LO, "terrain_cut_hi_m": terrain::CUT_HI,
            "scale": "per output row; complete finite-support halo; extend raster edge only at Mercator latitude limit"},
        "coverage": {"subpixels": coverage::SUBPIXEL, "rule": "half-open pixel centres; union of dtm polygons",
            "feather_side": "base", "feather_m": FEATHER_M, "distance": "integer squared centre-to-centre Euclidean",
            "weight": "1-smoothstep(distance_m/feather_m); core=1; round_ties_even(255*w) in masks",
            "blend": "separate f32 products and add; exact Mapterhorn values in the core; D tile payload copied"},
        "glo_validation": {"reference": "independent z12 cubic-spline GLO-30", "threshold_m": GLO_ERROR_M,
            "g_max_percent_differing_per_tile": GLO_MAX_G_DIFFERENT_PCT,
            "d_min_percent_differing_per_source": GLO_MIN_D_DIFFERENT_PCT},
        "seam": {"target_percent": SEAM_TARGET_PCT, "worst_tile_count": WORST_SEAMS,
            "metric": "nearest-rank p95 of abs(MT-base)/150m in the band, in percent"},
        "sea": "exact Mapterhorn zero preserved at z12; absent and all-zero source tiles implicit sea",
        "pyramid": "NW NE SW SE 2x2 means of each child level's encoded ticks, ties to even, missing cells zero",
        "encoding": {"elevation": "lossless WebP RGB Terrarium", "mask": "lossless WebP replicated u8 in RGB",
            "webp": "image-webp 0.2.4", "software_math": "libm 0.2.16 without arch features",
            "terrarium_ticks_per_m": formats::TERRARIUM_SCALE, "terrarium_zero": TERRARIUM_ZERO,
            "class12": "zstd, row-major 2-bit classes LSB-first", "class12_rle_min": formats::CLASS_RUN_MIN,
            "class12_zstd": "single-segment raw and RLE blocks", "pack": "BNGP v1", "index": "BNGI v1"}
    })
}

struct MtTile {
    bytes: Vec<u8>,
    ticks: Vec<i32>,
    sea: bool,
}

type ExistingTiles = VecDeque<((u64, u64), Arc<MtTile>)>;

struct Mt {
    archive: Archive,
    recent: ExistingTiles,
}

impl Mt {
    fn open(path: &Path) -> Result<Self> {
        let archive = Archive::open(path)?;
        if archive.tile_type != 4 {
            return Err("expected a WebP PMTiles archive".into());
        }
        Ok(Self {
            archive,
            recent: VecDeque::new(),
        })
    }

    fn get(&mut self, id: u64) -> Result<Option<Arc<MtTile>>> {
        let Some(e) = self.archive.entry(id)? else {
            return Ok(None);
        };
        let key = Archive::payload_key(e);
        let data = if let Some(i) = self.recent.iter().position(|(k, _)| *k == key) {
            self.recent.remove(i).unwrap().1
        } else {
            let bytes = self.archive.payload(e)?;
            let ticks = formats::decode(&bytes)?;
            let sea = ticks.iter().all(|&t| t == TERRARIUM_ZERO);
            Arc::new(MtTile { bytes, ticks, sea })
        };
        self.recent.push_front((key, Arc::clone(&data)));
        self.recent.truncate(64);
        Ok(Some(data))
    }

    fn fill_voids(&mut self, rect: Rect, ground: &mut [f32]) -> Result<()> {
        for (col, x, width) in rect.spans() {
            for ty in rect.y as usize / TILE..=(rect.y as usize + rect.h - 1) / TILE {
                let (top, bottom) = (
                    rect.y.max((ty * TILE) as i64),
                    (rect.y + rect.h as i64).min(((ty + 1) * TILE) as i64),
                );
                for tx in x as usize / TILE..=(x as usize + width - 1) / TILE {
                    let (l, r) = (
                        x.max((tx * TILE) as i64),
                        (x + width as i64).min(((tx + 1) * TILE) as i64),
                    );
                    let len = (r - l) as usize;
                    let dst = |y| (y - rect.y) as usize * rect.w + col + (l - x) as usize;
                    if !(top..bottom)
                        .any(|y| ground[dst(y)..dst(y) + len].iter().any(|p| p.is_nan()))
                    {
                        continue;
                    }
                    let tile = self.get(archive::tile_id(Z, tx as u32, ty as u32))?;
                    for y in top..bottom {
                        let target = dst(y);
                        let src = ((y as usize) % TILE) * TILE + l as usize % TILE;
                        for (k, p) in ground[target..target + len].iter_mut().enumerate() {
                            if p.is_nan() {
                                *p = tile
                                    .as_ref()
                                    .map_or(0.0, |t| formats::metres(t.ticks[src + k]));
                            }
                        }
                    }
                }
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Default, serde::Serialize)]
struct ValidationCount {
    compared: u64,
    different: u64,
}

struct Check {
    glo: Mt,
    covered: Vec<ValidationCount>,
}

impl Check {
    fn validate(
        &mut self,
        id: u64,
        x: u32,
        y: u32,
        mt: &MtTile,
        core: &[u16],
        weights: &[f64],
    ) -> Result<()> {
        let other = self
            .glo
            .get(id)?
            .ok_or_else(|| format!("missing GLO-30 reference tile {Z}/{x}/{y}"))?;
        let mut global = ValidationCount::default();
        for i in 0..PIXELS {
            if mt.ticks[i] == TERRARIUM_ZERO {
                continue;
            }
            let source = core.get(i).copied().unwrap_or(0);
            let difference = (mt.ticks[i] - other.ticks[i]).abs();
            let different =
                f64::from(difference) > GLO_ERROR_M * f64::from(formats::TERRARIUM_SCALE);
            if source != 0 {
                let count = &mut self.covered[source as usize - 1];
                count.compared += 1;
                count.different += u64::from(different);
            } else if weights.get(i).copied().unwrap_or(0.0) == 0.0 {
                global.compared += 1;
                global.different += u64::from(different);
            }
        }
        if global.different * 100 > global.compared * GLO_MAX_G_DIFFERENT_PCT {
            return Err(format!("GLO-30 check failed at {Z}/{x}/{y}: {} of {} uncovered non-sea pixels differ by more than {GLO_ERROR_M} m",
                global.different, global.compared).into());
        }
        Ok(())
    }
}

#[derive(Clone, Copy, serde::Serialize)]
struct Seam {
    x: u32,
    y: u32,
    p95_step_m: f64,
    p95_added_grade_percent: f64,
}

#[derive(Default)]
struct SeamStats {
    tiles: u64,
    over_target: u64,
    worst: Vec<Seam>,
}

impl SeamStats {
    fn add(&mut self, x: u32, y: u32, samples: &mut [f64]) {
        if samples.is_empty() {
            return;
        }
        // Nearest rank: the first sample at or above 95% of the band.
        let k = (95 * samples.len()).div_ceil(100) - 1;
        let step = *samples.select_nth_unstable_by(k, f64::total_cmp).1;
        let grade = step * 100.0 / FEATHER_M;
        self.tiles += 1;
        self.over_target += u64::from(grade > SEAM_TARGET_PCT);
        self.worst.push(Seam {
            x,
            y,
            p95_step_m: step,
            p95_added_grade_percent: grade,
        });
        self.worst.sort_by(|a, b| {
            b.p95_step_m
                .total_cmp(&a.p95_step_m)
                .then_with(|| (a.y, a.x).cmp(&(b.y, b.x)))
        });
        self.worst.truncate(WORST_SEAMS);
        eprintln!("seam {Z}/{x}/{y} p95 {step:.3} m ({grade:.3}%)");
    }
}

struct Builder {
    mt: Mt,
    check: Check,
    ged: Cog,
    wc: WorldCover,
    rasters: Cache,
    coverage: Coverage,
    inventory: Inventory,
    seams: SeamStats,
}

struct TileOutput {
    class: Class,
    elevation: Vec<u8>,
    mask: Option<Vec<u8>>,
}

impl Builder {
    fn tile(&mut self, x: u32, y: u32, id: u64) -> Result<Option<TileOutput>> {
        let Some(mt) = self.mt.get(id)? else {
            return Ok(None);
        };
        if mt.sea {
            return Ok(None);
        }
        let tile = Rect::tile(x, y);
        let last_y = tile.y + TILE as i64 - 1;
        let px = grid::metres_per_pixel(tile.y).min(grid::metres_per_pixel(last_y));
        let pad = tile.pad(libm::ceil(FEATHER_M / px) as usize);
        let mut core = Vec::new();
        let mut weights = Vec::new();
        if let Some(mask) = self.coverage.raster(pad)? {
            core.reserve(PIXELS);
            for row in tile.y..=last_y {
                let start = pad.index(tile.x, row);
                core.extend_from_slice(&mask[start..start + TILE]);
            }
            let has_core = core.iter().any(|&v| v != 0);
            if has_core && !self.inventory.candidate(id) {
                return Err(format!(
                    "exact DTM coverage outside published candidate tile {Z}/{x}/{y}"
                )
                .into());
            }
            if has_core && core.iter().all(|&v| v != 0) {
                self.check.validate(id, x, y, &mt, &core, &[])?;
                return Ok(Some(TileOutput {
                    class: Class::D,
                    elevation: mt.bytes.clone(),
                    mask: None,
                }));
            }
            if mask.iter().any(|&v| v != 0) {
                let distances = terrain::edt(&mask, pad);
                weights.reserve(PIXELS);
                for row in tile.y..=last_y {
                    let start = pad.index(tile.x, row);
                    let px = grid::metres_per_pixel(row);
                    weights.extend(
                        distances[start..start + TILE]
                            .iter()
                            .map(|&d| terrain::feather(d, px)),
                    );
                }
                if weights.iter().all(|&w| w == 0.0) {
                    weights.clear();
                }
            }
        }
        self.check.validate(id, x, y, &mt, &core, &weights)?;

        let gate_pad = tile.pad(terrain::gate_radius(tile.y).max(terrain::gate_radius(last_y)));
        let gates = self
            .wc
            .shares(&mut self.rasters, gate_pad)?
            .map(|s| terrain::gates(&s, gate_pad, tile))
            .unwrap_or_default();
        let use_gate = |i: usize| {
            gates.get(i).copied().unwrap_or(0.0) > 0.0
                && weights.get(i).copied().unwrap_or(0.0) < 1.0
                && mt.ticks[i] != TERRARIUM_ZERO
        };
        let (mut base, mut halo_groups) = (Vec::new(), Vec::new());
        let mut start = 0;
        while start < TILE && !gates.is_empty() {
            let windows = Windows::at(tile.y + start as i64);
            let end = (start + 1..TILE)
                .find(|&row| Windows::at(tile.y + row as i64) != windows)
                .unwrap_or(TILE);
            if (start * TILE..end * TILE).any(use_gate) {
                halo_groups.push((start, end, windows));
            }
            start = end;
        }
        let halo = halo_groups
            .iter()
            .map(|(_, _, w)| w.halo())
            .max()
            .unwrap_or(0);
        let ctx = tile.pad(halo);
        let mut b0 = self.ged.ged_patch(&mut self.rasters, ctx)?;
        self.mt.fill_voids(ctx, &mut b0)?;
        for row in tile.y..=last_y {
            let start = ctx.index(tile.x, row);
            base.extend_from_slice(&b0[start..start + TILE]);
        }
        for (start, end, windows) in halo_groups {
            let core_rect = Rect {
                y: tile.y + start as i64,
                h: end - start,
                ..tile
            };
            let patch = core_rect.pad(windows.halo());
            let mut src = Vec::with_capacity(patch.w * patch.h);
            for row in patch.y..patch.y + patch.h as i64 {
                let i = ctx.index(patch.x, row);
                src.extend_from_slice(&b0[i..i + patch.w]);
            }
            let ground = windows.ground(&src, patch);
            for row in start..end {
                let offset = patch.index(tile.x, tile.y + row as i64);
                for col in 0..TILE {
                    let i = row * TILE + col;
                    if use_gate(i) {
                        base[i] = terrain::gated(base[i], ground[offset + col], gates[i]);
                    }
                }
            }
        }
        let partial = !weights.is_empty();
        let mut ticks = Vec::with_capacity(PIXELS);
        let mut steps = Vec::new();
        for i in 0..PIXELS {
            let m = mt.ticks[i];
            let w = weights.get(i).copied().unwrap_or(0.0);
            if m == TERRARIUM_ZERO || w == 1.0 {
                ticks.push(m);
            } else if w == 0.0 {
                ticks.push(formats::ticks(base[i])?);
            } else {
                let m = formats::metres(m);
                steps.push((f64::from(m) - f64::from(base[i])).abs());
                ticks.push(formats::ticks(terrain::p_blend(m, base[i], w as f32))?);
            }
        }
        let mask = if partial {
            self.seams.add(x, y, &mut steps);
            let quantized: Vec<_> = weights
                .into_iter()
                .map(|w| libm::rint(w * 255.0) as u8)
                .collect();
            Some(formats::mask_webp(&quantized)?)
        } else {
            None
        };
        let elevation = if ticks == mt.ticks {
            mt.bytes.clone()
        } else {
            formats::encode(&ticks)?
        };
        Ok(Some(TileOutput {
            class: if partial { Class::P } else { Class::G },
            elevation,
            mask,
        }))
    }
}

struct Release<'a> {
    dir: &'a Path,
    files: BTreeMap<String, String>,
    packs: BTreeSet<PackKey>,
}

impl Release<'_> {
    fn write(&mut self, name: String, bytes: &[u8]) -> Result<()> {
        let path = self.dir.join(&name);
        fs::create_dir_all(path.parent().unwrap())?;
        fs::write(path, bytes)?;
        self.files.insert(name, md5::digest(bytes)?);
        Ok(())
    }

    fn write_pack(&mut self, key: PackKey, tiles: &Tiles, mask: bool) -> Result<()> {
        if tiles.is_empty() {
            return Ok(());
        }
        let mut path = formats::pack_path(key);
        if mask {
            path = format!("mask/{path}");
        } else {
            self.packs.insert(key);
        }
        self.write(path, &formats::pack(key, tiles)?)
    }

    fn pyramid(&mut self) -> Result<()> {
        for z in (0..Z).rev() {
            let mut keys = BTreeMap::<u64, Vec<PackKey>>::new();
            let (k, child_k) = (z.min(K), (z + 1).min(K));
            let dz = z + 1 - child_k - (z - k);
            for &(child_z, x, y) in self
                .packs
                .range((z + 1, 0, 0)..=(z + 1, u32::MAX, u32::MAX))
            {
                keys.entry(archive::tile_id(z - k, x >> dz, y >> dz))
                    .or_default()
                    .push((child_z, x, y));
            }
            for (id, mut children) in keys {
                let (px, py) = archive::hilbert_xy(z - k, id - archive::zoom_start(z - k));
                children.sort_by_key(|&(_, x, y)| archive::tile_id(z + 1 - child_k, x, y));
                let mut output = BTreeMap::<usize, Vec<i32>>::new();
                // Four child packs at most. Decode only one tile at a time and retain
                // the small output pack of parent samples, never a zoom-wide raster.
                for key @ (_, x, y) in children {
                    let bytes = fs::read(self.dir.join(formats::pack_path(key)))?;
                    let tiles = formats::unpack(key, &bytes)?;
                    let side = 1 << child_k;
                    for (i, data) in tiles {
                        let tx = (x << child_k) + i as u32 % side;
                        let ty = (y << child_k) + i as u32 / side;
                        let parent = output
                            .entry(formats::slot(z, tx >> 1, ty >> 1))
                            .or_insert_with(|| vec![TERRARIUM_ZERO; PIXELS]);
                        formats::downsample(
                            &formats::decode(data)?,
                            parent,
                            (tx & 1) as usize,
                            (ty & 1) as usize,
                        );
                    }
                }
                let mut all = Tiles::new();
                for (i, pixels) in output {
                    if pixels.iter().any(|&v| v != TERRARIUM_ZERO) {
                        all.insert(i, formats::encode(&pixels)?);
                    }
                }
                self.write_pack((z, px, py), &all, false)?;
            }
        }
        Ok(())
    }
}

pub fn build(config: &Path, output: &Path) -> Result<()> {
    build_with_geometry_checks(config, output, true)
}

fn build_with_geometry_checks(config: &Path, output: &Path, strict: bool) -> Result<()> {
    let input = config
        .parent()
        .ok_or("configuration needs a parent directory")?;
    let mut conf: Config = serde_json::from_reader(BufReader::new(File::open(config)?))?;
    if conf.release.is_empty()
        || !conf
            .release
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
        || conf.release == "."
        || conf.release == ".."
        || conf.builder_commit.len() != 40
        || !conf.builder_commit.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Err("expected a release id and 40-digit builder commit".into());
    }
    if conf.gedtm30.version != GED_VERSION
        || conf.worldcover.iter().any(|c| c.version != WC_VERSION)
        || (strict && conf.worldcover.is_empty())
    {
        return Err("expected GEDTM30 v1.2 and WorldCover 2021-v200".into());
    }
    if conf.coverage_index.version != conf.mapterhorn.version
        || conf.elevation_sources.version != conf.mapterhorn.version
    {
        return Err("coverage index and registry must target the pinned Mapterhorn release".into());
    }
    conf.worldcover.sort_by(|a, b| a.id.cmp(&b.id));
    conf.polygons.sort_by(|a, b| a.id.cmp(&b.id));
    if conf.worldcover.windows(2).any(|p| p[0].id == p[1].id)
        || conf.polygons.windows(2).any(|p| p[0].id == p[1].id)
    {
        return Err("duplicate input source id".into());
    }

    let ged_id = conf.gedtm30.verify(input, true)?;
    let mt_id = conf.mapterhorn.verify(input, true)?;
    let index_id = conf.coverage_index.verify(input, false)?;
    let registry_id = conf.elevation_sources.verify(input, false)?;
    let reference_id = conf.glo_reference.verify(input, false)?;
    let ged = Cog::open(&input.join(&conf.gedtm30.path), 0)?;
    ged.assert_gedtm(strict)?;
    let mut worldcover_ids = Vec::new();
    let mut wc_cogs = Vec::new();
    for (i, source) in conf.worldcover.iter().enumerate() {
        worldcover_ids.push(source.verify(input, false)?);
        wc_cogs.push(Cog::open(&input.join(&source.path), i + 1)?);
    }
    let wc = WorldCover::new(wc_cogs)?;

    let registry_bytes = fs::read(input.join(&conf.elevation_sources.path))?;
    let mut registry = BTreeMap::new();
    for row in serde_json::from_slice::<Vec<Source>>(&registry_bytes)? {
        if row.id.is_empty() || registry.insert(row.id, row.kind).is_some() {
            return Err("invalid elevation source registry".into());
        }
    }
    if registry.get("glo30") != Some(&Kind::Dsm) {
        return Err("registry must identify glo30 as dsm".into());
    }
    let file = input.join(&conf.coverage_index.path);
    let inventory = Inventory::load(&mut Archive::open(&file)?, &registry)?;
    if conf
        .polygons
        .iter()
        .map(|p| &p.id)
        .ne(inventory.dtms.iter())
    {
        return Err(
            "supply exactly one polygon input for each national DTM in the coverage index".into(),
        );
    }
    let mut coverage = Coverage::default();
    let mut polygon_ids = Vec::new();
    for (i, source) in conf.polygons.iter().enumerate() {
        if source.tarball_md5.len() != 32
            || !source.tarball_md5.bytes().all(|b| b.is_ascii_hexdigit())
            || source.version.is_empty()
        {
            return Err(format!("missing source tarball binding for {}", source.id).into());
        }
        let path = input.join(&source.path);
        if source.export_md5 != md5::digest(File::open(&path)?)? {
            return Err(format!("coverage export MD5 mismatch for {}", source.id).into());
        }
        let gpkg_md5 = coverage.load(&path, u16::try_from(i + 1)?)?;
        polygon_ids.push(
            json!({"id": source.id, "version": source.version, "tarball_md5": source.tarball_md5,
            "coverage_gpkg_md5": gpkg_md5, "export_md5": source.export_md5}),
        );
    }
    let mut mt = Mt::open(&input.join(&conf.mapterhorn.path))?;
    let glo = Mt::open(&input.join(&conf.glo_reference.path))?;
    let z12 = archive::zoom_start(Z);
    let mut packs = BTreeSet::new();
    mt.archive.scan(z12, archive::zoom_start(Z + 1), |_, e| {
        let from = (e.id - z12) >> (2 * K);
        let to = (e.id + e.run - 1 - z12) >> (2 * K);
        packs.extend(from..=to);
        Ok(())
    })?;
    if packs.is_empty() {
        return Err("Mapterhorn planet has no z12 tiles".into());
    }
    let mut builder = Builder {
        mt,
        check: Check {
            glo,
            covered: vec![ValidationCount::default(); conf.polygons.len()],
        },
        ged,
        wc,
        rasters: Cache::default(),
        coverage,
        inventory,
        seams: SeamStats::default(),
    };
    fs::create_dir(output)?;
    let mut release = Release {
        dir: output,
        files: BTreeMap::new(),
        packs: BTreeSet::new(),
    };
    let mut classes = Classes::new();
    let mut class_totals = [1u64 << (2 * Z), 0, 0, 0];
    for pack in packs {
        let (px, py) = archive::hilbert_xy(Z - K, pack);
        let key = (Z, px, py);
        let (mut elevation, mut masks) = (Tiles::new(), Tiles::new());
        for d in pack << (2 * K)..(pack + 1) << (2 * K) {
            let (x, y) = archive::hilbert_xy(Z, d);
            if let Some(out) = builder.tile(x, y, z12 + d)? {
                class_totals[0] -= 1;
                class_totals[out.class as usize] += 1;
                classes.set(x, y, out.class);
                let i = formats::slot(Z, x, y);
                elevation.insert(i, out.elevation);
                if let Some(mask) = out.mask {
                    masks.insert(i, mask);
                }
            }
        }
        release.write_pack(key, &elevation, false)?;
        release.write_pack(key, &masks, true)?;
    }
    let mut validation = BTreeMap::new();
    for (source, count) in conf.polygons.iter().zip(builder.check.covered) {
        if count.compared != 0 && count.different * 100 < count.compared * GLO_MIN_D_DIFFERENT_PCT {
            return Err(format!("coverage source {} is indistinguishable from GLO-30: {} of {} covered non-sea pixels differ by more than {GLO_ERROR_M} m",
                source.id, count.different, count.compared).into());
        }
        validation.insert(&source.id, count);
    }
    release.pyramid()?;
    release.write(
        "index.bin".into(),
        &formats::index(release.packs.iter().copied()),
    )?;
    let class_bytes = classes.encode();
    release.write("class12.bin".into(), &class_bytes)?;
    let recipe = recipe();
    let recipe_id = format!("{:x}", Sha256::digest(serde_json::to_vec(&recipe)?));
    let manifest = json!({
        "release": conf.release, "builder_commit": conf.builder_commit, "recipe_id": recipe_id, "recipe": recipe,
        "gedtm30": ged_id, "mapterhorn": mt_id, "coverage_index": index_id, "elevation_sources": registry_id,
        "elevation_sources_sha256": format!("{:x}", Sha256::digest(registry_bytes)),
        "worldcover_version": WC_VERSION, "worldcover": worldcover_ids, "source_tarballs": polygon_ids,
        "glo_reference": reference_id, "class12_sha256": format!("{:x}", Sha256::digest(&class_bytes)),
        "files": release.files, "stats": {
            "class12": {"sea_or_none": class_totals[0], "G": class_totals[1], "D": class_totals[2], "P": class_totals[3]},
            "validation": validation, "seams": {"tiles_measured": builder.seams.tiles, "over_target": builder.seams.over_target,
                "worst": builder.seams.worst}
        }
    });
    let mut bytes = serde_json::to_vec_pretty(&manifest)?;
    bytes.push(b'\n');
    fs::write(output.join("manifest.json.tmp"), bytes)?;
    fs::rename(
        output.join("manifest.json.tmp"),
        output.join("manifest.json"),
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::archive::fixture as pmt;
    use crate::cog::fixture::{self as tiff, Pixels};
    use image_webp::{ColorType, WebPDecoder, WebPEncoder};
    use std::io::Cursor;

    fn wkb_polygon(out: &mut Vec<u8>, anchor: Rect, rectangles: &[[i64; 4]]) {
        out.extend([1, 3, 0, 0, 0]);
        out.extend_from_slice(&(rectangles.len() as u32).to_le_bytes());
        for &[l, t, r, b] in rectangles {
            out.extend_from_slice(&5u32.to_le_bytes());
            for (x, y) in [(l, t), (r, t), (r, b), (l, b), (l, t)] {
                out.extend_from_slice(&grid::lon((anchor.x + x) as f64).to_le_bytes());
                out.extend_from_slice(&grid::lat((anchor.y + y) as f64).to_le_bytes());
            }
        }
    }

    fn rectangle_mask(buffer: &mut [i32], value: i32, [l, t, r, b]: [usize; 4]) {
        for row in t..b {
            buffer[row * TILE + l..row * TILE + r].fill(value);
        }
    }

    fn input(root: &Path, name: &str, version: &str) -> Value {
        let md5 = md5::digest(File::open(root.join(name)).unwrap()).unwrap();
        json!({ "id": name, "version": version, "path": name, "md5": md5, "etag": "fixture-1" })
    }

    fn make_fixture(root: &Path) -> Result<(Vec<u8>, Vec<u8>)> {
        let xy = 2048;
        let anchor = Rect::tile(xy, xy);
        let global_tick = formats::ticks(40.0)?;
        let dtm_tick = formats::ticks(50.0)?;
        let glo = formats::encode(&vec![global_tick; PIXELS])?;
        let sea = formats::encode(&vec![TERRARIUM_ZERO; PIXELS])?;
        let mut d_tile = Vec::new();
        let mut encode = WebPEncoder::new(&mut d_tile);
        encode.set_exif_metadata(b"synthetic byte-copy marker".to_vec());
        encode.encode(
            &[128, 50, 0].repeat(PIXELS),
            TILE as u32,
            TILE as u32,
            ColorType::Rgb8,
        )?;
        let start = archive::tile_id(Z - K, xy >> K, xy >> K) - archive::zoom_start(Z - K);
        let first = archive::zoom_start(Z) + (start << (2 * K));
        let mut raw = Vec::new();
        let mut reference = Vec::new();
        let mut buffered = Vec::new();
        for id in first..first + 64 {
            let (x, y) = archive::hilbert_xy(Z, id - archive::zoom_start(Z));
            let bytes = match (x - xy, y - xy) {
                (0, 0) => {
                    let mut ticks = vec![global_tick; PIXELS];
                    rectangle_mask(&mut ticks, dtm_tick, [120, 100, 240, 300]);
                    rectangle_mask(&mut ticks, global_tick, [140, 120, 160, 140]);
                    ticks[0] = TERRARIUM_ZERO;
                    formats::encode(&ticks)?
                }
                (1, 0) => d_tile.clone(),
                (6, 0) => sea.clone(),
                _ => glo.clone(),
            };
            raw.push((id, 1, bytes));
            reference.push((id, 1, glo.clone()));
            let ids = if (x - xy <= 2) && (y - xy <= 1) {
                br#"{"fixture-dtm":{},"glo30":{}}"#.as_slice()
            } else {
                br#"{"glo30":{}}"#.as_slice()
            };
            buffered.push((id, 1, ids.to_vec()));
        }
        pmt::write(&root.join("mt.pmtiles"), 4, raw)?;
        pmt::write(&root.join("glo.pmtiles"), 4, reference)?;
        pmt::write(&root.join("coverage-index.pmtiles"), 0, buffered)?;
        fs::write(
            root.join("sources.json"),
            br#"[{"id":"fixture-dtm","type":"dtm"},{"id":"glo30","type":"dsm"}]"#,
        )?;

        let mut wkb = vec![1, 6, 0, 0, 0, 2, 0, 0, 0];
        wkb_polygon(
            &mut wkb,
            anchor,
            &[[120, 100, 240, 300], [140, 120, 160, 140]],
        );
        wkb_polygon(&mut wkb, anchor, &[[512, -20, 1024, 512]]);
        let mut export = b"DPC1".to_vec();
        export.extend_from_slice(&4326u32.to_le_bytes());
        export.extend_from_slice(&[1; 16]);
        export.extend_from_slice(&(wkb.len() as u32).to_le_bytes());
        export.extend(wkb);
        export.extend_from_slice(&[0; 4]);
        fs::write(root.join("coverage.dpc"), &export)?;

        let gw = 2500;
        let gh = 480;
        let geo = (
            (grid::lon(anchor.x as f64) / cog::GED_CELL).floor() * cog::GED_CELL,
            10.0 * cog::GED_CELL,
            cog::GED_CELL,
        );
        let mut geological = vec![-4.0; gw * gh];
        // A small bump well inside a built-up patch. Its morphology should remove
        // all the excess on the flat negative background, with or without town names.
        let bump_y = ((geo.1 - grid::lat((anchor.y + 250) as f64)) / geo.2).floor() as usize;
        for tile in [3, 4] {
            let bump_x = ((grid::lon((anchor.x + tile * TILE as i64 + 256) as f64) - geo.0) / geo.2)
                .floor() as usize;
            for j in bump_y - 3..=bump_y + 3 {
                geological[j * gw + bump_x - 3..j * gw + bump_x + 4].fill(16.0);
            }
        }
        tiff::write(
            &root.join("ged.tif"),
            (gw, gh),
            geo,
            Pixels::Float(geological),
            true,
        );

        let wc_geo = (
            (grid::lon((anchor.x + 3 * TILE as i64 + 180) as f64) / cog::WC_CELL).floor()
                * cog::WC_CELL,
            (grid::lat((anchor.y + 180) as f64) / cog::WC_CELL).ceil() * cog::WC_CELL,
            cog::WC_CELL,
        );
        let (cw, ch) = (320, 320);
        tiff::write(
            &root.join("wc.tif"),
            (cw, ch),
            wc_geo,
            Pixels::Byte(vec![50; cw * ch]),
            false,
        );
        let config = json!({
            "release": "synthetic-v1", "builder_commit": "0011223344556677889900112233445566778899",
            "gedtm30": input(root, "ged.tif", GED_VERSION), "mapterhorn": input(root, "mt.pmtiles", "fixture-v1"),
            "coverage_index": input(root, "coverage-index.pmtiles", "fixture-v1"),
            "elevation_sources": input(root, "sources.json", "fixture-v1"),
            "worldcover": [input(root, "wc.tif", WC_VERSION)],
            "glo_reference": input(root, "glo.pmtiles", "fixture-v1"),
            "polygons": [{"id":"fixture-dtm", "version":"fixture-v1", "path":"coverage.dpc",
                "tarball_md5":"000102030405060708090a0b0c0d0e0f", "export_md5":md5::digest(&export[..])?}]
        });
        fs::write(root.join("inputs.json"), serde_json::to_vec(&config)?)?;
        Ok((d_tile, glo))
    }

    #[test]
    fn synthetic_64_tile_release_is_reproducible_and_matches_goldens() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        let (d_bytes, fallback_bytes) = make_fixture(root)?;
        let first = root.join("first");
        let second = root.join("second");
        let config = root.join("inputs.json");
        build_with_geometry_checks(&config, &first, false)?;
        build_with_geometry_checks(&config, &second, false)?;
        let manifest_bytes = fs::read(first.join("manifest.json"))?;
        assert_eq!(manifest_bytes, fs::read(second.join("manifest.json"))?);
        let manifest: Value = serde_json::from_slice(&manifest_bytes)?;
        let files = manifest["files"].as_object().unwrap();
        for (name, hash) in files {
            let b = fs::read(first.join(name))?;
            assert_eq!(b, fs::read(second.join(name))?, "{name}");
            assert_eq!(md5::digest(b.as_slice())?, hash.as_str().unwrap(), "{name}");
        }
        assert!(files.contains_key("0/0/0.bngp"));
        assert!(files.contains_key("11/128/128.bngp"));
        assert_eq!(manifest["stats"]["class12"]["G"], 57);
        assert_eq!(manifest["stats"]["class12"]["D"], 1);
        assert_eq!(manifest["stats"]["class12"]["P"], 5);

        let key = (Z, 256, 256);
        let bytes = fs::read(first.join(formats::pack_path(key)))?;
        let tiles = formats::unpack(key, &bytes)?;
        let mask_bytes = fs::read(first.join("mask").join(formats::pack_path(key)))?;
        let masks = formats::unpack(key, &mask_bytes)?;
        let classes = Classes::decode(&fs::read(first.join("class12.bin"))?)?;
        assert_eq!(classes.get(2048, 2048), Class::P);
        assert_eq!(classes.get(2049, 2048), Class::D);
        assert_eq!(classes.get(2050, 2048), Class::P);
        assert_eq!(classes.get(2051, 2048), Class::G);
        assert_eq!(classes.get(2054, 2048), Class::Sea);
        assert_eq!(tiles[&1], d_bytes);
        assert_eq!(tiles[&63], fallback_bytes);
        assert!(!tiles.contains_key(&6) && !masks.contains_key(&1) && !masks.contains_key(&3));

        let p = formats::decode(tiles[&0])?;
        let cell = |x, y| formats::metres(p[y * TILE + x]);
        assert_eq!(cell(0, 0), 0.0);
        assert_eq!(cell(200, 200), 50.0);
        assert_eq!(cell(150, 130), -4.0);
        assert_eq!(cell(30, 30), -4.0);
        assert!(cell(119, 200) > 35.0 && cell(119, 200) < 40.0);
        let mut mask = WebPDecoder::new(Cursor::new(masks[&0]))?;
        let mut rgb = vec![0; mask.output_buffer_size().unwrap()];
        mask.read_image(&mut rgb)?;
        assert_eq!(&rgb[(200 * TILE + 200) * 3..][..3], &[255, 255, 255]);
        assert_eq!(&rgb[(130 * TILE + 150) * 3..][..3], &[0, 0, 0]);
        assert_eq!(&rgb[(200 * TILE + 119) * 3..][..3], &[244, 244, 244]);
        let gated = formats::decode(tiles[&3])?;
        assert_eq!(formats::metres(gated[250 * TILE + 256]), -4.0);
        let ungated = formats::decode(tiles[&4])?;
        assert_eq!(formats::metres(ungated[250 * TILE + 256]), 16.0);

        for (name, expected_md5) in [
            ("12/256/256.bngp", "fa247d07b1a3968bca5ff99d02edcb6a"),
            ("mask/12/256/256.bngp", "f3d69d0a139db5de3e0adc3acfb62c2b"),
            ("11/128/128.bngp", "2b518056ca7d0e74909a606012cc6be3"),
            ("0/0/0.bngp", "f6c2d784a82dc14181e924cdaf2c9bc4"),
            ("index.bin", "1045e8c283da4c1e85a0146eb29b1c88"),
            ("class12.bin", "2e0d140c07ad5df716480c6c20e54ff4"),
        ] {
            assert_eq!(manifest["files"][name], expected_md5, "{name}");
        }
        assert_eq!(
            md5::digest(manifest_bytes.as_slice())?,
            "0b23e1f9f9afba05a2114b003206efd3"
        );
        Ok(())
    }
}
