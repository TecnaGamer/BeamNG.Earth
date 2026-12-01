use crate::archive::{self, Archive};
use crate::cog::{self, Cache, Cog, WorldCover};
use crate::coverage::{self, Coverage, Inventory, Kind};
use crate::formats::{self, Class, Classes, PackKey, Tiles, K, TERRARIUM_ZERO};
use crate::grid::{self, Rect, TILE, Z};
use crate::terrain::{self, Windows, FEATHER_M};
use crate::{md5, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fs::{self, File};
use std::io::{self, BufReader, Write};
use std::path::{Path, PathBuf};
use std::sync::{mpsc::sync_channel, Arc};

const PIXELS: usize = TILE * TILE;
const GED_VERSION: &str = "1.2";
const WC_VERSION: &str = "2021-v200";
const GLO_ERROR_M: f64 = 1.0;
const GLO_MIN_G_PIXELS: u64 = 1_000;
const GLO_MAX_G_DIFFERENT_PCT: u64 = 5;
const GLO_MIN_D_DIFFERENT_PCT: u64 = 5;
const SKIPPED_NON_GLO_LIMIT: usize = 1024;
const SKIPPED_NON_GLO_FILE: &str = "skipped_non_glo_tiles.json";
const WORST_SEAMS: usize = 32;
const SEAM_TARGET_PCT: f64 = 2.0;
const GIT_HEAD: &str = env!("DEMPACK_GIT_HEAD");
const GIT_DIRTY: bool = matches!(env!("DEMPACK_GIT_DIRTY").as_bytes(), b"true");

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
    #[serde(default)]
    builder_dirty: bool,
    open_ground: bool,
    gedtm30: Input,
    mapterhorn: Input,
    coverage_index: Input,
    elevation_sources: Input,
    worldcover: Vec<Input>,
    worldcover_expected_tiles: Vec<String>,
    #[serde(default)]
    worldcover_ocean_only_tiles: Vec<String>,
    polygons: Vec<PolygonInput>,
    glo_reference: Input,
}

#[derive(Deserialize)]
struct Source {
    id: String,
    #[serde(rename = "type")]
    kind: Kind,
}

fn recipe(open_ground: bool) -> Value {
    json!({
        "schema": 2,
        "zoom": Z, "tile_pixels": TILE, "pack_k": K,
        "earth_radius_m": grid::RADIUS, "grid": "EPSG:3857 XYZ pixel-centres", "vertical_datum": "EGM2008",
        "gedtm30": {"version": GED_VERSION, "origin": cog::GED_ORIGIN, "dimensions": cog::GED_SIZE,
            "angular_pixel_degrees": cog::GED_CELL, "metadata_scale": cog::GED_SCALE_TAG, "sample_scale": 1.0,
            "valid_metres": cog::GED_RANGE, "sampling": "f64 bilinear NW NE SW SE; renormalize partial weights with at least two valid positive-weight corners, otherwise fall back to Mapterhorn",
            "min_valid_corners_for_renormalization": cog::GED_MIN_VALID_CORNERS,
            "coastal_fallback_count": "sea pixels requiring fallback in sampled land-bearing z12 tiles, excluding the halo",
            "longitude": "360-degree periodic; one canonical copy of duplicate dateline columns"},
        "worldcover": {"version": WC_VERSION, "angular_pixel_degrees": cog::WC_CELL,
            "built_class": cog::WC_BUILT, "open_classes": cog::WC_OPEN, "tree_class": cog::WC_TREE,
            "nodata": cog::WC_NODATA, "prefix_denominator": terrain::SHARE_DENOM,
            "share": "per-pixel fraction of valid source centres; zero for no valid centres",
            "gate": "smoothstep", "low": terrain::GATE_LOW, "high": terrain::GATE_HIGH,
            "window_m": terrain::WINDOW_M, "window": "2 * round_ties_even(200 / row_metres_per_pixel) + 1"},
        "glo_open_ground": {"enabled": open_ground, "window_m": terrain::WINDOW_M,
            "open_share_edges": [terrain::OPEN_LOW, terrain::OPEN_HIGH],
            "tree_plus_built_share_edges": [terrain::TREE_BUILT_LOW, terrain::TREE_BUILT_HIGH],
            "weight": "smoothstep(open_share) * (1 - smoothstep(tree_plus_built_share)) * eligibility taper; round_ties_even(255*w)",
            "blend": "after built-up gate and before feather; byte / 255 in separate f32 products and add, with exact endpoints",
            "eligibility": "non-sea outside the DTM core with published feather weight below 255, valid GEDTM30 and glo30 as the only listed non-DTM source; use raw Mapterhorn GLO",
            "eligibility_taper_m": FEATHER_M,
            "eligibility_taper": "smoothstep of distance to an ineligible pixel centre, using the integer squared Euclidean transform and per-row metre scale"},
        "dsmground": {"window_m": terrain::WINDOW_M, "threshold_m": terrain::THRESHOLD_M, "slope_k": terrain::SLOPE_K,
            "max_cut_m": terrain::MAX_CUT_M, "relief_m": terrain::RELIEF_M, "relief_open_m": terrain::RELIEF_OPEN_M,
            "relief_hills_m": terrain::HILLS_M, "relief_flat_m": terrain::FLAT_M,
            "terrain_cut_lo_m": terrain::CUT_LO, "terrain_cut_hi_m": terrain::CUT_HI,
            "scale": "per output row; complete finite-support halo; extend raster edge only at Mercator latitude limit"},
        "coverage": {"subpixels": coverage::SUBPIXEL, "rule": "half-open pixel centres; union of dtm polygons",
            "feather_side": "base", "feather_m": FEATHER_M, "distance": "integer squared centre-to-centre Euclidean",
            "weight": "1-smoothstep(distance_m/feather_m); core=1; round_ties_even(255*w) in masks",
            "blend": "mask byte / 255 in separate f32 products and add; 0 is exact base; 255 is exact Mapterhorn; D tile payload copied"},
        "glo_validation": {"reference": "independent z12 cubic-spline GLO-30", "threshold_m": GLO_ERROR_M,
            "g_min_compared_pixels_per_tile": GLO_MIN_G_PIXELS,
            "g_max_percent_differing_per_tile": GLO_MAX_G_DIFFERENT_PCT,
            "d_min_percent_differing_per_source": GLO_MIN_D_DIFFERENT_PCT,
            "skip": "land-bearing tiles listing any non-glo30 source of type dsm or mixed",
            "g_samples": "non-sea, zero published feather weight"},
        "seam": {"target_percent": SEAM_TARGET_PCT, "worst_tile_count": WORST_SEAMS,
            "metric": "nearest-rank p95 of abs(MT-base)/150m in the band, in percent"},
        "sea": "exact Mapterhorn zero preserved at z12; absent and all-zero source tiles implicit sea. If a Mapterhorn land pixel rounds to zero, emit one tick in the sign of the unrounded f32 result; exactly zero emits a positive tick.",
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

#[derive(Clone, Copy, Default, Deserialize, Serialize)]
struct ValidationCount {
    compared: u64,
    different: u64,
}

impl ValidationCount {
    fn add(&mut self, other: Self) {
        self.compared += other.compared;
        self.different += other.different;
    }
}

#[derive(Default, Deserialize, Serialize)]
struct Validation {
    global: ValidationCount,
    small_g_tiles: u64,
    failed_g_tiles: Vec<([u32; 2], ValidationCount)>,
    skipped_non_glo_tiles: u64,
    missing_reference_tiles: Vec<[u32; 2]>,
    unreadable_reference_tiles: Vec<([u32; 2], String)>,
    covered: BTreeMap<u16, ValidationCount>,
}

impl Validation {
    fn add(&mut self, other: Self) {
        self.global.add(other.global);
        self.small_g_tiles += other.small_g_tiles;
        self.failed_g_tiles.extend(other.failed_g_tiles);
        self.skipped_non_glo_tiles += other.skipped_non_glo_tiles;
        self.missing_reference_tiles
            .extend(other.missing_reference_tiles);
        self.unreadable_reference_tiles
            .extend(other.unreadable_reference_tiles);
        for (source, count) in other.covered {
            self.covered.entry(source).or_default().add(count);
        }
    }

    fn check(&mut self, glo: &mut Mt, id: u64, xy: [u32; 2], mt: &MtTile, footprint: &Footprint) {
        let sample = |i| {
            mt.ticks[i] != TERRARIUM_ZERO && (footprint.source(i) != 0 || footprint.weight(i) == 0)
        };
        if !(0..PIXELS).any(sample) {
            return;
        }
        let other = match glo.get(id) {
            Ok(Some(other)) => other,
            Ok(None) => {
                self.missing_reference_tiles.push(xy);
                return;
            }
            Err(error) => {
                self.unreadable_reference_tiles
                    .push((xy, error.to_string()));
                return;
            }
        };
        let mut global = ValidationCount::default();
        for i in (0..PIXELS).filter(|&i| sample(i)) {
            let source = footprint.source(i);
            let difference = (mt.ticks[i] - other.ticks[i]).abs();
            let different =
                f64::from(difference) > GLO_ERROR_M * f64::from(formats::TERRARIUM_SCALE);
            let count = if source == 0 {
                &mut global
            } else {
                self.covered.entry(source).or_default()
            };
            count.compared += 1;
            count.different += u64::from(different);
        }
        self.global.add(global);
        if global.compared >= GLO_MIN_G_PIXELS {
            if global.different * 100 > global.compared * GLO_MAX_G_DIFFERENT_PCT {
                self.failed_g_tiles.push((xy, global));
            }
        } else if global.compared != 0 {
            self.small_g_tiles += 1;
        }
    }

    fn report(&self, polygons: &[PolygonInput]) -> (Value, bool) {
        let mut covered = BTreeMap::new();
        let mut failed_sources = Vec::new();
        for (i, source) in polygons.iter().enumerate() {
            let count = self
                .covered
                .get(&((i + 1) as u16))
                .copied()
                .unwrap_or_default();
            if count.compared != 0
                && count.different * 100 < count.compared * GLO_MIN_D_DIFFERENT_PCT
            {
                failed_sources.push(&source.id);
            }
            covered.insert(&source.id, count);
        }
        let passed = failed_sources.is_empty()
            && self.failed_g_tiles.is_empty()
            && self.missing_reference_tiles.is_empty()
            && self.unreadable_reference_tiles.is_empty();
        (
            json!({
                "global": self.global, "small_g_tiles": self.small_g_tiles,
                "failed_g_tiles": self.failed_g_tiles, "skipped_non_glo_tiles": self.skipped_non_glo_tiles,
                "missing_reference_tiles": self.missing_reference_tiles, "covered": covered,
                "unreadable_reference_tiles": self.unreadable_reference_tiles,
                "failed_sources": failed_sources, "passed": passed
            }),
            passed,
        )
    }
}

struct Footprint {
    class: Class,
    core: Vec<u16>,
    weights: Vec<u8>,
}

impl Footprint {
    fn source(&self, i: usize) -> u16 {
        self.core.get(i).copied().unwrap_or(0)
    }

    fn weight(&self, i: usize) -> u8 {
        self.weights.get(i).copied().unwrap_or(0)
    }
}

#[derive(Clone, Copy, Deserialize, Serialize)]
struct Seam {
    x: u32,
    y: u32,
    p95_step_m: f64,
    p95_added_grade_percent: f64,
}

#[derive(Default, Deserialize, Serialize)]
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
        self.sort_worst();
    }

    fn merge(&mut self, other: Self) {
        self.tiles += other.tiles;
        self.over_target += other.over_target;
        self.worst.extend(other.worst);
        self.sort_worst();
    }

    fn sort_worst(&mut self) {
        self.worst.sort_by(|a, b| {
            b.p95_step_m
                .total_cmp(&a.p95_step_m)
                .then_with(|| (a.y, a.x).cmp(&(b.y, b.x)))
        });
        self.worst.truncate(WORST_SEAMS);
    }
}

struct Inputs {
    conf: Config,
    identity: Value,
    mt_path: PathBuf,
    glo_path: PathBuf,
    coverage: Coverage,
    inventory: Inventory,
    packs: Vec<u64>,
}

impl Inputs {
    fn footprint(&self, x: u32, y: u32, id: u64) -> Result<Footprint> {
        let tile = Rect::tile(x, y);
        let last_y = tile.y + TILE as i64 - 1;
        let pad = terrain::feather_pad(tile);
        let mut footprint = Footprint {
            class: Class::G,
            core: Vec::new(),
            weights: Vec::new(),
        };
        if let Some(mask) = self.coverage.raster(pad)? {
            if !mask.iter().any(|&v| v != 0) {
                return Ok(footprint);
            }
            footprint.core.reserve(PIXELS);
            for row in tile.y..=last_y {
                let start = pad.index(tile.x, row);
                footprint.core.extend_from_slice(&mask[start..start + TILE]);
            }
            let has_core = footprint.core.iter().any(|&v| v != 0);
            if has_core && !self.inventory.candidate(id) {
                return Err(format!(
                    "exact DTM coverage outside published candidate tile {Z}/{x}/{y}"
                )
                .into());
            }
            if has_core && footprint.core.iter().all(|&v| v != 0) {
                footprint.class = Class::D;
            } else {
                let distances = terrain::edt(&mask, pad);
                footprint.weights.reserve(PIXELS);
                for row in tile.y..=last_y {
                    let start = pad.index(tile.x, row);
                    let px = grid::metres_per_pixel(row);
                    footprint.weights.extend(
                        distances[start..start + TILE]
                            .iter()
                            .map(|&d| terrain::quantize_weight(terrain::feather(d, px))),
                    );
                }
                if footprint.weights.iter().any(|&q| q != 0) {
                    footprint.class = Class::P;
                } else {
                    footprint.weights.clear();
                }
            }
        }
        Ok(footprint)
    }

    fn open_eligibility_distances(&self, pad: Rect) -> Option<Vec<i64>> {
        let side = TILE as i64;
        let mut ineligible = None;
        for ty in pad.y / side..=(pad.y + pad.h as i64 - 1) / side {
            for tx in pad.x.div_euclid(side)..=(pad.x + pad.w as i64 - 1).div_euclid(side) {
                let x = tx.rem_euclid(grid::TILES as i64) as u32;
                if self.inventory.glo(archive::tile_id(Z, x, ty as u32)) {
                    continue;
                }
                let mask = ineligible.get_or_insert_with(|| vec![0; pad.w * pad.h]);
                let left = pad.x.max(tx * side);
                let right = (pad.x + pad.w as i64).min((tx + 1) * side);
                let top = pad.y.max(ty * side);
                let bottom = (pad.y + pad.h as i64).min((ty + 1) * side);
                for row in top..bottom {
                    let start = pad.index(left, row);
                    mask[start..start + (right - left) as usize].fill(1);
                }
            }
        }
        ineligible.map(|mask| terrain::edt(&mask, pad))
    }

    fn inspect(
        &self,
        mt: &mut Mt,
        glo: &mut Mt,
        x: u32,
        y: u32,
        id: u64,
        validation: &mut Validation,
    ) -> Result<Option<(Arc<MtTile>, Footprint)>> {
        let Some(mt) = mt.get(id)? else {
            return Ok(None);
        };
        if mt.sea {
            return Ok(None);
        }
        let footprint = self.footprint(x, y, id)?;
        if self.inventory.other(id) {
            validation.skipped_non_glo_tiles += 1;
        } else {
            validation.check(glo, id, [x, y], &mt, &footprint);
        }
        Ok(Some((mt, footprint)))
    }
}

struct Worker<'a> {
    inputs: &'a Inputs,
    mt: Mt,
    glo: Mt,
    ged: &'a Cog,
    wc: &'a WorldCover,
    rasters: Cache,
}

struct TileOutput {
    elevation: Vec<u8>,
    mask: Option<Vec<u8>>,
}

fn land_ticks(m: i32, base: f32, weight: u8) -> Result<i32> {
    if m == TERRARIUM_ZERO || weight == u8::MAX {
        return Ok(m);
    }
    let blended = terrain::blend(formats::metres(m), base, weight);
    let ticks = formats::ticks(blended)?;
    Ok(if ticks == TERRARIUM_ZERO {
        TERRARIUM_ZERO + if blended < 0.0 { -1 } else { 1 }
    } else {
        ticks
    })
}

impl Worker<'_> {
    fn tile(
        &mut self,
        [x, y]: [u32; 2],
        id: u64,
        mt: &MtTile,
        footprint: &Footprint,
        stats: &mut PackStats,
    ) -> Result<TileOutput> {
        if footprint.class == Class::D {
            return Ok(TileOutput {
                elevation: mt.bytes.clone(),
                mask: None,
            });
        }
        let tile = Rect::tile(x, y);
        let last_y = tile.y + TILE as i64 - 1;
        let use_open = self.inputs.conf.open_ground && self.inputs.inventory.glo(id);
        let gate_pad = tile.pad(terrain::gate_radius(tile.y).max(terrain::gate_radius(last_y)));
        let gates = self
            .wc
            .shares(&mut self.rasters, gate_pad)?
            .map(|s| terrain::gates(&s, gate_pad, tile, use_open))
            .unwrap_or_default();
        let use_gate = |i: usize| {
            gates.get(i).is_some_and(|gate| gate.built > 0.0)
                && footprint.weight(i) < u8::MAX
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
        let mut fallback = Vec::with_capacity(PIXELS);
        for row in tile.y..=last_y {
            let start = ctx.index(tile.x, row);
            fallback.extend(b0[start..start + TILE].iter().map(|v| v.is_nan()));
        }
        stats.coastal_fallback_pixels += fallback
            .iter()
            .zip(&mt.ticks)
            .filter(|&(missing, m)| *missing && *m == TERRARIUM_ZERO)
            .count() as u64;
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
                        base[i] = terrain::gated(base[i], ground[offset + col], gates[i].built);
                    }
                }
            }
        }
        if use_open && gates.iter().any(|gate| gate.open > 0.0) {
            let pad = terrain::feather_pad(tile);
            let distances = self.inputs.open_eligibility_distances(pad);
            for (row, row_gates) in gates.chunks_exact(TILE).enumerate() {
                let y = tile.y + row as i64;
                let px = grid::metres_per_pixel(y);
                let start = pad.index(tile.x, y);
                for (col, gate) in row_gates.iter().enumerate() {
                    let i = row * TILE + col;
                    if gate.open > 0.0
                        && !fallback[i]
                        && mt.ticks[i] != TERRARIUM_ZERO
                        && footprint.source(i) == 0
                        && footprint.weight(i) < u8::MAX
                    {
                        let taper = distances
                            .as_ref()
                            .map_or(1.0, |d| 1.0 - terrain::feather(d[start + col], px));
                        let weight = terrain::quantize_weight(gate.open * taper);
                        base[i] = terrain::blend(formats::metres(mt.ticks[i]), base[i], weight);
                    }
                }
            }
        }
        let mut ticks = Vec::with_capacity(PIXELS);
        let mut steps = Vec::new();
        for i in 0..PIXELS {
            let m = mt.ticks[i];
            let q = footprint.weight(i);
            if m != TERRARIUM_ZERO && q != 0 && q != u8::MAX {
                steps.push((f64::from(formats::metres(m)) - f64::from(base[i])).abs());
            }
            ticks.push(land_ticks(m, base[i], q)?);
        }
        let mask = if footprint.class == Class::P {
            stats.seams.add(x, y, &mut steps);
            Some(formats::mask_webp(&footprint.weights)?)
        } else {
            None
        };
        let elevation = if ticks == mt.ticks {
            mt.bytes.clone()
        } else {
            formats::encode(&ticks)?
        };
        Ok(TileOutput { elevation, mask })
    }

    fn pack(&mut self, pack: u64) -> Result<(Tiles, Tiles, PackStats)> {
        let mut stats = PackStats::default();
        let (mut elevation, mut masks) = (Tiles::new(), Tiles::new());
        for (x, y, id) in pack_tiles(pack) {
            if let Some((mt, footprint)) =
                self.inputs
                    .inspect(&mut self.mt, &mut self.glo, x, y, id, &mut stats.validation)?
            {
                let out = self.tile([x, y], id, &mt, &footprint, &mut stats)?;
                let i = formats::slot(Z, x, y);
                stats.classes.push((i, footprint.class));
                elevation.insert(i, out.elevation);
                if let Some(mask) = out.mask {
                    masks.insert(i, mask);
                }
            }
        }
        Ok((elevation, masks, stats))
    }
}

fn pack_tiles(pack: u64) -> impl Iterator<Item = (u32, u32, u64)> {
    (pack << (2 * K)..(pack + 1) << (2 * K)).map(|d| {
        let (x, y) = archive::hilbert_xy(Z, d);
        (x, y, archive::zoom_start(Z) + d)
    })
}

fn pack_key(pack: u64) -> PackKey {
    let (x, y) = archive::hilbert_xy(Z - K, pack);
    (Z, x, y)
}

#[derive(Default, Deserialize, Serialize)]
struct PackStats {
    classes: Vec<(usize, Class)>,
    coastal_fallback_pixels: u64,
    seams: SeamStats,
    validation: Validation,
}

#[derive(Deserialize, Serialize)]
struct SavedPack {
    elevation: Option<String>,
    mask: Option<String>,
    stats: PackStats,
}

fn atomic_write(dir: &Path, path: &Path, bytes: &[u8], durable: bool) -> Result<()> {
    let parent = path.parent().unwrap();
    let temp = dir
        .join(".progress/tmp")
        .join(path.strip_prefix(dir)?)
        .with_extension("tmp");
    fs::create_dir_all(temp.parent().unwrap())?;
    fs::create_dir_all(parent)?;
    let mut file = File::create(&temp)?;
    file.write_all(bytes)?;
    if durable {
        file.sync_all()?;
    }
    fs::rename(&temp, path)?;
    // On macOS, File::sync_all uses F_FULLFSYNC, which is for regular files.
    #[cfg(target_os = "linux")]
    if durable {
        File::open(parent)?.sync_all()?;
    }
    Ok(())
}

fn json_file<T: serde::de::DeserializeOwned>(
    path: &Path,
    rebuild_invalid: bool,
) -> Result<Option<T>> {
    match File::open(path) {
        Ok(file) => match serde_json::from_reader(BufReader::new(file)) {
            Ok(value) => Ok(Some(value)),
            Err(e) if rebuild_invalid && !e.is_io() => Ok(None),
            Err(e) => Err(e.into()),
        },
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}

fn pack_names(key: PackKey) -> (String, String) {
    let elevation = formats::pack_path(key);
    let mask = format!("mask/{elevation}");
    (elevation, mask)
}

struct Release<'a> {
    dir: &'a Path,
    files: BTreeMap<String, String>,
    packs: BTreeSet<PackKey>,
    _lock: File,
}

impl<'a> Release<'a> {
    fn open(dir: &'a Path, inputs: &Inputs) -> Result<Option<Self>> {
        if dir.file_name().and_then(|name| name.to_str()) != Some(&inputs.conf.release) {
            return Err("output directory name must match the configured release".into());
        }
        match fs::create_dir(dir) {
            Ok(()) => {}
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e.into()),
        }
        let lock = File::open(dir)?;
        lock.try_lock()?;
        if let Some(manifest) = json_file::<Value>(&dir.join("manifest.json"), false)? {
            let identity = inputs.identity.as_object().unwrap();
            if identity
                .iter()
                .all(|(key, value)| manifest.get(key) == Some(value))
            {
                Self::clear_progress(dir)?;
                return Ok(None);
            }
            return Err("output directory contains a different completed release".into());
        }
        let progress = dir.join("progress.json");
        let identity = &inputs.identity;
        match json_file::<serde_json::Map<String, Value>>(&progress, true)? {
            Some(saved) if Some(&saved) == identity.as_object() => {}
            Some(_) => return Err("progress belongs to different inputs or builder sources".into()),
            None => {
                Self::reset_unmarked(dir, progress.try_exists()?)?;
                atomic_write(dir, &progress, &serde_json::to_vec(identity)?, true)?;
            }
        }
        Ok(Some(Self {
            dir,
            files: BTreeMap::new(),
            packs: BTreeSet::new(),
            _lock: lock,
        }))
    }

    fn reset_unmarked(dir: &Path, corrupt_progress: bool) -> Result<()> {
        let mut products = Vec::new();
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let name = entry.file_name();
            let kind = entry.file_type()?;
            let known = match name.to_str().unwrap_or("") {
                // Leave the corrupt marker in place until the reset completes, so
                // another interruption will restart the reset.
                "progress.json" if corrupt_progress && kind.is_file() => continue,
                ".progress" => kind.is_dir(),
                "progress.tmp" => kind.is_file(),
                "mask" if corrupt_progress => kind.is_dir(),
                name if corrupt_progress && (0..=Z).any(|z| name == z.to_string()) => kind.is_dir(),
                "index.bin" | "class12.bin" | SKIPPED_NON_GLO_FILE | "index.tmp"
                | "class12.tmp" | "manifest.tmp"
                    if corrupt_progress =>
                {
                    kind.is_file()
                }
                _ => false,
            };
            if !known {
                return Err(
                    "output directory has files but no valid release progress marker".into(),
                );
            }
            products.push((entry.path(), kind.is_dir()));
        }
        for (path, is_dir) in products {
            if is_dir {
                fs::remove_dir_all(path)?;
            } else {
                fs::remove_file(path)?;
            }
        }
        Ok(())
    }

    fn clear_progress(dir: &Path) -> Result<()> {
        for result in [
            fs::remove_dir_all(dir.join(".progress")),
            fs::remove_file(dir.join("progress.json")),
        ] {
            if let Err(e) = result {
                if e.kind() != io::ErrorKind::NotFound {
                    return Err(e.into());
                }
            }
        }
        Ok(())
    }

    fn write(&mut self, name: String, bytes: &[u8]) -> Result<()> {
        atomic_write(self.dir, &self.dir.join(&name), bytes, false)?;
        self.files.insert(name, md5::digest(bytes)?);
        Ok(())
    }

    fn marker(dir: &Path, key: PackKey) -> PathBuf {
        dir.join(".progress")
            .join(formats::pack_path(key))
            .with_extension("json")
    }

    fn saved_pack(dir: &Path, key: PackKey) -> Result<Option<SavedPack>> {
        let Some(saved) = json_file::<SavedPack>(&Self::marker(dir, key), true)? else {
            return Ok(None);
        };
        let (elevation, mask) = pack_names(key);
        for (name, hash) in [(elevation, &saved.elevation), (mask, &saved.mask)] {
            let current = match File::open(dir.join(name)) {
                Ok(file) => Some(md5::digest(file)?),
                Err(e) if e.kind() == io::ErrorKind::NotFound => None,
                Err(e) => return Err(e.into()),
            };
            if &current != hash {
                return Ok(None);
            }
        }
        Ok(Some(saved))
    }

    fn record_pack(&mut self, key: PackKey, saved: SavedPack) -> PackStats {
        let (elevation, mask) = pack_names(key);
        if let Some(hash) = saved.elevation {
            self.packs.insert(key);
            self.files.insert(elevation, hash);
        }
        if let Some(hash) = saved.mask {
            self.files.insert(mask, hash);
        }
        saved.stats
    }

    fn write_pack(
        &self,
        key: PackKey,
        elevation: &Tiles,
        masks: &Tiles,
        stats: PackStats,
    ) -> Result<SavedPack> {
        let (elevation_name, mask_name) = pack_names(key);
        let write = |tiles: &Tiles, name: String| -> Result<Option<String>> {
            let path = self.dir.join(name);
            if tiles.is_empty() {
                match fs::remove_file(path) {
                    Ok(()) => {}
                    Err(e) if e.kind() == io::ErrorKind::NotFound => {}
                    Err(e) => return Err(e.into()),
                }
                return Ok(None);
            }
            let bytes = formats::pack(key, tiles)?;
            atomic_write(self.dir, &path, &bytes, false)?;
            Ok(Some(md5::digest(bytes.as_slice())?))
        };
        let saved = SavedPack {
            elevation: write(elevation, elevation_name)?,
            mask: write(masks, mask_name)?,
            stats,
        };
        atomic_write(
            self.dir,
            &Self::marker(self.dir, key),
            &serde_json::to_vec(&saved)?,
            true,
        )?;
        Ok(saved)
    }

    fn finish_pack(&mut self, key: PackKey, work: PackWork) -> Result<PackStats> {
        let saved = match work {
            PackWork::Saved(saved) => saved,
            PackWork::New(elevation, mask, stats) => {
                self.write_pack(key, &elevation, &mask, stats)?
            }
        };
        Ok(self.record_pack(key, saved))
    }

    fn pyramid(&mut self, threads: usize) -> Result<()> {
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
            let jobs: Vec<_> = keys
                .into_iter()
                .map(|(id, mut children)| {
                    let (px, py) = archive::hilbert_xy(z - k, id - archive::zoom_start(z - k));
                    children.sort_by_key(|&(_, x, y)| archive::tile_id(z + 1 - child_k, x, y));
                    ((z, px, py), children)
                })
                .collect();
            let dir = self.dir;
            ordered_packs(
                &jobs,
                threads,
                || Ok(()),
                |_, (key, children)| {
                    if let Some(saved) = Self::saved_pack(dir, *key)? {
                        return Ok(PackWork::Saved(saved));
                    }
                    let tiles = parent_pack(dir, z, child_k, children)?;
                    Ok(PackWork::New(tiles, Tiles::new(), PackStats::default()))
                },
                |(key, _), work| self.finish_pack(*key, work).map(|_| ()),
            )?;
        }
        Ok(())
    }
}

fn parent_pack(dir: &Path, z: u8, child_k: u8, children: &[PackKey]) -> Result<Tiles> {
    let mut output = BTreeMap::<usize, Vec<i32>>::new();
    // Four child packs at most. Decode one tile at a time into the parent samples.
    for &key @ (_, x, y) in children {
        let bytes = fs::read(dir.join(formats::pack_path(key)))?;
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
    Ok(all)
}

enum PackWork {
    Saved(SavedPack),
    New(Tiles, Tiles, PackStats),
}

fn ordered_packs<Job: Sync, State, Out: Send>(
    jobs: &[Job],
    threads: usize,
    init: impl Fn() -> Result<State> + Sync,
    work: impl Fn(&mut State, &Job) -> Result<Out> + Sync,
    mut write: impl FnMut(&Job, Out) -> Result<()>,
) -> Result<()> {
    let workers = threads.min(jobs.len());
    if workers <= 1 {
        if !jobs.is_empty() {
            let mut state = init()?;
            for job in jobs {
                write(job, work(&mut state, job)?)?;
            }
        }
        return Ok(());
    }
    std::thread::scope(|scope| {
        let mut receivers = Vec::with_capacity(workers);
        for worker in 0..workers {
            // Each worker can hold at most one result awaiting the ordered writer.
            let (send, receive) = sync_channel(0);
            receivers.push(receive);
            let (init, work) = (&init, &work);
            std::thread::Builder::new().spawn_scoped(scope, move || {
                let mut state = match init() {
                    Ok(state) => state,
                    Err(error) => {
                        let _ = send.send(Err(error));
                        return;
                    }
                };
                for job in jobs.iter().skip(worker).step_by(workers) {
                    let result = work(&mut state, job);
                    let failed = result.is_err();
                    if send.send(result).is_err() || failed {
                        break;
                    }
                }
            })?;
        }
        for (job, receive) in jobs.iter().zip(receivers.iter().cycle()) {
            write(job, receive.recv()??)?;
        }
        Ok(())
    })
}

impl Inputs {
    fn load(config: &Path) -> Result<Self> {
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
        if conf.builder_commit != GIT_HEAD || conf.builder_dirty != GIT_DIRTY {
            return Err(format!("configuration builder provenance differs from compiled Git HEAD {GIT_HEAD} (dirty={GIT_DIRTY})").into());
        }
        if conf.coverage_index.version != conf.mapterhorn.version
            || conf.elevation_sources.version != conf.mapterhorn.version
        {
            return Err(
                "coverage index and registry must target the pinned Mapterhorn release".into(),
            );
        }
        conf.worldcover.sort_by(|a, b| a.id.cmp(&b.id));
        conf.worldcover_expected_tiles.sort();
        conf.worldcover_ocean_only_tiles.sort();
        conf.polygons.sort_by(|a, b| a.id.cmp(&b.id));
        if conf.worldcover.windows(2).any(|p| p[0].id == p[1].id)
            || conf.polygons.windows(2).any(|p| p[0].id == p[1].id)
        {
            return Err("duplicate input source id".into());
        }
        conf.check_worldcover_tiles()?;

        let mt_id = conf.mapterhorn.verify(input, true)?;
        let index_id = conf.coverage_index.verify(input, false)?;
        let registry_id = conf.elevation_sources.verify(input, false)?;
        let reference_id = conf.glo_reference.verify(input, false)?;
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
                "supply exactly one polygon input for each national DTM in the coverage index"
                    .into(),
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
            let gpkg_md5 = coverage.load(&path, u16::try_from(i + 1)?, &source.tarball_md5)?;
            polygon_ids.push(
            json!({"id": source.id, "version": source.version, "tarball_md5": source.tarball_md5,
            "coverage_gpkg_md5": gpkg_md5, "export_md5": source.export_md5}),
        );
        }
        let mt_path = input.join(&conf.mapterhorn.path);
        let glo_path = input.join(&conf.glo_reference.path);
        let mut mt = Mt::open(&mt_path)?;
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
        let recipe = recipe(conf.open_ground);
        let recipe_id = format!("{:x}", Sha256::digest(serde_json::to_vec(&recipe)?));
        let identity = json!({
            "release": conf.release, "builder_commit": GIT_HEAD, "builder_dirty": GIT_DIRTY,
            "builder_sources_sha256": env!("DEMPACK_SOURCE_HASH"),
            "recipe_id": recipe_id, "recipe": recipe,
            "mapterhorn": mt_id, "coverage_index": index_id, "elevation_sources": registry_id,
            "elevation_sources_sha256": format!("{:x}", Sha256::digest(registry_bytes)),
            "source_tarballs": polygon_ids, "glo_reference": reference_id
        });
        Ok(Self {
            conf,
            identity,
            mt_path,
            glo_path,
            coverage,
            inventory,
            packs: packs.into_iter().collect(),
        })
    }

    fn open_rasters(&mut self, input: &Path, strict: bool) -> Result<(Cog, WorldCover)> {
        if self.conf.gedtm30.version != GED_VERSION
            || self.conf.worldcover.iter().any(|c| c.version != WC_VERSION)
        {
            return Err("expected GEDTM30 v1.2 and WorldCover 2021-v200".into());
        }
        self.identity["gedtm30"] = self.conf.gedtm30.verify(input, true)?;
        let ged = Cog::open(&input.join(&self.conf.gedtm30.path), 0)?;
        ged.assert_gedtm(strict)?;
        let mut worldcover_ids = Vec::new();
        let mut wc_cogs = Vec::new();
        for (i, source) in self.conf.worldcover.iter().enumerate() {
            worldcover_ids.push(source.verify(input, false)?);
            wc_cogs.push(Cog::open(&input.join(&source.path), i + 1)?);
        }
        self.identity["worldcover_version"] = json!(WC_VERSION);
        self.identity["worldcover"] = json!(worldcover_ids);
        self.identity["worldcover_expected_tiles"] = json!(self.conf.worldcover_expected_tiles);
        self.identity["worldcover_ocean_only_tiles"] = json!(self.conf.worldcover_ocean_only_tiles);
        Ok((ged, WorldCover::new(wc_cogs)?))
    }
}

impl Config {
    fn check_worldcover_tiles(&self) -> Result<()> {
        let expected = &self.worldcover_expected_tiles;
        let ocean = &self.worldcover_ocean_only_tiles;
        if expected.is_empty()
            || expected.first().is_some_and(String::is_empty)
            || expected.windows(2).any(|p| p[0] == p[1])
            || ocean.windows(2).any(|p| p[0] == p[1])
        {
            return Err("expected a nonempty WorldCover tile list with unique nonempty IDs and unique ocean-only exceptions".into());
        }
        for id in self.worldcover.iter().map(|input| &input.id).chain(ocean) {
            if expected.binary_search(id).is_err() {
                return Err(format!("unexpected WorldCover tile ID {id:?}").into());
            }
        }
        for id in expected {
            if self
                .worldcover
                .binary_search_by(|cog| cog.id.cmp(id))
                .is_err()
                && ocean.binary_search(id).is_err()
            {
                return Err(format!("missing expected WorldCover COG for {id:?}").into());
            }
        }
        Ok(())
    }
}

fn skipped_non_glo_bytes(tiles: &[[u32; 2]], count: u64) -> Result<Vec<u8>> {
    let mut bytes = serde_json::to_vec_pretty(&json!({
        "limit": SKIPPED_NON_GLO_LIMIT, "tiles": tiles, "truncated": count > tiles.len() as u64
    }))?;
    bytes.push(b'\n');
    Ok(bytes)
}

fn print_validation(report: &Value) -> Result<()> {
    println!("{}", serde_json::to_string_pretty(report)?);
    Ok(())
}

pub fn validate_glo(config: &Path, skipped_output: Option<&Path>) -> Result<()> {
    let inputs = Inputs::load(config)?;
    let mut skipped = Vec::new();
    let validation = glo_validation(&inputs, &mut skipped)?;
    if let Some(path) = skipped_output {
        let bytes = skipped_non_glo_bytes(&skipped, validation.skipped_non_glo_tiles)?;
        File::options()
            .write(true)
            .create_new(true)
            .open(path)?
            .write_all(&bytes)?;
    }
    let (report, passed) = validation.report(&inputs.conf.polygons);
    print_validation(&report)?;
    if !passed {
        return Err("GLO-30 consistency check failed".into());
    }
    Ok(())
}

fn glo_validation(inputs: &Inputs, skipped: &mut Vec<[u32; 2]>) -> Result<Validation> {
    let mut validation = Validation::default();
    let mut mt = Mt::open(&inputs.mt_path)?;
    let mut glo = Mt::open(&inputs.glo_path)?;
    for &pack in &inputs.packs {
        for (x, y, id) in pack_tiles(pack) {
            let count = validation.skipped_non_glo_tiles;
            inputs.inspect(&mut mt, &mut glo, x, y, id, &mut validation)?;
            if count != validation.skipped_non_glo_tiles && skipped.len() < SKIPPED_NON_GLO_LIMIT {
                skipped.push([x, y]);
            }
        }
    }
    Ok(validation)
}

pub fn build(config: &Path, output: &Path, threads: usize) -> Result<()> {
    build_with_geometry_checks(config, output, threads, true)
}

#[derive(Default)]
struct BuildStats {
    seams: SeamStats,
    validation: Validation,
    coastal_fallback_pixels: u64,
    skipped_non_glo: Vec<[u32; 2]>,
}

fn top_packs(
    release: &mut Release<'_>,
    inputs: &Inputs,
    ged: &Cog,
    wc: &WorldCover,
    packs: &[u64],
    threads: usize,
    mut record: impl FnMut(PackKey, PackStats),
) -> Result<()> {
    let dir = release.dir;
    ordered_packs(
        packs,
        threads,
        || {
            Ok(Worker {
                inputs,
                mt: Mt::open(&inputs.mt_path)?,
                glo: Mt::open(&inputs.glo_path)?,
                ged,
                wc,
                rasters: Cache::default(),
            })
        },
        |worker, &pack| {
            if let Some(saved) = Release::saved_pack(dir, pack_key(pack))? {
                return Ok(PackWork::Saved(saved));
            }
            let (elevation, masks, stats) = worker.pack(pack)?;
            Ok(PackWork::New(elevation, masks, stats))
        },
        |&pack, work| {
            let key = pack_key(pack);
            let stats = release.finish_pack(key, work)?;
            record(key, stats);
            Ok(())
        },
    )
}

fn build_with_geometry_checks(
    config: &Path,
    output: &Path,
    threads: usize,
    strict: bool,
) -> Result<()> {
    let mut inputs = Inputs::load(config)?;
    let (ged, wc) = inputs.open_rasters(config.parent().unwrap(), strict)?;
    let Some(mut release) = Release::open(output, &inputs)? else {
        return Ok(());
    };
    let mut classes = Classes::new();
    let mut class_totals = [1u64 << (2 * Z), 0, 0, 0];
    let mut stats = BuildStats::default();
    top_packs(
        &mut release,
        &inputs,
        &ged,
        &wc,
        &inputs.packs,
        threads,
        |(_, x, y), pack| {
            let side = 1 << K;
            for (i, class) in pack.classes {
                let (tx, ty) = ((x << K) + i as u32 % side, (y << K) + i as u32 / side);
                if pack.validation.skipped_non_glo_tiles != 0
                    && stats.skipped_non_glo.len() < SKIPPED_NON_GLO_LIMIT
                    && inputs.inventory.other(archive::tile_id(Z, tx, ty))
                {
                    stats.skipped_non_glo.push([tx, ty]);
                }
                class_totals[0] -= 1;
                class_totals[class as usize] += 1;
                classes.set(tx, ty, class);
            }
            stats.coastal_fallback_pixels += pack.coastal_fallback_pixels;
            stats.seams.merge(pack.seams);
            stats.validation.add(pack.validation);
        },
    )?;
    let (validation, passed) = stats.validation.report(&inputs.conf.polygons);
    release.write(
        SKIPPED_NON_GLO_FILE.into(),
        &skipped_non_glo_bytes(
            &stats.skipped_non_glo,
            stats.validation.skipped_non_glo_tiles,
        )?,
    )?;
    if !passed {
        print_validation(&validation)?;
        return Err("GLO-30 consistency check failed after processing all z12 packs".into());
    }
    release.pyramid(threads)?;
    release.write(
        "index.bin".into(),
        &formats::index(release.packs.iter().copied()),
    )?;
    let class_bytes = classes.encode();
    release.write("class12.bin".into(), &class_bytes)?;
    let mut manifest = inputs.identity;
    manifest["class12_sha256"] = json!(format!("{:x}", Sha256::digest(&class_bytes)));
    manifest["files"] = json!(release.files);
    manifest["stats"] = json!({
        "class12": {"sea_or_none": class_totals[0], "G": class_totals[1], "D": class_totals[2], "P": class_totals[3]},
        "coastal_fallback_pixels": stats.coastal_fallback_pixels,
        "validation": validation, "seams": {"tiles_measured": stats.seams.tiles, "over_target": stats.seams.over_target,
            "worst": stats.seams.worst}
    });
    let mut bytes = serde_json::to_vec_pretty(&manifest)?;
    bytes.push(b'\n');
    atomic_write(output, &output.join("manifest.json"), &bytes, true)?;
    Release::clear_progress(output)?;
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

    fn make_fixture(root: &Path, broken_reference: bool) -> Result<(Vec<u8>, Vec<u8>)> {
        let xy = 2048;
        let anchor = Rect::tile(xy, xy);
        let global_tick = formats::ticks(40.0)?;
        let dtm_tick = formats::ticks(50.0)?;
        let glo = formats::encode(&vec![global_tick; PIXELS])?;
        let different = formats::encode(&vec![dtm_tick; PIXELS])?;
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
            let expected = if broken_reference && matches!((x - xy, y - xy), (4, 0) | (7, 7)) {
                &different
            } else {
                &glo
            };
            reference.push((id, 1, expected.clone()));
            let ids = if matches!((x - xy, y - xy), (6, 0) | (7, 0)) {
                br#"{"glo30":{},"fixture-mixed":{}}"#.as_slice()
            } else if (x - xy <= 2) && (y - xy <= 1) {
                br#"{"fixture-dtm":{},"glo30":{}}"#.as_slice()
            } else {
                br#"{"glo30":{}}"#.as_slice()
            };
            buffered.push((id, 1, ids.to_vec()));
        }
        let other_id = archive::tile_id(Z, xy + 8, xy);
        // The skipped tile has no reference entry at all.
        raw.push((other_id, 1, glo.clone()));
        buffered.push((other_id, 1, br#"{"glo30":{},"fixture-dsm":{}}"#.to_vec()));
        let small_id = archive::tile_id(Z, xy, xy + 8);
        let mut small = vec![TERRARIUM_ZERO; PIXELS];
        small[..GLO_MIN_G_PIXELS as usize - 1].fill(global_tick);
        raw.push((small_id, 1, formats::encode(&small)?));
        reference.push((small_id, 1, different));
        buffered.push((small_id, 1, br#"{"glo30":{}}"#.to_vec()));
        pmt::write(&root.join("mt.pmtiles"), 4, raw)?;
        pmt::write(&root.join("glo.pmtiles"), 4, reference)?;
        pmt::write(&root.join("coverage-index.pmtiles"), 0, buffered)?;
        fs::write(
            root.join("sources.json"),
            br#"[{"id":"fixture-dtm","type":"dtm"},{"id":"glo30","type":"dsm"},
                {"id":"fixture-mixed","type":"mixed"},{"id":"fixture-dsm","type":"dsm"}]"#,
        )?;

        let mut wkb = vec![1, 6, 0, 0, 0, 2, 0, 0, 0];
        wkb_polygon(
            &mut wkb,
            anchor,
            &[[120, 100, 240, 300], [140, 120, 160, 140]],
        );
        wkb_polygon(&mut wkb, anchor, &[[512, -20, 1024, 512]]);
        let mut export = b"DPC2".to_vec();
        export.extend_from_slice(&4326u32.to_le_bytes());
        export.extend_from_slice(&[1; 16]);
        export.extend(0..16);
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

        let (cw, ch) = (320, 320);
        let mut worldcover = Vec::new();
        for (tile, class, name) in [
            (3, 50, "built.tif"),
            (5, 30, "open.tif"),
            (7, 60, "mixed.tif"),
        ] {
            let wc_geo = (
                (grid::lon((anchor.x + tile * TILE as i64 + 180) as f64) / cog::WC_CELL).floor()
                    * cog::WC_CELL,
                (grid::lat((anchor.y + 180) as f64) / cog::WC_CELL).ceil() * cog::WC_CELL,
                cog::WC_CELL,
            );
            tiff::write(
                &root.join(name),
                (cw, ch),
                wc_geo,
                Pixels::Byte(vec![class; cw * ch]),
                false,
            );
            worldcover.push(input(root, name, WC_VERSION));
        }
        let config = json!({
            "release": "synthetic-v1", "builder_commit": GIT_HEAD, "builder_dirty": GIT_DIRTY,
            "open_ground": true,
            "gedtm30": input(root, "ged.tif", GED_VERSION), "mapterhorn": input(root, "mt.pmtiles", "fixture-v1"),
            "coverage_index": input(root, "coverage-index.pmtiles", "fixture-v1"),
            "elevation_sources": input(root, "sources.json", "fixture-v1"),
            "worldcover": worldcover,
            "worldcover_expected_tiles": worldcover.iter().map(|tile| &tile["id"]).collect::<Vec<_>>(),
            "glo_reference": input(root, "glo.pmtiles", "fixture-v1"),
            "polygons": [{"id":"fixture-dtm", "version":"fixture-v1", "path":"coverage.dpc",
                "tarball_md5":"000102030405060708090a0b0c0d0e0f", "export_md5":md5::digest(&export[..])?}]
        });
        fs::write(root.join("inputs.json"), serde_json::to_vec(&config)?)?;
        Ok((d_tile, glo))
    }

    #[test]
    fn synthetic_release_matches_threads_resumption_and_goldens() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        let (d_bytes, fallback_bytes) = make_fixture(root, false)?;
        for run in ["first", "second", "resumed"] {
            fs::create_dir(root.join(run))?;
        }
        let first = root.join("first/synthetic-v1");
        let second = root.join("second/synthetic-v1");
        let resumed = root.join("resumed/synthetic-v1");
        let config = root.join("inputs.json");
        build_with_geometry_checks(&config, &first, 1, false)?;
        let mut inputs = Inputs::load(&config)?;
        let mut skipped = Vec::new();
        let validation = glo_validation(&inputs, &mut skipped)?;
        let (prepass, passed) = validation.report(&inputs.conf.polygons);
        assert!(passed);
        let (ged, wc) = inputs.open_rasters(root, false)?;
        // A torn identity cannot establish that any earlier pack belongs to
        // these inputs, even when that pack matches its own checksum.
        let old_key = (Z, 0, 0);
        let stale_pack = second.join(formats::pack_path(old_key));
        let stale_record = Release::marker(&second, old_key);
        fs::create_dir_all(stale_pack.parent().unwrap())?;
        fs::create_dir_all(stale_record.parent().unwrap())?;
        let stale = b"stale pack";
        fs::write(&stale_pack, stale)?;
        fs::write(
            &stale_record,
            serde_json::to_vec(&SavedPack {
                elevation: Some(md5::digest(stale.as_slice())?),
                mask: None,
                stats: PackStats::default(),
            })?,
        )?;
        assert!(Release::saved_pack(&second, old_key)?.is_some());
        fs::write(second.join("progress.json"), b"{\"release\":")?;
        build_with_geometry_checks(&config, &second, 4, false)?;
        assert!(!stale_pack.exists() && !stale_record.exists());

        assert_eq!(inputs.packs.len(), 3);
        let mut release = Release::open(&resumed, &inputs)?.unwrap();
        assert!(Release::open(&resumed, &inputs).is_err());
        top_packs(
            &mut release,
            &inputs,
            &ged,
            &wc,
            &inputs.packs[..2],
            2,
            |_, _| {},
        )?;
        drop(release);
        assert!(resumed.join("progress.json").is_file());
        assert!(!resumed.join("manifest.json").exists());
        let intact = pack_key(inputs.packs[0]);
        let damaged = pack_key(inputs.packs[1]);
        let intact_path = resumed.join(formats::pack_path(intact));
        let timestamp = fs::metadata(&intact_path)?.modified()?;
        let damaged_path = resumed.join(formats::pack_path(damaged));
        let correct = fs::read(&damaged_path)?;
        fs::write(&damaged_path, b"torn pack")?;
        assert!(Release::saved_pack(&resumed, damaged)?.is_none());
        fs::write(&damaged_path, correct)?;
        let record = Release::marker(&resumed, damaged);
        let saved: Value = serde_json::from_slice(&fs::read(&record)?)?;
        assert!(saved["stats"]["validation"]["skipped_non_glo_tiles"].is_u64());
        assert!(Release::saved_pack(&resumed, damaged)?.is_some());
        fs::write(&record, b"{\"stats\":")?;
        assert!(Release::saved_pack(&resumed, damaged)?.is_none());
        let abandoned = resumed.join(".progress/tmp/manifest.tmp");
        fs::write(&abandoned, b"torn manifest")?;
        build_with_geometry_checks(&config, &resumed, 4, false)?;
        assert_eq!(fs::metadata(intact_path)?.modified()?, timestamp);
        assert!(!resumed.join("progress.json").exists());
        assert!(!resumed.join(".progress").exists());
        let manifest_bytes = fs::read(first.join("manifest.json"))?;
        assert_eq!(manifest_bytes, fs::read(second.join("manifest.json"))?);
        assert_eq!(manifest_bytes, fs::read(resumed.join("manifest.json"))?);
        let manifest: Value = serde_json::from_slice(&manifest_bytes)?;
        assert_eq!(manifest["builder_commit"], GIT_HEAD);
        assert_eq!(manifest["builder_dirty"], GIT_DIRTY);
        assert_eq!(
            manifest["builder_sources_sha256"],
            env!("DEMPACK_SOURCE_HASH")
        );
        assert_eq!(manifest["stats"]["validation"], prepass);
        assert_eq!(prepass["small_g_tiles"], 1);
        assert_eq!(prepass["skipped_non_glo_tiles"], 2);
        assert_eq!(skipped.len(), 2);
        assert!(skipped.contains(&[2055, 2048]));
        assert!(skipped.contains(&[2056, 2048]));
        assert!(!skipped.contains(&[2054, 2048]));
        assert_eq!(
            fs::read(first.join(SKIPPED_NON_GLO_FILE))?,
            skipped_non_glo_bytes(&skipped, 2)?
        );
        assert_eq!(
            manifest["stats"]["coastal_fallback_pixels"],
            PIXELS as u64 - 999
        );
        let files = manifest["files"].as_object().unwrap();
        for (name, hash) in files {
            let b = fs::read(first.join(name))?;
            assert_eq!(b, fs::read(second.join(name))?, "{name}");
            assert_eq!(b, fs::read(resumed.join(name))?, "{name}");
            assert_eq!(md5::digest(b.as_slice())?, hash.as_str().unwrap(), "{name}");
        }
        assert!(files.contains_key("0/0/0.bngp"));
        assert!(files.contains_key("11/128/128.bngp"));
        assert_eq!(manifest["stats"]["class12"]["G"], 59);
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
        let mut mt = Mt::open(&inputs.mt_path)?;
        let raw = mt.get(archive::tile_id(Z, 2048, 2048))?.unwrap();
        for (i, (&m, &actual)) in raw.ticks.iter().zip(&p).enumerate() {
            let q = rgb[i * 3];
            let w = f32::from(q) / 255.0;
            let reconstructed = if m == TERRARIUM_ZERO || q == 255 {
                m
            } else {
                let mt = formats::metres(m) * w;
                let base = -4.0 * (1.0 - w);
                let result = mt + base;
                let ticks = formats::ticks(result)?;
                if ticks == TERRARIUM_ZERO {
                    ticks + if result < 0.0 { -1 } else { 1 }
                } else {
                    ticks
                }
            };
            assert_eq!(actual, reconstructed, "z12 reconstruction at pixel {i}");
        }
        let gated = formats::decode(tiles[&3])?;
        assert_eq!(formats::metres(gated[250 * TILE + 256]), -4.0);
        let ungated = formats::decode(tiles[&4])?;
        assert_eq!(formats::metres(ungated[250 * TILE + 256]), 16.0);
        let open = formats::decode(tiles[&5])?;
        assert_eq!(formats::metres(open[250 * TILE + 256]), 40.0);
        let mixed = formats::decode(tiles[&7])?;
        assert_eq!(formats::metres(mixed[250 * TILE + 256]), -4.0);
        let toggle = root.join("inputs-open-off.json");
        let mut toggled: Value = serde_json::from_slice(&fs::read(&config)?)?;
        toggled["open_ground"] = json!(false);
        fs::write(&toggle, serde_json::to_vec(&toggled)?)?;
        let no_open = Inputs::load(&toggle)?;
        let mut worker = Worker {
            inputs: &no_open,
            mt,
            glo: Mt::open(&inputs.glo_path)?,
            ged: &ged,
            wc: &wc,
            rasters: Cache::default(),
        };
        let id = archive::tile_id(Z, 2053, 2048);
        let raw = worker.mt.get(id)?.unwrap();
        let footprint = no_open.footprint(2053, 2048, id)?;
        let disabled = worker.tile(
            [2053, 2048],
            id,
            &raw,
            &footprint,
            &mut PackStats::default(),
        )?;
        assert_eq!(
            formats::metres(formats::decode(&disabled.elevation)?[250 * TILE + 256]),
            -4.0
        );
        assert_eq!(
            no_open.identity["recipe"]["glo_open_ground"]["enabled"],
            false
        );

        for (name, expected_md5) in [
            ("12/256/256.bngp", "c55c2eaf0b72a73bb7397afcffd115c1"),
            ("12/256/257.bngp", "3ea5b02bd97cb479fc214d0f9ec41fbf"),
            ("12/257/256.bngp", "a07e573ec8bd98aec7887ba919c09804"),
            ("mask/12/256/256.bngp", "f3d69d0a139db5de3e0adc3acfb62c2b"),
            ("11/128/128.bngp", "31ec4f25df5f274aaf6af91075966284"),
            ("0/0/0.bngp", "42ddcadf83e4e5e507d4b0183f3f73c5"),
            ("index.bin", "fc0119a4333a336d63cbacbb85fccdae"),
            ("class12.bin", "0273ed5bf99cb5e68830cf2423b29238"),
        ] {
            assert_eq!(manifest["files"][name], expected_md5, "{name}");
        }
        let recipe = &manifest["recipe"];
        assert_eq!(recipe["glo_open_ground"]["eligibility_taper_m"], FEATHER_M);
        assert_eq!(
            manifest["recipe_id"],
            format!("{:x}", Sha256::digest(serde_json::to_vec(recipe)?))
        );
        Ok(())
    }

    #[test]
    fn open_ground_is_required_and_worldcover_omissions_must_be_explicit() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        make_fixture(root, false)?;
        let path = root.join("inputs.json");
        let mut config: Value = serde_json::from_slice(&fs::read(&path)?)?;
        config.as_object_mut().unwrap().remove("open_ground");
        fs::write(&path, serde_json::to_vec(&config)?)?;
        assert!(Inputs::load(&path)
            .err()
            .unwrap()
            .to_string()
            .contains("missing field `open_ground`"));
        config["open_ground"] = json!(false);
        let omitted = config["worldcover"].as_array_mut().unwrap().pop().unwrap();
        fs::write(&path, serde_json::to_vec(&config)?)?;
        let error = Inputs::load(&path).err().unwrap().to_string();
        assert!(error.contains("missing expected WorldCover COG"));
        assert!(error.contains(omitted["id"].as_str().unwrap()));
        config["worldcover_ocean_only_tiles"] = json!([omitted["id"]]);
        fs::write(&path, serde_json::to_vec(&config)?)?;
        let mut inputs = Inputs::load(&path)?;
        inputs.open_rasters(root, false)?;
        assert_eq!(
            inputs.identity["worldcover_ocean_only_tiles"],
            config["worldcover_ocean_only_tiles"]
        );
        Ok(())
    }

    #[test]
    fn open_ground_base_rebuilds_from_p_mask_and_tapers_at_source_border() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        make_fixture(root, false)?;
        let path = root.join("inputs.json");
        let mut config: Value = serde_json::from_slice(&fs::read(&path)?)?;
        let xy = 2048;
        let anchor = Rect::tile(xy, xy);
        let mut cogs = Vec::new();
        for (name, x, y, width, height, closed_columns) in [
            ("feather.tif", 32, 30, 600, 720, 90),
            ("border.tif", 7 * TILE as i64 + 180, 440, 360, 320, 0),
        ] {
            let geo = (
                (grid::lon((anchor.x + x) as f64) / cog::WC_CELL).floor() * cog::WC_CELL,
                (grid::lat((anchor.y + y) as f64) / cog::WC_CELL).ceil() * cog::WC_CELL,
                cog::WC_CELL,
            );
            let pixels = (0..width * height)
                .map(|i| if i % width < closed_columns { 40 } else { 30 })
                .collect();
            tiff::write(
                &root.join(name),
                (width, height),
                geo,
                Pixels::Byte(pixels),
                false,
            );
            cogs.push(input(root, name, WC_VERSION));
        }
        config["worldcover_expected_tiles"] =
            json!(cogs.iter().map(|tile| &tile["id"]).collect::<Vec<_>>());
        config["worldcover"] = json!(cogs);
        fs::write(&path, serde_json::to_vec(&config)?)?;
        let mut inputs = Inputs::load(&path)?;
        let (ged, wc) = inputs.open_rasters(root, false)?;
        let mut worker = Worker {
            inputs: &inputs,
            mt: Mt::open(&inputs.mt_path)?,
            glo: Mt::open(&inputs.glo_path)?,
            ged: &ged,
            wc: &wc,
            rasters: Cache::default(),
        };
        let mut render = |x, y| -> Result<(Arc<MtTile>, TileOutput)> {
            let id = archive::tile_id(Z, x, y);
            let mt = worker.mt.get(id)?.unwrap();
            let footprint = inputs.footprint(x, y, id)?;
            let out = worker.tile([x, y], id, &mt, &footprint, &mut PackStats::default())?;
            Ok((mt, out))
        };
        let (raw, out) = render(xy, xy)?;
        let pixels = formats::decode(&out.elevation)?;
        let mut decoder = WebPDecoder::new(Cursor::new(out.mask.unwrap()))?;
        let mut mask = vec![0; decoder.output_buffer_size().unwrap()];
        decoder.read_image(&mut mask)?;
        let patch = anchor.pad(
            terrain::gate_radius(anchor.y).max(terrain::gate_radius(anchor.y + TILE as i64 - 1)),
        );
        let shares = wc.shares(&mut Cache::default(), patch)?.unwrap();
        let gates = terrain::gates(&shares, patch, anchor, true);
        // The transition out of closed cover exercises partial open weights
        // away from the mask edge, which has uniform open cover.
        assert!(gates
            .iter()
            .any(|gate| (1..255).contains(&terrain::quantize_weight(gate.open))));
        for (i, (&m, &actual)) in raw.ticks.iter().zip(&pixels).enumerate() {
            let w_open = terrain::quantize_weight(gates[i].open);
            let base = terrain::blend(formats::metres(m), -4.0, w_open);
            assert_eq!(actual, land_ticks(m, base, mask[3 * i])?, "pixel {i}");
        }
        let mut open_crossings = 0;
        let mut max_step = 0.0f32;
        for row in 0..TILE {
            for col in 0..TILE {
                let i = row * TILE + col;
                let right = (col + 1 < TILE).then_some(i + 1);
                let below = (row + 1 < TILE).then_some(i + TILE);
                for j in right.into_iter().chain(below) {
                    if (mask[3 * i] == 0) != (mask[3 * j] == 0) {
                        open_crossings += usize::from(gates[i].open == 1.0 && gates[j].open == 1.0);
                        let step = (formats::metres(pixels[j]) - formats::metres(pixels[i])).abs();
                        max_step = max_step.max(step);
                    }
                }
            }
        }
        assert!(open_crossings > 500);
        assert!(max_step < 2.0, "outer feather edge step {max_step} m");

        let (_, ineligible) = render(xy + 7, xy)?;
        let (_, eligible) = render(xy + 7, xy + 1)?;
        let north = formats::decode(&ineligible.elevation)?;
        let south = formats::decode(&eligible.elevation)?;
        assert_eq!(formats::metres(north[(TILE - 1) * TILE + 256]), -4.0);
        for row in [0, 1, 4, 8] {
            let px = grid::metres_per_pixel(anchor.y + TILE as i64 + row);
            let w_open = terrain::quantize_weight(1.0 - terrain::feather((row + 1).pow(2), px));
            assert_eq!(
                south[row as usize * TILE + 256],
                formats::ticks(terrain::blend(40.0, -4.0, w_open))?
            );
        }
        assert!(formats::metres(south[256]) < -2.0);
        assert_eq!(formats::metres(south[8 * TILE + 256]), 40.0);
        Ok(())
    }

    #[test]
    fn sea_sentinel_is_reserved_for_mapterhorn_sea() -> Result<()> {
        let m = formats::ticks(4.0)?;
        let z = TERRARIUM_ZERO;
        assert_eq!(land_ticks(z, 400.0, 10)?, z);
        assert_eq!(land_ticks(m, -0.001, 0)?, z - 1);
        assert_eq!(land_ticks(m, 0.001, 0)?, z + 1);
        assert_eq!(land_ticks(m, -0.0, 0)?, z + 1);
        assert_eq!(land_ticks(m, 0.0, 0)?, z + 1);
        let w = f32::from(128u8) / 255.0;
        let base = (-4.0 * w) / (1.0 - w);
        assert_eq!(terrain::blend(4.0, base, 128), 0.0);
        assert_eq!(land_ticks(m, base, 128)?, z + 1);
        assert_eq!(land_ticks(z - 1, 0.0, 255)?, z - 1);
        Ok(())
    }

    #[test]
    fn validation_collects_failures_before_rejecting_release_and_checks_provenance() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        make_fixture(root, true)?;
        let config = root.join("inputs.json");
        let original = fs::read(&config)?;
        let mut altered: Value = serde_json::from_slice(&original)?;
        altered["builder_commit"] = json!("0011223344556677889900112233445566778899");
        fs::write(&config, serde_json::to_vec(&altered)?)?;
        assert!(Inputs::load(&config)
            .err()
            .unwrap()
            .to_string()
            .contains("provenance"));
        altered["builder_commit"] = json!(GIT_HEAD);
        altered["builder_dirty"] = json!(!GIT_DIRTY);
        fs::write(&config, serde_json::to_vec(&altered)?)?;
        assert!(Inputs::load(&config)
            .err()
            .unwrap()
            .to_string()
            .contains("provenance"));
        altered["builder_dirty"] = json!(GIT_DIRTY);
        altered["polygons"][0]["tarball_md5"] = json!("010102030405060708090a0b0c0d0e0f");
        fs::write(&config, serde_json::to_vec(&altered)?)?;
        assert!(Inputs::load(&config)
            .err()
            .unwrap()
            .to_string()
            .contains("tarball MD5"));
        fs::write(&config, original)?;
        let inputs = Inputs::load(&config)?;
        assert!(Release::open(&root.join("wrong-release"), &inputs).is_err());
        let validation = glo_validation(&inputs, &mut Vec::new())?;
        let (report, passed) = validation.report(&inputs.conf.polygons);
        assert!(!passed);
        assert_eq!(report["failed_g_tiles"].as_array().unwrap().len(), 2);
        assert_eq!(report["small_g_tiles"], 1);
        let output = root.join("synthetic-v1");
        let error = build_with_geometry_checks(&config, &output, 3, false).unwrap_err();
        assert!(error.to_string().contains("after processing all z12 packs"));
        assert!(!output.join("manifest.json").exists());
        for &pack in &inputs.packs {
            assert!(Release::saved_pack(&output, pack_key(pack))?.is_some());
        }
        Ok(())
    }
}
