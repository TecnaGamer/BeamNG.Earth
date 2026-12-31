//! Per-worker cache and process sizing. RAM is measured in decimal GB,
//! the server limit and cache sizes in MiB unless explicitly bytes.
//! No Python or OS state. Keep these thresholds shared with the launcher.
pub const TINY_GB: f64 = 13.0;
pub const SMALL_DEM_TILES: i64 = 192;
pub const SMALL_WALL_CELLS: i64 = 12;
pub const SMALL_MAPDATA_MB: i64 = 384;
pub const SMALL_BIG_GB: f64 = 14.0;
pub const SMALL_LOW_MAPDATA_MB: i64 = 160;
pub const TINY_DEM_TILES: i64 = 128;
pub const TINY_MAPDATA_MB: i64 = 128;
pub const SMALL_ROAD_PROCESSES: i64 = 2;
pub const SMALL_FAR_K: f64 = 0.8;
pub const SMALL_FAR_TEX: i64 = 256;
pub const FIN_MB_PER_GB: f64 = 4.0;
pub const SMALL_FIN_MB: i64 = 32;
pub const SMALL_FIN_DECODED: i64 = 96;
pub const LEAN_DEM_TILES: i64 = 64;
pub const LEAN_MAPDATA_MB: i64 = 128;
pub const LEAN_WALL_CELLS: i64 = 8;
// Entries, about 8 a cell (roads.FACTS_MEM_KEPT), despite the name. 96 held some 12 cells: a tile in a dense city
// centre made the same cells' level ranges, deck widths and bridge specs again for each reader, 1,287 s against 283 s
// with 384. Same files, peak memory no higher (2026-12-30).
pub const LEAN_FACTS_CELLS: i64 = 384;
pub const LEAN_FIN_MB: i64 = 24;
pub const LEAN_FIN_DECODED: i64 = 64;
pub const LEAN_IMAGERY_TILES: i64 = 128;
pub const LEAN_PMTILES_MB: i64 = 32;
pub const LEAN_RANGEREAD_MB: i64 = 16;
pub const LEAN_SEA_CELLS: i64 = 6;
pub const LEAN_FAR_K: f64 = 0.6;
pub const LEAN_FAR_TEX: i64 = 256;
pub const EMERGENCY_DEM_TILES: i64 = 48;
pub const EMERGENCY_MAPDATA_MB: i64 = 96;
pub const EMERGENCY_FAR_K: f64 = 0.45;
pub const EMERGENCY_FAR_TEX: i64 = 128;
pub const LEAN_SHED_MB: i64 = 700;
pub const LEAN_ROTATE_MB: i64 = 1000;
pub const EMERGENCY_SHED_MB: i64 = 500;
pub const EMERGENCY_ROTATE_MB: i64 = 800;
// Entries too, as many as a desktop keeps (roads.FACTS_MEM_KEPT). 192 made work again, most of all below 14 GB, where
// the map data cache is small as well: 11 tiles in a dense city centre took 605 s against 396 s at 12 GB, 373 s against
// 313 s at 14.5 GB. Same files; peak memory no higher, nor for two road processes together at 10 GB (2026-12-31).
pub const SMALL_FACTS_CELLS: i64 = 640;
pub const SMALL_SHED_MB: i64 = 1400;
pub const TINY_SHED_MB: i64 = 1000;
pub const LOW_FREE_FRAC: f64 = 0.08;
pub const LOW_FREE_MIN_GB: f64 = 1.0;
pub const LOW_FREE_MAX_GB: f64 = 3.0;
pub const SMALL_ROTATE_MB: i64 = 1800;
pub const TREE_FRAC: f64 = 0.33;
pub const TREE_MIN_MB: i64 = 2500;
pub const ROAD_PROCESSES_BY_CPU: [(i64, f64, i64); 3] =
    [(20, 32.0, 6), (12, 24.0, 4), (8, 16.0, 3)];

/// DEM tiles, map data, worker ceilings, maximum road and far workers.
pub fn desktop_sizes(limit_mb: f64) -> (i64, i64, i64, i64, i64, i64) {
    let l = limit_mb.max(0.0);
    let dem = (l / 32.0).clamp(192.0, 512.0) as i64;
    // (384 at the cap, 256 at 16 GB as before: five road processes in five cities decoded 200-1587 layers again per
    // 25 tiles in 256 MB and 64-416 in 384, for 71 MB more private memory a process, 2026-11-15)
    let mapdata = (l / 64.0).clamp(160.0, 384.0) as i64;
    let rotate = (0.24 * l + 250.0).clamp(1800.0, 4000.0);
    let shed = 0.75 * rotate;
    let road = (((l - 3072.0) / 1229.0).floor() as i64).max(2);
    let far = (((l - 4096.0) / 820.0).floor() as i64).max(1);
    (dem, mapdata, shed as i64, rotate as i64, road, far)
}

/// Pair the CPU and RAM thresholds. Each road worker adds about 1–1.5 GB.
/// In the 2026-11-13 drive six workers improved road lead at a cost of
/// 1.9 GB, so that tier is reserved for 20+ threads and 32+ GB.
pub fn road_processes(cpus: i64, gb: f64) -> i64 {
    for (threads, ram, count) in ROAD_PROCESSES_BY_CPU {
        if cpus >= threads && gb >= ram {
            return count;
        }
    }
    SMALL_ROAD_PROCESSES
}

/// The two limits govern different actions. Evict caches before considering
/// rotating an entire worker process. A zero desktop limit means unknown.
pub fn ceilings(small: bool, gb: Option<f64>, tier: Option<&str>, limit: f64) -> (i64, i64) {
    match tier {
        Some("emergency") => (EMERGENCY_SHED_MB, EMERGENCY_ROTATE_MB),
        Some("lean") => (LEAN_SHED_MB, LEAN_ROTATE_MB),
        _ if small => {
            let shed = if gb.is_some_and(|g| g < TINY_GB) {
                TINY_SHED_MB
            } else {
                SMALL_SHED_MB
            };
            (shed, SMALL_ROTATE_MB)
        }
        _ if limit == 0.0 => (0, 0),
        _ => {
            let (_, _, shed, rotate, _, _) = desktop_sizes(limit);
            (shed, rotate)
        }
    }
}

pub fn desktop_caches(limit: f64, dem: i64, packed: bool, packed_tiles: i64) -> (i64, Option<i64>) {
    let cap = if packed { dem.min(packed_tiles) } else { dem };
    if limit == 0.0 {
        return (cap, None);
    }
    let (tiles, data, ..) = desktop_sizes(limit);
    (cap.min(tiles), Some(data.max(SMALL_MAPDATA_MB)))
}

#[derive(Debug, PartialEq)]
pub struct Caches {
    pub dem: i64,
    pub data: i64,
    pub walls: i64,
    pub facts: i64,
    pub lean: bool,
    pub far: (f64, i64),
}

pub fn small_caches(gb: Option<f64>, tier: &str) -> Caches {
    let lean = matches!(tier, "lean" | "emergency");
    let (dem, data, scale, texture) = match tier {
        "emergency" => (
            EMERGENCY_DEM_TILES,
            EMERGENCY_MAPDATA_MB,
            EMERGENCY_FAR_K,
            EMERGENCY_FAR_TEX,
        ),
        "lean" => (LEAN_DEM_TILES, LEAN_MAPDATA_MB, LEAN_FAR_K, LEAN_FAR_TEX),
        _ if gb.is_some_and(|g| g < TINY_GB) => {
            (TINY_DEM_TILES, TINY_MAPDATA_MB, SMALL_FAR_K, SMALL_FAR_TEX)
        }
        _ => {
            // Keep neighbouring decoded layers on 14+ GB machines. The Deck
            // measurement (tq473) cut decode time from 1,622 s to 739 s at
            // 384 MiB. Keep 160 MiB below 14 GB or with unknown RAM.
            let data = if gb.is_some_and(|g| g >= SMALL_BIG_GB) {
                SMALL_MAPDATA_MB
            } else {
                SMALL_LOW_MAPDATA_MB
            };
            (SMALL_DEM_TILES, data, SMALL_FAR_K, SMALL_FAR_TEX)
        }
    };
    Caches {
        dem,
        data,
        walls: if lean {
            LEAN_WALL_CELLS
        } else {
            SMALL_WALL_CELLS
        },
        facts: if lean {
            LEAN_FACTS_CELLS
        } else {
            SMALL_FACTS_CELLS
        },
        lean,
        far: (scale, texture),
    }
}

/// Reapplying a cap cannot enlarge an already smaller imagery cache.
/// Keep Python round()'s ties-to-even rule when sizing the finished JPEGs.
pub fn imagery(
    gb: Option<f64>,
    lean: bool,
    finished: i64,
    decoded: i64,
) -> Result<(i64, i64), &'static str> {
    let ram = gb.filter(|&g| g != 0.0).unwrap_or(16.0);
    let target = (FIN_MB_PER_GB * ram).round_ties_even();
    if target.is_nan() {
        return Err("cannot convert float NaN to integer");
    }
    if target.is_infinite() {
        return Err("cannot convert float infinity to integer");
    }
    let finished = finished.min(SMALL_FIN_MB.max(target as i64));
    let decoded = decoded.min(SMALL_FIN_DECODED);
    Ok(if lean {
        (finished.min(LEAN_FIN_MB), decoded.min(LEAN_FIN_DECODED))
    } else {
        (finished, decoded)
    })
}

pub fn lean_caches(images: i64, tiles: i64, range_bytes: i64, sea: i64) -> (i64, i64, i64, i64) {
    (
        images.min(LEAN_IMAGERY_TILES),
        tiles.min(LEAN_PMTILES_MB),
        range_bytes.min(LEAN_RANGEREAD_MB << 20),
        sea.min(LEAN_SEA_CELLS),
    )
}

pub fn low_free_gb(gb: Option<f64>) -> f64 {
    let wanted = LOW_FREE_FRAC * gb.unwrap_or_default();
    if wanted.is_nan() {
        LOW_FREE_MIN_GB
    } else {
        wanted.clamp(LOW_FREE_MIN_GB, LOW_FREE_MAX_GB)
    }
}

pub fn tree_mb(gb: Option<f64>) -> f64 {
    gb.map_or(0.0, |g| {
        (TREE_FRAC * g * 1000.).max(TREE_MIN_MB as f64).trunc()
    })
}

pub fn tree_should_shed(mine: f64, total: f64, n: i64, budget: f64, floor: i64) -> bool {
    if budget == 0.0 || total <= budget || mine < floor as f64 {
        return false;
    }
    mine >= budget / (n.max(1) as f64)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desktop_preserves_unknown_sizes_and_caps_mirrors() {
        assert_eq!(desktop_caches(0., 512, false, 256), (512, None));
        assert_eq!(desktop_caches(0., 512, true, 256), (256, None));
        assert_eq!(desktop_caches(24576., 512, true, 256), (256, Some(384)));
        assert_eq!(desktop_caches(8192., 32, false, 256), (32, Some(384)));
        assert_eq!(ceilings(false, None, None, 0.), (0, 0));
        assert_eq!(ceilings(false, Some(32.), None, 24576.), (3000, 4000));
    }
    #[test]
    fn small_cache_transitions_and_precedence() {
        for (gb, mb) in [
            (None, 160),
            (Some(12.99), 128),
            (Some(13.), 160),
            (Some(14.), 384),
        ] {
            assert_eq!(small_caches(gb, "small").data, mb);
            assert_eq!(small_caches(gb, "emergency").data, 96);
            assert_eq!(ceilings(true, gb, Some("lean"), 24576.), (700, 1000));
        }
        assert_eq!(imagery(Some(14.125), false, 160, 384), Ok((56, 96)));
        assert_eq!(imagery(Some(14.375), false, 160, 384), Ok((58, 96)));
        assert_eq!(imagery(None, false, 160, 384), Ok((64, 96)));
        assert_eq!(imagery(Some(8.), true, 8, 12), Ok((8, 12)));
        assert_eq!(lean_caches(320, 80, 1 << 26, 4), (128, 32, 1 << 24, 4));
    }
    #[test]
    fn small_tiers_keep_the_facts_of_a_dense_tiles_cells() {
        // About 8 entries a cell: 96 held some 12 cells and 192 some 24, fewer than a dense tile's plans read.
        for tier in ["lean", "emergency"] {
            assert_eq!(small_caches(Some(7.8), tier).facts, 384);
        }
        // ("small" at each of its map data sizes, and with the memory unknown)
        for gb in [Some(10.), Some(13.5), Some(15.5), None] {
            assert_eq!(small_caches(gb, "small").facts, 640);
        }
    }
    #[test]
    fn thresholds_require_both_resources() {
        assert_eq!(road_processes(19, 32.), 4);
        assert_eq!(road_processes(20, 31.99), 4);
        assert_eq!(road_processes(20, 32.), 6);
        assert_eq!(tree_mb(None), 0.);
        assert_eq!(low_free_gb(None), 1.);
        assert!(!tree_should_shed(625., 2500., 4, 2500., 600));
        assert!(tree_should_shed(625., 2501., 4, 2500., 600));
    }
}
